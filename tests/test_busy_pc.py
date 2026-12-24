"""A PC at 100 % CPU must not take her down or make healthy services look down (2026-12-23, app/priority.py and
app/dashboard.py Monitor.measured)."""
import asyncio
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from app import dashboard
from app.dashboard import Monitor

ROOT = Path(__file__).resolve().parent.parent
SHOW = "import psutil; print(int(psutil.Process().nice()))"


@unittest.skipUnless(sys.platform == "win32", "Windows priority classes")
class Priority(unittest.TestCase):
    def test_she_rises_from_below_normal_and_her_children_stay_normal(self):
        code = ("from app import priority; import psutil, subprocess, sys; print(priority.raise_own());"
                "print(int(psutil.Process().nice()));"
                f"print(subprocess.run([sys.executable, '-c', {SHOW!r}], capture_output=True, text=True).stdout.strip())")
        out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=120,
                             creationflags=subprocess.BELOW_NORMAL_PRIORITY_CLASS)
        self.assertEqual(out.stdout.split(), ["True", str(0x8000), str(0x20)], out.stderr)


class TimeoutsWhileStarved(unittest.TestCase):
    """measured() with one answer after another from check(); late: how long this process stood still during each."""
    SERVICE = {"id": "jobs", "name": "Jobs", "kind": "http"}

    def look(self, monitor, error, late, clock):
        async def check(client, service):
            monitor.late = max(monitor.late, late)
            up = error is None
            result = dict(id="jobs", name="Jobs", status="up" if up else "down", latency_ms=1.0 if up else None,
                          metrics={}, detail="Responding" if up else "No response", data={})
            return result if up else {**result, "error": error}

        async def go():
            monitor.beat_at = clock
            return await monitor.measured(None, self.SERVICE)
        with patch.object(monitor, "check", check), patch.object(dashboard.time, "monotonic", lambda: clock):
            return asyncio.run(go())

    def after_up(self, error, late, elapsed):
        monitor = Monitor({"services": []})
        self.assertEqual(self.look(monitor, None, 0, 1000.0)["status"], "up")
        return self.look(monitor, error, late, 1000.0 + elapsed)

    def test_a_timeout_while_starved_keeps_the_last_answer(self):
        got = self.after_up("ReadTimeout: ", 3.0, 60)
        self.assertEqual((got["status"], got["detail"], got["latency_ms"]), ("up", "Responding", None))
        self.assertNotIn("error", got)

    def test_a_timeout_on_a_calm_pc_is_down(self):
        self.assertEqual(self.after_up("ReadTimeout: ", 0.0, 60)["status"], "down")

    def test_a_refused_connection_is_down_even_while_starved(self):
        self.assertEqual(self.after_up("ConnectError: refused", 3.0, 60)["status"], "down")

    def test_the_last_answer_is_not_kept_for_good(self):
        self.assertEqual(self.after_up("ReadTimeout: ", 3.0, dashboard.KEEP_LAST + 1)["status"], "down")

    def test_no_earlier_answer_means_down(self):
        self.assertEqual(self.look(Monitor({"services": []}), "ReadTimeout: ", 3.0, 1000.0)["status"], "down")


if __name__ == "__main__":
    unittest.main()
