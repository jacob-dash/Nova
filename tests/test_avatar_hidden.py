"""Her Live2D body is on stage when the Market Wall shows her page after loading it out of sight.

The wall keeps her page in an iframe that is hidden (display: none) behind the charts, loads it
there when she starts and again every few hours, and shows it when asked. Her page is told
whether it is shown (Avatar.setVisible). A real headless Chromium draws both pages from files on
disk: no server, no network, nothing of Nova running."""
import io
import mimetypes
import unittest
from pathlib import Path

from PIL import Image

WEB = Path(__file__).resolve().parent.parent / "web"
MODEL = "model/nova-fox/NovaFox.model3.json"
# Her page, as far as her body goes: the stage, the libraries, avatar.js, kept by Avatar.keep and
# told by the wall whether it is shown, as web/app.js does it.
NOVA = """<!doctype html><html><head><style>
html,body{margin:0;height:100%;background:#000}
#stage{position:absolute;inset:0;overflow:hidden}
#avatar{position:absolute;inset:0;width:100%;height:100%;display:block}
</style></head><body><section id="stage"><canvas id="avatar"></canvas></section>
<script src="vendor/live2dcubismcore.min.js"></script>
<script src="vendor/pixi.min.js"></script>
<script src="vendor/cubism4.min.js"></script>
<script src="avatar.js"></script>
<script>
window.log = [];
addEventListener('message', (event) => { if (event.data?.wall === 'view') Avatar.setVisible(!!event.data.shown); });
Avatar.keep('MODEL', (why, tries) => log.push(`problem ${tries}: ${why}`), (tries) => log.push(`back after ${tries}`),
  (level, why) => log.push(`level ${level}: ${why}`));
</script></body></html>""".replace("MODEL", MODEL)
# The wall: her page in a hidden iframe over the whole window, as Pepsi's market-wall/wall.html has it.
WALL = """<!doctype html><html><head><style>
html,body{margin:0;height:100%;background:#000}
#nova{position:fixed;inset:0;width:100%;height:100%;border:0}
</style></head><body><iframe id="nova" hidden></iframe>
<script>
const nova = document.getElementById('nova');
window.tell = (shown) => nova.contentWindow.postMessage({wall: 'view', shown}, '*');
window.load = () => { nova.src = 'http://nova.test/?wall=' + Date.now(); };
window.show = (shown) => { nova.hidden = !shown; tell(shown); };
setInterval(() => tell(!nova.hidden), 2000);
</script></body></html>"""


class AvatarHidden(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from playwright.async_api import async_playwright
        self.driver = await async_playwright().start()
        self.browser = await self.driver.chromium.launch(headless=True)

    async def asyncTearDown(self):
        await self.browser.close()
        await self.driver.stop()

    async def serve(self, route):
        url = route.request.url.split("?")[0]
        if url.startswith("http://wall.test/"):
            return await route.fulfill(body=WALL, content_type="text/html")
        rel = url.split("nova.test/", 1)[1]
        if rel == "":
            return await route.fulfill(body=NOVA, content_type="text/html")
        file = WEB / rel
        if not file.is_file():
            return await route.fulfill(status=404, body="")
        await route.fulfill(body=file.read_bytes(), content_type=mimetypes.guess_type(file.name)[0] or "application/octet-stream")

    async def open(self, width=800, height=450):
        context = await self.browser.new_context(viewport={"width": width, "height": height})
        self.page = await context.new_page()
        await self.page.route("http://*.test/**", self.serve)
        await self.page.goto("http://wall.test/")
        return self.page

    def nova(self):
        return next(f for f in self.page.frames if f.url.startswith("http://nova.test/"))

    async def drawn(self):
        picture = Image.open(io.BytesIO(await self.page.screenshot())).convert("L").resize((160, 90))
        return sum(1 for value in picture.tobytes() if value > 14)

    async def on_stage(self, seconds, what):
        for _ in range(int(seconds * 4)):
            if 1500 < await self.drawn() < 9000:
                return
            await self.page.wait_for_timeout(250)
        state = await self.nova().evaluate("({log, quality: Avatar.quality()})")
        self.fail(f"she is not on stage {what} ({await self.drawn()} lit): {state}")

    async def built(self, seconds=25):
        """Her body is built, out of sight. Asked from here: a hidden frame runs no waiting of Playwright's."""
        for _ in range(seconds * 4):
            frame = next((f for f in self.page.frames if f.url.startswith("http://nova.test/")), None)
            if frame and await frame.evaluate("typeof Avatar !== 'undefined' && Avatar.quality().texture > 0"):
                return
            await self.page.wait_for_timeout(250)
        self.fail("she was not built out of sight")

    async def test_loaded_behind_the_charts_then_shown(self):
        page = await self.open()
        await page.evaluate("load(); setTimeout(() => tell(false), 300)")
        await self.built()
        await page.wait_for_timeout(3000)
        await page.evaluate("show(true)")
        await self.on_stage(10, "once shown after loading out of sight")

    async def test_shown_hidden_and_shown_again(self):
        page = await self.open()
        await page.evaluate("show(true); load()")
        await self.on_stage(20, "at the start")
        await page.evaluate("show(false)")
        await page.wait_for_timeout(4000)
        await page.evaluate("show(true)")
        await self.on_stage(10, "shown again")

    async def test_window_resized_while_hidden(self):
        page = await self.open()
        await page.evaluate("load(); setTimeout(() => tell(false), 300)")
        await self.built()
        await page.set_viewport_size({"width": 600, "height": 700})
        await page.wait_for_timeout(3000)
        await page.evaluate("show(true)")
        await self.on_stage(10, "after the window changed size out of sight")

    async def test_drawing_that_broke_behind_the_charts_is_repaired_once_shown(self):
        # 2026-12-20: shown with her page alive and none of her on it, nothing logged. One frame
        # that throws ends Pixi's ticker; behind the charts nothing could notice.
        page = await self.open()
        await page.evaluate("show(true); load()")
        await self.on_stage(20, "at the start")
        await page.evaluate("show(false)")
        await self.nova().evaluate("""() => { const draw = PIXI.Renderer.prototype.render; window.broken = Infinity;
          PIXI.Renderer.prototype.render = function (...a) { if (window.broken > 0) { window.broken--; throw new Error('frame broke'); } return draw.apply(this, a); }; }""")
        await page.wait_for_timeout(3000)
        await page.evaluate("show(true)")
        await page.wait_for_timeout(1000)              # her first frames on show throw
        await self.nova().evaluate("() => { window.broken = 0; }")
        await self.on_stage(15, "shown after her drawing broke out of sight")
        await page.wait_for_timeout(1500)
        self.assertGreater(await self.nova().evaluate("Avatar.quality().drawing"), 20)


if __name__ == "__main__":
    unittest.main()
