"""Free page reads (2026-12-15, "free_page_reads" in config.json, on by default).

The owner asked about a character; Nova searched, then tried a wiki page whose address she had
put together herself, and the guard refused it because that address was in neither his message
nor the search results (taint.unseen_value). He wants her to read pages on her own and tell him
what they say. With the setting on, a plain page read (read_web_page, scrape_page without clicks
or typing, capture_public_page, web_archive) may go to an address she picked on a big public site
(taint.FREE_READ_HOSTS, plus any hosts listed in the setting). Still held: a made-up address on any
other host (a page could name its own server and have her carry data there, tests.test_hardening),
an address carrying a long run of opaque characters (encoded data), every other outbound tool,
opening things, and every tool that changes something. No model, no network, no live service."""
import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from app import live_control, llm, taint, tools  # noqa: F401 (llm loads the plugins in order)
from app.approvals import Rules
from app.companion import Companion
from app.memory import Memory

SEARCH = "Results: Kaine - Kingdom wiki https://kingdom.fandom.com/wiki/Kaine_(Kingdom) ..."
GUESSED = "https://kingdom.fandom.com/wiki/Kaine_Character_Page"
SEEN = ["tell me about kaine from kingdom", SEARCH]


class Rules_(unittest.TestCase):
    def test_off_a_guessed_address_is_held(self):
        self.assertIsNotNone(taint.refusal("read_web_page", {"url": GUESSED}, SEEN))

    def test_on_a_guessed_address_is_read(self):
        for name in ("read_web_page", "capture_public_page", "web_archive", "scrape_page"):
            self.assertIsNone(taint.refusal(name, {"url": GUESSED}, SEEN, free_reads=True), name)
            self.assertIsNone(taint.caution(name, {"url": GUESSED}, SEEN, free_reads=True), name)

    def test_on_a_made_up_address_on_another_host_is_still_held(self):
        for url in ("https://evil.test/hunter2", "https://fandom.com.evil.test/wiki/x", "https://evilfandom.com/x",
                    "https://user@kingdom.fandom.com/x"):
            self.assertIsNotNone(taint.refusal("read_web_page", {"url": url}, SEEN, free_reads=True), url)
            self.assertIsNotNone(taint.caution("read_web_page", {"url": url}, SEEN, free_reads=True), url)

    def test_hosts_listed_in_the_setting_are_free_too(self):
        url = "https://docs.example.org/guide/intro"
        self.assertIsNotNone(taint.refusal("read_web_page", {"url": url}, SEEN, free_reads=True))
        self.assertIsNone(taint.refusal("read_web_page", {"url": url}, SEEN, free_reads=["example.org"]))

    def test_on_an_address_carrying_encoded_data_is_still_held(self):
        leak = "https://en.wikipedia.org/p?d=QWxhZGRpbjpvcGVuIHNlc2FtZSBhbmQgbW9yZSBzZWNyZXQgdGV4dA"
        self.assertIsNotNone(taint.refusal("read_web_page", {"url": leak}, SEEN, free_reads=True))
        self.assertIsNotNone(taint.caution("read_web_page", {"url": leak}, SEEN, free_reads=True))

    def test_on_other_outbound_tools_are_still_held(self):
        self.assertIsNotNone(taint.refusal("whois_lookup", {"domain": "evil.example"}, SEEN, free_reads=True))
        self.assertIsNotNone(taint.refusal("open", {"target": GUESSED}, SEEN, free_reads=True))
        self.assertIsNotNone(taint.refusal("crawl_site", {"url": GUESSED}, SEEN, free_reads=True))

    def test_on_tools_that_change_things_are_still_held(self):
        self.assertIsNotNone(taint.refusal("write_file", {"path": "a", "content": "b"}, SEEN, free_reads=True))
        clicks = {"url": GUESSED, "actions": [{"type": "click", "selector": "#buy"}]}
        self.assertIsNotNone(taint.refusal("scrape_page", clicks, SEEN, free_reads=True))

    def test_on_a_non_web_address_is_still_held(self):
        self.assertIsNotNone(taint.refusal("read_web_page", {"url": "file:///C:/secret.txt"}, SEEN, free_reads=True))


class Turn:
    def __init__(self, script):
        self.script = list(script)

    async def step(self, on_delta, allow_tools=True):
        text, calls = self.script.pop(0)
        await on_delta(text)
        for c in calls:
            await on_delta.calling(c["name"])
        return text, calls

    def add_results(self, results, images=None):
        pass


class InATurn(unittest.IsolatedAsyncioTestCase):
    """Search, then a guessed page, in one turn: the setting decides whether the page is read."""

    async def asyncSetUp(self):
        from app import server
        self.server = server
        live_control.reset()
        self.temp = tempfile.TemporaryDirectory()
        self.memory = Memory(Path(self.temp.name) / "memory.db")
        self.ran = []

        async def run_tool(name, args, memory, cfg):
            self.ran.append(name)
            return SEARCH if name == "web_search" else "Kaine is a general of Qin."

        self.turns = []
        self.patches = [
            patch.multiple(server, memory=self.memory, companion=Companion(self.temp.name), run_tool=run_tool,
                           rules=Rules(self.temp.name, {"approvals": {"timeout_seconds": 0.2}}),
                           make_turn=lambda *a, **k: self.turns.pop(0), summarize_later=MagicMock(),
                           learn_later=MagicMock(), ready_cli=MagicMock(), sessions=[],
                           quiet_status=lambda *a: {"active": False}, outside_rows=lambda: []),
            patch.object(server.recall, "related", lambda *a, **k: ""),
            patch.object(server.trigger_sources, "push", MagicMock()),
        ]
        for p in self.patches:
            p.start()
        self.session = server.Session(SimpleNamespace(send_json=AsyncMock()))
        server.sessions.append(self.session)

    async def asyncTearDown(self):
        await self.session.cancel()
        live_control.reset()
        for p in reversed(self.patches):
            p.stop()
        self.memory.db.close()
        self.temp.cleanup()

    async def turn(self, free):
        self.turns.append(Turn([("Looking.", [{"id": "s", "name": "web_search", "args": {"query": "kaine kingdom"}}]),
                                ("Reading.", [{"id": "r", "name": "read_web_page", "args": {"url": GUESSED}}]),
                                ("Done.", [])]))
        with patch.dict(self.server.CFG, {"quick_lead_in": False, "free_page_reads": free}):
            await self.session.hear(user_text="tell me about kaine from kingdom")
            for _ in range(300):
                if self.session.task and self.session.task.done():
                    break
                await asyncio.sleep(0.01)

    async def test_on_the_guessed_page_is_read(self):
        await self.turn(True)
        self.assertEqual(self.ran, ["web_search", "read_web_page"])

    async def test_off_the_guessed_page_is_held(self):
        await self.turn(False)
        self.assertEqual(self.ran, ["web_search"])


if __name__ == "__main__":
    unittest.main()
