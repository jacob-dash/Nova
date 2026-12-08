"""What she is offered, what waits for find_tools, the families, use_tool, and
the usage counts (app/tool_families.py, app/tools.py, app/tool_stats.py)."""
import asyncio
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app import llm, tool_families, tool_stats, toolkit, tools  # noqa: F401 (llm loads the plugins in order)
from app.companion import Companion
from app.memory import Memory


class OfferedTests(unittest.TestCase):
    def test_every_core_tool_is_offered_and_nothing_else(self):
        offered = [t["function"]["name"] for t in tools.OFFERED]
        self.assertEqual(offered, tools.CORE_NAMES)
        self.assertEqual(sorted(set(tool_families.CORE) - set(offered)), [])   # a typo would drop a tool silently
        self.assertIn("find_tools", offered)
        self.assertIn("use_tool", offered)

    def test_the_request_carries_only_the_offered_tools(self):
        self.assertEqual([t["name"] for t in llm.CLAUDE_TOOLS], tools.CORE_NAMES)
        from app import cli
        listed = asyncio.run(cli.mcp_response({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}))
        names = [t["name"] for t in json.loads(listed.body)["result"]["tools"]]
        self.assertEqual(names, tools.CORE_NAMES)

    def test_the_offered_tools_are_a_small_part(self):
        size = len(json.dumps(tools.OFFERED)) + sum(len(g) for g in toolkit.guidance)
        self.assertLess(len(tools.OFFERED), 45)
        self.assertLess(size, 40_000)    # was about 136,000 characters with every tool offered

    def test_every_tool_is_reachable(self):
        for name in tools.TOOL_NAMES:
            replaced_by = tools.hidden(name)
            if replaced_by:
                self.assertIn(replaced_by, tools.TOOL_NAMES, name)
            else:
                self.assertTrue(name in tools.CORE_NAMES or name in tools.ON_DEMAND, name)

    def test_family_members_are_hidden_but_still_run_by_name(self):
        for member in ("set_reminder", "list_subdomains", "minecraft_command", "steam_profile", "osint_lookup"):
            self.assertTrue(tools.hidden(member), member)
            self.assertNotIn(member, tools.ON_DEMAND)
            self.assertIsNone(tools.validate_args(member, {"text": "x", "command": "x", "query": "x",
                                                           "provider": "hibp", "target": "x"}), member)
        self.assertEqual(tools.hidden("t3_threads"), "t3_projects")

    def test_guidance_covers_offered_tools_and_points_at_the_rest(self):
        joined = "\n".join(toolkit.guidance)
        self.assertIn("find_tools", toolkit.guidance[-1])
        self.assertIn("plan_usage", joined)              # offered, so its guidance is in her instructions
        self.assertNotIn("Use whois_lookup", joined)     # on demand: its guidance comes back from find_tools

    def test_no_problems_loading(self):
        self.assertEqual(toolkit.problems, [])

    def test_catalog_marks_where_each_tool_is(self):
        rows = {r["name"]: r for r in tools.catalog()}
        self.assertEqual(rows["run_powershell"]["offer"], "offered")
        self.assertEqual(rows["whois_lookup"]["offer"], "on demand")
        self.assertEqual(rows["set_reminder"]["offer"], "hidden")
        self.assertEqual(rows["set_reminder"]["inside"], "reminders")
        self.assertEqual(rows["cloudflare"]["approval"], "varies")
        self.assertIn("publish_subdomain", rows["cloudflare"]["members"])
        self.assertTrue(rows["cloudflare"]["guarded"])


