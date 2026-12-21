"""Instant desktop commands with no model call (app/instant_commands.py): the fixed grammar, "again"
and "a little more", and when a command is handed to the model instead. Made-up hands only."""
import asyncio
import unittest

import tests  # noqa: F401  throwaway schema and registry
from app import instant_commands as ic


class Grammar(unittest.TestCase):
    def p(self, text, last=None):
        return ic.parse(text, last)

    def test_scrolling(self):
        self.assertEqual(self.p("scroll down"), {"do": "scroll", "by": -3})
        self.assertEqual(self.p("Scroll up 5"), {"do": "scroll", "by": 5})
        self.assertEqual(self.p("scroll down 99"), {"do": "scroll", "by": -30})

    def test_tabs_zoom_and_keys(self):
        self.assertEqual(self.p("next tab"), {"do": "key", "keys": "ctrl+tab"})
        self.assertEqual(self.p("previous tab."), {"do": "key", "keys": "ctrl+shift+tab"})
        self.assertEqual(self.p("zoom in"), {"do": "key", "keys": "ctrl+="})
        self.assertEqual(self.p("zoom out"), {"do": "key", "keys": "ctrl+-"})
        self.assertEqual(self.p("press ctrl+s"), {"do": "key", "keys": "ctrl+s"})
        self.assertEqual(self.p("press page down"), {"do": "key", "keys": "page down"})

    def test_clicks_at_the_pointer(self):
        self.assertEqual(self.p("click"), {"do": "click", "button": "left"})
        self.assertEqual(self.p("double click"), {"do": "click", "button": "double"})
        self.assertEqual(self.p("right-click"), {"do": "click", "button": "right"})

    def test_typing_takes_quoted_text_only(self):
        self.assertEqual(self.p('type "hello there"'), {"do": "type", "text": "hello there"})
        self.assertEqual(self.p("type \u201cciao\u201d"), {"do": "type", "text": "ciao"})
        self.assertIsNone(self.p("type something for me"))

    def test_opening(self):
        self.assertEqual(self.p("open notepad"), {"do": "open", "target": "notepad"})
        self.assertEqual(self.p("Nova, open https://example.com please"), {"do": "open", "target": "https://example.com"})

    def test_again_and_a_little_more(self):
        last = {"do": "scroll", "by": -3}
        self.assertEqual(self.p("again", last), last)
        self.assertEqual(self.p("a little more", last), {"do": "scroll", "by": -1})
        self.assertEqual(self.p("a little more", {"do": "key", "keys": "ctrl+="}), {"do": "key", "keys": "ctrl+="})
        self.assertIsNone(self.p("a little more", {"do": "open", "target": "notepad"}))
        self.assertIsNone(self.p("again"))

    def test_anything_else_goes_to_the_model(self):
        for text in ("scroll down to the comments and summarize them", "can you click the save button",
                     "open the file I was working on yesterday and fix it", "hello", "", "press"):
            self.assertIsNone(self.p(text), text)


class FakeHands:
    def __init__(self):
        self.done, self.reason, self.busy = [], None, False

    def blocked(self, command):
        return self.reason

    async def do(self, command):
        self.done.append(command)
        return "ok"


class Running(unittest.TestCase):
    def setUp(self):
        ic.reset()
        self.hands = FakeHands()
        self.cfg = {"instant_commands": {"enabled": True}}

    def run_text(self, text, cfg=None):
        return asyncio.run(ic.handle(self.cfg if cfg is None else cfg, text, self.hands))

    def test_off_unless_turned_on(self):
        self.assertIsNone(self.run_text("scroll down", {}))
        self.assertEqual(self.hands.done, [])

    def test_a_command_runs_and_again_repeats_it(self):
        self.assertIn("Scrolled down", self.run_text("scroll down"))
        self.assertIsNotNone(self.run_text("again"))
        self.assertEqual(self.hands.done, [{"do": "scroll", "by": -3}] * 2)

    def test_a_risky_or_refused_command_goes_to_the_model(self):
        self.hands.reason = "a click in 'Discord' could send a message"
        self.assertIsNone(self.run_text("click"))
        self.assertEqual(self.hands.done, [])
        self.assertIsNone(self.run_text("again"))            # nothing ran, so nothing to repeat

    def test_not_a_command_goes_to_the_model(self):
        self.assertIsNone(self.run_text("what's the weather"))


class RealChecks(unittest.TestCase):
    """The real hands' checks, with the desktop patched out."""

    def setUp(self):
        import sys
        from pathlib import Path
        sys.path.append(str(Path(__file__).resolve().parent.parent / "plugins"))
        import _input
        import _win
        from unittest.mock import patch
        self.front = {"title": "notes.txt - Notepad", "exe": "notepad.exe"}
        self.patches = [patch.object(_win, "foreground", lambda: self.front),
                        patch.object(_win, "window_at", lambda x, y: self.front),
                        patch.object(_input, "cursor", lambda: (10, 10))]
        for p in self.patches:
            p.start()
        self.hands = ic.Hands()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        from app import live_control
        live_control.reset()

    def test_ordinary_commands_pass(self):
        for command in ({"do": "scroll", "by": -3}, {"do": "key", "keys": "ctrl+tab"}, {"do": "click", "button": "left"},
                        {"do": "type", "text": "hi"}):
            self.assertIsNone(self.hands.blocked(command), command)

    def test_risky_ones_and_her_own_window_go_to_the_model(self):
        self.assertIn("own hotkeys", self.hands.blocked({"do": "key", "keys": "delete"}))
        self.assertIn("Delete", self.hands.blocked({"do": "key", "keys": "shift+delete"}))
        self.assertIn("runs whatever", self.hands.blocked({"do": "key", "keys": "win+r"}))
        self.assertIn("unknown key", self.hands.blocked({"do": "key", "keys": "ctrl+banana"}))
        self.assertTrue(self.hands.blocked({"do": "open", "target": "ms-settings:privacy"}))
        self.front = {"title": "#general - Discord", "exe": "Discord.exe"}
        self.assertIn("send a message", self.hands.blocked({"do": "click", "button": "left"}))
        self.front = {"title": "Nova", "exe": "msedge.exe"}
        self.assertIn("own window", self.hands.blocked({"do": "type", "text": "hi"}))

    def test_nothing_runs_beside_a_live_session(self):
        from app import live_control
        from tests.test_live_desktop import Clock, Screen, session
        session(Screen(), Clock())
        self.assertIn("live desktop", self.hands.blocked({"do": "scroll", "by": -3}))


if __name__ == "__main__":
    unittest.main()
