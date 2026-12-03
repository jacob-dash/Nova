"""Nova set to the Claude subscription (backend: cli) never touches the API key
unless claude_api_fallback is switched on (app/cli.py, app/llm.py)."""
import asyncio
import os
import unittest
from unittest.mock import patch

from app import cli, llm

CLI = {"provider": "claude", "backend": "cli", "claude_model": "claude-haiku-5-5",
       "claude_tool_model": "claude-sonnet-5-5", "anthropic_key_file": ""}


class SubscriptionOnlyTest(unittest.TestCase):
    def setUp(self):
        self.saved = (cli._b.down_until, cli._b.down_reason, llm._claude)
        llm._claude = None
        exe = patch.object(cli, "_exe", return_value="C:/claude.exe")
        exe.start()
        self.addCleanup(exe.stop)

    def tearDown(self):
        cli._b.down_until, cli._b.down_reason, llm._claude = self.saved

    def test_the_api_client_is_refused_without_the_fallback(self):
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-ant-test"}):
            with self.assertRaises(RuntimeError) as caught:
                llm._client(CLI)
        self.assertIn("Nothing was sent to the API", str(caught.exception))
        self.assertIsNone(llm._claude)

    def test_the_fallback_must_be_switched_on_by_name(self):
        for value in (None, False, "true", 1):
            self.assertFalse(cli.api_fallback({**CLI, "claude_api_fallback": value}), value)
        self.assertTrue(cli.api_fallback({**CLI, "claude_api_fallback": True}))
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-ant-test"}):
            self.assertIsNotNone(llm._client({**CLI, "claude_api_fallback": True}))

    def test_an_api_setup_still_uses_its_key(self):
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-ant-test"}):
            self.assertIsNotNone(llm._client({**CLI, "backend": "api"}))

    def test_a_failed_cli_is_tried_again_rather_than_skipped(self):
        cli._b.down_until, cli._b.down_reason = 9e12, "over its limit"
        self.assertTrue(cli.usable(CLI))                                   # no API to wait on
        self.assertFalse(cli.usable({**CLI, "claude_api_fallback": True}))
        self.assertEqual(cli.billing(CLI), "Claude subscription, through the CLI")
        with patch.object(cli, "_exe", return_value=None):
            self.assertIn("Claude subscription only", cli.billing(CLI))
            self.assertIn("not installed", cli.billing(CLI))

    def test_a_turn_the_cli_drops_is_not_handed_to_the_api(self):
        turn = cli.CliTurn(CLI, ("system", ""), [(1, {"role": "user", "content": "hi"})])

        async def broken():
            raise cli.CliError("usage limit reached")

        async def unheard(text):
            pass

        with patch.object(turn, "_begin", broken), patch.object(turn, "_api_turn") as api, \
                patch.object(cli._b, "stop"):
            with self.assertRaises(cli.CliError) as caught:
                asyncio.run(turn.step(unheard))
        api.assert_not_called()
        self.assertIn("Nothing was sent to the API", str(caught.exception))

    def test_summaries_do_not_go_to_the_api(self):
        async def broken(cfg, prompt):
            raise cli.CliError("logged out")

        cfg = {**CLI, "models": {"chat": {"provider": "claude", "model": "claude-haiku-5-5"},
                                 "tools": {"provider": "claude", "model": "claude-sonnet-5-5"}}}
        with patch.object(cli, "complete", broken), patch.object(llm, "_client") as client:
            with self.assertRaises(cli.CliError):
                asyncio.run(llm.complete_once(cfg, "summarize"))
        client.assert_not_called()


if __name__ == "__main__":
    unittest.main()
