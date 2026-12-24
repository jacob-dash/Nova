"""Trend alerts (app/trends.py through app/phone_alerts.py): early warnings from /healthz figures.
No network, no database: the monitor's HTTP client is a mock transport, Nova's store a stub."""
import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import httpx

from app import toolkit
from app.phone_alerts import Alerter
from app.trends import Trends, pick_health, signals


def app(ident, status="up", db=None, **more):
    entry = dict(id=ident, name=ident.title(), status=status, **more)
    if db is not None:
        entry["health"] = {"db": db}
    return entry


class Rig:
    def __init__(self, tmp, minute=12 * 60, **settings):
        self.now, self.minute, self.sent = 1_000.0, minute, []
        cfg = {"phone_alerts": {"startup_grace_seconds": 0, "after_seconds": 60, **settings}}
        self.alerter = Alerter(cfg, Path(tmp) / "alerts.json", send=lambda text, kind: self.sent.append((kind, text)),
                               clock=lambda: self.now, local_minute=lambda: self.minute)

    def look(self, apps, seconds=15, times=1, services=None):
        for _ in range(times):
            self.now += seconds
            self.alerter.observe(self.now, apps() if callable(apps) else apps, services)
            self.alerter.tick()

    def texts(self, kind="trend"):
        return [t for k, t in self.sent if k == kind]


class SignalTests(unittest.TestCase):
    def test_panel_and_nova_shapes(self):
        self.assertEqual(signals({"db": {"up": True, "pending": 3, "dropped": 0}}),
                         {"backlog": 3, "dropped": 0, "db_up": True})
        self.assertEqual(signals({"db": {"state": "down", "spooled": 12}}),
                         {"backlog": 12, "dropped": None, "db_up": False})
        self.assertIsNone(signals({"db": {"state": "off", "spooled": 0}})["db_up"])
        self.assertEqual(signals(None), {"backlog": None, "dropped": None, "db_up": None})
        self.assertIsNone(signals({"db": {"pending": True}})["backlog"])   # a bool is not a count

    def test_pick_health_keeps_only_the_watched_fields(self):
        body = {"ok": True, "db": {"up": True, "pending": 4, "dropped": 0, "url": "secret"},
                "build": {"commit": "0123456789abcdef", "dirty": False, "source": "git"}, "other": 1}
        self.assertEqual(pick_health(body), {"db": {"up": True, "pending": 4, "dropped": 0},
                                             "build": {"commit": "0123456789", "dirty": False}})
        self.assertEqual(pick_health([1]), {})


class TrendAlertTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_steady_figures_say_nothing(self):
        rig = Rig(self.tmp.name)
        rig.look([app("noo", db={"up": True, "pending": 0, "dropped": 0})], times=100)
        rig.look([app("noo", db={"up": True, "pending": 20, "dropped": 0})], times=100)   # busy but flat
        self.assertEqual(rig.sent, [])

    def test_growing_backlog_alerts_once_then_back_to_normal(self):
        rig = Rig(self.tmp.name)
        pending = iter(range(1, 10_000, 10))
        rig.look(lambda: [app("noo", db={"up": True, "pending": next(pending), "dropped": 0})], times=30)  # 7.5 min
        self.assertEqual(rig.sent, [])
        rig.look(lambda: [app("noo", db={"up": True, "pending": next(pending), "dropped": 0})], times=30)
        self.assertEqual(len(rig.texts()), 1)
        self.assertIn("**Noo is degraded:** write backlog growing", rig.texts()[0])
        rig.look([app("noo", db={"up": True, "pending": 0, "dropped": 0})], times=4)    # 60 s: not yet
        self.assertEqual(len(rig.texts()), 1)
        rig.look([app("noo", db={"up": True, "pending": 0, "dropped": 0})], times=10)
        self.assertEqual(len(rig.texts()), 2)
        self.assertIn("**Noo is back to normal**", rig.texts()[1])

    def test_backlog_that_drains_is_not_a_trend(self):
        rig = Rig(self.tmp.name)
        for _ in range(8):
            rig.look([app("orbi", db={"up": True, "pending": 400, "dropped": 0})], times=4)
            rig.look([app("orbi", db={"up": True, "pending": 0, "dropped": 0})])
        self.assertEqual(rig.sent, [])

    def test_backlog_over_the_threshold_alerts_at_once(self):
        rig = Rig(self.tmp.name, trend_backlog_max=1000)
        rig.look([app("noo", db={"up": True, "pending": 1500, "dropped": 0})])
        self.assertEqual(len(rig.texts()), 1)
        self.assertIn("write backlog high", rig.texts()[0])
        self.assertIn("backlog 1500", rig.texts()[0])

    def test_any_dropped_write_alerts_and_a_restart_resets_the_counter(self):
        rig = Rig(self.tmp.name)
        rig.look([app("noo", db={"up": False, "pending": 200000, "dropped": 7})])   # first look: baseline...
        self.assertNotIn("writes dropped", " ".join(rig.texts()))
        rig = Rig(self.tmp.name, trend_backlog_max=10**9)
        rig.look([app("noo", db={"up": True, "pending": 0, "dropped": 7})])
        rig.look([app("noo", db={"up": True, "pending": 0, "dropped": 0})])          # restarted: new baseline
        self.assertEqual(rig.sent, [])
        rig.look([app("noo", db={"up": True, "pending": 0, "dropped": 1})])
        self.assertEqual(len(rig.texts()), 1)
        self.assertIn("writes dropped", rig.texts()[0])
        self.assertIn("dropped 1 so far", rig.texts()[0])
        rig.look([app("noo", db={"up": True, "pending": 0, "dropped": 5})], times=5)   # same episode: no repeat
        self.assertEqual(len(rig.texts()), 1)

    def test_database_away_for_the_window(self):
        rig = Rig(self.tmp.name, trend_minutes=5)
        rig.look([app("nova", db={"state": "down", "spooled": 0})], times=19)   # 4m45s
        self.assertEqual(rig.sent, [])
        rig.look([app("nova", db={"state": "down", "spooled": 0})], times=2)
        self.assertEqual(len(rig.texts()), 1)
        self.assertIn("database unreachable", rig.texts()[0])
        rig.look([app("nova", db={"state": "up", "spooled": 0})], times=9)
        self.assertIn("back to normal", rig.texts()[-1])

    def test_a_short_database_blip_says_nothing(self):
        rig = Rig(self.tmp.name)
        for _ in range(5):
            rig.look([app("nova", db={"state": "down", "spooled": 0})], times=20)
            rig.look([app("nova", db={"state": "up", "spooled": 0})])
        self.assertEqual(rig.sent, [])

    def test_skip_and_alert_false_silence_trends(self):
        rig = Rig(self.tmp.name, skip=["noo"], trend_backlog_max=10)
        rig.look([app("noo", db={"up": True, "pending": 50})], times=3)
        rig.look([app("orbi", db={"up": True, "pending": 50})], times=3, services={"orbi": {"alert": False}})
        self.assertEqual(rig.sent, [])

    def test_trends_can_be_switched_off(self):
        rig = Rig(self.tmp.name, trends=False, trend_backlog_max=10)
        rig.look([app("noo", db={"up": True, "pending": 50})], times=3)
        self.assertEqual(rig.sent, [])

    def test_quiet_hours_hold_trend_news(self):
        rig = Rig(self.tmp.name, minute=3 * 60, quiet_hours="00:30-08:00", trend_backlog_max=10)
        rig.look([app("noo", db={"up": True, "pending": 50})])
        self.assertEqual(rig.sent, [])
        rig.minute = 9 * 60
        rig.look([app("noo", db={"up": True, "pending": 50})])
        self.assertEqual(rig.sent[0][0], "digest")
        self.assertIn("write backlog high", rig.sent[0][1])

    def test_a_service_without_figures_never_alerts(self):
        rig = Rig(self.tmp.name)
        rig.look([app("music"), app("west", health={"build": {"commit": "abc", "dirty": True}})], times=100)
        self.assertEqual(rig.sent, [])

    def test_settings_come_from_phone_alerts(self):
        trends = Trends({"trend_minutes": "3", "trend_min_growth": None, "unrelated": 1})
        self.assertEqual(trends.num("trend_minutes"), 3)
        self.assertEqual(trends.num("trend_min_growth"), 50)
        self.assertNotIn("unrelated", trends.opt)


class MonitorKeepsHealthTests(unittest.TestCase):
    """The monitor keeps the watched figures from the answer it already has: one request per look."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        from app.dashboard import Monitor
        self.monitor = Monitor({"phone_alerts_state": str(Path(self.tmp.name) / "a.json"),
                                "service_repair_state": str(Path(self.tmp.name) / "r.json"),
                                "dashboard_history": str(Path(self.tmp.name) / "h.json")})

    def test_simple_check_keeps_db_and_build(self):
        calls = []

        def answer(request):
            calls.append(request.url.path)
            return httpx.Response(200, json={"ok": True, "db": {"up": False, "pending": 12, "dropped": 0},
                                             "build": {"commit": "fedcba9876543210", "dirty": True}})

        async def go():
            async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
                return await self.monitor.simple(client, {"id": "noo", "name": "noo", "kind": "http",
                                                          "url": "http://127.0.0.1:8080", "health_path": "/healthz"})
        result = asyncio.run(go())
        self.assertEqual(calls, ["/healthz"])
        self.assertEqual(result["status"], "up")
        self.assertEqual(result["health"]["db"], {"up": False, "pending": 12, "dropped": 0})
        self.assertEqual(result["data"]["build"], {"commit": "fedcba9876", "dirty": True})

    def test_nova_reads_her_own_store_in_process(self):
        from app import dashboard
        store = mock.Mock()
        store.status.return_value = {"state": "down", "ready": True, "spooled": 9, "queued": 1}
        with mock.patch.object(toolkit.ctx, "memory", store):
            body = dashboard.own_health()
        self.assertEqual(body["db"], {"state": "down", "ready": True, "spooled": 9})
        self.assertIn("commit", body["build"])
        with mock.patch.object(toolkit.ctx, "memory", None):
            self.assertNotIn("db", dashboard.own_health())


if __name__ == "__main__":
    unittest.main()
