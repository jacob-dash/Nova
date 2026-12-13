"""Offline checks for starting a T3 Code thread on a model named out loud."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from app import t3

SETTINGS = {"providerInstances": {
    "codex": {"driver": "codex", "enabled": True},
    "claudeAgent": {"driver": "claudeAgent", "enabled": True,
                    "config": {"customModels": ["claude-mythos-5-2", "claude-mythos-5-1"]}},
    "claudeMythos": {"driver": "claudeAgent", "displayName": "Claude Mythos", "enabled": True,
                     "config": {"customModels": [{"slug": "claude-mythos-5-1", "name": "Claude Mythos 5.1"},
                                                 {"slug": "claude-mythos-5-2", "name": "Claude Mythos 5.2"}]}},
    "off": {"driver": "antigravity", "enabled": False},
}}
MANIFEST = {"manifest": {
    "currentModels": {"codex": ["gpt-6-astra", "gpt-6.1-sol", "gpt-daybreak-blue-latest"],
                      "claudeAgent": ["claude-fable-5-2", "claude-opus-5-5", "claude-sonnet-5-5"],
                      "antigravity": ["gemini-4-carbon"]},
    "providers": {"codex": {"models": [{"slug": "gpt-6.1-sol", "name": "GPT-6.1 Sol"}]}},
}}
CFG = {"t3_provider": "claudeAgent", "t3_model": "claude-fable-5-2"}


class ModelTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        folder = Path(temp.name)
        (folder / "settings.json").write_text(json.dumps(SETTINGS), encoding="utf-8")
        (folder / "manifest.json").write_text(json.dumps(MANIFEST), encoding="utf-8")
        for name, path in (("SETTINGS", folder / "settings.json"), ("MODEL_MANIFEST", folder / "manifest.json")):
            patcher = patch.object(t3, name, path)
            patcher.start()
            self.addCleanup(patcher.stop)

    def pick(self, spoken):
        found = t3.pick_model(spoken, CFG)
        return found["provider"], found["slug"]

    def test_family_name_means_its_newest_model(self):
        self.assertEqual(self.pick("mythos"), ("claudeMythos", "claude-mythos-5-2"))
        self.assertEqual(self.pick("the latest Mythos model"), ("claudeMythos", "claude-mythos-5-2"))
        self.assertEqual(self.pick("GPT"), ("codex", "gpt-6.1-sol"))

    def test_a_version_is_kept_when_given(self):
        self.assertEqual(self.pick("Mythos 5.1"), ("claudeMythos", "claude-mythos-5-1"))
        self.assertEqual(self.pick("claude-mythos-5-1"), ("claudeMythos", "claude-mythos-5-1"))
        self.assertEqual(self.pick("opus 5"), ("claudeAgent", "claude-opus-5-5"))

    def test_shared_models_stay_on_the_configured_provider(self):
        self.assertEqual(self.pick("fable"), ("claudeAgent", "claude-fable-5-2"))

    def test_the_other_provider_with_the_same_model_is_named(self):
        self.assertEqual(t3.pick_model("mythos", CFG)["also"], ["claudeAgent"])   # "you used the wrong Mythos"
        self.assertEqual(t3.pick_model("opus", CFG)["also"], [])

    def test_a_provider_name_picks_from_that_provider(self):
        self.assertEqual(self.pick("codex"), ("codex", "gpt-6.1-sol"))

    def test_unknown_or_switched_off_models_are_refused_with_the_list(self):
        for spoken in ("gemini", "mythos 6", "llama", "", "the best"):
            with self.subTest(spoken=spoken), self.assertRaises(RuntimeError) as refused:
                t3.pick_model(spoken, CFG)
            self.assertIn("Claude Mythos 5.2", str(refused.exception))
            self.assertNotIn("gemini-4-carbon", str(refused.exception))

    def test_unreadable_settings_refuse_rather_than_guess(self):
        t3.SETTINGS.write_text("not json", encoding="utf-8")
        with self.assertRaises(RuntimeError):
            t3.pick_model("mythos", CFG)

    async def test_thread_starts_on_the_named_model(self):
        with patch.object(t3, "start_job", AsyncMock(return_value={"threadId": "id"})) as start:
            said = await t3.start_thread("repo", "fix it", CFG, "mythos")
        self.assertEqual(start.await_args.kwargs, {"provider": "claudeMythos", "model": "claude-mythos-5-2"})
        self.assertIn("Claude Mythos 5.2", said)

    async def test_no_model_named_leaves_the_project_default(self):
        with patch.object(t3, "start_job", AsyncMock(return_value={"threadId": "id"})) as start:
            await t3.start_thread("repo", "fix it", CFG)
        self.assertEqual(start.await_args.kwargs, {})

    async def test_unknown_model_starts_nothing(self):
        with patch.object(t3, "start_job", AsyncMock()) as start, self.assertRaises(RuntimeError):
            await t3.start_thread("repo", "fix it", CFG, "llama")
        start.assert_not_awaited()


if __name__ == "__main__":
    unittest.main()
