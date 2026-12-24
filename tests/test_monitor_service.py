"""The Python side of nova-monitor (docs/monitor.md): Nova beside it (app/monitor_client.py) and its helper runs
(app/monitor_job.py). A fake monitor answers; nothing live is asked."""
import asyncio
import json
import socket
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import dashboard, discord_outbox, monitor_client, monitor_job, statuspage
from plugins import error_watch, ops_watch, service_repair

APPS = [{"id": "music", "name": "Music", "status": "down",
         "repair": {"fault": "down", "streak": 1, "hold": None, "job": {"id": "r-1", "status": "working", "started": 1, "thread": "t"}, "last": None}}]


class Fake:
    """nova-monitor's API with canned answers; notes what it was asked."""

    def __init__(self, test):
        self.asked, self.role, self.ok, self.looked = [], "live", True, time.time()
        self.events = [{"id": "e1", "kind": "failed", "name": "Music", "text": "Music is down.", "at": 1, "summary": ""}]
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a): pass

            def _answer(self):
                size = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(size)) if size else None
                fake.asked.append((self.command, self.path, body, self.headers.get("X-Nova-Token")))
                path, status = self.path.split("?")[0], 200
                if path == "/healthz":
                    status, out = 200 if fake.ok else 503, {"ok": fake.ok, "role": fake.role, "last_look": fake.looked}
                elif path.startswith("/api/repair"):
                    if path.endswith("told"):
                        fake.events = [e for e in fake.events if e["id"] not in body["ids"]]
                    out = {"summary": {"enabled": True, "paused": path.endswith("pause"), "open": 1, "max_jobs": 2},
                           "paused_services": {}, "events": fake.events, "threads": []}
                elif path == "/status":
                    out = {"page": True}
                else:
                    out = {"time": 5, "apps": APPS, "series": {"music": []}}
                raw = json.dumps(out).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            do_GET = do_POST = _answer

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        test.addCleanup(self.server.server_close)
        test.addCleanup(self.server.shutdown)
        self.cfg = {"monitor_service": {"enabled": True, "port": self.server.server_port}, "status_hostname": "status.example.com",
                    "sphere_config": str(Path(__file__).parent / "fixtures" / "sphere.config.json"), "newsmap_dir": "/none"}


class ClientTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        key = Path(self.tmp.name) / "key"
        key.write_text("the-key", encoding="utf-8")
        patch = mock.patch.object(monitor_client.local_token, "TOKEN_FILE", key)
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(setattr, dashboard, "monitor", dashboard.monitor)
        self.fake = Fake(self)

    def remote(self, **more):
        return monitor_client.Remote(self.fake.cfg, None, state=Path(self.tmp.name) / "silent.json", **more)

    def test_off_by_default_and_only_true_switches_it_on(self):
        for cfg in ({}, {"monitor_service": True}, {"monitor_service": {}}, {"monitor_service": {"enabled": "yes"}}):
            self.assertFalse(monitor_client.on(cfg), cfg)

    def test_with_it_on_she_has_no_monitor_of_her_own(self):
        app = FastAPI()
        app.include_router(dashboard.make_router(self.fake.cfg))
        self.assertIsInstance(dashboard.monitor, monitor_client.Remote)
        got = TestClient(app).get("/api/dashboard")
        self.assertEqual(got.json()["apps"][0]["id"], "music")
        self.assertEqual(self.fake.asked[-1][3], "the-key")
        self.assertFalse(hasattr(dashboard.monitor.listing, "alerts"))
        self.fake.server.shutdown(); self.fake.server.server_close()
        gone = TestClient(app).get("/api/dashboard")
        self.assertEqual(gone.status_code, 503)

    def test_the_status_page_on_her_own_port_comes_from_the_monitor(self):
        front = lambda ok: TestClient(monitor_client.front(self.fake.cfg, FastAPI(), statuspage.StatusPort(self.fake.cfg), lambda scope: ok))
        self.assertEqual(front(False).get("/status").status_code, 404)   # a foreign Host gets nothing
        page = front(True).get("/status?x=1")
        self.assertEqual((page.status_code, page.json()), (200, {"page": True}))
        self.assertEqual(self.fake.asked[-1][:2], ("GET", "/status?x=1"))
        self.assertIsNone(self.fake.asked[-1][3])

    def test_the_repair_tool_and_the_news_go_through_it(self):
        dashboard.monitor = self.remote()
        said = []

        async def say(note, notice=""):
            said.append(note)
            return True
        ctx = SimpleNamespace(cfg={}, say=say)
        with mock.patch.object(service_repair.presence, "away", return_value=False), \
                mock.patch.object(service_repair.time, "time", return_value=10.0):
            self.assertTrue(asyncio.run(service_repair.tell(ctx)))
            self.assertFalse(asyncio.run(service_repair.tell(ctx)))   # told once
        self.assertIn("Music is down.", said[0])
        text = asyncio.run(service_repair.service_repair({"action": "pause", "service": "music", "minutes": 5}, ctx))
        self.assertIn(("POST", "/api/repair/pause", {"service": "music", "minutes": 5, "on": True}, "the-key"), self.fake.asked)
        self.assertIn("Repairs paused for music", text)
        self.assertIn("job r-1 working", text)

    def test_the_tool_says_when_the_monitor_does_not_answer(self):
        dashboard.monitor = self.remote()
        self.fake.server.shutdown(); self.fake.server.server_close()
        self.assertIn("not answering", asyncio.run(service_repair.service_repair({}, SimpleNamespace(cfg={}))))

    def test_a_silent_monitor_is_told_once_and_so_is_its_return(self):
        now, sent = [1e9], []
        r = self.remote(post=lambda t: sent.append(t) or True, clock=lambda: now[0])
        for _ in range(5):
            r.tick(False); now[0] += 30
        self.assertEqual(sent, [])            # its keeper restarts it within this
        for _ in range(20):
            r.tick(False); now[0] += 30
        self.assertEqual(len(sent), 1)
        again = self.remote(post=lambda t: sent.append(t) or True, clock=lambda: now[0])   # she restarted meanwhile
        again.tick(True); again.tick(True)
        self.assertEqual(len(sent), 2)
        self.assertIn("watching again", sent[1])
        for _ in range(20):                    # comes and goes: not told again within the half hour
            again.tick(False); now[0] += 30
        self.assertEqual(len(sent), 2)

    def test_a_message_that_could_not_be_queued_is_tried_again(self):
        now, works, sent = [1e9], [False], []
        r = self.remote(post=lambda t: sent.append(t) if works[0] else None, clock=lambda: now[0])
        r.post = lambda t: (sent.append(t), True)[1] if works[0] else None
        for _ in range(10):
            r.tick(False); now[0] += 30
        works[0] = True
        r.tick(False)
        self.assertEqual(len(sent), 1)

    def test_only_a_live_monitor_counts_as_watching(self):
        r = self.remote()
        self.assertTrue(r.watching())
        self.fake.role = "waiting"            # it does not hold the status port: it watches nothing
        self.assertFalse(r.watching())
        self.fake.role, self.fake.ok = "live", False
        self.assertFalse(r.watching())
        self.fake.ok, self.fake.looked = True, None      # live, but it has no service list: it has looked at nothing
        self.assertFalse(r.watching())

    def test_the_status_port_is_hers_until_her_process_ends(self):
        """uvicorn closes what it serves on before her monitor loop has stopped; the port is the lock between the two."""
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            free = s.getsockname()[1]
        door = statuspage.StatusPort({**self.fake.cfg, "status_port": free}).bind()
        kept = monitor_client.hold(door)
        door.close()
        with socket.socket() as other, self.assertRaises(OSError):
            other.bind(("127.0.0.1", free))
        kept.close()
        self.assertIsNone(monitor_client.hold(None))

    def test_her_own_watchers_stand_down(self):
        ctx = SimpleNamespace(cfg=self.fake.cfg, data_dir=Path(self.tmp.name))
        asyncio.run(asyncio.wait_for(error_watch.watch_errors(ctx), 5))
        asyncio.run(asyncio.wait_for(ops_watch.watch_ops(ctx), 5))


