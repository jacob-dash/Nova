"""Long tool output keeps its end and stays readable (app/outputs.py,
plugins/stored_output.py), and the tool loop caches the conversation so far
(app/llm.py ClaudeTurn). Run with python -m unittest tests.test_stored_output."""
import asyncio
import re
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app import llm, outputs, taint, toolkit, tools  # noqa: F401 (llm loads the plugins)


def log(lines=400, error_at=None):
    rows = [f"2026-12-16 10:{n // 60:02d}:{n % 60:02d} INFO step {n} went fine" for n in range(lines)]
    if error_at is not None:
        rows[error_at] = "2026-12-16 10:03:20 ERROR database refused the connection: too many clients"
    rows.append("Process exited with exit code 3: migration failed on table jobs")
    return "\n".join(rows)


def key_of(shown):
    return re.search(r"kept as (out\d+)", shown).group(1)


class ClipTests(unittest.TestCase):
    def setUp(self):
        outputs.reset()

    def test_short_output_is_unchanged_and_not_kept(self):
        self.assertEqual(tools._clip("  all good \n"), "all good")
        self.assertEqual(outputs._kept, {})

    def test_long_output_keeps_its_end(self):
        shown = tools._clip(log())
        self.assertIn("migration failed on table jobs", shown)   # the old cut lost this
        self.assertIn("step 0 went fine", shown)
        self.assertLessEqual(len(shown), tools.MAX_OUTPUT)

    def test_an_error_in_the_middle_is_shown_with_its_line_number(self):
        shown = tools._clip(log(error_at=200))
        self.assertIn("201: 2026-12-16 10:03:20 ERROR database refused", shown)

    def test_one_huge_line_still_fits(self):
        shown = tools._clip("x" * 50_000)
        self.assertLessEqual(len(shown), tools.MAX_OUTPUT)
        self.assertIn("read_output", shown)

    def test_the_whole_is_kept_and_searchable(self):
        key = key_of(tools._clip(log(error_at=200)))
        found = outputs.read(key, query="refused connection")
        self.assertIn("201: 2026-12-16 10:03:20 ERROR database refused", found)
        self.assertIn("200:", found)   # a line either side
        self.assertIn("202:", found)

    def test_reading_by_line(self):
        key = key_of(tools._clip(log()))
        part = outputs.read(key, line=150)
        self.assertEqual(part.splitlines()[1][:5], "150: ")   # after the outside-text mark (origin unknown)
        self.assertNotIn("\n149: ", part)
        self.assertIn("line ", part.splitlines()[-1])
        self.assertLessEqual(len(part), 3800)
        self.assertIn("the end", outputs.read(key, line=400))

    def test_a_missing_id_says_what_happened(self):
        self.assertIn("restart", outputs.read("out99", query="x"))

    def test_old_outputs_are_let_go(self):
        keys = [key_of(tools._clip(log())) for _ in range(outputs.KEEP + 3)]
        self.assertIn("No kept output", outputs.read(keys[0], line=1))
        self.assertNotIn("No kept output", outputs.read(keys[-1], line=1))
        self.assertEqual(len(outputs._kept), outputs.KEEP)

    def test_outside_text_stays_marked_when_read_again(self):
        page = log()
        key = key_of(outputs.clip(page, tools.MAX_OUTPUT, "read_web_page", {"url": "https://example.com"}))
        again = outputs.read(key, line=1)
        self.assertTrue(taint.brings_outside_text("read_output", again, {"id": key, "line": 1}))
        own = key_of(outputs.clip(page, tools.MAX_OUTPUT, "usage_report", {}))
        self.assertFalse(taint.brings_outside_text("read_output", outputs.read(own, line=1), {"id": own}))

    def test_unknown_origin_counts_as_outside(self):
        key = key_of(outputs.clip(log(), tools.MAX_OUTPUT))
        self.assertIn(taint.MARK, outputs.read(key, line=1))


