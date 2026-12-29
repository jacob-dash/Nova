"""The ops watcher (app/ops_watch.py, plugins/ops_watch.py): fixtures only, no cluster, network or live data."""
import asyncio
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import tests  # noqa: F401  (throwaway schema, empty registry)
from app import discord_outbox, ops_watch as ops

CONF = dict(ops.DEFAULTS)
DAY = 86400


def make_backup(root: Path, day: str, sizes: dict, mtime: float, tmp=()):
    d = root / day
    d.mkdir(parents=True, exist_ok=True)
    for app, size in sizes.items():
        f = d / f"{app}.dump"
        f.write_bytes(b"x" * size)
        os.utime(f, (mtime, mtime))
    for app in tmp:
        (d / f"{app}.dump.tmp").write_bytes(b"x")
    return d


class OtherCopies(unittest.TestCase):
    """The off-site copy and the jobs that back up Gitea, secrets and files."""

    def setUp(self):
        self.dir, self.now = Path(tempfile.mkdtemp()), time.time()
        (self.dir / "jobs").mkdir()

    def report(self, name, hours=1, **more):
        file = self.dir / ("offsite-check.json" if name == "offsite" else f"jobs/{name}.json")
        at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.now - hours * 3600))
        file.write_text(json.dumps({"at": at, "finished": at, "ok": True, "error": "", **more}), encoding="utf-8")

    def problems(self, seen=()):
        return dict(ops.job_problems(ops.job_reports(self.dir), seen, CONF, self.now))

    def test_all_fine_says_nothing(self):
        self.report("offsite"); self.report("gitea")
        self.assertEqual(self.problems(), {})
        self.assertIn("Off-site copy: fine", ops.jobs_text(ops.job_reports(self.dir), [], self.now))

    def test_failed_old_and_unreadable(self):
        self.report("offsite", hours=50)
        self.report("gitea", ok=False, error="failed while copying (exit 1)")
        (self.dir / "jobs" / "secrets.json").write_text("{", encoding="utf-8")
        got = self.problems()
        self.assertEqual(got["backup:job:gitea"], "The last Gitea backup failed.")
        self.assertIn("not finished for 2 days", got["backup:job:offsite"])
        self.assertIn("no readable report", got["backup:job:secrets"])

    def test_the_off_site_copy_waits_for_an_idle_pc_so_it_may_be_older(self):
        self.report("offsite", hours=33); self.report("gitea", hours=33)
        self.assertEqual(list(self.problems()), ["backup:job:gitea"])
        self.report("offsite", hours=35)
        self.assertIn("backup:job:offsite", self.problems())

    def test_held_for_a_game_the_off_site_copy_may_be_72_hours_old(self):
        def keys(hours, held, **more):
            self.report("offsite", hours=hours, **more)
            return [k for k, _ in ops.job_problems(ops.job_reports(self.dir), (), CONF, self.now, held)]
        copy = {"copy": self.now - 600}
        self.assertEqual(keys(50, copy), [])
        self.assertEqual(keys(71, copy), [])
        self.assertEqual(keys(73, copy), ["backup:job:offsite"])
        # 72 hours is a hard limit: a hold written at 71 hours is under 4 hours old and still changes nothing.
        self.assertEqual(keys(72 - 1 / 60, {"copy": self.now - 3540}), [])
        self.assertEqual(keys(72 + 1 / 60, {"copy": self.now - 3660}), ["backup:job:offsite"])
        self.assertEqual(keys(50, {"copy": self.now - 5 * 3600}), ["backup:job:offsite"])   # no game for hours: another reason
        self.assertEqual(keys(50, {"base": self.now}), ["backup:job:offsite"])
        self.assertEqual(keys(50, {}), ["backup:job:offsite"])
        self.assertEqual(keys(2, copy, ok=False), ["backup:job:offsite"])                   # a real failure
        self.report("offsite"); self.report("gitea", hours=30)
        self.assertEqual([k for k, _ in ops.job_problems(ops.job_reports(self.dir), (), CONF, self.now, copy)], ["backup:job:gitea"])

    def test_a_job_that_never_reported_is_quiet_and_one_that_stopped_reporting_is_not(self):
        self.report("offsite")
        self.assertEqual(self.problems(), {})
        self.assertEqual(list(self.problems(seen=["gitea"])), ["backup:job:gitea"])
        (self.dir / "offsite-check.json").unlink()
        self.assertEqual(list(self.problems()), ["backup:job:offsite"])


