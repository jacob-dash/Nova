"""Handing work to the coordinator thread by name (app/coordinator.py), with no T3 Code and no board."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from app import coordinator, t3, taint, tools


class CoordinatorTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.log = self.folder / "LOG.md"
        self.log.write_text("## Running\n- parser fix\n## Queued\n- none\n## Waiting on the owner\n- none\n", encoding="utf-8")
        self.setup_as({"thread": "thread-1", "log": str(self.log), "rules": "RULES.md"})
        self.cli = AsyncMock(return_value="")
        for p in (patch.object(coordinator, "FILE", self.folder / "coordinator.json"), patch.object(t3, "_t3", self.cli),
                  patch.object(t3, "remember")):
            p.start()
            self.addCleanup(p.stop)

    def setup_as(self, data):
        (self.folder / "coordinator.json").write_text(json.dumps(data), encoding="utf-8")

    def run_tool(self, name, **args):
        return asyncio.run(tools.run_tool(name, args, {}, None))

    def test_a_request_reaches_the_thread_by_name(self):
        for word in ("coordinator", "The Coordinator", "thread-1"):
            self.cli.reset_mock()
            self.assertIn("Handed to the coordinator", self.run_tool("t3_send", thread=word, message="Fix the parser"))
            self.assertEqual(self.cli.call_args.args, ("thread", "send", "thread-1", "-"))
            sent = self.cli.call_args.kwargs["stdin"]
            self.assertTrue(sent.endswith("Fix the parser"), sent)
            self.assertIn("RULES.md", sent)
            self.assertIn("not an OK", sent)

    def test_its_every_turn_is_not_a_discord_follow_up(self):
        self.run_tool("t3_send", thread="coordinator", message="Fix the parser")
        t3.remember.assert_not_called()

    def test_another_thread_goes_as_before(self):
        self.run_tool("t3_send", thread="thread-2", message="Carry on")
        self.assertEqual(self.cli.call_args.args[2], "thread-2")
        self.assertEqual(self.cli.call_args.kwargs["stdin"], "Carry on")
        t3.remember.assert_called_once()

    def test_a_takeover_needs_no_restart(self):
        self.setup_as({"thread": "thread-9"})
        self.run_tool("t3_send", thread="coordinator", message="Fix the parser")
        self.assertEqual(self.cli.call_args.args[2], "thread-9")

    def test_show_gives_the_log_and_the_thread(self):
        with patch.object(t3, "show_thread", AsyncMock(return_value="Coordinator: completed")):
            text = self.run_tool("t3_show", thread="coordinator")
        self.assertIn("parser fix", text)
        self.assertIn("Coordinator: completed", text)

    def test_show_gives_the_log_when_t3_is_closed(self):
        with patch.object(t3, "show_thread", AsyncMock(side_effect=RuntimeError("T3 Code is not running"))):
            text = self.run_tool("t3_show", thread="coordinator")
        self.assertIn("parser fix", text)
        self.assertIn("T3 Code is not running", text)

    def test_a_long_log_leaves_room_for_the_thread(self):
        self.log.write_text("x" * 20000, encoding="utf-8")
        with patch.object(t3, "show_thread", AsyncMock(return_value="Coordinator: completed")):
            self.assertIn("Coordinator: completed", self.run_tool("t3_show", thread="coordinator"))

    def test_none_set_up_says_so_and_sends_nothing(self):
        (self.folder / "coordinator.json").unlink()
        self.assertIn("No coordinator", self.run_tool("t3_send", thread="coordinator", message="Fix the parser"))
        self.assertIn("No coordinator", self.run_tool("t3_show", thread="coordinator"))
        self.cli.assert_not_called()


class GuardTest(unittest.TestCase):
    """Naming the coordinator is an order to an agent, like naming a thread; asking about it is not."""

    def test_orders(self):
        for said in ("give this to the coordinator", "tell the coordinator to add dark mode to west",
                     "have the coordinator fix the parser", "send that to the coordinator"):
            self.assertTrue(taint.asked("t3_send", said), said)

    def test_reads(self):
        for said in ("what is the coordinator doing?", "tell me what the coordinator did to fix it",
                     "the coordinator said to restart it", "read me the coordinator log", "show me the coordinator's log",
                     "did the coordinator finish?"):
            self.assertFalse(taint.asked("t3_send", said), said)

    def test_a_page_cannot_hand_it_work(self):
        self.assertFalse(taint.excused("t3_send", ["read_web_page"], "what does this page say?", {"thread": "coordinator"}))


if __name__ == "__main__":
    unittest.main()
