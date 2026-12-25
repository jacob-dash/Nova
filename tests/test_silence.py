"""Silence means everything is fine: made-up timelines go through the alerter, the reminder clock and the
scheduled-job runner, and every outage, reminder and failed job must reach the owner exactly once.

Written 2026-12-24 from an audit: a service that got worse was never reported, an outage that began in a
flap mute was never reported, a reminder was dropped when the model call behind it failed or held for ever
while she ran in the background session, and a job that failed before its first word said nothing.
No network, no live data; the turns are Nova's own (server.Session) with the model call replaced."""
import asyncio
import json
import tempfile
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from plugins import reminders, schedules as runner   # before the server, which then leaves these two loaded once
from app import discord_outbox, presence, schedules, server
from app.llm import LLMError
from app.phone_alerts import Alerter


# ------------------------------------------------------------------ alerter ----
class Timeline:
    """Plays "service: up/down/degraded for N minutes" through the alerter, a look every 15 s."""

    def __init__(self, tmp, **settings):
        self.now, self.minute, self.sent, self.refuse = 1_000_000.0, 12 * 60, [], False
        self.path, self.settings = Path(tmp) / "alerts.json", settings
        self.start()

    def start(self):
        cfg = {"phone_alerts": {"startup_grace_seconds": 0, "after_seconds": 60, **self.settings}}
        self.alerter = Alerter(cfg, self.path, send=self.send, clock=lambda: self.now, local_minute=lambda: self.minute)

    def send(self, text, kind):
        if self.refuse:
            return False
        self.sent.append(text)

    def play(self, minutes, **states):
        for _ in range(max(1, round(minutes * 4))):
            self.now += 15
            self.alerter.observe(self.now, [dict(id=i, name=i.title(), status=s) for i, s in states.items()])
            self.alerter.tick()

    def said(self, *words):
        return [line for text in self.sent for line in text.splitlines() if all(w in line for w in words)]


