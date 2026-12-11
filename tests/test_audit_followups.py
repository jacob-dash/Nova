"""Audit follow-ups (2026-12-10): read-only jobs are checked, agent starters and
screen recording always ask, generate_image is held after outside text."""
import os
import subprocess
import tempfile
import unittest

from app import bot_teams, taint, toolkit

NOREPLY = ["-c", "user.email=test@users.noreply.github.com", "-c", "user.name=test"]


class ReadOnlyCheck(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.mkdtemp()
        subprocess.run(["git", "init", "-q", self.folder], check=True)
        with open(os.path.join(self.folder, "a.txt"), "w") as f:
            f.write("x")
        subprocess.run(["git", "-C", self.folder, "add", "."], check=True)
        subprocess.run(["git", "-C", self.folder, *NOREPLY, "commit", "-qm", "first"], check=True)

    def test_untouched_folder_has_no_changes(self):
        before = bot_teams.folder_state(self.folder)
        self.assertEqual(bot_teams.changed_paths(before, bot_teams.folder_state(self.folder)), [])

    def test_edits_new_files_and_commits_are_seen(self):
        before = bot_teams.folder_state(self.folder)
        with open(os.path.join(self.folder, "a.txt"), "w") as f:
            f.write("y")
        with open(os.path.join(self.folder, "new.txt"), "w") as f:
            f.write("n")
        changed = bot_teams.changed_paths(before, bot_teams.folder_state(self.folder))
        self.assertIn(" M a.txt", changed)
        self.assertIn("?? new.txt", changed)
        subprocess.run(["git", "-C", self.folder, "add", "."], check=True)
        subprocess.run(["git", "-C", self.folder, *NOREPLY, "commit", "-qm", "second"], check=True)
        changed = bot_teams.changed_paths(before, bot_teams.folder_state(self.folder))
        self.assertTrue(changed[0].startswith("HEAD moved"))

    def test_not_a_checkout_is_not_judged(self):
        self.assertIsNone(bot_teams.folder_state(tempfile.mkdtemp()))
        self.assertEqual(bot_teams.changed_paths(None, None), [])


class AlwaysAsks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app import tools  # noqa: F401  loads the plugins once

    def test_agent_starters_carry_a_reason(self):
        for name in ("bug_hunt", "icm_design", "dev_method", "t3_team_start", "recording_to_agent"):
            if name in toolkit.registry:
                reason = toolkit.risk(name, {"project": "waifu"})
                self.assertIn("full access", reason or "", name)

    def test_screen_recording_start_asks_status_does_not(self):
        if "screen_recording" not in toolkit.registry:
            self.skipTest("clipy plugin not loaded")
        self.assertIn("microphone", toolkit.risk("screen_recording", {"action": "start"}))
        self.assertNotIn("microphone", toolkit.risk("screen_recording", {"action": "start", "mic": False}))
        self.assertIsNone(toolkit.risk("screen_recording", {"action": "status"}))
        self.assertIn("coding agent", toolkit.risk("screen_recording", {"action": "stop", "project": "waifu"}))


class ImagesAfterOutsideText(unittest.TestCase):
    def test_generate_image_is_held(self):
        self.assertIn("generate_image", taint.ACTING)


if __name__ == "__main__":
    unittest.main()
