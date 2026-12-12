"""Offline checks for the team scheduler's start times, load and quota holds,
project checks, temporary-error retries, the drop folder, the local tasks MCP
server, Claude plan usage and the GitHub issue worker."""
import asyncio
import json
import os
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app import bot_teams as teams, issue_worker, mcp_tasks, plan_usage, t3, task_inbox
from plugins import bot_teams as plugin


class Base(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "repo").mkdir()
        self.db = teams.Teams(self.root)
        self.paths = patch.object(t3, "_project_path", side_effect=lambda p: str(self.root / p))
        self.paths.start()
        self.addCleanup(self.paths.stop)
        teams._checks.clear()
        teams.HOLD["reason"] = ""

    def single(self, **extra):
        return self.db.create("Job", "repo", "Do the thing", [dict(id="one", message="Do it")], 1, None, **extra)


class StartTimeTests(Base):
    def test_parsing(self):
        now = datetime(2026, 12, 3, 22, 30)
        self.assertEqual(teams.start_time("", {}, now), 0.0)
        self.assertEqual(teams.start_time("now", {}, now), 0.0)
        self.assertEqual(datetime.fromtimestamp(teams.start_time("tonight", {}, now)), datetime(2026, 12, 4, 1, 0))
        self.assertEqual(datetime.fromtimestamp(teams.start_time("tonight", {"bot_team_night_start": "23:15"}, now)),
                         datetime(2026, 12, 3, 23, 15))
        self.assertEqual(datetime.fromtimestamp(teams.start_time("06:00", {}, now)), datetime(2026, 12, 4, 6, 0))
        self.assertEqual(datetime.fromtimestamp(teams.start_time("2026-12-05T09:00", {}, now)), datetime(2026, 12, 5, 9, 0))
        for bad in ("25:00", "soonish", "2027-06-01T00:00"):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                teams.start_time(bad, {}, now)

    async def test_scheduled_team_waits_then_start_now(self):
        team = self.single(start_after=time.time() + 3600)
        self.assertEqual(teams.state(team), "scheduled")
        self.assertIn("starts_at", teams.describe(team))
        with patch.object(t3, "start_job", AsyncMock(return_value={"threadId": "a"})) as start:
            await teams.tick(self.db, {})
            start.assert_not_awaited()
            ctx = SimpleNamespace(data_dir=self.root, cfg={}, origin=None)
            await plugin.t3_team_manage(dict(team_id=team["id"], action="start_now"), ctx)
            await teams.tick(self.db, {})
            start.assert_awaited_once()

    async def test_tool_takes_start_at(self):
        ctx = SimpleNamespace(data_dir=self.root, cfg={}, origin=None)
        text = await plugin.t3_team_start(dict(title="Later", project="repo", request="Do it overnight",
                                               plan_json=json.dumps([dict(id="one", message="Do it")]),
                                               start_at="tonight", spec_json="none"), ctx)
        self.assertIn("It starts at", text)
        self.assertEqual(teams.state(self.db.list()[0]), "scheduled")


class HoldTests(Base):
    async def test_busy_host_holds_launches(self):
        self.single()
        cfg = {"bot_team_host_limits": {"cpu": 80, "memory": 90}}
        fake = SimpleNamespace(virtual_memory=lambda: SimpleNamespace(percent=50.0), cpu_percent=lambda interval: 97.0)
        with patch.dict(sys.modules, {"psutil": fake}), \
                patch.object(t3, "start_job", AsyncMock(return_value={"threadId": "a"})) as start:
            await teams.tick(self.db, cfg)
            start.assert_not_awaited()
            self.assertIn("CPU is 97%", teams.HOLD["reason"])
            self.assertIn("launches_held", teams.describe(self.db.list()[0]))
            fake.cpu_percent = lambda interval: 20.0
            await teams.tick(self.db, cfg)
            start.assert_awaited_once()
        self.assertEqual(teams.HOLD["reason"], "")

    def test_no_limits_means_no_check(self):
        with patch.dict(sys.modules, {"psutil": None}):
            self.assertEqual(teams.host_busy({}), "")
            self.assertEqual(teams.host_busy({"bot_team_host_limits": {"cpu": 0}}), "")

    async def test_quota_hold(self):
        self.single()
        usage = dict(ok=True, plan="max", windows=[dict(name="weekly", percent=96.0, resets_at="")], note="")
        with patch.object(plan_usage, "claude", AsyncMock(return_value=usage)), \
                patch.object(t3, "start_job", AsyncMock(return_value={"threadId": "a"})) as start:
            await teams.tick(self.db, {"bot_team_quota_hold_percent": 95})
            start.assert_not_awaited()
            self.assertIn("weekly usage is 96%", teams.HOLD["reason"])
            await teams.tick(self.db, {"bot_team_quota_hold_percent": 0})
            start.assert_awaited_once()


