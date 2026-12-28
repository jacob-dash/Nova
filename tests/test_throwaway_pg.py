"""Tests never reach the live PostgreSQL (app/throwaway_pg.py). On 2026-12-27 the live server held 34 schemas that
cut-off runs had left: a run took her live connection string and only the schema was throwaway.

The addresses here are made up. The Cleared tests need a server: python tests/pg_server.py tests.test_throwaway_pg"""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app import db, ops_watch, throwaway_pg

ROOT = Path(__file__).resolve().parent.parent
LIVE = [
    "postgresql://nova:hunter2@localhost:5432/nova?sslmode=verify-full&sslrootcert=C:/x/ca.crt",   # privacy-guard: allow (made-up)
    "postgresql://nova:hunter2@127.0.0.1:6432/nova",                    # the pooler
    "postgresql://nova:hunter2@localhost:5432/nova_test",               # a test name on the live server
    "postgresql://nova:hunter2@127.0.0.1:05432/nova_test",
    "postgresql://nova:hunter2@localhost/nova_test",                    # the default port
    "postgresql://nova:hunter2@127.0.0.1:55432/nova",                   # a tunnel to the live database
    "postgresql://nova:hunter2@127.0.0.1:55432",
    "postgresql://nova:hunter2@pg-rw.sphere-data.svc.cluster.local:55432/nova_test",
    "postgresql://nova:hunter2@10.77.0.1:55432/nova_test",
    "postgresql://nova:hunter2@127.0.0.1:55432/nova_test?host=10.77.0.1",
    "postgresql://nova:hunter2@127.0.0.1:55432/nova_test?hostaddr=10.77.0.1",
    "postgresql://nova:hunter2@127.0.0.1:55432/nova_test?port=5432",
    "postgresql://nova:hunter2@127.0.0.1:55432/nova_test?dbname=nova",
    "postgresql://nova:hunter2@127.0.0.1:55432,127.0.0.1:5432/nova_test",
    "host=localhost port=5432 dbname=nova_test user=nova password=hunter2",
    "service=nova port=55432 host=127.0.0.1 dbname=nova_test password=hunter2",
    "postgresql:///nova_test?password=hunter2",
    "hunter2 is not an address",
]
FREE = [
    "postgresql://postgres:x@127.0.0.1:55432/nova_test",
    "postgres://postgres:x@localhost:5433/Test",
    "host=127.0.0.1 port=55432 dbname=nova_test user=postgres password=x",
]


def python(code, **env):
    env = {k: v for k, v in {**os.environ, **env}.items() if v is not None}
    return subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)


@unittest.skipUnless(db.psycopg, "psycopg is not installed")
class Refused(unittest.TestCase):
    def test_addresses_that_could_be_live(self):
        for address in LIVE:
            with self.subTest(address), self.assertRaises(throwaway_pg.LiveDatabase) as caught:
                throwaway_pg.refuse_live(address)
            self.assertNotIn("hunter2", str(caught.exception))
            self.assertIsNone(caught.exception.__cause__)

    def test_throwaway_addresses(self):
        for address in FREE:
            with self.subTest(address):
                self.assertEqual(throwaway_pg.refuse_live(address), address)

    def test_the_run_ends_with_one_clear_line(self):
        done = python("import tests; print('went on')", SPHERE_TEST_PG_URL=LIVE[0])
        self.assertEqual(done.returncode, 1)
        self.assertEqual(done.stdout, "")
        self.assertTrue(done.stderr.startswith("tests: refused localhost:5432/nova:"), done.stderr)
        self.assertIn("Tests never run on the live database", done.stderr)
        self.assertNotIn("hunter2", done.stderr)
        self.assertNotIn("Traceback", done.stderr)

    def test_a_connection_is_refused_before_it_is_made(self):
        with mock.patch.object(db.psycopg, "connect") as connect:
            for schema in ("public", "nova_test_x"):
                with self.assertRaises(throwaway_pg.LiveDatabase):
                    db.open_connection(LIVE[0], schema)
            with mock.patch.dict(os.environ):          # a throwaway schema outside a test run
                del os.environ["NOVA_PG_SCHEMA"]
                with self.assertRaises(throwaway_pg.LiveDatabase):
                    db.open_connection(LIVE[0], "nova_test_x")
        connect.assert_not_called()

    def test_the_server_is_asked_too(self):
        conn = mock.MagicMock()
        conn.closed = False
        conn.execute.return_value.fetchone.return_value = (1,)     # the operator's role is there: the live cluster
        with mock.patch.object(db.psycopg, "connect", return_value=conn), self.assertRaises(throwaway_pg.LiveDatabase):
            db.open_connection("postgresql://nova:x@127.0.0.1:55499/nova_test", "nova_test_x")
        self.assertEqual(conn.execute.call_count, 1)               # nothing was made
        conn.close.assert_called()

    def test_a_check_that_fails_counts_as_a_no(self):
        address = "postgresql://nova:x@127.0.0.1:55498/nova_test"
        for error in (db.psycopg.errors.InsufficientPrivilege("no rights"), db.psycopg.OperationalError("gone")):
            conn = mock.MagicMock()
            conn.execute.side_effect = error
            with mock.patch.object(db.psycopg, "connect", return_value=conn), self.assertRaises(type(error)):
                db.open_connection(address, "nova_test_x")
            self.assertEqual(conn.execute.call_count, 1)
            self.assertFalse(throwaway_pg.held(address))

    def test_the_clean_up_at_the_end_skips_a_server_that_was_not_checked(self):
        with mock.patch.dict(os.environ, {throwaway_pg.ENV: "postgresql://nova:x@127.0.0.1:55497/nova_test"}), \
                mock.patch.object(db, "_ephemeral", [mock.MagicMock(schema="nova_test_x")]), \
                mock.patch.object(db.psycopg, "connect") as connect:
            db._drop_test_schemas()
        connect.assert_not_called()


