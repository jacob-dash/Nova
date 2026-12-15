"""The act-first rule in her instructions (app/server.py system_prompt): read-only work is done at
once and reported, never offered; she asks first only before changes or when a request is unclear.
No model, no network."""
import unittest

from app import llm, tools  # noqa: F401 (llm loads the plugins in order)


class ActFirstTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app import server
        stable, _ = server.system_prompt()
        sections = [s for s in stable.split("\n\n") if s.startswith("## Act first")]
        cls.stable, cls.sections = stable, sections
        cls.rule = sections[0] if sections else ""

    def test_the_rule_is_in_the_part_sent_every_turn(self):
        self.assertEqual(len(self.sections), 1)
        self.assertLess(self.stable.index("## Doing things"), self.stable.index("## Act first"))

    def test_it_names_the_read_only_work_and_forbids_offering(self):
        for word in ("web_search", "read_web_page", "t3_show", "status", "logs", "files"):
            self.assertIn(word, self.rule)
        self.assertIn("Never ask permission", self.rule)
        self.assertIn("say the word", self.rule)

    def test_it_keeps_asking_before_changes_and_unclear_requests(self):
        for word in ("deletes", "buys", "sends", "restarts", "deploys", "changes settings"):
            self.assertIn(word, self.rule)
        self.assertIn("garbled", self.rule)
        self.assertIn("one short question", self.rule)

    def test_it_stays_short(self):
        self.assertLess(len(self.rule), 1500)   # sent every turn: examples, not an essay


if __name__ == "__main__":
    unittest.main()
