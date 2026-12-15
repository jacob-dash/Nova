import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from app import discord_outbox, t3
from app.phone_alerts import Alerter, fault_of, in_window, quiet_window, span


def app(ident, status, **more):
    return dict(id=ident, name=ident.title(), status=status, **more)


class Rig:
    def __init__(self, tmp, minute=12 * 60, **settings):
        self.now, self.minute, self.sent = 1_000.0, minute, []
        cfg = {"phone_alerts": {"startup_grace_seconds": 0, "after_seconds": 60, **settings}}
        self.alerter = Alerter(cfg, Path(tmp) / "alerts.json", send=lambda text, kind: self.sent.append((kind, text)),
                               clock=lambda: self.now, local_minute=lambda: self.minute)

    def look(self, apps, seconds=5, times=1):
        for _ in range(times):
            self.now += seconds
            self.alerter.observe(self.now, apps)
            self.alerter.tick()


class AlertTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_down_once_then_back_up_with_duration(self):
        rig = Rig(self.tmp.name)
        rig.look([app("music", "down")], times=11)        # 55 s: not yet
        self.assertEqual(rig.sent, [])
        rig.look([app("music", "down")], times=30)        # past 60 s: exactly one message
        self.assertEqual(len(rig.sent), 1)
        self.assertIn("**Music is down**", rig.sent[0][1])
        rig.look([app("music", "up")])
        self.assertEqual(len(rig.sent), 2)
        self.assertIn("**Music is back up** after", rig.sent[1][1])

    def test_a_blip_shorter_than_the_wait_says_nothing(self):
        rig = Rig(self.tmp.name)
        rig.look([app("music", "down")], times=5)
        rig.look([app("music", "up")], times=3)
        self.assertEqual(rig.sent, [])

    def test_idle_unknown_and_skipped_services_are_quiet(self):
        rig = Rig(self.tmp.name, skip=["streamwall"])
        rig.look([app("hytale", "down", fault="idle"), app("x", "unknown"), app("streamwall", "down")], times=30)
        self.assertEqual(rig.sent, [])

    def test_service_can_opt_out(self):
        rig = Rig(self.tmp.name)
        for _ in range(30):
            rig.now += 5
            rig.alerter.observe(rig.now, [app("zenith", "down")], {"zenith": {"alert": False}})
        self.assertEqual(rig.sent, [])

    def test_degraded_is_unhealthy(self):
        self.assertEqual(fault_of(app("a", "degraded")), "unhealthy")
        self.assertEqual(fault_of(app("a", "down")), "down")
        self.assertIsNone(fault_of(app("a", "down", fault="recovering")))

    def test_many_down_at_once_is_one_outage_message(self):
        rig = Rig(self.tmp.name)
        rig.look([app(n, "down") for n in ("music", "manga", "west", "anime")], times=13)
        self.assertEqual(len(rig.sent), 1)
        self.assertIn("4 services down", rig.sent[0][1])

    def test_quiet_hours_hold_news_and_send_a_digest_after(self):
        rig = Rig(self.tmp.name, minute=3 * 60, quiet_hours="00:30-08:00")
        rig.look([app("music", "down")], times=13)
        rig.look([app("music", "up")])
        self.assertEqual(rig.sent, [])
        rig.minute = 8 * 60 + 1
        rig.look([app("music", "up")])
        self.assertEqual(len(rig.sent), 1)
        kind, text = rig.sent[0]
        self.assertEqual(kind, "digest")
        self.assertIn("While quiet hours were on", text)
        self.assertIn("Music", text)

    def test_critical_services_break_through_quiet_hours(self):
        rig = Rig(self.tmp.name, minute=3 * 60, quiet_hours="00:30-08:00")
        rig.look([app("auth", "down")], times=13)
        self.assertEqual(len(rig.sent), 1)
        self.assertIn("Auth", rig.sent[0][1])

    def test_flapping_is_muted_after_the_hourly_limit(self):
        rig = Rig(self.tmp.name, max_per_hour=2, after_seconds=5)
        for _ in range(6):
            rig.look([app("music", "down")], times=2)
            rig.look([app("music", "up")])
        downs = [t for _, t in rig.sent if "is down" in t]
        self.assertEqual(len(downs), 2)
        self.assertTrue(any("keeps going up and down" in t for _, t in rig.sent))

    def test_startup_grace(self):
        rig = Rig(self.tmp.name, startup_grace_seconds=600)
        rig.look([app("music", "down")], times=60)
        self.assertEqual(rig.sent, [])

    def test_recovery_message_survives_a_restart(self):
        rig = Rig(self.tmp.name)
        rig.look([app("music", "down")], times=13)
        again = Rig(self.tmp.name)
        again.now = rig.now
        again.look([app("music", "up")])
        self.assertEqual(len(again.sent), 1)
        self.assertIn("back up", again.sent[0][1])

    def test_repair_events(self):
        rig = Rig(self.tmp.name)
        rig.alerter.repair_event("dispatched", {"id": "r1", "name": "Music", "service": "music"}, "x")
        rig.alerter.repair_event("fixed", {"id": "r1", "name": "Music", "service": "music"}, "x", "Restarted the task.")
        self.assertIn("repair agent was sent", rig.sent[0][1])
        self.assertIn("**Repaired: Music**", rig.sent[1][1])
        self.assertIn("> Restarted the task.", rig.sent[1][1])

    def test_switched_off(self):
        rig = Rig(self.tmp.name, enabled=False)
        rig.look([app("music", "down")], times=30)
        rig.alerter.repair_event("fixed", {"id": "r1", "name": "Music"}, "x")
        self.assertEqual(rig.sent, [])

    def test_heartbeat_only_https_and_spaced(self):
        rig = Rig(self.tmp.name, heartbeat_url="http://example.invalid/x")
        self.assertIsNone(rig.alerter.heartbeat_due(rig.now))
        rig = Rig(self.tmp.name, heartbeat_url="https://hc-ping.com/abc", heartbeat_seconds=60)
        self.assertEqual(rig.alerter.heartbeat_due(rig.now), "https://hc-ping.com/abc")
        self.assertIsNone(rig.alerter.heartbeat_due(rig.now + 30))
        self.assertIsNotNone(rig.alerter.heartbeat_due(rig.now + 61))

    def test_helpers(self):
        self.assertEqual(quiet_window("23:00-07:30"), (23 * 60, 7 * 60 + 30))
        self.assertIsNone(quiet_window("nope"))
        self.assertTrue(in_window((23 * 60, 7 * 60), 2 * 60))
        self.assertFalse(in_window((23 * 60, 7 * 60), 12 * 60))
        self.assertEqual(span(45), "45s")
        self.assertEqual(span(600), "10m")
        self.assertEqual(span(3 * 3600 + 600), "3h 10m")


