"""The sign-in gate in front of her page on the internet (app/weblogin.py).

Signing in is GitHub only; these run against a stand-in for github.com."""
import base64
import hashlib
import hmac
import json
import os
import tempfile
import time
import unittest
from pathlib import Path

import httpx
from fastapi import FastAPI, Request, WebSocket
from fastapi.testclient import TestClient

from app import weblogin

HOST = "nova.example.com"
PORT = 8778
OWNER = 121268690
SECRET = "s3cret-client-value"


def make(tmp, **extra):
    """A small app guarded the way app/server.py guards hers."""
    (Path(tmp) / "gh.key").write_text(SECRET + "\n", encoding="utf-8")
    cfg = {"web_hostname": HOST, "web_port": PORT, "github_client_id": "Iv23test",
           "github_user_ids": [OWNER], "github_key_file": str(Path(tmp) / "gh.key"), **extra}
    gate = weblogin.Gate(cfg, tmp)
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
        return {"signed_out": gate.sign_out_all()}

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


class GateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.user_id, self.seen = OWNER, []
        self.gate, app = make(self.dir)
        self.gate.github_http = httpx.MockTransport(self.github)
        self.app = Scoped(app, PORT)
        self.local = TestClient(Scoped(app, 8777), base_url="http://127.0.0.1:8777")

    def tearDown(self):
        self.tmp.cleanup()

    # ----------------------------------------------------------- helpers ----
    def github(self, request):
        """A stand-in for github.com: the token exchange and 'who is this'."""
        self.seen.append(request)
        if request.url.path == "/login/oauth/access_token":
            form = dict(httpx.QueryParams(request.content.decode()))
            if form.get("code") != "good-code" or form.get("client_secret") != SECRET:
                return httpx.Response(200, json={"error": "bad_verification_code"})
            return httpx.Response(200, json={"access_token": "gho_x", "token_type": "bearer"})
        if request.url.path == "/user" and request.headers.get("authorization") == "Bearer gho_x":
            return httpx.Response(200, json={"id": self.user_id, "login": "someone"})
        return httpx.Response(401, json={"message": "Bad credentials"})

    def tunnel(self, address=None):
        """A client that arrives the way the tunnel does: on the gate's port, by her public name."""
        headers = {"cf-connecting-ip": address} if address else None
        return TestClient(self.app, base_url=f"https://{HOST}", client=("203.0.113.9", 5000), headers=headers)

    def start(self, client):
        r = client.get("/auth/github", follow_redirects=False)
        self.assertEqual(r.status_code, 303)
        sent = httpx.URL(r.headers["location"])
        self.assertEqual((sent.host, sent.path), ("github.com", "/login/oauth/authorize"))
        self.assertEqual(sent.params["redirect_uri"], f"https://{HOST}/auth/github/callback")
        self.assertEqual(sent.params["client_id"], "Iv23test")
        self.assertIn("samesite=lax", r.headers["set-cookie"].lower())
        return sent.params["state"]

    def back(self, client, state, code="good-code", **extra):
        return client.get("/auth/github/callback", params={"code": code, "state": state, **extra},
                          follow_redirects=False)

    def signed_in(self, address=None):
        c = self.tunnel(address)
        self.assertEqual(self.back(c, self.start(c)).status_code, 200)
        return c

    def socket(self, client, origin=f"https://{HOST}", cookie=None):
        """The test client names its own host on a websocket; a browser would send these."""
        headers = {"host": HOST, "origin": origin}
        if cookie:
            headers["cookie"] = f"{weblogin.COOKIE}={cookie}"
        return client.websocket_connect("/ws", headers=headers)

    # ------------------------------------------------------------- tests ----
    def test_strangers_get_nothing_but_the_sign_in_page(self):
        c = self.tunnel()
        self.assertEqual(c.get("/api/status").status_code, 401)
        self.assertEqual(c.post("/api/weblogin").status_code, 404)
        self.assertEqual(c.post("/mcp").status_code, 404)
        self.assertEqual(c.post("/auth/login", json={"password": "x"}).status_code, 401)   # no passwords any more
        page = c.get("/", headers={"accept": "text/html"}, follow_redirects=False)
        self.assertEqual((page.status_code, page.headers["location"]), (303, "/login"))
        login = c.get("/login").text
        self.assertIn('href="/auth/github"', login)
        self.assertNotIn("<script", login)
        self.assertNotIn("!weblogin", login)
        for path in weblogin.PUBLIC_PATHS:   # her icon, for a phone's home screen; nothing else
            self.assertEqual(c.get(path).status_code, 404, path)      # past the gate (this small app has no files)
            self.assertEqual(c.post(path).status_code, 401, path)
        self.assertEqual(c.get("/icons/../app.js").status_code, 401)
        self.assertEqual(c.get("/login.js").status_code, 401)
        with self.assertRaises(Exception):
            with self.socket(c):
                pass
        with self.assertRaises(Exception):
            with self.socket(c, cookie="made-up"):
                pass

    def test_the_local_port_is_untouched(self):
        self.assertEqual(self.local.get("/api/status").json(), {"ok": True})
        self.assertEqual(self.local.post("/api/weblogin").json(), {"signed_out": 0})

    def test_the_owner_signs_in(self):
        c = self.signed_in()
        cookie = c.cookies.get(weblogin.COOKIE)
        self.assertTrue(cookie)
        self.assertEqual(c.get("/api/status").json(), {"ok": True})
        self.assertEqual(c.post("/mcp").status_code, 404)           # never through the tunnel
        self.assertEqual(c.post("/api/weblogin").status_code, 404)
        self.assertEqual(c.get("/login", follow_redirects=False).headers["location"], "/")
        with self.socket(TestClient(self.app), cookie=cookie) as ws:
            self.assertEqual(ws.receive_json(), {"hello": True})
        saved = (self.dir / "web-sessions.json").read_text(encoding="utf-8")
        self.assertNotIn(cookie, saved)                              # only its hash is kept
        self.assertNotIn("gho_x", saved)                             # nor GitHub's token
        self.assertIn(f"github:{OWNER}", saved)

    def test_the_way_back_is_a_page_that_moves_on(self):
        c = self.tunnel()
        r = self.back(c, self.start(c))
        self.assertIn('http-equiv="refresh"', r.text)    # not a redirect: see _github_callback
        self.assertIn("strict", r.headers["set-cookie"].lower())

    def test_another_account_is_refused(self):
        self.user_id = 999
        c = self.tunnel()
        r = self.back(c, self.start(c))
        self.assertEqual(r.status_code, 403)
        self.assertIn("not allowed", r.text)
        self.assertIsNone(c.cookies.get(weblogin.COOKIE))
        self.assertEqual(c.get("/api/status").status_code, 401)

    def test_the_state_must_be_this_browsers_and_works_once(self):
        c = self.tunnel()
        state = self.start(c)
        other = self.tunnel()                                     # never started a sign-in
        self.assertEqual(self.back(other, state).status_code, 403)
        self.assertEqual(self.back(c, state).status_code, 403)   # spent by the try above
        state = self.start(c)
        self.assertEqual(self.back(c, "made-up").status_code, 403)
        self.assertEqual(self.back(c, state).status_code, 403)   # its cookie was cleared
        self.assertEqual(self.seen, [])                           # GitHub was never asked
        state = self.start(c)
        self.gate.github_states = {k: time.time() - 1 for k in self.gate.github_states}
        self.assertEqual(self.back(c, state).status_code, 403)   # lapsed

    def test_cancelled_or_bad_codes(self):
        c = self.tunnel()
        self.assertEqual(self.back(c, self.start(c), code="", error="access_denied").status_code, 403)
        r = self.back(c, self.start(c), code="stale-code")
        self.assertEqual(r.status_code, 502)
        self.assertNotIn(SECRET, r.text)
        self.assertIsNone(c.cookies.get(weblogin.COOKIE))

    def test_failures_are_throttled_per_address(self):
        c = self.tunnel("198.51.100.1")
        for _ in range(weblogin.PER_ADDRESS):
            self.start(c)                                         # a sign-in this browser started...
            self.back(c, "made-up")                               # ...coming back wrong
        self.assertEqual(c.get("/auth/github", follow_redirects=False).status_code, 429)
        self.signed_in("198.51.100.2")                            # someone else is not held up

    def test_another_site_cannot_lock_the_owner_out(self):
        # A page elsewhere can make the owner's browser fetch the callback (an
        # <img>), but without the sign-in cookie, which is not counted.
        c = self.tunnel("198.51.100.7")
        for _ in range(weblogin.PER_ADDRESS * 3):
            self.assertEqual(self.back(c, "made-up").status_code, 403)
        self.signed_in("198.51.100.7")

    def test_strangers_starting_sign_ins_cannot_push_the_owners_out(self):
        owner = self.tunnel("198.51.100.8")
        state = self.start(owner)
        for i in range(weblogin.GITHUB_PENDING + 20):
            self.start(self.tunnel(f"203.0.113.{i % 3}"))         # a few addresses, in a loop
        self.assertLessEqual(len(self.gate.github_states), weblogin.GITHUB_PENDING)
        self.assertEqual(self.back(owner, state).status_code, 200)

    def test_strangers_failing_cannot_lock_the_owner_out(self):
        for i in range(60):   # many addresses, each under its own limit, together far past 100
            c = self.tunnel(f"198.51.100.{i}")
            for _ in range(weblogin.PER_ADDRESS - 1):
                self.assertEqual(self.back(c, "made-up").status_code, 403)
        self.signed_in()
        self.assertLessEqual(len(self.gate.wrong), weblogin.WRONG_KEPT)

    def test_sign_in_page_headers(self):
        r = self.tunnel().get("/login")
        csp = r.headers["content-security-policy"]
        self.assertIn("script-src 'self'", csp)
        self.assertNotIn("unsafe-inline", csp)
        self.assertIn("frame-ancestors 'none'", csp)
        self.assertIn("max-age=", r.headers["strict-transport-security"])
        self.assertIn("noindex", r.headers["x-robots-tag"])

    def test_wrong_host_or_origin_is_refused(self):
        self.assertEqual(TestClient(self.app, base_url="https://evil.example").get("/login").status_code, 403)
        self.assertEqual(TestClient(self.app, base_url="http://127.0.0.1:8777").get("/api/status").status_code, 403)
        c = self.signed_in()
        cookie = c.cookies.get(weblogin.COOKIE)
        self.assertEqual(c.get("/api/status", headers={"origin": "https://evil.example"}).status_code, 403)
        with self.assertRaises(Exception):
            with self.socket(TestClient(self.app), origin="https://evil.example", cookie=cookie):
                pass

    def test_signing_out(self):
        a, b = self.signed_in(), self.signed_in()
        self.assertEqual(a.post("/auth/logout").status_code, 200)
        self.assertEqual(a.get("/api/status").status_code, 401)
        self.assertEqual(b.get("/api/status").status_code, 200)
        c = self.tunnel()
        waiting = self.start(c)                                   # a sign-in on its way back
        self.assertEqual(self.local.post("/api/weblogin").json(), {"signed_out": 1})   # !weblogin off
        self.assertEqual(b.get("/api/status").status_code, 401)
        self.assertEqual(self.back(c, waiting).status_code, 403)

    def test_sessions_survive_a_restart_and_lapse(self):
        token = self.signed_in().cookies.get(weblogin.COOKIE)
        again = weblogin.Gate({"web_hostname": HOST, "web_port": PORT, "github_user_ids": [OWNER]}, self.dir)
        self.assertTrue(again.valid(token))
        for session in again.sessions.values():
            session["expires"] = time.time() - 1
        self.assertFalse(again.valid(token))

    def test_only_sessions_github_made_for_an_allowed_account_count(self):
        token = self.signed_in().cookies.get(weblogin.COOKIE)
        legacy = "left-over-from-the-password-days"
        self.gate.sessions[weblogin._hash(legacy)] = {"created": time.time(), "expires": time.time() + 3600}
        self.gate._save()
        cfg = {"web_hostname": HOST, "web_port": PORT, "github_user_ids": [OWNER]}
        again = weblogin.Gate(cfg, self.dir)
        self.assertTrue(again.valid(token))
        self.assertFalse(again.valid(legacy))
        self.assertNotIn(weblogin._hash(legacy), again.sessions)       # dropped on load
        self.gate.sessions[weblogin._hash(legacy)] = {"created": time.time(), "expires": time.time() + 3600}
        self.assertFalse(self.gate.valid(legacy))                      # and refused while running
        removed = weblogin.Gate(dict(cfg, github_user_ids=[1]), self.dir)
        self.assertFalse(removed.valid(token))                         # an id taken out loses its sessions

    def test_nobody_gets_in_without_an_allowed_account(self):
        for extra in ({"github_user_ids": []}, {"github_client_id": ""}):
            gate, app = make(self.dir, **extra)
            c = TestClient(Scoped(app, PORT), base_url=f"https://{HOST}")
            self.assertFalse(gate.github_ready)
            page = c.get("/login").text
            self.assertNotIn("/auth/github", page)
            self.assertIn("not set up", page)
            self.assertEqual(c.get("/auth/github", follow_redirects=False).status_code, 401)
            self.assertEqual(c.get("/auth/github/callback?code=x&state=y", follow_redirects=False).status_code, 401)

    def test_the_sphere_gateway_vouches_without_a_cookie(self):
        key = os.urandom(32)
        (self.dir / "shared.key").write_text(key.hex(), encoding="utf-8")
        old = os.environ.get("SPHERE_AUTH_KEY_FILE")
        os.environ["SPHERE_AUTH_KEY_FILE"] = str(self.dir / "shared.key")
        self.addCleanup(lambda: os.environ.pop("SPHERE_AUTH_KEY_FILE") if old is None
                        else os.environ.__setitem__("SPHERE_AUTH_KEY_FILE", old))

        def mint(host=HOST, sub=OWNER, exp=60, k=key, amr=("hwk",)):
            b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()
            payload = {"sub": str(sub), "login": "x", "host": host,
                       "iat": int(time.time()), "exp": int(time.time()) + exp}
            if amr is not None:
                payload["amr"] = amr if isinstance(amr, str) else list(amr)
            body = b64(json.dumps(payload).encode())
            return f"v1.{body}." + b64(hmac.new(k, f"v1.{body}".encode(), hashlib.sha256).digest())

        c = self.tunnel()
        self.assertIn('href="/.sphere/login"', c.get("/login").text)   # offered beside GitHub
        r = c.get("/api/status", headers={"x-sphere-auth": mint()})
        self.assertEqual(r.json(), {"ok": True})
        self.assertNotIn("set-cookie", r.headers)                       # the gateway sends it every time
        self.assertEqual(c.get("/login", headers={"x-sphere-auth": mint()}, follow_redirects=False).status_code, 303)
        with c.websocket_connect("/ws", headers={"host": HOST, "origin": f"https://{HOST}",
                                                 "x-sphere-auth": mint()}) as ws:
            self.assertEqual(ws.receive_json(), {"hello": True})
        for good in (mint(amr=["device"]), mint(amr=["github"]), mint(amr=["enroll"])):
            self.assertEqual(c.get("/api/status", headers={"x-sphere-auth": good}).status_code, 200, good)
        for bad in (mint(host="other.example.com"), mint(sub=999), mint(exp=-5),
                    mint(k=os.urandom(32)), mint()[:-2] + "AA", "made-up",
                    mint(amr=["guest"]), mint(amr=["device", "guest"]), mint(amr=None), mint(amr="hwk"),
                    mint(exp=365 * 86400)):
            self.assertEqual(c.get("/api/status", headers={"x-sphere-auth": bad}).status_code, 401, bad)
        # Host header is not trusted: an assertion for another site fails even with a matching Host.
        self.assertEqual(c.get("/api/status", headers={"host": "other.example.com",
                                                       "x-sphere-auth": mint(host="other.example.com")}).status_code, 403)
        with self.assertRaises(Exception):
            with c.websocket_connect("/ws", headers={"host": HOST, "origin": f"https://{HOST}",
                                                     "x-sphere-auth": mint(host="other.example.com")}):
                pass
        self.assertEqual(c.post("/mcp", headers={"x-sphere-auth": mint()}).status_code, 404)   # still never
        (self.dir / "shared.key").unlink()                              # no key: the header means nothing
        self.assertEqual(c.get("/api/status", headers={"x-sphere-auth": mint()}).status_code, 401)

    def test_the_sphere_gateway_v2_ed25519(self):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        priv = Ed25519PrivateKey.generate()
        pem = priv.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        (self.dir / "signing.pub").write_bytes(pem)
        for name, value in (("SPHERE_AUTH_PUBLIC_KEY_FILE", str(self.dir / "signing.pub")),
                            ("SPHERE_AUTH_KEY_FILE", str(self.dir / "missing.key"))):
            old = os.environ.get(name)
            os.environ[name] = value
            self.addCleanup(lambda n=name, o=old: os.environ.pop(n, None) if o is None else os.environ.__setitem__(n, o))

        def mint(amr=("device",), signer=priv):
            b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()
            body = b64(json.dumps({"sub": str(OWNER), "login": "x", "host": HOST, "amr": list(amr),
                                   "iat": int(time.time()), "exp": int(time.time()) + 60}).encode())
            return f"v2.{body}." + b64(signer.sign(f"v2.{body}".encode()))

        c = self.tunnel()
        self.assertEqual(c.get("/api/status", headers={"x-sphere-auth": mint()}).status_code, 200)
        self.assertEqual(c.get("/api/status", headers={"x-sphere-auth": mint(amr=["guest"])}).status_code, 401)
        self.assertEqual(c.get("/api/status", headers={"x-sphere-auth": mint(signer=Ed25519PrivateKey.generate())}).status_code, 401)

    def test_off_without_a_hostname(self):
        gate = weblogin.Gate({}, self.dir)
        self.assertFalse(gate.enabled)
        self.assertFalse(gate.remote({"server": ("127.0.0.1", 8778)}))


if __name__ == "__main__":
    unittest.main()
