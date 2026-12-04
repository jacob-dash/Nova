"""Offline checks for !whois (app/whois.py, discord/lookup.py and the page's
/api/whois)."""
import importlib.util
import json
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx

from app import whois

spec = importlib.util.spec_from_file_location(
    "nova_discord_lookup_whois_test", Path(__file__).resolve().parents[1] / "discord" / "lookup.py")
lookup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lookup)

NOW = datetime(2026, 12, 3, 6, 0, tzinfo=timezone.utc)
REGISTRY = "https://rdap.nixiregistry.in/rdap/domain/shitsta.in"
HIDDEN = {"remarks": [{"title": "REDACTED FOR PRIVACY", "type": "object redacted due to authorization"}],
          "vcardArray": ["vcard", [["version", {}, "text", "4.0"], ["adr", {}, "text", ["", "", "", "", "", "", ""]],
                                   ["fn", {}, "text", ""]]]}
# What the .in registry answered for the reference domain, trimmed to the fields read.
RECORD = {
    "ldhName": "shitsta.in", "handle": "D10167281-IN", "status": ["client transfer prohibited"],
    "redacted": [{"name": {"type": "Registrant Name"}, "method": "emptyValue"}],
    "events": [
        {"eventAction": "registration", "eventDate": "2015-12-10T04:15:36.478Z"},
        {"eventAction": "expiration", "eventDate": "2027-12-10T04:15:36.478Z"},
        {"eventAction": "last changed", "eventDate": "2026-11-14T02:22:10.019Z"},
        {"eventAction": "last update of RDAP database", "eventDate": "2026-12-03T06:02:40.748Z"}],
    "nameservers": [{"ldhName": "ben.ns.cloudflare.com"}, {"ldhName": "ROSE.NS.CLOUDFLARE.COM."}],
    "entities": [
        dict(HIDDEN, roles=["registrant"], vcardArray=["vcard", [
            ["adr", {"cc": "CA"}, "text", ["", "", "", "", "QC", "", ""]], ["fn", {}, "text", ""]]]),
        dict(HIDDEN, roles=["administrative"]), dict(HIDDEN, roles=["technical"]), dict(HIDDEN, roles=["billing"]),
        {"roles": ["registrar"], "handle": "81", "publicIds": [{"type": "IANA Registrar ID", "identifier": "81"}],
         "vcardArray": ["vcard", [["fn", {}, "text", "Gandi SAS"], ["email", {}, "text", "support@gandi.example"]]],
         "entities": [{"roles": ["abuse"], "vcardArray": ["vcard", [
             ["fn", {}, "text", "Abuse Desk"], ["tel", {"type": "voice"}, "uri", "tel:+33.170377661"],
             ["tel", {"type": "fax"}, "uri", "tel:+33.1"], ["email", {}, "text", "abuse@gandi.example"]]]}]}],
}


def answers(record, status=200, final=REGISTRY):
    body = record if isinstance(record, str) else json.dumps(record)
    return AsyncMock(return_value=(status, "application/rdap+json", body, final))


def with_events(**dates):
    return dict(RECORD, events=[{"eventAction": action.replace("_", " "), "eventDate": date}
                                for action, date in dates.items()])


def plain(text):
    """No emoji, no control characters but the line breaks."""
    return all(ch == "\n" or (ch.isprintable() and ord(ch) < 0x2000) for ch in text)


class WhoisTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_record_is_reported_expiry_first_as_plain_text(self):
        with patch.object(whois.web, "_get", answers(RECORD)) as get:
            text = await whois.report(["shitsta.in"], NOW)
        self.assertEqual(get.await_args.args[0], "https://rdap.org/domain/shitsta.in")
        self.assertEqual(text.splitlines(), [
            "shitsta.in expires on 2027-12-10 (372 days left).",
            "Registrar: Gandi SAS (IANA ID 81)",
            "Registered: 2015-12-10",
            "Last changed: 2026-11-14",
            "Status: client transfer prohibited",
            "Nameservers: ben.ns.cloudflare.com, rose.ns.cloudflare.com",
            "Registrant contact: QC, CA (other details redacted)",
            "Administrative, technical, billing contact: redacted",
            "Registrar abuse contact: Abuse Desk, abuse@gandi.example, +33.170377661",
            "Source: RDAP, rdap.nixiregistry.in",
        ])
        self.assertLess(len(text), 2000)
        self.assertTrue(plain(text), text)

    async def test_days_left_and_already_expired(self):
        cases = {
            "2026-12-04T05:00:00Z": "example.com expires on 2026-12-04 (1 day left).",
            "2026-12-03T23:00:00Z": "example.com expires today, 2026-12-03.",
            "2026-12-03T01:00:00Z": "example.com expired on 2026-12-03 (earlier today), by the registry's record.",
            "2026-12-02T23:00:00Z": "example.com expired on 2026-12-02 (1 day ago), by the registry's record.",
            "2026-11-03T06:00:00+00:00": "example.com expired on 2026-11-03 (30 days ago), by the registry's record.",
            "2027-12-03": "example.com expires on 2027-12-03 (365 days left).",
            "2027-12-03T02:00:00+05:00": "example.com expires on 2027-12-02 (364 days left).",
            "next spring": "example.com: the expiry date is published as next spring, which I cannot read as a date.",
        }
        for date, first in cases.items():
            record = dict(with_events(expiration=date), ldhName="EXAMPLE.COM")
            with patch.object(whois.web, "_get", answers(record)):
                text = await whois.report(["example.com"], NOW)
            self.assertTrue(text.startswith(first), text)
        with patch.object(whois.web, "_get", answers(with_events(registration="2015-12-10T04:15:36Z"))):
            text = await whois.report(["shitsta.in"], NOW)
        self.assertTrue(text.startswith("shitsta.in: this registry does not publish an expiry date.\n"), text)
        with patch.object(whois.web, "_get", answers(with_events(registrar_expiration="2027-01-02T00:00:00Z"))):
            text = await whois.report(["shitsta.in"], NOW)
        self.assertTrue(text.startswith("shitsta.in expires on 2027-01-02 (30 days left). That is the registrar's date"), text)

    async def test_the_name_is_tidied_before_it_is_looked_up(self):
        same = ["shitsta.in", "SHITSTA.IN.", "www.shitsta.in", "https://www.shitsta.in/path/page?x=1#top",
                "http://shitsta.in:8080", "shitsta.in/some/path", "<https://shitsta.in/>", "WWW.Shitsta.In:443/x"]
        for written in same:
            self.assertEqual(whois.registered_name(written), "shitsta.in", written)
        self.assertEqual(whois.registered_name("www.com"), "www.com")            # a registered domain itself
        self.assertEqual(whois.registered_name("bücher.de"), "xn--bcher-kva.de")
        self.assertEqual(whois.registered_name("bbc.co.uk"), "bbc.co.uk")

    async def test_malformed_input_is_refused_without_a_lookup(self):
        bad = ["", " ", "localhost", "com", "example", "8.8.8.8", "http://8.8.8.8/x", "[2001:db8::1]", "2001:db8::1",
               "bad_domain.com", "-bad.com", "bad-.com", "exa mple.com", "example..com", ".com", "example.123",
               "ftp://example.com", "javascript://example.com", "https://user:pw@example.com", "user@example.com",
               "example.com:notaport", "example.com:99999", "https://", "example.com\nevil.com", "exam\x07ple.com",
               "\U0001F600.com‍", "a" * 64 + ".com", "x." * 200 + "com", "x" * 600, "*.example.com",
               "example.com;rm -rf", "`example.com`", "../etc/passwd"]
        with patch.object(whois.web, "_get", AsyncMock()) as get:
            for value in bad:
                text = await whois.report([value], NOW)
                self.assertIn(whois.USAGE, text, repr(value))
                self.assertLess(len(text), 300)
                self.assertTrue(plain(text))
            for args in ([], ["example.com", "example.org"]):
                self.assertEqual(await whois.report(args), whois.USAGE)
            get.assert_not_awaited()

    async def test_a_subdomain_is_refused_with_the_registered_domain_named(self):
        async def registry(url, accept=None):
            name = url.rsplit("/", 1)[1]
            if name == "bbc.co.uk":
                return 200, "application/rdap+json", json.dumps({"ldhName": "bbc.co.uk"}), "https://rdap.nominet.uk/uk/domain/" + name
            return 404, "application/json", "{}", "https://rdap.nominet.uk/uk/domain/" + name
        with patch.object(whois.web, "_get", AsyncMock(side_effect=registry)) as get:
            text = await whois.report(["https://news.blog.bbc.co.uk/x"], NOW)
        self.assertEqual(text, "news.blog.bbc.co.uk is a subdomain: the registered domain is bbc.co.uk. "
                               "Use `!whois bbc.co.uk` for its registration record.")
        self.assertEqual([call.args[0].rsplit("/", 1)[1] for call in get.await_args_list],
                         ["news.blog.bbc.co.uk", "blog.bbc.co.uk", "bbc.co.uk"])
        # A registry that answers a subdomain with the record of the domain above it.
        with patch.object(whois.web, "_get", answers(dict(RECORD, ldhName="EXAMPLE.COM"))):
            text = await whois.report(["api.example.com"], NOW)
        self.assertTrue(text.startswith("api.example.com is a subdomain: the registered domain is example.com."), text)

    async def test_a_missing_record_is_not_called_an_available_domain(self):
        with patch.object(whois.web, "_get", answers("{}", 404, "https://rdap.verisign.com/com/v1/domain/x")) as get:
            text = await whois.report(["no-such-name.com"], NOW)
            deep = await whois.report(["a.no-such-name.com"], NOW)
        self.assertTrue(text.startswith("No registration record was found for no-such-name.com."), text)
        self.assertIn("not proof the domain is unregistered or available", text)
        self.assertIn("not proof the domain is unregistered or available", deep)
        self.assertEqual(get.await_count, 3)      # one, then the subdomain and the name above it
        with patch.object(whois.web, "_get", answers('{"errorCode": 404}', 404, "https://rdap.org/domain/example.de")) as get:
            text = await whois.report(["sub.example.de"], NOW)
        self.assertTrue(text.startswith("No RDAP service covers .de domains"), text)
        self.assertIn("says nothing about whether it is registered", text)
        self.assertEqual(get.await_count, 1)
        for text in (text, deep):
            self.assertNotIn("\n", text)
            self.assertNotRegex(text.replace(whois.NOT_AVAILABLE, "").lower(), r"available|free|unregistered")

    async def test_service_errors_and_timeouts_are_one_plain_line(self):
        failures = [
            answers(RECORD, status=429), answers(RECORD, status=503), answers("<html>not json</html>"),
            answers("[1, 2]"), answers({"errorCode": 500}),
            AsyncMock(side_effect=httpx.ConnectError("connection refused")),
            AsyncMock(side_effect=whois.web.WebError("That address redirected too many times.")),
            AsyncMock(side_effect=OSError("network is unreachable")),
        ]
        for get in failures:
            with patch.object(whois.web, "_get", get):
                text = await whois.report(["shitsta.in"], NOW)
            self.assertTrue(text.startswith("The registration lookup for shitsta.in failed: "), text)
            self.assertIn("not proof the domain is unregistered or available", text)
            self.assertNotIn("\n", text)
            self.assertNotIn("Traceback", text)
            self.assertLess(len(text), 400)
        with patch.object(whois.web, "_get", AsyncMock(side_effect=TimeoutError())):
            self.assertIn("timed out", await whois.report(["shitsta.in"], NOW))

    async def test_a_slow_service_is_given_up_on(self):
        async def never(*_):
            await whois.asyncio.sleep(60)
        with patch.object(whois, "SECONDS", 0.05), patch.object(whois.web, "_get", never):
            self.assertIn("timed out", await whois.report(["shitsta.in"], NOW))

    async def test_published_contacts_are_shown_and_missing_ones_said(self):
        person = {"roles": ["registrant", "administrative"], "vcardArray": ["vcard", [
            ["fn", {}, "text", "Example Holdings"], ["org", {}, "text", "Example Holdings"],
            ["email", {}, "text", "hostmaster@example.com"], ["tel", {"type": ["voice"]}, "uri", "tel:+1.5550100"],
            ["adr", {}, "text", ["", "", "1 Main St", "Springfield", "IL", "62701", "United States"]]]]}
        proxy = {"roles": ["technical"], "vcardArray": ["vcard", [
            ["fn", {}, "text", "REDACTED FOR PRIVACY"], ["email", {}, "text", "tech@example.com"]]]}
        record = {"ldhName": "example.com", "entities": [person, proxy, {"roles": ["billing"]}, "junk", None]}
        with patch.object(whois.web, "_get", answers(record)):
            lines = (await whois.report(["example.com"], NOW)).splitlines()
        self.assertIn("Registrant, administrative contact: Example Holdings, hostmaster@example.com, +1.5550100, "
                      "Springfield, IL, United States", lines)
        self.assertIn("Technical contact: tech@example.com (other details redacted)", lines)
        self.assertIn("Billing contact: nothing published", lines)
        self.assertIn("Registrar: not published", lines)
        with patch.object(whois.web, "_get", answers({"ldhName": "example.com"})):
            bare = (await whois.report(["example.com"], NOW)).splitlines()
        self.assertEqual(bare, [
            "example.com: this registry does not publish an expiry date.", "Registrar: not published",
            "Registered: not published", "Last changed: not published", "Status: not published",
            "Nameservers: none listed", "Contacts: none published in this record.",
            "Source: RDAP, rdap.nixiregistry.in"])
        with patch.object(whois.web, "_get", answers({"ldhName": "example.com", "redacted": [{}]})):
            self.assertIn("Contacts: none published in this record (redacted by the registry).",
                          await whois.report(["example.com"], NOW))

    async def test_hostile_and_oversized_records_stay_short_plain_text(self):
        big = {"roles": ["registrant"], "vcardArray": ["vcard", [
            ["fn", {}, "text", "N\U0001F600me\x07 with\nbreaks " + "x" * 5000], ["org", {}, "text", ["O" * 5000, 7]],
            ["email", {}, "text", {"a": 1}], ["adr", {}, "text", "not a list"], ["tel"], "junk"]]}
        record = {
            "ldhName": "example.com", "status": ["s" * 5000] * 40 + [{"x": 1}, None],
            "events": "soon", "nameservers": [{"ldhName": f"ns{i}." + "n" * 300 + ".example"} for i in range(60)],
            "entities": [dict(big, roles=[role]) for role in whois.CONTACTS] + [
                {"roles": ["registrar"], "vcardArray": "x", "handle": "H" * 900,
                 "publicIds": [{"type": "IANA Registrar ID", "identifier": "9" * 900}], "entities": [{"roles": "abuse"}]}],
        }
        with patch.object(whois.web, "_get", answers(record)):
            text = await whois.report(["example.com"], NOW)
        self.assertLess(len(text), 2000)
        self.assertTrue(plain(text), text)
        self.assertTrue(text.startswith("example.com: this registry does not publish an expiry date.\n"))
        self.assertIn("Nme with breaks xxx", text)
        self.assertIn(" and 52 more", text)

    async def test_the_discord_lookup_gives_the_same_answer(self):
        self.assertIs(lookup.LOOKUPS["whois"], lookup.whois)
        with patch.object(whois.web, "_get", answers(RECORD)) as get:
            self.assertEqual(await lookup.whois(["<https://www.shitsta.in/>"]), await whois.report(["shitsta.in"]))
            self.assertIn(whois.USAGE, await lookup.whois(["8.8.8.8"]))
            self.assertEqual(await lookup.whois([]), whois.USAGE)
            self.assertEqual(get.await_count, 2)

    async def test_the_page_asks_the_same_lookup(self):
        from app import server
        with patch.object(whois.web, "_get", answers(RECORD)):
            self.assertEqual(await server.whois_record("  www.shitsta.in "), {"text": await whois.report(["shitsta.in"])})
            self.assertEqual(await server.whois_record("a.com b.com"), {"text": whois.USAGE})
            self.assertEqual(await server.whois_record(), {"text": whois.USAGE})


if __name__ == "__main__":
    unittest.main()
