"""The sign-in gate in front of her page on the internet (app/weblogin.py)."""
import json
import tempfile
import time
import unittest
from pathlib import Path

from fastapi import FastAPI, Request, WebSocket
from fastapi.testclient import TestClient

from app import weblogin

HOST = "nova.example.com"
PORT = 8778


def make(tmp, port=PORT):
    """A small app guarded the way app/server.py guards hers."""
    gate = weblogin.Gate({"web_hostname": HOST, "web_port": port}, tmp)
    app = FastAPI()

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if gate.remote(request.scope):
            refused = await gate.guard(request)
            if refused is not None:
                return refused
        return await call_next(request)

    @app.get("/api/status")
    async def status():
        return {"ok": True}

    @app.post("/api/weblogin")
    async def door():
        return {"password": gate.new_password()}

    @app.post("/mcp")
    async def mcp():
        return {"tools": True}

    @app.websocket("/ws")
    async def ws(ws: WebSocket):
        if gate.remote(ws.scope) and not gate.socket_ok(ws):
            await ws.close(code=1008)
            return
        await ws.accept()
        await ws.send_json({"hello": True})
        await ws.close()

    return gate, app


def tunnel(app, **kw):
    """A client that arrives the way the tunnel does: on the gate's port, by her public name."""
    return TestClient(app, base_url=f"https://{HOST}", client=("203.0.113.9", 5000), **kw)


class Scoped:
    """TestClient says every request came in on its URL's port; this pins the port instead."""
    def __init__(self, app, port):
        self.app, self.port = app, port

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            scope = dict(scope, server=("127.0.0.1", self.port))
        await self.app(scope, receive, send)


class GateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.gate, app = make(Path(self.tmp.name))
        self.app = Scoped(app, PORT)
        self.local = TestClient(Scoped(app, 8777), base_url="http://127.0.0.1:8777")

    def tearDown(self):
        self.tmp.cleanup()

    def sign_in(self, client, password=None):
        return client.post("/auth/login", json={"password": self.gate.new_password() if password is None else password})

    def socket(self, client, origin=f"https://{HOST}", cookie=None):
        """The test client names its own host on a websocket; a browser would send these."""
        headers = {"host": HOST, "origin": origin}
        if cookie:
            headers["cookie"] = f"{weblogin.COOKIE}={cookie}"
        return client.websocket_connect("/ws", headers=headers)

    def test_strangers_get_nothing_but_the_sign_in_page(self):
        c = tunnel(self.app, follow_redirects=False)
        self.assertEqual(c.get("/api/status").status_code, 401)
        self.assertEqual(c.post("/api/weblogin").status_code, 404)
        self.assertEqual(c.post("/mcp").status_code, 404)
        page = c.get("/", headers={"accept": "text/html"})
        self.assertEqual((page.status_code, page.headers["location"]), (303, "/login"))
        self.assertEqual(c.get("/login").status_code, 200)
        self.assertIn("!weblogin", c.get("/login").text)
        for path in weblogin.PUBLIC_PATHS:   # her icon, for a phone's home screen; nothing else
            self.assertEqual(c.get(path).status_code, 404, path)      # past the gate (this small app has no files)
            self.assertEqual(c.post(path).status_code, 401, path)
        self.assertEqual(c.get("/icons/../app.js").status_code, 401)
        self.assertEqual(c.get("/icons/other.png").status_code, 401)
        with self.assertRaises(Exception):
            with self.socket(c):
                pass
        with self.assertRaises(Exception):
            with self.socket(c, cookie="made-up"):
                pass

    def test_the_local_port_is_untouched(self):
        self.assertEqual(self.local.get("/api/status").json(), {"ok": True})
        self.assertIn("password", self.local.post("/api/weblogin").json())

    def test_a_password_signs_in_once(self):
        c = tunnel(self.app)
        password = self.gate.new_password()
        self.assertEqual(self.sign_in(c, password.upper().replace("-", " ")).status_code, 200)
        cookie = c.cookies.get(weblogin.COOKIE)
        self.assertTrue(cookie)
        self.assertEqual(c.get("/api/status").json(), {"ok": True})
        self.assertEqual(c.post("/mcp").status_code, 404)           # never through the tunnel
        self.assertEqual(c.post("/api/weblogin").status_code, 404)
        with self.socket(TestClient(self.app), cookie=cookie) as ws:
            self.assertEqual(ws.receive_json(), {"hello": True})
        self.assertEqual(self.sign_in(tunnel(self.app), password).status_code, 401)   # spent
        saved = (Path(self.tmp.name) / "web-sessions.json").read_text(encoding="utf-8")
        self.assertNotIn(cookie, saved)                              # only its hash is kept

    def test_wrong_and_lapsed_passwords(self):
        c = tunnel(self.app)
        password = self.gate.new_password()
        self.assertEqual(self.sign_in(c, "aaaa-bbbb-cccc-dddd").status_code, 401)
        self.assertEqual(self.sign_in(c, "").status_code, 401)
        self.assertEqual(c.post("/auth/login", content=b"not json").status_code, 401)
        self.assertEqual(self.sign_in(c, password).status_code, 200)  # a wrong guess does not spend it
        password = self.gate.new_password()
        self.gate.pending = (self.gate.pending[0], time.time() - 1)
        self.assertEqual(self.sign_in(tunnel(self.app), password).status_code, 401)
        old = self.gate.new_password()
        self.gate.new_password()
        self.assertEqual(self.sign_in(tunnel(self.app), old).status_code, 401)   # replaced by a newer one

    def test_guessing_is_throttled_per_address(self):
        password = self.gate.new_password()
        c = tunnel(self.app)
        for _ in range(weblogin.PER_ADDRESS):
            self.assertEqual(self.sign_in(c, "zzzz-zzzz-zzzz-zzzz").status_code, 401)
        self.assertEqual(self.sign_in(c, password).status_code, 429)
        other = TestClient(self.app, base_url=f"https://{HOST}", headers={"cf-connecting-ip": "198.51.100.7"})
        self.assertEqual(self.sign_in(other, password).status_code, 200)

    def test_strangers_guessing_cannot_lock_the_owner_out(self):
        password = self.gate.new_password()
        for i in range(60):   # many addresses, each under its own limit, together far past 100
            c = TestClient(self.app, base_url=f"https://{HOST}", headers={"cf-connecting-ip": f"198.51.100.{i}"})
            for _ in range(weblogin.PER_ADDRESS - 1):
                self.assertEqual(self.sign_in(c, "zzzz-zzzz-zzzz-zzzz").status_code, 401)
        self.assertEqual(self.sign_in(tunnel(self.app), password).status_code, 200)
        self.assertLessEqual(len(self.gate.wrong), weblogin.WRONG_KEPT)

    def test_a_long_or_chunked_body_is_not_read(self):
        password = self.gate.new_password()
        c = tunnel(self.app)
        padded = json.dumps({"password": password, "pad": "x" * (weblogin.MAX_BODY * 4)}).encode()

        def chunks():      # no Content-Length: the body arrives in pieces
            for i in range(0, len(padded), 500):
                yield padded[i:i + 500]

        self.assertEqual(c.post("/auth/login", content=chunks(),
                                headers={"content-type": "application/json"}).status_code, 401)
        self.assertEqual(c.post("/auth/login", content=padded).status_code, 401)
        self.assertEqual(c.post("/auth/login", content=b"\xff\xfe").status_code, 401)
        short = json.dumps({"password": password}).encode()
        self.assertEqual(c.post("/auth/login", content=iter([short[:5], short[5:]])).status_code, 200)

    def test_sign_in_page_headers(self):
        r = tunnel(self.app).get("/login")
        csp = r.headers["content-security-policy"]
        self.assertIn("script-src 'self'", csp)
        self.assertNotIn("unsafe-inline", csp)
        self.assertIn("frame-ancestors 'none'", csp)
        self.assertIn("max-age=", r.headers["strict-transport-security"])
        self.assertIn("noindex", r.headers["x-robots-tag"])
        self.assertIn('src="login.js"', r.text)
        self.assertNotIn("<script>", r.text)          # nothing inline for the policy to refuse
        self.assertIn("/login.js", weblogin.PUBLIC_PATHS)

    def test_wrong_host_or_origin_is_refused(self):
        self.assertEqual(TestClient(self.app, base_url="https://evil.example").get("/login").status_code, 403)
        self.assertEqual(TestClient(self.app, base_url="http://127.0.0.1:8777").get("/api/status").status_code, 403)
        c = tunnel(self.app)
        self.sign_in(c)
        cookie = c.cookies.get(weblogin.COOKIE)
        self.assertEqual(c.get("/api/status", headers={"origin": "https://evil.example"}).status_code, 403)
        with self.assertRaises(Exception):
            with self.socket(TestClient(self.app), origin="https://evil.example", cookie=cookie):
                pass

    def test_signing_out(self):
        a, b = tunnel(self.app), tunnel(self.app)
        self.sign_in(a)
        self.sign_in(b)
        self.assertEqual(a.post("/auth/logout").status_code, 200)
        self.assertEqual(a.get("/api/status").status_code, 401)
        self.assertEqual(b.get("/api/status").status_code, 200)
        waiting = self.gate.new_password()
        self.assertEqual(self.gate.sign_out_all(), 1)
        self.assertEqual(b.get("/api/status").status_code, 401)
        self.assertEqual(self.sign_in(b, waiting).status_code, 401)

    def test_sessions_survive_a_restart_and_lapse(self):
        c = tunnel(self.app)
        self.sign_in(c)
        token = c.cookies.get(weblogin.COOKIE)
        again = weblogin.Gate({"web_hostname": HOST, "web_port": PORT}, Path(self.tmp.name))
        self.assertTrue(again.valid(token))
        for session in again.sessions.values():
            session["expires"] = time.time() - 1
        self.assertFalse(again.valid(token))

    def test_off_without_a_hostname(self):
        gate = weblogin.Gate({}, Path(self.tmp.name))
        self.assertFalse(gate.enabled)
        self.assertFalse(gate.remote({"server": ("127.0.0.1", 8778)}))


if __name__ == "__main__":
    unittest.main()
