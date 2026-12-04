"""Offline checks for !accounts (app/lookups/accounts.py). holehe is never run:
the subprocess is replaced by a stand-in."""
import asyncio
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from app.lookups import accounts, run

ANSWER = {"results": [
    {"name": "spotify", "domain": "spotify.com", "exists": True, "rateLimit": False},
    {"name": "github", "domain": "github.com", "exists": True, "rateLimit": False},
    {"name": "twitter", "domain": "twitter.com", "exists": False, "rateLimit": False},
    {"name": "imgur", "domain": "imgur.com", "exists": False, "rateLimit": True},
], "skipped": ["adobe", "mail_ru", "odnoklassniki", "samsung"]}


class FakeStream:
    def __init__(self, data):
        self.data = data

    async def read(self, n):
        piece, self.data = self.data[:n], self.data[n:]
        return piece


class FakeProc:
    def __init__(self, data, hang=False):
        self.stdout, self.hang, self.returncode, self.killed = FakeStream(data), hang, None, False

    async def wait(self):
        if self.hang and not self.killed:
            await asyncio.sleep(3600)
        self.returncode = -9 if self.killed else 0
        return self.returncode

    def kill(self):
        self.killed = True


class AccountsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.calls = []
        self.ctx = SimpleNamespace(cfg={"holehe_python": sys.executable}, data_dir=Path("."))

    def fake(self, data=b"", hang=False):
        async def spawn(*args, **kwargs):
            self.calls.append((args, kwargs))
            self.proc = FakeProc(data, hang)
            return self.proc
        return patch.object(accounts.asyncio, "create_subprocess_exec", spawn)

    async def test_bad_email_gives_usage_and_runs_nothing(self):
        with self.fake():
            for text in ("", "not-an-email", "a@b", "two@words.com extra", "a..b@example.com",
                         "x" * 250 + "@example.com", "--help@example.com x"):
                answer = await accounts.report(text, self.ctx)
                self.assertIn("!accounts EMAIL", answer, text)
        self.assertEqual(self.calls, [])

    async def test_normal_answer_is_reported_without_sensitive_fields(self):
        with self.fake(json.dumps(ANSWER).encode()):
            answer = await run("holehe", "<Someone@Example.com>", self.ctx)
        args, kwargs = self.calls[0]
        self.assertEqual(args, (sys.executable, "-I", str(accounts.RUNNER), "Someone@Example.com"))
        self.assertNotIn("shell", kwargs)
        self.assertIn("4 sites checked, 2 say an account is registered", answer)
        self.assertIn("Account registered: github.com, spotify.com\n", answer)
        self.assertIn("Rate limited or errored (1, unknown): imgur", answer)
        self.assertIn("Skipped 4 checks", answer)
        self.assertIn("false positives", answer)
        self.assertTrue(answer.endswith("Source: holehe (github.com/megadose/holehe)"))
        self.assertTrue(answer.isascii())
        self.assertLess(len(answer), 1900)

    async def test_missing_isolated_python_gives_the_setup_line(self):
        self.ctx.cfg = {"holehe_python": str(Path(self.id()) / "nope" / "python.exe")}
        with self.fake():
            answer = await accounts.report("someone@example.com", self.ctx)
        self.assertIn("holehe is not installed: run setup.ps1", answer)
        self.assertIn("pip install holehe", answer)
        self.assertEqual(self.calls, [])

    async def test_default_python_is_the_isolated_venv(self):
        self.assertEqual(accounts.python_path(None), accounts.HOME / "holehe-venv" / "Scripts" / "python.exe")

    async def test_timeout_kills_it_and_gives_one_line(self):
        with self.fake(b"", hang=True), patch.object(accounts, "SECONDS", 0.05):
            original = accounts.run_runner
            with patch.object(accounts, "run_runner", lambda py, email: original(py, email, 0.05)):
                answer = await accounts.report("someone@example.com", self.ctx)
        self.assertTrue(self.proc.killed)
        self.assertNotIn("\n", answer)
        self.assertIn("was stopped", answer)

    async def test_garbage_output_gives_one_line(self):
        for data in (b"Traceback (most recent call last):\n boom", b'{"results": 5}', b"", b"[1,2]"):
            with self.fake(data):
                answer = await accounts.report("someone@example.com", self.ctx)
            self.assertNotIn("\n", answer, data)
            self.assertIn("did not give a readable answer", answer)

    async def test_huge_output_is_refused(self):
        with self.fake(b"x" * (accounts.MAX_OUTPUT + 70000)):
            answer = await accounts.report("someone@example.com", self.ctx)
        self.assertIn("far more output", answer)
        self.assertTrue(self.proc.killed)


if __name__ == "__main__":
    unittest.main()
