"""Human-check desk (app/captcha.py): detection, the queue, Done, expiry, the sign-in gate and the
live view, against a real headless Chromium and pages made here (nothing is fetched)."""
import asyncio
import json
import socket
import tempfile
import unittest
from pathlib import Path

from app import captcha

PLAIN = "<title>Shop</title><h1>Welcome</h1><p>" + "Lots of ordinary text. " * 100 + "</p>"
HUMAN = "<title>Check</title><p>Please verify you are human to continue.</p>"
PRESS = "<title>Hold on</title><div id='px-captcha'></div>"
CF_BLOCK = ("<title>Attention Required! | Cloudflare</title><div id='cf-error-details'><h1>Sorry, you have been "
            "blocked</h1></div>")
CF_WAIT = "<title>Just a moment...</title><div id='challenge-stage'></div>"
SELF_CLEARS = ("<title>Just a moment...</title><div id='challenge-stage'></div><script>setTimeout(() => {"
               "document.title = 'Home'; document.body.innerHTML = '<p>home</p>'}, 1500)</script>")
BUTTON = ("<title>Check</title><p>Verify you are human</p><button id=b style='position:fixed;left:0;top:0;"
          "width:400px;height:300px' onclick=\"document.title='clicked'\">I am</button>"
          "<input id=t style='position:fixed;left:0;top:320px;width:300px'>")


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Base(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from playwright.async_api import async_playwright
        self.driver = await async_playwright().start()
        self.browser = await self.driver.chromium.launch(headless=True)
        self.context = await self.browser.new_context(viewport={"width": 800, "height": 600})
        self.page = await self.context.new_page()
        self.tmp = tempfile.TemporaryDirectory()
        self.desk = captcha.Desk({"captcha_hostname": "captcha.example.test", "github_user_ids": [1]}, self.tmp.name)

    async def asyncTearDown(self):
        await self.browser.close()
        await self.driver.stop()
        await asyncio.sleep(0.1)   # the pages' close events land first
        if self.desk._db is not None:
            self.desk._db.close()
        self.tmp.cleanup()

    def outbox(self):
        box = Path(self.tmp.name) / "discord" / "outbox"
        return [json.loads(f.read_text(encoding="utf-8"))["text"] for f in sorted(box.glob("msg-*.json"))]


class Detection(Base):
    async def look(self, html, status=None, settle=0):
        await self.page.set_content(html)
        return await captcha.inspect(self.page, status, settle=settle)

    async def test_kinds(self):
        self.assertIsNone(await self.look(PLAIN))
        self.assertEqual((await self.look(HUMAN)).kind, "human check")
        self.assertEqual((await self.look(PRESS)).kind, "press and hold check")
        self.assertEqual((await self.look(CF_WAIT)).kind, "Cloudflare challenge")
        found = await self.look(CF_BLOCK)
        self.assertTrue(found.blocked)
        found = await self.look("<title>Access Denied</title><p>You don't have permission to access this.</p>", 403)
        self.assertTrue(found.blocked)

    async def test_long_page_mentioning_robots_is_not_a_check(self):
        self.assertIsNone(await self.look(PLAIN + "<p>Are you a robot? A history of CAPTCHAs.</p>"))

    async def test_a_check_that_clears_itself_is_not_queued(self):
        self.assertIsNone(await self.look(SELF_CLEARS, settle=5))


class Queue(Base):
    async def test_done_rechecks_and_requeues_then_solves(self):
        await self.page.set_content(HUMAN)
        results = []
        item = self.desk.queue(self.page, await captcha.inspect(self.page, settle=0), "test job", "reading",
                               on_result=lambda i, s: results.append(s))
        self.assertEqual(self.desk.pending_for(self.page), item)
        self.assertIn("Human check waiting", self.outbox()[0])
        self.assertEqual(await self.desk.wait(item, 0.1), "waiting")
        self.assertEqual((await self.desk.done(item))["state"], "waiting")   # still there: back in the queue
        self.assertEqual(self.desk.item(item)["tries"], 1)
        await self.page.set_content(PLAIN)
        self.assertEqual((await self.desk.done(item))["state"], "solved")
        self.assertEqual(await self.desk.wait(item), "solved")
        self.assertEqual(results, ["solved"])
        self.assertIsNone(self.desk.pending_for(self.page))

    async def test_guard_clear_and_blocked(self):
        await self.page.set_content(PLAIN)
        self.assertEqual(await self.desk.guard(self.page, "j", "d"), "clear")
        await self.page.set_content(CF_BLOCK)
        self.assertEqual(await self.desk.guard(self.page, "j", "d"), "blocked")
        self.assertIn("blocked", self.outbox()[-1])

    async def test_expiry_and_stalled_message(self):
        await self.page.set_content(HUMAN)
        item = self.desk.queue(self.page, captcha.Finding("human check"), "slow job", "buying nothing")
        self.desk._run("UPDATE items SET added_ms = added_ms - ? WHERE id=?", (captcha.EXPIRE_MS + 1000, item))
        self.desk._live[item].viewers = 1          # open live: not yet
        self.desk.sweep()
        self.assertEqual(self.desk.item(item)["state"], "waiting")
        self.desk._live[item].viewers = 0
        self.desk.sweep()
        self.assertEqual(self.desk.item(item)["state"], "expired")
        self.assertEqual(await self.desk.wait(item), "expired")
        self.assertIn("Stalled jobs", self.outbox()[-1])
        self.assertIn("slow job", self.outbox()[-1])

    async def test_closed_tab_cancels(self):
        page = await self.context.new_page()
        await page.set_content(HUMAN)
        item = self.desk.queue(page, captcha.Finding("human check"), "j", "d")
        await page.close()
        await asyncio.sleep(0.2)
        self.assertEqual(self.desk.item(item)["state"], "cancelled")

    async def test_restart_marks_open_items_lost(self):
        await self.page.set_content(HUMAN)
        item = self.desk.queue(self.page, captcha.Finding("human check"), "j", "d")
        self.desk._db.close()
        self.desk._db = None
        again = captcha.Desk({}, self.tmp.name)
        again.db()
        self.assertEqual(again.item(item)["state"], "lost")
        self.assertEqual([r["id"] for r in again.lost_at_start], [item])
        again._db.close()
        self.desk._live.clear()


class BrowserControl(Base):
    async def test_pause_wait_and_resume(self):
        import importlib
        bc = importlib.import_module("plugins.browser_control")
        captcha._desk, kept = self.desk, captcha._desk
        bc._pages["7"] = self.page
        try:
            await self.page.set_content(HUMAN)
            said = await bc._human_check(self.page, "7", "opening example")
            self.assertIn("Paused: tab 7", said)
            item = self.desk.pending_for(self.page)
            waiting = asyncio.create_task(bc._wait("7"))
            await asyncio.sleep(0.2)
            await self.page.set_content(PLAIN)
            self.assertEqual((await self.desk.done(item))["state"], "solved")
            self.assertIn("passed the check", await waiting)
            self.assertEqual(bc._results, [])      # the waiting call reported it: no second word from her
            await self.page.set_content(CF_BLOCK)
            self.assertIn("refused the browser", await bc._human_check(self.page, "7", "x"))
            await self.page.set_content(PLAIN)
            self.assertIsNone(await bc._human_check(self.page, "7", "x"))
        finally:
            captcha._desk = kept
            bc._pages.pop("7", None)


class Web(Base):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        import uvicorn
        self.port = free_port()
        self.host = f"127.0.0.1:{self.port}"
        self.desk = captcha.Desk({"captcha_hostname": self.host, "github_user_ids": [1]}, self.tmp.name)
        self.allowed = False
        app = captcha.build_app(self.desk, verify=lambda headers: self.allowed)
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="warning"))
        self.serving = asyncio.create_task(self.server.serve())
        while not self.server.started:
            await asyncio.sleep(0.05)

    async def asyncTearDown(self):
        self.server.should_exit = True
        await self.serving
        await super().asyncTearDown()

    async def get(self, path, method="GET", **headers):
        import httpx
        headers.setdefault("host", self.host)
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{self.port}") as client:
            return await client.request(method, path, headers=headers)

    async def test_gate(self):
        self.assertEqual((await self.get("/healthz")).status_code, 200)
        self.assertEqual((await self.get("/api/items")).status_code, 401)
        r = await self.get("/", accept="text/html")
        self.assertEqual((r.status_code, r.headers["location"]), (303, "/login"))
        self.assertEqual((await self.get("/login")).headers["location"], "/.sphere/login")
        self.allowed = True
        self.assertEqual((await self.get("/api/items", host="evil.test")).status_code, 403)
        self.assertEqual((await self.get("/api/items")).status_code, 200)
        self.assertIn("script-src 'self'", (await self.get("/")).headers["content-security-policy"])
        self.assertEqual((await self.get("/api/items/1/done", "POST")).status_code, 403)   # no Origin
        r = await self.get("/api/items/99/done", "POST", origin=f"https://{self.host}")
        self.assertEqual(r.status_code, 404)

    async def test_live_view_clicks_and_types_in_the_real_tab(self):
        import websockets
        await self.page.set_content(BUTTON)
        item = self.desk.queue(self.page, captcha.Finding("human check"), "j", "d")
        url = f"ws://127.0.0.1:{self.port}/api/items/{item}/live"
        with self.assertRaises(Exception):   # signed out: refused
            async with websockets.connect(url, origin=f"https://{self.host}") as ws:
                await asyncio.wait_for(ws.recv(), 3)
        self.allowed = True
        async with websockets.connect(url, origin=f"https://{self.host}",
                                      max_size=None) as ws:
            frame = json.loads(await asyncio.wait_for(ws.recv(), 10))
            self.assertEqual(frame["t"], "frame")
            self.assertGreater(len(frame["data"]), 100)
            self.assertEqual(self.desk._live[item].viewers, 1)
            for e in ("move", "down", "up"):   # middle of the 400x300 button
                await ws.send(json.dumps({"t": "m", "e": e, "x": 200 / 800, "y": 150 / 600, "b": "left",
                                          "bs": 1 if e == "down" else 0, "c": 1}))
            for e in ("down", "up"):   # into the text box
                await ws.send(json.dumps({"t": "m", "e": e, "x": 100 / 800, "y": 330 / 600, "b": "left", "c": 1}))
            await ws.send(json.dumps({"t": "k", "e": "down", "key": "a", "code": "KeyA", "kc": 65, "text": "a"}))
            await ws.send(json.dumps({"t": "k", "e": "up", "key": "a", "code": "KeyA", "kc": 65}))
            await ws.send(json.dumps({"t": "text", "v": "bc"}))
            await ws.send(json.dumps({"t": "m", "e": "down", "x": "nan", "y": 0}))   # junk is ignored
            for _ in range(50):
                if await self.page.input_value("#t") == "abc":
                    break
                await asyncio.sleep(0.1)
        self.assertEqual(await self.page.title(), "clicked")
        self.assertEqual(await self.page.input_value("#t"), "abc")
        await asyncio.sleep(0.2)
        self.assertEqual(self.desk._live[item].viewers, 0)


if __name__ == "__main__":
    unittest.main()
