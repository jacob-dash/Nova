"""When a model declines a turn (stop_reason "refusal"), the turn is asked again
on a stronger model instead of ending in "declined to answer" (app/cli.py,
app/llm.py). Turns about monitored 4chan threads open on the tool model, since
the small chat model is the one that declines that material most often."""
import asyncio
import types
import unittest
from unittest.mock import patch

from app import cli, llm
from tests.test_cli_turns import CFG, CHAT, TOOL, FakeProc, context, said, unheard

DEEP = "claude-opus-5-5"
CFG = {**CFG, "claude_refusal_model": DEEP}


def answer(model, text="", stop="end_turn"):
    """The stream events of one assistant message."""
    events = [{"type": "message_start", "message": {"model": model, "usage": {}}}]
    if text:
        events += [{"type": "content_block_start", "index": 0, "content_block": {"type": "text"}},
                   {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text}}]
    return events + [{"type": "message_delta", "delta": {"stop_reason": stop}, "usage": {}},
                     {"type": "message_stop"}]


def queue(proc, *messages):
    for events in messages:
        proc.stream(*events)
        proc.events.put_nowait({"type": "result"})


class RoughMaterialTest(unittest.TestCase):
    def test_words_about_4chan_count(self):
        for text in ("what's happening in the 4chan thread", "check /pol/ for me", "anything new on /g/?",
                     "summarise the tracked threads"):
            self.assertTrue(llm.rough_material(said(text)), text)

    def test_ordinary_talk_and_paths_do_not(self):
        for text in ("How are you?", "open C:/c/Users/thing", "50/50 chance", "and/or"):
            self.assertFalse(llm.rough_material(said(text)), text)

    def test_a_thread_tool_in_view_counts(self):
        rows = [(1, {"role": "user", "content": "what's up there"}),
                (2, {"role": "assistant", "content": "", "tool_calls": [
                    {"id": "c", "function": {"name": "thread_tracker", "arguments": {}}}]}),
                (3, {"role": "tool", "tool_name": "thread_tracker", "content": "No.1 \"x\""}),
                (4, {"role": "user", "content": "thanks"})]
        self.assertTrue(llm.rough_material(rows))
        through_use_tool = [(1, {"role": "assistant", "content": "", "tool_calls": [
            {"id": "c", "function": {"name": "use_tool", "arguments": {"name": "thread_track"}}}]}),
            (2, {"role": "user", "content": "ok"})]
        self.assertTrue(llm.rough_material(through_use_tool))

    def test_cli_turn_about_threads_opens_on_the_tool_model(self):
        self.assertEqual(cli.CliTurn(CFG, ("", ""), said("what's new in the /a/ thread")).model, TOOL)
        self.assertEqual(cli.CliTurn(CFG, ("", ""), said("How are you?")).model, CHAT)

    def test_refusal_chain(self):
        self.assertEqual(llm.next_after_refusal(CFG, [CHAT]), TOOL)
        self.assertEqual(llm.next_after_refusal(CFG, [CHAT, TOOL]), DEEP)
        self.assertIsNone(llm.next_after_refusal(CFG, [CHAT, TOOL, DEEP]))
        self.assertIsNone(llm.next_after_refusal({**CFG, "claude_refusal_model": ""}, [CHAT, TOOL]))
        self.assertEqual(llm.next_after_refusal({k: v for k, v in CFG.items() if k != "claude_refusal_model"},
                                                [CHAT, TOOL]), llm.DEFAULT_REFUSAL_MODEL)


class CliRetryTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        for name in ("save", "drop_pending", "touch"):
            saving = patch.object(cli._b, name)
            saving.start()
            self.addCleanup(saving.stop)

    def turn(self, proc):
        turn = cli.CliTurn(CFG, ("", context()), said("How are you?"))
        turn.proc = proc
        return turn

    async def test_a_refused_reply_is_asked_again_on_the_tool_model(self):
        proc = FakeProc()
        queue(proc, answer(CHAT, stop="refusal"), answer(TOOL, "[neutral] Here it is."))
        text, calls = await self.turn(proc)._listen(unheard, True)
        self.assertEqual((text, calls), ("[neutral] Here it is.", []))
        self.assertEqual(proc.controls, [{"subtype": "set_model", "model": TOOL}])
        self.assertEqual(len(proc.sent), 1)   # one note asking it to answer again
        self.assertEqual(proc.model, TOOL)

    async def test_then_on_the_refusal_model(self):
        proc = FakeProc()
        queue(proc, answer(CHAT, stop="refusal"), answer(TOOL, stop="refusal"), answer(DEEP, "[neutral] Done."))
        text, _ = await self.turn(proc)._listen(unheard, True)
        self.assertEqual(text, "[neutral] Done.")
        self.assertEqual([c["model"] for c in proc.controls], [TOOL, DEEP])

    async def test_cut_off_mid_sentence_is_also_asked_again(self):
        proc = FakeProc()
        queue(proc, answer(CHAT, "[neutral] So the thread", stop="refusal"), answer(TOOL, " says this."))
        text, _ = await self.turn(proc)._listen(unheard, True)
        self.assertEqual(text, " says this.")

    async def test_when_every_model_declines_it_is_still_refused(self):
        proc = FakeProc()
        queue(proc, answer(CHAT, stop="refusal"), answer(TOOL, stop="refusal"), answer(DEEP, stop="refusal"))
        with patch("builtins.print") as printed:
            with self.assertRaises(llm.Refused):
                await self.turn(proc)._listen(unheard, True)
        logged = " ".join(str(c.args[0]) for c in printed.call_args_list)
        self.assertIn("[refusal]", logged)
        self.assertIn(DEEP, logged)


class ApiRetryTest(unittest.IsolatedAsyncioTestCase):
    async def test_the_api_turn_escalates_the_same_way(self):
        turn = llm.ClaudeTurn(CFG, ("", ""), said("How are you?"), None)
        asked = []
        replies = {CHAT: "refusal", TOOL: "refusal", DEEP: "end_turn"}

        async def ask(model, on_delta, allow_tools):
            asked.append(model)
            content = [] if replies[model] == "refusal" else [types.SimpleNamespace(type="text", text="ok")]
            return types.SimpleNamespace(stop_reason=replies[model], content=content)

        with patch.object(turn, "_ask", ask):
            text, calls = await turn.step(unheard)
        self.assertEqual(asked, [CHAT, TOOL, DEEP])
        self.assertEqual((text, calls), ("ok", []))


if __name__ == "__main__":
    unittest.main()
