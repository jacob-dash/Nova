"""Run with python -m unittest tests.test_agent_skills."""
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from app import taint
from plugins import agent_skills as plugin


class Briefs(unittest.TestCase):
    def test_hunt_brief_carries_scope_and_limits(self):
        text = plugin.hunt_brief("music.spherein.space", "my own site", "IDOR", "test user bob")
        self.assertTrue(text.startswith("Use the bug-hunt skill"))
        for part in ("music.spherein.space", "my own site", "scope.md", "IDOR", "test user bob", "rates low"):
            self.assertIn(part, text)
        self.assertIn("a full hunt", plugin.hunt_brief("x.test", "practice lab"))

    def test_icm_brief_modes(self):
        build = plugin.icm_brief("a weekly podcast pipeline")
        self.assertIn("Build mode", build)
        self.assertIn("walk test", build)
        moved = plugin.icm_brief("make it easy for agents", "restructure", "C:/notes")
        self.assertIn("Restructure mode on: C:/notes", moved)
        self.assertIn("move nothing until the migration map is approved", moved)

    def test_tools_are_acting_for_taint(self):
        for name in ("bug_hunt", "icm_design"):
            self.assertIn(name, taint.ACTING)


class Tools(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ctx = SimpleNamespace(cfg={}, origin="", web=False)
        self.start_job = AsyncMock(return_value={"threadId": "thread-1"})
        self.create = AsyncMock(return_value="Created")
        for p in (patch.object(plugin.t3, "start_job", self.start_job),
                  patch.object(plugin.t3, "create_project", self.create),
                  patch.object(plugin.t3, "projects", lambda: [{"title": "icm-workspaces", "path": "x"}])):
            p.start()
            self.addCleanup(p.stop)

    async def test_hunt_needs_a_reason(self):
        said = await plugin.bug_hunt({"target": "example.com"}, self.ctx)
        self.assertIn("not started", said)
        self.start_job.assert_not_called()

    async def test_hunt_makes_the_shared_project_once(self):
        said = await plugin.bug_hunt({"target": "west.spherein.space", "authorization": "my own site"}, self.ctx)
        self.assertIn("thread-1", said)
        self.create.assert_awaited_once_with("bug-hunts")
        project, message = self.start_job.call_args.args[:2]
        self.assertEqual(project, "bug-hunts")
        self.assertIn("west.spherein.space", message)
        self.assertEqual(self.start_job.call_args.kwargs["title"], "Bug hunt: west.spherein.space")

    async def test_hunt_in_the_named_project(self):
        await plugin.bug_hunt({"target": "west", "authorization": "mine", "project": "west.spherein.space"}, self.ctx)
        self.assertEqual(self.start_job.call_args.args[0], "west.spherein.space")
        self.create.assert_not_called()

    async def test_icm_build_and_restructure(self):
        said = await plugin.icm_design({"subject": "client onboarding"}, self.ctx)
        self.assertIn("thread-1", said)
        self.create.assert_not_called()            # the project is already there
        self.assertEqual(self.start_job.call_args.args[0], "icm-workspaces")
        self.assertIn("mode must be", await plugin.icm_design({"subject": "x", "mode": "sideways"}, self.ctx))
        missing = await plugin.icm_design({"subject": "x", "mode": "restructure", "folder": "C:/no/such/dir"}, self.ctx)
        self.assertIn("is not a folder", missing)
        with tempfile.TemporaryDirectory() as d:
            await plugin.icm_design({"subject": "tidy", "mode": "restructure", "folder": d}, self.ctx)
            self.assertIn(f"Restructure mode on: {d}", self.start_job.call_args.args[1])

    async def test_dev_method_briefs(self):
        said = await plugin.dev_method({"task": "add a retry to the fetcher", "project": "Flights"}, self.ctx)
        self.assertIn("thread-1", said)
        project, brief = self.start_job.call_args.args[:2]
        self.assertEqual(project, "Flights")
        self.assertTrue(brief.startswith("Use the superpowers skill to build this"))
        for part in ("add a retry to the fetcher", "test-first", "Do not merge, push", "evidence"):
            self.assertIn(part, brief)
        await plugin.dev_method({"task": "x", "project": "p", "method": "plan"}, self.ctx)
        self.assertIn("change no code", self.start_job.call_args.args[1])
        await plugin.dev_method({"task": "x", "project": "p", "method": "debug", "notes": "only on Mondays"}, self.ctx)
        self.assertIn("root cause before changing anything", self.start_job.call_args.args[1])
        self.assertIn("only on Mondays", self.start_job.call_args.args[1])
        self.assertIn("method must be", await plugin.dev_method({"task": "x", "project": "p", "method": "yolo"}, self.ctx))
        self.assertIn("say what to do", await plugin.dev_method({"task": "x"}, self.ctx))
        self.assertIn("dev_method", taint.ACTING)

    async def test_t3_errors_come_back_as_text(self):
        self.start_job.side_effect = RuntimeError("'nope' is not a T3 Code project")
        said = await plugin.icm_design({"subject": "x", "project": "nope"}, self.ctx)
        self.assertTrue(said.startswith("Error:"))


if __name__ == "__main__":
    unittest.main()
