"""app/t3_queue.py: T3 jobs that wait their turn.

The owner kept asking for "once the current NewsMap changes are done, send this to T3", and she
could only start the thread at once (on top of the running work) or not at all.
"""
import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from app import t3, t3_queue, tools


class Bench:
    """A queue with made-up T3 Code behind it."""

    def __init__(self, folder):
        self.now = 1000.0
        self.status = {}        # thread id -> status
        self.busy = {}          # project -> ids at work
        self.started, self.told = [], []
        self.fail_start = None

        async def busy_threads(project):
            return list(self.busy.get(project, []))

        async def status(thread):
            return self.status.get(thread)

        def check_model(model):
            if model == "llama":
                raise RuntimeError("T3 Code has no model matching 'llama'.")

        async def start(project, message, model):
            if self.fail_start:
                raise RuntimeError(self.fail_start)
            ident = f"t{len(self.started) + 1}"
            self.started.append((project, message, model))
            self.status[ident] = "running"
            return ident, f"Started a thread (id {ident})."

        async def announce(text):
            self.told.append(text)

        self.queue = t3_queue.Queue(folder, dict(busy_threads=busy_threads, status=status, check_model=check_model,
                                                 start=start, announce=announce), clock=lambda: self.now)

    def run(self, coro):
        return asyncio.run(coro)

    def tick(self, later=30):
        self.now += later
        self.run(self.queue.tick())


class QueueTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.b = Bench(Path(self.temp.name))
        store = self.b.queue.store
        self.addCleanup(store.db.close)

    def test_waits_for_the_work_running_in_the_project(self):
        b = self.b
        b.busy["NewsMap"], b.status["a"], b.status["b"] = ["a", "b"], "running", "running"
        said = b.run(b.queue.add("NewsMap", "turn the calendar into a board", "opus", "project"))
        self.assertIn("Queued as q1, not started yet", said)
        self.assertIn("2 threads at work in NewsMap", said)
        self.assertEqual(b.started, [])
        b.tick()
        b.status["a"] = "completed"
        b.tick()
        self.assertEqual(b.started, [])                       # one of the two is still at work
        b.status["b"] = "idle"
        b.tick()
        self.assertEqual(b.started, [("NewsMap", "turn the calendar into a board", "opus")])   # exactly what was approved
        self.assertIn("has its turn now", b.told[0])
        self.assertIn("Started a thread (id t1)", b.told[0])
        b.tick()
        self.assertEqual(len(b.started), 1)                   # once
        self.assertEqual(b.queue.listing(), "")

    def test_nothing_running_starts_at_once(self):
        said = self.b.run(self.b.queue.add("NewsMap", "do it", "", "project"))
        self.assertTrue(said.startswith("Nothing was running to wait for. Started a thread"), said)
        self.assertEqual(self.b.queue.items(), [])

    def test_queued_jobs_for_a_project_run_in_order(self):
        b = self.b
        b.busy["NewsMap"], b.status["a"] = ["a"], "running"
        b.run(b.queue.add("NewsMap", "first", "", "project"))
        said = b.run(b.queue.add("NewsMap", "second", "", "project"))
        self.assertIn("1 job queued before it", said)
        b.status["a"] = "completed"
        b.tick()
        self.assertEqual([m for _, m, _ in b.started], ["first"])
        b.tick()
        self.assertEqual(len(b.started), 1)                   # the first job's own thread is at work now
        b.status["t1"] = "completed"
        b.tick()
        self.assertEqual([m for _, m, _ in b.started], ["first", "second"])

    def test_a_thread_this_queue_started_is_not_done_before_it_was_seen_at_work(self):
        b = self.b
        b.busy["P"], b.status["a"] = ["a"], "running"
        b.run(b.queue.add("P", "first", "", "project"))
        b.run(b.queue.add("P", "second", "", "project"))
        b.status["a"] = "completed"
        b.tick()
        b.status["t1"] = "idle"                               # T3 Code has not picked it up yet
        b.tick()
        self.assertEqual(len(b.started), 1)
        b.tick(t3_queue.QUIET_DONE)                           # still idle long after: it is over
        self.assertEqual(len(b.started), 2)

    def test_waits_for_one_thread(self):
        b = self.b
        b.status["mcp:1"] = "running"
        said = b.run(b.queue.add("Flights", "then this", "", "mcp:1"))
        self.assertIn("Queued as q1", said)
        b.status["mcp:1"] = "failed"
        b.tick()
        self.assertEqual(len(b.started), 1)                   # it still gets its turn, and the owner hears why
        self.assertIn("ended as failed", b.told[0])
        self.assertIn("Error", b.run(b.queue.add("Flights", "x", "", "no-such-thread")))
        b.status["done"] = "completed"
        self.assertTrue(b.run(b.queue.add("Flights", "y", "", "done")).startswith("Nothing was running"))

    def test_a_bad_model_is_refused_when_queued(self):
        self.b.busy["P"] = ["a"]
        with self.assertRaises(RuntimeError):
            self.b.run(self.b.queue.add("P", "x", "llama", "project"))
        self.assertEqual(self.b.queue.items(), [])

    def test_cancel_and_listing(self):
        b = self.b
        b.busy["P"], b.status["a"] = ["a"], "running"
        b.run(b.queue.add("P", "polish the board and make the cards draggable between every column please", "", "project"))
        listed = b.queue.listing()
        self.assertIn("q1  P: polish the board", listed)
        self.assertIn("t3_stop", listed)
        self.assertIn("Cancelled queued job q1", b.queue.cancel("Q1"))
        b.status["a"] = "completed"
        b.tick()
        self.assertEqual(b.started, [])
        self.assertIn("not waiting any more", b.queue.cancel("q1"))
        self.assertIn("No queued job", b.queue.cancel("q9"))

    def test_gives_up_after_a_day_and_says_so(self):
        b = self.b
        b.busy["P"], b.status["a"] = ["a"], "waiting"        # the thread it waits for sits on a question
        b.run(b.queue.add("P", "x", "", "project"))
        b.tick(t3_queue.GIVE_UP + 60)
        self.assertEqual(b.started, [])
        self.assertIn("was not started", b.told[0])
        self.assertEqual(b.queue.waiting(), [])

    def test_a_thread_t3_no_longer_knows_is_let_go(self):
        b = self.b
        b.busy["P"], b.status["a"] = ["a"], "running"
        b.run(b.queue.add("P", "x", "", "project"))
        del b.status["a"]                                     # archived or deleted meanwhile
        for _ in range(t3_queue.UNKNOWN_LOOKS - 1):
            b.tick()
        self.assertEqual(b.started, [])
        b.tick()
        self.assertEqual(len(b.started), 1)

    def test_a_start_that_fails_is_told_not_retried(self):
        b = self.b
        b.busy["P"], b.status["a"] = ["a"], "running"
        b.run(b.queue.add("P", "x", "", "project"))
        b.status["a"], b.fail_start = "completed", "T3 Code is not running"
        b.tick()
        b.tick()
        self.assertEqual(len(b.told), 1)
        self.assertIn("could not be started", b.told[0])

    def test_it_survives_a_restart(self):
        b = self.b
        b.busy["P"], b.status["a"] = ["a"], "running"
        b.run(b.queue.add("P", "x", "", "project"))
        again = t3_queue.Queue(Path(self.temp.name), b.queue.hooks, clock=lambda: b.now)
        self.assertEqual([i["id"] for i in again.waiting()], ["q1"])


