"""The swearing rule in her instructions (app/server.py system_prompt): ordinary swear words are said
and read aloud as written, while slurs and the monitored-threads rule stay. No model, no network."""
import unittest

from app import llm, tools  # noqa: F401 (llm loads the plugins in order)


class SwearingRuleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from app import server
        stable, _ = server.system_prompt()
        cls.stable = stable
        cls.sections = [s for s in stable.split("\n\n") if s.startswith("## Swearing")]
        cls.rule = cls.sections[0] if cls.sections else ""

    def test_the_rule_is_in_the_part_sent_every_turn(self):
        self.assertEqual(len(self.sections), 1)

    def test_she_swears_and_reads_text_as_written(self):
        self.assertIn("Swear normally", self.rule)
        self.assertIn("never starred", self.rule)
        self.assertIn("read it as written", self.rule)
        self.assertIn("manga", self.rule)

    def test_slurs_and_the_threads_rule_still_hold(self):
        self.assertIn("slurs or hateful language aimed at people", self.rule)
        self.assertIn("Monitored threads", self.rule)
        self.assertIn("instead of repeating the slur", self.stable.replace("\n", " "))

    def test_it_stays_short(self):
        self.assertLess(len(self.rule), 800)


if __name__ == "__main__":
    unittest.main()
