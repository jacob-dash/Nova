"""nova-monitor as a real process, in its live role, against a made-up service: it takes over the status port, alerts,
says when the service is back, serves the page and its API, and ends when the switch is turned off. Its own folder and
ports; nothing of Nova's is touched. About a minute, because it looks every 15 s. Skipped when it is not built."""
import http.client
import json
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from tests.test_monitor_parity import EXE

ROOT = Path(__file__).resolve().parent.parent
BUILT_IN = ("newsmap", "marketwall", "nova", "streamwall", "hytale", "cluster", "hostlink", "postgres", "valkey", "tunnel", "registry", "anubis")


def free():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def get(port, path, host=None, method="GET"):
    link = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        link.request(method, path, headers={"Host": host} if host else {})
        r = link.getresponse()
        return r.status, r.read()
    finally:
        link.close()


@unittest.skipUnless(EXE.exists(), "nova-monitor is not built (monitor/build.bat)")
class LiveRoleTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.home, self.ok, test = Path(self.tmp.name), True, self

        class Toy(BaseHTTPRequestHandler):
            def log_message(self, *a): pass

            def do_GET(self):
                self.send_response(200 if test.ok else 500)
                self.send_header("Content-Length", "0")
                self.end_headers()
        toy = HTTPServer(("127.0.0.1", 0), Toy)
        threading.Thread(target=toy.serve_forever, daemon=True).start()
        self.addCleanup(toy.server_close)
        self.addCleanup(toy.shutdown)
        self.port, self.status = free(), free()
        self.cfg = {"monitor_service": {"enabled": True, "port": self.port}, "status_port": self.status, "status_hostname": "status.example.com",
                    "sphere_config": str(ROOT / "tests" / "fixtures" / "sphere.config.empty.json"), "newsmap_dir": str(self.home / "none"),
                    "error_watch": False, "ops_watch": False, "service_repair": False,
                    "phone_alerts": {"after_seconds": 3600, "startup_grace_seconds": 0},
                    "services": [{"id": "toy", "name": "Toy", "url": f"http://127.0.0.1:{toy.server_port}", "public": True}]
                    + [{"id": i, "retired": True} for i in BUILT_IN]}
        self.write()

    def write(self):
        (self.home / "config.json").write_text(json.dumps(self.cfg), encoding="utf-8")

    def start(self):
        self.p = subprocess.Popen([str(EXE), "--root", str(ROOT), "--home", str(self.home)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(self.p.wait, 10)
        self.addCleanup(self.p.kill)

    def health(self):
        try:
            return json.loads(get(self.port, "/healthz")[1])
        except OSError:
            return {}

    def until(self, what, seconds=60):
        end = time.time() + seconds
        while time.time() < end:
            if what():
                return
            time.sleep(0.3)
        self.fail("it did not happen in time")

    def messages(self):
        return [json.loads(f.read_text("utf-8"))["text"] for f in sorted((self.home / "data" / "discord" / "outbox").glob("msg-*.json"))]

    def test_it_takes_over_alerts_and_steps_down(self):
        hers = socket.socket()                      # Nova still holds the status port
        hers.bind(("127.0.0.1", self.status))
        hers.listen()
        self.start()
        self.until(lambda: self.health().get("role") == "waiting")
        time.sleep(2.5)
        self.assertEqual(self.health()["role"], "waiting")
        self.assertFalse((self.home / "data").exists())   # it has read and written nothing yet
        self.cfg["phone_alerts"]["after_seconds"] = 0     # a setting changed while it waits counts as well
        self.write()
        time.sleep(1.5)
        hers.close()
        self.until(lambda: self.health().get("last_look"))
        self.assertEqual(self.health()["role"], "live")
        self.assertEqual(get(self.port, "/api/apps")[0], 403)                      # no key
        self.assertEqual(get(self.port, "/healthz", host="evil.example")[0], 421)
        self.assertEqual(get(self.status, "/healthz")[0], 421)
        status, page = get(self.status, "/api/dashboard", host="status.example.com")
        self.assertEqual((status, [a["id"] for a in json.loads(page)["apps"]]), (200, ["toy"]))
        self.assertNotIn(b"127.0.0.1", page)
        self.assertEqual(get(self.status, "/api/apps", host="status.example.com")[0], 404)
        self.assertEqual(self.messages(), [])
        self.ok = False
        self.until(self.messages)
        self.ok = True
        self.until(lambda: len(self.messages()) > 1)
        self.assertEqual(len(self.messages()), 2)
        self.assertIn("Toy", self.messages()[0])
        self.assertIn("back", self.messages()[1])
        second = subprocess.run([str(EXE), "--root", str(ROOT), "--home", str(self.home)], capture_output=True, timeout=20)
        self.assertEqual(second.returncode, 3)      # a second copy leaves at once
        self.cfg["monitor_service"]["enabled"] = False
        self.write()
        self.assertEqual(self.p.wait(20), 0)        # the keeper starts it again, as a shadow
        self.start()
        self.until(lambda: self.health().get("role") == "shadow")
        with socket.socket() as again:              # and Nova can have the status port back
            again.bind(("127.0.0.1", self.status))


if __name__ == "__main__":
    unittest.main()
