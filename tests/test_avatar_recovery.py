"""Her Live2D body comes back by itself when the graphics card takes it away (web/avatar.js keep).

A real headless Chromium draws her from the files in web/, handed to it straight from disk: no
server, no network, nothing of Nova running. The losses are made the way a struggling graphics
card makes them: the drawing context is taken away and not given back, there is none to be had,
or a library never arrived. She counts as on stage when the picture of the page shows her."""
import io
import mimetypes
import unittest
from pathlib import Path

from PIL import Image

WEB = Path(__file__).resolve().parent.parent / "web"
MODEL = "model/nova-fox/NovaFox.model3.json"
PAGE = """<!doctype html><html><head><style>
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
window.start = () => { Avatar.keep('MODEL', (why, tries) => log.push(`problem ${tries}: ${why}`),
  (tries) => log.push(`back after ${tries}`), (level, why) => log.push(`level ${level}: ${why}`)); };
// The context of the canvas now on stage is taken away, as the graphics card does it. given back:
// false leaves it lost for good (Pixi asks for it back at once, which works for a loss made this way).
window.lose = (givenBack) => {
  const canvas = document.getElementById('avatar');
  const lost = (canvas.getContext('webgl2') || canvas.getContext('webgl')).getExtension('WEBGL_lose_context');
  if (!givenBack) lost.restoreContext = () => {};
  lost.loseContext();
};
</script></body></html>""".replace("MODEL", MODEL)
# No graphics context to be had while window.glOff is set, as when the card has none to give.
NO_GL = """(() => { const real = HTMLCanvasElement.prototype.getContext; window.glOff = true;
  HTMLCanvasElement.prototype.getContext = function (kind, ...rest) {
    return window.glOff && /webgl/.test(kind) ? null : real.call(this, kind, ...rest); }; })()"""