def finished(status="completed", text="Done; tests pass", worktree=None):
    return {"thread": {"status": status, "worktreePath": worktree}, "messages": [{"role": "assistant", "text": text}]}


class CheckTests(Base):
    def cfg(self, *commands):
        return {"bot_team_checks": {"repo": list(commands)}}

    async def settle(self, cfg):
        for _ in range(3):
            await asyncio.gather(*teams._checks.values(), return_exceptions=True)
            await teams.tick(self.db, cfg)

    async def test_passing_checks_complete_and_dependents_wait(self):
        team = self.db.create("Two", "repo", "Do both", [dict(id="one", message="first"),
                                                         dict(id="two", message="second", depends_on=["one"])], 2, None)
        team["jobs"][0].update(state="running", thread_id="a")
        self.db.put(team)
        cfg = self.cfg(f'"{sys.executable}" -c "print(41+1)"')
        with patch.object(t3, "thread_detail", AsyncMock(return_value=finished())), \
                patch.object(t3, "start_job", AsyncMock(return_value={"threadId": "b"})) as start:
            await teams.tick(self.db, cfg)
            self.assertEqual(self.db.get(team["id"])["jobs"][0]["state"], "verifying")
            start.assert_not_awaited()
            await asyncio.gather(*teams._checks.values())
            await teams.tick(self.db, cfg)
            job = self.db.get(team["id"])["jobs"][0]
            self.assertEqual(job["state"], "completed")
            self.assertIn("passed:", job["checks"])
            start.assert_awaited_once()

    async def test_failing_checks_get_one_follow_up_then_block(self):
        team = self.single()
        team["jobs"][0].update(state="running", thread_id="a")
        self.db.put(team)
        cfg = self.cfg(f'"{sys.executable}" -c "import sys; print(\'boom\'); sys.exit(3)"')
        send = AsyncMock(return_value="sent")
        with patch.object(t3, "thread_detail", AsyncMock(return_value=finished())), patch.object(t3, "send_to_thread", send):
            await teams.tick(self.db, cfg)
            await asyncio.gather(*teams._checks.values())
            await teams.tick(self.db, cfg)
            job = self.db.get(team["id"])["jobs"][0]
            self.assertEqual(job["state"], "running")
            self.assertIn("boom", send.await_args.args[1])
            self.assertIn("exit 3", job["checks"])
            await teams.tick(self.db, cfg)
            await asyncio.gather(*teams._checks.values())
            await teams.tick(self.db, cfg)
        found = self.db.get(team["id"])
        self.assertEqual(found["jobs"][0]["state"], "failed_checks")
        self.assertEqual(send.await_count, 1)
        self.assertEqual(teams.state(found), "blocked")

    async def test_review_runs_after_checks_and_sends_the_job_back_once(self):
        team = self.db.create("Two", "repo", "Do both", [dict(id="one", message="first"),
                                                         dict(id="two", message="second", depends_on=["one"])],
                              2, None, review=True)
        self.assertEqual([j["id"] for j in team["jobs"]], ["one", "review-one", "two", "review-two"])
        self.assertEqual(team["jobs"][2]["depends_on"], ["one", "review-one"])
        self.assertEqual(team["jobs"][1]["mode"], "read_only")
        self.assertIn("REVIEW VERDICT: pass", team["jobs"][1]["message"])
        self.assertIn("Evidence", teams.prompt(team, team["jobs"][0]))
        self.assertNotIn(teams.EVIDENCE, teams.prompt(team, team["jobs"][1]))
        reports = {"a": finished(), "r1": finished(text="Critical: f.py:3 is wrong\nREVIEW VERDICT: changes needed"),
                   "r2": finished(text="Fine now.\nREVIEW VERDICT: pass")}
        started = iter(["a", "r1", "r2", "b"])
        send = AsyncMock(return_value="sent")

        async def detail(thread_id, messages=2):
            return reports[thread_id]

        async def start(*args, **kw):
            return {"threadId": next(started)}

        def states():
            return {j["id"]: j["state"] for j in self.db.get(team["id"])["jobs"]}

        with patch.object(t3, "thread_detail", detail), patch.object(t3, "start_job", start), \
                patch.object(t3, "send_to_thread", send):
            await teams.tick(self.db, {})           # one starts
            await teams.tick(self.db, {})           # one done, its reviewer starts; two still waits
            self.assertEqual(states(), {"one": "completed", "review-one": "running", "two": "queued", "review-two": "queued"})
            await teams.tick(self.db, {})           # reviewer wants changes: one goes back, reviewer queued
            self.assertEqual(states()["one"], "running")
            self.assertEqual(states()["review-one"], "queued")
            self.assertEqual(send.await_args.args[0], "a")
            self.assertIn("f.py:3", send.await_args.args[1])
            await teams.tick(self.db, {})           # one done again, reviewer starts again
            await teams.tick(self.db, {})           # reviewer passes, two starts
        found = self.db.get(team["id"])
        self.assertEqual(found["jobs"][1]["verdict"], "pass")
        self.assertEqual(found["jobs"][1]["review_rounds"], 1)
        self.assertEqual(states()["two"], "running")
        self.assertEqual(send.await_count, 1)

    async def test_review_that_still_fails_blocks_until_accepted(self):
        team = self.db.create("One", "repo", "Do it", [dict(id="one", message="first"),
                                                       dict(id="notes", message="look", mode="read_only")],
                              1, None, review=True)
        self.assertEqual([j["id"] for j in team["jobs"]], ["one", "review-one", "notes"])   # read-only jobs get none
        team["jobs"][0].update(state="completed", thread_id="a")
        team["jobs"][1].update(state="running", thread_id="r", review_rounds=teams.REVIEW_ROUNDS)   # rounds used up
        team["jobs"][2]["state"] = "completed"
        self.db.put(team)
        bad = finished(text="Important: still broken\nREVIEW VERDICT: changes needed")
        send = AsyncMock()
        with patch.object(t3, "thread_detail", AsyncMock(return_value=bad)), patch.object(t3, "send_to_thread", send):
            await teams.tick(self.db, {})
        found = self.db.get(team["id"])
        self.assertEqual(found["jobs"][1]["state"], "failed_review")
        self.assertEqual(teams.state(found), "blocked")
        send.assert_not_awaited()
        ctx = SimpleNamespace(data_dir=self.root, cfg={}, origin=None)
        with self.assertRaises(ValueError):
            await plugin.t3_team_manage(dict(team_id=team["id"], action="accept", job_id="one"), ctx)
        await plugin.t3_team_manage(dict(team_id=team["id"], action="accept", job_id="review-one"), ctx)
        self.assertEqual(teams.state(self.db.get(team["id"])), "completed")

    async def test_review_without_a_verdict_is_asked_once(self):
        team = self.db.create("One", "repo", "Do it", [dict(id="one", message="first")], 1, None, review=True)
        team["jobs"][0].update(state="completed", thread_id="a")
        team["jobs"][1].update(state="running", thread_id="r")
        self.db.put(team)
        send = AsyncMock()
        with patch.object(t3, "thread_detail", AsyncMock(return_value=finished(text="Looks fine to me"))), \
                patch.object(t3, "send_to_thread", send):
            await teams.tick(self.db, {})
            self.assertEqual(self.db.get(team["id"])["jobs"][1]["state"], "running")
            self.assertEqual(send.await_args.args[0], "r")
            await teams.tick(self.db, {})
        self.assertEqual(self.db.get(team["id"])["jobs"][1]["state"], "failed_review")
        self.assertEqual(send.await_count, 1)

    def test_review_flags(self):
        plan = [dict(id="one", message="first", review=False), dict(id="two", message="second")]
        team = self.db.create("T", "repo", "Do", plan, 1, None, review=True)
        self.assertEqual([j["id"] for j in team["jobs"]], ["one", "two", "review-two"])
        team = self.db.create("T", "repo", "Do", [dict(id="one", message="first", review=True)], 1, None)
        self.assertEqual([j["id"] for j in team["jobs"]], ["one", "review-one"])
        with self.assertRaises(ValueError):
            self.db.create("T", "repo", "Do", [dict(id="one", message="x", review="yes")], 1, None)
        with self.assertRaises(ValueError):
            self.db.create("T", "repo", "Do", [dict(id="one", message="x"), dict(id="review-one", message="y")], 1, None, review=True)
        self.assertEqual(teams.review_verdict("REVIEW VERDICT: changes needed\nlater\nreview verdict: PASS"), "pass")
        self.assertEqual(teams.review_verdict("nothing"), "")
        spec = task_inbox.parse_text("project: repo\nreview: yes\n\nFix it")
        self.assertEqual(len(task_inbox.queue(self.db, {}, spec, None)["jobs"]), 2)

    async def test_checks_run_in_worktree_and_read_only_skips(self):
        worktree = self.root / "wt"
        worktree.mkdir()
        team = self.db.create("Mixed", "repo", "x", [dict(id="look", message="look", mode="read_only")], 1, None)
        team["jobs"][0].update(state="running", thread_id="a")
        self.db.put(team)
        cfg = self.cfg("exit 1")
        with patch.object(t3, "thread_detail", AsyncMock(return_value=finished(worktree=str(worktree)))):
            await teams.tick(self.db, cfg)
        self.assertEqual(self.db.get(team["id"])["jobs"][0]["state"], "completed")
        passed, report = teams.run_checks(str(worktree), [f'"{sys.executable}" -c "import os; print(os.getcwd())"'])
        self.assertTrue(passed)

    async def test_restart_while_verifying_reruns_checks(self):
        team = self.single()
        team["jobs"][0].update(state="verifying", thread_id="a", folder=str(self.root / "repo"))
        self.db.put(team)
        cfg = self.cfg(f'"{sys.executable}" -c "pass"')
        await self.settle(cfg)
        self.assertEqual(self.db.get(team["id"])["jobs"][0]["state"], "completed")

    def test_commands_come_only_from_config(self):
        self.assertEqual(teams.check_commands({}, str(self.root / "repo")), [])
        self.assertEqual(teams.check_commands({"bot_team_checks": {"repo": "pytest -q"}}, str(self.root / "repo")),
                         ["pytest -q"])
        self.assertEqual(teams.check_commands({"bot_team_checks": {"other": ["x"]}}, str(self.root / "repo")), [])


