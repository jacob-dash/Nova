"""Offline orchestration checks: dependency ordering, isolation and restart recovery."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app import bot_teams as teams, t3
from plugins import bot_teams as plugin


def plan():
    return [dict(id="api", message="Implement API and tests", mode="worktree"),
            dict(id="ui", message="Implement UI and tests", mode="worktree"),
            dict(id="integrate", message="Review and integrate both branches, run end-to-end tests",
                 depends_on=["api", "ui"])]


class TeamTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = teams.Teams(self.temp.name)
        self.ctx = SimpleNamespace(data_dir=Path(self.temp.name), cfg={}, origin=None)
        self.paths = patch.object(t3, "_project_path", side_effect=lambda p: str(Path(self.temp.name) / p))
        self.paths.start()
        self.addCleanup(self.paths.stop)
        ledger = patch.object(t3, "STARTED_FILE", Path(self.temp.name) / "nova-threads.json")   # never the real one
        ledger.start()
        self.addCleanup(ledger.stop)

    def create(self, jobs=None, limit=3):
        return self.db.create("Feature", "repo", "Build feature, preserve existing edits", jobs or plan(), limit, None)

    async def test_parallel_worktrees_then_integration_and_reports(self):
        team = self.create()
        start = AsyncMock(side_effect=[{"threadId": "a"}, {"threadId": "b"}, {"threadId": "c"}])
        detail = AsyncMock(return_value={"thread": {"status": "completed"},
                                        "messages": [{"role": "assistant", "text": "Implemented; tests passed; commit abc"}]})
        with patch.object(t3, "start_job", start), patch.object(t3, "thread_detail", detail):
            await teams.tick(self.db, {})
            self.assertEqual(start.await_count, 2)
            self.assertEqual(self.db.get(team["id"])["jobs"][2]["state"], "queued")
            self.assertEqual(start.await_args_list[0].kwargs["worktree"], "HEAD")
            await teams.tick(self.db, {})
            self.assertEqual(start.await_count, 3)
            args = start.await_args_list[2]
            self.assertEqual(args.kwargs["worktree"], "")
            self.assertIn("commit abc", args.args[1])
            self.assertIn("Full user request", args.args[1])
            self.assertIn("nova/", args.args[1])
            await teams.tick(self.db, {})
            self.assertEqual(teams.state(self.db.get(team["id"])), "completed")

    async def test_shared_writers_serialize_across_teams(self):
        first = self.create([dict(id="one", message="Edit API")])
        second = self.create([dict(id="two", message="Edit UI")])
        with patch.object(t3, "start_job", AsyncMock(return_value={"threadId": "one"})) as start:
            await teams.tick(self.db, {})
            self.assertEqual(start.await_count, 1)
            self.assertEqual(self.db.get(second["id"])["jobs"][0]["state"], "queued")
            self.assertEqual(self.db.get(first["id"])["jobs"][0]["state"], "running")

    async def test_limits_across_teams_and_per_team(self):
        self.create(limit=1)
        self.create(limit=2)
        with patch.object(t3, "start_job", AsyncMock(return_value={"threadId": "id"})) as start:
            await teams.tick(self.db, {"bot_team_max_parallel": 2})
            self.assertEqual(start.await_count, 2)

    async def test_failure_blocks_integration_and_waiting_holds_slot(self):
        team = self.create(limit=1)
        with patch.object(t3, "start_job", AsyncMock(return_value={"threadId": "a"})) as start:
            await teams.tick(self.db, {})
            with patch.object(t3, "thread_detail", AsyncMock(return_value={"thread": {"status": "running", "pendingRequestCount": 1}})):
                await teams.tick(self.db, {})
            self.assertEqual(start.await_count, 1)
            self.assertEqual(self.db.get(team["id"])["jobs"][0]["state"], "waiting")
            with patch.object(t3, "thread_detail", AsyncMock(return_value={"thread": {"status": "failed"}})):
                await teams.tick(self.db, {})
                await teams.tick(self.db, {})
            found = self.db.get(team["id"])
            self.assertEqual(found["jobs"][2]["state"], "queued")
            self.assertEqual(teams.state(found), "blocked")

    async def test_restart_and_launch_failure_never_duplicate(self):
        team = self.create()
        team["jobs"][0]["state"] = "starting"
        self.db.put(team)
        with patch.object(t3, "start_job", AsyncMock(side_effect=TimeoutError("ambiguous"))) as start:
            await teams.tick(self.db, {})
            await teams.tick(teams.Teams(self.temp.name), {})
            self.assertEqual(start.await_count, 1)  # UI only; API was already launching at restart
        found = self.db.get(team["id"])
        self.assertEqual([j["state"] for j in found["jobs"]], ["uncertain", "uncertain", "queued"])
        with self.assertRaisesRegex(ValueError, "Only a confirmed"):
            await plugin.t3_team_manage(dict(team_id=team["id"], job_id="api", action="retry"), self.ctx)
        with patch.object(t3, "thread_detail", AsyncMock(return_value={"thread": {"status": "running"}})):
            await plugin.t3_team_manage(dict(team_id=team["id"], job_id="api", action="attach", thread_id="recovered"), self.ctx)
        self.assertEqual(self.db.get(team["id"])["jobs"][0]["thread_id"], "recovered")

    async def test_pause_keeps_tracking_but_stops_launches(self):
        team = self.create()
        team["jobs"][0].update(state="running", thread_id="a")
        self.db.put(team)
        await plugin.t3_team_manage(dict(team_id=team["id"], action="pause"), self.ctx)
        with patch.object(t3, "start_job", AsyncMock()) as start, patch.object(t3, "thread_detail", AsyncMock(return_value={"thread": {"status": "completed"}})):
            await teams.tick(self.db, {})
            start.assert_not_awaited()
        self.assertEqual(self.db.get(team["id"])["jobs"][0]["state"], "completed")

    async def test_retry_preserves_history_and_uses_new_branch(self):
        team = self.create()
        job = team["jobs"][0]
        old_branch = job["branch"]
        job.update(state="failed", thread_id="old", summary="Failed test")
        self.db.put(team)
        result = json.loads(await plugin.t3_team_manage(dict(team_id=team["id"], action="retry", job_id="api"), self.ctx))
        retried = result["jobs"][0]
        self.assertEqual(retried["state"], "queued")
        self.assertNotEqual(retried["branch"], old_branch)
        self.assertEqual(retried["attempts"][0]["thread_id"], "old")

    async def test_read_error_keeps_slot_and_idle_is_not_done(self):
        team = self.create(limit=1)
        team["jobs"][0].update(state="running", thread_id="a")
        self.db.put(team)
        with patch.object(t3, "start_job", AsyncMock()) as start:
            with patch.object(t3, "thread_detail", AsyncMock(side_effect=RuntimeError("offline"))):
                await teams.tick(self.db, {})
            self.assertIn("offline", self.db.get(team["id"])["jobs"][0]["error"])
            with patch.object(t3, "thread_detail", AsyncMock(return_value={"thread": {"status": "idle"}})):
                await teams.tick(self.db, {})
            start.assert_not_awaited()
        self.assertEqual(self.db.get(team["id"])["jobs"][0]["state"], "running")

    def test_invalid_graphs_rejected_before_persistence(self):
        cases = [[dict(id="x", message="x", depends_on=["missing"])],
                 [dict(id="x", message="x", depends_on=["x"])],
                 [dict(id="x", message="x"), dict(id="x", message="y")],
                 [dict(id="x", message="x", mode="worktree")]]
        for jobs in cases:
            with self.subTest(jobs=jobs), self.assertRaises(ValueError):
                self.create(jobs)
        self.assertEqual(self.db.list(), [])

    async def test_structured_bridge_uses_cli_flags_and_stdin(self):
        with patch.object(t3, "_t3", AsyncMock(side_effect=[RuntimeError("no default model"), '{"thread":{"threadId":"id"}}'])) as cli:
            found = await t3.start_job("repo", "literal $() message", {"t3_provider": "p", "t3_model": "m"},
                                       title="Job", worktree="HEAD", branch="nova/test")
        self.assertEqual(found["threadId"], "id")
        self.assertIn("--worktree", cli.await_args.args)
        self.assertIn("--provider", cli.await_args.args)
        self.assertEqual(cli.await_args.kwargs["stdin"], "literal $() message")

    async def test_explicit_model_overrides_project_default(self):
        with patch.object(t3, "_t3", AsyncMock(return_value='{"thread":{"threadId":"id"}}')) as cli:
            await t3.start_job("repo", "fix it", {"t3_provider": "p", "t3_model": "m"},
                               provider="claudeAgent", model="claude-opus-5-5")
        args = cli.await_args.args
        self.assertEqual(args[args.index("--model") + 1], "claude-opus-5-5")
        self.assertEqual(args[args.index("--provider") + 1], "claudeAgent")
        self.assertEqual(cli.await_count, 1)

    async def test_submission_and_status_round_trip(self):
        submitted = await plugin.t3_team_start(dict(title="Feature", project="repo", request="Build the feature",
                                                   plan_json=json.dumps(plan()), max_parallel=2, spec_json="none"), self.ctx)
        self.assertIn("Team queued", submitted)
        listed = json.loads(await plugin.t3_team_status({}, self.ctx))
        self.assertEqual(len(listed), 1)
        shown = json.loads(await plugin.t3_team_status(dict(team_id=listed[0]["id"]), self.ctx))
        self.assertEqual(shown["jobs"][2]["waiting_for"], ["api", "ui"])
        self.assertEqual(shown["max_parallel"], 2)

    def test_transitive_dependencies_reach_final_integration(self):
        jobs = [dict(id="api", mode="worktree", message="Implement API"),
                dict(id="review", mode="read_only", message="Review API branch", depends_on=["api"]),
                dict(id="integrate", message="Integrate and test API branch", depends_on=["review"])]
        team = self.create(jobs)
        team["jobs"][0].update(thread_id="api-thread", summary="API commit abc123")
        message = teams.prompt(team, team["jobs"][2])
        self.assertIn("API commit abc123", message)
        self.assertIn(team["jobs"][0]["branch"], message)


if __name__ == "__main__":
    unittest.main()
