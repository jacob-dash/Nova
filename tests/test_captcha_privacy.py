"""Who solves a check stays private (app/captcha.py): nothing about the person at captcha.spherein.space
(account, login, address, browser, headers, cookies, screen) reaches the site the job is on, the job,
the queue file, the DMs or the answers, and only a security-key owner session gets in at all.

Real Ed25519 assertions (a throwaway key), a real headless Chromium for the job's tab, a local HTTP
server standing in for the site (it logs every request), and a websocket viewer carrying marker values."""
import asyncio
import base64
import http.server
import json
import os
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path

from app import captcha, sphere_auth

OWNER, STRANGER = 424242, 515151
MARKERS = {
    "login": "solver-login-zq81",
    "ip": "203.0.113.77",
    "ua": "SolverUA-7f3k",
    "cookie": "SECRETCOOKIE9x",
    "lang": "qz-QZ",
    "sub": str(OWNER),
}
SITE_PAGE = b"""<!doctype html><title>Check</title>
<p>Please verify you are human</p>
<button id=b style="position:fixed;left:0;top:0;width:400px;height:300px">I am human</button>
<input id=t style="position:fixed;left:0;top:320px;width:300px">
<script>
window.seen = [];
const keep = e => { const o = {}; for (const k in e) { const v = e[k];
  if (v === null || ['string', 'number', 'boolean'].includes(typeof v)) o[k] = v; } window.seen.push(o); };
for (const t of ['pointerdown', 'pointerup', 'mousedown', 'mouseup', 'click', 'keydown', 'keyup', 'input',
                 'paste', 'focus', 'blur', 'resize', 'visibilitychange', 'wheel', 'pointermove', 'touchstart']) addEventListener(t, keep, true);
window.env = () => ({ua: navigator.userAgent, langs: navigator.languages.join(','), w: innerWidth, h: innerHeight,
  sw: screen.width, sh: screen.height, ref: document.referrer, cookie: document.cookie,
  tz: Intl.DateTimeFormat().resolvedOptions().timeZone});
document.getElementById('b').onclick = () => fetch('/clicked', {method: 'POST', body: 'x'});
</script>"""


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Site(http.server.BaseHTTPRequestHandler):
    log = []

    def _answer(self):
        length = int(self.headers.get("content-length") or 0)
        Site.log.append({"line": self.requestline, "headers": dict(self.headers.items()),
                         "body": self.rfile.read(length).decode("latin-1") if length else ""})
        self.send_response(200)
        self.send_header("content-type", "text/html")
        self.end_headers()
        self.wfile.write(SITE_PAGE)

    do_GET = do_POST = _answer

    def log_message(self, *args):
        pass


def _b64(data):
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


class Keys:
    def __init__(self, folder):
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        self.private = Ed25519PrivateKey.generate()
        self.path = Path(folder) / "signing.pub"
        self.path.write_bytes(self.private.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))

    def mint(self, host, sub=OWNER, amr=("github", "hwk"), login=MARKERS["login"], age=0, life=60):
        now = int(time.time()) - age
        body = _b64(json.dumps({"sub": str(sub), "login": login, "host": host, "amr": list(amr),
                                "iat": now, "exp": now + life}).encode())
        return f"v2.{body}.{_b64(self.private.sign(('v2.' + body).encode()))}"


class PrivacyDesk(captcha.Desk):
    """The real desk; only its origin is http, because the test serves it without TLS."""
    @property
    def origin(self):
        return f"http://{self.hostname}"


