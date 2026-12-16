"""Which tools ask every time (2026-12-14).

The owner was asked on every routine read: the clipboard, the inbox list, a look at a window's
controls, the list of indexed documents. Only what deletes, buys, sends or changes settings keeps
asking whatever auto-approve says; a tool that only reads is "ask" (runs while auto-approve is on),
and the one call of it that does act carries a reason.
"""
import sys
import unittest
from unittest.mock import patch

from app import llm, toolkit, tools  # noqa: F401 (llm loads the plugins in order)


def has(*names):
    return all(name in toolkit.registry for name in names)


class RoutineReadsDoNotAskEveryTime(unittest.TestCase):
    def test_reading_tools_follow_auto_approve(self):
        for name in ("read_clipboard", "check_email", "knowledge_manage", "windows_accessibility"):
            if has(name):
                self.assertEqual(tools.approval_level(name), "ask", name)

    def test_their_descriptions_no_longer_promise_a_card(self):
        for name in ("read_clipboard", "check_email"):
            if has(name):
                self.assertNotIn("each time", toolkit.registry[name].spec["function"]["description"], name)

    def test_reading_calls_carry_no_reason(self):
        if has("knowledge_manage"):
            for action in ("index", "sources"):
                self.assertIsNone(toolkit.risk("knowledge_manage", {"action": action, "path": "notes"}), action)
        if has("windows_accessibility"):
            for action in ("windows", "inspect"):
                self.assertIsNone(toolkit.risk("windows_accessibility", {"action": action, "window": 1}), action)


class ActingCallsStillAsk(unittest.TestCase):
    def test_removing_from_the_index_asks(self):
        if not has("knowledge_manage"):
            self.skipTest("knowledge plugin not loaded")
        self.assertIn("clear", toolkit.risk("knowledge_manage", {"action": "clear"}))
        self.assertIn("remove", toolkit.risk("knowledge_manage", {"action": "remove", "path": "a.txt"}))

    def test_pressing_a_control_asks_where_a_click_would(self):
        if not has("windows_accessibility"):
            self.skipTest("accessibility plugin not loaded")
        win = sys.modules["_win"]
        plain = {"hwnd": 7, "title": "Untitled - Notepad", "exe": "notepad.exe"}
        shell = {"hwnd": 7, "title": "Windows PowerShell", "exe": "powershell.exe"}
        press = {"action": "invoke", "window": 7, "control": "3"}
        snapshots = toolkit.registry["windows_accessibility"].handler.__globals__["_snapshots"]
        with patch.object(win, "describe", return_value=plain), patch.dict(snapshots, {}, clear=True):
            self.assertIsNone(toolkit.risk("windows_accessibility", press))
            snapshots[7] = (("w",), {"3": ((1,), "Delete account", "Button")})
            self.assertIn("Delete account", toolkit.risk("windows_accessibility", press))
            snapshots[7] = (("w",), {"3": ((1,), "Bold", "Button")})
            self.assertIsNone(toolkit.risk("windows_accessibility", press))
            self.assertIsNone(toolkit.risk("windows_accessibility", dict(press, action="fill", text="hello")))
        with patch.object(win, "describe", return_value=shell), patch.dict(snapshots, {}, clear=True):
            self.assertIn("run a command", toolkit.risk("windows_accessibility", press))
            self.assertIn("run a command", toolkit.risk("windows_accessibility", dict(press, action="fill", text="x")))
            self.assertIsNone(toolkit.risk("windows_accessibility", {"action": "inspect", "window": 7}))

    def test_a_window_that_cannot_be_read_counts_as_risky(self):
        if not has("windows_accessibility"):
            self.skipTest("accessibility plugin not loaded")
        self.assertTrue(toolkit.risk("windows_accessibility", {"action": "invoke", "window": "not a handle"}))

    def test_what_sends_publishes_or_runs_code_still_asks_every_time(self):
        # What each tool declares itself. config.json's "tool_approval" may lower one on the owner's
        # word (ask_email: "ask" since 2026-12-14); that is his setting, not the code's default.
        for name in ("ask_email", "send_screenshots", "mcp_call", "publish_subdomain", "hytale_hotwire",
                     "minecraft_hotwire", "donut_livewire"):
            if has(name):
                self.assertEqual(toolkit.registry[name].approval, "always", name)

    def test_the_owner_can_lower_a_level_in_config(self):
        if has("ask_email"):
            with patch.dict(tools._settings, {"tool_approval": {"ask_email": "ask"}}):
                self.assertEqual(tools.approval_level("ask_email"), "ask")
            with patch.dict(tools._settings, {"tool_approval": {}}):
                self.assertEqual(tools.approval_level("ask_email"), "always")
        for name, args in (("remove_subdomain", {"name": "x"}), ("bug_hunt", {"project": "waifu"}),
                           ("screen_recording", {"action": "start"})):
            if has(name):
                self.assertTrue(toolkit.risk(name, args), name)

    def test_destructive_powershell_still_asks(self):
        for command in ("Remove-Item C:\\work -Recurse", "Stop-Service spooler", "reg add HKCU\\Software\\x /v a"):
            self.assertTrue(tools.builtin_risk("run_powershell", {"command": command}), command)


if __name__ == "__main__":
    unittest.main()
