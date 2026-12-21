"""The per-turn prompt stays bounded: its parts are measured, memories and the summary are capped in
the prompt, and the tidy-up finds duplicate memories and stale topics."""
import time
import unittest
import unittest.mock

import tests  # noqa: F401  (throwaway schema)
from app import context_budget as cb


def fact(i, text, days=0, pinned=False):
    return {"id": i, "ts": time.time() - days * 86400, "text": text, "pinned": pinned}


class Breakdown(unittest.TestCase):
    def test_sections_are_named_and_counted(self):
        stable = "You are Nova.\n\n## How to talk\n" + "x" * 400
        context = ("## Environment\nNow: today\n\n## Things you remember\n#1: likes tea\n\n"
                   "## Summary of your earlier conversations\n" + "y" * 800 + "\n\n"
                   "## Your skills (read one)\n- a: b")
        rows = [(1, {"role": "user", "content": "z" * 400})]
        got = cb.breakdown(stable, context, rows, tools_chars=4000)
        self.assertEqual(got["instructions"], cb.tokens(stable))
        self.assertGreater(got["summary"], 200)
        self.assertIn("memories", got)
        self.assertIn("skills", got)
        self.assertEqual(got["tools"], 1000)
        self.assertEqual(got["conversation"], 100)
        self.assertEqual(got["total"], sum(v for k, v in got.items() if k != "total"))
        line = cb.line(got)
        self.assertTrue(line.startswith("instructions "))
        self.assertIn("total ~", line)


class Caps(unittest.TestCase):
    def test_summary_is_cut_at_a_sentence_within_the_cap(self):
        text = " ".join(f"Sentence number {i} is here." for i in range(200))   # 1000 words
        cut = cb.cap_summary(text, 100)
        self.assertLessEqual(len(cut.split()), 100)
        self.assertTrue(cut.endswith("."))
        self.assertEqual(cb.cap_summary("Short one.", 100), "Short one.")

    def test_prompt_facts_keep_pinned_then_newest_in_their_order(self):
        facts = [fact(1, "old " * 5, days=90), fact(2, "pinned", days=200, pinned=True)]
        facts += [fact(i, f"fact {i}", days=50 - i) for i in range(3, 30)]
        kept = cb.prompt_facts(facts, {"context": {"prompt_facts": 10}})
        ids = [f["id"] for f in kept]
        self.assertEqual(len(ids), 10)
        self.assertIn(2, ids)
        self.assertNotIn(1, ids)
        self.assertIn(29, ids)
        self.assertEqual(ids, [f["id"] for f in facts if f["id"] in ids])   # order unchanged

    def test_prompt_facts_respect_a_character_budget(self):
        facts = [fact(i, "w" * 500, days=30 - i) for i in range(10)]
        kept = cb.prompt_facts(facts, {"context": {"prompt_facts": 50, "prompt_fact_chars": 1600}})
        self.assertEqual(len(kept), 3)

    def test_caps_off_keeps_everything(self):
        facts = [fact(i, "w" * 500) for i in range(40)]
        self.assertEqual(len(cb.prompt_facts(facts, {"context": {"prompt_facts": 0, "prompt_fact_chars": 0}})), 40)


class Tidy(unittest.TestCase):
    def test_near_duplicate_memories_keep_the_newer_or_pinned_one(self):
        facts = [fact(1, "The user's favourite drink is green tea", days=10),
                 fact(2, "User's favourite drink is green tea.", days=1),
                 fact(3, "The user has a cat named Miso", days=5),
                 fact(4, "The user has a cat named Miso", days=9, pinned=True),
                 fact(5, "The user works nights on Fridays")]
        drops = dict(cb.duplicate_facts(facts))
        self.assertEqual(drops, {1: 2, 3: 4})

    def test_stale_open_topics(self):
        now = time.time()
        items = [{"id": "a", "state": "open", "updated": now - 30 * 86400},
                 {"id": "b", "state": "open", "updated": now - 86400},
                 {"id": "c", "state": "done", "updated": now - 90 * 86400}]
        self.assertEqual(cb.stale_topics(items, 14), ["a"])
        self.assertEqual(cb.stale_topics(items, 0), [])


class Prompt(unittest.TestCase):
    """system_prompt() applies the caps; the stored memories and summary stay whole."""

    def test_system_prompt_is_capped(self):
        from app import server
        for i in range(30):
            server.memory.add_fact(f"Distinct fact number {i} about topic {i * 7}")
        long_summary = " ".join(f"Line {i} of the summary." for i in range(400))
        server.memory.set_summary(long_summary, 0)
        with unittest.mock.patch.dict(server.CFG, {"summary_words": 100, "context": {"prompt_facts": 10}}):
            _, context = server.system_prompt()
            parts = server.context_parts()
        self.assertIn("older memories are not shown", context)
        shown = [ln for ln in context.split("\n") if ln.startswith("#") and "Distinct fact" in ln]
        self.assertEqual(len(shown), 10)
        summary = context.split("## Summary of your earlier conversations\n", 1)[1].split("\n\n## ")[0]
        self.assertLessEqual(len(summary.split()), 100)
        self.assertEqual(server.memory.summary(), long_summary)
        self.assertEqual(len(server.memory.facts()), 30)
        self.assertGreater(parts["tools"], 0)
        self.assertGreater(parts["memories"], 0)


if __name__ == "__main__":
    unittest.main()
