"""Regression checks for public source adapters and saved webpage changes."""
import io
import ipaddress
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from PIL import Image

from app import company_registry, osint, page_research, public_fetch, reverse_image, toolkit
from app.research import _stores, store
from plugins import research, source_research


def unpack(raw):
    return json.loads(raw.split("\n", 1)[1])


class SourceResearchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.ctx = SimpleNamespace(cfg={}, data_dir=Path(self.folder.name), tell_page=AsyncMock())
        self.db = store(self.ctx)
        self.case = self.db.put("investigation", {"title": "Sources"})["id"]

    async def asyncTearDown(self):
        _stores.pop(str(self.ctx.data_dir / "research.db")).close()
        self.folder.cleanup()

    async def test_public_fetch_pins_dns_and_rechecks_redirect(self):
        client = httpx.AsyncClient
        requests = []

        def respond(request):
            requests.append(request)
            return httpx.Response(302, headers={"location": "https://127.0.0.1/private"})

        with patch.object(public_fetch, "addresses", AsyncMock(return_value=[ipaddress.ip_address("8.8.8.8")])), \
                patch.object(public_fetch.httpx, "AsyncClient", lambda **kwargs: client(transport=httpx.MockTransport(respond), **kwargs)):
            with self.assertRaisesRegex(ValueError, "exclusively"):
                await public_fetch.fetch("https://example.com/a", 1000, lambda _: True)
        self.assertEqual(len(requests), 1)
        self.assertEqual(str(requests[0].url), "https://8.8.8.8/a")
        self.assertEqual(requests[0].headers["host"], "example.com")
        self.assertEqual(requests[0].extensions["sni_hostname"], "example.com")

    async def test_archive_compare_keeps_timestamped_evidence_for_both_captures(self):
        target = "https://example.com/pricing"
        old, new = "20200101000000", "20220102000000"

        async def index(endpoint, params):
            self.assertEqual(endpoint, page_research.CDX)
            self.assertEqual(params["url"], target)
            self.assertEqual(params["from"], params["to"])
            return [["timestamp", "original"], [params["from"], target]]

        async def replay(url, limit, accept_type, **kwargs):
            self.assertIn("id_/", str(url))
            self.assertFalse(kwargs["allow_redirect"](httpx.URL("https://example.com")))
            price = "$10" if old in str(url) else "$20"
            return str(url), "text/html", f"<main><p>Home</p><div id='price'>{price}</div></main>".encode(), "utf-8"

        with patch.object(osint, "request_json", side_effect=index), patch.object(public_fetch, "fetch", side_effect=replay):
            result = unpack(await source_research.web_archive({"action": "compare", "url": target,
                            "from_date": old, "to_date": new, "selector": "#price", "investigation": self.case}, self.ctx))
        self.assertEqual(result["status"], "ok")
        self.assertIn("-$10\n+$20", result["data"]["diff"]["unified_diff"])
        before, after = [self.db.get(id_) for id_ in result["evidence_ids"]]
        self.assertEqual(before["result"]["data"]["timestamp"], old)
        self.assertEqual(after["result"]["data"]["timestamp"], new)
        self.assertIn(new + "/", after["source_url"])
        self.assertNotIn("Home", before["excerpt"])

    async def test_page_watch_keeps_successful_baseline_and_links_evidence(self):
        target = "https://example.com/pricing"
        watch = unpack(await research.research_watch({"action": "create", "investigation": self.case, "provider": "webpage",
                              "target_type": "url", "target": target, "selector": "#price"}, self.ctx))

        async def check(result):
            job = research.enqueue(self.ctx, {**self.db.get(watch["id"]), "providers": "webpage"}, watch["id"])
            self.assertEqual(job["steps"][0]["selector"], "#price")
            with patch.object(page_research, "live_page", AsyncMock(return_value=result)) as read:
                await research.run_job(self.ctx, job)
                read.assert_awaited_once_with(target, "#price")
            return self.db.get(job["id"])["steps"][0]["evidence_id"]

        before = osint.source_result("webpage", target, target, "", {"title": "", "text": "Price $10"})
        before_id = await check(before)
        await check(osint.source_result("webpage", target, target, "Unavailable", status="error"))
        self.assertEqual(self.db.get(watch["id"])["baseline"], "Price $10")
        self.assertEqual(self.db.list("alert"), [])
        after_id = await check(dict(before, data={"title": "", "text": "Price $15"}))
        (alert,) = unpack(await research.research_watch({"action": "changes", "watch_id": watch["id"]}, self.ctx))
        self.assertEqual((alert["before_evidence_id"], alert["evidence_id"]), (before_id, after_id))
        self.assertIn("-Price $10\n+Price $15", alert["diff"]["unified_diff"])

    async def test_gleif_exact_registration_uses_cross_reference(self):
        row = {"attributes": {"lei": "254900KZR24L5GN8TE52", "ocid": "us_de/2268351",
                              "entity": {"legalName": {"name": "Example Company"}, "registeredAs": "2268351",
                                         "jurisdiction": "US-DE", "status": "ACTIVE"},
                              "registration": {"status": "LAPSED"}}}
        with patch.object(osint, "request_json", AsyncMock(return_value={"data": [row]})) as request:
            result = await company_registry.lookup(self.ctx, {"registration_number": "2268351", "jurisdiction": "us_de",
                                                               "provider": "gleif"})
        self.assertEqual(request.call_args.kwargs["params"]["filter[ocid]"], "us_de/2268351")
        (record,) = result["data"]
        self.assertEqual(record["registration_number"], "2268351")
        self.assertEqual((record["entity_status"], record["lei_registration_status"]), ("ACTIVE", "LAPSED"))

    async def test_opencorporates_exact_lookup_keeps_leading_zeros_and_omits_token(self):
        self.ctx.cfg["opencorporates_api_key"] = "test-registry-key"
        row = {"company": {"name": "Example Company", "jurisdiction_code": "gb", "company_number": "00123456",
                           "current_status": "Active", "registry_url": "https://find-and-update.company-information.service.gov.uk/company/00123456"}}
        with patch.object(osint, "request_json", AsyncMock(return_value={"results": row})) as request:
            result = await company_registry.lookup(self.ctx, {"registration_number": "00123456", "jurisdiction": "gb"})
        request.assert_awaited_once_with(company_registry.OPEN + "/companies/gb/00123456", params={"api_token": "test-registry-key"})
        self.assertEqual(result["data"][0]["registration_number"], "00123456")
        self.assertIn("company-information.service.gov.uk", result["data"][0]["registry_url"])
        self.assertNotIn("test-registry-key", json.dumps(result))

    async def test_reverse_image_approval_and_clean_upload(self):
        risk = toolkit.registry["reverse_image_search"].risk
        self.assertIsNone(risk({"manual": True}, self.ctx))
        self.assertIn("paid", risk({"attachment": 1}, self.ctx))
        original = io.BytesIO()
        exif = Image.Exif()
        exif[270] = "Original metadata"
        Image.new("RGB", (8, 8), "red").save(original, "JPEG", exif=exif)
        self.ctx.cfg["tineye_api_key"] = "fake-token"
        client = httpx.AsyncClient

        def respond(request):
            self.assertEqual(request.method, "POST")
            self.assertEqual(str(request.url), reverse_image.SEARCH)
            self.assertEqual(request.headers["x-api-key"], "fake-token")
            self.assertNotIn(b"Original metadata", request.content)
            self.assertIn(b'name="image_upload"; filename="image.jpg"', request.content)
            return httpx.Response(200, json={"code": 200, "results": {"matches": [{"domain": "example.com",
                                  "backlinks": [{"backlink": "https://example.com/photo", "crawl_date": "2025-01-01"}]}]}})

        with patch.object(reverse_image.httpx, "AsyncClient", lambda **kwargs: client(transport=httpx.MockTransport(respond), **kwargs)):
            report = await reverse_image.lookup(self.ctx, image_data=original.getvalue())
        self.assertEqual(report["data"][0]["pages"][0]["crawl_date"], "2025-01-01")
        self.assertNotIn("fake-token", json.dumps(report))


if __name__ == "__main__":
    unittest.main()
