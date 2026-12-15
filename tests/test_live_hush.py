"""Short status in the reply loop (app/server.py, app/live_control.py): while a live desktop
session is working, what she writes before a tool call is not sent to the page; her first
line, a blocker and her last word are. No model, no screen."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from PIL import Image

from app import live_control, live_frames, llm, tools  # noqa: F401 (llm loads the plugins in order)
from app.companion import Companion
from app.memory import Memory


class Turn:
    """A model that says each scripted line and makes each scripted call."""

    def __init__(self, script):
        self.script, self.allowed = list(script), []

    async def step(self, on_delta, allow_tools=True):
        self.allowed.append(bool(allow_tools))
        text, calls = self.script.pop(0) if allow_tools else ("Out of rounds.", [])
        for word in text.split(" "):
            await on_delta(word + " ")
        if calls:
            await on_delta.calling()
        return text, calls

    def add_results(self, results, images=None):
        pass


def call(n):
    return [{"id": f"c{n}", "name": "desktop_live", "args": {"action": "act"}}]


class HushTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from app import server
        self.server = server
        live_control.reset()
        self.temp = tempfile.TemporaryDirectory()
        self.memory = Memory(Path(self.temp.name) / "memory.db")
        self.patches = patch.multiple(server, memory=self.memory, companion=Companion(self.temp.name))
        self.patches.start()
        self.session = server.Session(SimpleNamespace(send_json=AsyncMock()))
        self.live = None

    async def asyncTearDown(self):
        live_control.reset()
        self.patches.stop()
        self.memory.db.close()
        self.temp.cleanup()

    def start_live(self, **settings):
        grab = lambda: live_frames.Frame(Image.new("RGB", (640, 360)))
        self.live = live_control.begin(live_control.Session("t", "monitor 1", grab, settings))

    async def respond(self, script, after_call=None):
        turn = Turn(script)
        ran = []

        async def run_tools(calls, **_):
            ran.append(calls[0]["id"])
            if after_call:
                after_call(len(ran))
            return [], {}

        self.session._run_tools = run_tools
        with patch.object(self.server, "make_turn", lambda *a, **k: turn):
            await self.session._respond(None, True)
        sent = [c.args[0] for c in self.session.ws.send_json.await_args_list]
        said = "".join(e["text"] for e in sent if e["type"] == "delta").strip()
        return said, [e["type"] for e in sent], turn

    async def test_without_a_session_everything_is_said(self):
        said, kinds, _ = await self.respond([("Clicking it.", call(1)), ("Done.", [])])
        self.assertEqual(said, "Clicking it. Done.")
        self.assertIn("speak_now", kinds)

    async def test_start_and_finish_are_said_and_the_middle_is_not(self):
        script = [("On it.", call(1)), ("Now the menu.", call(2)), ("Typing the name.", call(3)), ("", call(4)),
                  ("Renamed the file.", [])]

        def after(n):
            if n == 1:
                self.start_live()                    # the first call was start
            if n == 4:
                self.live.end("she finished")        # the last was stop

        said, kinds, _ = await self.respond(script, after)
        self.assertEqual(said, "On it. Renamed the file.")
        self.assertEqual(kinds.count("speak_now"), 1)     # only her first line was spoken before a call

    async def test_a_blocker_is_said(self):
        script = [("On it.", call(1)), ("Clicking send.", call(2)), ("I need your OK to send it.", call(3)),
                  ("Sent.", [])]

        def after(n):
            if n == 1:
                self.start_live()
            if n == 2:
                self.live.speak = True               # run_batch held a step for the user's OK
            if n == 3:
                self.live.end("done")

        said, _, _ = await self.respond(script, after)
        self.assertEqual(said, "On it. I need your OK to send it. Sent.")

    async def test_her_last_word_is_said_even_with_the_session_still_on(self):
        self.start_live()
        said, _, _ = await self.respond([("Quietly.", call(1)), ("All done, the form is filled in.", [])])
        self.assertEqual(said, "All done, the form is filled in.")

    async def test_short_status_off_says_everything(self):
        self.start_live(short_status=False)
        said, _, _ = await self.respond([("Step one.", call(1)), ("Done.", [])])
        self.assertEqual(said, "Step one. Done.")

    async def test_a_session_gets_more_rounds_and_the_limit_still_holds(self):
        self.start_live(max_rounds=9)
        script = [("", call(n)) for n in range(1, 30)]
        said, _, turn = await self.respond(script)
        self.assertEqual(turn.allowed, [True] * 9 + [False])
        self.assertEqual(said, "Out of rounds.")

    async def test_without_a_session_the_old_limit_holds(self):
        _, _, turn = await self.respond([("", call(n)) for n in range(1, 30)])
        self.assertEqual(turn.allowed, [True] * self.server.MAX_TOOL_ROUNDS + [False])

    async def test_the_limit_drops_back_when_the_session_ends(self):
        self.start_live(max_rounds=20)
        _, _, turn = await self.respond([("", call(n)) for n in range(1, 30)],
                                        lambda n: self.live.end("cost cap") if n == 8 else None)
        self.assertEqual(turn.allowed, [True] * 8 + [False])   # round 9 is past the ordinary 6: she must report


if __name__ == "__main__":
    unittest.main()
