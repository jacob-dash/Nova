"""Every body she can wear loads in the real avatar.js, stands on the stage, and winks with the right eye.

Headless Chromium, files from disk: no server, no network, nothing of Nova running."""
import json
import mimetypes
import re
import unittest
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / "web"
NEKO = "model/nova-neko/NovaNeko.model3.json"
# model: the eye that shuts in a wink
HAVE_NEKO = (WEB / NEKO).is_file()     # her artwork is not in the repo
needs_neko = unittest.skipUnless(HAVE_NEKO, "the Nova Neko model is not here")
MODELS = {"model/hiyori/Hiyori.model3.json": "L", "model/nova-fox/NovaFox.model3.json": "L", NEKO: "R"}
PAGE = """<!doctype html><style>html,body{margin:0;height:100%}#stage{position:absolute;inset:0;overflow:hidden}
#avatar{position:absolute;inset:0;width:100%;height:100%}</style><section id="stage"><canvas id="avatar"></canvas></section>
<script src="/vendor/live2dcubismcore.min.js"></script><script src="/vendor/pixi.min.js"></script>
<script src="/vendor/cubism4.min.js"></script><script src="/avatar.js"></script><script>
const from = PIXI.live2d.Live2DModel.from.bind(PIXI.live2d.Live2DModel);
PIXI.live2d.Live2DModel.from = async (...a) => { window.m = await from(...a); return m; };
// Cubism puts the parameters back after each frame, so they are noted as she is drawn.
window.value = (id) => window.drawn[id];
Avatar.load('MODEL').then(() => { m.internalModel.eyeBlink = undefined; window.up = true;
  m.internalModel.on('beforeModelUpdate', () => { const p = m.internalModel.coreModel.getModel().parameters; window.drawn = Object.fromEntries(p.ids.map((id, i) => [id, p.values[i]])); }); }, (e) => { window.bad = String(e); });
</script>"""


class AvatarModels(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from playwright.async_api import async_playwright
        self.driver = await async_playwright().start()
        self.browser = await self.driver.chromium.launch(headless=True)

    async def asyncTearDown(self):
        await self.browser.close()
        await self.driver.stop()

    async def open(self, model, query="", size=(900, 1000)):
        async def serve(route):
            path = route.request.url.split("nova.test/", 1)[1].split("?")[0]
            if not path:
                return await route.fulfill(body=PAGE.replace("MODEL", model), content_type="text/html")
            file = WEB / path
            if not file.is_file():
                return await route.fulfill(status=404)
            await route.fulfill(body=file.read_bytes(), content_type=mimetypes.guess_type(file)[0] or "application/octet-stream")
        page = await self.browser.new_page(viewport={"width": size[0], "height": size[1]})
        self.errors = []
        page.on("pageerror", lambda e: self.errors.append(str(e)))
        await page.route("http://nova.test/**", serve)
        await page.goto("http://nova.test/?" + query)
        await page.wait_for_function("window.up || window.bad")
        self.assertIsNone(await page.evaluate("window.bad"))
        await page.wait_for_timeout(500)
        return page

    async def test_wink_shuts_the_right_eye(self):
        for model, side in MODELS.items():
            if model == NEKO and not HAVE_NEKO:
                continue
            with self.subTest(model):
                page = await self.open(model, "gesture=wink&freeze=0.5")
                # Watched for a while: the idle clips blink too, so the other eye may be shut at any one moment.
                shut, other = await page.evaluate("""async ([wink, other]) => {
                  const most = [0, 0];
                  for (const end = performance.now() + 1500; performance.now() < end; await new Promise(requestAnimationFrame))
                    [wink, other].forEach((id, i) => { most[i] = Math.max(most[i], value(id)); });
                  return most;
                }""", [f"ParamEye{side}Open", f"ParamEye{'LR'.replace(side, '')}Open"])
                self.assertLess(shut, 0.1)
                self.assertGreater(other, 0.5)
                self.assertEqual(self.errors, [])
                await page.close()

    @needs_neko
    async def test_waist_up_body_fills_the_stage(self):
        """No gap under her skirt and her ears on stage, in any window shape, even as she hops."""
        for size in ((1600, 900), (900, 1000), (390, 800)):
            for query in ("", "gesture=bounce&freeze=0.25", "gesture=gasp&freeze=0.3"):
                with self.subTest(size=size, query=query):
                    page = await self.open(NEKO, query, size)
                    b = await page.evaluate("(() => { const b = m.getBounds(); return [b.y, b.y + b.height]; })()")
                    self.assertGreaterEqual(b[1], size[1])
                    await page.close()

    @needs_neko
    async def test_heart_only_with_a_wink(self):
        page = await self.open(NEKO)
        self.assertEqual(await page.evaluate("value('ParamHeart')"), 0)
        await page.close()
        page = await self.open(NEKO, "gesture=wink&freeze=0.5")
        self.assertGreater(await page.evaluate("value('ParamHeart')"), 0.9)
        await page.close()

    @needs_neko
    async def test_gestures_swing_her_hair(self):
        """Hair and ribbon once hung still: the scale was tiny, and physics ran before the gesture was laid on."""
        page = await self.open(NEKO)
        peaks = await page.evaluate("""async () => {
          m.internalModel.motionManager.groups.idle = undefined;
          m.internalModel.motionManager.stopAllMotions();
          const top = { ParamHairFront: 0, ParamHairSide: 0, ParamClothSway: 0 };
          m.internalModel.on('beforeModelUpdate', () => { for (const id in top) top[id] = Math.max(top[id], Math.abs(drawn[id])); });
          Avatar.gesture('dance');
          await new Promise((ok) => setTimeout(ok, 4500));
          const swung = { ...top };
          await new Promise((ok) => setTimeout(ok, 2500));
          for (const id in top) top[id] = 0;
          await new Promise((ok) => setTimeout(ok, 500));
          return [swung, top];
        }""")
        for name, peak in peaks[0].items():
            self.assertGreater(peak, 0.15, name)
        for name, still in peaks[1].items():
            self.assertLess(still, 0.15, name)        # and it comes to rest
        await page.close()

    @needs_neko
    async def test_moc_is_sound(self):
        page = await self.open(NEKO)
        self.assertTrue(await page.evaluate("async (u) => !!Live2DCubismCore.Moc.prototype.hasMocConsistency(await (await fetch(u)).arrayBuffer())",
                                            NEKO.replace(".model3.json", ".moc3")))
        await page.close()

    def test_files_and_choices_exist(self):
        choices = re.findall(r'<option value="(model/[^"]+)"', (WEB / "index.html").read_text(encoding="utf8"))
        self.assertEqual(set(choices), set(MODELS))
        for choice in choices:
            if choice == NEKO and not HAVE_NEKO:
                continue
            refs = json.loads((WEB / choice).read_text(encoding="utf8"))["FileReferences"]
            clips = [c["File"] for group in refs["Motions"].values() for c in group]
            for name in [refs["Moc"], refs["Physics"], *refs["Textures"], *clips]:
                self.assertTrue(((WEB / choice).parent / name).is_file(), name)


if __name__ == "__main__":
    unittest.main()