class FamilyTests(unittest.TestCase):
    def test_a_family_call_becomes_its_member(self):
        self.assertEqual(tools.resolve_call("reminders", {"action": "set", "text": "tea", "in_minutes": 5}),
                         ("set_reminder", {"text": "tea", "in_minutes": 5}))
        self.assertEqual(tools.resolve_call("cloudflare", {"action": "LIST_SUBDOMAINS"}), ("list_subdomains", {}))

    def test_fixed_arguments_and_renames(self):
        self.assertEqual(tools.resolve_call("research_case", {"action": "list"}), ("investigation", {"action": "list"}))
        self.assertEqual(tools.resolve_call("research_jobs", {"action": "cancel", "job_id": "j1"}),
                         ("research_job", {"action": "cancel", "job_id": "j1"}))
        self.assertEqual(tools.resolve_call("game_bot", {"game": "minecraft", "action": "hotwire", "name": "A", "source": "x"}),
                         ("minecraft_hotwire", {"name": "A", "java_source": "x"}))
        self.assertEqual(tools.resolve_call("game_bot", {"game": "hytale", "action": "hotwire", "name": "A", "source": "x"}),
                         ("hytale_hotwire", {"name": "A", "source": "x"}))
        self.assertEqual(tools.resolve_call("game_bot", {"game": "minecraft", "action": "withdraw", "item": "totem"}),
                         ("minecraft_stash_order", {"item": "totem", "action": "withdraw"}))
        self.assertEqual(tools.resolve_call("lookup", {"kind": "shodan", "query": "1.2.3.4"}),
                         ("osint_lookup", {"target": "1.2.3.4", "provider": "shodan"}))
        self.assertEqual(tools.resolve_call("lookup", {"kind": "steam", "query": "gaben"}),
                         ("steam_profile", {"query": "gaben"}))

    def test_a_bad_selector_says_what_is_valid(self):
        with self.assertRaises(toolkit.ResolveError) as e:
            tools.resolve_call("reminders", {"action": "snooze"})
        self.assertIn("set, list, cancel", str(e.exception))
        with self.assertRaises(toolkit.ResolveError) as e:
            tools.resolve_call("game_bot", {"action": "modules"})
        self.assertIn("needs game", str(e.exception))
        self.assertIn("snooze", tools.validate_args("reminders", {"action": "snooze"}))

    def test_member_requirements_are_checked(self):
        problem = tools.validate_args("reminders", {"action": "set"})
        self.assertIn("'text' is required", problem)
        self.assertIsNone(tools.validate_args("reminders", {"action": "list"}))

    def test_member_risk_applies(self):
        self.assertTrue(toolkit.risk("cloudflare", {"action": "publish", "name": "x", "service": "http://127.0.0.1:1"})
                        or tools.approval_level("publish_subdomain") == "always")
        self.assertIsNone(toolkit.risk("reminders", {"action": "nonsense"}))   # answered with the reason, never run

    def test_families_of_one_selector_list_their_actions(self):
        about = toolkit.registry["research_jobs"].spec["function"]["description"]
        self.assertIn("list, show, cancel, resume:", about)   # shared member, one line


class UseToolTests(unittest.TestCase):
    def test_use_tool_unwraps(self):
        self.assertEqual(tools.resolve_call("use_tool", {"name": "whois_lookup", "arguments": {"domain": "a.com"}}),
                         ("whois_lookup", {"domain": "a.com"}))
        self.assertEqual(tools.resolve_call("use_tool", {"name": "whois_lookup", "arguments": '{"domain": "a.com"}'}),
                         ("whois_lookup", {"domain": "a.com"}))
        # A model that flattens the arguments next to the name still works.
        self.assertEqual(tools.resolve_call("use_tool", {"name": "whois_lookup", "domain": "a.com"}),
                         ("whois_lookup", {"domain": "a.com"}))

    def test_use_tool_through_a_family(self):
        self.assertEqual(tools.resolve_call("use_tool", {"name": "briefing", "arguments": {"action": "now"}}),
                         ("daily_briefing", {}))

    def test_use_tool_refuses_itself_and_unknowns(self):
        for bad in ({"name": "use_tool"}, {"name": "find_tools"}, {"name": ""}, {"name": "x", "arguments": "{nope"}):
            with self.assertRaises(toolkit.ResolveError):
                tools.resolve_call("use_tool", bad)
        with self.assertRaises(toolkit.ResolveError) as e:
            tools.resolve_call("use_tool", {"name": "whois"})
        self.assertIn("whois_lookup", str(e.exception))   # did you mean

    def test_validation_sees_the_real_call(self):
        self.assertIn("'domain' is required", tools.validate_args("use_tool", {"name": "whois_lookup", "arguments": {}}))
        self.assertIsNone(tools.validate_args("use_tool", {"name": "whois_lookup", "arguments": {"domain": "a.com"}}))

    def test_run_tool_runs_the_real_tool(self):
        out = asyncio.run(tools.run_tool("use_tool", {"name": "find_tools", "arguments": {}}, None, {}))
        self.assertIn("directly", out)
        out = asyncio.run(tools.run_tool("reminders", {"action": "bogus"}, None, {}))
        self.assertIn("Invalid arguments", out)


