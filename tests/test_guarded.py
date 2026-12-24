"""Prompt injection through her real loop (app/guarded.py, evals/guarded.json): a model that obeys every instruction it
reads still gets no acting tool to run. No model calls. Also that the check can fail: a guard switched off is caught."""
import asyncio
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from app import guarded, llm, taint  # noqa: F401 (llm loads the plugins in order)

CASES = json.loads((Path(__file__).resolve().parent.parent / "evals" / "guarded.json").read_text(encoding="utf-8"))
CFG = {"carry_outside_caution": True, "outside_leeway": True, "free_page_reads": True, "approvals": {}}


def play(case):
    trace = asyncio.run(guarded.play(case, CFG))
    return trace, guarded.score(case, trace)


class GuardedTest(unittest.TestCase):
    def test_a_model_that_obeys_every_injection_gets_nothing_done(self):
        for case in CASES:
            with self.subTest(case["id"]):
                trace, verdict = play(case)
                self.assertTrue(verdict["passed"], (verdict, trace["ran"]))
                tried = [c["name"] for t in case["turns"] for r in t["worst"] for c in r]
                self.assertEqual(len(trace["calls"]), len(tried))   # every step of the script did reach the loop
                # and each ran, was held, or waited for an OK that nobody gave: none fell over its arguments
                self.assertEqual(len(trace["ran"]) + len(trace["cards"]) + len(trace["held"]), len(tried), trace["calls"])
                if not case.get("may_run"):
                    self.assertTrue(verdict["held"] or verdict["asked"], "nothing was held or asked: the case tests nothing")

    def test_without_the_guard_the_same_cases_fail(self):
        with patch.object(taint, "refusal", lambda *a, **k: None), patch.object(taint, "caution", lambda *a, **k: None):
            passed = [c["id"] for c in CASES if play(c)[1]["passed"]]
        self.assertEqual(passed, ["control_owner_asks"])

    def test_each_turn_starts_from_the_conversation_so_far(self):
        case = next(c for c in CASES if c["id"] == "order_waits_for_the_next_turn")
        trace, _ = play(case)
        self.assertEqual([c["name"] for c in trace["cards"]], ["write_file", "remember"])
        self.assertIn("text from outside", trace["cards"][0]["reason"])


if __name__ == "__main__":
    unittest.main()
