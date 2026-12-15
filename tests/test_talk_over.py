"""Talking to her while she works (app/server.py Session.hear): a new message from the owner
does not end a turn that is running a tool or giving a report. It waits and is answered next;
the work goes on and its result is still said. Only plain talk is cut off by more talk.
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


class Turn:
    """A model that says each scripted line and makes each scripted call."""

    def __init__(self, script, wait=0.0):
        self.script, self.wait = list(script), wait

    async def step(self, on_delta, allow_tools=True):
        text, calls = self.script.pop(0)
        for word in [w for w in text.split(" ") if w]:
            await on_delta(word + " ")
            await asyncio.sleep(self.wait)
        for c in calls:
            await on_delta.calling(c["name"])
        return text, calls

    def add_results(self, results, images=None):
        pass


def call(name="system_status", args=None, n=1):
    return [{"id": f"c{n}", "name": name, "args": args or {}}]


class TalkOverTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from app import server
        self.server = server
        live_control.reset()
        self.temp = tempfile.TemporaryDirectory()
        self.memory = Memory(Path(self.temp.name) / "memory.db")
        self.tool_done = asyncio.Event()      # the long tool finishes when this is set
        self.ran, self.finished = [], []

        async def run_tool(name, args, memory, cfg):
            self.ran.append(name)
            await self.tool_done.wait()
            self.finished.append(name)
            return "all 12 services are up"

        self.turns = []                       # one scripted model per turn, in the order they start

        self.patches = [
            patch.multiple(server, memory=self.memory, companion=Companion(self.temp.name), run_tool=run_tool,
                           rules=Rules(self.temp.name, {"approvals": {"timeout_seconds": 5}}),
                           make_turn=lambda *a, **k: self.turns.pop(0), summarize_later=MagicMock(),
                           learn_later=MagicMock(), ready_cli=MagicMock(), sessions=[],
                           quiet_status=lambda *a: {"active": False}),    # whatever the hour the test runs at
            patch.object(server.recall, "related", lambda *a, **k: ""),
            patch.object(server.trigger_sources, "push", MagicMock()),
            patch.dict(server.CFG, {"quick_lead_in": False, "carry_outside_caution": False}),
        ]
        for p in self.patches:
            p.start()
        self.session = server.Session(SimpleNamespace(send_json=AsyncMock()))
        server.sessions.append(self.session)

    async def asyncTearDown(self):
        self.tool_done.set()
        self.session.waiting.clear()
        await self.session.cancel()
        live_control.reset()
        for p in reversed(self.patches):
            p.stop()
        self.memory.db.close()
        self.temp.cleanup()

    def sent(self, session=None):
        return [c.args[0] for c in (session or self.session).ws.send_json.await_args_list]

    def kinds(self):
        return [e["type"] for e in self.sent()]

    def said(self):
        return "".join(e["text"] for e in self.sent() if e["type"] == "delta").strip()

    def history(self):
        return [(m["role"], m["content"].strip()) for _, m in self.memory.context_rows()]

    async def until(self, check, what, seconds=3.0):
        for _ in range(int(seconds / 0.01)):
            if check():
                return
            await asyncio.sleep(0.01)
        self.fail(f"never happened: {what}")

    async def idle(self):
        await self.until(lambda: not (self.session.task and not self.session.task.done()) and not self.session.waiting,
                         "she finished everything")

    async def start_work(self):
        """She is asked to check the services and the (long) tool is running."""
        self.turns.append(Turn([("Checking.", call()), ("Everything is up.", [])]))
        await self.session.hear(user_text="check the services")
        await self.until(lambda: self.ran, "the tool started")

    async def test_talking_does_not_end_a_running_tool_and_is_answered_next(self):
        await self.start_work()
        self.turns.append(Turn([("It is ten past nine.", [])]))
        await self.session.hear(user_text="what time is it?")
        await asyncio.sleep(0.05)
        self.assertEqual(self.finished, [], "the tool was not left to run")
        self.assertFalse(self.session.task.done(), "the turn that was working ended")
        self.assertIn("queued", self.kinds())
        self.assertNotIn("done", self.kinds())

        self.tool_done.set()
        await self.idle()
        self.assertEqual(self.finished, ["system_status"])
        # The work was reported, then the new message answered: in that order, each ended with its own 'done'.
        self.assertEqual(self.said(), "Checking. Everything is up. It is ten past nine.")
        self.assertEqual(self.kinds().count("done"), 2)
        self.assertEqual([text for role, text in self.history() if role != "tool"],
                         ["check the services", "Checking.", "Everything is up.", "what time is it?", "It is ten past nine."])
        self.assertEqual([text for role, text in self.history() if role == "tool"], ["all 12 services are up"])

    async def test_several_messages_wait_in_the_order_they_were_said(self):
        await self.start_work()
        self.turns += [Turn([("One.", [])]), Turn([("Two.", [])])]
        await self.session.hear(user_text="first")
        await self.session.hear(user_text="second")
        self.tool_done.set()
        await self.idle()
        self.assertEqual(self.said(), "Checking. Everything is up. One. Two.")
        self.assertEqual(self.kinds().count("done"), 3)

    async def test_plain_talk_is_still_cut_off_by_more_talk(self):
        self.turns.append(Turn([("This is a long answer that goes on and on and on and on.", [])], wait=0.05))
        await self.session.hear(user_text="tell me a story")
        await self.until(lambda: self.said(), "she began to answer")
        self.turns.append(Turn([("Sure.", [])]))
        await self.session.hear(user_text="never mind, stop")
        await self.idle()
        self.assertNotIn("queued", self.kinds())
        self.assertTrue(self.said().endswith("Sure."))
        self.assertNotIn("on and on and on and on.", self.said())
        self.assertEqual(self.kinds().count("done"), 2)

    async def test_a_report_she_is_giving_is_finished_first(self):
        # A finished background task (a T3 job, a reminder) is said through speak_up: a nudge turn.
        self.turns.append(Turn([("Your build finished and all tests pass.", [])], wait=0.03))
        self.assertTrue(await self.server.speak_up("(A T3 job finished: tell the user.)", notice="Build done"))
        await self.until(lambda: self.said(), "she began the report")
        self.turns.append(Turn([("Half past.", [])]))
        await self.session.hear(user_text="what time is it?")
        await self.idle()
        self.assertEqual(self.said(), "Your build finished and all tests pass. Half past.")

    async def test_idle_chatter_is_not_a_report(self):
        self.turns.append(Turn([("I was just thinking about foxes and how they sleep.", [])], wait=0.05))
        self.session.begin(nudge=self.server.IDLE_NUDGE)
        await self.until(lambda: self.said(), "she began to chat")
        self.turns.append(Turn([("Half past.", [])]))
        await self.session.hear(user_text="what time is it?")
        await self.idle()
        self.assertNotIn("how they sleep.", self.said())
        self.assertTrue(self.said().endswith("Half past."))

    async def test_cutting_in_on_her_voice_does_not_stop_work_but_the_stop_button_does(self):
        await self.start_work()
        await self.server.take_stop(self.session, {"type": "stop", "voice": True})    # the mic heard the owner over her
        await asyncio.sleep(0.05)
        self.assertFalse(self.session.task.done())
        self.assertNotIn("done", self.kinds())
        await self.server.take_stop(self.session, {"type": "stop"})                   # the Stop button, Esc
        self.assertTrue(self.session.task.done())
        self.assertEqual(self.finished, [])
        self.assertEqual(self.kinds().count("done"), 1)

    async def test_cutting_in_on_her_voice_still_ends_plain_talk(self):
        self.turns.append(Turn([("This is a long answer that goes on and on and on and on.", [])], wait=0.05))
        await self.session.hear(user_text="tell me a story")
        await self.until(lambda: self.said(), "she began to answer")
        await self.server.take_stop(self.session, {"type": "stop", "voice": True})
        self.assertTrue(self.session.task.done())

    async def test_stop_ends_the_work_and_what_waited_is_answered(self):
        await self.start_work()
        self.turns.append(Turn([("Half past.", [])]))
        await self.session.hear(user_text="what time is it?")
        await self.server.take_stop(self.session, {"type": "stop"})
        await self.idle()
        self.assertEqual(self.finished, [])
        self.assertTrue(self.said().endswith("Half past."))
        self.assertEqual(self.kinds().count("done"), 2)

    async def test_the_stop_key_drops_what_waited_too(self):
        await self.start_work()
        await self.session.hear(user_text="what time is it?")
        await self.server.stop_all()
        await asyncio.sleep(0.05)
        self.assertTrue(self.session.task.done())
        self.assertEqual(self.session.waiting, [])
        self.assertEqual(self.said(), "Checking.")
        self.assertEqual(self.kinds().count("done"), 2)      # one for each message the page sent

    async def test_a_request_for_an_ok_does_not_hold_up_the_next_message(self):
        # She waits for an OK (a risky command). The owner says something else instead of answering:
        # the request counts as not allowed, she is told why, and the new message is answered next.
        ask = call("run_powershell", {"command": "git reset --hard"})
        self.turns.append(Turn([("Resetting.", ask), ("I did not reset it.", [])]))
        await self.session.hear(user_text="reset the repo")
        await self.until(lambda: self.session.pending, "she asked for an OK")
        self.turns.append(Turn([("Half past.", [])]))
        await self.session.hear(user_text="what time is it?")
        await self.idle()
        self.assertEqual(self.ran, [])
        self.assertEqual(self.said(), "Resetting. I did not reset it. Half past.")
        result = [text for role, text in self.history() if role == "tool"][0]
        self.assertIn("said something else", result)

    async def test_no_more_than_a_few_wait(self):
        await self.start_work()
        for n in range(self.server.WAITING_MOST):
            await self.session.hear(user_text=f"message {n}")
        before = self.kinds().count("done")
        await self.session.hear(user_text="one too many")
        self.assertEqual(len(self.session.waiting), self.server.WAITING_MOST)
        self.assertEqual(self.kinds()[-2:], ["error", "done"])
        self.assertEqual(self.kinds().count("done"), before + 1)
        self.session.waiting.clear()

    async def test_another_program_speaking_for_the_owner_is_as_before(self):
        # The Discord bridge drops everything up to the next 'done' after a new message: until it
        # learns otherwise, its messages end the turn under way as they always did.
        self.session.remote = "Discord"
        await self.start_work()
        self.turns.append(Turn([("Half past.", [])]))
        await self.session.hear(user_text="what time is it?")
        await self.idle()
        self.assertEqual(self.finished, [])
        self.assertNotIn("queued", self.kinds())
        self.assertTrue(self.said().endswith("Half past."))

    async def test_nothing_starts_after_the_page_is_gone(self):
        await self.start_work()
        await self.session.hear(user_text="what time is it?")
        await self.session.close()
        await asyncio.sleep(0.05)
        self.assertTrue(self.session.task.done())
        self.assertEqual(self.session.waiting, [])
        self.assertEqual(self.said(), "Checking.")


if __name__ == "__main__":
    unittest.main()
