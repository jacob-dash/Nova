"""Offline checks for !ipgeolocation (app/ipgeo.py and discord/lookup.py)."""
import importlib.util
import json
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from app import ipgeo

spec = importlib.util.spec_from_file_location(
    "nova_discord_lookup_ipgeo_test", Path(__file__).resolve().parents[1] / "discord" / "lookup.py")
lookup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lookup)

# What ipwho.is answered for the reference address, trimmed to the fields read.
OVH = {
    "ip": "192.99.92.129", "success": True, "type": "IPv4", "continent": "North America",
    "country": "Canada", "country_code": "CA", "region": "Quebec", "city": "Beauharnois-Salaberry",
    "latitude": 45.3151, "longitude": -73.8779, "postal": "J6N",
    "flag": {"emoji": "\U0001F1E8\U0001F1E6"},
    "connection": {"asn": 16276, "org": "OVH Hosting Inc.", "isp": "OVH SAS", "domain": "ovh.com"},
    "timezone": {"id": "America/Toronto", "abbr": "EST", "utc": "-05:00"},
}


def answers(record, status=200):
    body = record if isinstance(record, str) else json.dumps(record)
    return AsyncMock(return_value=(status, "application/json", body, "https://ipwho.is/x"))


def plain(text):
    """No emoji, no control characters but the line breaks."""
    return all(ch == "\n" or (ch.isprintable() and ord(ch) < 0x2000) for ch in text)


