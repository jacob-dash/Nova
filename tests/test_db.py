"""app/db.py against a throwaway PostgreSQL (SPHERE_TEST_PG_URL, see tests/__init__.py): the first load,
the spool while the database is down and its replay, ids made before the first load, a refused
write not blocking the rest, and the one-time SQLite import being safe to run twice.
Skipped without one: python tests/pg_server.py tests.test_db starts it."""
import json
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path

from app import db as dbm
from app import pg_import

URL = dbm.read_url()


def reachable():
    if not URL or dbm.psycopg is None:
        return False
    try:
        dbm.open_connection(URL).close()
        return True
    except Exception:
        return False


ONLINE = reachable()
DOWN_URL = "postgresql://nova:x@127.0.0.1:1/nova_test?connect_timeout=1"


def wait(predicate, seconds=30):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def schema_name(tag):
    return f"{os.environ['NOVA_PG_SCHEMA']}_{tag}_{int(time.time() * 1000) % 10**8}"


@unittest.skipUnless(ONLINE, "no throwaway PostgreSQL (SPHERE_TEST_PG_URL)")
class DatabaseTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.folder = Path(self.temp.name)
        self.made = []

    def tearDown(self):
        for d in self.made:
            d.close()
        self.temp.cleanup()

    def make(self, url, tag, **kw):
        d = dbm.Database(self.folder, url, schema_name(tag), ephemeral=True, **kw)
        dbm._ephemeral.append(d)
        self.made.append(d)
        return d

    def test_outage_spools_in_order_and_replays_when_back(self):
        d = self.make(DOWN_URL, "spool")
        self.assertTrue(wait(lambda: d.state == "down", 10))
        self.assertFalse(d.ready)
        store = dbm.DocStore.__new__(dbm.DocStore)
        store.db, store.name = d, "tasks"
        store.put("a", {"n": 1})
        store.put("a", {"n": 2})                       # the later write must win after the replay
        store.put("b", {"n": 3})
        store.delete("b")
        self.assertEqual(store.get("a"), {"n": 2})   # read your writes while down
        self.assertEqual(d.status()["spooled"], 4)
        self.assertTrue(d.spool.exists())
        d.url = URL                                   # PostgreSQL is back
        self.assertTrue(wait(lambda: d.ready and d.state == "up", 40), d.status())
        self.assertFalse(d.spool.exists())
        self.assertEqual(store.get("a"), {"n": 2})
        self.assertIsNone(store.get("b"))
        rows = d.query("SELECT id, body FROM docs WHERE store='tasks'")
        self.assertEqual(rows, [("a", {"n": 2})])

    def test_writes_after_the_load_go_straight_through(self):
        d = self.make(URL, "live")
        self.assertTrue(wait(lambda: d.ready, 20))
        d.submit("meta", "k", "v1")
        d.submit("meta", "k", "v2")
        self.assertTrue(d.flush())
        self.assertEqual(d.query("SELECT value FROM meta WHERE key='k'"), [("v2",)])
        self.assertFalse(d.spool.exists())

    def test_message_ids_made_before_the_first_load_stay_above_the_counted_ones(self):
        d = self.make(DOWN_URL, "ids")
        self.assertTrue(wait(lambda: d.state == "down", 10))
        early = d.next_id("max_msg")
        self.assertGreater(early, 10**12)            # milliseconds: above anything counted
        d.submit("msg", early, time.time(), "user", "said while down", json.dumps({"role": "user", "content": "x"}))
        d.url = URL
        self.assertTrue(wait(lambda: d.ready, 40))
        self.assertEqual(d.mem["max_msg"], early)
        self.assertEqual(d.next_id("max_msg"), early + 1)
        self.assertEqual([r[0] for r in d.mem["rows"]], [early])

    def test_a_refused_write_does_not_block_the_ones_after_it(self):
        d = self.make(URL, "reject")
        self.assertTrue(wait(lambda: d.ready, 20))
        d.submit("doc", "s", "bad", time.time(), "{not json")
        d.submit("doc", "s", "good", time.time(), json.dumps({"ok": True}))
        self.assertTrue(d.flush())
        time.sleep(0.2)
        self.assertEqual(d.query("SELECT id FROM docs WHERE store='s'"), [("good",)])
        self.assertIn("bad", d.rejected.read_text(encoding="utf-8"))

    def test_nul_characters_are_dropped_not_refused(self):
        d = self.make(URL, "nul")
        self.assertTrue(wait(lambda: d.ready, 20))
        d.submit("doc", "s", "n", time.time(), dbm.dumps({"text": "a\x00b"}))
        self.assertTrue(d.flush())
        self.assertEqual(d.query("SELECT body->>'text' FROM docs WHERE id='n'"), [("ab",)])

    def test_sqlite_import_checks_renames_and_is_safe_twice(self):
        src = sqlite3.connect(self.folder / "memory.db")
        src.executescript("""
            CREATE TABLE messages(id INTEGER PRIMARY KEY, ts REAL, role TEXT, content TEXT, raw TEXT);
            CREATE TABLE facts(id INTEGER PRIMARY KEY, ts REAL, text TEXT, pinned INTEGER);
            CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
            CREATE TABLE usage(id INTEGER PRIMARY KEY, ts REAL, model TEXT, input INT, output INT,
                               cache_write INT, cache_read INT, cost REAL, covered REAL);
        """)
        src.execute("INSERT INTO messages VALUES(1, 1.5, 'user', 'hello', '{\"role\":\"user\",\"content\":\"hello\"}')")
        src.execute("INSERT INTO messages VALUES(2, 2.5, 'assistant', 'hi', 'not json')")
        src.execute("INSERT INTO facts VALUES(7, 1.0, 'likes tea', 1)")
        src.execute("INSERT INTO meta VALUES('summary', 'old summary')")
        src.execute("INSERT INTO usage VALUES(3, 1.0, 'm', 1, 2, 0, 0, NULL, NULL)")
        src.commit()
        src.close()
        backup = (self.folder / "memory.db").read_bytes()
        d = self.make(URL, "import", import_legacy=True)
        self.assertTrue(wait(lambda: d.ready, 30), d.status())
        self.assertEqual(d.imported["moved"], ["memory"])
        self.assertTrue((self.folder / "memory.before-postgres.db").exists())
        self.assertFalse((self.folder / "memory.db").exists())
        self.assertEqual(d.mem["summary"], "old summary")
        self.assertEqual(sorted(d.mem["facts"]), [7])
        self.assertEqual(d.mem["max_msg"], 2)
        # Again, from the same file: nothing is added twice.
        (self.folder / "memory.db").write_bytes(backup)
        with d.connection() as conn:
            report = pg_import.run(conn, self.folder)
        self.assertEqual(report["failed"], [])
        self.assertEqual(d.query("SELECT count(*) FROM messages"), [(2,)])
        self.assertEqual(d.query("SELECT count(*) FROM usage"), [(1,)])


if __name__ == "__main__":
    unittest.main()
