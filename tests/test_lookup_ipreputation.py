"""Offline checks for !ipreputation (app/lookups/ipreputation.py)."""
import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.lookups import common, ipreputation
from app.lookups.common import LookupError_

SCANNER = {"ip": "185.220.101.9", "noise": True, "riot": False, "classification": "malicious",
           "name": "unknown", "last_seen": "2026-12-01", "link": "https://viz.greynoise.io/ip/185.220.101.9"}
IDB = {"ip": "185.220.101.9", "ports": [22, 80, 443], "tags": ["scanner"], "vulns": ["CVE-2024-1", "CVE-2024-2"],
       "hostnames": ["scan.example.net"]}
ABUSE = {"data": {"abuseConfidenceScore": 100, "totalReports": 42, "lastReportedAt": "2026-12-02T10:00:00+00:00",
                  "usageType": "Data Center/Web Hosting/Transit", "isp": "Example Hosting", "domain": "example.net",
                  "isTor": False}}


def plain(text):
    return all(ch == "\n" or (ch.isprintable() and ord(ch) < 0x2000) for ch in text)


def by_url(table):
    async def fake(url, headers=None, params=None, missing=None, **kw):
        for part, answer in table.items():
            if part in url:
                if isinstance(answer, BaseException):
                    raise answer
                return missing if answer == 404 else answer
        raise AssertionError(url)
    return fake


class IpReputationTest(unittest.TestCase):
    def test_refuses_bad_input_without_network(self):
        with patch.object(ipreputation, "get_json", AsyncMock()) as called:
            for text in ("", "8.8.8.8 1.1.1.1", "not-an-ip"):
                self.assertIn("!ipreputation", asyncio.run(ipreputation.report(text)))
            for text in ("192.168.1.1", "127.0.0.1", "10.0.0.5"):
                answer = asyncio.run(ipreputation.report(text))
                self.assertIn("Nothing was looked up", answer)
                self.assertNotIn("geolocation", answer)
            called.assert_not_called()

    def test_report_with_key(self):
        ctx = SimpleNamespace(cfg={"abuseipdb_api_key": "SECRETKEY123"}, data_dir=None)
        fake = AsyncMock(side_effect=by_url({"greynoise": SCANNER, "internetdb": IDB, "abuseipdb": ABUSE}))
        with patch.object(ipreputation, "get_json", fake), patch.dict(common.os.environ, {}, clear=False):
            text = asyncio.run(ipreputation.report("185.220.101.9", ctx))
        self.assertIn("GreyNoise: seen scanning the internet", text)
        self.assertIn("Classification: malicious", text)
        self.assertIn("Open ports: 22, 80, 443", text)
        self.assertIn("Known CVEs: 2", text)
        self.assertIn("confidence of abuse 100%, 42 reports", text)
        self.assertIn("Verdict: reported as malicious", text)
        self.assertNotIn("SECRETKEY123", text)
        abuse_call = [c for c in fake.call_args_list if "abuseipdb" in c.args[0]][0]
        self.assertEqual(abuse_call.kwargs["headers"], {"Key": "SECRETKEY123"})
        self.assertTrue(text.splitlines()[-1].startswith("Source: "))
        self.assertTrue(plain(text) and len(text) <= 1900)

    def test_benign_service(self):
        grey = {"noise": False, "riot": True, "classification": "benign", "name": "Google Public DNS"}
        with patch.object(ipreputation, "key", lambda cfg, name: ""), \
                patch.object(ipreputation, "get_json", by_url({"greynoise": grey, "internetdb": 404})):
            text = asyncio.run(ipreputation.report("8.8.8.8"))
        self.assertIn("Name: Google Public DNS", text)
        self.assertIn("Shodan InternetDB: no data", text)
        self.assertIn("AbuseIPDB: not configured (abuseipdb.key).", text)
        self.assertIn("Verdict: known benign service.", text)

    def test_nothing_found(self):
        with patch.object(ipreputation, "key", lambda cfg, name: ""), \
                patch.object(ipreputation, "get_json", by_url({"greynoise": 404, "internetdb": 404})):
            text = asyncio.run(ipreputation.report("1.1.1.1"))
        self.assertIn("GreyNoise: not seen", text)
        self.assertIn("no reports found in these sources (not proof it is clean)", text)

    def test_one_source_failing_leaves_the_others(self):
        table = {"greynoise": LookupError_("The service is rate limiting lookups right now; try again later."),
                 "internetdb": IDB}
        with patch.object(ipreputation, "key", lambda cfg, name: ""), \
                patch.object(ipreputation, "get_json", by_url(table)):
            text = asyncio.run(ipreputation.report("185.220.101.9"))
        self.assertIn("GreyNoise: unavailable (The service is rate limiting", text)
        self.assertIn("Open ports: 22, 80, 443", text)
        self.assertIn("Verdict: seen scanning the internet.", text)

    def test_all_failing(self):
        with patch.object(ipreputation, "key", lambda cfg, name: ""), \
                patch.object(ipreputation, "get_json", AsyncMock(side_effect=TimeoutError())):
            text = asyncio.run(ipreputation.report("1.1.1.1"))
        self.assertIn("GreyNoise: unavailable (timed out)", text)
        self.assertIn("Verdict: none, the sources could not be reached.", text)

    def test_failure_is_one_line(self):
        with patch.object(ipreputation, "normalize", side_effect=RuntimeError("boom")):
            self.assertEqual(asyncio.run(ipreputation.report("1.1.1.1")),
                             "The IP reputation lookup failed: boom. Try again in a moment.")


if __name__ == "__main__":
    unittest.main()
