"""The T3 Code jobs sheet's data (app/t3_jobs.py)."""
import time
import unittest
from datetime import datetime, UTC
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import t3, t3_jobs, t3_live, toolkit

NOW = 1_800_000_000.0


def iso(seconds_ago):
    return datetime.fromtimestamp(NOW - seconds_ago, UTC).isoformat().replace("+00:00", "Z")


def thread(tid, status, ago=60, **more):
    return {"threadId": tid, "title": f"job {tid}", "status": status, "project": "nova", "model": "m-1",
            "updatedAt": iso(ago), "createdAt": iso(ago + 600), "link": f"https://app.t3.codes/threads/e/{tid}", **more}


class SortTests(unittest.TestCase):
    def test_groups_window_and_order(self):
        threads = [
            thread("run", "running"), thread("ask", "running", ago=90000), thread("new", "completed", ago=30),
            thread("old", "completed", ago=90000), thread("bad", "rolled_back", ago=600), thread("stop", "interrupted", ago=300),
            thread("idle", "idle"), thread("late", "completed", ago=3600, project="other", link="javascript:alert(1)"),
        ]
        out = t3_jobs.sort_jobs(threads, {"ask"}, {"m-1": "Model One"}, hours=24, now=NOW)
        ids = {state: [card["id"] for card in cards] for state, cards in out["groups"].items()}
        # A working thread is shown however long it has been at it; finished ones only inside the window.
        self.assertEqual(ids, {"needs": ["ask"], "working": ["run"], "failed": ["stop", "bad"], "done": ["new", "late"]})
        self.assertEqual(out["counts"], {"needs": 1, "working": 1, "failed": 2, "done": 2})
        self.assertEqual(out["projects"], ["nova", "other"])
        bad = out["groups"]["failed"][1]
        self.assertEqual((bad["status"], bad["model"], bad["state"]), ("rolled back", "Model One", "failed"))
        self.assertEqual(out["groups"]["done"][1]["link"], "")   # only https links reach the page
        self.assertEqual(t3_jobs.sort_jobs(threads, (), {}, hours=48, now=NOW)["counts"]["done"], 3)

    def test_long_lists_are_capped_but_counted(self):
        threads = [thread(f"t{i}", "completed", ago=i) for i in range(t3_jobs.MAX_SHOWN["done"] + 7)]
        out = t3_jobs.sort_jobs(threads, now=NOW)
        self.assertEqual(len(out["groups"]["done"]), t3_jobs.MAX_SHOWN["done"])
        self.assertEqual(out["counts"]["done"], t3_jobs.MAX_SHOWN["done"] + 7)
        self.assertEqual(out["groups"]["done"][0]["id"], "t0")

    def test_one_job_keeps_the_last_request_and_answer(self):
        out = t3_jobs.one_job({
            "thread": {"threadId": "a", "title": "x", "status": "rolled_back", "pendingRequestCount": 2, "branch": "main", "runCount": 3},
            "messages": [{"role": "user", "text": "first"}, {"role": "assistant", "text": "working"},
                         {"role": "user", "text": "second"}, {"role": "assistant", "text": "  "},
                         {"role": "assistant", "text": "z" * (t3_jobs.MESSAGE_CHARS + 50)}],
            "error": {"message": "boom"},
        })
        self.assertEqual((out["asked"], out["pending"], out["branch"], out["runs"], out["error"], out["status"]),
                         ("second", 2, "main", 3, "boom", "rolled back"))
        self.assertTrue(out["said"].startswith("zzz") and out["said"].endswith("T3 Code)"))
        self.assertLess(len(out["said"]), t3_jobs.MESSAGE_CHARS + 60)
        empty = t3_jobs.one_job({"thread": {"threadId": "a"}, "messages": [], "error": None})
        self.assertEqual((empty["asked"], empty["said"], empty["error"], empty["pending"]), ("", "", "", 0))


class ListingTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        t3_jobs._own.update(threads=[], problems=[], at=0.0)
        self.registry = patch.dict(toolkit.registry, clear=True)
        self.registry.start()
        self.addCleanup(self.registry.stop)

    def watcher(self, at, threads):
        latest = {"threads": threads, "problems": [], "at": at}
        handler = eval("lambda args, ctx: None", {"_latest": latest})
        toolkit.registry["coding_agents"] = SimpleNamespace(handler=handler)
        return latest

    async def test_the_watchers_fresh_sweep_is_reused(self):
        self.watcher(time.time() - 10, [thread("w", "running")])
        with patch.object(t3, "all_threads", AsyncMock()) as listed:
            threads, _, _ = await t3_jobs.listing()
            self.assertEqual(threads[0]["threadId"], "w")
            listed.assert_not_awaited()

    async def test_a_stale_sweep_or_a_fresh_look_lists_again_once(self):
        self.watcher(time.time() - 600, [thread("w", "running")])
        with patch.object(t3, "all_threads", AsyncMock(return_value=([thread("mine", "running")], ["p: no"]))) as listed:
            threads, problems, at = await t3_jobs.listing()
            self.assertEqual((threads[0]["threadId"], problems), ("mine", ["p: no"]))
            await t3_jobs.listing()
            await t3_jobs.listing(fresh=True)        # listed a moment ago: not again
            self.assertEqual(listed.await_count, 1)
            t3_jobs._own["at"] = time.time() - 20
            await t3_jobs.listing()                  # young enough for a plain look
            self.assertEqual(listed.await_count, 1)
            await t3_jobs.listing(fresh=True)
            self.assertEqual(listed.await_count, 2)

    async def test_without_the_watcher_it_lists_by_itself(self):
        with patch.object(t3, "all_threads", AsyncMock(return_value=([], []))) as listed:
            await t3_jobs.listing()
            listed.assert_awaited_once()