class ToolTest(unittest.IsolatedAsyncioTestCase):
    async def test_t3_start_with_after_queues_and_without_starts(self):
        queue = AsyncMock()
        queue.add.return_value = "Queued as q1"
        with patch.object(t3_queue, "shared", return_value=queue), \
                patch.object(t3, "start_thread", AsyncMock(return_value="Started")) as start:
            self.assertEqual(await tools.run_tool("t3_start", {"project": "P", "message": "m", "after": "project"}, None, {}), "Queued as q1")
            queue.add.assert_awaited_once_with("P", "m", "", "project")
            start.assert_not_awaited()
            self.assertEqual(await tools.run_tool("t3_start", {"project": "P", "message": "m"}, None, {}), "Started")

    async def test_the_same_model_under_two_providers_is_pointed_out(self):
        chosen = {"provider": "claudeMythos", "label": "Claude Mythos", "slug": "claude-mythos-5-2", "name": "Claude Mythos 5.2",
                  "also": ["claudeAgent"]}
        with patch.object(t3, "pick_model", return_value=chosen), \
                patch.object(t3, "start_job", AsyncMock(return_value={"threadId": "id"})):
            said = await t3.start_thread("repo", "fix it", {}, "mythos")
            self.assertIn("went through Claude Mythos; claudeAgent offers the same model", said)
        with patch.object(t3, "pick_model", return_value=dict(chosen, also=[])), \
                patch.object(t3, "start_job", AsyncMock(return_value={"threadId": "id"})):
            self.assertNotIn("went through", await t3.start_thread("repo", "fix it", {}, "mythos"))


if __name__ == "__main__":
    unittest.main()
