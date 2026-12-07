"""Offline checks for the free replacements: XposedOrNot (breaches), SEC EDGAR
(companies), SauceNAO (reverse image) and Blackbird (accounts)."""
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app import company_registry, osint, reverse_image
from app.lookups import blackbird

CTX = SimpleNamespace(cfg={})


class XposedOrNotTests(unittest.IsolatedAsyncioTestCase):
    async def test_breaches_become_hibp_shaped_rows_without_contents(self):
        payload = {"ExposedBreaches": {"breaches_details": [
            {"breach": "Example", "domain": "example.com", "xposed_date": "2020", "added": "2021-01-01",
             "xposed_data": "Email addresses;Passwords;", "verified": "Yes", "password_risk": "plaintext",
             "xposed_records": 12, "details": "long text that is left out"}]}}
        with patch.object(osint, "request_json", AsyncMock(return_value=payload)) as request:
            result = await osint.lookup(CTX, "xposedornot", "Someone@Example.COM")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["target"], "Someone@example.com")
        self.assertEqual(request.call_args.kwargs["params"], {"email": "Someone@example.com"})
        row = result["data"][0]
        self.assertEqual((row["Name"], row["DataClasses"], row["IsVerified"]), ("Example", ["Email addresses", "Passwords"], True))
        self.assertNotIn("details", json.dumps(result["data"]))

    async def test_no_breaches_and_bad_schema(self):
        empty = {"BreachMetrics": None, "ExposedBreaches": None}
        with patch.object(osint, "request_json", AsyncMock(return_value=empty)):
            self.assertEqual((await osint.lookup(CTX, "xposedornot", "a@example.com"))["status"], "not_found")
        with patch.object(osint, "request_json", AsyncMock(return_value={"ExposedBreaches": {"breaches_details": [{"x": 1}]}})):
            self.assertEqual((await osint.lookup(CTX, "xposedornot", "a@example.com"))["status"], "error")
        with self.assertRaises(ValueError):
            await osint.lookup(CTX, "xposedornot", "not-an-email")

    def test_needs_no_key(self):
        self.assertTrue(osint.services(CTX)["xposedornot"]["ready"])


class EdgarTests(unittest.IsolatedAsyncioTestCase):
    SUBMISSION = {"name": "Example Corp", "tickers": ["EXM"], "exchanges": ["Nasdaq"], "entityType": "operating",
                  "sicDescription": "Widgets", "stateOfIncorporation": "DE",
                  "addresses": {"business": {"city": "AUSTIN", "stateOrCountryDescription": "TX"}},
                  "formerNames": [{"name": "OLD EXAMPLE INC"}],
                  "filings": {"recent": {"form": ["10-K"], "filingDate": ["2026-02-01"],
                                         "accessionNumber": ["0000000001-26-000001"], "primaryDocument": ["exm-10k.htm"]}}}

    async def test_name_search_reads_each_submission(self):
        search = {"hits": {"hits": [{"_id": "123"}, {"_id": "not-a-cik"}]}}
        with patch.object(osint, "request_json", AsyncMock(side_effect=[search, self.SUBMISSION])) as request:
            result = await company_registry.lookup(CTX, {"query": "example", "provider": "edgar"})
        self.assertEqual(result["status"], "ok")
        card = result["data"][0]
        self.assertEqual(card["cik"], "0000000123")
        self.assertEqual(card["recent_filings"][0]["url"],
                         "https://www.sec.gov/Archives/edgar/data/123/000000000126000001/exm-10k.htm")
        self.assertEqual(request.call_args_list[1].args[0], "https://data.sec.gov/submissions/CIK0000000123.json")
        self.assertEqual(request.call_args_list[1].kwargs["max_bytes"], company_registry.EDGAR_MAX)

    async def test_cik_goes_straight_to_submissions_and_bad_input_is_refused(self):
        with patch.object(osint, "request_json", AsyncMock(return_value=self.SUBMISSION)) as request:
            result = await company_registry.lookup(CTX, {"query": "320193", "provider": "edgar"})
        self.assertEqual(request.await_count, 1)
        self.assertEqual(result["data"][0]["name"], "Example Corp")
        for args in ({"query": "x", "provider": "edgar", "jurisdiction": "us-de"},
                     {"lei": "A" * 20, "provider": "edgar"}):
            with self.assertRaises(ValueError):
                await company_registry.lookup(CTX, args)


class SauceNaoTests(unittest.IsolatedAsyncioTestCase):
    def test_matches_drop_hidden_and_weak_results(self):
        payload = {"results": [
            {"header": {"similarity": "91.5", "index_name": "Index #5: Pixiv Images - 1.jpg"},
             "data": {"title": "Art", "member_name": "artist", "ext_urls": ["https://www.pixiv.net/artworks/1"]}},
            {"header": {"similarity": "99", "hidden": 1}, "data": {"title": "hidden"}},
            {"header": {"similarity": "20"}, "data": {"title": "weak"}}]}
        matches = reverse_image._saucenao_matches(payload, 5)
        self.assertEqual([m["title"] for m in matches], ["Art"])
        self.assertEqual(matches[0]["index"], "Index #5: Pixiv Images")
        self.assertEqual(matches[0]["creator"], "artist")

    async def test_saucenao_is_used_without_a_tineye_key(self):
        keys = {"tineye": "", "saucenao": "k"}
        with patch.object(osint, "key", side_effect=lambda ctx, name: keys[name]), \
             patch.object(reverse_image, "_jpeg", return_value=b"jpeg"), \
             patch.object(reverse_image, "_saucenao", AsyncMock(return_value={"results": []})) as search, \
             patch.object(reverse_image, "_search", AsyncMock()) as tineye:
            result = await reverse_image.lookup(CTX, image_data=b"raw")
        self.assertEqual((result["provider"], result["status"]), ("saucenao", "not_found"))
        search.assert_awaited_once()
        tineye.assert_not_awaited()

    async def test_no_keys_needs_setup_and_bad_provider_is_refused(self):
        with patch.object(osint, "key", return_value=""):
            result = await reverse_image.lookup(CTX, image_data=b"raw")
            self.assertEqual(result["status"], "needs_setup")
            with self.assertRaises(ValueError):
                await reverse_image.lookup(CTX, image_data=b"raw", provider="google")