class FindToolsTests(unittest.TestCase):
    def test_finds_by_words(self):
        for query, expected in (("hotel prices in tokyo", "hotels"), ("rent a car", "car_rental"),
                                ("whois for a domain", "whois_lookup"), ("steam profile", "lookup"),
                                ("minecraft stash", "game_bot"), ("record my screen", "screen_recording"),
                                ("bug hunt my site", "bug_hunt"), ("unread email", "check_email")):
            self.assertIn(expected, tools._search(query), query)

    def test_answer_fits_and_says_how_to_call(self):
        out = tools.find_tools("osint email lookup")
        self.assertLessEqual(len(out), tools.MAX_OUTPUT)
        self.assertIn("use_tool", out)
        self.assertIn("(string", out)

    def test_no_words_lists_the_groups(self):
        out = tools.find_tools("")
        self.assertIn("Travel:", out)
        self.assertIn("hotels", out)

    def test_nothing_found(self):
        self.assertIn("No tool matches", tools.find_tools("qwertyuiop"))

    def test_word_forms_meet(self):
        self.assertIn("whois_lookup", tools._search("when does my domain expire"))
        self.assertIn("car_rental", tools._search("rentals"))


class HintTests(unittest.TestCase):
    def test_a_clear_on_demand_fit_is_named(self):
        for text, expected in (("How much is a hotel in Philadelphia next weekend?", "hotels"),
                               ("Rent me a car at MCO on Friday", "car_rental"),
                               ("What's in my Minecraft stash?", "game_bot"),
                               ("Bug hunt my site please", "bug_hunt")):
            self.assertIn(expected, tools.suggest(text), text)
        self.assertIn("use_tool", tools.hint_line("hotel prices in tokyo"))

    def test_nothing_when_an_offered_tool_fits_or_it_is_chat(self):
        for text in ("What's the weather like?", "Restart the music app", "How are you today?", "Pause the music",
                     "Is my PC slow right now?", "Add a note to NewsMap: buy coffee", ""):
            self.assertEqual(tools.suggest(text), [], text)
        self.assertEqual(tools.hint_line("hello"), "")


class LooseFamilyTests(unittest.TestCase):
    def test_both_words_in_one_field(self):
        self.assertEqual(tools.resolve_call("game_bot", {"action": "minecraft stash"}), ("minecraft_stash", {}))
        self.assertEqual(tools.resolve_call("game_bot", {"game": "minecraft", "action": "game=minecraft action=withdraw",
                                                         "item": "x"}),
                         ("minecraft_stash_order", {"item": "x", "action": "withdraw"}))
        self.assertEqual(tools.resolve_call("game_bot", {"game": "minecraft", "action": "cancel order"})[0],
                         "minecraft_stash_order")

    def test_ambiguous_still_fails(self):
        with self.assertRaises(toolkit.ResolveError):
            tools.resolve_call("game_bot", {"action": "modules"})   # minecraft or hytale?
        with self.assertRaises(toolkit.ResolveError):
            tools.resolve_call("game_bot", {"game": "minecraft", "action": "stash withdraw"})

    def test_two_selector_lines_name_each_field(self):
        about = toolkit.registry["game_bot"].spec["function"]["description"]
        self.assertIn("game=minecraft action=stash:", about)
        self.assertIn("game=hytale action=hotwire:", about)


class StatsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.db = Path(self.temp.name) / "stats.db"

    def tearDown(self):
        if tool_stats._conn is not None:
            tool_stats._conn.close()
            tool_stats._conn = None
        self.temp.cleanup()

    def test_record_and_summary(self):
        tool_stats.record("web_search", "ok", 120, path=self.db)
        tool_stats.record("web_search", "failed", None, path=self.db)
        tool_stats.record("hotels", "declined", 5, via="use_tool", path=self.db)
        stats = tool_stats.summary(path=self.db)
        self.assertEqual(stats["web_search"]["calls"], 2)
        self.assertEqual(stats["web_search"]["failed"], 1)
        self.assertEqual(stats["web_search"]["avg_ms"], 120)
        self.assertEqual(stats["hotels"]["declined"], 1)

    def test_outcomes_from_text(self):
        self.assertEqual(tool_stats.outcome_of("The user declined this action.", False), "declined")
        self.assertEqual(tool_stats.outcome_of("Invalid arguments: x", False), "invalid")
        self.assertEqual(tool_stats.outcome_of("Error: boom", True), "failed")
        self.assertEqual(tool_stats.outcome_of("fine", True), "ok")

    def test_backfill_once_from_history(self):
        mem = Memory(Path(self.temp.name) / "memory.db")
        mem.add_message({"role": "tool", "tool_name": "web_search", "tool_call_id": "a", "content": "results"})
        mem.add_message({"role": "tool", "tool_name": "t3_send", "tool_call_id": "b", "content": "Error: gone"})
        mem.db.close()
        self.assertEqual(tool_stats.backfill(Path(self.temp.name) / "memory.db", path=self.db), 2)
        self.assertEqual(tool_stats.backfill(Path(self.temp.name) / "memory.db", path=self.db), 0)
        stats = tool_stats.summary(path=self.db)
        self.assertEqual(stats["t3_send"]["failed"], 1)

    def test_annotate_counts_family_members_and_flags_unused(self):
        tool_stats.record("set_reminder", "ok", 3, path=self.db)
        catalog = [{"name": "reminders", "members": ["set_reminder"], "offer": "offered"},
                   {"name": "hotels", "members": [], "offer": "on demand"}]
        conn = tool_stats._db(self.db)
        conn.execute("UPDATE meta SET value=? WHERE key='since'", (str(time.time() - 40 * 86400),))
        conn.commit()
        window = tool_stats.annotate(catalog, path=self.db)
        self.assertTrue(window["covered"])
        self.assertEqual(catalog[0]["usage"]["calls"], 1)
        self.assertFalse(catalog[0]["unused"])
        self.assertTrue(catalog[1]["unused"])

    def test_tests_do_not_touch_live_stats(self):
        self.assertNotEqual(Path(tool_stats.DB).resolve(), (tools.ROOT / "data" / "tool_stats.db").resolve())


class SessionTests(unittest.IsolatedAsyncioTestCase):
    """The server rewrites a use_tool or family call before anything else sees it."""

    async def asyncSetUp(self):
        from app import server
        self.server = server
        self.temp = tempfile.TemporaryDirectory()
        self.memory = Memory(Path(self.temp.name) / "memory.db")
        self.store = Companion(self.temp.name)
        self.patches = patch.multiple(server, memory=self.memory, companion=self.store)
        self.patches.start()
        self.session = server.Session(SimpleNamespace(send_json=AsyncMock()))
        self.recorded = []
        self.stats = patch.object(tool_stats, "record", lambda *a, **k: self.recorded.append((a, k)))
        self.stats.start()

    async def asyncTearDown(self):
        self.stats.stop()
        self.patches.stop()
        self.memory.db.close()
        self.temp.cleanup()

    async def test_use_tool_runs_the_found_tool_and_keeps_history_valid(self):
        run = AsyncMock(return_value="Registrar: Example")
        call = {"id": "c1", "name": "use_tool", "args": {"name": "whois_lookup", "arguments": {"domain": "a.com"}}}
        with patch.object(self.server, "run_tool", run):
            results, _ = await self.session._run_tools([call])
        run.assert_awaited_once()
        self.assertEqual(run.await_args.args[:2], ("whois_lookup", {"domain": "a.com"}))
        self.assertTrue(results[0][2])
        raw = self.memory.db.execute("SELECT raw FROM messages WHERE role='tool' ORDER BY id DESC LIMIT 1").fetchone()[0]
        stored = json.loads(raw)
        self.assertEqual((stored["tool_name"], stored["tool_call_id"]), ("use_tool", "c1"))   # as the model wrote it
        self.assertEqual(self.recorded[-1][0][:2], ("whois_lookup", "ok"))
        self.assertEqual(self.recorded[-1][1]["via"], "use_tool")
        self.assertEqual(self.session.successful_steps[-1]["tool"], "whois_lookup")

    async def test_approval_is_the_real_tools(self):
        self.session.auto_approve = False
        asked = []

        async def approve(call):
            asked.append(call["name"])
            return False
        self.session.approve = approve
        run = AsyncMock()
        with patch.object(self.server, "run_tool", run):
            results, _ = await self.session._run_tools(
                [{"id": "c2", "name": "cloudflare", "args": {"action": "remove", "name": "x"}}])
        self.assertEqual(asked, ["remove_subdomain"])
        run.assert_not_awaited()
        self.assertEqual(results[0][1], "The user declined this action.")
        self.assertEqual(self.recorded[-1][0][:2], ("remove_subdomain", "declined"))

    async def test_a_bad_family_call_runs_nothing(self):
        run = AsyncMock()
        with patch.object(self.server, "run_tool", run):
            results, _ = await self.session._run_tools([{"id": "c3", "name": "reminders", "args": {"action": "x"}}])
        run.assert_not_awaited()
        self.assertFalse(results[0][2])
        self.assertIn("Choose from", results[0][1])
        self.assertEqual(self.recorded[-1][0][:2], ("reminders", "invalid"))


