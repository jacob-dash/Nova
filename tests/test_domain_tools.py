"""Run with python -m unittest discover -s tests."""
import json
import unittest
from unittest.mock import AsyncMock, patch

import httpx

from app import web
from plugins import domain_tools as domain


class DomainToolsTests(unittest.IsolatedAsyncioTestCase):
    def test_domain_validation(self):
        self.assertEqual(domain._domain("https://EXAMPLE.com/path"), "example.com")
        self.assertEqual(domain._domain("bücher.de."), "xn--bcher-kva.de")
        for invalid in ("127.0.0.1", "localhost", "bad_domain.com", "-bad.com",
                        "https://user:password@example.com", "example.com/path", ""):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                domain._domain(invalid)

    def _sources(self, **outcomes):
        """Every subdomain source replaced: a list of names, or an exception."""
        def fake(value):
            async def fetch(domain):
                if isinstance(value, BaseException):
                    raise value
                return value, "https://source.example/"
            return fetch
        sources = {name: fake(outcomes.get(name, [])) for name in domain.SUBDOMAIN_SOURCES}
        return patch.dict(domain.SUBDOMAIN_SOURCES, sources)

    async def test_sources_merge_with_scope_deduplication_and_wildcards(self):
        with self._sources(**{"crt.sh": ["api.example.com", "API.EXAMPLE.COM", "*.example.com", "example.com",
                                         "otherexample.com", "api.other.com", "bad_.example.com"],
                              "RapidDNS": ["api.example.com", "mail.example.com"]}):
            result = await domain.find_subdomains({"domain": "example.com"}, None)
        self.assertIn("3 unique (1 seen by more than one source)", result)
        self.assertIn("*.example.com\napi.example.com\nmail.example.com", result)
        self.assertNotIn("api.other.com", result)
        self.assertIn("not checked for current DNS", result)
        self.assertIn("RapidDNS: 2 names", result)

    async def test_failed_sources_are_named_and_others_still_count(self):
        with self._sources(**{"crt.sh": web.WebError("HTTP 502"), "HackerTarget": TimeoutError(),
                              "CertSpotter": ["archive.spherein.space", "other.space"]}):
            result = await domain.find_subdomains({"domain": "spherein.space"}, None)
        self.assertIn("archive.spherein.space", result)
        self.assertNotIn("other.space\n", result)
        self.assertIn("crt.sh: unavailable (HTTP 502)", result)
        self.assertIn("HackerTarget: unavailable (no answer within", result)

    async def test_empty_sources_do_not_claim_no_subdomains(self):
        with self._sources():
            result = await domain.find_subdomains({"domain": "example.com"}, None)
        self.assertIn("does not prove", result)

    async def test_all_sources_failing_is_not_reported_as_empty_result(self):
        with self._sources(**{name: web.WebError("busy") for name in domain.SUBDOMAIN_SOURCES}):
            result = await domain.find_subdomains({"domain": "spherein.space"}, None)
        self.assertIn("subdomain sources are unavailable", result)
        self.assertNotIn("0 unique", result)

    async def test_hackertarget_rate_limit_text_is_an_error(self):
        with patch.object(web, "_get", AsyncMock(return_value=(200, "text/plain", "API count exceeded",
                                                               "https://api.hackertarget.com/"))):
            with self.assertRaises(web.WebError):
                await domain._hackertarget("spherein.space")

    async def test_rapiddns_block_page_is_an_error_not_zero_names(self):
        with patch.object(web, "_get", AsyncMock(return_value=(200, "text/html", "<html>Just a moment</html>",
                                                               "https://rapiddns.io/"))):
            with self.assertRaises(web.WebError):
                await domain._rapiddns("example.com")
        page = "<title>RapidDNS</title><td>a.example.com</td><td>b.example.com.evil.net</td>"
        with patch.object(web, "_get", AsyncMock(return_value=(200, "text/html", page, "https://rapiddns.io/"))):
            names, _ = await domain._rapiddns("example.com")
        self.assertEqual(names, ["a.example.com"])

    async def _map(self, dns, internetdb=None, **args):
        """Run map_domain_hosts against fake DoH and InternetDB answers."""
        def handler(request):
            if request.url.host == "cloudflare-dns.com":
                name, kind = request.url.params["name"], request.url.params["type"]
                if name.startswith("nova-"):
                    name = "*random*"
                status, answers = dns.get((name, kind), dns.get(name, (3, [])))
                return httpx.Response(200, json={"Status": status, "Answer": [
                    {"type": t, "data": d} for t, d in answers]})
            address = request.url.path.strip("/")
            data = (internetdb or {}).get(address)
            return httpx.Response(200, json=data) if data else httpx.Response(404, json={"detail": "none"})
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        with patch.object(domain.httpx, "AsyncClient", return_value=client):
            return await domain.map_domain_hosts({"domain": "example.com", **args}, None)

    async def test_host_map_groups_flags_dangling_and_private(self):
        dns = {
            ("example.com", "A"): (0, [(1, "93.184.216.34")]),
            ("www.example.com", "A"): (0, [(5, "example.com."), (1, "93.184.216.34")]),
            ("shop.example.com", "A"): (3, [(5, "gone-store.myshopify.com.")]),
            ("vpn.example.com", "A"): (0, [(1, "10.0.0.5")]),
            ("old.example.com", "A"): (3, []),
        }
        seen = {"93.184.216.34": {"ip": "93.184.216.34", "ports": [80, 443], "tags": ["cdn"],
                                  "vulns": ["CVE-1", "CVE-2"], "hostnames": ["edge.example.net"]}}
        result = await self._map(dns, seen, hosts="example.com www.example.com shop.example.com, "
                                                  "vpn.example.com old.example.com evil.com")
        self.assertIn("3 resolve now, 1 do not, 1 dangling CNAMEs", result)
        self.assertIn("shop.example.com -> gone-store.myshopify.com (Shopify): target does not exist", result)
        self.assertIn("example.com, www.example.com\n    93.184.216.34 [ports 80,443; tags cdn; "
                      "2 CVEs listed (unverified); also named edge.example.net]", result)
        self.assertIn("10.0.0.5 [private/reserved address", result)
        self.assertIn("Do not resolve now (1): old.example.com", result)
        self.assertIn("Ignored (not under example.com): evil.com", result)
        self.assertNotIn("Wildcard DNS", result)
        self.assertNotIn("nova-", result)

    async def test_host_map_reports_wildcard_dns(self):
        dns = {("*random*", "A"): (0, [(1, "1.2.3.4")]), ("a.example.com", "A"): (0, [(1, "1.2.3.4")])}
        result = await self._map(dns, hosts="a.example.com", exposure=False)
        self.assertIn("Wildcard DNS: a random name under example.com resolves to 1.2.3.4", result)
        self.assertIn("a.example.com [wildcard answer]", result)
        self.assertNotIn("InternetDB", result)

    async def test_host_map_discovers_when_no_hosts_given(self):
        dns = {("api.example.com", "A"): (0, [(1, "8.8.8.8")])}
        with self._sources(**{"crt.sh": ["api.example.com", "*.example.com"], "RapidDNS": ["api.example.com"]}):
            result = await self._map(dns)
        self.assertIn("2 names from 7 of 7 passive sources", result)
        self.assertIn("api.example.com\n    8.8.8.8 [InternetDB: no observations]", result)

    async def test_host_map_rejects_foreign_only_hosts(self):
        result = await domain.map_domain_hosts({"domain": "example.com", "hosts": "evil.com"}, None)
        self.assertIn("None of the given hosts", result)

    def test_takeover_service_suffix_match(self):
        self.assertEqual(domain._service("x.s3.amazonaws.com."), "AWS (S3/Elastic Beanstalk)")
        self.assertIsNone(domain._service("notamazonaws.com"))

    async def test_rdap_preserves_dates_contacts_and_redaction(self):
        record = {"ldhName": "EXAMPLE.COM", "events": [{"eventAction": "expiration",
                   "eventDate": "2030-01-01T00:00:00Z"}], "entities": [{"roles": ["registrar"]}],
                  "redacted": [{"reason": "privacy"}]}
        answer = (200, "application/rdap+json", json.dumps(record), "https://registry.example/")
        with patch.object(web, "_get", AsyncMock(return_value=answer)) as get:
            result = await domain.whois_lookup({"domain": "example.com"}, None)
        self.assertEqual(get.await_args.args[0], "https://rdap.org/domain/example.com")
        self.assertIn("2030-01-01", result)
        self.assertIn('"registrar"', result)
        self.assertIn('"privacy"', result)
        self.assertIn("Source: https://registry.example/", result)
        gone = (404, "application/json", "{}", "https://registry.example/domain/example.com")
        with patch.object(web, "_get", AsyncMock(return_value=gone)):
            result = await domain.whois_lookup({"domain": "example.com"}, None)
        self.assertIn("Lookup failed: No public record was found", result)

    async def _expand(self, handler, url="https://short.example/start", guard=None):
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        guard = guard or AsyncMock()
        with patch.object(domain.httpx, "AsyncClient", return_value=client), \
                patch.object(web, "_check_public", guard):
            return await domain.expand_url({"url": url}, None), guard

    async def test_relative_redirect_and_final_status(self):
        def handler(request):
            if request.url.path == "/start":
                return httpx.Response(302, headers={"location": "/destination"})
            return httpx.Response(200)
        result, guard = await self._expand(handler)
        self.assertIn("Final URL: https://short.example/destination", result)
        self.assertEqual(guard.await_count, 2)

    async def test_private_redirect_blocked_before_request(self):
        requests = []
        def handler(request):
            requests.append(str(request.url))
            return httpx.Response(302, headers={"location": "http://127.0.0.1/secret"})
        guard = AsyncMock(side_effect=[None, web.WebError("local network blocked")])
        result, _ = await self._expand(handler, guard=guard)
        self.assertEqual(len(requests), 1)
        self.assertIn("local network blocked", result)
        self.assertNotIn("Final URL:", result)

    async def test_redirect_loop(self):
        result, _ = await self._expand(lambda request: httpx.Response(302, headers={"location": "/start"}))
        self.assertIn("Redirect loop", result)
        self.assertNotIn("Final URL:", result)

    async def test_redirect_limit(self):
        result, _ = await self._expand(lambda request: httpx.Response(
            302, headers={"location": str(request.url) + "x"}))
        self.assertIn("Stopped after 10 redirects", result)

    async def test_json_service_errors(self):
        for status, body, message in ((429, "", "HTTP 429"), (404, "", "No public record"),
                                      (200, "<html>busy</html>", "invalid or oversized JSON")):
            with self.subTest(status=status), patch.object(web, "_get", AsyncMock(
                    return_value=(status, "application/json", body, "https://service.example/"))):
                with self.assertRaisesRegex(web.WebError, message):
                    await domain._json("https://service.example/")

    async def test_actual_public_guard_rejects_private_addresses(self):
        for url in ("http://127.0.0.1/", "http://[::1]/", "file:///etc/passwd"):
            with self.subTest(url=url), self.assertRaises(web.WebError):
                await web._check_public(url)


if __name__ == "__main__":
    unittest.main()
