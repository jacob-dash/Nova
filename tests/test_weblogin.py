"""The gate in front of her page on the internet (app/weblogin.py).

Nova has no sign-in of her own: only the sphere-auth gateway's v2 assertion lets
anyone past the tunnel's port. These mint assertions with a throwaway Ed25519 key."""
import base64
import hashlib
import hmac
import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi import FastAPI, Request, WebSocket
from fastapi.testclient import TestClient

from app import weblogin

HOST = "nova.example.com"
PORT = 8778
OWNER = 121268690


def make(**extra):
    """A small app guarded the way app/server.py guards hers."""
    cfg = {"web_hostname": HOST, "web_port": PORT, "github_user_ids": [OWNER], **extra}
    gate = weblogin.Gate(cfg)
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
        return {"url": gate.origin + "/", "ready": gate.ready}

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


class Scoped:
    """TestClient says every request came in on its URL's port; this pins the port instead."""
    def __init__(self, app, port):
        self.app, self.port = app, port

    async def __call__(self, scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            scope = dict(scope, server=("127.0.0.1", self.port))
        await self.app(scope, receive, send)


def _b64(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


class GateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.key = Ed25519PrivateKey.generate()
        pem = self.key.public_key().public_bytes(serialization.Encoding.PEM,
                                                 serialization.PublicFormat.SubjectPublicKeyInfo)
        (self.dir / "signing.pub").write_bytes(pem)
        self.shared = os.urandom(32)
        (self.dir / "shared.key").write_text(self.shared.hex(), encoding="utf-8")
        for name, value in (("SPHERE_AUTH_PUBLIC_KEY_FILE", str(self.dir / "signing.pub")),
                            ("SPHERE_AUTH_KEY_FILE", str(self.dir / "shared.key"))):
            old = os.environ.get(name)
            os.environ[name] = value
            self.addCleanup(lambda n=name, o=old: os.environ.pop(n, None) if o is None else os.environ.__setitem__(n, o))
        self.gate, app = make()
        self.app = Scoped(app, PORT)
        self.local = TestClient(Scoped(app, 8777), base_url="http://127.0.0.1:8777")

    def tearDown(self):
        self.tmp.cleanup()

    # ----------------------------------------------------------- helpers ----
    def mint(self, host=HOST, sub=OWNER, exp=60, amr=("hwk",), signer=None):
        payload = {"sub": str(sub), "login": "x", "host": host,
                   "iat": int(time.time()), "exp": int(time.time()) + exp}
        if amr is not None:
            payload["amr"] = amr if isinstance(amr, str) else list(amr)
        body = _b64(json.dumps(payload).encode())
        return f"v2.{body}." + _b64((signer or self.key).sign(f"v2.{body}".encode()))

    def mint_v1(self):
        body = _b64(json.dumps({"sub": str(OWNER), "login": "x", "host": HOST, "amr": ["hwk"],
                                "iat": int(time.time()), "exp": int(time.time()) + 60}).encode())
        return f"v1.{body}." + _b64(hmac.new(self.shared, f"v1.{body}".encode(), hashlib.sha256).digest())

    def tunnel(self):
        """A client that arrives the way the gateway does: on the gate's port, by her public name."""
        return TestClient(self.app, base_url=f"https://{HOST}", client=("203.0.113.9", 5000))

    def socket(self, client, origin=f"https://{HOST}", token=None):
        """The test client names its own host on a websocket; a browser would send these."""
        headers = {"host": HOST, "origin": origin}
        if token:
            headers["x-sphere-auth"] = token
        return client.websocket_connect("/ws", headers=headers)

    # ------------------------------------------------------------- tests ----
    def test_strangers_get_nothing(self):
        c = self.tunnel()
        self.assertEqual(c.get("/api/status").status_code, 401)
        self.assertEqual(c.post("/api/weblogin").status_code, 404)
        self.assertEqual(c.post("/mcp").status_code, 404)
        page = c.get("/", headers={"accept": "text/html"}, follow_redirects=False)
        self.assertEqual((page.status_code, page.headers["location"]), (303, "/login"))
        login = c.get("/login", follow_redirects=False)
        self.assertEqual((login.status_code, login.headers["location"]), (303, "/.sphere/login"))
        for path in weblogin.PUBLIC_PATHS:   # her icon, for a phone's home screen; nothing else
            self.assertEqual(c.get(path).status_code, 404, path)      # past the gate (this small app has no files)
            self.assertEqual(c.post(path).status_code, 401, path)
        self.assertEqual(c.get("/icons/../app.js").status_code, 401)
        with self.assertRaises(Exception):
            with self.socket(c):
                pass

    def test_her_own_github_sign_in_is_gone(self):
        c = self.tunnel()
        for path in ("/auth/github", "/auth/github/callback?code=x&state=y"):
            self.assertEqual(c.get(path, follow_redirects=False).status_code, 401, path)
        self.assertEqual(c.post("/auth/logout").status_code, 401)
        self.assertEqual(c.post("/auth/login", json={"password": "x"}).status_code, 401)
        r = c.get("/api/status", headers={"cookie": "__Host-nova=anything"})
        self.assertEqual(r.status_code, 401)                            # cookies mean nothing
        for name in ("github_id", "github_key", "sessions", "github_states"):
            self.assertFalse(hasattr(self.gate, name), name)

    def test_the_local_port_is_untouched(self):
        self.assertEqual(self.local.get("/api/status").json(), {"ok": True})
        self.assertEqual(self.local.post("/api/weblogin").json(), {"url": f"https://{HOST}/", "ready": True})
        self.assertEqual(self.local.post("/mcp").json(), {"tools": True})
        with self.local.websocket_connect("/ws") as ws:
            self.assertEqual(ws.receive_json(), {"hello": True})

    def test_the_gateway_vouches(self):
        c = self.tunnel()
        r = c.get("/api/status", headers={"x-sphere-auth": self.mint()})
        self.assertEqual(r.json(), {"ok": True})
        self.assertNotIn("set-cookie", r.headers)                       # the gateway sends it every time
        r = c.get("/login", headers={"x-sphere-auth": self.mint()}, follow_redirects=False)
        self.assertEqual((r.status_code, r.headers["location"]), (303, "/"))
        with self.socket(TestClient(self.app), token=self.mint()) as ws:
            self.assertEqual(ws.receive_json(), {"hello": True})
        # Only a sign-in made with a security key counts (web_require_amr): a TV session, GitHub alone,
        # an enrolment session and the gateway's API-key assertions are signed out here.
        for amr in (["device"], ["github"], ["enroll"], ["api"]):
            self.assertEqual(c.get("/api/status", headers={"x-sphere-auth": self.mint(amr=amr)}).status_code, 401, amr)
        self.assertEqual(c.get("/api/status", headers={"x-sphere-auth": self.mint(amr=["github", "hwk"])}).status_code, 200)
        self.gate.require_amr = set()
        try:
            self.assertEqual(c.get("/api/status", headers={"x-sphere-auth": self.mint(amr=["device"])}).status_code, 200)
        finally:
            self.gate.require_amr = {"hwk"}
        self.assertEqual(c.post("/mcp", headers={"x-sphere-auth": self.mint()}).status_code, 404)        # still never
        self.assertEqual(c.post("/api/weblogin", headers={"x-sphere-auth": self.mint()}).status_code, 404)

    def test_bad_assertions_are_refused(self):
        c = self.tunnel()
        for bad in (self.mint(host="other.example.com"), self.mint(sub=999), self.mint(exp=-5),
                    self.mint(signer=Ed25519PrivateKey.generate()), self.mint()[:-2] + "AA", "made-up",
                    self.mint(amr=["guest"]), self.mint(amr=["device", "guest"]), self.mint(amr=None),
                    self.mint(amr="hwk"), self.mint(exp=365 * 86400)):
            self.assertEqual(c.get("/api/status", headers={"x-sphere-auth": bad}).status_code, 401, bad)
        with self.assertRaises(Exception):
            with self.socket(TestClient(self.app), token=self.mint(amr=["guest"])):
                pass

    def test_v1_is_refused_even_with_a_shared_key(self):
        c = self.tunnel()
        self.assertEqual(c.get("/api/status", headers={"x-sphere-auth": self.mint_v1()}).status_code, 401)

    def test_host_header_is_not_trusted(self):
        c = self.tunnel()
        self.assertEqual(c.get("/api/status", headers={"host": "other.example.com",
                                                       "x-sphere-auth": self.mint(host="other.example.com")}).status_code, 403)
        with self.assertRaises(Exception):
            with self.socket(TestClient(self.app), token=self.mint(host="other.example.com")):
                pass

    def test_wrong_host_or_origin_is_refused(self):
        self.assertEqual(TestClient(self.app, base_url="https://evil.example").get("/login").status_code, 403)
        self.assertEqual(TestClient(self.app, base_url="http://127.0.0.1:8777").get("/api/status").status_code, 403)
        c = self.tunnel()
        self.assertEqual(c.get("/api/status", headers={"origin": "https://evil.example",
                                                       "x-sphere-auth": self.mint()}).status_code, 403)
        with self.assertRaises(Exception):
            with self.socket(TestClient(self.app), origin="https://evil.example", token=self.mint()):
                pass

    def test_no_public_key_means_nobody(self):
        (self.dir / "signing.pub").unlink()
        self.assertEqual(self.tunnel().get("/api/status", headers={"x-sphere-auth": self.mint()}).status_code, 401)

    def test_nobody_gets_in_without_an_allowed_account(self):
        gate, app = make(github_user_ids=[])
        self.assertFalse(gate.ready)
        c = TestClient(Scoped(app, PORT), base_url=f"https://{HOST}")
        self.assertEqual(c.get("/api/status", headers={"x-sphere-auth": self.mint()}).status_code, 401)

    def test_refusal_headers(self):
        r = self.tunnel().get("/api/status")
        csp = r.headers["content-security-policy"]
        self.assertIn("script-src 'self'", csp)
        self.assertNotIn("unsafe-inline", csp)
        self.assertIn("frame-ancestors 'none'", csp)
        self.assertIn("max-age=", r.headers["strict-transport-security"])
        self.assertIn("noindex", r.headers["x-robots-tag"])
        self.assertEqual(r.headers["cache-control"], "no-store")

    def test_off_without_a_hostname(self):
        gate = weblogin.Gate({})
        self.assertFalse(gate.enabled)
        self.assertFalse(gate.remote({"server": ("127.0.0.1", 8778)}))
        self.assertFalse(gate.vouched({"x-sphere-auth": self.mint()}))


if __name__ == "__main__":
    unittest.main()
