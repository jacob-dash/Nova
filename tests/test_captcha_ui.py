"""The desk's page (web/captcha) in a real browser: queue, live view, Done, an item ending under an open
view, and errors shown as words. Sign-in is stubbed here (tests/test_captcha_privacy.py covers it)."""
import asyncio
import os
import socket
import tempfile
import unittest

from app import captcha

HUMAN = "<title>Check</title><p style='font:20px sans-serif'>Please verify you are human.</p><input id=t>"
CLEAR = "<title>Home</title>" + "<p>Welcome back, lots of ordinary text here.</p>" * 60
SHOTS = os.environ.get("CAPTCHA_UI_SHOTS")   # a folder: screenshots of each step land there


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class HttpDesk(captcha.Desk):
    @property
    def origin(self):
        return f"http://{self.hostname}"


class Served(unittest.IsolatedAsyncioTestCase):
    """A served desk, a job's tab and a viewer's browser; VIEWER is what that browser is (tests/test_captcha_touch.py: a phone)."""
    VIEWER = {"viewport": {"width": 1100, "height": 760}}

    async def asyncSetUp(self):
        from playwright.async_api import async_playwright
        import uvicorn
        self.tmp = tempfile.TemporaryDirectory()
        self.port = free_port()
        self.desk = HttpDesk({"captcha_hostname": f"127.0.0.1:{self.port}", "captcha_notify": False},
                             self.tmp.name)
        self.up = True
        app = captcha.build_app(self.desk, verify=lambda headers: True)

        async def maybe_down(scope, receive, send):   # stands in for Nova being away
            if not self.up and scope["type"] == "http" and scope["path"].startswith("/api/"):
                await send({"type": "http.response.start", "status": 502, "headers": [(b"content-type", b"text/html")]})
                return await send({"type": "http.response.body", "body": b"<h1>Bad gateway</h1>"})
            return await app(scope, receive, send)

        # A limit on its end: a socket the closing browser reset is never counted as closed on Windows (asyncio's
        # proactor loop), and the server would wait for it for ever.
        self.server = uvicorn.Server(uvicorn.Config(maybe_down, host="127.0.0.1", port=self.port, log_level="warning",
                                                    timeout_graceful_shutdown=3))
        self.serving = asyncio.create_task(self.server.serve())
        while not self.server.started:
            await asyncio.sleep(0.05)
        self.driver = await async_playwright().start()
        self.browser = await self.driver.chromium.launch(headless=True)
        self.job = await (await self.browser.new_context(viewport={"width": 900, "height": 600})).new_page()
        await self.job.set_content(HUMAN)
        self.view = await (await self.browser.new_context(**self.VIEWER)).new_page()
        self.errors = []
        self.view.on("pageerror", lambda e: self.errors.append(str(e)))
        self.view.on("dialog", lambda d: asyncio.ensure_future(d.accept()))

    async def asyncTearDown(self):
        await self.browser.close()
        await self.driver.stop()
        self.server.should_exit = True
        await self.serving
        await asyncio.sleep(0.1)
        if self.desk._db is not None:
            self.desk._db.close()
        self.tmp.cleanup()
        self.assertEqual(self.errors, [])

    async def shot(self, name):
        if SHOTS:
            await self.view.screenshot(path=os.path.join(SHOTS, f"{name}.png"))

    def queue(self):
        return self.desk.queue(self.job, captcha.Finding("human check"), "Nova's browser, tab 2",
                               "opening the fares page")

    async def open_live(self):
        await self.view.goto(f"http://127.0.0.1:{self.port}/")
        await self.view.click("button.go")
        await self.view.wait_for_selector("#screen:not([hidden])", timeout=10000)


class Page(Served):
    async def test_queue_live_done_and_outcomes(self):
        await self.view.goto(f"http://127.0.0.1:{self.port}/")
        await self.view.wait_for_selector("text=Nothing waiting.")
        colours = "[getComputedStyle(document.body).backgroundColor, getComputedStyle(document.querySelector('#done')).backgroundColor]"
        self.assertEqual(await self.view.evaluate(colours), ["rgb(27, 26, 24)", "rgb(217, 119, 87)"])   # the shared theme
        item = self.queue()
        await self.view.reload()
        await self.view.wait_for_selector("text=1 waiting")
        await self.shot("1-queue")
        await self.view.click("button.go")
        await self.view.wait_for_selector("#screen:not([hidden])", timeout=10000)
        await self.shot("2-live")
        await self.view.click("#done")
        await self.view.wait_for_selector("text=The check is still there", timeout=15000)
        await self.shot("3-still-there")
        await self.job.set_content(CLEAR)
        await self.view.click("#done")
        await self.view.wait_for_selector("#flash:has-text('Passed. The job carries on.')", timeout=15000)
        self.assertEqual(self.desk.item(item)["state"], "solved")
        await self.view.wait_for_selector("#recent .state.solved")
        await self.shot("4-passed")

    async def test_an_item_ending_under_the_view_takes_it_back(self):
        item = self.queue()
        await self.open_live()
        self.desk.cancel(item)
        # The outcome replaces "This check just ended." once the queue says how it ended.
        await self.view.wait_for_selector("#flash:has-text('Cancelled. The job stops there.')", timeout=10000)
        self.assertFalse(await self.view.is_visible("#live"))

    async def test_a_link_to_a_finished_check_says_so(self):
        item = self.queue()
        self.desk.cancel(item)
        await self.view.goto(f"http://127.0.0.1:{self.port}/#{item}")
        await self.view.wait_for_selector("#flash:has-text('no longer waiting')")

    async def test_errors_become_words(self):
        self.queue()
        await self.open_live()
        self.up = False
        await self.view.click("#done")
        await self.view.wait_for_selector("#note-text:has-text('Nova is not answering right now')", timeout=10000)
        self.assertTrue(await self.view.is_enabled("#done"))   # he can try again
        await self.shot("5-nova-away")
        self.up = True


    async def test_later_retry_and_by_site(self):
        item = self.queue()
        await self.view.goto(f"http://127.0.0.1:{self.port}/")
        await self.view.click("#open button:has-text('Later')")
        await self.view.wait_for_selector("#flash:has-text('Put off: expires in')")
        self.assertGreater(self.desk.item(item)["later_ms"], 0)
        asked = []

        async def again(row):
            asked.append(row["id"])
            return {"state": "open", "tab": "9", "item": None}

        self.desk.retry_with = again
        self.desk.cancel(item)
        # The job page here is set_content (no address); a real job leaves the page's address.
        self.desk._run("UPDATE items SET retry=? WHERE id=?", ('{"url": "https://shop.example.test/fares"}', item))
        await self.view.reload()
        await self.view.click("#recent button:has-text('Retry')")
        await self.view.wait_for_selector("#flash:has-text('Opened again in tab 9')")
        self.assertEqual(asked, [item])
        await self.view.click("#by-site summary")
        await self.view.wait_for_selector("#sites td:has-text('(no site)')")
        await self.shot("6-by-site")

    async def test_the_view_closes_by_itself_once_the_check_is_gone(self):
        kept = captcha.AUTO_SECONDS
        captcha.AUTO_SECONDS = 0.3
        try:
            item = self.queue()
            await self.open_live()
            await self.job.set_content(CLEAR)
            await self.view.wait_for_selector("#flash:has-text('Passed. The job carries on.')", timeout=20000)
            self.assertEqual(self.desk.item(item)["state"], "solved")
        finally:
            captcha.AUTO_SECONDS = kept


if __name__ == "__main__":
    unittest.main()
