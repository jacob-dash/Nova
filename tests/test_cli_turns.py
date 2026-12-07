"""How a turn through the Claude CLI picks its model and what it sends
(app/cli.py): the chat model opens, the tool model takes over once a tool has
been called, and the memories are sent again only when they change."""
import asyncio
import unittest
from unittest.mock import patch

from app import cli
from app.hearing import delivery_context

CFG = {"provider": "claude", "backend": "cli", "claude_model": "claude-haiku-5-5",
       "claude_tool_model": "claude-sonnet-5-5", "anthropic_key_file": "",
       "models": {"chat": {"provider": "claude", "model": "claude-haiku-5-5"},
                  "tools": {"provider": "claude", "model": "claude-sonnet-5-5"}}}
CHAT, TOOL = CFG["claude_model"], CFG["claude_tool_model"]
MEMORIES = "## Things you remember\n#1: likes otters"


def said(text, row=1):
    return [(row, {"role": "user", "content": text})]


def context(spoken="", memories=MEMORIES):
    """The changing half of the prompt, as server.system_prompt lays it out."""
    return "## Environment\nNow: Saturday" + (f"\n{spoken}" if spoken else "") + f"\n\n{memories}"


class FakeProc:
    """A CLI process that answers every control request and keeps what it was sent."""

    def __init__(self, model=CHAT):
        self.model, self.known = model, {model}
        self.fresh, self.clean, self.first_id, self.mark, self.told = False, True, None, 0, None
        self.events = asyncio.Queue()
        self.controls, self.sent = [], []

    def alive(self):
        return True

    def last_error(self):
        return ""

    async def control(self, request, timeout):
        self.controls.append(request)
        await asyncio.sleep(0)
        return {}

    async def send(self, message):
        self.sent.append(message)

    def stream(self, *events):
        for event in events:
            self.events.put_nowait({"type": "stream_event", "event": event})


async def unheard(text):
    pass


class OpeningModelTest(unittest.TestCase):
    def test_the_chat_model_opens_a_job(self):
        self.assertEqual(cli.CliTurn(CFG, ("", ""), said("Open notepad")).model, CHAT)
        self.assertEqual(cli.CliTurn(CFG, ("", ""), said("How are you?")).model, CHAT)

    def test_a_picture_is_studied_by_the_tool_model(self):
        turn = cli.CliTurn(CFG, ("", ""), said("Look at this"), images={1: [{"data": "", "media_type": "image/png"}]})
        self.assertEqual(turn.model, TOOL)

    def test_quick_start_can_be_switched_off(self):
        slow = {**CFG, "claude_quick_start": False}
        self.assertEqual(cli.CliTurn(slow, ("", ""), said("Open notepad")).model, TOOL)
        self.assertEqual(cli.CliTurn(slow, ("", ""), said("How are you?")).model, CHAT)

    def test_unprompted_chatter_stays_on_the_chat_model(self):
        self.assertEqual(cli.CliTurn(CFG, ("", ""), said("Open notepad"), nudge="(say something)").model, CHAT)


class WhatIsSentTest(unittest.TestCase):
    def texts(self, turn, proc):
        return [block["text"] for block in turn._content(proc)]

    def test_how_it_was_said_does_not_send_the_memories_again(self):
        proc = FakeProc()
        first = self.texts(cli.CliTurn(CFG, ("", context()), said("hi")), proc)
        self.assertFalse(any("memories have changed" in text for text in first))
        spoken = delivery_context({"pitch_movement": "varied"})
        self.assertTrue(spoken)
        for cue in (spoken, "", delivery_context({"pitch_movement": "steady"})):
            sent = self.texts(cli.CliTurn(CFG, ("", context(cue)), said("hi")), proc)
            self.assertFalse(any("memories have changed" in text for text in sent), cue)
            self.assertEqual(any("Current spoken turn" in text for text in sent), bool(cue))

    def test_changed_memories_are_sent(self):
        proc = FakeProc()
        self.texts(cli.CliTurn(CFG, ("", context()), said("hi")), proc)
        sent = self.texts(cli.CliTurn(CFG, ("", context(memories=MEMORIES + "\n#2: owns a cat")), said("hi")), proc)
        self.assertTrue(any("memories have changed" in text and "owns a cat" in text for text in sent))


class TakingOverTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        for name in ("save", "drop_pending"):
            saving = patch.object(cli._b, name)
            saving.start()
            self.addCleanup(saving.stop)

    async def test_the_tool_model_takes_over_while_the_tools_run(self):
        proc = FakeProc()
        turn = cli.CliTurn(CFG, ("", context()), said("Open notepad"))
        turn.proc = proc
        proc.stream(
            {"type": "message_start", "message": {"model": CHAT, "usage": {}}},
            {"type": "content_block_start", "index": 0,
             "content_block": {"type": "tool_use", "id": "call-1", "name": cli.PREFIX + "open"}},
            {"type": "content_block_delta", "index": 0,
             "delta": {"type": "input_json_delta", "partial_json": '{"target": "notepad"}'}},
            {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {}},
            {"type": "message_stop"},
        )
        text, calls = await turn._listen(unheard, True)
        self.assertEqual(calls, [{"id": "call-1", "name": "open", "args": {"target": "notepad"}}])
        self.assertIsNotNone(turn.switch)       # begun at once, not when the results come back
        turn.add_results([(calls[0], "Opened.", True)])
        waiting = cli._b.pending["call-1"] = asyncio.get_running_loop().create_future()
        try:
            await turn._deliver()
        finally:
            cli._b.pending.pop("call-1", None)
        self.assertEqual(proc.controls, [{"subtype": "set_model", "model": TOOL}])
        self.assertEqual((proc.model, turn.model), (TOOL, TOOL))
        self.assertEqual(waiting.result()["content"][0]["text"], "Opened.")

    async def test_refused_tools_do_not_move_the_turn(self):
        proc = FakeProc()
        turn = cli.CliTurn(CFG, ("", context()), said("*pats your head*"))
        turn.proc = proc
        proc.stream(
            {"type": "message_start", "message": {"model": CHAT, "usage": {}}},
            {"type": "content_block_start", "index": 0,
             "content_block": {"type": "tool_use", "id": "call-2", "name": cli.PREFIX + "open"}},
            {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {}},
            {"type": "message_stop"},
        )
        proc.events.put_nowait({"type": "result"})
        refused = cli._b.pending["call-2"] = asyncio.get_running_loop().create_future()
        try:
            with patch.object(cli._b, "result_for", return_value=refused):
                text, calls = await turn._listen(unheard, False)
        finally:
            cli._b.pending.pop("call-2", None)
        self.assertEqual(calls, [])
        self.assertIsNone(turn.switch)
        self.assertEqual(proc.controls, [])

    async def test_a_new_process_meets_the_tool_model_before_it_is_needed(self):
        proc = FakeProc()

        async def started(*args):
            return proc

        with patch.object(cli._b, "start", started), patch.object(cli, "usable", return_value=True):
            await cli.prepare(CFG, lambda: ("", ""), lambda: [], lambda: False)
            await cli.prepare(CFG, lambda: ("", ""), lambda: [], lambda: False)
        # Once, and it is left on the chat model for the next reply.
        self.assertEqual([c["model"] for c in proc.controls], [TOOL, CHAT])
        self.assertEqual(proc.model, CHAT)

    async def test_nothing_is_kept_warm_before_a_process_has_run(self):
        with patch.object(cli, "usable", return_value=False), \
                patch.object(asyncio, "create_subprocess_exec") as started:
            self.assertEqual(await cli.keep_warm(CFG, lambda: False), [])
        with patch.object(cli, "usable", return_value=True), patch.object(cli, "DIR", cli.DIR / "no-such-folder"), \
                patch.object(asyncio, "create_subprocess_exec") as started_without_files:
            self.assertEqual(await cli.keep_warm(CFG, lambda: False), [])
        started.assert_not_called()
        started_without_files.assert_not_called()

    async def test_a_reply_under_way_is_not_joined_by_the_warming(self):
        with patch.object(cli, "usable", return_value=True), patch.object(cli.Path, "is_file", return_value=True), \
                patch.object(asyncio, "create_subprocess_exec") as started:
            self.assertEqual(await cli.keep_warm(CFG, lambda: True), [])
        started.assert_not_called()


if __name__ == "__main__":
    unittest.main()