class Backups(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.now = time.time()

    def keys(self, status):
        return [k for k, _ in status["problems"]]

    def test_no_backups(self):
        self.assertEqual(self.keys(ops.backup_status(self.dir, CONF, self.now)), ["backup:none"])

    def test_fresh_backup_is_fine(self):
        make_backup(self.dir, "2026-12-12", {"nova": 100000, "crm": 2000}, self.now - DAY - 600)
        make_backup(self.dir, "2026-12-13", {"nova": 100500, "crm": 2100}, self.now - 3600)
        status = ops.backup_status(self.dir, CONF, self.now)
        self.assertEqual(status["problems"], [])
        self.assertEqual(status["folder"], "2026-12-13")
        self.assertIn("2026-12-13", ops.backup_text(status))

    def test_stale_backup(self):
        make_backup(self.dir, "2026-12-11", {"nova": 1000}, self.now - 2 * DAY)
        self.assertIn("backup:stale", self.keys(ops.backup_status(self.dir, CONF, self.now)))

    def test_leftover_tmp_missing_and_shrunk(self):
        make_backup(self.dir, "2026-12-12", {"nova": 200000, "crm": 5000, "west": 3000}, self.now - DAY)
        make_backup(self.dir, "2026-12-13", {"nova": 50000, "west": 3000}, self.now - 600, tmp=["crm"])
        keys = self.keys(ops.backup_status(self.dir, CONF, self.now))
        self.assertIn("backup:failed", keys)
        self.assertNotIn("backup:missing", keys)      # crm is told as failed, not also as missing
        self.assertIn("backup:shrunk:nova", keys)

    def test_small_dumps_never_count_as_shrunk(self):
        make_backup(self.dir, "2026-12-12", {"vpn": 4000}, self.now - DAY)
        make_backup(self.dir, "2026-12-13", {"vpn": 1000}, self.now - 600)
        self.assertEqual(self.keys(ops.backup_status(self.dir, CONF, self.now)), [])

    def test_job_report_names_databases_never_dumped(self):
        # A database with no credentials leaves no .tmp: only the job's backup-status.json tells of it.
        make_backup(self.dir, "2026-12-13", {"nova": 1000}, self.now - 600)
        (self.dir / "backup-status.json").write_text(json.dumps({
            "ok": False, "folder": "2026-12-13", "failed": "newapp",
            "databases": {"nova": {"ok": True, "bytes": 1000},
                          "newapp": {"ok": False, "error": "not backed up: no credentials"}}}), encoding="utf-8")
        status = ops.backup_status(self.dir, CONF, self.now)
        self.assertEqual(self.keys(status), ["backup:failed"])
        text = dict(status["problems"])["backup:failed"]
        self.assertIn("newapp", text)
        self.assertNotIn("credentials", text)          # names only, no log text in alerts

    def test_job_report_of_an_older_folder_or_ok_is_ignored(self):
        make_backup(self.dir, "2026-12-13", {"nova": 1000}, self.now - 600)
        for report in ({"ok": False, "folder": "2026-12-12", "failed": "nova", "databases": {}},
                       {"ok": True, "folder": "2026-12-13", "failed": "", "databases": {}}):
            (self.dir / "backup-status.json").write_text(json.dumps(report), encoding="utf-8")
            self.assertEqual(self.keys(ops.backup_status(self.dir, CONF, self.now)), [])

    def test_job_report_and_leftover_are_one_problem(self):
        make_backup(self.dir, "2026-12-13", {"nova": 1000}, self.now - 600, tmp=["crm"])
        (self.dir / "backup-status.json").write_text(json.dumps({
            "ok": False, "folder": "2026-12-13", "failed": "crm",
            "databases": {"crm": {"ok": False, "error": "x"}}}), encoding="utf-8")
        self.assertEqual(self.keys(ops.backup_status(self.dir, CONF, self.now)), ["backup:failed"])

    def test_missing_database(self):
        make_backup(self.dir, "2026-12-12", {"nova": 1000, "orbi": 1000}, self.now - DAY)
        make_backup(self.dir, "2026-12-13", {"nova": 1000}, self.now - 600)
        self.assertIn("backup:missing", self.keys(ops.backup_status(self.dir, CONF, self.now)))


def iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def base_backup(name, created, phase="completed", stopped=None, cluster="pg"):
    status = {"phase": phase} if phase else {}
    if stopped is not None:
        status["stoppedAt"] = iso(stopped)
    return {"metadata": {"name": name, "creationTimestamp": iso(created)},
            "spec": {"cluster": {"name": cluster}}, "status": status}


class BaseBackups(unittest.TestCase):
    """The database cluster's own backups (Backup objects), whichever method makes them."""

    def setUp(self):
        self.now = time.time()

    def look(self, *items):
        return ops.base_backup_status({"items": list(items)}, CONF, self.now)

    def keys(self, *items):
        return [k for k, _ in self.look(*items)["problems"]]

    def good(self, hours, **more):
        at = self.now - hours * 3600
        return base_backup(f"good-{hours}", at - 1800, stopped=at, **more)

    def failed(self, hours):
        return base_backup(f"failed-{hours}", self.now - hours * 3600, "failed")

    def test_a_fresh_one_is_fine(self):
        status = self.look(self.good(30), self.good(6))
        self.assertEqual(status["problems"], [])
        self.assertAlmostEqual(status["age"], 6 * 3600, delta=2)
        self.assertIn("6 h", ops.base_backup_text(status))

    def test_the_last_one_failed(self):
        """28 Dec 2026: the nightly one lost its connection half an hour in, and nothing said so."""
        status = self.look(self.failed(1), self.good(14))   # in any order
        self.assertEqual([k for k, _ in status["problems"]], ["basebackup:failed"])
        text = status["problems"][0][1]
        for part in ("failed", "14 h", "What to do:"):
            self.assertIn(part, text)
        self.assertNotIn("failed-1", text)

    def test_a_good_one_after_the_failure_ends_it(self):
        self.assertEqual(self.keys(self.failed(3), self.good(1)), [])

    def test_too_old(self):
        self.assertEqual(self.keys(self.good(35)), ["basebackup:stale"])
        self.assertEqual(self.keys(self.good(33)), [])   # one at 01:00, the next one not before 08:10 the day after
        self.assertEqual(self.keys(self.good(38), self.failed(1)), ["basebackup:failed", "basebackup:stale"])

    def test_one_that_is_running_gets_its_time(self):
        """A PC that was off overnight starts the missed backup at boot: too old only if that one hangs too."""
        running = base_backup("now", self.now - 2400, "running")
        self.assertEqual(self.keys(self.good(40), running), [])
        self.assertEqual(self.keys(self.good(40), base_backup("new", self.now - 60, None)), [])
        hangs = base_backup("hangs", self.now - 5 * 3600, "running")
        self.assertEqual(self.keys(self.good(40), hangs), ["basebackup:stale"])

    def test_a_retry_does_not_hide_the_failure(self):
        self.assertEqual(self.keys(self.good(14), self.failed(2), base_backup("now", self.now - 600, "running")),
                         ["basebackup:failed"])

    def test_none_good_at_all(self):
        self.assertEqual(self.keys(), ["basebackup:none"])
        self.assertEqual(self.keys(self.failed(1)), ["basebackup:failed", "basebackup:none"])

    def game(self, *items):
        """Keys when those named failed-1, failed-2 and failed-3 were ended because a game was running."""
        return [k for k, _ in ops.base_backup_status({"items": list(items)}, CONF, self.now,
                                                     {"failed-1", "failed-2", "failed-3"})["problems"]]

    def test_one_ended_for_a_game_is_no_failure(self):
        self.assertEqual(self.game(self.good(14), self.failed(1)), [])
        self.assertEqual(self.game(self.good(14), self.failed(2), self.failed(1)), [])

    def test_a_real_failure_next_to_an_ended_one_is_told(self):
        self.assertEqual(self.game(self.good(14), self.failed(2), self.failed(0.5)), ["basebackup:failed"])   # after it
        self.assertEqual(self.game(self.good(14), self.failed(5), self.failed(1)), ["basebackup:failed"])     # before it

    def held(self, hours, *items, by="base"):
        """Keys when the starter last said so many hours ago that this one waits because of a game."""
        return [k for k, _ in ops.base_backup_status({"items": list(items)}, CONF, self.now, {"failed-1"},
                                                     {by: self.now - hours * 3600})["problems"]]

    def test_held_or_ended_for_a_game_stays_silent_until_72_hours(self):
        self.assertEqual(self.held(0.1, self.good(40)), [])
        self.assertEqual(self.held(3, self.good(71), self.failed(1)), [])
        self.assertEqual(self.held(0.1, self.good(73), self.failed(1)), ["basebackup:stale"])
        self.assertEqual(self.held(0.1, self.failed(1)), ["basebackup:none"])
        # 72 hours is a hard limit: a hold written at 71 hours is under 4 hours old and still changes nothing.
        self.assertEqual(self.held(1 - 1 / 60, self.good(72 - 1 / 60)), [])
        self.assertEqual(self.held(1 + 1 / 60, self.good(72 + 1 / 60)), ["basebackup:stale"])

    def test_held_for_another_reason_is_told_as_before(self):
        self.assertEqual(self.held(5, self.good(40), self.failed(1)), ["basebackup:stale"])   # no game for hours
        self.assertEqual(self.held(0.1, self.good(40), by="copy"), ["basebackup:stale"])
        self.assertEqual(self.game(self.good(40), self.failed(1)), ["basebackup:stale"])      # it never said so
        self.assertEqual(self.held(0.1, self.good(40), self.failed(2)), ["basebackup:failed"])   # a real failure

    def test_what_the_starter_wrote(self):
        folder = Path(tempfile.mkdtemp())
        self.assertEqual(ops.held_for_game(folder), {})
        for text, want in (("{", {}), ("[]", {}), ('{"base": "x"}', {}), ('{"base": 5, "copy": 7}', {"base": 5, "copy": 7}), ('{"copy": 7}', {"copy": 7})):
            (folder / "held-for-game.json").write_text(text, encoding="utf-8")
            self.assertEqual(ops.held_for_game(folder), want, text)

    def test_three_ended_in_a_row_are_told(self):
        three = [self.failed(3), self.failed(2), self.failed(1)]
        self.assertEqual(self.game(self.good(14), *three), ["basebackup:ended"])
        self.assertEqual(self.game(self.good(1.5), *three), [])      # a good one between them

    def test_the_list_of_ended_ones(self):
        folder = Path(tempfile.mkdtemp())
        self.assertEqual(ops.ended_for_game(folder), set())
        for text, names in (("{", set()), ("[]", set()), ('{"ended": [{"at": 1, "backup": "a"}, {"at": 2, "backup": "b", "cleared": true}]}', {"a", "b"})):
            (folder / "base-backup-stopped.json").write_text(text, encoding="utf-8")
            self.assertEqual(ops.ended_for_game(folder), names)

    def test_other_clusters_do_not_count(self):
        self.assertEqual(self.keys(self.good(1, cluster="lab"), self.good(36)), ["basebackup:stale"])

    def test_an_answer_that_is_not_a_list_is_unknown(self):
        for doc in (None, {}, {"items": None}, {"kind": "Status"}, []):
            self.assertIsNone(ops.base_backup_status(doc, CONF, self.now))
        self.assertIn("unknown", ops.base_backup_text(None))


class IdleSign(unittest.TestCase):
    """backups/idle-sign.json: nights in a row that started without knowing whether the PC is idle."""

    def test_told_from_the_second_night_on(self):
        folder = Path(tempfile.mkdtemp())
        self.assertEqual(ops.idle_sign_problems(folder), [])   # no such file: nothing waits for an idle hour
        for text, keys in (('{"missing_nights": 0}', []), ('{"missing_nights": 1}', []), ("half a li", []), ("[]", []),
                           ('{"missing_nights": 2}', ["backup:idle-sign"]), ('{"missing_nights": 5}', ["backup:idle-sign"])):
            (folder / "idle-sign.json").write_text(text)
            self.assertEqual([k for k, _ in ops.idle_sign_problems(folder)], keys, text)
        self.assertIn("5 nights", ops.idle_sign_problems(folder)[0][1])


class Restore(unittest.TestCase):
    now = 1_800_000_000

    def result(self, age_days=1, **dbs):
        dbs = dbs or {"nova": {"ok": True, "tables": 9, "rows": 7000}}
        return {"at": iso(self.now - age_days * DAY), "finished": iso(self.now - age_days * DAY + 20), "ok": True,
                "folder": "2026-12-13", "databases": dbs}

    def keys(self, status):
        return [k for k, _ in status["problems"]]

    def test_never_ran(self):
        self.assertEqual(self.keys(ops.restore_status(None, CONF, None, self.now)), ["restore:none"])

    def test_recent_good_result(self):
        status = ops.restore_status(self.result(), CONF, None, self.now)
        self.assertEqual(status["problems"], [])
        self.assertEqual(status["tables"], {"nova": 9})
        self.assertIn("1 of 1 databases", ops.restore_text(self.result(), status, self.now))

    def test_old_result(self):
        self.assertIn("restore:stale", self.keys(ops.restore_status(self.result(age_days=40), CONF, None, self.now)))

    def test_failed_database(self):
        r = self.result(nova={"ok": True, "tables": 9}, crm={"ok": False, "tables": 0, "error": "x"})
        self.assertIn("restore:failed", self.keys(ops.restore_status(r, CONF, None, self.now)))

    def test_empty_database_is_not_a_failure(self):
        r = self.result(vpn={"ok": True, "tables": 0, "rows": 0})
        self.assertEqual(ops.restore_status(r, CONF, None, self.now)["problems"], [])

    def test_table_count_drop(self):
        r = self.result(nova={"ok": True, "tables": 5})
        self.assertIn("restore:tables:nova", self.keys(ops.restore_status(r, CONF, {"nova": 9}, self.now)))

    def test_whole_job_error(self):
        r = {"at": iso(self.now), "ok": False, "folder": None, "error": "no backup folder", "databases": {}}
        self.assertIn("restore:failed", self.keys(ops.restore_status(r, CONF, None, self.now)))


class Drift(unittest.TestCase):
    def test_image_commit(self):
        self.assertEqual(ops.image_commit("registry.sphere:5000/west:20261211-044253-08ac3e83b6-dirty"),
                         ("08ac3e83b6", True))
        self.assertEqual(ops.image_commit("registry.sphere:5000/gateway:20261213-171016-8092ce542f"),
                         ("8092ce542f", False))
        self.assertIsNone(ops.image_commit("registry.sphere:5000/anime:20261211-044307-nogit"))
        self.assertIsNone(ops.image_commit("ghcr.io/techarohq/anubis@sha256:abc"))

    def test_image_commit_with_a_digest(self):
        # Deploys are pinned by digest since Review 16; the tag before it still names the commit.
        digest = "@sha256:" + "4a" * 32
        self.assertEqual(ops.image_commit("registry.sphere:5000/west:20261221-205857-e73c43a8d5" + digest),
                         ("e73c43a8d5", False))
        self.assertEqual(ops.image_commit("registry.sphere:5000/newsmap:20261221-211349-793026aacb-dirty" + digest),
                         ("793026aacb", True))
        self.assertIsNone(ops.image_commit("registry.sphere:5000/homepage:20261216-044753-nogit" + digest))
        self.assertIsNone(ops.image_commit("registry.sphere:5000/gateway" + digest))

    def test_workloads_take_the_first_own_image(self):
        doc = {"items": [
            {"metadata": {"name": "newsmap"}, "spec": {"template": {"spec": {"containers": [
                {"image": "registry.sphere:5000/newsmap:20261212-192244-28452f332b-dirty"},
                {"image": "ghcr.io/techarohq/anubis@sha256:5f"}]}}}},
            {"metadata": {"name": "anubis"}, "spec": {"template": {"spec": {"containers": [
                {"image": "ghcr.io/techarohq/anubis@sha256:5f"}]}}}}]}
        self.assertEqual(ops.workloads(doc), {"newsmap": "registry.sphere:5000/newsmap:20261212-192244-28452f332b-dirty"})

    def fake_git(self, behind, known=True):
        def run(repo, *args, timeout=20):
            if args[0] == "rev-parse":
                return "f" * 40
            if args[0] == "cat-file":
                return "" if known else None
            if args[0] == "rev-list":
                return str(behind)
            if args[0] == "log":
                return "\n".join(f"change {i}" for i in range(min(behind, 5)))
            return None
        return run

    def test_behind(self):
        row = ops.drift_row("west", "08ac3e83b6", True, Path("."), "", git_fn=self.fake_git(4))
        self.assertEqual(row["behind"], 4)
        self.assertEqual(len(row["subjects"]), 4)
        text = ops.drift_text([row])
        self.assertIn("west: 4 commits behind", text)
        self.assertIn("uncommitted changes: west", text)
        self.assertIn("**Deploy drift**", ops.drift_digest([row]))

    def test_up_to_date(self):
        row = ops.drift_row("gateway", "8092ce542f", False, Path("."), "", git_fn=self.fake_git(0))
        self.assertEqual(row["behind"], 0)
        self.assertEqual(ops.drift_digest([row]), "")
        self.assertIn("newest commit", ops.drift_text([row]))

    def test_unknown_commit(self):
        row = ops.drift_row("donut", "aa86ddbc18", True, Path("."), "hub-go", git_fn=self.fake_git(0, known=False))
        self.assertIsNone(row["behind"])
        self.assertIn("not in the repo", row["note"])

    def test_no_commit(self):
        row = ops.drift_row("anime", None, False, Path("."), "")
        self.assertIn("no build commit", row["note"])

    def test_real_git_on_this_repo(self):
        head = ops.git(Path(__file__).resolve().parent.parent, "rev-parse", "HEAD")
        self.assertTrue(head and len(head) == 40)
        row = ops.drift_row("nova", head, False, Path(__file__).resolve().parent.parent, "")
        self.assertEqual(row["behind"], 0)


class Memory(unittest.TestCase):
    now = 1_800_000_000

    def series(self, values, step=6 * 3600):
        start = self.now - step * (len(values) - 1)
        return [[start + i * step, 0.1, 1.0, v, v] for i, v in enumerate(values)]

    def test_steady_rise_is_found(self):
        doc = {"time": self.now, "series": {"leaky": self.series([100 + 6 * i for i in range(24)])}}
        found = ops.memory_growth(doc, CONF, self.now)
        self.assertEqual([f["id"] for f in found], ["leaky"])
        self.assertIn("leaky", ops.memory_text(found))

    def test_restart_resets_the_count(self):
        values = [100 + 10 * i for i in range(20)] + [90, 92, 91, 93]
        doc = {"time": self.now, "series": {"app": self.series(values)}}
        self.assertEqual(ops.memory_growth(doc, CONF, self.now), [])

    def test_flat_and_noisy_are_not_leaks(self):
        noisy = [200 + (30 if i % 2 else -30) for i in range(24)]
        doc = {"time": self.now, "series": {"flat": self.series([150] * 24), "noisy": self.series(noisy)}}
        self.assertEqual(ops.memory_growth(doc, CONF, self.now), [])

    def test_small_growth_and_totals_skipped(self):
        doc = {"time": self.now, "series": {"tiny": self.series([10 + i for i in range(24)]),
                                            "_pc": self.series([1000 + 100 * i for i in range(24)]),
                                            "k8s": self.series([1000 + 100 * i for i in range(24)])}}
        self.assertEqual(ops.memory_growth(doc, CONF, self.now), [])

    def test_gone_series_skipped(self):
        rows = self.series([100 + 10 * i for i in range(24)])
        rows = [[t - 3 * DAY, *rest] for t, *rest in rows]
        self.assertEqual(ops.memory_growth({"series": {"old": rows}}, CONF, self.now), [])


class Signins(unittest.TestCase):
    def ev(self, at, outcome, ip, **kw):
        return {"at": at, "outcome": outcome, "ip": ip, "method": "passkey", **kw}

    def test_summary(self):
        now = int(time.time() * 1000)
        older = [self.ev(now - 30 * DAY * 1000, "success", "1.1.1.1")]
        recent = [self.ev(now - 1000, "failure", "6.6.6.6", country="XX", user="evil\x1b[31m", reason="bad key"),
                  self.ev(now - 2000, "success", "1.1.1.1"),
                  self.ev(now - 3000, "success", "2.2.2.2", device="Firefox on Linux")]
        s = ops.signin_summary(recent, 7, older)
        self.assertEqual(s["by_outcome"], {"failure": 1, "success": 2})
        self.assertEqual(s["fail_ips"], [("6.6.6.6", 1)])
        self.assertEqual(len(s["new_addresses"]), 1)
        self.assertIn("2.2.2.2", s["new_addresses"][0])
        text = ops.signin_text(s)
        self.assertNotIn("\x1b", text)
        self.assertIn("6.6.6.6 x1", text)

    def test_read_url(self):
        f = Path(tempfile.mkdtemp()) / "gateway.env"
        f.write_text("DATABASE_URL=postgresql://u:p@localhost:5432/gateway?sslmode=verify-full\nDATABASE_POOL_URL=x\n")
        self.assertTrue(ops.read_url(f).startswith("postgresql://"))
        self.assertIsNone(ops.read_url(f.parent / "none.env"))


class Reconcile(unittest.TestCase):
    def test_new_then_cleared(self):
        state = {}
        new, cleared = ops.reconcile(state, [("a", "A broke")], 100)
        self.assertEqual((new, cleared), (["A broke"], []))
        new, cleared = ops.reconcile(state, [("a", "A broke")], 200)
        self.assertEqual((new, cleared), ([], []))
        new, cleared = ops.reconcile(state, [], 300)
        self.assertEqual((new, cleared), ([], ["A broke"]))

    def test_clear_delay(self):
        state = {}
        ops.reconcile(state, [("memory:x", "x grows")], 0, {"memory:": 3600})
        self.assertEqual(ops.reconcile(state, [], 1800, {"memory:": 3600}), ([], []))
        self.assertEqual(ops.reconcile(state, [], 4000, {"memory:": 3600}), ([], ["x grows"]))


class Plugin(unittest.TestCase):
    """The watcher round: problems in, one DM out, and nothing more on the next round."""

    @classmethod
    def setUpClass(cls):
        import importlib
        cls.plugin = importlib.import_module("plugins.ops_watch")

    def setUp(self):
        """Never the real cluster: each look gets what the test puts into self.base (None: it can't be reached)."""
        self.base = {"items": [base_backup("good", time.time() - 7200, stopped=time.time() - 3600)]}

        async def base_doc():
            return self.base

        patch = mock.patch.object(self.plugin, "base_backup_doc", base_doc)
        patch.start()
        self.addCleanup(patch.stop)

    def test_the_round_looks_at_the_idle_sign(self):
        look, _ = self.rounds()
        with mock.patch.object(ops, "idle_sign_problems", lambda folder: [("backup:idle-sign", "x")]):
            self.assertEqual(look(time.time()), ["backup:idle-sign"])

    def rounds(self):
        """look(now) for a watcher whose other checks are all fine; and the messages sent so far."""
        data, backups = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
        ctx = SimpleNamespace(data_dir=data, cfg={"ops_watch": {"backup_dir": str(backups)}})
        conf = ops.settings(ctx.cfg)

        async def no_metrics(ctx, conf):
            return {"series": {}}

        def look(now):
            with mock.patch.object(self.plugin, "memory_doc", no_metrics), \
                    mock.patch.object(self.plugin, "_quiet", lambda ctx: False), \
                    mock.patch.object(ops, "backup_status", lambda *a: {"folder": None, "dumps": {}, "problems": []}), \
                    mock.patch.object(ops, "job_problems", lambda *a: []), \
                    mock.patch.object(ops, "restore_status", lambda *a: {"problems": []}):
                return [k for k, _ in asyncio.run(self.plugin.look(ctx, conf, now))]
        return look, lambda: [m["text"] for m in discord_outbox.waiting(data)]

    def test_the_round_reads_what_a_game_holds(self):
        look, _ = self.rounds()
        now, seen = time.time(), []
        with mock.patch.object(ops, "held_for_game", lambda folder: {"base": now, "copy": now}), \
                mock.patch.object(ops, "job_reports", lambda folder: {}):
            self.base = {"items": [base_backup("old", now - 41 * 3600, stopped=now - 40 * 3600)]}
            self.assertEqual(look(now), [])
            with mock.patch.object(self.plugin.ops, "base_backup_status", lambda *a: seen.append(a[4]) or {"problems": [], "waiting": []}):
                look(now)
        self.assertEqual(seen, [{"base": now, "copy": now}])

    def test_the_round_reads_which_ones_a_game_ended(self):
        look, sent = self.rounds()
        now = time.time()
        good = self.base["items"]
        self.base = {"items": [*good, base_backup("bad", now - 600, "failed")]}
        with mock.patch.object(ops, "ended_for_game", lambda folder: {"bad"}):
            self.assertEqual(look(now), [])
            self.base["items"].append(base_backup("worse", now - 60, "failed"))
            self.assertEqual(look(now + 60), ["basebackup:failed"])
        self.assertEqual(len(sent()), 1)

    def test_failed_base_backup_is_told_once_and_survives_an_unreachable_cluster(self):
        look, sent = self.rounds()
        now = time.time()
        good = self.base["items"]
        self.base = {"items": [*good, base_backup("bad", now - 600, "failed")]}
        self.assertEqual(look(now), ["basebackup:failed"])
        self.assertEqual(len(sent()), 1)
        self.base = None   # away for a moment: neither over nor new
        self.assertEqual(look(now + 1800), ["basebackup:failed"])
        self.assertEqual(len(sent()), 1)
        self.base = {"items": [*good, base_backup("better", now + 1900, stopped=now + 3000)]}
        self.assertEqual(look(now + 3600), [])
        self.assertEqual(len(sent()), 2)
        self.assertIn("back to normal", sent()[1])
        self.assertNotIn("What to do", sent()[1])

    def test_a_run_under_way_does_not_end_an_open_alert(self):
        look, sent = self.rounds()
        now = time.time()
        old = base_backup("old", now - 37 * 3600, stopped=now - 36 * 3600)
        self.base = {"items": [old]}
        self.assertEqual(look(now), ["basebackup:stale"])
        self.base = {"items": [old, base_backup("now", now, "running")]}
        self.assertEqual(look(now + 1800), ["basebackup:stale"])
        self.assertEqual(len(sent()), 1)

    def test_an_unreachable_cluster_is_told_only_after_a_day_of_looks(self):
        look, sent = self.rounds()
        now = time.time()
        self.base = None
        for i in range(0, 52):   # every half hour, 25.5 hours
            self.assertEqual(look(now + i * 1800), [])
        self.assertEqual(sent(), [])
        for i in range(52, 68):
            self.assertEqual(look(now + i * 1800), [])
        self.assertEqual(look(now + 34.5 * 3600), ["basebackup:unread"])
        self.assertEqual(len(sent()), 1)
        # The PC was off, the cluster is still away: that is not "back to normal".
        self.assertEqual(look(now + 48 * 3600), ["basebackup:unread"])
        self.assertEqual(len(sent()), 1)

    def test_a_pc_that_was_off_is_no_day_of_looks(self):
        look, sent = self.rounds()
        now = time.time()
        self.base = None
        look(now)
        self.assertEqual(look(now + 60 * 3600), [])   # two looks with the PC off between them
        self.assertEqual(sent(), [])

    def test_one_answer_starts_the_count_again(self):
        look, _ = self.rounds()
        now, answer = time.time(), self.base
        for i in range(0, 120):
            self.base = {"items": [base_backup("good", now + i * 1800 - 7200, stopped=now + i * 1800 - 3600)]} \
                if i == 40 else None
            self.assertEqual(look(now + i * 1800), [], i)
            if i == 105:
                break

    def test_base_backup_doc_never_guesses(self):
        """Anything but a clean answer is "not reached"."""
        self.doCleanups()
        ready = {"up": True}

        async def is_ready():
            return ready["up"]

        def kubectl(answer):
            async def run(*args, **kw):
                self.assertEqual(args[0], "get")   # it only reads
                if isinstance(answer, Exception):
                    raise answer
                return answer
            return run

        with mock.patch.object(self.plugin, "_cluster_ready", is_ready):
            for answer in ((1, "", "refused"), (0, "", ""), (0, "not json", ""), OSError(), TimeoutError()):
                with mock.patch.object(self.plugin, "_kubectl", kubectl(answer)):
                    self.assertIsNone(asyncio.run(self.plugin.base_backup_doc()))
            with mock.patch.object(self.plugin, "_kubectl", kubectl((0, '{"items": []}', ""))):
                self.assertEqual(asyncio.run(self.plugin.base_backup_doc()), {"items": []})
            ready["up"] = False
            with mock.patch.object(self.plugin, "_kubectl", kubectl(AssertionError("asked a cluster that is off"))):
                self.assertIsNone(asyncio.run(self.plugin.base_backup_doc()))

    def test_round_posts_once_and_clears(self):
        data = Path(tempfile.mkdtemp())
        backups = Path(tempfile.mkdtemp())
        now = time.time()
        make_backup(backups, "2026-12-10", {"nova": 1000}, now - 3 * DAY)
        ctx = SimpleNamespace(data_dir=data, cfg={"ops_watch": {"backup_dir": str(backups)}})
        conf = ops.settings(ctx.cfg)

        async def no_metrics(ctx, conf):
            return {"series": {}}

        with mock.patch.object(self.plugin, "memory_doc", no_metrics), \
                mock.patch.object(self.plugin, "_quiet", lambda ctx: False):
            problems = asyncio.run(self.plugin.look(ctx, conf, now))
            keys = [k for k, _ in problems]
            self.assertIn("backup:stale", keys)
            self.assertIn("restore:none", keys)
            sent = discord_outbox.waiting(data)
            self.assertEqual(len(sent), 1)
            self.assertIn("**Ops watch**", sent[0]["text"])
            self.assertNotIn(str(backups), sent[0]["text"])
            asyncio.run(self.plugin.look(ctx, conf, now + 60))
            self.assertEqual(len(discord_outbox.waiting(data)), 1)
            # Fixed: a fresh backup and a good restore test.
            make_backup(backups, "2026-12-13", {"nova": 1000}, now)
            (backups / "restore-check.json").write_text(json.dumps(
                {"at": iso(now), "finished": iso(now), "ok": True, "folder": "2026-12-13",
                 "databases": {"nova": {"ok": True, "tables": 9, "rows": 10}}}))
            asyncio.run(self.plugin.look(ctx, conf, now + 120))
            sent = discord_outbox.waiting(data)
            self.assertEqual(len(sent), 2)
            self.assertIn("back to normal", sent[1]["text"])

    def test_quiet_hours_hold_then_send(self):
        data = Path(tempfile.mkdtemp())
        backups = Path(tempfile.mkdtemp())
        ctx = SimpleNamespace(data_dir=data, cfg={"ops_watch": {"backup_dir": str(backups)}})
        conf = ops.settings(ctx.cfg)

        async def no_metrics(ctx, conf):
            return {"series": {}}

        with mock.patch.object(self.plugin, "memory_doc", no_metrics):
            with mock.patch.object(self.plugin, "_quiet", lambda ctx: True):
                asyncio.run(self.plugin.look(ctx, conf))
            self.assertEqual(discord_outbox.waiting(data), [])
            with mock.patch.object(self.plugin, "_quiet", lambda ctx: False):
                asyncio.run(self.plugin.look(ctx, conf))
            sent = discord_outbox.waiting(data)
            self.assertEqual(len(sent), 1)
            self.assertIn("held over quiet hours", sent[0]["text"])

    def test_digest_once_a_day(self):
        data = Path(tempfile.mkdtemp())
        ctx = SimpleNamespace(data_dir=data, cfg={})
        conf = dict(ops.DEFAULTS, digest_hour=0)
        rows = [{"app": "west", "behind": 2, "subjects": ["fix"], "dirty_build": False, "note": ""}]

        async def fake_rows(ctx, conf):
            return rows

        with mock.patch.object(self.plugin, "drift_rows", fake_rows), \
                mock.patch.object(self.plugin, "_quiet", lambda ctx: False):
            now = time.time()
            self.assertIn("west", asyncio.run(self.plugin.maybe_digest(ctx, conf, now)))
            self.assertIsNone(asyncio.run(self.plugin.maybe_digest(ctx, conf, now + 60)))
            self.assertEqual(len(discord_outbox.waiting(data)), 1)
            # Next day, same list: not sent again within the repeat window.
            asyncio.run(self.plugin.maybe_digest(ctx, conf, now + DAY))
            self.assertEqual(len(discord_outbox.waiting(data)), 1)

    def test_tool_unknown_action_and_signins_without_settings(self):
        ctx = SimpleNamespace(data_dir=Path(tempfile.mkdtemp()), cfg={})
        out = asyncio.run(self.plugin.ops_watch_tool({"action": "bogus"}, ctx))
        self.assertIn("Unknown action", out)
        with mock.patch.object(ops, "read_url", lambda: None):
            self.assertIn("not readable", asyncio.run(self.plugin.ops_watch_tool({"action": "signins"}, ctx)))


if __name__ == "__main__":
    unittest.main()