class OutboxTests(unittest.TestCase):
    def test_messages_queue_in_order_and_clip(self):
        with tempfile.TemporaryDirectory() as tmp:
            for i in range(5):
                discord_outbox.post(f"m{i}", data_dir=tmp)
            discord_outbox.post("x" * 10_000, data_dir=tmp)
            self.assertIsNone(discord_outbox.post("   ", data_dir=tmp))
            got = discord_outbox.waiting(tmp)
            self.assertEqual([m["text"] for m in got[:5]], [f"m{i}" for i in range(5)])
            self.assertLessEqual(len(got[5]["text"]), discord_outbox.MAX_CHARS)
            self.assertFalse(list(discord_outbox.folder(tmp).glob("*.tmp")))


class FollowUpTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ledger = Path(self.tmp.name) / "nova-threads.json"
        patcher = mock.patch.object(t3, "STARTED_FILE", self.ledger)
        patcher.start()
        self.addCleanup(patcher.stop)
        from plugins import agent_watch
        self.watch = agent_watch
        self.ctx = SimpleNamespace(cfg={}, data_dir=Path(self.tmp.name))

    def thread(self, **more):
        return {"threadId": "thr_1", "title": "Fix the login page", "project": "auth-spherein-space",
                "status": "completed", "link": "https://t3.example/thread/thr_1", **more}

    def detail(self, said="All done. Tests pass.", status="completed", error=None):
        return {"thread": {"threadId": "thr_1", "title": "Fix the login page", "status": status, "pendingRequestCount": 0},
                "messages": [{"role": "user", "text": "fix it"}, {"role": "assistant", "text": said}], "error": error}

    def test_remember_keeps_request_and_turn_time(self):
        t3.remember("thr_1", project="p", title="T", request="do  the\nthing")
        note = t3.remembered()["thr_1"]
        self.assertEqual(note["request"], "do the thing")
        self.assertIn("sent", note)
        t3.remember("thr_1", request="and more")
        self.assertEqual(t3.remembered()["thr_1"]["project"], "p")
        self.assertEqual(t3.remembered()["thr_1"]["request"], "and more")

    def test_finished_text_is_a_clear_report(self):
        text = self.watch.followup_text("finished", self.thread(), {"request": "fix login", "sent": 1000, "project": "x"},
                                        {"said": "Fixed the cookie path.\nAdded a test.", "pending": 0}, now=1000 + 720)
        # Short and plain (app/t3_digest.py): the report itself only on "full report".
        self.assertTrue(text.startswith("Finished after 12m: auth-spherein-space / Fix the login page\n"))
        self.assertNotIn("·", text)
        self.assertIn("Changed: Fixed the cookie path. Added a test.", text)
        self.assertIn("Needs you: nothing flagged.", text)
        self.assertNotIn("Asked:", text)
        self.assertNotIn("https://", text)
        self.assertIn("(thread thr_1)", text)

    def test_failed_and_waiting_texts(self):
        failed = self.watch.followup_text("failed", self.thread(status="failed"), {}, {"error": "boom", "said": ""})
        self.assertTrue(failed.startswith("Failed: auth-spherein-space / Fix the login page"))
        self.assertIn("Error: boom", failed)
        waiting = self.watch.followup_text("waiting", self.thread(status="running"), {}, {})
        self.assertIn("**Needs you:**", waiting)
        self.assertIn("approve something", waiting)

    async def test_only_novas_threads_get_a_follow_up(self):
        with mock.patch.object(t3, "thread_detail", mock.AsyncMock(return_value=self.detail())):
            self.assertFalse(await self.watch.follow_up(self.ctx, "finished", self.thread()))
            t3.remember("thr_1", project="auth", request="fix login")
            self.assertTrue(await self.watch.follow_up(self.ctx, "finished", self.thread()))
            self.ctx.cfg["discord_followups"] = False
            self.assertFalse(await self.watch.follow_up(self.ctx, "finished", self.thread()))
        posted = discord_outbox.waiting(self.tmp.name)
        self.assertEqual(len(posted), 1)
        self.assertIn("All done. Tests pass.", posted[0]["text"])
        self.assertEqual(posted[0]["kind"], "agent-finished")

    async def test_all_mode_and_repair_jobs(self):
        self.ctx.cfg["discord_followups"] = "all"
        with mock.patch.object(t3, "thread_detail", mock.AsyncMock(side_effect=RuntimeError("t3 closed"))):
            self.assertTrue(await self.watch.follow_up(self.ctx, "finished", self.thread()))
            from app.repair import TITLE
            self.assertFalse(await self.watch.follow_up(self.ctx, "finished", self.thread(title=TITLE + "music down")))
        self.assertIn("left no report", discord_outbox.waiting(self.tmp.name)[0]["text"])

    async def test_sweep_posts_when_a_novas_thread_finishes(self):
        t3.remember("thr_1", project="auth", request="fix login")
        listing = [self.thread(status="running", latestRunId="r1")]

        async def all_threads():
            return [dict(t) for t in listing], []
        with mock.patch.object(t3, "all_threads", all_threads), \
                mock.patch.object(t3, "thread_detail", mock.AsyncMock(return_value=self.detail())):
            await self.watch.sweep(self.ctx)          # first look: takes note only
            await self.watch.sweep(self.ctx)          # still running
            listing[0]["status"] = "completed"
            await self.watch.sweep(self.ctx)
        posted = discord_outbox.waiting(self.tmp.name)
        self.assertEqual(len(posted), 1)
        self.assertIn("Finished: auth-spherein-space / Fix the login page", posted[0]["text"])
        state = json.loads((Path(self.tmp.name) / "agent_watch.json").read_text(encoding="utf-8"))
        self.assertEqual(state["events"][-1]["kind"], "finished")

    def request(self, **more):
        return {"thread": "thr_1", "title": "Fix the login page", "project": "auth", "ref": "a1b2c3", "kind": "approval",
                "request_kind": "command", "prompt": "npm test", "reason": "", "user_only": False, "questions": [],
                "options": [{"decision": "accept", "label": "Yes"}, {"decision": "decline", "label": "No"}], **more}

    def test_needs_you_text_says_what_and_how_to_answer(self):
        text = self.watch.followup_text("waiting", self.thread(status="running"), {"request": "fix login"}, {},
                                        request=self.request())
        self.assertTrue(text.startswith("**Needs you:** Fix the login page"))
        self.assertIn("> \"Fix the login page\" in auth wants to run a command: npm test", text)
        self.assertIn("Reply **approve**, **decline**", text)
        self.assertIn("ref `a1b2c3`", text)
        self.assertIn("thread `thr_1`", text)
        question = self.watch.followup_text("waiting", self.thread(status="running"), {}, {}, request=self.request(
            kind="question", request_kind="user_input", options=[],
            questions=[{"id": "q1", "header": "DB", "question": "Which database?", "options": ["SQLite"], "multi": False}]))
        self.assertIn("Which database? (choices: 1. SQLite)", question)
        self.assertIn("Reply to this message with your answer", question)

    async def test_needs_you_for_any_thread_when_away(self):
        from app import presence
        with mock.patch.object(t3, "thread_detail", mock.AsyncMock(return_value=self.detail(status="running"))):
            with mock.patch.object(presence, "away", return_value=False):
                self.assertFalse(await self.watch.follow_up(self.ctx, "waiting", self.thread(), self.request()))
            with mock.patch.object(presence, "away", return_value=True):
                self.assertFalse(await self.watch.follow_up(self.ctx, "finished", self.thread()))   # only "Needs you"
                self.assertTrue(await self.watch.follow_up(self.ctx, "waiting", self.thread(), self.request()))
                self.ctx.cfg["discord_needs_you"] = False
                self.assertFalse(await self.watch.follow_up(self.ctx, "waiting", self.thread(), self.request()))
            self.ctx.cfg["discord_needs_you"] = "always"
            self.ctx.cfg["discord_followups"] = False
            with mock.patch.object(presence, "away", return_value=False):
                self.assertTrue(await self.watch.follow_up(self.ctx, "waiting", self.thread(), self.request()))
        posted = discord_outbox.waiting(self.tmp.name)
        self.assertEqual([p["kind"] for p in posted], ["agent-waiting", "agent-waiting"])

    async def test_sweep_reads_what_a_waiting_thread_wants(self):
        from app import t3_live
        listing = [self.thread(status="running", latestRunId="r1", pendingRequestCount=0)]

        async def all_threads():
            return [dict(t) for t in listing], []
        t3.remember("thr_1", project="auth", request="fix login")
        with mock.patch.object(t3, "all_threads", all_threads), \
                mock.patch.object(t3, "thread_detail", mock.AsyncMock(return_value=self.detail(status="running"))), \
                mock.patch.object(t3_live, "waiting_for", mock.AsyncMock(return_value=self.request())):
            await self.watch.sweep(self.ctx)
            listing[0]["pendingRequestCount"] = 1
            await self.watch.sweep(self.ctx)
        state = json.loads((Path(self.tmp.name) / "agent_watch.json").read_text(encoding="utf-8"))
        event = state["events"][-1]
        self.assertEqual((event["kind"], event["request"]["ref"]), ("waiting", "a1b2c3"))
        spoken = self.watch._describe(event)
        self.assertIn("npm test", spoken)
        self.assertIn("ref a1b2c3", spoken)
        self.assertIn("ref `a1b2c3`", discord_outbox.waiting(self.tmp.name)[-1]["text"])


if __name__ == "__main__":
    asyncio.run(unittest.main())
