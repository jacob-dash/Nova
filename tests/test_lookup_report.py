"""Offline checks for !report (app/lookups/report.py)."""
import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app import research
from app.lookups import report


class ReportTest(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.ctx = SimpleNamespace(cfg={"web_hostname": "nova.example", "port": 8777}, data_dir=Path(self.folder.name))
        self.db = research.store(self.ctx)

    def tearDown(self):
        self.db.close()
        research._stores.clear()
        self.folder.cleanup()

    def run_report(self, text):
        with patch.object(report, "make_pdf", AsyncMock(return_value=False)):
            return asyncio.run(report.report(text, self.ctx))

    def test_list_and_bad_ids(self):
        self.assertIn("no saved investigations", self.run_report(""))
        case = self.db.put("investigation", {"title": "Phish kit", "target": "evil.example", "status": "open"})
        self.assertIn(case["id"], self.run_report(""))
        self.assertIn("!report INVESTIGATION_ID", self.run_report("nope"))
        self.assertIn("There is no investigation", self.run_report("0123456789abcdef"))

    def test_page_is_escaped_and_linked(self):
        case = self.db.put("investigation", {"title": "Case <script>", "target": "evil.example", "status": "open"})
        self.db.put("evidence", {"title": "whois evil.example", "source_url": "https://rdap.org/domain/evil.example",
                                 "excerpt": "<img src=x onerror=alert(1)>", "provider": "whois"}, case["id"])
        self.db.put("evidence", {"title": "bad link", "source_url": "javascript:alert(1)", "excerpt": "x"}, case["id"])
        self.db.put("note", {"text": "Registrar matches the kit's other domains."}, case["id"])
        text = self.run_report(case["id"])
        self.assertIn(f"Page: <https://nova.example/reports/{case['id']}>", text)
        self.assertIn("PDF: not made", text)
        page = (Path(self.folder.name) / "reports" / f"{case['id']}.html").read_text(encoding="utf-8")
        self.assertNotIn("<script>", page)
        self.assertNotIn("<img src=x", page)
        self.assertNotIn('href="javascript:', page)
        self.assertIn('href="https://rdap.org/domain/evil.example"', page)
        self.assertIn("Registrar matches", page)
        self.assertIn("default-src 'none'", page)


if __name__ == "__main__":
    unittest.main()
