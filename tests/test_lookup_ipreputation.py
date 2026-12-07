"""Offline checks for !ipreputation (app/lookups/ipreputation.py)."""
import asyncio
import datetime as dt
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.lookups import common, ipreputation
from app.lookups.common import LookupError_

RECENT = (dt.date.today() - dt.timedelta(days=20)).isoformat()
OLD = "2017-10-14"


def feed(last):
    return {"firstseen": "2020-01-01", "lastseen": last}


ISC_BAD = {"ip": {"number": "91.191.209.198", "count": None, "attacks": None, "comment": None, "maxrisk": None,
                  "as": 57509, "asname": "LL-INVESTMENT-LTD", "ascountry": "BG",
                  "threatfeeds": {"blocklistde443": feed(RECENT), "blocklistde80": feed(RECENT),
                                  "ciarmy": feed(RECENT), "myip": feed(RECENT)}}}
ISC_TOR = {"ip": {"number": "185.220.101.9", "as": 60729, "asname": "ZWIEBELFREUN", "ascountry": "DE",
                  "threatfeeds": {"alltor": feed(RECENT), "talos": feed(RECENT), "torexit": feed(RECENT)}}}
ISC_SHODAN = {"ip": {"number": "71.6.135.131", "comment": "ShodanIO Scanner performing internet wide scans",
                     "maxrisk": 10, "as": 10439, "asname": "CARINET", "ascountry": "US",
                     "threatfeeds": {"ciarmy": feed(RECENT), "shodan": feed(RECENT), "webiron": feed(RECENT)}}}
ISC_GOOGLE = {"ip": {"number": "8.8.8.8", "comment": "Google public recursive name server", "maxrisk": 0,
                     "as": 15169, "asname": "GOOGLE", "ascountry": "US",
                     "threatfeeds": {"openresolver": feed(RECENT), "mastodon": feed(RECENT)}}}
ISC_EMPTY = {"ip": {"number": "1.1.1.1", "comment": None, "maxrisk": None, "as": 13335,
                    "asname": "CLOUDFLARENET", "ascountry": "US"}}