class ToolTests(unittest.TestCase):
    def setUp(self):
        outputs.reset()

    def test_read_output_runs_through_use_tool_without_asking(self):
        key = key_of(tools._clip(log(error_at=10)))
        result = asyncio.run(tools.run_tool(
            "use_tool", {"name": "read_output", "arguments": {"id": key, "query": "ERROR"}}, None, {}))
        self.assertIn("11: 2026-12-16 10:03:20 ERROR", result)
        self.assertEqual(tools.approval_level("read_output"), "safe")

    def test_read_output_is_sorted_for_the_guard(self):
        self.assertTrue(taint.sorted_as_source("read_output"))
        self.assertTrue(taint.sorted_as_acting("read_output"))
        self.assertFalse(taint.acts("read_output", {"id": "out1"}))

    def test_read_output_is_on_demand_not_offered(self):
        self.assertIn("read_output", tools.ON_DEMAND)
        self.assertNotIn("read_output", tools.CORE_NAMES)

    def test_a_long_file_read_keeps_its_end(self):
        import tempfile
        from pathlib import Path
        # Not under Temp: a temp folder holds other people's files, so reading it is outside text.
        with tempfile.TemporaryDirectory(dir=Path(__file__).parent) as folder:
            path = Path(folder) / "app.log"
            path.write_text(log(), encoding="utf-8")
            shown = tools._read_file(path)
            self.assertIn("migration failed", shown)
            self.assertFalse(outputs._kept[key_of(shown)]["outside"])   # a file of his own
            downloads = Path(folder) / "Downloads"
            downloads.mkdir()
            (downloads / "a.log").write_text(log(), encoding="utf-8")
            self.assertTrue(outputs._kept[key_of(tools._read_file(downloads / "a.log"))]["outside"])

    def test_read_output_is_not_in_her_standing_list(self):
        self.assertNotIn("read_output", tools._deferred_note())
        self.assertIn("read_output", tools.find_tools(""))


class FakeStream:
    def __init__(self, seen):
        self.seen = seen

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def __aiter__(self):
        return self

    async def __anext__(self):
        raise StopAsyncIteration

    async def get_final_message(self):
        return SimpleNamespace(content=[SimpleNamespace(type="text", text="ok")], stop_reason="end_turn",
                               usage=None, model="m")


def cache_marks(messages):
    found = []
    for i, message in enumerate(messages):
        if isinstance(message["content"], list):
            for block in message["content"]:
                if isinstance(block, dict) and "cache_control" in block:
                    found.append(i)
    return found


class CacheTests(unittest.TestCase):
    def ask_twice(self):
        sent = []

        def stream(**kwargs):
            sent.append(kwargs)
            return FakeStream(sent)

        client = SimpleNamespace(beta=SimpleNamespace(messages=SimpleNamespace(stream=stream)))
        cfg = {"claude_effort": "low", "claude_model": "m"}
        rows = [(1, {"role": "user", "content": "check the logs"})]
        with patch.object(llm, "_client", return_value=client), \
                patch.object(llm, "claude_models", return_value=("m", "m")):
            turn = llm.ClaudeTurn(cfg, ["stable", "changing"], rows, None)

            async def go():
                async def nothing(_):
                    pass
                await turn._ask("m", nothing, True)
                turn.messages.append({"role": "assistant", "content": [{"type": "text", "text": "looking"}]})
                turn.add_results([({"id": "t1"}, "x" * 50, True)])
                await turn._ask("m", nothing, True)
            asyncio.run(go())
        return turn, sent

    def test_each_request_caches_the_conversation_so_far(self):
        turn, sent = self.ask_twice()
        self.assertEqual(cache_marks(sent[0]["messages"]), [0])
        self.assertEqual(cache_marks(sent[1]["messages"]), [2])   # one moving mark, on the newest message

    def test_the_mark_is_not_left_in_the_turn_itself(self):
        turn, sent = self.ask_twice()
        self.assertEqual(cache_marks(turn.messages), [])
        self.assertEqual(turn.messages[0]["content"], "check the logs")   # a plain string stays a string

    def test_system_mark_is_kept(self):
        _, sent = self.ask_twice()
        self.assertIn("cache_control", sent[0]["system"][0])


if __name__ == "__main__":
    unittest.main()
