"""The request a poll starts as (app/discord_polls.py). What the bridge does
with it is tested in discord/src/polls.rs (cargo test polls)."""
import json
import tempfile
import unittest
from pathlib import Path

from app import discord_polls


class DiscordPollsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = Path(self.tmp.name)

    def test_a_poll_is_left_as_one_file_the_bridge_can_read(self):
        made = discord_polls.ask("Roll back or retry?", ["Roll back", " Retry once "], default=2, thread="thread-abc123",
                                 context="3 of 41 tests fail.", minutes=45, data_dir=self.data)
        files = list((self.data / "discord" / "polls").iterdir())
        self.assertEqual(files, [made["file"]])
        self.assertRegex(made["file"].name, r"^poll-\d{1,30}\.json$")
        poll = json.loads(made["file"].read_text(encoding="utf-8"))
        self.assertRegex(poll.pop("id"), r"^[0-9a-f]{6}$")
        self.assertIsInstance(poll.pop("at"), float)
        self.assertEqual(poll, {"question": "Roll back or retry?", "context": "3 of 41 tests fail.", "options": ["Roll back", "Retry once"],
                                "default": 2, "thread": "thread-abc123", "minutes": 45})

    def test_polls_keep_their_order_and_the_time_limit_is_optional(self):
        names = [discord_polls.ask("Q?", ["a", "b"], data_dir=self.data)["file"].name for _ in range(5)]
        self.assertEqual(names, sorted(names, key=lambda n: int(n[5:-5])))
        self.assertEqual(len(set(names)), 5)
        poll = json.loads((self.data / "discord" / "polls" / names[0]).read_text(encoding="utf-8"))
        self.assertNotIn("minutes", poll)
        self.assertEqual((poll["default"], poll["thread"]), (1, ""))
        long = discord_polls.ask("Q?", ["a", "b"], minutes=10 ** 6, data_dir=self.data)
        self.assertEqual(json.loads(long["file"].read_text(encoding="utf-8"))["minutes"], 1440)

    def test_what_the_bridge_would_refuse_is_never_queued(self):
        bad = [
            dict(question=" ", options=["a", "b"]),
            dict(question="Q?", options=["a"]),
            dict(question="Q?", options=["a", " "]),
            dict(question="Q?", options=[str(n) for n in range(10)]),
            dict(question="Q?", options=["a", "b"], default=0),
            dict(question="Q?", options=["a", "b"], default=3),
            dict(question="Q?", options=["a", "b"], default=True),
            dict(question="Q?", options=["a", "b"], thread="--project"),
            dict(question="Q?", options=["a", "b"], thread="a b"),
        ]
        for poll in bad:
            with self.subTest(poll=poll), self.assertRaises(ValueError):
                discord_polls.ask(data_dir=self.data, **poll)
        self.assertFalse((self.data / "discord" / "polls").exists())

    def test_the_log_is_read_newest_last_and_a_broken_line_is_skipped(self):
        self.assertEqual(discord_polls.log(self.data), [])
        box = self.data / "discord" / "polls"
        box.mkdir(parents=True)
        (box / "log.jsonl").write_text('{"event": "asked", "poll": "k3f9"}\nnot json\n{"event": "chosen", "poll": "k3f9", "chosen": 2}\n',
                                       encoding="utf-8")
        self.assertEqual([line["event"] for line in discord_polls.log(self.data)], ["asked", "chosen"])
        self.assertEqual(discord_polls.log(self.data, last=1)[0]["chosen"], 2)


if __name__ == "__main__":
    unittest.main()
