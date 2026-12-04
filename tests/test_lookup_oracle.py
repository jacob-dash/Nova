"""Offline checks for !oracle (app/lookups/oracle.py)."""
import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app.lookups import oracle

NOTES = """Lead from client: contact jane.doe@acme-widgets.example and bob@example.org,
site https://shop.acme-widgets.example/login?x=1, server 203.0.113.9 and 8.8.8.8,
call +1 (202) 555-0143. Paid to bc1qar0srrr7xfkvy5l643lydnw9re59gtzzwf5mdq and
0x742d35Cc6634C0532925a3b844Bc454e4438f44e. Car 1HGCM82633A004352. Discord 80351110224678912,
steam 76561197960287930, handle @jdoe_88. Also see notes.txt and example.org."""


class ExtractTest(unittest.TestCase):
    def test_finds_every_kind_once(self):
        found = oracle.extract(NOTES)
        self.assertEqual(found["email"], ["jane.doe@acme-widgets.example", "bob@example.org"])
        self.assertEqual(found["url"], ["https://shop.acme-widgets.example/login?x=1"])
        self.assertEqual(found["ip"], ["203.0.113.9", "8.8.8.8"])
        self.assertEqual(found["phone"], ["+12025550143"])
        self.assertEqual(found["wallet"], ["0x742d35Cc6634C0532925a3b844Bc454e4438f44e",
                                           "bc1qar0srrr7xfkvy5l643lydnw9re59gtzzwf5mdq"])
        self.assertEqual(found["vin"], ["1HGCM82633A004352"])
        self.assertEqual(found["discord"], ["80351110224678912"])
        self.assertEqual(found["steam"], ["76561197960287930"])
        self.assertEqual(found["username"], ["jdoe_88"])
        self.assertEqual(found["domain"], ["example.org"])   # not notes.txt, not the email/URL hosts

    def test_plan_pivots(self):
        steps = oracle.plan(oracle.extract(NOTES))
        names = [(n, a) for n, a, _ in steps]
        self.assertIn(("gravatar", "jane.doe@acme-widgets.example"), names)
        self.assertIn(("whois", "acme-widgets.example"), names)          # from the email's domain
        self.assertNotIn(("whois", "gmail.com"), names)                   # free mail is not a target
        self.assertIn(("urlsafety", "https://shop.acme-widgets.example/login?x=1"), names)
        self.assertIn(("ipreputation", "8.8.8.8"), names)
        self.assertNotIn("accounts", [n for n, _ in names])               # only with --deep
        self.assertLessEqual(len(steps), oracle.MAX_LOOKUPS)
        self.assertIn("accounts", [n for n, _, _ in oracle.plan(oracle.extract(NOTES), deep=True)])

    def test_phone_report_offline(self):
        text = oracle.phone_report("+12025550143")
        self.assertIn("Phone +1 202-555-0143", text)
        self.assertIn("Time zones:", text)


class ReportTest(unittest.TestCase):
    def test_no_identifiers(self):
        self.assertIn("found no identifiers", asyncio.run(oracle.report("just some words")))
        self.assertIn("!oracle TEXT", asyncio.run(oracle.report("")))

    def test_brief_runs_each_step_and_survives_a_failure(self):
        async def fake(name, arg, ctx):
            if name == "wallet":
                raise TimeoutError()
            return f"{name} answer for {arg}"
        with patch.object(oracle, "run_step", side_effect=fake):
            text = asyncio.run(oracle.report("look at 8.8.8.8 and wallet 0x742d35Cc6634C0532925a3b844Bc454e4438f44e @someone"))
        self.assertIn("== ipgeolocation 8.8.8.8 ==\nipgeo answer for 8.8.8.8", text)
        self.assertIn("The wallet lookup timed out.", text)
        self.assertIn("`!sherlock someone`", text)
        self.assertLessEqual(len(text), oracle.LONG_LIMIT)
        self.assertTrue(all(ch == "\n" or (ch.isprintable() and ord(ch) < 0x2000) for ch in text))

    def test_save_to_investigation(self):
        from app.research import store
        with tempfile.TemporaryDirectory() as folder:
            ctx = SimpleNamespace(cfg={}, data_dir=Path(folder))
            db = store(ctx)
            case = db.put("investigation", {"title": "t", "target": "", "status": "open"})
            with patch.object(oracle, "run_step", AsyncMock(return_value="ok")):
                text = asyncio.run(oracle.report(f"8.8.8.8 save to {case['id']}", ctx))
            self.assertIn(f"Saved to investigation {case['id']}", text)
            saved = db.list("evidence", case["id"])
            self.assertEqual(saved[0]["provider"], "oracle")
            db.close()
            from app import research
            research._stores.clear()


if __name__ == "__main__":
    unittest.main()
