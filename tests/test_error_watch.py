"""App errors (app/error_watch.py, plugins/error_watch.py): SQLite tables and made-up rows, no live database."""
import json
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import tests  # noqa: F401  (throwaway schema, empty registry)
from app import discord_outbox, error_watch as errors, throwaway_pg

CONF = dict(errors.DEFAULTS)
TABLE = """create table sphere_errors (fingerprint text primary key, app text, kind text, message text default '',
  frames text default '', route text default '', count integer, first_seen_ms integer, last_seen_ms integer,
  first_build text, last_build text, trace_id text, resolved_ms integer, reopened_ms integer, reopens integer default 0)"""


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.apps = {"west": self.dir / "west.db", "crm": self.dir / "crm.db"}
        for f in self.apps.values():
            self.sql(f, TABLE)
        self.now = 1_800_000_000.0
        self.ctx = SimpleNamespace(cfg={}, data_dir=self.dir / "data")

    def sql(self, file, text, *params):
        conn = sqlite3.connect(file)
        with conn:
            rows = conn.execute(text, params).fetchall()
        conn.close()
        return rows

    def add(self, app="west", n=1, kind="KeyError", count=1):
        ms = int(self.now * 1000)
        self.sql(self.apps[app], "insert into sphere_errors (fingerprint, app, kind, message, route, frames, count, first_seen_ms, "
                 "last_seen_ms, first_build) values (?,?,?,?,?,?,?,?,?,?)",
                 f"{n:08x}" * 4, app, kind, "bad <str>", "GET /api/x", "a.py:f:1", count, ms, ms, "abc123")

    def look(self, **cfg):
        from plugins import error_watch as plugin
        self.ctx.cfg = cfg
        return plugin.look(self.ctx, errors.settings(cfg), self.now, self.apps, "unused")

    def answer(self, **args):
        from plugins import error_watch as plugin
        return plugin.answer(args, self.now, self.apps, "unused")

    def sent(self):
        return [m["text"] for m in discord_outbox.waiting(self.ctx.data_dir)]


class Alerts(Base):
    def test_told_once_and_again_only_when_it_returns(self):
        self.assertIsNone(self.look())
        self.add(count=3)
        self.look()
        self.assertEqual(self.sent(), ["**New error** in west\n- west: KeyError, 3 times (00000001)\nAsk me about app errors for details."])
        for _ in range(5):
            self.now += 3600
            self.sql(self.apps["west"], "update sphere_errors set count = count + 1, last_seen_ms = ?", int(self.now * 1000))
            self.look()
        self.assertEqual(len(self.sent()), 1)
        self.assertIn("Resolved 1 in west", self.answer(action="resolve", id="00000001"))
        self.look()
        self.now += 3600
        self.sql(self.apps["west"], "update sphere_errors set resolved_ms = null, reopened_ms = ?, reopens = 1", int(self.now * 1000))
        self.look()
        self.look()
        self.assertEqual(len(self.sent()), 2)
        self.assertIn("came back after being resolved", self.sent()[1])

    def test_a_bad_deploy_is_one_message(self):
        for n in range(1, 51):
            self.add(n=n)
        self.add("crm", 60)
        self.look()
        self.assertEqual(len(self.sent()), 1)
        text = self.sent()[0]
        self.assertIn("**51 new errors** in crm, west", text)
        self.assertIn("and 46 more", text)
        self.assertLess(len(text), 600)

    def test_a_trickle_is_capped(self):
        for n in range(1, 361):          # a new problem every minute for six hours
            self.add(n=n)
            self.look()
            self.now += 60
        self.assertLessEqual(len(self.sent()), 9)
        self.now += 7200
        self.look()
        told = sum(int(t.split(" new error")[0].strip("*")) if t[2].isdigit() else 1 for t in self.sent())
        self.assertEqual(told, 360, "held ones are told later, none lost or twice")

    def test_resolved_before_it_was_told(self):
        self.add(n=1)
        self.look()
        self.add(n=2)
        self.look()
        self.answer(action="resolve", id="00000002")
        self.now += 3600
        self.look()
        self.assertEqual(len(self.sent()), 1)

    def test_quiet_hours_and_switched_off(self):
        self.add()
        at = time.time()
        clock = lambda s: time.strftime("%H:%M", time.localtime(s))   # noqa: E731
        self.look(phone_alerts={"quiet_hours": f"{clock(at - 3600)}-{clock(at + 3600)}"})
        with mock.patch("plugins.error_watch._quiet", return_value=True):
            self.look()
        self.assertEqual(self.sent(), [])
        with mock.patch("plugins.error_watch._quiet", return_value=False):
            self.look(phone_alerts={"enabled": False})
        self.assertEqual(self.sent(), [])

    def test_an_app_away_keeps_its_place_and_hides_nobody(self):
        self.add()
        self.look()
        away, self.apps["west"] = self.apps["west"], self.dir      # a folder: cannot be opened as a file
        real = errors._run
        with mock.patch.object(errors, "_run", side_effect=lambda w, *a: (_ for _ in ()).throw(OSError()) if w == self.dir else real(w, *a)):
            self.add("crm", 9)
            self.now += 3600
            self.look()
        self.apps["west"] = away
        self.now += 3600
        self.look()
        self.assertEqual(len(self.sent()), 2)
        self.assertNotIn("west", self.sent()[1])

    def test_an_app_that_stays_unreadable_is_told_once(self):
        real = errors._run
        broken = mock.patch.object(errors, "_run", side_effect=lambda w, *a: (_ for _ in ()).throw(OSError())
                                   if w == self.apps["west"] else real(w, *a))
        with broken:
            for _ in range(10):
                self.look()
                self.now += 1800
        self.assertEqual(len(self.sent()), 1)
        self.assertIn("not readable", self.sent()[0])
        self.assertIn("west", self.sent()[0])
        self.look()                                     # readable again: nothing to say, and a new spell counts
        self.assertEqual(len(self.sent()), 1)

    def test_a_message_that_could_not_be_queued_is_told_later(self):
        self.add()
        with mock.patch("plugins.error_watch.discord_outbox.post", return_value=None):
            self.look()
        self.assertEqual(self.sent(), [])
        self.now += 60
        self.look()
        self.assertEqual(len(self.sent()), 1)

    def test_no_text_or_route_in_the_message(self):
        self.add(kind="Key\nError **x** @everyone")
        self.look()
        for bad in ("bad", "/api", "a.py", "@", "Error **"):
            self.assertNotIn(bad, self.sent()[0])