class Privacy(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from playwright.async_api import async_playwright
        import uvicorn
        self.tmp = tempfile.TemporaryDirectory()
        self.keys = Keys(self.tmp.name)
        self.kept_env = os.environ.get("SPHERE_AUTH_PUBLIC_KEY_FILE")
        os.environ["SPHERE_AUTH_PUBLIC_KEY_FILE"] = str(self.keys.path)
        sphere_auth._cache.clear()
        # The site the job is on.
        Site.log = []
        self.site = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
        threading.Thread(target=self.site.serve_forever, daemon=True).start()
        self.site_url = f"http://127.0.0.1:{self.site.server_address[1]}/challenge?step=1"
        # The job's browser and tab.
        self.driver = await async_playwright().start()
        self.browser = await self.driver.chromium.launch(headless=True)
        self.context = await self.browser.new_context(viewport={"width": 800, "height": 600})
        self.page = await self.context.new_page()
        await self.page.goto(self.site_url)
        self.env_before = await self.page.evaluate("env()")
        # The desk, with the real verifier.
        self.port = free_port()
        self.host = f"127.0.0.1:{self.port}"
        self.data = Path(self.tmp.name) / "data"
        self.desk = PrivacyDesk({"captcha_hostname": self.host, "captcha_port": self.port,
                                 "github_user_ids": [OWNER]}, self.data)
        self.server = uvicorn.Server(uvicorn.Config(captcha.build_app(self.desk), host="127.0.0.1",
                                                    port=self.port, log_level="warning"))
        self.serving = asyncio.create_task(self.server.serve())
        while not self.server.started:
            await asyncio.sleep(0.05)
        self.item = self.desk.queue(self.page, captcha.Finding("human check"), "Nova's browser, tab 1",
                                    "opening the challenge")

    async def asyncTearDown(self):
        self.server.should_exit = True
        await self.serving
        await self.browser.close()
        await self.driver.stop()
        await asyncio.sleep(0.1)
        if self.desk._db is not None:
            self.desk._db.close()
        self.site.shutdown()
        if self.kept_env is None:
            os.environ.pop("SPHERE_AUTH_PUBLIC_KEY_FILE", None)
        else:
            os.environ["SPHERE_AUTH_PUBLIC_KEY_FILE"] = self.kept_env
        sphere_auth._cache.clear()
        self.tmp.cleanup()

    # ------------------------------------------------------------ helpers ----
    def viewer_headers(self, token):
        return {"X-Sphere-Auth": token, "CF-Connecting-IP": MARKERS["ip"], "X-Forwarded-For": MARKERS["ip"],
                "X-Real-IP": MARKERS["ip"], "User-Agent": MARKERS["ua"], "Accept-Language": MARKERS["lang"],
                "Cookie": f"sphere_session={MARKERS['cookie']}"}

    async def http(self, path, token=None, method="GET", **extra):
        import httpx
        headers = {"host": self.host, **(self.viewer_headers(token) if token else {}), **extra}
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{self.port}") as client:
            return await client.request(method, path, headers=headers)

    def connect(self, token):
        import websockets
        headers = self.viewer_headers(token)
        ua = headers.pop("User-Agent")
        return websockets.connect(f"ws://{self.host}/api/items/{self.item}/live", origin=self.desk.origin,
                                  additional_headers=headers, user_agent_header=ua, max_size=None)

    def assert_no_markers(self, text, where):
        for name, value in MARKERS.items():
            self.assertNotIn(value, text, f"{name} leaked into {where}")

    # -------------------------------------------------------------- tests ----
    async def test_only_a_security_key_owner_gets_in(self):
        good = self.keys.mint(self.host)
        self.assertEqual((await self.http("/api/items", good)).status_code, 200)
        refused = {
            "no security key": self.keys.mint(self.host, amr=("github",)),
            "device code": self.keys.mint(self.host, amr=("device",)),
            "guest link": self.keys.mint(self.host, amr=("guest",)),
            "People member": self.keys.mint(self.host, amr=("guest", "member", "hwk")),
            # An API key reads /api/items in its cut-down form (tests.test_captcha_api); here it may
            # not reach the live view or an action other than skip.
            "someone else": self.keys.mint(self.host, sub=STRANGER),
            "another site": self.keys.mint("nova.spherein.space"),
            "expired": self.keys.mint(self.host, age=300),
            "too long-lived": self.keys.mint(self.host, life=3600),
            "tampered": good[:-4] + ("AAAA" if not good.endswith("AAAA") else "BBBB"),
        }
        for why, token in refused.items():
            r = await self.http("/api/items", token)
            self.assertEqual(r.status_code, 401, why)
            self.assert_no_markers(r.text, f"the answer to {why}")
        import websockets
        with self.assertRaises(websockets.exceptions.InvalidStatus):
            async with self.connect(refused["People member"]) as ws:
                await ws.recv()

    async def test_answers_never_echo_the_viewer(self):
        token = self.keys.mint(self.host)
        for path, method in (("/api/items", "GET"), ("/", "GET"), ("/nope", "GET"), ("/api/items/999/done", "POST"),
                             ("/api/items/x/done", "POST"), ("/api/items", "DELETE"), ("/healthz", "GET"),
                             ("/login", "GET")):
            r = await self.http(path, token, method, origin=self.desk.origin)
            self.assert_no_markers(r.text + json.dumps(dict(r.headers)), f"{method} {path}")
            self.assertNotIn(token, r.text)
            if r.status_code >= 400:   # errors are JSON with plain words, never a traceback or plain text
                self.assertTrue(r.headers["content-type"].startswith("application/json"), path)
                self.assertIsInstance(r.json()["error"], str)
                self.assertNotIn("Traceback", r.text)
        r = await self.http("/healthz")
        self.assertEqual(r.json(), {"ok": True})   # open, and says nothing about the queue

    async def test_solving_reveals_nothing_about_the_solver_to_the_site(self):
        token = self.keys.mint(self.host)
        async with self.connect(token) as ws:
            frame = json.loads(await asyncio.wait_for(ws.recv(), 10))
            self.assertEqual(frame["t"], "frame")
            # Mouse at the middle of the 400x300 button, in the viewer's own (odd) picture size: the
            # desk sends only 0..1 fractions on, so the page never learns the viewer's screen.
            for e in ("move", "down", "up"):
                await ws.send(json.dumps({"t": "m", "e": e, "x": 0.25, "y": 0.25, "b": "left",
                                          "bs": 1 if e == "down" else 0, "c": 1, "ua": MARKERS["ua"],
                                          "screenX": 9999, "who": MARKERS["login"]}))
            for e in ("down", "up"):
                await ws.send(json.dumps({"t": "m", "e": e, "x": 0.1, "y": 0.55, "b": "left", "c": 1}))
            await ws.send(json.dumps({"t": "k", "e": "down", "key": "a", "code": "KeyA", "kc": 65, "text": "a",
                                      "ip": MARKERS["ip"]}))
            await ws.send(json.dumps({"t": "k", "e": "up", "key": "a", "code": "KeyA", "kc": 65}))
            await ws.send(json.dumps({"t": "text", "v": "bc", "cookie": MARKERS["cookie"]}))
            # A swipe on a phone, and a wheel: a part of the picture, or pixels; neither keeps its odd fraction.
            for way in ({"fx": 0.0123456, "fy": 0.2345678, "zoom": 3.37, "dpr": 2.625}, {"dx": 0, "dy": 33.3333}):
                await ws.send(json.dumps({"t": "w", "x": 0.7, "y": 0.8, **way, "ua": MARKERS["ua"]}))
            for _ in range(50):
                if len(await self.page.evaluate("seen.filter(e => e.type === 'wheel')")) == 2:
                    break
                await asyncio.sleep(0.1)
            for _ in range(50):
                if await self.page.input_value("#t") == "abc" and any("/clicked" in r["line"] for r in Site.log):
                    break
                await asyncio.sleep(0.1)
        self.assertEqual(await self.page.input_value("#t"), "abc")
        self.assertTrue(any("/clicked" in r["line"] for r in Site.log), "the click did not reach the page")
        # What the site saw: its request log, every event property its script could read, its environment.
        seen = await self.page.evaluate("window.seen")
        env = await self.page.evaluate("env()")
        self.assert_no_markers(json.dumps(Site.log), "the site's request log")
        self.assert_no_markers(json.dumps(seen), "the page's events")
        self.assert_no_markers(json.dumps(env), "the page's environment")
        self.assertEqual(env, self.env_before, "the page's environment changed while it was being solved")
        clicks = [e for e in seen if e.get("type") == "click"]
        self.assertEqual((clicks[0]["clientX"], clicks[0]["clientY"]), (200, 150))
        self.assertEqual([(e["deltaX"], e["deltaY"], e["deltaMode"]) for e in seen if e.get("type") == "wheel"],
                         [(10, 141, 0), (0, 33, 0)])
        self.assertEqual({e["pointerType"] for e in seen if e.get("type", "").startswith("pointer")}, {"mouse"})
        self.assertTrue(all(e.get("isTrusted") for e in seen if e.get("type") in ("click", "keydown")))

    async def test_nothing_about_the_solver_is_kept_or_sent_on(self):
        token = self.keys.mint(self.host)
        async with self.connect(token) as ws:
            await asyncio.wait_for(ws.recv(), 10)
        await self.page.set_content("<p>welcome</p>" * 200)
        r = await self.http(f"/api/items/{self.item}/done", token, "POST", origin=self.desk.origin)
        self.assertEqual(r.json()["state"], "solved")
        listing = (await self.http("/api/items", token)).text
        self.assert_no_markers(listing, "the queue listing")
        self.desk._db.execute("PRAGMA wal_checkpoint(FULL)")
        for f in self.data.rglob("*"):
            if f.is_file():
                self.assert_no_markers(f.read_bytes().decode("latin-1"), f"the stored file {f.name}")

    async def test_a_finished_item_cuts_the_live_view(self):
        """Once the item ends, the tab is the job's again: no viewer may still type into it."""
        import websockets
        token = self.keys.mint(self.host)
        async with self.connect(token) as ws:
            await asyncio.wait_for(ws.recv(), 10)
            self.desk.cancel(self.item)
            with self.assertRaises(websockets.exceptions.ConnectionClosed) as closed:
                while True:
                    await asyncio.wait_for(ws.recv(), 5)
            self.assertEqual(closed.exception.rcvd.code, 4410)
            try:
                await ws.send(json.dumps({"t": "text", "v": "late"}))
            except websockets.exceptions.ConnectionClosed:
                pass
        await asyncio.sleep(0.3)
        self.assertEqual(await self.page.input_value("#t"), "")
        self.assertEqual(self.desk._live.get(self.item), None)


if __name__ == "__main__":
    unittest.main()
