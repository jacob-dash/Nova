"""Restarts and crashes must not repeat or lose work (board card "Review 14"):

- a scheduled job is claimed and its next time set before the turn starts, so a restart in the
  middle of a run does not run it (and DM about it) again; the interrupted run is reported once;
- a phone alert's "told" state is saved before the message goes out, so a crash right after the
  send does not send it again;
- the PostgreSQL spool replay remembers how far it got after each written batch, so a connection
  lost half way does not write the earlier batches twice.

No live services: a throwaway folder per test, no PostgreSQL connection (the replay's writes go to a
fake).
"""
import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from app import db as dbm
from app import schedules as sched
from app.phone_alerts import Alerter


class _MemStore:
    """DocStore's surface over a dict, standing in for PostgreSQL."""
    def __init__(self):
        self.docs = {}

    def put(self, ident, body, updated=None):
        self.docs[ident] = json.loads(json.dumps(body))

    def get(self, ident):
        body = self.docs.get(ident)
        return json.loads(json.dumps(body)) if body is not None else None

    def all(self, limit=None):
        return [(k, self.get(k)) for k in self.docs]

    def delete(self, ident):
        return self.docs.pop(ident, None) is not None

    def stamp(self):
        return len(self.docs)


def _jobs():
    store = _MemStore()
    jobs = sched.Schedules.__new__(sched.Schedules)
    jobs.store = store
    return jobs, store


class ScheduleClaimTests(unittest.TestCase):
    def test_a_claimed_job_is_not_due_again_after_a_restart(self):
        jobs, store = _jobs()
        job = jobs.add("Morning check", "check things", "every 1h")
        job["next"] = time.time() - 5
        jobs.put(job)
        self.assertEqual([j["id"] for j in jobs.due()], [job["id"]])
        claimed = jobs.claim(job["id"])
        self.assertIsNotNone(claimed)
        self.assertGreater(claimed["next"], time.time() + 3000)    # advanced before the turn runs
        # She is restarted mid-run: a new Schedules over the same store finds nothing due.
        again = sched.Schedules.__new__(sched.Schedules)
        again.store = store
        self.assertEqual(again.due(), [])
        stale = again.release_stale()
        self.assertEqual([j["id"] for j in stale], [job["id"]])
        after = again.get(job["id"])
        self.assertNotIn("running", after)
        self.assertFalse(after["last"]["ok"])
        self.assertIn("restart", after["last"]["text"])
        self.assertEqual(again.release_stale(), [])                # reported once
        self.assertEqual(again.due(), [])                          # and not run again

    def test_finished_keeps_the_claimed_next_time(self):
        jobs, _ = _jobs()
        job = jobs.add("Hourly", "x", "every 1h")
        job["next"] = time.time() - 5
        jobs.put(job)
        claimed = jobs.claim(job["id"])
        done = jobs.finished(job["id"], True, "all fine", started=claimed["running"]["at"])
        self.assertEqual(done["next"], claimed["next"])
        self.assertNotIn("running", done)
        self.assertTrue(done["last"]["ok"])
        self.assertEqual(done["runs"], 1)

    def test_a_once_job_is_done_after_its_claimed_run(self):
        jobs, _ = _jobs()
        when = "once " + time.strftime("%Y-%m-%d %H:%M", time.localtime(time.time() + 3600))
        job = jobs.add("Once", "x", when)
        job["next"] = time.time() - 5
        jobs.put(job)
        claimed = jobs.claim(job["id"])
        self.assertIsNone(claimed["next"])
        self.assertEqual(jobs.due(), [])
        self.assertEqual(jobs.finished(job["id"], True, "ok")["state"], "done")

    def test_run_now_on_a_paused_job_runs_once_and_stays_paused(self):
        jobs, _ = _jobs()
        job = jobs.add("Paused", "x", "every 1h")
        jobs.set_state(job["id"], "paused")
        jobs.run_now(job["id"])
        claimed = jobs.claim(job["id"])
        self.assertIsNone(claimed["next"])
        self.assertNotIn("run_once_more", claimed)
        self.assertEqual(jobs.due(), [])
        self.assertEqual(jobs.finished(job["id"], True, "ok")["state"], "paused")

    def test_release_puts_back_a_claim_that_did_not_start(self):
        jobs, _ = _jobs()
        job = jobs.add("Busy", "x", "every 1h")
        due_at = time.time() - 5
        job["next"] = due_at
        jobs.put(job)
        jobs.claim(job["id"])
        jobs.release(job["id"])
        back = jobs.get(job["id"])
        self.assertNotIn("running", back)
        self.assertEqual(back["next"], due_at)
        self.assertEqual([j["id"] for j in jobs.due()], [job["id"]])

    def test_a_second_claim_is_refused(self):
        jobs, _ = _jobs()
        job = jobs.add("Twice", "x", "every 1h")
        job["next"] = time.time() - 5
        jobs.put(job)
        self.assertIsNotNone(jobs.claim(job["id"]))
        self.assertIsNone(jobs.claim(job["id"]))


class AlertPersistFirstTests(unittest.TestCase):
    def test_told_state_is_saved_before_the_message_is_sent(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "alerts.json"
            seen = []

            def send(text, kind):   # what is on disk when the message goes out
                saved = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
                seen.append(saved.get("told", {}).get("music", {}).get("told"))

            now = [1000.0]
            cfg = {"phone_alerts": {"startup_grace_seconds": 0, "after_seconds": 60}}
            alerter = Alerter(cfg, path, send=send, clock=lambda: now[0], local_minute=lambda: 12 * 60)
            for _ in range(20):
                now[0] += 5
                alerter.observe(now[0], [dict(id="music", name="Music", status="down")])
            self.assertEqual(seen, ["down"])
            # A crash right after the send: the restarted alerter does not send it again.
            again = []
            restarted = Alerter(cfg, path, send=lambda t, k: again.append(t), clock=lambda: now[0],
                                local_minute=lambda: 12 * 60)
            for _ in range(20):
                now[0] += 5
                restarted.observe(now[0], [dict(id="music", name="Music", status="down")])
            self.assertEqual(again, [])


class _Conn:
    pass


class SpoolReplayTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.d = dbm.Database(Path(self.temp.name), None)   # no URL: no thread, nothing reaches PostgreSQL
        self.d.REPLAY_BATCH = 2
        with open(self.d.spool, "w", encoding="utf-8") as f:
            for n in range(5):
                f.write(json.dumps(["meta", [f"k{n}", str(n)]]) + "\n")
        self.written = []

    def _replay(self, fail_on=None):
        calls = [0]

        def execute(conn, ops):
            calls[0] += 1
            if calls[0] == fail_on:
                raise ConnectionError("connection lost")
            self.written.extend(args[0] for _, args in ops)

        with mock.patch.object(self.d, "_execute", side_effect=execute), mock.patch.object(self.d, "_load"):
            self.d._replay(_Conn())

    def test_a_replay_cut_short_goes_on_from_the_last_written_batch(self):
        with self.assertRaises(ConnectionError):
            self._replay(fail_on=2)
        self.assertEqual(self.written, ["k0", "k1"])
        self._replay()
        self.assertEqual(self.written, ["k0", "k1", "k2", "k3", "k4"])   # nothing twice
        self.assertFalse(self.d.spool.exists())
        self.assertFalse(self.d.spool_offset.exists())

    def test_an_offset_past_the_spool_is_ignored(self):
        self.d.spool_offset.write_text("999999", encoding="utf-8")
        self._replay()
        self.assertEqual(self.written, ["k0", "k1", "k2", "k3", "k4"])


if __name__ == "__main__":
    unittest.main()
