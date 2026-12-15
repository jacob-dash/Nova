"""Pages read the monitor's last sample; they never wait for a sample being taken (app/dashboard.py snapshot).

On 2026-12-15 status.spherein.space took 15-17 s to load about every other sample: with any service
down, a sample also runs the repairer's process scan (a child Python walking every process), and a
page request that came in during it waited on the monitor's lock until the scan finished."""
import asyncio
import time
import unittest
from unittest.mock import patch

from app import dashboard
from app.dashboard import Monitor


def fresh_monitor(age):
    monitor = Monitor({"game_link": "", "discord_env": "no-such-file.env", "services": []})
    monitor.latest = {"time": time.time() - age, "apps": [], "repair": {}}
    return monitor


class SnapshotDoesNotWait(unittest.IsolatedAsyncioTestCase):
    async def test_a_sample_in_progress_does_not_hold_up_the_page(self):
        # Older than INTERVAL, so collect() would take a new sample, and that sample is under way (lock held).
        monitor = fresh_monitor(dashboard.INTERVAL + 5)
        with patch.object(dashboard, "monitor", monitor):
            async with monitor.lock:
                snap = await asyncio.wait_for(dashboard.snapshot(), 1)
        self.assertEqual(snap["time"], monitor.latest["time"])
        self.assertIn("series", snap)

    async def test_a_sample_far_too_old_is_taken_again(self):
        # The loop has not sampled for minutes (stopped or stuck): the page takes a sample itself.
        monitor = fresh_monitor(dashboard.STALE_OK + 60)
        taken = {"time": time.time(), "apps": [], "repair": {}}

        async def collect():
            return taken
        with patch.object(dashboard, "monitor", monitor), patch.object(monitor, "collect", collect):
            snap = await dashboard.snapshot()
        self.assertEqual(snap["time"], taken["time"])

    async def test_no_sample_yet_takes_one(self):
        monitor = fresh_monitor(0)
        monitor.latest = None
        taken = {"time": time.time(), "apps": [], "repair": {}}

        async def collect():
            return taken
        with patch.object(dashboard, "monitor", monitor), patch.object(monitor, "collect", collect):
            snap = await dashboard.snapshot()
        self.assertEqual(snap["time"], taken["time"])


if __name__ == "__main__":
    unittest.main()
