"""Giving her a file on her page (web/app.js): the tray, what is sent, and what is refused. A real headless
Chromium on the page's own files; the server and its socket are stand-ins. FILES_UI_SHOTS=<dir> keeps screenshots."""
import base64
import functools
import http.server
import json
import os
import threading
import unittest
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / "web"
SHOTS = os.environ.get("FILES_UI_SHOTS")
STATUS = {"name": "Nova", "boot": "1", "emotions": ["neutral"], "gestures": [], "sounds": [], "tts": False, "stt": False,
          "avatar_model": "", "max_images": 6, "max_files": 3, "max_file_bytes": 10 * 1024 * 1024, "image_max_edge": 1568}


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


class FilesUi(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from playwright.async_api import async_playwright
        self.web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(WEB)))
        threading.Thread(target=self.web.serve_forever, daemon=True).start()
        self.driver = await async_playwright().start()
        self.browser = await self.driver.chromium.launch(headless=True)
        self.sent = []

    async def asyncTearDown(self):
        await self.browser.close()
        await self.driver.stop()
        self.web.shutdown()
        self.web.server_close()

    async def open(self, **context):
        page = await (await self.browser.new_context(**context)).new_page()

        async def api(route):
            path = route.request.url.split("/", 3)[3]
            await route.fulfill(json=STATUS if path.startswith("api/status") else {})
        await page.route("**/api/**", api)

        def socket(ws):
            ws.on_message(lambda m: self.sent.append(json.loads(m)))
        await page.route_web_socket("**/ws", socket)
        await page.goto(f"http://127.0.0.1:{self.web.server_address[1]}/index.html")
        await page.wait_for_function("ws && ws.readyState === 1 && typeof attach === 'function'")
        await page.wait_for_timeout(300)
        return page

    async def user_message(self, page):
        for _ in range(50):
            found = [m for m in self.sent if m.get("type") == "user"]
            if found:
                return found[-1]
            await page.wait_for_timeout(50)
        self.fail("nothing was sent")

    async def test_a_picked_file_waits_in_the_tray_and_goes_with_the_message(self):
        for name, context in (("desktop", {"viewport": {"width": 1100, "height": 760}}),
                              ("phone", {"viewport": {"width": 390, "height": 780}, "has_touch": True, "is_mobile": True})):
            self.sent.clear()
            page = await self.open(**context)
            await page.set_input_files("#file-image", [{"name": "Tenancy agreement 2027.pdf", "mimeType": "application/pdf", "buffer": b"%PDF-1.4 x" * 9000},
                                                       {"name": "app.log.1", "mimeType": "", "buffer": b"10:00 ERROR x"}])
            await page.wait_for_selector(".attachment.file:nth-child(2)")
            self.assertEqual(await page.locator(".attachment.file b").all_text_contents(), ["Tenancy agreement 2027.pdf", "app.log.1"])
            if SHOTS:
                await page.screenshot(path=os.path.join(SHOTS, f"files-{name}.png"))
            await page.click("#btn-send")          # no words needed
            message = await self.user_message(page)
            self.assertEqual([f["name"] for f in message["files"]], ["Tenancy agreement 2027.pdf", "app.log.1"])
            self.assertEqual(base64.b64decode(message["files"][1]["data"].partition(",")[2]), b"10:00 ERROR x")
            self.assertNotIn("images", message)
            self.assertFalse(await page.is_visible("#attachments"))

    async def test_what_she_cannot_take_is_said_and_the_rest_kept(self):
        page = await self.open()
        await page.evaluate("""() => attach([new File(['x'], 'a.zip'), new File(['hello'], 'a.md'),
          new File([new Uint8Array(11 * 1048576)], 'big.log')])""")
        await page.wait_for_selector("text=big.log is too large: she can take 10 MB at a time.")
        await page.wait_for_selector("text=She can only take pictures and PDF, DOCX, LOG, TXT or MD files.")
        self.assertEqual(await page.locator(".attachment.file b").all_text_contents(), ["a.md"])
        await page.click(".attachment.file button")
        self.assertFalse(await page.is_visible("#attachments"))


if __name__ == "__main__":
    unittest.main()