class JobTest(unittest.TestCase):
    CFG = {"sphere_config": str(Path(__file__).parent / "fixtures" / "sphere.config.json"), "newsmap_dir": "/none"}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        from app import pcs
        self.addCleanup(setattr, pcs, "_board", pcs._board)

    def test_services_are_the_ones_her_monitor_reads(self):
        got = monitor_job.run("services", Path(self.tmp.name), {"pcs": [["pc-laptop", "Laptop"]]}, self.CFG)
        json.dumps(got)
        ids = [s["id"] for s in got["services"]]
        self.assertIn("pc-laptop", ids)
        self.assertIn("nova", ids)
        self.assertTrue(set(got["layout"]["public"]) and got["watch"])

    def test_with_the_service_on_a_nova_that_is_down_gets_time_to_come_back(self):
        nova = lambda cfg: next(s for s in monitor_job.run("services", Path(self.tmp.name), {}, cfg)["services"] if s["id"] == "nova")
        self.assertNotIn("repair_after_minutes", nova(self.CFG))
        on = nova({**self.CFG, "monitor_service": {"enabled": True}})
        self.assertEqual(on["repair_after_minutes"], 5)
        self.assertNotIn("inside Nova", on["notes"])

    def test_a_repair_brief_masks_command_lines(self):
        sent = []

        async def start(project, message, cfg, **more):
            sent.append(message)
            return {"threadId": "t1"}
        asked = {"job": {"id": "r-1", "name": "Music", "fault": "down", "service": "music", "started": 1.0},
                 "service": {"id": "music", "name": "Music"}, "app": {"id": "music", "name": "Music", "status": "down", "detail": "No response"},
                 "track": {"streak": 4, "since": 0.0, "fault": "down", "skipped": [],
                           "procs": [{"pid": 7, "name": "music.exe", "command": "music.exe --token hunter2hunter2", "started": 1.0, "why": "by name"}]},
                 "history": []}
        got = asyncio.run(monitor_job.dispatch(self.CFG, asked, start=start, resolve=lambda s: "p"))
        self.assertEqual(got, {"thread": "t1", "project": "p"})
        self.assertNotIn("hunter2", sent[0])

    def test_a_shadow_queues_nothing_in_her_outbox(self):
        live, shadow = Path(self.tmp.name) / "live", Path(self.tmp.name) / "shadow"
        with mock.patch.object(discord_outbox, "DATA", live, create=True), \
                mock.patch.object(error_watch.errors, "read", return_value=({}, ["west"])), \
                mock.patch.object(error_watch.errors, "due", return_value="**New error**"), \
                mock.patch.object(error_watch, "_quiet", return_value=False):
            got = monitor_job.errors({}, shadow)
        self.assertEqual(got, {"sent": True})
        self.assertEqual(len(list((shadow / "discord" / "outbox").glob("msg-*.json"))), 1)
        self.assertFalse(live.exists())


if __name__ == "__main__":
    unittest.main()
