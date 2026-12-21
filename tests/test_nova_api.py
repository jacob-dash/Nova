"""Nova's part of api.spherein.space (`/v1/nova/*`): the gateway calls a short list of her GETs
with an assertion whose amr is ["api"] (an API key's owner, no security key), and reads them.

- The gate lets that assertion through on API_ROUTES only (GET/HEAD); everything else still
  needs a security-key sign-in (web_require_amr), and sockets never take it.
- /api/status says whether she is busy and how many messages wait, and which model talks.
- /api/usage adds this month's totals beside today's and all time's."""
import asyncio
import time
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from fastapi.testclient import TestClient

from app import weblogin
from tests import test_weblogin as tw
from tests.test_weblogin import HOST, PORT, Scoped, make


ALLOWED = ("/api/status", "/api/usage", "/api/plan-usage", "/api/t3/jobs", "/api/schedule", "/api/brief/text")


def make_api_app():
    gate, app = make()
    for path in ALLOWED[1:] + ("/api/brief", "/api/memory", "/api/t3/jobs/abc", "/api/models", "/api/whois"):
        app.add_api_route(path, (lambda p=path: (lambda: {"path": p}))(), methods=["GET"])
    for path in ("/api/schedule/reminders", "/api/t3/jobs/new", "/api/status"):
        app.add_api_route(path, (lambda p=path: (lambda: {"posted": p}))(), methods=["POST"])
    return gate, app


class ApiGateTest(unittest.TestCase):
    # test_weblogin's helpers (a throwaway signing key, mint, socket), not its tests
    mint, socket, tearDown = tw.GateTest.mint, tw.GateTest.socket, tw.GateTest.tearDown

    def setUp(self):
        tw.GateTest.setUp(self)
        self.gate, app = make_api_app()
        self.app = Scoped(app, PORT)

    def get(self, path, amr=("api",), method="GET", **kw):
        return TestClient(self.app, base_url=f"https://{HOST}").request(
            method, path, headers={"x-sphere-auth": self.mint(amr=amr, **kw)}, follow_redirects=False)

    def test_the_listed_gets_take_an_api_key(self):
        self.assertEqual(tuple(weblogin.API_ROUTES), ALLOWED)
        for path in ALLOWED:
            self.assertEqual(self.get(path).status_code, 200, path)
            self.assertNotEqual(self.get(path, method="HEAD").status_code, 401, path)   # past the gate
        # the gateway adds its own query (days, hours, refresh=0); the path is what is checked
        self.assertEqual(self.get("/api/schedule?days=7").status_code, 200)
        self.assertEqual(self.get("/api/brief/text?refresh=0&view=0").status_code, 200)

    def test_nothing_else_takes_it(self):
        for path in ("/", "/api/brief", "/api/memory", "/api/t3/jobs/abc", "/api/models", "/api/whois",
                     "/api/status/", "/API/status", "/api/statusx", "/api/weblogin", "/mcp", "/mcp/lookups"):
            self.assertIn(self.get(path).status_code, (401, 404), path)
        self.assertEqual(self.get("/login").headers["location"], weblogin.PORTAL_LOGIN)   # not signed in
        # writes are never listed, not even for a write key
        for path in ("/api/schedule/reminders", "/api/t3/jobs/new", "/api/status"):
            for amr in (("api",), ("api", "write")):
                self.assertEqual(self.get(path, amr=amr, method="POST").status_code, 401, (path, amr))
        # an api assertion that also says hwk is still an API call: only the list
        self.assertEqual(self.get("/api/memory", amr=("api", "hwk")).status_code, 401)
        self.assertEqual(self.get("/api/status", amr=("api", "hwk")).status_code, 200)

    def test_the_rest_of_the_checks_still_hold(self):
        self.assertEqual(self.get("/api/status", sub=999).status_code, 401)          # not her owner
        self.assertEqual(self.get("/api/status", host="other.example.com").status_code, 401)
        self.assertEqual(self.get("/api/status", amr=("api", "guest")).status_code, 401)
        self.assertEqual(self.get("/api/status", exp=-60).status_code, 401)
        with self.assertRaises(Exception):
            with self.socket(TestClient(self.app), token=self.mint(amr=["api"])):
                pass
        # a security-key session is unchanged: everything, sockets too
        self.assertEqual(self.get("/api/memory", amr=("hwk",)).status_code, 200)
        self.assertEqual(self.get("/api/schedule/reminders", amr=("hwk",), method="POST").status_code, 200)

    def test_web_require_amr_off_does_not_open_more_to_api(self):
        self.gate.require_amr = set()
        try:
            self.assertEqual(self.get("/api/memory").status_code, 401)
            self.assertEqual(self.get("/api/status").status_code, 200)
        finally:
            self.gate.require_amr = {"hwk"}


class StatusAndUsageTest(unittest.TestCase):
    def test_status_says_busy_and_waiting(self):
        from app import server
        quiet = asyncio.run(server.status())
        self.assertEqual((quiet["busy"], quiet["waiting"]), (False, 0))
        self.assertIsInstance(quiet["model"], str)
        session = mock.Mock(waiting=[{}, {}], web=False)
        session.running.return_value = True
        with mock.patch.object(server, "sessions", [session]):
            busy = asyncio.run(server.status())
        self.assertEqual((busy["busy"], busy["waiting"]), (True, 2))

    def test_usage_has_this_month(self):
        from app import server
        with mock.patch.object(server.memory, "usage_month", return_value={"calls": 3, "cost": 1.5}, create=True):
            out = asyncio.run(server.usage())
        self.assertEqual(out["month"], {"calls": 3, "cost": 1.5})
        self.assertIn("today", out)
        with mock.patch.object(server.memory, "usage_month", side_effect=RuntimeError("down"), create=True):
            self.assertIsNone(asyncio.run(server.usage())["month"])


class UsageMonthTest(unittest.TestCase):
    def test_month_counts_rows_in_the_database_and_in_ram(self):
        from app.memory import Memory
        with TemporaryDirectory() as folder:
            memory = Memory(Path(folder) / "memory.db")
            if not memory.db.ready:
                self.skipTest("no test database")
            now = time.time()
            month = datetime.combine(datetime.now().date().replace(day=1), datetime.min.time()).timestamp()
            cut = now - 2 * 86400
            last_month, this_month = month - 3600, max(month, cut - 3 * 3600) + 60
            with memory.db.connection() as conn:
                for i, (ts, cost) in enumerate(((last_month, 1.0), (this_month, 2.0))):
                    if ts < cut:   # older than the RAM window: only in the database
                        conn.execute("INSERT INTO usage(id,ts,model,input,output,cache_write,cache_read,cost,covered) "
                                     "VALUES(%s,to_timestamp(%s),'m',10,5,0,0,%s,NULL)", (900000 + i, ts, cost))
                conn.commit()
            with memory.lock:
                memory.mem["usage_cut"] = cut
                memory.mem["usage_recent"] = [(now - 60, 100, 50, 0, 0, 0.25, None)]
            in_db = 2.0 if this_month < cut else 0.0
            got = memory.usage_month()
            self.assertAlmostEqual(got["cost"], in_db + 0.25)
            self.assertEqual(got["calls"], (1 if in_db else 0) + 1)
            self.assertEqual(got["month"], datetime.fromtimestamp(month).strftime("%Y-%m"))
            # the database part is read once per month and RAM window, not on every call
            with mock.patch.object(memory.db, "query", side_effect=AssertionError("asked again")):
                self.assertAlmostEqual(memory.usage_month()["cost"], in_db + 0.25)


if __name__ == "__main__":
    unittest.main()