class Tool(Base):
    def test_list_show_resolve(self):
        self.assertEqual(self.answer(), "No open errors.")
        self.add(count=2)
        self.add("crm", 2, "TypeError")
        self.assertIn("2 open errors.", self.answer(action="list"))
        self.assertIn("west 00000001: KeyError at GET /api/x: bad <str> (2 times, last just now)", self.answer(app="west.spherein.space"))
        self.assertNotIn("TypeError", self.answer(app="west"))
        shown = self.answer(action="show", id="000000010")
        for part in ("Route: GET /api/x", "a.py:f:1", "build abc123", "State: open"):
            self.assertIn(part, shown)
        self.assertIn("No such error", self.answer(action="resolve"))
        self.assertIn("No such error", self.answer(action="resolve", id="all"))
        self.assertIn("more than one", self.answer(action="show", id="000000"))
        self.assertIn("Resolved 1 in crm", self.answer(action="resolve", app="crm", id="all"))
        self.assertNotIn("crm", self.answer())
        self.assertIn("State: resolved", self.answer(action="show", id="00000002"))
        self.assertIn("No error records for", self.answer(app="zzz"))
        self.assertIn("Unknown action", self.answer(action="drop"))

    def test_an_app_that_has_no_table_yet(self):
        self.apps = {"new": self.dir / "missing.db", "empty": self.dir / "empty.db"}
        self.sql(self.apps["empty"], "create table x (y)")
        self.assertEqual(self.answer(), "No open errors.")
        self.assertFalse((self.dir / "missing.db").exists())

    def test_database_swap(self):
        self.assertEqual(errors.database_url("postgresql://nova:p%2Fw@localhost:5432/nova?sslmode=verify-full&sslrootcert=C:/x/ca.crt", "west"),
                         "postgresql://nova:p%2Fw@localhost:5432/west?sslmode=verify-full&sslrootcert=C:/x/ca.crt")


@unittest.skipUnless(os.environ.get("ERRORS_TEST_PG"), "no throwaway server (ERRORS_TEST_PG)")
class Postgres(Base):
    def test_her_role_reads_and_resolves(self):
        """The server test/errors.test.js of the auth repo wrote to: database west, role nova."""
        url = throwaway_pg.refuse_live(os.environ["ERRORS_TEST_PG"], any_name=True)
        with throwaway_pg.connect(url) as conn:
            throwaway_pg.ask_server(conn)
        apps = {"west": "west", "other": "other"}
        found, failed = errors.read(apps, url, resolved=True)
        self.assertEqual((failed, found["other"]), ([], []))
        row = found["west"][0]
        errors.resolve(apps, url, "west", [row["fingerprint"]])
        found, _ = errors.read(apps, url)
        self.assertNotIn(row["fingerprint"], [r["fingerprint"] for r in found["west"]])
        self.assertEqual(errors.read({"x": "nope"}, url)[1], ["x"])


if __name__ == "__main__":
    unittest.main()
