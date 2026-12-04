"""Offline checks for !urlsafety (app/lookups/urlsafety.py)."""
import asyncio
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.lookups import urlsafety
from app.lookups.common import LookupError_

FEED = "# comment\nhttps://Evil.example/login/\nhttp://phish.example.net/a?b=1\nhttps://phish.example.net/other\n"


def plain(text):
    return all(ch == "\n" or (ch.isprintable() and ord(ch) < 0x2000) for ch in text)


class UrlSafetyTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.ctx = SimpleNamespace(cfg={}, data_dir=self.dir.name)
        self.keys = patch.object(urlsafety, "key", lambda cfg, name: "")
        self.keys.start()

    def tearDown(self):
        self.keys.stop()
        self.dir.cleanup()

    def run_report(self, text, ctx=None):
        return asyncio.run(urlsafety.report(text, ctx or self.ctx))

    def test_refuses_bad_input_without_network(self):
        with patch.object(urlsafety, "download", AsyncMock()) as down, \
                patch.object(urlsafety, "get_json", AsyncMock()) as api:
            for text in ("", "example.com", "ftp://example.com/x", "javascript:alert(1)",
                         "https://a.example https://b.example", "http://"):
                self.assertIn("!urlsafety", self.run_report(text))
            down.assert_not_called()
            api.assert_not_called()

    def test_normalize(self):
        self.assertEqual(urlsafety.norm("HTTPS://Evil.Example:443/Login/#x"), "https://evil.example/Login")
        self.assertEqual(urlsafety.norm("http://a.example:8080/"), "http://a.example:8080")

    def test_listed_on_openphish_and_cached(self):
        with patch.object(urlsafety, "download", AsyncMock(return_value=FEED)) as down:
            text = self.run_report("<https://evil.example/login>")
            again = self.run_report("https://evil.example/login")
        self.assertEqual(down.await_count, 1)          # second answer came from the cache
        self.assertTrue((Path(self.dir.name) / "lookups" / "openphish.txt").exists())
        self.assertIn("OpenPhish: listed.", text)
        self.assertIn("URLhaus: not configured", text)
        self.assertIn("Google Safe Browsing: not configured (safebrowsing.key).", text)
        self.assertIn("Listed as malicious by: OpenPhish", text)
        self.assertEqual(text, again)
        self.assertTrue(text.splitlines()[-1].startswith("Source: "))
        self.assertTrue(plain(text) and len(text) <= 1900)

    def test_host_match_and_not_listed(self):
        with patch.object(urlsafety, "download", AsyncMock(return_value=FEED)):
            host = self.run_report("https://phish.example.net/new")
            clean = self.run_report("https://example.com/")
        self.assertIn("not listed, but 2 other URL(s) on the same host", host)
        self.assertIn("Not on these lists. That is not proof it is safe.", host)
        self.assertIn("OpenPhish: not listed.", clean)
        self.assertIn("Not on these lists. That is not proof it is safe.", clean)

    def test_stale_cache_used_when_download_fails(self):
        folder = Path(self.dir.name) / "lookups"
        folder.mkdir()
        cached = folder / "openphish.txt"
        cached.write_text(FEED, encoding="utf-8")
        old = time.time() - 7200
        os.utime(cached, (old, old))
        with patch.object(urlsafety, "download", AsyncMock(side_effect=LookupError_("HTTP 503"))):
            text = self.run_report("https://evil.example/login/")
        self.assertIn("OpenPhish: listed (from an older saved copy", text)

    def test_keyed_sources_and_key_never_shown(self):
        keys = {"urlhaus": "HAUSKEY999", "safebrowsing": "SBKEY777"}
        haus = {"query_status": "ok", "threat": "malware_download", "url_status": "online",
                "date_added": "2026-11-30 10:00:00 UTC", "tags": ["elf", "mirai"]}
        sb_error = LookupError_("The service refused access (a missing or wrong API key, or a blocked request). "
                                "url=https://safebrowsing.googleapis.com/v4/threatMatches:find?key=SBKEY777")

        async def fake(url, method="GET", data=None, headers=None, params=None, json_body=None, **kw):
            if "urlhaus" in url:
                self.assertEqual(headers, {"Auth-Key": "HAUSKEY999"})
                return haus
            raise sb_error
        with patch.object(urlsafety, "key", lambda cfg, name: keys.get(name, "")), \
                patch.object(urlsafety, "get_json", fake), \
                patch.object(urlsafety, "download", AsyncMock(return_value="")):
            text = self.run_report("http://198.51.100.7/bins/x86")
        self.assertIn("URLhaus: listed (threat malware_download, status online, added 2026-11-30", text)
        self.assertIn("Google Safe Browsing: unavailable", text)
        self.assertNotIn("SBKEY777", text)
        self.assertNotIn("HAUSKEY999", text)
        self.assertIn("Listed as malicious by: URLhaus", text)

    def test_safebrowsing_match(self):
        matches = {"matches": [{"threatType": "SOCIAL_ENGINEERING", "platformType": "ANY_PLATFORM"}]}
        with patch.object(urlsafety, "key", lambda cfg, name: "K" if name == "safebrowsing" else ""), \
                patch.object(urlsafety, "get_json", AsyncMock(return_value=matches)), \
                patch.object(urlsafety, "download", AsyncMock(return_value="")):
            text = self.run_report("https://phish.example/")
        self.assertIn("Google Safe Browsing: listed (social engineering).", text)

    def test_cache_dir_without_ctx(self):
        self.assertEqual(urlsafety.cache_dir(None), Path(tempfile.gettempdir()) / "nova-lookups")

    def test_all_unavailable(self):
        with patch.object(urlsafety, "download", AsyncMock(side_effect=TimeoutError())):
            text = self.run_report("https://example.com/")
        self.assertIn("OpenPhish: unavailable (timed out).", text)
        self.assertIn("Verdict: none, no list could be checked.", text)

    def test_failure_is_one_line(self):
        with patch.object(urlsafety, "normalize_input", side_effect=RuntimeError("boom")):
            self.assertEqual(self.run_report("https://example.com/"),
                             "The URL safety check failed: boom. Try again in a moment.")


if __name__ == "__main__":
    unittest.main()
