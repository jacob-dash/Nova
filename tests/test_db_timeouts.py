"""migrate() waits for another process that is migrating, past the role's lock_timeout (Review 09: the
nova role has lock_timeout 5 s). 500 ms set on the session stands in for the role's value, so the test
changes no role. Throwaway server and schema (tests/__init__.py); skipped without one."""
import os
import threading
import time
import unittest

from app import db as dbm

URL = dbm.read_url()


def reachable():
    if not URL or dbm.psycopg is None:
        return False
    try:
        dbm.open_connection(URL).close()
        return True
    except Exception:
        return False


@unittest.skipUnless(reachable(), "no throwaway PostgreSQL (SPHERE_TEST_PG_URL)")
class MigrateWaitsPastLockTimeout(unittest.TestCase):
    def test_second_migrator_waits_for_the_first(self):
        schema = f"{os.environ['NOVA_PG_SCHEMA']}_mig_{int(time.time() * 1000)}"
        conn = dbm.open_connection(URL, schema)
        holder = dbm.open_connection(URL)
        try:
            conn.execute("SET lock_timeout = '500ms'")
            tx = holder.transaction()
            tx.__enter__()
            holder.execute("SELECT pg_advisory_xact_lock(%s)", (dbm.LOCK_KEY,))
            done = threading.Timer(1.5, lambda: tx.__exit__(None, None, None))
            done.start()
            t0 = time.time()
            dbm.migrate(conn)
            self.assertGreaterEqual(time.time() - t0, 1.2, "it waited for the other migrator")
            done.join()
            self.assertEqual(conn.execute("SHOW lock_timeout").fetchone()[0], "500ms",
                             "SET LOCAL ended with the transaction")
        finally:
            holder.close()
            conn.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
            conn.close()


if __name__ == "__main__":
    unittest.main()
