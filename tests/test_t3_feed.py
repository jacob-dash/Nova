"""The pushed thread table (app/t3_feed.py): when it is trusted, how all_threads uses it,
that the CLI is still asked when it is not live, and that the agent watcher makes the same
news from either source. Temp folders and fakes only: no T3 Code, no CLI, no live files."""
import json
import os
import socket
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from urllib.parse import quote

from app import discord_outbox, single, t3, t3_feed

LINK = "https://t3.example/threads/env-1/{id}"


def row(tid="thr_1", status="completed", run="r1", pending=0, project="p1", **more):
    return {"threadId": tid, "projectId": project, "title": "Fix the login page", "status": status,
            "latestRunId": run, "pendingRequestCount": pending, "model": "m", "providerInstanceId": "x",
            "settled": False, "pinned": False, "createdAt": "2026-12-01T00:00:00.000Z",
            "updatedAt": "2026-12-01T00:00:00.000Z", **more}


def write(path, rows, synced=True, version=1, age=0.0):
    path.write_text(json.dumps({"version": version, "at": 0, "synced": synced, "threads": rows}), encoding="utf-8")
    if age:
        then = time.time() - age
        os.utime(path, (then, then))


class ReadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.file = Path(self.tmp.name) / "threads.json"

    def test_a_live_table_is_read(self):
        write(self.file, [row(), row("thr_2", "running")])
        self.assertEqual([r["threadId"] for r in t3_feed.read(self.file)], ["thr_1", "thr_2"])

    def test_not_trusted(self):
        self.assertIsNone(t3_feed.read(self.file))                       # no file
        write(self.file, [row()], age=t3_feed.STALE_SECONDS + 5)
        self.assertIsNone(t3_feed.read(self.file))                       # the watcher stopped touching it
        write(self.file, [row()], age=t3_feed.STALE_SECONDS - 30)
        self.assertIsNotNone(t3_feed.read(self.file))
        write(self.file, [row()], synced=False)
        self.assertIsNone(t3_feed.read(self.file))                       # its stream dropped
        write(self.file, [row()], version=2)
        self.assertIsNone(t3_feed.read(self.file))                       # a layout this code does not know
        write(self.file, [{"status": "running"}])
        self.assertIsNone(t3_feed.read(self.file))                       # a row without an id
        self.file.write_text('{"version": 1, "synced": true, "thre', encoding="utf-8")
        self.assertIsNone(t3_feed.read(self.file))                       # half a file


class AllThreadsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.file = Path(self.tmp.name) / "threads.json"
        self.db = Path(self.tmp.name) / "state.sqlite"
        db = sqlite3.connect(self.db)
        db.execute("CREATE TABLE projection_projects (project_id, title, workspace_root, deleted_at, archived_at, updated_at)")
        db.executemany("INSERT INTO projection_projects VALUES (?,?,?,?,?,?)", [
            ("p1", "Auth", "C:/x/auth", None, None, "1"), ("p2", "Old", "C:/x/old", None, "2026-01-01", "1")])
        db.commit()
        db.close()
        self.calls = []

        async def cli(*args, **kwargs):
            self.calls.append(args)
            if args[:2] == ("thread", "show"):
                return json.dumps({"thread": {"threadId": args[2], "link": LINK.replace("{id}", quote(args[2], safe=""))}, "messages": []})
            if args[:2] == ("thread", "list"):
                return json.dumps([{"threadId": "cli_1", "status": "completed", "link": LINK.replace("{id}", "cli_1"),
                                    "latestRunId": "r1", "parentThreadId": None}])
            raise AssertionError(args)
        for target, name, value in (
                (t3_feed, "FEED_FILE", self.file), (t3, "STATE_DB", self.db), (t3, "_t3", cli), (t3, "USE_FEED", True),
                (t3, "_feed", {"link": None, "used": 0, "cli": 0, "source": ""}),
                (t3, "_listed", {"seq": None, "all_at": 0.0, "answers": {}, "active_at": {}}),
                (t3, "_events_since", lambda seq, db_path=None: (1, None))):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    async def test_live_table_answers_without_the_cli(self):
        write(self.file, [row(), row("thr_2", "running", pending=1), row("thr_3", project="p2"), row("thr_4", project="gone")])
        threads, problems = await t3.all_threads()
        self.assertEqual(problems, [])
        self.assertEqual([t["threadId"] for t in threads], ["thr_1", "thr_2"])   # archived and unknown projects left out
        first = threads[0]
        self.assertEqual((first["project"], first["link"], first["parentThreadId"], first["fed"]),
                         ("Auth", LINK.replace("{id}", "thr_1"), None, True))
        self.assertEqual(threads[1]["pendingRequestCount"], 1)
        self.assertEqual([c[:2] for c in self.calls], [("thread", "show")])      # once, to learn the link's form
        for _ in range(5):
            await t3.all_threads()
        self.assertEqual(len(self.calls), 1)                                       # and never again

    async def test_an_id_is_encoded_in_its_link_as_the_cli_does(self):
        write(self.file, [row("mcp:9"), row("thr_2")])   # the link's form is learned from the first row, an id with a colon
        threads, _ = await t3.all_threads()
        self.assertEqual([t["link"] for t in threads], [LINK.replace("{id}", "mcp%3A9"), LINK.replace("{id}", "thr_2")])

    async def test_link_is_taken_from_an_earlier_cli_listing(self):
        t3._listed["answers"]["C:/x/auth"] = json.dumps([{"threadId": "old", "link": LINK.replace("{id}", "old")}])
        write(self.file, [row()])
        threads, _ = await t3.all_threads()
        self.assertEqual(threads[0]["link"], LINK.replace("{id}", "thr_1"))
        self.assertEqual(self.calls, [])

    async def test_cli_is_asked_when_the_table_is_not_live(self):
        for prepare in (lambda: None, lambda: write(self.file, [row()], age=600), lambda: write(self.file, [row()], synced=False)):
            prepare()
            self.calls.clear()
            t3._listed.update(seq=None, answers={})
            threads, _ = await t3.all_threads()
            self.assertEqual([t["threadId"] for t in threads], ["cli_1"])
            self.assertNotIn("fed", threads[0])
            self.assertEqual([c[:2] for c in self.calls], [("thread", "list")])    # p1 only: p2 is archived
        write(self.file, [row()])                                                  # and back when it is live again
        self.assertTrue((await t3.all_threads())[0][0]["fed"])

    async def test_switched_off(self):
        write(self.file, [row()])
        with mock.patch.object(t3, "USE_FEED", False):
            self.assertEqual((await t3.all_threads())[0][0]["threadId"], "cli_1")

    async def test_cli_is_asked_when_the_link_cannot_be_learned(self):
        async def broken(*args, **kwargs):
            self.calls.append(args)
            if args[:2] == ("thread", "show"):
                raise RuntimeError("t3 closed")
            return "[]"
        write(self.file, [row()])
        with mock.patch.object(t3, "_t3", broken), mock.patch("builtins.print"):
            self.assertEqual(await t3.all_threads(), ([], []))
        self.assertEqual([c[:2] for c in self.calls], [("thread", "show"), ("thread", "list")])


