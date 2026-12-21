"""Restart (flapping) alerts (app/trends.py through app/phone_alerts.py): sphere-metrics' /healthz lists the
sphere-run apps that exited 3+ times in 10 minutes under "flapping"; Nova DMs once per episode.
No network, no database: Nova's store is a stub through the same rig as tests.test_trend_alerts."""
import tempfile
import unittest
from pathlib import Path

from app.phone_alerts import Alerter
from app.trends import pick_health


def metrics(flapping, status="up"):
    return {"id": "metrics", "name": "Metrics", "status": status, "health": {"flapping": flapping}}


def flap(ident="crm", n=4, code=1, by="exit"):
    return {"id": ident, "restarts_10m": n, "last_code": code, "by": by}


class Rig:
    def __init__(self, tmp, **settings):
        self.now, self.sent = 1_000.0, []
        cfg = {"phone_alerts": {"startup_grace_seconds": 0, "after_seconds": 60, **settings}}
        self.alerter = Alerter(cfg, Path(tmp) / "alerts.json", send=lambda text, kind: self.sent.append((kind, text)),
                               clock=lambda: self.now, local_minute=lambda: 12 * 60)

    def look(self, apps, seconds=15, times=1, services=None):
        for _ in range(times):
            self.now += seconds
            self.alerter.observe(self.now, apps, services)
            self.alerter.tick()

    def texts(self):
        return [t for k, t in self.sent if k == "trend"]


class PickTests(unittest.TestCase):
    def test_keeps_a_clean_flapping_list(self):
        body = {"ok": True, "flapping": [flap(), {"id": "Bad Name!", "restarts_10m": 3},
                                         {"id": "jobs", "restarts_10m": "x"}, "junk",
                                         flap("translate", 5, None, "health"), flap("odd", 3, 2, "<script>")]}
        self.assertEqual(pick_health(body)["flapping"], [
            {"id": "crm", "restarts_10m": 4, "last_code": 1, "by": "exit"},
            {"id": "translate", "restarts_10m": 5, "last_code": None, "by": "health"},
            {"id": "odd", "restarts_10m": 3, "last_code": 2, "by": None},
        ])
        self.assertNotIn("flapping", pick_health({"ok": True}))
        self.assertEqual(pick_health({"flapping": []}), {"flapping": []})


class RestartAlertTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.rig = Rig(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_flapping_app_alerts_once_then_stable_again(self):
        self.rig.look([metrics([flap()])], times=5)
        self.assertEqual(self.rig.texts(), ["**crm keeps restarting:** 4 restarts in 10 minutes (last exit code 1)"])
        self.rig.look([metrics([])], times=4)       # 60 s quiet: not yet
        self.assertEqual(len(self.rig.texts()), 1)
        self.rig.look([metrics([])], times=6)
        self.assertEqual(self.rig.texts()[1:], ["**crm is stable again** (no more restarts)"])

    def test_health_kill_is_named(self):
        self.rig.look([metrics([flap("translate", 3, 1, "health")])])
        self.assertEqual(self.rig.texts(), ["**translate keeps restarting:** 3 restarts in 10 minutes "
                                            "(killed after failed health checks)"])

    def test_metrics_not_answering_keeps_the_episode(self):
        self.rig.look([metrics([flap()])])
        self.rig.look([{"id": "metrics", "name": "Metrics", "status": "down"}], times=20)
        self.assertEqual(len(self.rig.texts()), 1, "no false 'stable again' while nobody reports")

    def test_skip_silences_an_app(self):
        rig = Rig(self.tmp.name, skip=["crm"])
        rig.look([metrics([flap()])], times=3)
        self.assertEqual(rig.texts(), [])

    def test_trends_off_silences_restarts_too(self):
        rig = Rig(self.tmp.name, trends=False)
        rig.look([metrics([flap()])], times=3)
        self.assertEqual(rig.texts(), [])


if __name__ == "__main__":
    unittest.main()