class RetryTests(Base):
    async def test_transient_failure_retries_with_backoff(self):
        team = self.db.create("W", "repo", "x", [dict(id="one", message="m", mode="worktree")], 1, None, integration=False)
        team["jobs"][0].update(state="running", thread_id="a")
        self.db.put(team)
        failed = finished("failed", "API Error: 529 overloaded_error")
        with patch.object(t3, "thread_detail", AsyncMock(return_value=failed)), \
                patch.object(t3, "start_job", AsyncMock(return_value={"threadId": "b"})) as start:
            await teams.tick(self.db, {})
            job = self.db.get(team["id"])["jobs"][0]
            self.assertEqual(job["state"], "queued")
            self.assertEqual(job["auto_retries"], 1)
            self.assertTrue(job["branch"].endswith("-retry1"))
            self.assertEqual(job["attempts"][0]["thread_id"], "a")
            self.assertGreater(job["not_before"], time.time() + 60)
            self.assertIn("retry_at", teams.describe(self.db.get(team["id"]))["jobs"][0])
            start.assert_not_awaited()
            found = self.db.get(team["id"])
            found["jobs"][0]["not_before"] = 0
            self.db.put(found)
            await teams.tick(self.db, {})
            start.assert_awaited_once()
            self.assertTrue(start.await_args.kwargs["branch"].endswith("-retry1"))

    async def test_gives_up_after_two_and_ignores_real_failures(self):
        team = self.single()
        team["jobs"][0].update(state="running", thread_id="a", auto_retries=2)
        self.db.put(team)
        with patch.object(t3, "thread_detail", AsyncMock(return_value=finished("failed", "429 Too Many Requests"))):
            await teams.tick(self.db, {})
        self.assertEqual(self.db.get(team["id"])["jobs"][0]["state"], "failed")
        other = self.single()
        other["jobs"][0].update(state="running", thread_id="b")
        self.db.put(other)
        with patch.object(t3, "thread_detail", AsyncMock(return_value=finished("failed", "The tests do not compile"))):
            await teams.tick(self.db, {})
        self.assertEqual(self.db.get(other["id"])["jobs"][0]["state"], "failed")


