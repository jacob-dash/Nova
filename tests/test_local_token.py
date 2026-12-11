"""Her local port's key (app/local_token.py) and the Host check on /status (audit 2026-12-09, 20b/20c)."""
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app import local_token, server

PORT = int(server.CFG["port"])
BASE = f"http://127.0.0.1:{PORT}"


class Scoped:
    """TestClient says every request came in on its URL's port; this pins the port instead."""
    def __init__(self, app, port):
        self.app, self.port = app, port

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            scope = dict(scope, server=("127.0.0.1", self.port))
        await self.app(scope, receive, send)


class TokenTest(unittest.TestCase):
    def test_file_is_written_and_read_back(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "sub" / "nova-local.token"
            first = local_token.LocalToken(PORT, path=path)
            first.publish()
            self.assertEqual(local_token.read(path), first.value)
            second = local_token.LocalToken(PORT, path=path)      # the next start
            self.assertNotEqual(second.value, first.value)
            self.assertEqual(second.previous, first.value)
            self.assertTrue(second.page_ok(first.value))                    # a page from the last start
            self.assertTrue(second.page_ok(second.value))
            self.assertFalse(second.page_ok("nope"))
            self.assertTrue(second.header_ok({"x-nova-token": second.value}))
            self.assertFalse(second.header_ok({"x-nova-token": first.value}))   # programs use the current one only
            self.assertFalse(second.header_ok({}))
            self.assertTrue(second.allowed({"sec-websocket-protocol": f"nova, nova-key.{second.value}"}))
            self.assertFalse(second.allowed({"sec-websocket-protocol": "nova, nova-key.nope"}))
            self.assertEqual(local_token.socket_protocol({"sec-websocket-protocol": f"nova, nova-key.{second.value}"}), "nova")
            self.assertIsNone(local_token.socket_protocol({}))

    def test_inject_puts_the_key_first_in_head(self):
        token = local_token.LocalToken(PORT, value="k&y")
        page = token.inject(b'<!doctype html><html><head lang="x"><script src="app.js"></script></head></html>')
        self.assertIn(b'<head lang="x"><meta name="nova-key" content="k&amp;y"><script src="/key.js"></script><script src="app.js">', page)
        self.assertTrue(token.inject(b"<p>no head</p>").startswith(b'<meta name="nova-key"'))


class LocalPortTest(unittest.TestCase):
    def setUp(self):
        served = server.STATUS.wrap(server.app, local_ok=server._status_host_ok)
        self.client = TestClient(Scoped(served, PORT), base_url=BASE)
        self.key = server.LOCAL.value

    def test_api_needs_the_key(self):
        self.assertEqual(self.client.get("/api/status").status_code, 200)        # stays open
        self.assertEqual(self.client.get("/api/ui").status_code, 401)
        self.assertEqual(self.client.get("/api/ui", headers={"X-Nova-Token": "wrong"}).status_code, 401)
        self.assertEqual(self.client.get("/api/ui", headers={"X-Nova-Token": self.key}).status_code, 200)
        self.assertEqual(self.client.get("/api/ui", headers={"X-Nova-Page-Key": self.key}).status_code, 200)
        self.assertEqual(self.client.post("/api/screenshots/open").status_code, 401)
        self.assertNotEqual(self.client.get("/api/screenshots/none.png").status_code, 401)   # an <img>

    def test_a_page_from_the_last_start_still_works(self):
        old = server.LOCAL.previous
        server.LOCAL.previous = "the-key-of-the-last-start"
        try:
            self.assertEqual(self.client.get("/api/ui", headers={"X-Nova-Page-Key": "the-key-of-the-last-start"}).status_code, 200)
            self.assertEqual(self.client.get("/api/ui", headers={"X-Nova-Token": "the-key-of-the-last-start"}).status_code, 401)
        finally:
            server.LOCAL.previous = old

    def test_a_browser_opening_her_page_gets_the_key(self):
        for path in ("/", "/dashboard", "/brief", "/research.html"):
            r = self.client.get(path, headers={"sec-fetch-mode": "navigate", "sec-fetch-dest": "document",
                                               "if-none-match": "x", "if-modified-since": "Wed, 01 Jan 2031 00:00:00 GMT"})
            self.assertEqual(r.status_code, 200, path)
            self.assertIn(f'<meta name="nova-key" content="{self.key}"><script src="/key.js"></script>', r.text, path)
            self.assertEqual(r.headers["cache-control"], "no-store", path)
            self.assertNotIn("etag", r.headers, path)
        self.assertEqual(self.client.get("/key.js").status_code, 200)
        self.assertNotIn("nova-key", self.client.get("/").text)    # not a navigation: no key


    def test_socket_needs_the_key(self):
        origin = {"origin": BASE, "host": f"127.0.0.1:{PORT}"}   # TestClient would say "testserver"
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect("/ws", headers=origin):
                pass
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect("/ws", headers={**origin, "x-nova-token": "wrong"}):
                pass
        with self.assertRaises(WebSocketDisconnect):   # the key alone, from a foreign page, is not enough
            with self.client.websocket_connect("/ws", headers={**origin, "origin": "http://evil.example", "x-nova-token": self.key}):
                pass
        with self.client.websocket_connect("/ws", headers={**origin, "x-nova-token": self.key}) as ws:
            ws.send_json({"type": "stop"})

    def test_an_old_browser_page_is_told_to_reload_and_gets_nothing(self):
        with self.client.websocket_connect("/ws", headers={"origin": BASE, "host": f"127.0.0.1:{PORT}", "user-agent": "Mozilla/5.0 (Windows NT 10.0) Chrome/140"}) as ws:
            self.assertEqual(ws.receive_json()["type"], "error")
            ws.send_json({"type": "user", "text": "hello"})     # taken by nobody
            with self.assertRaises(WebSocketDisconnect):
                ws.receive_json()

    def test_status_checks_the_host(self):
        self.assertEqual(self.client.get("/status").status_code, 200)
        self.assertEqual(TestClient(Scoped(server.STATUS.wrap(server.app, local_ok=server._status_host_ok), PORT),
                                    base_url="http://localhost:%d" % PORT).get("/status").status_code, 200)
        evil = TestClient(Scoped(server.STATUS.wrap(server.app, local_ok=server._status_host_ok), PORT),
                          base_url="http://evil.example:%d" % PORT)
        self.assertEqual(evil.get("/status").status_code, 403)
        self.assertEqual(evil.get("/status/api").status_code, 403)


if __name__ == "__main__":
    unittest.main()
