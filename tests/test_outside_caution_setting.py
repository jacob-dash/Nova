"""The carry_outside_caution setting (2026-12-15).

The owner had "Auto-approve actions" ticked and still got an approval card. The card came from the
outside-text caution: while a web page, search result or agent report from an earlier turn is still in
the conversation, a tool that changes things asks whatever auto-approve says (app/taint.py caution).
He chose to switch that off with "carry_outside_caution": false in config.json. These tests pin both
sides: on (the default), such a call waits for a card; off, it runs unasked like any "ask" tool.
No model, no network, no live service."""
import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from app import live_control, llm, tools  # noqa: F401 (llm loads the plugins in order)
from app.approvals import Rules
from app.companion import Companion
from app.memory import Memory

ACTING = {"id": "c1", "name": "write_file", "args": {"path": "notes.txt", "content": "hi"}}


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


class OutsideCautionSetting(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from app import server
        self.server = server
        live_control.reset()
        self.temp = tempfile.TemporaryDirectory()
        self.memory = Memory(Path(self.temp.name) / "memory.db")
        self.ran = []

        async def run_tool(name, args, memory, cfg):
            self.ran.append(name)
            return "written"

        self.turns = []
        self.patches = [
            patch.multiple(server, memory=self.memory, companion=Companion(self.temp.name), run_tool=run_tool,
                           rules=Rules(self.temp.name, {"approvals": {"timeout_seconds": 0.2}}),
                           make_turn=lambda *a, **k: self.turns.pop(0), summarize_later=MagicMock(),
                           learn_later=MagicMock(), ready_cli=MagicMock(), sessions=[],
                           quiet_status=lambda *a: {"active": False},
                           # A web page read in an earlier turn is still in the conversation.
                           outside_rows=lambda: [("read_web_page", "Some page text from the web.")]),
            patch.object(server.recall, "related", lambda *a, **k: ""),
            patch.object(server.trigger_sources, "push", MagicMock()),
        ]
        for p in self.patches:
            p.start()
        self.session = server.Session(SimpleNamespace(send_json=AsyncMock()))
        self.assertTrue(self.session.auto_approve)          # the box is ticked
        server.sessions.append(self.session)

    async def asyncTearDown(self):
        await self.session.cancel()
        live_control.reset()
        for p in reversed(self.patches):
            p.stop()
        self.memory.db.close()
        self.temp.cleanup()

    def cards(self):
        return [c.args[0] for c in self.session.ws.send_json.await_args_list if c.args[0]["type"] == "approval_request"]

    async def turn(self, carry):
        self.turns.append(Turn([("On it.", [ACTING]), ("Done.", [])]))
        with patch.dict(self.server.CFG, {"quick_lead_in": False, "carry_outside_caution": carry}):
            await self.session.hear(user_text="go ahead")
            for _ in range(300):
                if self.session.task and self.session.task.done():
                    break
                await asyncio.sleep(0.01)

    async def test_on_an_acting_tool_waits_for_a_card_despite_auto_approve(self):
        await self.turn(True)
        cards = self.cards()
        self.assertEqual(len(cards), 1)
        self.assertIn("text from outside", cards[0]["reason"])
        self.assertEqual(self.ran, [])            # nobody answered: taken as no

    async def test_off_an_acting_tool_runs_unasked_with_auto_approve(self):
        await self.turn(False)
        self.assertEqual(self.cards(), [])
        self.assertEqual(self.ran, ["write_file"])

    async def test_off_still_asks_when_auto_approve_is_unticked(self):
        self.session.auto_approve = False
        await self.turn(False)
        self.assertEqual(len(self.cards()), 1)
        self.assertIsNone(self.cards()[0]["reason"])


if __name__ == "__main__":
    unittest.main()