class WatcherTests(unittest.IsolatedAsyncioTestCase):
    """The same story told through the CLI's rows and through the pushed table's rows gives the same news."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        patcher = mock.patch.object(t3, "STARTED_FILE", Path(self.tmp.name) / "nova-threads.json")
        patcher.start()
        self.addCleanup(patcher.stop)
        from plugins import agent_watch
        self.watch = agent_watch

    async def story(self, fed: bool):
        data = Path(self.tmp.name) / ("fed" if fed else "cli")
        data.mkdir()
        ctx = SimpleNamespace(cfg={"discord_followups": "all"}, data_dir=data)
        pending = {"a": 0}
        shown = []

        def thread(tid, status, run):
            base = {"threadId": tid, "title": f"Job {tid}", "project": "Auth", "status": status, "latestRunId": run,
                    "link": LINK.replace("{id}", tid), "createdAt": "2026-12-01T00:00:00.000Z", "parentThreadId": None}
            return {**base, "fed": True, "pendingRequestCount": 1 if pending.get(tid) else 0} if fed else base
        listing = []

        async def all_threads():
            return [dict(t) for t in listing], []

        async def detail(tid, messages=2):
            shown.append((tid, messages))
            return {"thread": {"threadId": tid, "title": f"Job {tid}", "status": "completed", "pendingRequestCount": pending.get(tid, 0)},
                    "messages": [{"role": "assistant", "text": f"Report of {tid}."}], "error": None}
        kinds = []
        with mock.patch.object(t3, "all_threads", all_threads), mock.patch.object(t3, "thread_detail", detail):
            steps = [
                lambda: listing.extend([thread("a", "running", "r1"), thread("b", "running", "r1"), thread("c", "completed", "r1")]),
                lambda: None,                                              # nothing changed
                lambda: pending.update(a=1),                               # a asks the user something
                lambda: None,                                              # still asking: said once
                lambda: pending.update(a=0),
                lambda: listing.__setitem__(1, thread("b", "failed", "r1")),
                lambda: listing.__setitem__(0, thread("a", "completed", "r1")),
                lambda: listing.__setitem__(2, thread("c", "completed", "r2")),   # c ran a whole turn between two looks
            ]
            for step in steps:
                step()
                for i, t in enumerate(listing):                            # rows are made anew each look, as both sources do
                    listing[i] = thread(t["threadId"], t["status"], t["latestRunId"])
                made = await self.watch.sweep(ctx)
                kinds.append([(e["kind"], e["thread"], e["summary"]) for e in made])
        texts = [m["text"] for m in discord_outbox.waiting(data)]
        return kinds, texts, shown

    async def test_same_news_from_either_source(self):
        cli_kinds, cli_texts, cli_shown = await self.story(fed=False)
        fed_kinds, fed_texts, fed_shown = await self.story(fed=True)
        self.assertEqual(cli_kinds, [[], [], [("waiting", "a", "")], [], [], [("failed", "b", "Report of b.")],
                                     [("finished", "a", "Report of a.")], [("finished", "c", "Report of c.")]])
        self.assertEqual(fed_kinds, cli_kinds)
        strip = lambda texts: [t.replace("took 0s", "").replace("took 1s", "") for t in texts]
        self.assertEqual(strip(fed_texts), strip(cli_texts))
        self.assertEqual(len(fed_texts), 4)
        # The CLI path reads every working thread on every look to count its questions; the pushed
        # table says so itself, and a thread is only read when it has news.
        count_reads = lambda shown: sum(1 for _, messages in shown if messages == 0)
        self.assertGreater(count_reads(cli_shown), 8)
        self.assertEqual(count_reads(fed_shown), 0)
        self.assertEqual(len(fed_shown), len(cli_shown) - count_reads(cli_shown))

    async def test_a_question_announced_from_the_cli_is_not_said_again_from_the_table(self):
        ctx = SimpleNamespace(cfg={}, data_dir=Path(self.tmp.name))
        base = {"threadId": "a", "title": "Job", "project": "Auth", "status": "running", "latestRunId": "r1", "link": ""}
        listing = [dict(base)]

        async def all_threads():
            return [dict(t) for t in listing], []
        two = {"thread": {"pendingRequestCount": 2}, "messages": []}
        with mock.patch.object(t3, "all_threads", all_threads), mock.patch.object(t3, "thread_detail", mock.AsyncMock(return_value=two)):
            await self.watch.sweep(ctx)                                    # first look: takes note only
            self.assertEqual([e["kind"] for e in await self.watch.sweep(ctx)], ["waiting"])
            self.assertEqual(self.watch.load_state(ctx)["seen"]["a"]["asked"], "r1:2")
            listing[0] = {**base, "fed": True, "pendingRequestCount": 1}   # the table takes over: it only knows "waiting"
            self.assertEqual(await self.watch.sweep(ctx), [])
            self.assertEqual(self.watch.load_state(ctx)["seen"]["a"]["asked"], "r1:2")
            listing[0] = dict(base)                                        # and the CLI again
            self.assertEqual(await self.watch.sweep(ctx), [])
            listing[0] = {**base, "fed": True, "pendingRequestCount": 1, "latestRunId": "r2"}   # a new run asks again
            self.assertEqual([e["kind"] for e in await self.watch.sweep(ctx)], ["waiting"])


class SingleCopyTests(unittest.TestCase):
    def test_a_claimed_port_cannot_be_claimed_or_shared(self):
        door = single.claim("127.0.0.1", 0)
        self.addCleanup(door.close)
        port = door.getsockname()[1]
        door.listen(1)
        self.assertFalse(door.get_inheritable())
        with self.assertRaises(OSError):
            single.claim("127.0.0.1", port).close()
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):   # Windows: what uvicorn's own bind does must be refused too
            other = socket.socket()
            self.addCleanup(other.close)
            other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            with self.assertRaises(OSError):
                other.bind(("127.0.0.1", port))

    def test_a_second_copy_exits_with_a_message(self):
        door = single.claim("127.0.0.1", 0)
        self.addCleanup(door.close)
        door.listen(1)
        with tempfile.TemporaryDirectory() as tmp:
            config = Path(tmp) / "config.json"
            config.write_text(json.dumps({"host": "127.0.0.1", "port": door.getsockname()[1]}), encoding="utf-8")
            with mock.patch("sys.stderr") as err, self.assertRaises(SystemExit) as stop:
                single.claim_or_exit(config)
            self.assertEqual(stop.exception.code, single.TAKEN)
            self.assertIn("already in use", "".join(call.args[0] for call in err.write.call_args_list))


if __name__ == "__main__":
    unittest.main()
