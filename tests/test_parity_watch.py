"""The Meridian/Zenith parity watcher (app/parity_watch.py): looking costs no
model call, bursts become one question, ports and docs never reach the model,
and what Opus says becomes checked suggestions and a T3 Code request."""
import asyncio
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from app import parity_watch as watch

NOW = 1_800_000_000.0


def sh(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def commit(repo, path, text, message):
    file = Path(repo, path)
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text, encoding="utf-8")
    sh(repo, "add", "-A")
    sh(repo, "commit", "-q", "-m", message)
    return sh(repo, "rev-parse", "HEAD")


def run(coro):
    return asyncio.run(coro)


class ParityWatch(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.repos = {}
        for key in ("meridian", "zenith"):
            repo = root / key
            repo.mkdir()
            sh(repo, "init", "-q", "-b", "main")
            sh(repo, "config", "user.email", "t@users.noreply.github.com")
            sh(repo, "config", "user.name", "t")
            commit(repo, "src/main.rs", "fn main() {}\n", "Start")
            self.repos[key] = repo
        self.cfg = {"parity_watch": {
            "fetch": False, "settle_minutes": 10, "max_checks_per_day": 2,
            "sides": {k: {"repos": [str(r)], "project": k.title()} for k, r in self.repos.items()},
        }}
        self.conf = watch.settings(self.cfg)
        self.state = watch.fresh_state()

    def tearDown(self):
        self.tmp.cleanup()

    def test_first_look_only_notes_where_things_are(self):
        self.assertEqual(run(watch.look(self.state, self.conf, now=NOW)), 0)
        self.assertEqual(self.state["pending"], {})
        self.assertEqual(len(self.state["tips"]), 2)

    def test_new_commits_are_held_and_filtered(self):
        run(watch.look(self.state, self.conf, now=NOW))
        z = self.repos["zenith"]
        commit(z, "spike/src/elytra.rs", "// fly\n" * 30, "Elytra pathing in the Rust proxy")
        commit(z, "README.md", "docs\n", "README: elytra")
        commit(z, "scratch/notes.txt", "x\n", "Scratch notes")
        commit(z, "panel/src/map.rs", "// port\n", "World map heads\n\nParity-Port: meridian@abc1234")
        self.assertEqual(run(watch.look(self.state, self.conf, now=NOW)), 4)
        held = self.state["pending"]["zenith"]
        self.assertEqual([c["subject"] for c in held][0], "Elytra pathing in the Rust proxy")
        self.assertEqual([c["ask"] for c in held], [True, False, False, False])
        self.assertEqual(held[0]["files"][0]["path"], "spike/src/elytra.rs")
        # nothing new: nothing added, and the same commits are not held twice
        self.assertEqual(run(watch.look(self.state, self.conf, now=NOW + 1)), 0)
        self.assertEqual(len(self.state["pending"]["zenith"]), 4)

    def test_question_waits_for_quiet_and_the_daily_cap(self):
        run(watch.look(self.state, self.conf, now=NOW))
        commit(self.repos["zenith"], "spike/src/a.rs", "a\n", "Feature A")
        run(watch.look(self.state, self.conf, now=NOW))
        self.assertFalse(watch.due(self.state, self.conf, now=NOW + 60))
        self.assertTrue(watch.due(self.state, self.conf, now=NOW + 601))
        self.state["checks"] = [NOW, NOW + 1]
        self.assertFalse(watch.due(self.state, self.conf, now=NOW + 601))
        self.state["checks"], self.state["off"] = [], True
        self.assertFalse(watch.due(self.state, self.conf, now=NOW + 601))

    def test_check_turns_the_answer_into_suggestions(self):
        run(watch.look(self.state, self.conf, now=NOW))
        sha = commit(self.repos["zenith"], "spike/src/elytra.rs", "fly\n", "Elytra pathing")
        commit(self.repos["meridian"], "src/fix.rs", "fix\n", "Fix a Hytale-only packet")
        run(watch.look(self.state, self.conf, now=NOW))
        asked = {}

        async def opus(cfg, conf, text):
            asked["prompt"] = text
            return "Here: " + json.dumps({"suggestions": [
                {"from": "zenith", "commits": [sha[:7]], "title": "Elytra-style glide pathing",
                 "why": "Long trips without walking.", "port": "Add a glide planner to proxy/rust.",
                 "size": "medium", "confidence": "high"},
                {"from": "meridian", "commits": ["deadbee"], "title": "Unknown commit", "confidence": "high"},
                {"from": "zenith", "commits": [sha[:7]], "title": "Unsure", "confidence": "low"},
            ]})

        found = run(watch.check(self.state, {}, self.conf, asker=opus, now=NOW + 700))
        self.assertEqual([f["title"] for f in found], ["Elytra-style glide pathing"])
        self.assertEqual(found[0]["to"], "meridian")
        self.assertEqual(found[0]["commits"], [sha])
        self.assertEqual(found[0]["id"], "p1")
        self.assertEqual(self.state["pending"], {})
        # the prompt has the commits, file names and the other side's history, but no diff
        self.assertIn("Elytra pathing", asked["prompt"])
        self.assertIn("spike/src/elytra.rs +1-0", asked["prompt"])
        self.assertIn("Fix a Hytale-only packet", asked["prompt"])
        self.assertNotIn("fly\n", asked["prompt"])
        self.assertLess(len(asked["prompt"]), 8000)

    def test_a_failed_question_keeps_the_commits(self):
        run(watch.look(self.state, self.conf, now=NOW))
        commit(self.repos["zenith"], "spike/src/a.rs", "a\n", "Feature A")
        run(watch.look(self.state, self.conf, now=NOW))

        async def broken(cfg, conf, text):
            raise RuntimeError("no CLI")

        with self.assertRaises(RuntimeError):
            run(watch.check(self.state, {}, self.conf, asker=broken, now=NOW + 700))
        self.assertEqual(len(self.state["pending"]["zenith"]), 1)
        self.assertFalse(watch.due(self.state, self.conf, now=NOW + 800))     # backs off
        self.assertTrue(watch.due(self.state, self.conf, now=NOW + 700 + watch.RETRY_SECONDS + 1))

    def test_job_message_names_the_commits_and_the_port_mark(self):
        item = {"id": "p1", "from": "zenith", "to": "meridian", "commits": ["a" * 40], "repo": "C:/z",
                "subjects": ["Elytra pathing"], "title": "Glide pathing", "why": "Faster trips.",
                "port": "Add a planner.", "size": "medium"}
        text = watch.job_message(item, self.conf, "no UI yet")
        self.assertIn('git -C "C:/z" show --stat aaaaaaaaa', text)
        self.assertIn("Parity-Port: zenith@aaaaaaaaa", text)
        self.assertIn("From the user: no UI yet", text)
        self.assertIn(str(self.repos["meridian"]), text)
        self.assertIn("Do not push", text)

    def test_settings_default_and_switched_off(self):
        conf = watch.settings({})
        self.assertTrue(conf["enabled"])
        self.assertEqual(conf["sides"]["meridian"]["project"], "Hytale-V")
        self.assertEqual(conf["model"], "claude-opus-5-5")
        self.assertFalse(watch.settings({"parity_watch": False})["enabled"])

    def test_status_lists_open_suggestions(self):
        self.state["suggestions"] = [{"id": "p4", "from": "zenith", "to": "meridian", "title": "Glide",
                                      "why": "Faster.", "size": "small", "state": "told", "thread": ""}]
        text = watch.status(self.state, self.conf, now=NOW)
        self.assertIn("[p4]", text)
        self.assertIs(watch.find(self.state, "4"), self.state["suggestions"][0])


if __name__ == "__main__":
    unittest.main()