class AvatarRecovery(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from playwright.async_api import async_playwright
        self.driver = await async_playwright().start()
        self.browser = await self.driver.chromium.launch(headless=True)
        self.refused = {}          # path -> how many more requests for it fail

    async def asyncTearDown(self):
        await self.browser.close()
        await self.driver.stop()

    async def serve(self, route):
        rel = route.request.url.split("?")[0].split("nova.test/", 1)[1]
        if self.refused.get(rel, 0) > 0:
            self.refused[rel] -= 1
            return await route.abort()
        if rel == "":
            return await route.fulfill(body=PAGE, content_type="text/html")
        file = WEB / rel
        if not file.is_file():
            return await route.fulfill(status=404, body="")
        await route.fulfill(body=file.read_bytes(), content_type=mimetypes.guess_type(file.name)[0] or "application/octet-stream")

    async def open(self, before=""):
        context = await self.browser.new_context(viewport={"width": 800, "height": 450})
        self.page = await context.new_page()
        await self.page.route("http://nova.test/**", self.serve)
        if before:
            await self.page.add_init_script(before)
        await self.page.goto("http://nova.test/")
        return self.page

    async def drawn(self):
        """How much of the picture of the page is her (the page behind her is black)."""
        picture = Image.open(io.BytesIO(await self.page.screenshot())).convert("L").resize((160, 90))
        return sum(1 for value in picture.tobytes() if value > 14)

    async def gone(self):
        """Not there: nothing of her (a canvas whose context is lost may also show as one blank sheet)."""
        return not 1500 < await self.drawn() < 9000

    async def on_stage(self, seconds, what):
        for _ in range(int(seconds * 4)):
            if not await self.gone():      # she fills about a quarter of the picture
                return
            await self.page.wait_for_timeout(250)
        self.fail(f"she is not on stage {what}: {await self.page.evaluate('log')}")

    async def log(self):
        return await self.page.evaluate("log")

    async def logged(self, line, seconds=4):
        """The keeper looks at her once a second: what it reports follows her return by up to that."""
        try:
            await self.page.wait_for_function("line => log.includes(line)", arg=line, timeout=seconds * 1000)
        except Exception:
            self.fail(f"{line!r} was not reported: {await self.log()}")

    async def quality(self):
        return await self.page.evaluate("Avatar.quality()")

    async def test_a_context_lost_and_not_given_back_is_rebuilt(self):
        page = await self.open()
        await page.evaluate("start()")
        await self.on_stage(10, "at the start")
        await page.evaluate("lose(false)")
        await page.wait_for_timeout(1000)
        self.assertTrue(await self.gone())
        await self.on_stage(20, "after her context was lost")
        await self.logged("back after 1")
        self.assertIn("problem 1: lost the graphics context", await self.log())

    async def test_a_context_lost_while_she_was_loading_is_noticed(self):
        # The card is still struggling when she is built: the new context goes before she has
        # finished loading. Nothing was listening yet, and she stayed gone for good.
        page = await self.open()
        await page.evaluate("start(); setTimeout(() => lose(false), 30)")
        await self.on_stage(25, "after losing the context mid-load")
        await self.logged("back after 1")

    async def test_no_context_at_the_first_load_is_not_remembered_for_good(self):
        # Pixi asks once whether WebGL works and keeps the answer: a "no" at the first load (the
        # card had nothing to give just then) made every later attempt fail without trying.
        page = await self.open(NO_GL)
        await page.evaluate("start()")
        await page.wait_for_timeout(3000)
        self.assertTrue(await self.gone())
        await page.evaluate("window.glOff = false")
        await self.on_stage(40, "once a context could be had again")

    async def test_no_context_for_a_while_after_a_loss(self):
        page = await self.open(NO_GL)
        await page.evaluate("window.glOff = false; start()")
        await self.on_stage(10, "at the start")
        await page.evaluate("lose(false); window.glOff = true")
        await page.wait_for_timeout(12000)
        self.assertTrue(await self.gone())
        await page.evaluate("window.glOff = false")
        await self.on_stage(40, "once a context could be had again")

    async def test_a_library_that_never_arrived_is_fetched_again(self):
        # Her page was loaded while the server was restarting and one script did not come: every
        # attempt then failed the same way ("PIXI is not defined", 60 times in the log).
        self.refused["vendor/pixi.min.js"] = 1
        self.refused["vendor/cubism4.min.js"] = 1
        page = await self.open()
        await page.evaluate("start()")
        await self.on_stage(25, "after the missing libraries were fetched again")

    async def test_a_context_given_back_at_once_needs_no_rebuild(self):
        page = await self.open()
        await page.evaluate("start()")
        await self.on_stage(10, "at the start")
        await page.evaluate("lose(true)")
        await page.wait_for_timeout(1500)
        await self.on_stage(5, "after the context came back")
        await page.wait_for_timeout(8000)
        self.assertEqual([line for line in await self.log() if line.startswith("problem")], [])

    async def test_she_is_lighter_on_the_card_after_each_loss_and_full_again_after_a_calm_spell(self):
        page = await self.open()
        await page.evaluate("Avatar.timing.calmMs = 15000; start()")
        await self.on_stage(10, "at the start")
        full = await self.quality()
        self.assertEqual((full["level"], full["fps"], full["antialias"], full["texture"]), (0, 60, True, 2048))
        whole = await self.drawn()

        await page.evaluate("lose(false)")
        await page.wait_for_function("Avatar.quality().level === 1", timeout=15000)
        await self.on_stage(20, "after the first loss")
        first = await self.quality()
        self.assertEqual((first["fps"], first["antialias"], first["texture"]), (30, True, 2048))

        await page.evaluate("lose(false)")
        await page.wait_for_function("Avatar.quality().level === 2", timeout=15000)
        await self.on_stage(20, "after the second loss")
        second = await self.quality()
        self.assertEqual((second["fps"], second["antialias"], second["texture"], second["resolution"]), (20, False, 1024, 1))
        # Smaller textures and no smoothing, but still all of her, the same size.
        self.assertAlmostEqual(await self.drawn(), whole, delta=whole * 0.12)

        # Left in peace she goes back up, a step at a time, and is rebuilt with her full look.
        await page.wait_for_function("Avatar.quality().level === 0", timeout=60000)
        await self.on_stage(20, "back at her full look")
        again = await self.quality()
        self.assertEqual((again["fps"], again["antialias"], again["texture"]), (60, True, 2048))
        self.assertIn("level 1: lost the graphics context", await self.log())

    async def test_the_frame_rate_is_capped(self):
        page = await self.open()
        await page.evaluate("start()")
        await self.on_stage(10, "at the start")
        await page.wait_for_timeout(1500)
        self.assertLessEqual((await self.quality())["drawing"], 66)       # frames a second she is drawn at

    async def test_load_alone_still_shows_her(self):
        # The call view (discord/view.html) builds her once with Avatar.load and no keeper.
        page = await self.open()
        await page.evaluate(f"Avatar.load('{MODEL}')")
        await self.on_stage(10, "from load alone")


if __name__ == "__main__":
    unittest.main()
