"""The t3_answer and t3_stop tools (plugins/t3_actions.py): which waiting thread a spoken or written answer reaches."""
import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from app import t3_live, taint, tool_families
from plugins import t3_actions


def waiting(tid, project, title="job", kind="approval"):
    return {"thread": tid, "project": project, "title": title, "kind": kind, "request_kind": "command" if kind == "approval" else "user_input",
            "ref": tid[-6:].rjust(6, "0")}


class AnswerToolTests(unittest.TestCase):
    def call(self, **args):
        return asyncio.run(t3_actions.t3_answer(args, None))

    def test_project_picks_the_one_waiting_there_with_its_ref(self):
        found = [waiting("t-flights", "Flights"), waiting("t-nova", "waifu")]
        with patch.object(t3_live, "waiting", AsyncMock(return_value=found)), \
                patch.object(t3_live, "respond", AsyncMock(return_value="Approved.")) as respond:
            self.assertEqual(self.call(project="flights", decision="approve"), "Approved.")
        respond.assert_awaited_once_with("t-flights", decision="approve", answer=None, ref=found[0]["ref"], feedback="")

    def test_several_waiting_asks_which_and_marks_titles_untrusted(self):
        found = [waiting("t-1", "Flights", "Fix hotels"), waiting("t-2", "Flights", "Fix cars", kind="question")]
        with patch.object(t3_live, "waiting", AsyncMock(return_value=found)), \
                patch.object(t3_live, "respond", AsyncMock()) as respond:
            said = self.call(project="Flights", decision="approve")
        respond.assert_not_awaited()
        self.assertIn("t-1", said)
        self.assertIn("ask a question", said)
        self.assertTrue(taint.brings_outside_text("t3_answer", said))   # the titles taint the rest of the turn

    def test_nothing_waiting(self):
        with patch.object(t3_live, "waiting", AsyncMock(return_value=[])):
            self.assertIn("No T3 Code agent is waiting", self.call(decision="approve"))

    def test_a_thread_id_goes_straight_through_and_refusals_are_said(self):
        with patch.object(t3_live, "respond", AsyncMock(side_effect=t3_live.Refused("moved on"))) as respond:
            self.assertEqual(self.call(thread="t-9", decision="approve", ref="abc123"), "Not answered: moved on")
        respond.assert_awaited_once_with("t-9", decision="approve", answer=None, ref="abc123", feedback="")

    def test_registered_offered_and_held_after_outside_text(self):
        for name in ("t3_answer", "t3_stop"):
            self.assertIn(name, tool_families.CORE)
            self.assertIn(name, taint.ACTING)
            self.assertEqual(taint.refusal(name, {}), taint.HELD)

    def test_stop(self):
        with patch.object(t3_live, "stop", AsyncMock(return_value="Stopped.")) as stop:
            self.assertEqual(asyncio.run(t3_actions.t3_stop({"thread": "t-1"}, None)), "Stopped.")
        stop.assert_awaited_once_with("t-1", "Stopped from Nova")


if __name__ == "__main__":
    unittest.main()
