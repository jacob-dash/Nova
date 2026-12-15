"""A quick lead-in (app/server.py): when she starts a tool call on her first round without having said
anything, a short line is spoken at once, so the owner is not left in silence while the tool runs.
No model, no screen."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app import live_control, live_frames, llm, tools  # noqa: F401 (llm loads the plugins in order)
from app.companion import Companion
from app.memory import Memory
from PIL import Image


class Turn:
    """A model that says each scripted line and makes each scripted call."""

    def __init__(self, script):
        self.script = list(script)

    async def step(self, on_delta, allow_tools=True):
        text, calls = self.script.pop(0) if allow_tools else ("Out of rounds.", [])
        for word in [w for w in text.split(" ") if w]:
            await on_delta(word + " ")
        for c in calls:
            await on_delta.calling(c["name"])
        return text, calls

    def add_results(self, results, images=None):
        pass


def call(name="get_weather", n=1):
    return [{"id": f"c{n}", "name": name, "args": {}}]


class LeadInTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from app import server
        self.server = server
        live_control.reset()
        self.temp = tempfile.TemporaryDirectory()
        self.memory = Memory(Path(self.temp.name) / "memory.db")
        self.patches = patch.multiple(server, memory=self.memory, companion=Companion(self.temp.name))
        self.patches.start()
        self.cfg = patch.dict(server.CFG, {"quick_lead_in": True})
        self.cfg.start()
        self.session = server.Session(SimpleNamespace(send_json=AsyncMock()))

    async def asyncTearDown(self):
        live_control.reset()
        self.cfg.stop()
        self.patches.stop()
        self.memory.db.close()
        self.temp.cleanup()

    async def respond(self, script, user_text="what's the weather?"):
        turn = Turn(script)
        heard_before_tool = []

        async def run_tools(calls, **_):
            sent = [c.args[0] for c in self.session.ws.send_json.await_args_list]
            heard_before_tool.append(("".join(e["text"] for e in sent if e["type"] == "delta").strip(),
                                      any(e["type"] == "speak_now" for e in sent)))
            return [], {}

        self.session._run_tools = run_tools
        with patch.object(self.server, "make_turn", lambda *a, **k: turn):
            await self.session._respond(None, True, user_text=user_text)
        sent = [c.args[0] for c in self.session.ws.send_json.await_args_list]
        said = "".join(e["text"] for e in sent if e["type"] == "delta").strip()
        return said, heard_before_tool

    def stored(self):
        return [m["content"] for _, m in self.memory.context_rows() if m["role"] == "assistant"]

    async def test_a_silent_first_call_gets_a_lead_in(self):
        said, before = await self.respond([("", call()), ("It is snowing.", [])])
        line, spoken = before[0]
        self.assertIn(line, self.server.LEAD_INS)
        self.assertTrue(spoken)
        self.assertEqual(said, f"{line} It is snowing.")
        self.assertEqual(self.stored()[0].strip(), line)   # her history shows what the owner heard

    async def test_her_own_lead_in_is_kept(self):
        said, before = await self.respond([("Checking the sky.", call()), ("It is snowing.", [])])
        self.assertEqual(before[0][0], "Checking the sky.")
        self.assertEqual(said, "Checking the sky. It is snowing.")

    async def test_only_the_first_round(self):
        said, _ = await self.respond([("Looking.", call()), ("", call("system_status", 2)), ("Fine.", [])])
        self.assertEqual(said, "Looking. Fine.")

    async def test_not_for_remember(self):
        said, before = await self.respond([("", call("remember")), ("Noted.", [])])
        self.assertEqual(before[0][0], "")
        self.assertEqual(said, "Noted.")

    async def test_not_without_the_owner_speaking(self):
        said, _ = await self.respond([("", call()), ("It is snowing.", [])], user_text=None)
        self.assertEqual(said, "It is snowing.")

    async def test_not_while_hushed(self):
        live_control.begin(live_control.Session("t", "monitor 1", lambda: live_frames.Frame(Image.new("RGB", (64, 36))), {}))
        said, _ = await self.respond([("", call("desktop_live")), ("Done.", [])])
        self.assertEqual(said, "Done.")

    async def test_off_in_config(self):
        self.server.CFG["quick_lead_in"] = False
        said, _ = await self.respond([("", call()), ("It is snowing.", [])])
        self.assertEqual(said, "It is snowing.")

    async def test_lines_vary(self):
        lines = set()
        for _ in range(6):
            self.session.ws.send_json.reset_mock()
            _, before = await self.respond([("", call()), ("Ok.", [])])
            lines.add(before[0][0])
        self.assertGreater(len(lines), 1)


if __name__ == "__main__":
    unittest.main()
