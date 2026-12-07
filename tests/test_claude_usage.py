"""Offline checks for !claude-usage (discord/lookup.py) and for Nova reaching
plan_usage when asked in plain words how much Claude usage is left."""
import importlib.util
import re
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from app import llm, plan_usage, toolkit

if "plan_usage" not in toolkit.registry:      # importing app.llm may already have loaded the plugins
    import plugins.bot_teams  # noqa: F401

spec = importlib.util.spec_from_file_location(
    "nova_discord_lookup_claude_usage_test", Path(__file__).resolve().parents[1] / "discord" / "lookup.py")
lookup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(lookup)

USAGE = dict(ok=True, plan="max", note="", windows=[
    dict(name="5-hour", percent=41.6, resets_at="2026-12-06T13:00:00+00:00"),
    dict(name="weekly", percent=73.0, resets_at="2026-12-09T08:00:00+00:00"),
    dict(name="weekly Fable", percent=71.6, resets_at="2026-12-09T08:00:00+00:00", model="Fable"),
])
# Anthropic's answer on a Max plan (2026-12-06), cut down to what is read.
ANSWER = {
    "five_hour": {"utilization": 12.0, "resets_at": "2026-12-06T13:00:00+00:00"},
    "seven_day": {"utilization": 42.0, "utilization_precise": 41.2, "resets_at": "2026-12-07T12:59:59.911738+00:00"},
    "seven_day_opus": None, "seven_day_sonnet": None,
    "limits": [
        {"kind": "weekly_all", "group": "weekly", "percent": 42, "resets_at": "2026-12-07T12:59:59.911738+00:00",
         "scope": None, "is_active": False},
        {"kind": "weekly_scoped", "group": "weekly", "percent": 72, "resets_at": "2026-12-07T12:59:59.911949+00:00",
         "scope": {"model": {"id": None, "display_name": "Fable"}, "surface": None}, "is_active": True},
    ],
}
ASKED = [
    "how much Claude usage do I have left",
    "How much of my limits are left?",
    "what's my claude quota looking like",
    "when do my limits reset",
    "am I close to my weekly limit",
    "did I hit the rate limit",
]


class CommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_it_is_the_plan_usage_answer_asked_fresh(self):
        self.assertIs(lookup.LOOKUPS["claudeusage"], lookup.claudeusage)
        with patch.object(plan_usage, "claude", AsyncMock(return_value=USAGE)) as asked:
            text = await lookup.claudeusage([])
        asked.assert_awaited_once_with(fresh=True)
        self.assertEqual(text, plan_usage.describe(USAGE))
        five, weekly, fable = text.splitlines()[1:]
        self.assertRegex(five, r"^- 5-hour: 42% used, 58% left, resets \w{3} \d\d \w{3} \d\d:\d\d$")
        self.assertRegex(weekly, r"^- weekly: 73% used, 27% left, resets \w{3} \d\d \w{3} \d\d:\d\d$")
        self.assertRegex(fable, r"^- weekly Fable: 72% used, 28% left, resets \w{3} \d\d \w{3} \d\d:\d\d$")

    async def test_plain_text_that_fits_one_discord_message(self):
        long_note = dict(ok=False, plan="", windows=[], note="x" * 5000)
        expired = dict(ok=False, plan="max", windows=[], note="Claude Code's sign-in has expired. Open Claude Code once and this works again.")
        idle = dict(ok=True, plan="max", windows=[], note="")
        for usage in (USAGE, long_note, expired, idle):
            with patch.object(plan_usage, "claude", AsyncMock(return_value=usage)):
                text = await lookup.claudeusage([])
            self.assertTrue(text and len(text) < 2000)
            self.assertTrue(text.isascii(), text)      # no emojis
        self.assertIn("unknown. Claude Code's sign-in has expired", plan_usage.describe(expired))

    def test_over_the_limit_never_reads_as_negative(self):
        over = dict(ok=True, plan="", note="", windows=[dict(name="5-hour", percent=104.0, resets_at="")])
        self.assertEqual(plan_usage.describe(over).splitlines()[1:],
                         ["- weekly: nothing counted right now", "- 5-hour: 104% used, 0% left",
                          "- per-model weekly limit: Anthropic's usage answer does not list one right now"])

    def test_a_window_anthropic_leaves_out_is_still_named(self):
        text = plan_usage.describe(dict(ok=True, plan="max", note="", windows=USAGE["windows"][1:]))
        self.assertEqual(text.splitlines()[1], "- 5-hour: nothing counted right now")
        self.assertIn("- weekly: 73% used, 27% left", text)


