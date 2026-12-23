"""The route phone alerts take (app/bridge_watch.py): the owner is told when the fallback bridge
runs, and the outside heartbeat stops when nothing could reach them. No process, network or live
folder: which bridge runs is given, and the outbox is a temporary one."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import bridge_watch, discord_outbox
from app.phone_alerts import Alerter

URL = "https://hc-ping.com/abc"


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.data = Path(tmp.name)
        self.kind, self.now, self.sent = "full", 1_000_000.0, []

    def watch(self):
        return bridge_watch.BridgeWatch(self.data, kind=lambda: self.kind)

    def alerter(self, watch=None, **settings):
        cfg = {"phone_alerts": {"startup_grace_seconds": 0, "heartbeat_url": URL, **settings}}
        return Alerter(cfg, self.data / "alerts.json", send=lambda text, kind: self.sent.append(text),
                       clock=lambda: self.now, local_minute=lambda: 12 * 60, bridge=watch or self.watch())

    def look(self, alerter, seconds, step=15):
        for _ in range(int(seconds / step)):
            self.now += step
            alerter.observe(self.now, [])

    def queue(self, at):
        with patch.object(discord_outbox.time, "time", lambda: at):
            return discord_outbox.post("something went down", "alert", data_dir=self.data)


class FallbackTests(Base):
    def test_the_fallback_is_told_once_and_the_return_once(self):
        a = self.alerter()
        self.look(a, 300)
        self.assertEqual(self.sent, [])
        self.kind = "fallback"
        self.look(a, 90)
        self.assertEqual(self.sent, [], "a change-over is not news yet")
        self.look(a, 900)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("backup Discord bridge", self.sent[0])
        self.kind = "full"
        self.look(a, 300)
        self.assertEqual(len(self.sent), 2)
        self.assertIn("full Discord bridge is back", self.sent[1])

    def test_a_restart_does_not_tell_it_again(self):
        self.kind = "fallback"
        self.look(self.alerter(), 600)
        self.assertEqual(len(self.sent), 1)
        again = self.alerter()
        self.look(again, 600)
        self.assertEqual(len(self.sent), 1)
        self.kind = "full"
        self.look(again, 300)
        self.assertEqual(len(self.sent), 2, "but the return still is")

    def test_the_process_is_looked_up_once_a_minute_not_every_sample(self):
        looks = []
        watch = bridge_watch.BridgeWatch(self.data, kind=lambda: looks.append(1) or "full")
        self.look(self.alerter(watch), 600)
        self.assertLessEqual(len(looks), 11)


class HeartbeatTests(Base):
    def test_pings_while_alerts_can_get_out(self):
        a = self.alerter()
        self.look(a, 600)
        self.assertEqual(a.heartbeat_due(self.now), URL)

    def test_an_alert_stuck_in_the_outbox_holds_the_ping_until_it_is_posted(self):
        a = self.alerter()
        self.look(a, 600)
        file = self.queue(self.now)
        self.assertEqual(a.heartbeat_due(self.now), URL, "just queued: the bridge has not looked yet")
        self.look(a, 400)
        self.assertIsNone(a.heartbeat_due(self.now))
        file.unlink()
        self.assertEqual(a.heartbeat_due(self.now), URL, "posted: pings again at once")

    def test_no_bridge_for_a_while_holds_the_ping_a_restart_of_it_does_not(self):
        a = self.alerter()
        self.look(a, 600)
        self.kind = "none"
        self.look(a, 120)
        self.assertEqual(a.heartbeat_due(self.now), URL)
        self.look(a, 400)
        self.assertIsNone(a.heartbeat_due(self.now))
        self.kind = "full"
        self.look(a, 120)
        self.assertEqual(a.heartbeat_due(self.now), URL)

    def test_not_knowing_which_bridge_runs_holds_nothing(self):
        self.kind = "unknown"
        a = self.alerter()
        self.look(a, 1200)
        self.assertEqual(a.heartbeat_due(self.now), URL)
        self.assertEqual(self.sent, [])


class KindTests(Base):
    def kind_of(self, pid_text, names):
        pid = self.data / "bridge.pid"
        if pid_text is not None:
            pid.write_text(pid_text, encoding="utf-8")
        return bridge_watch.running_kind(pid, name_of=names.get)

    def test_the_program_behind_the_lock_says_which_bridge_it_is(self):
        self.assertEqual(self.kind_of("41", {41: "nova-bridge.exe"}), "full")
        self.assertEqual(self.kind_of("42", {42: "node.exe"}), "fallback")

    def test_a_missing_or_stale_lock_is_no_bridge(self):
        self.assertEqual(self.kind_of(None, {}), "none")
        self.assertEqual(self.kind_of("43", {}), "none")
        self.assertEqual(self.kind_of("44", {44: "chrome.exe"}), "none", "the number was given to another program")
        self.assertEqual(self.kind_of("half", {}), "unknown")

    def test_the_name_of_a_real_process_can_be_read(self):
        self.assertTrue(bridge_watch.process_name(os.getpid()).lower().startswith("python"))


if __name__ == "__main__":
    unittest.main()