class InboxTests(Base):
    def test_parse_text(self):
        spec = task_inbox.parse_text("project: repo\ntitle: Fix\nstart: tonight\n\nFix the README.\nThanks")
        self.assertEqual(spec, dict(project="repo", title="Fix", start="tonight", request="Fix the README.\nThanks"))
        self.assertEqual(task_inbox.parse_text("project: repo\nJust do it")["request"], "Just do it")

    def test_take_files(self):
        box = task_inbox.folder(self.root)
        box.mkdir()
        (box / "a.txt").write_text("project: repo\n\nFix the spelling", encoding="utf-8")
        (box / "b.json").write_text(json.dumps({"project": "repo", "request": "Look around", "mode": "read_only",
                                                "start_at": "tonight"}), encoding="utf-8")
        (box / "c.txt").write_text("no project here", encoding="utf-8")
        (box / "fresh.txt").write_text("project: repo\n\nlater", encoding="utf-8")
        (box / "skip.png").write_bytes(b"x")
        old = time.time() - 60
        for name in ("a.txt", "b.json", "c.txt"):
            os.utime(box / name, (old, old))
        results = task_inbox.take(self.db, {}, self.root)
        self.assertEqual([r[0] for r in results], ["a.txt", "b.json", "c.txt"])
        self.assertIsNone(results[2][1])
        self.assertIn("project", results[2][2])
        self.assertTrue((box / "fresh.txt").exists())
        self.assertTrue((box / "skip.png").exists())
        self.assertEqual(len(list((box / "done").iterdir())), 2)
        self.assertTrue((box / "failed" / "c.error.txt").exists())
        by_title = {t["title"]: t for t in self.db.list()}
        self.assertEqual(by_title["Look around"]["jobs"][0]["mode"], "read_only")
        self.assertEqual(teams.state(by_title["Look around"]), "scheduled")

    def test_queue_refuses_worktree_single_job(self):
        with self.assertRaises(ValueError):
            task_inbox.queue(self.db, {}, {"project": "repo", "request": "x", "mode": "worktree"}, None)