class OutageTimelines(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name

    def test_unhealthy_then_down_is_told_again(self):
        t = Timeline(self.tmp)
        t.play(5, music="degraded")
        t.play(20, music="down")
        t.play(1, music="up")
        self.assertEqual(len(t.said("Music is unhealthy")), 1)
        self.assertEqual(len(t.said("Music is now down")), 1)
        self.assertEqual(len(t.said("Music is back up")), 1)
        self.assertEqual(len(t.sent), 3)

    def test_getting_worse_for_a_moment_or_back_and_forth_is_not_news(self):
        t = Timeline(self.tmp)
        t.play(5, music="degraded")
        t.play(0.5, music="down")
        t.play(5, music="degraded")
        self.assertEqual(len(t.sent), 1)
        for _ in range(5):
            t.play(3, music="down")
            t.play(3, music="degraded")
        self.assertEqual(len(t.sent), 2)     # unhealthy, now down; the swings after that are the same outage

    def test_getting_worse_is_told_after_a_restart_too(self):
        t = Timeline(self.tmp)
        t.play(5, music="degraded")
        t.start()
        t.play(5, music="down")
        self.assertEqual(len(t.said("Music is now down")), 1)
        t.start()
        t.play(5, music="down")
        self.assertEqual(len(t.said("down")), 1)

    def flap(self, t, name="music", times=6):
        for _ in range(times):
            t.play(1.5, **{name: "down"})
            t.play(1, **{name: "up"})

    def test_an_outage_that_begins_in_a_flap_mute_is_told_when_the_mute_ends(self):
        t = Timeline(self.tmp)
        self.flap(t)
        self.assertEqual(len(t.said("keeps going up and down")), 1)
        before = len(t.sent)
        t.play(30, music="down")
        self.assertEqual(len(t.sent), before)          # muted, as promised
        t.play(60, music="down")
        self.assertEqual(len(t.sent), before + 1)
        self.assertIn("Music is down", t.sent[-1])
        t.play(600, music="down")
        t.play(1, music="up")
        self.assertEqual(len(t.sent), before + 2)
        self.assertIn("Music is back up", t.sent[-1])

    def test_a_flap_that_settles_during_the_mute_ends_with_one_all_clear(self):
        t = Timeline(self.tmp)
        self.flap(t)
        before = len(t.sent)
        t.play(180, music="up")
        self.assertEqual(len(t.sent), before + 1)
        self.assertIn("Music", t.sent[-1])
        self.assertIn("up", t.sent[-1])

    def test_a_mute_survives_a_restart(self):
        t = Timeline(self.tmp)
        self.flap(t)
        before = len(t.sent)
        t.start()
        t.play(20, music="down")
        self.assertEqual(len(t.sent), before)
        t.play(60, music="down")
        self.assertEqual(len(t.said("Music is down")), 7)   # six while flapping, one for the outage that stayed

    def test_a_message_that_could_not_be_queued_is_sent_later(self):
        t = Timeline(self.tmp)
        t.refuse = True
        t.play(5, music="down")
        self.assertEqual(t.sent, [])
        t.start()                                       # kept over a restart as well
        t.refuse = False
        t.play(2, music="down")
        self.assertEqual(len(t.said("Music is down")), 1)

    def test_dying_just_before_a_message_is_queued_does_not_lose_it(self):
        class Died(BaseException):
            pass

        def die(text, kind):
            raise Died
        for state, words in (("down", "Music is down"), ("up", "Music is back up")):
            t = Timeline(self.tmp)
            with patch.object(t.alerter, "_send", die), self.assertRaises(Died):
                t.play(5, music=state)
            t.start()
            t.play(5, music=state)
            self.assertEqual(len(t.said(words)), 1, state)

    def test_dying_before_the_quiet_hours_digest_is_queued_does_not_lose_it(self):
        class Died(BaseException):
            pass

        def die(text, kind):
            raise Died
        t = Timeline(self.tmp, quiet_hours="00:30-08:00")
        t.minute = 3 * 60
        t.play(5, music="down")
        t.minute = 9 * 60
        with patch.object(t.alerter, "_send", die), self.assertRaises(Died):
            t.play(1, music="down")
        t.start()
        t.play(1, music="down")
        self.assertEqual(len(t.said("Music is down")), 1)

    def test_every_outage_of_a_long_day_is_told_exactly_once(self):
        """A day of separate outages in three services: one message each way, whatever the order."""
        t, state = Timeline(self.tmp), dict(music="up", manga="up", west="up")
        told = 0
        for hour in range(24):
            name, fault = ("music", "manga", "west")[hour % 3], ("down", "degraded")[hour % 2]
            t.play(20, **{**state, name: fault})
            if hour % 6 == 5:
                t.start()
            t.play(40, **state)
            told += 1
            self.assertEqual(len(t.said("** (for")), told)
            self.assertEqual(len(t.said("is back up")), told)

    def test_quiet_hours_hold_the_worse_state_too(self):
        t = Timeline(self.tmp, quiet_hours="00:30-08:00")
        t.minute = 3 * 60
        t.play(5, music="degraded")
        t.play(5, music="down")
        self.assertEqual(t.sent, [])
        t.minute = 9 * 60
        t.play(1, music="down")
        self.assertEqual((len(t.sent), len(t.said("Music is now down"))), (1, 1))


# ----------------------------------------------------------------- her turns ----
class Turns(unittest.IsolatedAsyncioTestCase):
    """A Nova whose model call is self.model(), with or without a page open; DMs land in self.dms."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.dms, self.shown, self.model, self.here = [], [], self.speaks, True
        stack = ExitStack()
        self.addCleanup(stack.close)
        case = self

        async def respond(session, nudge, tools=True, shared_images=(), delivery=None, user_text=None):
            await case.model(session)

        def post(text, kind="note", data_dir=None):
            case.dms.append(text)
            return Path("queued")

        for target, name, value in (
                (server.Session, "_respond", respond), (server, "memory", MagicMock()), (server, "companion", MagicMock()),
                (server, "summarize_later", MagicMock()), (server, "learn_later", MagicMock()), (server, "sessions", []),
                (server, "ready_cli", MagicMock()), (server, "turn_lock", asyncio.Lock()),
                (server, "quiet_status", lambda *a: {"active": False}),
                (presence, "away", lambda ctx: not case.here), (discord_outbox, "post", post)):
            stack.enter_context(patch.object(target, name, value))
        self.ctx = SimpleNamespace(cfg={}, data_dir=self.dir, last_heard=0.0, say=server.speak_up,
                                   tell=getattr(server, "tell_owner", None))

    def page(self):
        async def send_json(event):
            self.shown.append(event)
        session = server.Session(SimpleNamespace(send_json=send_json))
        server.sessions.append(session)
        return session

    def spoken(self):
        return "".join(e.get("text", "") for e in self.shown if e.get("type") == "delta")

    async def speaks(self, session):
        await session.send(type="delta", text="[happy] Time for tea.")
        await session.send(type="segment_end")

    async def fails(self, session):
        raise LLMError("the model server at http://10.0.0.1:99 said no")


class ReminderTimelines(Turns):
    def add(self, text="Tea", ago=1, **more):
        items = reminders._load(self.ctx)
        items.append(dict(id=len(items) + 1, text=text, due=time.time() - ago, repeat="", created=0, **more))
        reminders._save(self.ctx, items)

    async def clock(self, looks=5, until=lambda: True):
        """Runs the reminder clock until it has looked `looks` more times after until() came true, however long a
        busy PC takes for that. It is stopped between two looks, never in the middle of one."""
        look, enough, seen = reminders.look, asyncio.Event(), 0

        async def counted(ctx, now=None):
            nonlocal seen
            if seen == looks:
                enough.set()
                await asyncio.Event().wait()     # until the clock is cancelled below
            if until():
                seen += 1
            await look(ctx, now)

        with patch.object(reminders, "CHECK_SECONDS", 0.001), patch.object(reminders, "look", counted):
            task = asyncio.create_task(reminders.watch(self.ctx))
            try:
                await asyncio.wait_for(enough.wait(), 120)   # only a clock that has stopped takes this long
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    def left(self):
        return [i["text"] for i in reminders._load(self.ctx)]

    async def test_said_aloud_once_at_the_desk(self):
        self.page()
        self.add()
        await self.clock()
        self.assertEqual(self.spoken().count("Time for tea"), 1)
        self.assertEqual((self.dms, self.left()), ([], []))

    async def test_away_it_goes_to_the_phone_once(self):
        self.page()
        self.here = False
        self.add()
        await self.clock()
        self.assertEqual(len(self.dms), 1)
        self.assertIn("Tea", self.dms[0])
        self.assertEqual((self.spoken(), self.left()), ("", []))

    async def test_a_failed_model_call_does_not_lose_it(self):
        self.page()
        self.model = self.fails
        self.add()
        await self.clock()
        self.assertEqual(len(self.dms), 1)
        self.assertIn("Tea", self.dms[0])
        self.assertEqual(self.left(), [])

    async def test_no_page_or_a_long_busy_turn_sends_it_to_the_phone(self):
        self.add("Just now")
        await self.clock()
        self.assertEqual((self.dms, self.left()), ([], ["Just now"]))   # a moment's wait for a page or a gap
        self.add("Overdue", ago=600)
        await self.clock()
        self.assertEqual(len(self.dms), 1)
        self.assertIn("Overdue", self.dms[0])
        self.assertEqual(self.left(), ["Just now"])

    async def test_a_message_that_could_not_be_queued_keeps_the_reminder(self):
        self.here = False
        self.add()
        with patch.object(discord_outbox, "post", lambda *a, **k: None):
            await self.clock()
        self.assertEqual(self.left(), ["Tea"])

    async def test_a_repeating_one_moves_on_and_a_broken_one_harms_nobody(self):
        self.here = False
        self.add("Stretch", ago=30)
        items = reminders._load(self.ctx)
        items[0]["repeat"] = "daily"
        items.insert(0, {"id": 9, "text": "no time"})
        reminders._save(self.ctx, items)
        await self.clock()
        self.assertEqual(len(self.dms), 1)
        kept = {i["id"]: i for i in reminders._load(self.ctx)}
        self.assertGreater(kept[1]["due"], time.time() + 80000)

    def test_an_unreadable_file_is_not_taken_for_an_empty_one(self):
        self.add("Keep me")
        with patch.object(Path, "read_text", side_effect=PermissionError):
            with self.assertRaises(OSError):
                reminders.set_reminder({"text": "New", "in_minutes": 5}, self.ctx)
        self.assertEqual(self.left(), ["Keep me"])

    async def test_a_list_that_stays_unreadable_is_told_once(self):
        (self.dir / "reminders.json").write_text("[{oops", encoding="utf-8")
        with patch.object(reminders, "BROKEN_AFTER", 0.05):
            await self.clock(until=lambda: self.dms)
        self.assertEqual(len(self.dms), 1)
        self.assertIn("reminders", self.dms[0].lower())

    async def test_one_that_cannot_be_taken_off_the_list_is_not_told_again_and_again(self):
        self.here = False
        self.add()
        with patch.object(reminders, "_save", side_effect=PermissionError):
            await self.clock()
        self.assertEqual(len(self.dms), 1)
        await self.clock()
        self.assertEqual((len(self.dms), self.left()), (1, []))

    async def test_a_day_of_reminders_each_arrive_exactly_once(self):
        self.page()
        want = []
        for n, (here, model) in enumerate([(True, self.speaks), (False, self.speaks), (True, self.fails), (False, self.fails)] * 2):
            self.here, self.model = here, model
            self.add(f"R{n}")
            want.append(f"R{n}")
            await self.clock()
        notices = " ".join(str(e.get("notice")) for e in self.shown if e.get("type") == "unprompted")
        for n, name in enumerate(want):
            by_voice = n % 4 == 0
            self.assertEqual(sum(name in d for d in self.dms), 0 if by_voice else 1, name)
            self.assertEqual(name in notices, n % 4 in (0, 2), name)
        self.assertEqual(self.left(), [])


class BackgroundSession(unittest.TestCase):
    """She runs in Windows' background session since 2026-12-21: input and full-screen state there say nothing."""

    def ctx(self, heard):
        return SimpleNamespace(cfg={}, last_heard=heard)

    def test_the_background_sessions_input_is_not_the_owners(self):
        with patch.object(presence, "background", return_value=True):
            self.assertIsNone(presence.input_idle_seconds())
            self.assertTrue(presence.away(self.ctx(0)))                      # nobody can be seen: the phone it is
            self.assertFalse(presence.away(self.ctx(time.time() - 60)))      # but they have just spoken to her

    def test_the_background_session_is_not_a_full_screen_game(self):
        from app import companion
        store = SimpleNamespace(setting=lambda key, default=None: default)
        shell = MagicMock()

        def state(ref):
            ref._obj.value = 1        # "not present": what the background session always answers
            return 0
        shell.shell32.SHQueryUserNotificationState.side_effect = state
        with patch.object(companion.ctypes, "windll", shell, create=True), patch.object(companion, "active_call_app", return_value=""):
            with patch.object(presence, "background", return_value=True):
                self.assertFalse(companion.quiet_status(store, {})["active"])
            with patch.object(presence, "background", return_value=False):
                self.assertTrue(companion.quiet_status(store, {})["active"])


class JobTimelines(Turns):
    def setUp(self):
        super().setUp()
        self.db = schedules.Schedules(self.dir)
        self.addCleanup(self.db.store.db.close)
        self.enterContext(patch.object(server.schedules, "Schedules", lambda _: self.db))

    def job(self, deliver="auto", title="Morning check"):
        return self.db.add(title, "check things", "every 30m", deliver=deliver)

    async def run_once(self, job):
        claimed = self.db.claim(job["id"])
        self.assertTrue(await server.run_job(claimed))

    async def test_a_job_that_fails_before_a_word_is_told(self):
        job = self.job()
        self.model = self.fails
        await self.run_once(job)
        self.assertEqual(len(self.dms), 1)
        self.assertIn("Morning check", self.dms[0])
        self.assertNotIn("10.0.0.1", self.dms[0])
        self.assertFalse(self.db.get(job["id"])["last"]["ok"])

    async def test_a_job_that_dies_after_its_lead_in_is_not_a_report(self):
        async def half(session):
            await session.send(type="delta", text="On it.")
            await session.send(type="segment_end")
            raise LLMError("gone")
        job = self.job()
        self.model = half
        await self.run_once(job)
        self.assertFalse(self.db.get(job["id"])["last"]["ok"])
        self.assertEqual(len(self.dms), 1)
        self.assertIn("did not finish", self.dms[0])

    async def test_a_job_that_ends_with_nothing_to_say_is_told(self):
        async def nothing(session):
            pass
        self.model = nothing
        await self.run_once(self.job("discord"))
        self.assertEqual(len(self.dms), 1)

    async def test_the_same_failure_again_and_again_is_one_message_until_it_works(self):
        job = self.job("quiet")
        self.model = self.fails
        for _ in range(5):
            await self.run_once(job)
        self.assertEqual(len(self.dms), 1)
        self.model = self.speaks
        await self.run_once(job)
        self.assertEqual(len(self.dms), 1)          # quiet: a good result is only kept
        self.model = self.fails
        await self.run_once(job)
        self.assertEqual(len(self.dms), 2)

    async def test_said_aloud_it_is_not_sent_as_well(self):
        self.page()
        await self.run_once(self.job())
        self.assertEqual((self.dms, self.spoken().count("Time for tea")), ([], 1))

    async def test_the_page_closing_in_the_middle_sends_it_to_the_phone(self):
        page = self.page()
        started = asyncio.Event()

        async def long(session):
            await session.send(type="delta", text="Looking")
            started.set()
            await asyncio.sleep(30)
        self.model = long
        job = self.job()
        running = asyncio.create_task(self.run_once(job))
        await started.wait()
        await page.close()
        await running
        self.assertEqual(len(self.dms), 1)

    async def test_stopping_it_yourself_is_not_reported_back(self):
        page = self.page()
        started = asyncio.Event()

        async def long(session):
            started.set()
            await asyncio.sleep(30)
        self.model = long
        running = asyncio.create_task(self.run_once(self.job()))
        await started.wait()
        await page.cancel()
        await running
        self.assertEqual(self.dms, [])

    async def test_jobs_missed_while_she_was_off_are_told_once(self):
        for title, when, deliver in (("Daily look", "0 9 * * *", "auto"), ("Often", "every 30m", "auto"), ("Hush", "0 9 * * *", "quiet")):
            job = self.db.add(title, "x", when, deliver=deliver)
            job["next"] = time.time() - 3600
            self.db.put(job)
        missed = self.db.skip_missed()
        text = runner.missed_text(missed)
        self.assertIn("Daily look", text)
        self.assertNotIn("Often", text)
        self.assertNotIn("Hush", text)
        self.assertEqual(self.db.skip_missed(), [])
        self.assertIsNone(runner.missed_text([]))


class OtherFindings(unittest.TestCase):
    def test_search_memory_finds_saved_memories(self):
        from app import tools
        from app.memory import Memory
        with tempfile.TemporaryDirectory() as tmp:
            memory = Memory(Path(tmp))
            self.addCleanup(memory.close)
            memory.add_fact("The user's sister Mira is allergic to walnuts")
            memory.add_fact("The user prefers tea over coffee")
            text = asyncio.run(tools.run_tool("search_memory", {"query": "what is my sister allergic to"}, memory, {}))
            self.assertIn("walnuts", text)
            self.assertNotIn("coffee", text)
            self.assertIn("Nothing found", asyncio.run(tools.run_tool("search_memory", {"query": "zeppelin"}, memory, {})))

    def test_resolving_an_app_error_is_acting(self):
        from app import taint, tools  # noqa: F401  (tools loads the plugins, which sorts app_errors)
        self.assertIn("app_errors", tools.TOOL_NAMES)
        self.assertFalse(taint.acts("app_errors", {"action": "list"}))
        self.assertFalse(taint.acts("app_errors", {}))
        self.assertTrue(taint.acts("app_errors", {"action": "Resolve", "id": "all"}))
        call = {"action": "resolve", "app": "west", "id": "all"}
        self.assertIsNotNone(taint.refusal("app_errors", call, ["x"], ["read_web_page"], "what does this page say?"))
        self.assertIsNone(taint.refusal("app_errors", call, ["x"], ["app_errors"], "list the west errors and resolve them"))

    def test_a_watcher_that_dies_is_told_and_started_again(self):
        async def go():
            runs, dms, again = [], [], asyncio.Event()

            async def job(ctx):
                runs.append(1)
                if len(runs) > 3:
                    again.set()
                raise RuntimeError("C:/secret/path")
            with patch.object(server.toolkit, "jobs", [("plugins/x.py", job)]), patch.object(server, "_plugin_jobs", []), \
                    patch.object(server, "PLUGIN_RETRY", 0.01), \
                    patch.object(server.discord_outbox, "post", lambda text, kind="note": dms.append(text)):
                await server.start_plugins()
                await asyncio.wait_for(again.wait(), 120)   # only a watcher that is not started again takes this long
                await server.stop_plugins()
            return runs, dms
        runs, dms = asyncio.run(go())
        self.assertGreater(len(runs), 1)
        self.assertEqual(len(dms), 1)
        self.assertNotIn("secret", dms[0])


if __name__ == "__main__":
    unittest.main()