ISC_OLD = {"ip": {"number": "198.20.69.74", "threatfeeds": {"ciarmy": feed(OLD), "openbl_ftp": feed(OLD)}}}
IDB = {"ip": "91.191.209.198", "ports": [22, 80, 443], "tags": ["scanner"], "vulns": ["CVE-2024-1", "CVE-2024-2"],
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


def run(ip, table, ctx=None):
    with patch.object(ipreputation, "key", lambda cfg, name: ""), \
            patch.object(ipreputation, "get_json", by_url(table)):
        return asyncio.run(ipreputation.report(ip, ctx))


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

    def test_no_paid_service_is_called(self):
        fake = AsyncMock(side_effect=by_url({"isc.sans.edu": ISC_EMPTY, "internetdb": 404}))
        with patch.object(ipreputation, "key", lambda cfg, name: ""), patch.object(ipreputation, "get_json", fake):
            asyncio.run(ipreputation.report("1.1.1.1"))
        urls = [c.args[0] for c in fake.call_args_list]
        self.assertEqual(len(urls), 2)
        self.assertFalse(any("greynoise" in u for u in urls))
        self.assertTrue(all("headers" not in c.kwargs or not c.kwargs["headers"] for c in fake.call_args_list))

    def test_report_with_key(self):
        ctx = SimpleNamespace(cfg={"abuseipdb_api_key": "SECRETKEY123"}, data_dir=None)
        fake = AsyncMock(side_effect=by_url({"isc.sans.edu": ISC_BAD, "internetdb": IDB, "abuseipdb": ABUSE}))
        with patch.object(ipreputation, "get_json", fake), patch.dict(common.os.environ, {}, clear=False):
            text = asyncio.run(ipreputation.report("91.191.209.198", ctx))
        self.assertIn("SANS ISC DShield:", text)
        self.assertIn("Blocklists: blocklistde, ciarmy", text)
        self.assertIn("Network: LL-INVESTMENT-LTD (AS57509) BG", text)
        self.assertIn("Other feeds: myip", text)
        self.assertIn("Details: https://isc.sans.edu/ipinfo/91.191.209.198", text)
        self.assertIn("Open ports: 22, 80, 443", text)
        self.assertIn("Known CVEs: 2", text)
        self.assertIn("confidence of abuse 100%, 42 reports", text)
        self.assertIn("Verdict: reported as malicious", text)
        self.assertNotIn("SECRETKEY123", text)
        abuse_call = [c for c in fake.call_args_list if "abuseipdb" in c.args[0]][0]
        self.assertEqual(abuse_call.kwargs["headers"], {"Key": "SECRETKEY123"})
        self.assertTrue(text.splitlines()[-1].startswith("Source: SANS ISC DShield"))
        self.assertTrue(plain(text) and len(text) <= 1900)

    def test_tor_exit(self):
        text = run("185.220.101.9", {"isc.sans.edu": ISC_TOR, "internetdb": 404})
        self.assertIn(f"Tor exit: yes, last seen {RECENT}", text)
        self.assertNotIn("alltor", text)
        self.assertIn("Verdict: a Tor exit node, also on abuse blocklists;", text)

    def test_research_scanner_beats_blocklists(self):
        text = run("71.6.135.131", {"isc.sans.edu": ISC_SHODAN, "internetdb": IDB})
        self.assertIn("Research scanner: Shodan", text)
        self.assertIn("Verdict: a known research scanner (Shodan)", text)

    def test_benign_service(self):
        text = run("8.8.8.8", {"isc.sans.edu": ISC_GOOGLE, "internetdb": 404})
        self.assertIn("Known as: Google public recursive name server", text)
        self.assertIn("Shodan InternetDB: no data", text)
        self.assertIn("AbuseIPDB: not configured (abuseipdb.key).", text)
        self.assertIn("Verdict: known benign service.", text)

    def test_old_listings_are_not_malicious(self):
        text = run("198.20.69.74", {"isc.sans.edu": ISC_OLD, "internetdb": 404})
        self.assertIn("Older blocklists (over a year): ciarmy, openbl_ftp", text)
        self.assertNotIn("Blocklists:", text)
        self.assertIn("Verdict: has some old or low-confidence abuse reports.", text)

    def test_nothing_found(self):
        text = run("1.1.1.1", {"isc.sans.edu": ISC_EMPTY, "internetdb": 404})
        self.assertIn("SANS ISC DShield: on no threat feeds and no sensor reports.", text)
        self.assertIn("no reports found in these sources (not proof it is clean)", text)

    def test_service_error_message(self):
        text = run("1.1.1.1", {"isc.sans.edu": {"error": "bad IP address"}, "internetdb": 404})
        self.assertIn("SANS ISC DShield: unavailable (The service said: bad IP address)", text)

    def test_one_source_failing_leaves_the_others(self):
        table = {"isc.sans.edu": LookupError_("The service is rate limiting lookups right now; try again later."),
                 "internetdb": IDB}
        text = run("185.220.101.9", table)
        self.assertIn("SANS ISC DShield: unavailable (The service is rate limiting", text)
        self.assertIn("Open ports: 22, 80, 443", text)
        self.assertIn("Verdict: seen scanning the internet.", text)

    def test_all_failing(self):
        with patch.object(ipreputation, "key", lambda cfg, name: ""), \
                patch.object(ipreputation, "get_json", AsyncMock(side_effect=TimeoutError())):
            text = asyncio.run(ipreputation.report("1.1.1.1"))
        self.assertIn("SANS ISC DShield: unavailable (timed out)", text)
        self.assertIn("Verdict: none, the sources could not be reached.", text)

    def test_failure_is_one_line(self):
        with patch.object(ipreputation, "normalize", side_effect=RuntimeError("boom")):
            self.assertEqual(asyncio.run(ipreputation.report("1.1.1.1")),
                             "The IP reputation lookup failed: boom. Try again in a moment.")


if __name__ == "__main__":
    unittest.main()
