"""subdomain_scan (plugins/subdomain_finder.py) against a made-up API gateway on this machine."""
import asyncio
import json
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app import llm, taint, tool_families, toolkit, tools  # noqa: F401 (llm loads the plugins)

TOOL = toolkit.registry["subdomain_scan"].handler
PLUGIN = TOOL.__globals__   # the loader keeps no module to import

URL = PLUGIN["SITE"] + "2026-12-25T02-31-07Z/example.com"
HEAD = {"id": 7, "domain": "example.com", "url": URL}
DONE = {**HEAD, "status": "done", "counts": {"found": 2, "resolving": 1, "unique_ips": 1, "cloudflare_on": 1, "cloudflare_off": 0},
        "sources": [{"id": "crtsh", "name": "crt.sh", "state": "failed", "note": "is overloaded or down (HTTP 502)"}],
        "wildcard_certificates": ["example.com"], "wildcard_dns": [], "notes": [], "total": 9,
        "subdomains": [{"name": "www.example.com", "state": "up", "ips": ["104.16.1.1"], "cloudflare": True},
                       {"name": "old.example.com", "state": "none", "ips": [], "cloudflare": None}]}


class ScanTests(unittest.TestCase):
    def setUp(self):
        self.seen, self.answers = [], []
        test = self

        class Gateway(BaseHTTPRequestHandler):
            def answer(self):
                body = self.rfile.read(int(self.headers.get("content-length") or 0))
                test.seen.append((self.command, self.path, dict(self.headers), json.loads(body) if body else None))
                status, data = test.answers.pop(0)
                out = json.dumps(data).encode()
                self.send_response(status)
                self.send_header("content-length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)
            do_GET = do_POST = answer

            def log_message(self, *a):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Gateway)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.dir = tempfile.TemporaryDirectory()
        key = Path(self.dir.name) / "k"
        key.write_text("sph_" + "a" * 32 + "\n", encoding="utf-8")
        self.ctx = SimpleNamespace(cfg={"subdomainfinder_key_file": str(key),
                                        "subdomainfinder_api_url": f"http://127.0.0.1:{self.server.server_port}"})

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.dir.cleanup()

    def run_tool(self, **args):
        with patch.dict(PLUGIN, EVERY=0.01, WAIT=0.05):
            return asyncio.run(TOOL(args, self.ctx))

    def test_starts_waits_and_gives_the_link(self):
        self.answers = [(200, {**HEAD, "status": "waiting"}), (200, {**HEAD, "status": "running"}), (200, DONE)]
        text = self.run_tool(domain="example.com", common_names=True)
        method, path, headers, body = self.seen[0]
        self.assertEqual((method, path, body), ("POST", "/v1/subdomains/scans",
                         {"domain": "example.com", "wordlist": True, "private": False, "fresh": False}))
        self.assertEqual(headers["host"], "api.spherein.space")
        self.assertTrue(headers["authorization"].startswith("Bearer sph_"))
        for part in (f"Page: {URL}", "Found 2 names", "No answer from: crt.sh", "HTTP 502", "wildcard certificate",
                     "first 2 of 9", "www.example.com | 104.16.1.1 | Cloudflare", "old.example.com | no address"):
            self.assertIn(part, text)
        self.assertNotIn("sph_", text)

    def test_a_long_scan_is_not_waited_for_for_ever(self):
        self.answers = [(200, {**HEAD, "status": "waiting"})] + [(200, {**HEAD, "status": "running", "progress": {"step": "dns", "names": 4}})] * 50
        text = self.run_tool(domain="example.com")
        self.assertIn("Still running (dns, 4 names so far)", text)
        self.assertIn("scan_id 7", text)

    def test_reads_an_earlier_scan_without_starting_one(self):
        self.answers = [(200, DONE)]
        self.assertIn(URL, self.run_tool(scan_id=7))
        self.assertEqual([s[0] for s in self.seen], ["GET"])

    def test_says_why_there_is_none(self):
        self.answers = [(429, {"error": {"code": "rate_limited", "message": "Subdomain scans are limited to 20 an hour per key."}})]
        self.assertIn("20 an hour", self.run_tool(domain="example.com"))
        for bad in ("10.77.0.1", "localhost", "", "http://a:b@example.com"):
            self.assertIn("No scan result", self.run_tool(domain=bad))
        self.assertEqual(len(self.seen), 1, "bad input never leaves her")
        self.ctx.cfg["subdomainfinder_key_file"] = ""
        self.assertIn("API keys", self.run_tool(domain="example.com"))
        self.ctx.cfg["subdomainfinder_api_url"] = "http://evil.test"
        self.assertIn("local address", self.run_tool(domain="example.com"))

    def test_a_link_elsewhere_is_not_passed_on(self):
        self.answers = [(200, {**DONE, "url": "https://evil.test/x"})]
        self.assertNotIn("evil.test", self.run_tool(scan_id=7))

    def test_sorted_and_on_demand(self):
        self.assertIn("subdomain_scan", tools.ON_DEMAND)
        self.assertIn("subdomain_scan", taint.SOURCES)
        self.assertIn("subdomain_scan", taint.HARMLESS)
        self.assertEqual(taint.OUTBOUND["subdomain_scan"], ("domain",))
        self.assertEqual(tool_families.group_of("subdomain_finder.py"), "OSINT, people and domains")


if __name__ == "__main__":
    unittest.main()