class RouteTests(unittest.TestCase):
    def setUp(self):
        t3_jobs._own.update(threads=[thread("a", "running"), thread("b", "completed")], problems=["x: closed"], at=time.time())
        t3_jobs._names.update(by_slug={"m-1": "Model One"}, at=time.time())
        app = FastAPI()
        app.include_router(t3_jobs.make_router())
        self.client = TestClient(app)
        for target in (patch.dict(toolkit.registry, clear=True), patch.object(t3_jobs, "_asked", return_value={"a"})):
            target.start()
            self.addCleanup(target.stop)

    def test_list(self):
        body = self.client.get("/api/t3/jobs?hours=999999").json()
        self.assertEqual(body["hours"], t3_jobs.MAX_HOURS)
        self.assertEqual((body["counts"]["needs"], body["counts"]["working"]), (1, 0))
        self.assertEqual(body["groups"]["needs"][0]["model"], "Model One")
        self.assertEqual(body["problems"], ["x: closed"])
        self.assertEqual(self.client.get("/api/t3/jobs?hours=nan").json()["hours"], t3_jobs.DEFAULT_HOURS)

    def test_list_when_t3_code_cannot_be_read(self):
        t3_jobs._own["at"] = 0.0
        with patch.object(t3, "all_threads", AsyncMock(side_effect=RuntimeError("T3 Code's command-line tool was not found."))):
            answer = self.client.get("/api/t3/jobs")
        self.assertEqual(answer.status_code, 502)
        self.assertIn("command-line tool", answer.json()["error"])

    def test_one_thread(self):
        detail = {"thread": {"threadId": "a", "title": "t", "status": "running"}, "messages": [{"role": "user", "text": "do it"}]}
        with patch.object(t3, "thread_detail", AsyncMock(return_value=detail)) as shown:
            self.assertEqual(self.client.get("/api/t3/jobs/a").json()["asked"], "do it")
            shown.assert_awaited_once_with("a", messages=t3_jobs.MESSAGES)
            # Nothing that the CLI could take for an option gets as far as the CLI.
            self.assertEqual(self.client.get("/api/t3/jobs/--help").status_code, 404)
            self.assertEqual(shown.await_count, 1)
        with patch.object(t3, "thread_detail", AsyncMock(side_effect=RuntimeError("no such thread"))):
            self.assertEqual(self.client.get("/api/t3/jobs/gone").status_code, 502)

    def test_a_waiting_thread_carries_what_it_asks(self):
        detail = {"thread": {"threadId": "a", "title": "t", "status": "running", "pendingRequestCount": 1}, "messages": []}
        asks = {"thread": "a", "ref": "abc123", "kind": "approval", "request_kind": "command", "prompt": "npm test",
                "reason": "", "options": [], "questions": [], "user_only": False, "request_id": "secret-internal-id"}
        with patch.object(t3, "thread_detail", AsyncMock(return_value=detail)), \
                patch.object(t3_live, "waiting_for", AsyncMock(return_value=asks)):
            body = self.client.get("/api/t3/jobs/a").json()
        self.assertEqual((body["request"]["ref"], body["request"]["prompt"]), ("abc123", "npm test"))
        self.assertNotIn("request_id", body["request"])
        with patch.object(t3, "thread_detail", AsyncMock(return_value=detail)), \
                patch.object(t3_live, "waiting_for", AsyncMock(side_effect=OSError("socket closed"))):
            body = self.client.get("/api/t3/jobs/a").json()
        self.assertNotIn("request", body)
        self.assertIn("socket closed", body["request_error"])

    def test_actions(self):
        with patch.object(t3_live, "respond", AsyncMock(return_value="Approved.")) as respond:
            answer = self.client.post("/api/t3/jobs/a/respond", json={"decision": "approve", "ref": "abc123"})
            self.assertEqual(answer.json(), {"ok": True, "message": "Approved."})
            respond.assert_awaited_once_with("a", decision="approve", answer=None, ref="abc123", feedback="")
        with patch.object(t3_live, "respond", AsyncMock(side_effect=t3_live.Refused("moved on"))):
            answer = self.client.post("/api/t3/jobs/a/respond", json={"decision": "approve"})
            self.assertEqual((answer.status_code, answer.json()["error"]), (409, "moved on"))
        with patch.object(t3, "send_to_thread", AsyncMock(return_value="Sent.")) as send:
            self.assertEqual(self.client.post("/api/t3/jobs/a/send", json={"message": " "}).status_code, 400)
            self.assertTrue(self.client.post("/api/t3/jobs/a/send", json={"message": "add tests"}).json()["ok"])
            send.assert_awaited_once_with("a", "add tests")
        with patch.object(t3_live, "stop", AsyncMock(return_value="Stopped.")):
            self.assertEqual(self.client.post("/api/t3/jobs/a/stop").json()["message"], "Stopped.")
        with patch.object(t3, "send_to_thread", AsyncMock(side_effect=ValueError("'--x' is not a T3 Code thread id."))):
            self.assertEqual(self.client.post("/api/t3/jobs/--x/send", json={"message": "hi"}).status_code, 409)

    def test_new_job(self):
        ctx = SimpleNamespace(cfg={"t3_provider": "claude"}, data_dir=None)
        with patch.object(toolkit, "ctx", ctx, create=True), \
                patch.object(t3, "start_thread", AsyncMock(return_value="Started a thread.")) as start:
            self.assertEqual(self.client.post("/api/t3/jobs/new", json={"project": "Flights"}).status_code, 400)
            body = self.client.post("/api/t3/jobs/new", json={"project": "Flights", "message": "fix the stays tab"}).json()
        self.assertEqual(body["message"], "Started a thread.")
        start.assert_awaited_once_with("Flights", "fix the stays tab", ctx.cfg, "")
        with patch.object(t3, "projects", return_value=[{"title": "Flights", "path": "x"}, {"title": "", "path": "y"}]):
            self.assertEqual(self.client.get("/api/t3/projects").json(), {"projects": ["Flights"]})


if __name__ == "__main__":
    unittest.main()