class BlackbirdTests(unittest.IsolatedAsyncioTestCase):
    def test_normalize(self):
        self.assertEqual(blackbird.normalize("someone@example.com"), ("email", "someone@example.com"))
        self.assertEqual(blackbird.normalize("@some_user"), ("username", "some_user"))
        for bad in ("", "two words", "a", "bad/name"):
            with self.subTest(bad=bad):
                with self.assertRaises(Exception):
                    blackbird.normalize(bad)

    def test_render_hides_check_urls_for_email(self):
        data = blackbird.parse(json.dumps({"kind": "email", "checked": 15, "errors": 1, "found": [
            {"name": "Spotify", "url": "https://spclient.example/signup?email=x", "metadata": []}]}).encode())
        text = blackbird.render("email", "x@example.com", data)
        self.assertIn("15 sites checked, 1 report an account", text)
        self.assertIn("- Spotify", text)
        self.assertNotIn("spclient", text)
        user = blackbird.render("username", "x", blackbird.parse(json.dumps({"checked": 2, "found": [
            {"name": "GitHub", "url": "https://github.com/x", "metadata": [{"name": "Name", "value": "X"}]}]}).encode()))
        self.assertIn("https://github.com/x (Name: X)", user)

    async def test_missing_install_and_unreadable_output(self):
        missing = SimpleNamespace(cfg={"blackbird_dir": "Z:/no/such", "blackbird_python": "Z:/no/python.exe"})
        self.assertIn("not installed", await blackbird.report("someone@example.com", missing))
        with self.assertRaises(Exception):
            blackbird.parse(b"not json")

    async def test_report_runs_the_isolated_runner(self):
        here = Path(__file__).resolve().parents[1]
        ctx = SimpleNamespace(cfg={"blackbird_dir": str(here), "blackbird_python": __import__("sys").executable})
        output = json.dumps({"checked": 1, "found": [], "errors": 0}).encode()
        with patch.object(blackbird, "paths", return_value=(Path(ctx.cfg["blackbird_python"]), here / "fake")), \
             patch.object(Path, "is_file", return_value=True), \
             patch.object(blackbird, "run_runner", AsyncMock(return_value=output)) as runner:
            text = await blackbird.report("some_user", ctx)
        self.assertEqual(runner.call_args.args[2:], ("username", "some_user"))
        self.assertIn("Account found: none", text)


class SpiderFootParseTests(unittest.TestCase):
    def test_spiderfoot_4_cli_output(self):
        # What SpiderFoot 4.0's -o json really prints: comma-ended lines, no
        # opening bracket, and a stray "[]" glued to the last event.
        raw = (b'{"type": "Internet Name", "data": "example.com"},\n'
               b'{"type": "Domain Registrar", "data": "RESERVED [IANA]"}[]\n')
        self.assertEqual([e["type"] for e in osint.parse_spiderfoot(raw)], ["Internet Name", "Domain Registrar"])
        self.assertEqual(osint.parse_spiderfoot(raw)[1]["data"], "RESERVED [IANA]")

    def test_proper_array_json_lines_and_empty(self):
        self.assertEqual(osint.parse_spiderfoot(b'[{"type": "A"}]'), [{"type": "A"}])
        self.assertEqual(len(osint.parse_spiderfoot(b'{"type": "A"}\n{"type": "B"}\n')), 2)
        self.assertEqual(osint.parse_spiderfoot(b""), [])
        self.assertEqual(osint.parse_spiderfoot(b"[]"), [])

    def test_default_paths_use_the_setup_install(self):
        import tempfile
        from app.lookups import common
        with tempfile.TemporaryDirectory() as tmp, patch.object(common, "HOME", Path(tmp)):
            script, _ = osint.spiderfoot_paths({})
            self.assertEqual(script, Path(tmp) / "spiderfoot" / "sf.py")
            self.assertFalse(osint.services(CTX)["spiderfoot"]["ready"])
            (Path(tmp) / "spiderfoot").mkdir()
            script.write_text("")
            venv = Path(tmp) / "spiderfoot-venv" / "Scripts"
            venv.mkdir(parents=True)
            (venv / "python.exe").write_text("")
            self.assertEqual(osint.spiderfoot_paths({})[1], venv / "python.exe")
            self.assertTrue(osint.services(CTX)["spiderfoot"]["ready"])
            self.assertEqual(osint.spiderfoot_paths({"spiderfoot_script": "C:/x/sf.py"})[0], Path("C:/x/sf.py"))


if __name__ == "__main__":
    unittest.main()