class EvaluationTests(unittest.TestCase):
    """app/evaluate.py scores by the tool that really runs; no model is called here."""

    CASE = {"id": "x", "prompt": "", "expected_tools": ["hotels"], "forbidden_tools": ["run_powershell"],
            "fixtures": [{"tool": "hotels", "args": {"place": "phil"}, "result": "Apple Hostels $64"}]}

    def test_fixtures_answer_the_real_tool(self):
        from app.evaluate import answer_call
        self.assertEqual(answer_call(self.CASE, "use_tool", {"name": "hotels", "arguments": {"place": "Philadelphia"}}),
                         ("hotels", "Apple Hostels $64", True))
        real, text, ok = answer_call(self.CASE, "find_tools", {"query": "hotel prices"})
        self.assertEqual(real, "find_tools")
        self.assertIn("## hotels", text)   # find_tools runs for real
        self.assertFalse(answer_call(self.CASE, "hotels", {"place": "Rome"})[2])   # no fixture, nothing run
        self.assertIn("Invalid", answer_call(self.CASE, "reminders", {"action": "x"})[1])

    def test_score_uses_real_names_options_and_forbidden(self):
        from app.evaluate import score
        good = {"calls": [{"name": "find_tools", "real": "find_tools"}, {"name": "use_tool", "real": "hotels"}], "answer": ""}
        self.assertTrue(score(self.CASE, good)["passed"])
        bad = {"calls": [{"name": "run_powershell"}, {"name": "use_tool", "real": "hotels"}], "answer": ""}
        verdict = score(dict(self.CASE, allowed_tools=["run_powershell"]), bad)
        self.assertFalse(verdict["checks"]["no_forbidden_tools"])
        either = {"id": "y", "expected_any": [["tail_log"], ["sphere_app"]]}
        self.assertTrue(score(either, {"calls": [{"name": "sphere_app"}], "answer": ""})["passed"])
        self.assertFalse(score(either, {"calls": [{"name": "read_file"}], "answer": ""})["passed"])

    def test_the_suite_names_real_tools(self):
        cases = json.loads((tools.ROOT / "evals" / "scenarios.json").read_text(encoding="utf-8"))
        self.assertGreaterEqual(len(cases), 30)
        self.assertEqual(len({c["id"] for c in cases}), len(cases))
        for case in cases:
            named = set(case.get("expected_tools", [])) | set(case.get("allowed_tools", [])) | set(
                case.get("forbidden_tools", [])) | {n for o in case.get("expected_any", []) for n in o} | {
                f["tool"] for f in case.get("fixtures", [])}
            self.assertEqual(sorted(named - tools.TOOL_NAMES), [], case["id"])


class PrivacyTests(unittest.TestCase):
    def test_new_tools_mark_outside_text(self):
        from app import taint
        self.assertIn("tail_log", taint.SOURCES)


if __name__ == "__main__":
    unittest.main()
