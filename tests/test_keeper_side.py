"""What the program that keeps Nova alive reads of her: "busy" in /healthz (it moves her to another session only
when that is false) and nova.pid."""
import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import server


class KeeperSideTest(unittest.TestCase):
    def test_busy_while_a_turn_or_a_call_is_under_way(self):
        ask = lambda: TestClient(server.app, base_url="http://127.0.0.1:8777").get("/healthz").json()["busy"]
        task = lambda done: SimpleNamespace(done=lambda: done)
        lock = asyncio.Lock()
        with patch.object(server, "turn_lock", lock), patch.object(server, "sessions", []) as open_pages:
            self.assertIs(ask(), False)
            open_pages.append(SimpleNamespace(remote=None, task=task(True)))
            self.assertIs(ask(), False)                 # an open page alone is no reason to wait
            open_pages[0].task = task(False)            # a reply, or an approval it waits for
            self.assertIs(ask(), True)
            open_pages[0] = SimpleNamespace(remote="discord", task=None)   # a call
            self.assertIs(ask(), True)
            open_pages.clear()
            asyncio.run(lock.acquire())
            self.assertIs(ask(), True)

    def test_her_process_id_is_written_for_the_keeper(self):
        with tempfile.TemporaryDirectory() as tmp:
            server._write_pid({"newsmap_dir": tmp})     # no data folder: nothing is made there
            server._write_pid({})
            self.assertEqual(list(Path(tmp).iterdir()), [])
            (Path(tmp) / "data").mkdir()
            server._write_pid({"newsmap_dir": tmp})
            self.assertEqual((Path(tmp) / "data" / "nova.pid").read_text(), str(os.getpid()))


if __name__ == "__main__":
    unittest.main()
