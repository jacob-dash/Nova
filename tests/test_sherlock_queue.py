"""Offline checks for the Sherlock lookup queue (plugins/sherlock.py). Sherlock
itself is never run: _search is replaced by a stand-in the test lets finish."""
import asyncio
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from plugins import sherlock


class QueueTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        sherlock._jobs.clear()
        sherlock._next_id, sherlock._serving, sherlock._wake = 1, False, None
        sherlock._waiters.clear()
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.said, self.cards, self.listening = [], [], True
        self.running, self.most, self.order, self.gates = 0, 0, [], {}

        async def say(note, notice=None):
            if self.listening:
                self.said.append((note, notice))
            return self.listening

        async def tell_page(**event):
            self.cards.append(event)
            return True

        self.ctx = SimpleNamespace(data_dir=Path(self.folder.name), say=say, tell_page=tell_page, origin=None)

        async def search(username, sites, reports, seconds):
            self.running += 1
            self.most = max(self.most, self.running)
            self.order.append(username)
            try:
                await self.gates.setdefault(username, asyncio.Event()).wait()
            finally:
                self.running -= 1
            if username == "broken":
                raise OSError("no such program")
            return True, f"Sherlock public username search: {username}.\nReport: C:\\r\\{username}.txt\n[+] GitHub: https://github.com/{username}\n[*] Search completed with 1 results", f"C:\\r\\{username}.txt"

        for target, value in (("_search", search), ("PYTHON", Path(sys.executable)), ("ANNOUNCE_SECONDS", 0.01)):
            patcher = patch.object(sherlock, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.tasks = []

    async def asyncTearDown(self):
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)

    async def start(self):
        self.tasks = [asyncio.create_task(sherlock.work(self.ctx)), asyncio.create_task(sherlock.announce(self.ctx))]
        await self.until(lambda: sherlock._serving)

    async def until(self, ready, seconds=3):
        for _ in range(int(seconds / 0.01)):
            if ready():
                return
            await asyncio.sleep(0.01)
        self.fail("timed out waiting")

    def finish(self, username):
        self.gates.setdefault(username, asyncio.Event()).set()

    def saved(self):
        return json.loads((Path(self.folder.name) / "sherlock" / "queue.json").read_text(encoding="utf-8"))

    async def test_lookups_return_at_once_and_run_one_at_a_time_to_the_end(self):
        await self.start()
        answers = [await asyncio.wait_for(sherlock.sherlock_search({"username": name}, self.ctx), 1)
                   for name in ("alpha", "beta", "gamma")]
        self.assertIn("Queued as Sherlock lookup #1", answers[0])
        self.assertIn("nothing ahead", answers[0])
        self.assertIn("with 2 ahead", answers[2])
        await self.until(lambda: self.order == ["alpha"])
        status = await sherlock.sherlock_status({}, self.ctx)
        self.assertIn("#1 'alpha': running now", status)
        self.assertIn("#3 'gamma': waiting", status)
        self.assertEqual(self.said, [])
        for at, name in enumerate(("alpha", "beta", "gamma"), 1):
            self.finish(name)
            await self.until(lambda: len(self.said) == at)   # told as each one finishes
            self.assertIn(f"lookup #{at} ", self.said[-1][0])
            self.assertIn(f"https://github.com/{name}", self.said[-1][0])
            self.assertIn("unverified", self.said[-1][0])
            self.assertIn("1 possible match. Report:", self.said[-1][1])
        self.assertEqual((self.order, self.most), (["alpha", "beta", "gamma"], 1))
        self.assertEqual([card["type"] for card in self.cards], ["tool_start", "tool_result"] * 3)
        self.assertTrue(all(job["state"] == "done" and job["told"] for job in self.saved()["jobs"]))

    async def test_result_is_held_until_she_can_tell_it_and_duplicates_are_not_queued(self):
        await self.start()
        self.listening = False              # mid-reply, or no page open
        await sherlock.sherlock_search({"username": "alpha", "sites": "GitHub, Reddit"}, self.ctx)
        again = await sherlock.sherlock_search({"username": "alpha", "sites": "reddit,github"}, self.ctx)
        self.assertIn("already running", again.replace("in the queue", "running"))
        self.assertEqual(len(sherlock._jobs), 1)
        self.finish("alpha")
        await self.until(lambda: sherlock._jobs[0]["state"] == "done")
        await asyncio.sleep(0.05)
        self.assertEqual(self.said, [])
        self.assertFalse(sherlock._jobs[0]["told"])
        self.listening = True
        await self.until(lambda: len(self.said) == 1)
        self.assertTrue(self.saved()["jobs"][0]["told"])

    async def test_a_lookup_asked_over_discord_goes_to_the_outbox_not_the_page(self):
        await self.start()
        self.ctx.origin = "Discord"
        await sherlock.sherlock_search({"username": "alpha"}, self.ctx)
        self.ctx.origin = None              # the next tool call is somebody else's
        self.finish("alpha")
        outbox = Path(self.folder.name) / "sherlock" / "outbox" / "job-1.json"
        await self.until(outbox.is_file)
        posted = json.loads(outbox.read_text(encoding="utf-8"))["text"]
        self.assertTrue(posted.startswith("Sherlock lookup #1 finished: 'alpha'. Matches are unverified"))
        self.assertIn("\nReport: C:\\r\\alpha.txt\n[+] GitHub: https://github.com/alpha", posted)
        self.assertTrue(posted.isascii())
        await asyncio.sleep(0.05)
        self.assertEqual(self.said, [])

    async def test_a_failed_lookup_is_reported_and_the_queue_carries_on(self):
        await self.start()
        for name in ("broken", "beta"):
            await sherlock.sherlock_search({"username": name}, self.ctx)
            self.finish(name)
        await self.until(lambda: len(self.said) == 2)
        self.assertIn("did not complete", self.said[0][0])
        self.assertIn("could not be run", self.said[0][1])
        self.assertIn("https://github.com/beta", self.said[1][0])

    async def test_a_restart_runs_what_was_cut_off_and_waiting(self):
        folder = Path(self.folder.name) / "sherlock"
        folder.mkdir()
        (folder / "queue.json").write_text(json.dumps({"next": 8, "jobs": [
            {"id": 6, "username": "alpha", "sites": [], "state": "running", "origin": None},
            {"id": 7, "username": "beta", "sites": ["GitHub"], "state": "waiting", "origin": None},
        ]}), encoding="utf-8")
        self.finish("alpha")
        self.finish("beta")
        await self.start()
        await self.until(lambda: len(self.said) == 2)
        self.assertEqual(self.order, ["alpha", "beta"])
        self.assertIn("Queued as Sherlock lookup #8", await sherlock.sherlock_search({"username": "gamma"}, self.ctx))

    async def test_closing_nova_leaves_the_running_lookup_to_be_run_again(self):
        await self.start()
        await sherlock.sherlock_search({"username": "alpha"}, self.ctx)
        await self.until(lambda: self.order == ["alpha"])
        await self.asyncTearDown()
        self.assertEqual(self.saved()["jobs"][0]["state"], "waiting")
        self.assertFalse(sherlock._serving)

    async def test_await_sherlock_uses_the_queue_quietly_and_cancel_detaches(self):
        await self.start()
        await sherlock.sherlock_search({"username": "alpha"}, self.ctx)
        waits = [asyncio.create_task(sherlock.await_sherlock({"username": name}, self.ctx))
                 for name in ("beta", "beta", "gamma", "alpha")]
        await self.until(lambda: len(sherlock._jobs) == 3)       # beta once; alpha shared
        waits[2].cancel()                                        # gamma: still waiting, nobody else
        await asyncio.gather(waits[2], return_exceptions=True)
        self.assertEqual([job["username"] for job in sherlock._jobs], ["alpha", "beta"])
        self.finish("alpha")
        self.finish("beta")
        results = await asyncio.wait_for(asyncio.gather(waits[0], waits[1], waits[3]), 3)
        self.assertTrue(results[0].startswith("Sherlock public username search: beta."))
        self.assertEqual(results[0], results[1])
        self.assertIn("https://github.com/alpha", results[2])
        await self.until(lambda: len(self.said) == 1)            # the user's own lookup only
        await asyncio.sleep(0.05)
        self.assertEqual((len(self.said), self.order, self.most), (1, ["alpha", "beta"], 1))
        self.assertIn("lookup #1 ", self.said[0][0])
        self.assertFalse((Path(self.folder.name) / "sherlock" / "outbox").exists())

    async def test_without_a_worker_the_search_runs_directly_and_bad_input_is_refused(self):
        self.finish("alpha")
        result = await sherlock.sherlock_search({"username": "alpha"}, self.ctx)
        self.assertIn("[+] GitHub", result)
        self.assertEqual(result, await sherlock.await_sherlock({"username": "alpha"}, self.ctx))
        self.assertEqual(sherlock._jobs, [])
        self.assertIn("Give one exact username", await sherlock.sherlock_search({"username": "two words"}, self.ctx))
        self.assertIn("without command-line options", await sherlock.sherlock_search({"username": "a", "sites": "--proxy"}, self.ctx))


if __name__ == "__main__":
    unittest.main()
