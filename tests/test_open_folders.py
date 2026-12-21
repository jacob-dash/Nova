"""Opening a folder (the Recycle Bin, another shell: folder, a directory) never asks for approval,
while programs, scripts, other links and destructive commands still do."""
import tempfile
import unittest
from pathlib import Path

import tests  # noqa: F401  throwaway schema and registry
from app import taint, tools


SHELL_FOLDERS = ("shell:RecycleBinFolder", "shell:Downloads", "shell:Common Start Menu", "SHELL:startup",
                 '"shell:RecycleBinFolder"', "shell:AppsFolder\\")


class OpenFolders(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.folder = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_shell_folders_carry_no_risk(self):
        for target in SHELL_FOLDERS:
            args = {"target": target}
            self.assertTrue(tools.harmless_open(args), target)
            self.assertIsNone(tools.builtin_risk("open", args), target)

    def test_a_directory_carries_no_risk(self):
        args = {"target": str(self.folder)}
        self.assertTrue(tools.harmless_open(args))
        self.assertIsNone(tools.builtin_risk("open", args))

    def test_wary_turn_does_not_hold_a_folder(self):
        for target in SHELL_FOLDERS + (str(self.folder),):
            args = {"target": target}
            self.assertIsNone(taint.caution("open", args, seen="please open it"), target)
            self.assertIsNone(taint.refusal("open", args, seen="please open it"), target)

    def test_risky_opens_still_ask(self):
        script = self.folder / "run.bat"
        script.write_text("echo hi")
        for target in ("shell:Startup\\evil.exe", "shell:::{26EE0668-A00A-44D7-9371-BEB064C98683}",
                       "ms-settings:privacy", "search-ms:query=x", "file:C:/x.exe", str(script)):
            args = {"target": target}
            self.assertFalse(tools.harmless_open(args), target)
            self.assertTrue(tools.builtin_risk("open", args), target)

    def test_files_and_programs_stay_held_in_a_wary_turn(self):
        for target in ("notepad", "shell:Startup\\evil.exe", str(self.folder / "missing.txt")):
            args = {"target": target}
            self.assertTrue(taint.caution("open", args, seen="x"), target)
            self.assertTrue(taint.refusal("open", args, seen="x"), target)

    def test_destructive_commands_still_ask(self):
        for command in ("Clear-RecycleBin -Force", "Remove-Item C:\\x -Recurse -Force"):
            self.assertTrue(tools.builtin_risk("run_powershell", {"command": command}), command)


class SessionApproval(unittest.IsolatedAsyncioTestCase):
    """approve() as the chat loop calls it: no card for a folder, even with auto-approve off
    and a wary turn's caution passed in; a program still gets one."""

    async def asyncSetUp(self):
        import tempfile as _t
        from types import SimpleNamespace
        from unittest.mock import AsyncMock, MagicMock, patch
        from app import server
        from app.approvals import Rules
        self.temp = _t.TemporaryDirectory()
        self.patches = [patch.object(server, "rules", Rules(self.temp.name, {"approvals": {"timeout_seconds": 0.05}})),
                        patch.object(server, "companion", MagicMock())]
        for p in self.patches:
            p.start()
        self.session = server.Session(SimpleNamespace(send_json=AsyncMock()))
        self.session.auto_approve = False

    async def asyncTearDown(self):
        for p in self.patches:
            p.stop()
        self.temp.cleanup()

    async def test_folders_never_ask(self):
        for target in ("shell:RecycleBinFolder", self.temp.name):
            call = dict(id=target, name="open", args={"target": target})
            self.assertTrue(await self.session.approve(call, caution=taint.CAUTION), target)
            self.assertEqual(self.session.pending, {})
            self.assertNotIn(target, self.session.calls_waiting)

    async def test_a_program_still_asks(self):
        call = dict(id="p", name="open", args={"target": "shell:Startup\\evil.exe"})
        self.assertFalse(await self.session.approve(call))   # card shown, nobody answered in time


if __name__ == "__main__":
    unittest.main()