class PerModelLimitTests(unittest.TestCase):
    def test_the_model_s_weekly_limit_is_read_with_anthropic_s_name_for_it(self):
        windows = plan_usage.parse(ANSWER)
        self.assertEqual([w["name"] for w in windows], ["5-hour", "weekly", "weekly Fable"])
        self.assertEqual(windows[2], dict(name="weekly Fable", percent=72.0, model="Fable",
                                          resets_at="2026-12-07T12:59:59.911949+00:00"))
        self.assertNotIn("model", windows[1])       # the general weekly limit is listed once, not again from "limits"
        lines = plan_usage.describe(dict(ok=True, plan="max", note="", windows=windows)).splitlines()
        self.assertEqual(lines[0], "Claude plan usage (max plan):")
        self.assertRegex(lines[1], r"^- 5-hour: 12% used, 88% left, resets ")
        self.assertRegex(lines[2], r"^- weekly: 42% used, 58% left, resets ")
        self.assertRegex(lines[3], r"^- weekly Fable: 72% used, 28% left, resets \w{3} \d\d \w{3} \d\d:\d\d$")
        self.assertEqual(len(lines), 4)

    def test_no_per_model_limit_in_the_answer_is_said_not_guessed(self):
        for answer in ({k: v for k, v in ANSWER.items() if k != "limits"}, {**ANSWER, "limits": ANSWER["limits"][:1]},
                       {**ANSWER, "limits": None}, {**ANSWER, "limits": ["x", {"scope": {"model": {}}, "percent": 5},
                                                                         {"scope": {"model": {"display_name": "Fable"}}}]}):
            windows = plan_usage.parse(answer)
            self.assertEqual([w["name"] for w in windows], ["5-hour", "weekly"])
            text = plan_usage.describe(dict(ok=True, plan="max", note="", windows=windows))
            self.assertEqual(text.splitlines()[-1],
                             "- per-model weekly limit: Anthropic's usage answer does not list one right now")
            self.assertNotIn("Fable", text)

    def test_an_older_answer_s_model_windows_count_and_are_not_doubled(self):
        answer = {"seven_day_opus": {"utilization": 9.0, "resets_at": ""},
                  "limits": [{"group": "weekly", "percent": 9, "scope": {"model": {"display_name": "Opus"}}},
                             {"group": "weekly", "percent": 30, "scope": {"model": {"display_name": "F\u00e4ble \n x"}}}]}
        windows = plan_usage.parse(answer)
        self.assertEqual([(w["name"], w["model"]) for w in windows], [("weekly Opus", "Opus"), ("weekly Fble x", "Fble x")])
        text = plan_usage.describe(dict(ok=True, plan="", note="", windows=windows))
        self.assertTrue(text.isascii())
        self.assertNotIn("per-model", text)

    def test_many_limits_still_fit_one_discord_message(self):
        limits = [{"group": "weekly", "percent": n, "resets_at": "2026-12-07T12:59:59+00:00",
                   "scope": {"model": {"display_name": f"Model {n} " + "x" * 80}}} for n in range(60)]
        text = plan_usage.describe(dict(ok=True, plan="max", note="", windows=plan_usage.parse({"limits": limits})))
        self.assertLess(len(text), 2000)


class AskedInWordsTests(unittest.TestCase):
    def setUp(self):
        self.entry = toolkit.registry["plan_usage"]

    def test_asking_starts_on_the_tool_model(self):
        self.assertEqual([t for t in ASKED[:2] if not llm._looks_like_action(t)], [])

    def test_the_tool_s_own_words_cover_the_phrasing(self):
        words = "|".join(re.escape(k) for k in sorted(self.entry.keywords, key=len, reverse=True))
        mention = re.compile(rf"\b({words})\b", re.IGNORECASE)      # as toolkit.load builds it
        self.assertEqual([t for t in ASKED if not mention.search(t)], [])

    def test_her_instructions_send_her_to_plan_usage(self):
        guide = self.entry.guide
        for said in ("plan_usage", "left", "limits", "5-hour", "weekly", "resets", "not usage_report"):
            self.assertIn(said, guide)
        self.assertEqual(self.entry.approval, "safe")
        self.assertTrue(guide.isascii())


class ToolAnswerTests(unittest.IsolatedAsyncioTestCase):
    async def test_the_tool_and_the_command_say_the_same(self):
        with patch.object(plan_usage, "claude", AsyncMock(return_value=USAGE)):
            self.assertEqual(await toolkit.registry["plan_usage"].handler({}, None), await lookup.claudeusage([]))


if __name__ == "__main__":
    unittest.main()