class McpTasksTests(Base):
    def setUp(self):
        super().setUp()
        self.key = patch.object(mcp_tasks, "KEY_FILE", self.root / "mcp-tasks.key")
        self.key.start()
        self.addCleanup(self.key.stop)
        mcp_tasks._queued.clear()
        self.ctx = SimpleNamespace(data_dir=self.root, cfg={"mcp_tasks": True})

    def test_auth(self):
        token = mcp_tasks.token(create=True)
        self.assertTrue(mcp_tasks.authorized({"mcp_tasks": True}, f"Bearer {token}"))
        self.assertFalse(mcp_tasks.authorized({"mcp_tasks": True}, "Bearer nope"))
        self.assertFalse(mcp_tasks.authorized({}, f"Bearer {token}"))
        self.assertFalse(mcp_tasks.authorized({"mcp_tasks": True}, None))

    async def test_queue_and_status(self):
        listed = json.loads((await mcp_tasks.respond({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, self.ctx)).body)
        self.assertEqual({t["name"] for t in listed["result"]["tools"]}, {"queue_task", "task_status", "plan_usage"})
        reply = json.loads((await mcp_tasks.respond({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
            "name": "queue_task", "arguments": {"project": "repo", "request": "Add a test"}}}, self.ctx)).body)
        self.assertNotIn("isError", reply["result"])
        team_id = json.loads(reply["result"]["content"][0]["text"].split("\n")[0])["id"]
        status = await mcp_tasks.call("task_status", {"team_id": team_id}, self.ctx)
        self.assertIn('"state": "queued"', status["content"][0]["text"])
        bad = await mcp_tasks.call("queue_task", {"project": "repo"}, self.ctx)
        self.assertTrue(bad["isError"])

    async def test_rate_limit(self):
        mcp_tasks._queued.extend([time.monotonic()] * mcp_tasks.PER_HOUR)
        result = await mcp_tasks.call("queue_task", {"project": "repo", "request": "x"}, self.ctx)
        self.assertTrue(result["isError"])


class PlanUsageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        plan_usage._cache.update(at=0.0, value=None)

    def test_parse_and_describe(self):
        data = {"five_hour": None, "seven_day": {"utilization": 34.0, "resets_at": "2026-12-07T13:00:00+00:00"},
                "seven_day_opus": {"utilization": None}}
        windows = plan_usage.parse(data)
        self.assertEqual(windows, [dict(name="weekly", percent=34.0, resets_at="2026-12-07T13:00:00+00:00")])
        text = plan_usage.describe(dict(ok=True, plan="max", windows=windows, note=""))
        self.assertIn("weekly: 34% used", text)
        self.assertIn("unknown", plan_usage.describe(dict(ok=False, plan="", windows=[], note="x")))

    async def test_expired_sign_in_is_not_sent(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / ".credentials.json"
            path.write_text(json.dumps({"claudeAiOauth": {"accessToken": "secret", "expiresAt": 1000}}), encoding="utf-8")
            with patch.object(plan_usage, "CREDENTIALS", path), patch("httpx.AsyncClient") as client:
                usage = await plan_usage.claude(fresh=True)
            client.assert_not_called()
        self.assertFalse(usage["ok"])
        self.assertIn("expired", usage["note"])
        self.assertNotIn("secret", json.dumps(usage))


ME = "U_me"


def issue(number, author_id=ME, login="me", bot=False):
    return dict(number=number, title=f"Issue {number}", body=f"Fix thing {number}",
                author={"id": author_id, "login": login, "is_bot": bot}, url=f"u{number}")


class IssueWorkerTests(Base):
    CFG = {"issue_worker": {"enabled": True, "repos": {"me/repo": "repo"}, "label": "for:nova"}}

    def setUp(self):
        super().setUp()
        issue_worker._me.update(login="", id="", at=0.0)
        issue_worker._owned.clear()
        issue_worker._ignored.clear()

    def fake_run(self, issues, ahead="2", owner=ME, org=False, origin="https://github.com/me/repo.git"):
        calls = []
        state = {"owner": owner, "org": org}

        async def run(*args, cwd=None, stdin=None, timeout=120):
            calls.append((args, stdin))
            if args[:3] == ("gh", "api", "user"):
                return json.dumps({"login": "me", "id": ME})
            if args[:3] == ("gh", "repo", "view") and "owner,isInOrganization" in args:
                return json.dumps({"isInOrganization": state["org"], "owner": {"id": state["owner"], "login": "x"}})
            if args[:3] == ("gh", "issue", "list"):
                return json.dumps(issues)
            if args[:3] == ("gh", "repo", "view"):
                return "main"
            if "remote" in args:
                return origin
            if "rev-list" in args:
                return ahead
            if args[:3] == ("gh", "pr", "create"):
                return "https://github.com/me/repo/pull/9"
            return ""
        return run, calls, state

    async def test_only_issues_opened_by_me_by_account_id(self):
        issues = [issue(3),
                  issue(4, author_id="U_stranger", login="stranger"),
                  issue(5, author_id="U_impostor", login="me"),      # same login text, different account
                  issue(6, bot=True)]
        run, calls, _ = self.fake_run(issues)
        with patch.object(issue_worker, "run", run):
            news = await issue_worker.step(self.db, self.CFG, poll_seconds=0)
            again = await issue_worker.step(self.db, self.CFG, poll_seconds=0)
        self.assertEqual(len(news), 1)
        self.assertEqual(again, [])
        [team] = self.db.list()
        job = team["jobs"][0]
        self.assertEqual((team["issue"]["number"], job["mode"], job["base"]), (3, "worktree", "origin/main"))
        self.assertIn("Fix thing 3", job["message"])
        self.assertIn("Do not push", teams.prompt(team, job))
        self.assertTrue(any(c[0][:3] == ("git", "-C", str(self.root / "repo")) and "fetch" in c[0] for c in calls))

    async def test_organization_and_other_peoples_repos_are_refused(self):
        for owner, org in ((ME, True), ("U_someone_else", False), ("U_org", True)):
            with self.subTest(owner=owner, org=org):
                issue_worker._owned.clear()
                run, calls, _ = self.fake_run([issue(3)], owner=owner, org=org)
                with patch.object(issue_worker, "run", run):
                    news = await issue_worker.step(self.db, self.CFG, poll_seconds=0)
                self.assertEqual(news, [])
                self.assertFalse(any(c[0][:3] == ("gh", "issue", "list") for c in calls))
        self.assertEqual(self.db.list(), [])

    async def test_clone_pointing_elsewhere_is_refused(self):
        run, calls, _ = self.fake_run([issue(3)], origin="git@github.com:some-org/repo.git")
        with patch.object(issue_worker, "run", run):
            await issue_worker.step(self.db, self.CFG, poll_seconds=0)
        self.assertEqual(self.db.list(), [])
        self.assertFalse(any("fetch" in c[0] for c in calls))

    def issue_team(self, number, state="completed"):
        team = self.db.create(f"Issue #{number}", "repo", "x", [dict(id="fix", mode="worktree", base="origin/main",
                                                                   message="m")], 1, None, integration=False,
                              extra={"issue": dict(repo="me/repo", number=number, url="u", title="Typo",
                                                   default="main", reported=False, pr="", error="")})
        team["jobs"][0].update(state=state, folder=str(self.root / "repo"), summary="Fixed it", checks="passed: x")
        self.db.put(team)
        return team

    async def test_delivers_draft_pr_after_completion(self):
        run, calls, _ = self.fake_run([])
        team = self.issue_team(3)
        with patch.object(issue_worker, "run", run):
            news = await issue_worker.step(self.db, {}, poll_seconds=0)
            await issue_worker.step(self.db, {}, poll_seconds=0)
        self.assertEqual(news, ["Draft pull request for me/repo#3: https://github.com/me/repo/pull/9"])
        commands = [c[0] for c in calls]
        push = next(c for c in commands if "push" in c)
        self.assertIn(f"HEAD:refs/heads/{team['jobs'][0]['branch']}", push)
        create = next(c for c in calls if c[0][:3] == ("gh", "pr", "create"))
        self.assertIn("--draft", create[0])
        self.assertIn("Closes #3", create[1])
        self.assertEqual(sum(1 for c in commands if c[:3] == ("gh", "pr", "create")), 1)
        self.assertEqual(self.db.get(team["id"])["issue"]["pr"], "https://github.com/me/repo/pull/9")

    async def test_nothing_posted_or_pushed_if_repo_moved_to_an_org(self):
        run, calls, _ = self.fake_run([], org=True)
        team = self.issue_team(3)
        self.issue_team(4, state="failed_checks")
        with patch.object(issue_worker, "run", run):
            await issue_worker.step(self.db, {}, poll_seconds=0)
        self.assertFalse(any(c[0][:2] == ("gh", "issue") or c[0][:2] == ("gh", "pr") or "push" in c[0] for c in calls))
        self.assertIn("no longer a personal repo", self.db.get(team["id"])["issue"]["error"])

    async def test_worktree_with_foreign_origin_is_not_pushed(self):
        run, calls, _ = self.fake_run([], origin="https://github.com/some-org/repo")
        team = self.issue_team(3)
        with patch.object(issue_worker, "run", run):
            await issue_worker.step(self.db, {}, poll_seconds=0)
        self.assertFalse(any("push" in c[0] or c[0][:3] == ("gh", "pr", "create") for c in calls))
        self.assertIn("origin remote", self.db.get(team["id"])["issue"]["error"])

    async def test_no_commits_and_blocked_get_one_comment(self):
        run, calls, _ = self.fake_run([], ahead="0")
        self.issue_team(5)
        self.issue_team(6, state="failed_checks")
        with patch.object(issue_worker, "run", run):
            await issue_worker.step(self.db, {}, poll_seconds=0)
            await issue_worker.step(self.db, {}, poll_seconds=0)
        comments = [c[0] for c in calls if c[0][:3] == ("gh", "issue", "comment")]
        self.assertEqual(sorted(c[3] for c in comments), ["5", "6"])
        self.assertFalse(any("push" in c[0] for c in calls))

    def test_disabled_by_default(self):
        self.assertFalse(issue_worker.enabled({}))
        self.assertFalse(issue_worker.enabled({"issue_worker": {"enabled": True}}))

    async def test_config_cannot_add_other_authors(self):
        cfg = {"issue_worker": dict(self.CFG["issue_worker"], authors=["stranger"], allowed_authors=["stranger"])}
        run, _, _ = self.fake_run([issue(4, author_id="U_stranger", login="stranger")])
        with patch.object(issue_worker, "run", run):
            news = await issue_worker.step(self.db, cfg, poll_seconds=0)
        self.assertEqual(news, [])
        self.assertEqual(self.db.list(), [])

    async def test_origin_parsing(self):
        for url, expected in (("https://github.com/me/repo.git", "me/repo"), ("git@github.com:me/repo.git", "me/repo"),
                              ("https://github.com/me/repo", "me/repo"), ("https://gitlab.com/me/repo", "")):
            async def run(*args, **kw):
                return url
            with self.subTest(url=url), patch.object(issue_worker, "run", run):
                self.assertEqual(await issue_worker.origin_repo("x"), expected)


if __name__ == "__main__":
    unittest.main()