class NeverHerOwnAddress(unittest.TestCase):
    """Port 1 stands in for her connection string: nothing listens there."""
    HERS = "postgresql://nova:x@127.0.0.1:1/nova"

    def test_a_test_run_does_not_read_it(self):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "nova.env"
            file.write_text(f"DATABASE_URL={self.HERS}\n")
            with mock.patch.dict(os.environ, {"NOVA_DATABASE_URL": self.HERS, "NOVA_PG_ENV": str(file)}):
                os.environ.pop(throwaway_pg.ENV, None)
                self.assertIsNone(db.read_url())
                del os.environ["NOVA_DATABASE_URL"]
                self.assertIsNone(db.read_url())
                del os.environ["NOVA_PG_SCHEMA"]
                self.assertEqual(db.read_url(), self.HERS)      # and she herself still does

    def test_another_data_folder_never_gets_it(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {"NOVA_DATABASE_URL": self.HERS}):
            os.environ.pop(throwaway_pg.ENV, None)
            del os.environ["NOVA_PG_SCHEMA"]
            opened = db.database(folder)
            try:
                self.assertEqual((opened.url, opened.state), (None, "off"))
            finally:
                db.forget(folder)

    def test_the_gateways_records_are_not_read(self):
        self.assertIsNone(ops_watch.read_url())


@unittest.skipUnless(os.environ.get(throwaway_pg.ENV), "no throwaway PostgreSQL (SPHERE_TEST_PG_URL)")
class Cleared(unittest.TestCase):
    MAKE = ("import os, sys, tests\nfrom app import db, throwaway_pg\n"
            "conn = db.open_connection(throwaway_pg.url(), os.environ['NOVA_PG_SCHEMA'])\nconn.execute('CREATE TABLE t(x int)')\n"
            "print('made', flush=True)\n")

    def there(self, schema):
        with throwaway_pg.connect(throwaway_pg.url()) as conn:
            return conn.execute("SELECT count(*) FROM pg_namespace WHERE nspname = %s", (schema,)).fetchone()[0] == 1

    def clear(self):
        """What the start of any later run does."""
        with throwaway_pg.connect(throwaway_pg.url()) as conn:
            return throwaway_pg.sweep(conn, 0)

    def test_what_a_cut_off_run_left_goes_and_a_running_ones_stays(self):
        gone, running, foreign = (f"nova_test_{os.getpid()}_{n}" for n in ("gone", "running", "foreign"))
        done = python(self.MAKE + "os._exit(9)", NOVA_PG_SCHEMA=gone)
        self.assertEqual((done.returncode, done.stdout.strip()), (9, "made"), done.stderr)
        alive = subprocess.Popen([sys.executable, "-c", self.MAKE + "sys.stdin.read()"], cwd=ROOT, text=True,
                                 env={**os.environ, "NOVA_PG_SCHEMA": running}, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        try:
            self.assertEqual(alive.stdout.readline().strip(), "made")
            with throwaway_pg.connect(throwaway_pg.url()) as conn:
                conn.execute(f'CREATE SCHEMA "{foreign}"')       # no mark: not ours to drop, whatever its name
            for _ in range(100):                                 # the server notices a dead client a moment later
                self.clear()
                if not self.there(gone):
                    break
            self.assertFalse(self.there(gone))
            self.assertTrue(self.there(running))
            self.assertTrue(self.there(foreign))
        finally:
            alive.kill()
            alive.communicate()
            with throwaway_pg.connect(throwaway_pg.url()) as conn:
                conn.execute(f'DROP SCHEMA IF EXISTS "{foreign}" CASCADE')

    def test_a_run_that_ends_by_itself_leaves_nothing(self):
        schema = f"nova_test_{os.getpid()}_whole"
        done = python("import tests\nfrom app import db\nd = db.database()\nassert d.ready, d.status()\nprint(d.schema)", NOVA_PG_SCHEMA=schema)
        self.assertEqual(done.stdout.strip(), schema, done.stderr)
        self.assertFalse(self.there(schema))


if __name__ == "__main__":
    unittest.main()