class IpGeolocationTests(unittest.IsolatedAsyncioTestCase):
    async def test_public_address_is_reported_as_plain_text(self):
        with patch.object(ipgeo.web, "_get", answers(OVH)) as get:
            text = await ipgeo.report(["192.99.92.129"])
        self.assertEqual(get.await_args.args[0], "https://ipwho.is/192.99.92.129")
        for line in ("IP geolocation for 192.99.92.129 (IPv4)", "Country: Canada (CA)", "Region: Quebec",
                     "City: Beauharnois-Salaberry", "Latitude, longitude: 45.3151, -73.8779", "Postal code: J6N",
                     "ISP: OVH SAS", "Organization: OVH Hosting Inc.", "ASN: AS16276",
                     "Timezone: America/Toronto (UTC -05:00)", "Source: ipwho.is"):
            self.assertIn(line, text.splitlines())
        self.assertIn("Approximate network location, not a person's location or identity.", text)
        self.assertIn("VPNs and proxies can change it.", text)
        self.assertLess(len(text), 2000)
        self.assertTrue(plain(text), text)

    async def test_ipv6_is_looked_up_in_its_short_form(self):
        with patch.object(ipgeo.web, "_get", answers(dict(OVH, ip="2001:4860:4860::8888"))) as get:
            text = await ipgeo.report(["2001:4860:4860:0:0:0:0:8888"])
        self.assertEqual(get.await_args.args[0], "https://ipwho.is/2001:4860:4860::8888")
        self.assertIn("IP geolocation for 2001:4860:4860::8888 (IPv6)", text)

    async def test_addresses_that_are_not_public_never_leave_the_machine(self):
        kinds = {
            "127.0.0.1": "loopback", "::1": "loopback", "10.1.2.3": "private", "172.16.0.9": "private",
            "192.168.1.1": "private", "fd00::1": "private", "::ffff:192.168.1.1": "private",
            "::ffff:127.0.0.1": "loopback", "169.254.10.10": "link-local", "fe80::1": "link-local",
            "100.64.0.1": "carrier-grade NAT", "224.0.0.1": "multicast", "ff02::1": "multicast",
            "0.0.0.0": "unspecified", "::": "unspecified", "240.0.0.1": "reserved",
            "255.255.255.255": "no geolocation", "192.0.2.1": "no geolocation", "2001:db8::1": "no geolocation",
        }
        with patch.object(ipgeo.web, "_get", AsyncMock()) as get:
            for ip, kind in kinds.items():
                text = await ipgeo.report([ip])
                self.assertIn(kind, text, ip)
                self.assertIn("Nothing was looked up", text, ip)
                self.assertNotIn("\n", text)
            get.assert_not_awaited()

    async def test_malformed_input_is_refused_without_a_lookup(self):
        bad = ["example.com", "8.8.8", "8.8.8.8.8", "256.1.1.1", "8.8.8.8/24", "8.8.8.8:53", "[2001:db8::1]",
               "fe80::1%eth0", "2001:4860:4860::8888%25x", "http://8.8.8.8", "8.8.8.8?x=1", "../admin", "1e3",
               "0x8.8.8.8", "08.8.8.8", "", " ", "\U0001F600", "8.8.8.8\n1.1.1.1", "x" * 600]
        with patch.object(ipgeo.web, "_get", AsyncMock()) as get:
            for value in bad:
                text = await ipgeo.report([value])
                self.assertIn("not a literal IPv4 or IPv6 address", text, repr(value))
                self.assertLess(len(text), 300)
                self.assertTrue(plain(text))
            for args in ([], ["8.8.8.8", "1.1.1.1"]):
                self.assertEqual(await ipgeo.report(args), ipgeo.USAGE)
            get.assert_not_awaited()

    async def test_service_errors_and_timeouts_are_one_plain_line(self):
        failures = [
            answers(OVH, status=429), answers({"success": False, "message": "Reserved range"}),
            answers("<html>not json</html>"), answers("[1, 2]"),
            AsyncMock(side_effect=httpx.ConnectError("connection refused")),
            AsyncMock(side_effect=ipgeo.web.WebError("That address is not on the public internet.")),
            AsyncMock(side_effect=OSError("network is unreachable")),
        ]
        for get in failures:
            with patch.object(ipgeo.web, "_get", get):
                text = await ipgeo.report(["8.8.8.8"])
            self.assertTrue(text.startswith("The IP lookup for 8.8.8.8 failed: "), text)
            self.assertNotIn("\n", text)
            self.assertNotIn("Traceback", text)
            self.assertLess(len(text), 300)
        with patch.object(ipgeo.web, "_get", AsyncMock(side_effect=TimeoutError())):
            self.assertIn("timed out", await ipgeo.report(["8.8.8.8"]))

    async def test_a_slow_service_is_given_up_on(self):
        async def never(*_):
            await ipgeo.asyncio.sleep(60)
        with patch.object(ipgeo, "SECONDS", 0.05), patch.object(ipgeo.web, "_get", never):
            self.assertIn("timed out", await ipgeo.report(["8.8.8.8"]))

    async def test_missing_and_hostile_fields_stay_short_plain_text(self):
        with patch.object(ipgeo.web, "_get", answers({"success": True})):
            text = await ipgeo.report(["8.8.8.8"])
        self.assertEqual(text.count(": unknown"), 9)
        hostile = dict(OVH, city="Sp\U0001F600rkle‍️ \x07Town\nSecond line", region="R" * 5000,
                       postal={"a": 1}, latitude="north", longitude=True,
                       connection={"asn": "AS64500", "org": "O" * 5000, "isp": ["x"]}, timezone="UTC")
        with patch.object(ipgeo.web, "_get", answers(hostile)):
            text = await ipgeo.report(["8.8.8.8"])
        self.assertLess(len(text), 2000)
        self.assertTrue(plain(text), text)
        self.assertIn("City: Sprkle Town Second line", text)
        self.assertIn("ASN: AS64500", text)
        for line in ("Latitude, longitude: unknown", "Postal code: unknown", "ISP: unknown", "Timezone: unknown"):
            self.assertIn(line, text)
        self.assertEqual(len(text.splitlines()), 12)

    async def test_the_discord_lookup_gives_the_same_answer(self):
        self.assertIs(lookup.LOOKUPS["ipgeolocation"], lookup.ipgeolocation)
        with patch.object(ipgeo.web, "_get", answers(OVH)) as get:
            self.assertEqual(await lookup.ipgeolocation(["192.99.92.129"]), await ipgeo.report(["192.99.92.129"]))
            self.assertIn("loopback", await lookup.ipgeolocation(["127.0.0.1"]))
            self.assertEqual(await lookup.ipgeolocation([]), ipgeo.USAGE)
            self.assertEqual(get.await_count, 2)


if __name__ == "__main__":
    unittest.main()
