"""system_status must answer in about a second. Asking psutil about each process one at a time took
about 22 s on a PC with 600+ processes (and held up the whole server while it ran)."""
import os
import time
import unittest

import psutil

from app import llm, toolkit  # noqa: F401 (llm loads the plugins in order)


class _G:
    def __init__(self, g):
        self.__dict__ = g


system_tools = _G(toolkit.registry["system_status"].handler.__globals__)


@unittest.skipUnless(os.name == "nt", "Windows only")
class SnapshotTests(unittest.TestCase):
    def test_snapshot_sees_this_process(self):
        rows = system_tools._snapshot()
        me = rows[os.getpid()]
        self.assertTrue(me["name"].lower().startswith("python"))
        rss = psutil.Process().memory_info().rss
        self.assertLess(abs(me["mem"] - rss), max(rss // 4, 8 << 20))
        self.assertGreater(len(rows), 20)

    def test_cpu_counts_busy_process(self):
        first = system_tools._snapshot()
        end = time.perf_counter() + 0.3
        while time.perf_counter() < end:
            pass
        second = system_tools._snapshot()
        busy = second[os.getpid()]["cpu"] - first[os.getpid()]["cpu"]
        self.assertGreater(busy, 0.15)

    def test_system_status_is_quick(self):
        started = time.perf_counter()
        text = system_tools._system(10, "memory")
        took = time.perf_counter() - started
        self.assertIn("Memory:", text)
        self.assertIn("Heaviest by memory", text)
        self.assertLess(took, 3.0, f"system_status took {took:.1f} s")

    def test_cpu_sort(self):
        text = system_tools._system(5, "cpu")
        self.assertIn("Heaviest by CPU", text)
        self.assertEqual(len([l for l in text.splitlines() if l.startswith("  ")]), 5)


if __name__ == "__main__":
    unittest.main()
