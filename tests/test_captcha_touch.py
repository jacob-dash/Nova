"""The live view on a phone (web/captcha): a swipe scrolls the job's page, a pinch zooms the picture only, a tap
clicks, a held finger or the Drag button drags, and the phone's keyboard types. Real touch events in a real
browser with a phone's screen, against a page shaped like the checks: small tiles, a slider, press-and-hold."""
import asyncio
import json
import unittest

from tests import test_captcha_ui as ui

CHECK = """<!doctype html><title>Check</title><style>
 body{margin:0;height:3000px;font:16px sans-serif;background:#fff} body>*{position:absolute}
 #tiles{left:300px;top:100px;width:240px;display:grid;grid-template-columns:repeat(8,30px)}
 #tiles i{height:30px;box-sizing:border-box;border:1px solid #888}
 #rail{left:40px;top:400px;width:400px;height:50px;background:#ddd} #knob{position:absolute;left:0;top:0;width:50px;height:50px;background:#36c}
 #hold{left:560px;top:400px;width:260px;height:80px;background:#8c8} #t{left:40px;top:500px;width:300px;height:40px}
</style><p>Please verify you are human.</p><div id=tiles></div><div id=rail><div id=knob></div></div>
<div id=hold>Press and hold</div><input id=t><script>
 window.seen=[]; window.tiles=[]; window.held=0; window.slid=0;
 for(let n=0;n<64;n++){const i=document.createElement('i');i.onclick=()=>tiles.push(n);document.getElementById('tiles').append(i)}
 for(const t of ['pointerdown','pointerup','pointermove','mousedown','mouseup','click','touchstart','touchend','wheel','keydown','input','resize'])
  addEventListener(t,e=>{const o={};for(const k in e){const v=e[k];if(v===null||['string','number','boolean'].includes(typeof v))o[k]=v}seen.push(o)},{capture:true,passive:true});
 let from=null; const knob=document.getElementById('knob'), hold=document.getElementById('hold'); let at=0;
 knob.onmousedown=e=>{from=e.clientX}; addEventListener('mousemove',e=>{if(from!==null)knob.style.left=(slid=Math.max(0,Math.min(350,e.clientX-from)))+'px'});
 addEventListener('mouseup',()=>{from=null}); hold.onmousedown=()=>{at=performance.now()}; hold.onmouseup=()=>{held=performance.now()-at};
</script>"""


class Phone(ui.Served):
    VIEWER = {"viewport": {"width": 390, "height": 760}, "has_touch": True, "is_mobile": True,
              "device_scale_factor": 3}

    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.job.set_content(CHECK)
        self.item = self.queue()
        await self.open_live()
        self.cdp = await self.view.context.new_cdp_session(self.view)

    # ------------------------------------------------------------ fingers ----
    async def touch(self, kind, *points):
        await self.cdp.send("Input.dispatchTouchEvent", {"type": kind, "touchPoints": [
            {"x": x, "y": y, "id": n} for n, (x, y) in enumerate(points)]})

    async def finger(self, x, y):
        """Where a spot on the job's page (900 x 600) is on the phone right now."""
        r = await self.view.evaluate("(() => { const r = document.getElementById('screen').getBoundingClientRect();"
                                     " return [r.left, r.top, r.width, r.height] })()")
        return r[0] + x / 900 * r[2], r[1] + y / 600 * r[3]

    async def move(self, start, end, steps=8, wait=0.02):
        for n in range(1, steps + 1):
            await self.touch("touchMove", tuple(a + (b - a) * n / steps for a, b in zip(start, end)))
            await asyncio.sleep(wait)

    async def swipe(self, start, end):
        await self.touch("touchStart", start)
        await self.move(start, end)
        await self.touch("touchEnd")

    async def pinch(self, middle, before, after):
        x, y = middle
        await self.touch("touchStart", (x - before, y), (x + before, y))
        for n in range(1, 9):
            half = before + (after - before) * n / 8
            await self.touch("touchMove", (x - half, y), (x + half, y))
        await self.touch("touchEnd")

    async def tap(self, point):
        await self.touch("touchStart", point)
        await self.touch("touchEnd")

    async def job_says(self, script, want, seconds=5):
        got = None
        for _ in range(int(seconds * 20)):
            got = await self.job.evaluate(script)
            if want(got):
                return got
            await asyncio.sleep(0.05)
        self.fail(f"{script} stayed {got}")

    async def zoom(self):
        return await self.view.evaluate("(() => { const s = document.getElementById('screen');"
                                        " return s.getBoundingClientRect().width / s.offsetWidth })()")

    async def buttons_pressed(self):
        return await self.job.evaluate("seen.filter(e => e.type === 'mousedown').length")

    # -------------------------------------------------------------- tests ----
    async def test_a_swipe_scrolls_the_page_and_presses_nothing(self):
        await self.swipe(await self.finger(200, 450), await self.finger(200, 150))
        await self.job_says("scrollY", lambda y: 250 <= y <= 320)   # the page follows the finger, one to one
        await self.swipe(await self.finger(200, 150), await self.finger(200, 450))
        await self.job_says("scrollY", lambda y: y < 50)
        self.assertEqual(await self.buttons_pressed(), 0)

    async def test_a_tap_clicks_once_where_the_finger_was(self):
        await self.tap(await self.finger(690, 440))
        await self.job_says("seen.filter(e => e.type === 'click').length", lambda n: n == 1)
        x, y = await self.job.evaluate("(() => { const c = seen.find(e => e.type === 'click'); return [c.clientX, c.clientY] })()")
        self.assertAlmostEqual(x, 690, delta=3)
        self.assertAlmostEqual(y, 440, delta=3)
        self.assertEqual(await self.job.evaluate("scrollY"), 0)

    async def test_a_pinch_zooms_only_the_picture_and_taps_still_hit(self):
        await self.shot("t1-phone")
        await self.pinch(await self.finger(420, 220), 30, 120)
        self.assertAlmostEqual(await self.zoom(), 4, delta=0.3)
        await self.shot("t2-zoomed")
        # Tile 27 of the 8 x 8 grid of 30 px tiles: under 13 px wide on the phone before the zoom.
        await self.tap(await self.finger(300 + 3 * 30 + 15, 100 + 3 * 30 + 15))
        await self.job_says("tiles", lambda t: t == [27])
        self.assertEqual(await self.job.evaluate("[scrollY, innerWidth, innerHeight, visualViewport.scale]"), [0, 900, 600, 1])
        self.assertEqual(await self.job.evaluate("seen.filter(e => e.type === 'wheel' || e.type === 'resize').length"), 0)
        await self.pinch((195, 300), 120, 20)   # back out: never smaller than the whole picture
        self.assertAlmostEqual(await self.zoom(), 1, delta=0.01)

    async def test_zoomed_in_a_swipe_first_moves_the_picture_then_the_page(self):
        await self.pinch(await self.finger(420, 300), 30, 120)
        before = await self.finger(420, 300)
        await self.swipe((200, 400), (140, 370))
        after = await self.finger(420, 300)
        self.assertAlmostEqual(after[0] - before[0], -60, delta=3)
        self.assertEqual(await self.job.evaluate("seen.filter(e => e.type === 'wheel').length"), 0)
        for _ in range(6):
            await self.swipe((200, 500), (200, 200))
        await self.job_says("scrollY", lambda y: y > 100)
        self.assertEqual(await self.buttons_pressed(), 0)

    async def test_the_drag_button_makes_a_finger_hold_the_mouse(self):
        await self.view.tap("#drag")
        self.assertEqual(await self.view.get_attribute("#drag", "aria-pressed"), "true")
        await self.shot("t3-drag")
        await self.swipe(await self.finger(65, 425), await self.finger(315, 425))
        await self.job_says("slid", lambda v: 240 <= v <= 260)
        await self.job_says("seen.filter(e => e.type === 'mouseup').length", lambda n: n == 1)
        self.assertEqual(await self.job.evaluate("scrollY"), 0)
        await self.touch("touchStart", await self.finger(690, 440))
        await asyncio.sleep(1)
        await self.touch("touchEnd")
        await self.job_says("held", lambda ms: ms > 850)
        await self.view.tap("#drag")   # off again: the next finger scrolls
        await self.swipe(await self.finger(200, 450), await self.finger(200, 250))
        await self.job_says("scrollY", lambda y: y > 150)

    async def test_a_finger_held_still_presses_and_can_then_drag(self):
        await self.touch("touchStart", await self.finger(690, 440))
        await asyncio.sleep(1.5)
        await self.touch("touchEnd")
        await self.job_says("held", lambda ms: ms > 850)
        start, end = await self.finger(65, 425), await self.finger(315, 425)
        await self.touch("touchStart", start)
        await asyncio.sleep(0.7)
        await self.move(start, end)
        await self.touch("touchEnd")
        await self.job_says("slid", lambda v: 240 <= v <= 260)
        self.assertEqual(await self.job.evaluate("scrollY"), 0)

    async def test_a_second_finger_lets_go_of_the_press(self):
        """Never a mouse button left down on the job's page, whatever the fingers do."""
        await self.view.tap("#drag")
        a, b = await self.finger(300, 300), await self.finger(500, 300)
        await self.touch("touchStart", a)
        await self.touch("touchStart", a, b)
        await self.touch("touchEnd")
        await self.touch("touchStart", a)
        await self.touch("touchCancel")
        await self.job_says("[seen.filter(e => e.type === 'mousedown').length, seen.filter(e => e.type === 'mouseup').length]",
                            lambda n: n == [2, 2])

    async def test_a_view_that_ends_in_a_press_lets_go_of_the_button(self):
        """The phone sleeps, or the check is passed, while the finger still holds: the job gets its tab without a button down."""
        await self.view.tap("#drag")
        for n, end in enumerate((lambda: self.view.evaluate("socket.close()"), lambda: self.desk.cancel(self.item)), 1):
            await self.view.wait_for_selector("#screen:not([hidden])", timeout=15000)
            await self.touch("touchStart", await self.finger(690, 440))
            await self.job_says("seen.filter(e => e.type === 'mousedown').length", lambda v: v == n)
            self.assertEqual(await self.job.evaluate("seen.filter(e => e.type === 'mouseup').length"), n - 1)
            done = end()
            if asyncio.iscoroutine(done):
                await done
            await self.job_says("seen.filter(e => e.type === 'mouseup').length", lambda v: v == n)
            await self.touch("touchEnd")

    async def test_a_finger_whose_end_was_never_told_does_not_spoil_the_next(self):
        await self.view.evaluate("fingers.set(99, {clientX: 1, clientY: 1})")
        await self.tap(await self.finger(690, 440))
        await self.job_says("seen.filter(e => e.type === 'click').length", lambda n: n == 1)
        await self.view.tap("#drag")
        await self.touch("touchStart", await self.finger(690, 440))
        await self.view.evaluate("(() => { const [id, e] = [...fingers][0]; fingers.clear(); fingers.set(98, e); $('drag').click(); })()")
        await self.touch("touchEnd")                     # an end that is not known to belong to it
        self.assertEqual(await self.job.evaluate("seen.filter(e => e.type === 'mouseup').length"), 1)
        await self.swipe(await self.finger(200, 450), await self.finger(200, 250))
        await self.job_says("seen.filter(e => e.type === 'mouseup').length", lambda n: n == 2)

    async def test_a_tab_that_is_gone_is_said_not_waited_for(self):
        await self.job.close()
        await self.view.wait_for_selector("#queue:not([hidden])", timeout=20000)
        self.assertIn("The job stops there", await self.view.inner_text("#flash"))

    async def test_the_far_corner_is_still_on_the_page(self):
        await self.view.evaluate("press({x: 0.99999, y: 0.99999}); release({x: 1, y: 1})")
        await self.job_says("seen.filter(e => e.type === 'mousedown').map(e => [e.clientX, e.clientY])", lambda v: v == [[899, 599]])

    async def test_what_is_typed_while_the_view_is_down_arrives_when_it_is_back(self):
        await self.tap(await self.finger(150, 520))
        await self.job_says("document.activeElement.id", lambda i: i == "t")
        await self.view.tap("#typed")
        await self.view.keyboard.type("ab")
        await self.job_says("t.value", lambda v: v == "ab")
        await self.view.evaluate("socket.close()")
        await self.view.wait_for_selector("#reconnect:not([hidden])")
        await self.view.keyboard.type("c1")
        await self.job_says("t.value", lambda v: v == "abc1", 10)     # and it came back by itself
        self.assertEqual(await self.view.input_value("#typed"), "abc1")

    async def test_a_view_that_only_looks_alive_is_replaced_on_waking(self):
        await self.view.evaluate("window.old = socket; socket.send = () => {}; socket.onmessage = null;"
                                 " document.dispatchEvent(new Event('visibilitychange'))")
        for _ in range(150):
            if await self.view.evaluate("Boolean(socket && socket !== old && gotFrame)"):
                break
            await asyncio.sleep(0.1)
        else:
            self.fail("the dead view was kept")
        await self.view.evaluate("window.old = socket; document.dispatchEvent(new Event('visibilitychange'))")
        await asyncio.sleep(7)
        self.assertTrue(await self.view.evaluate("socket === old"))    # one that answers stays

    async def test_the_phone_keyboard_types_into_the_page_as_it_goes(self):
        await self.tap(await self.finger(150, 520))
        await self.job_says("document.activeElement.id", lambda i: i == "t")
        await self.view.tap("#typed")
        await self.view.keyboard.type("Crab7")
        await self.job_says("t.value", lambda v: v == "Crab7")
        await self.view.keyboard.press("Backspace")
        await self.job_says("t.value", lambda v: v == "Crab")
        # A suggestion the keyboard puts in replaces the word: what was sent is taken back first.
        await self.view.evaluate("(() => { const i = document.getElementById('typed'); i.value = 'Crash x';"
                                 " i.dispatchEvent(new InputEvent('input', {bubbles: true})) })()")
        await self.job_says("t.value", lambda v: v == "Crash x")
        await self.view.tap("#backspace")
        await self.job_says("t.value", lambda v: v == "Crash ")
        await self.view.tap("#typed")
        await self.view.keyboard.press("Enter")
        await self.job_says("seen.filter(e => e.type === 'keydown' && e.key === 'Enter').length", lambda n: n == 1)
        self.assertEqual(await self.view.input_value("#typed"), "")   # the next field starts empty
        self.assertEqual(await self.job.input_value("#t"), "Crash ")

    async def test_everything_is_on_the_screen_and_big_enough(self):
        for name in ("#back", "#done", "#cancel", "#later", "#drag", "#typed", "#enter", "#backspace", "#tabkey"):
            box = await self.view.locator(name).bounding_box()
            self.assertGreaterEqual(box["height"], 36, name)
            self.assertGreaterEqual(box["x"], 0, name)
            self.assertLessEqual(box["x"] + box["width"], 390, name)
            self.assertLessEqual(box["y"] + box["height"], 760, name)
        # Under 16 px an iPhone zooms the whole page when the box is tapped.
        self.assertGreaterEqual(await self.view.evaluate("parseFloat(getComputedStyle(document.getElementById('typed')).fontSize)"), 16)
        await self.view.set_viewport_size({"width": 760, "height": 360})   # on its side
        await asyncio.sleep(0.3)
        await self.shot("t4-sideways")
        for name in ("#done", "#drag", "#typed"):
            box = await self.view.locator(name).bounding_box()
            self.assertLessEqual(box["y"] + box["height"], 360, name)
        self.assertGreater((await self.view.locator("#screen").bounding_box())["height"], 180)

    async def test_a_dropped_view_comes_back_when_the_phone_does(self):
        await self.view.evaluate("socket.close()")
        await self.view.wait_for_selector("#reconnect:not([hidden])")
        await self.view.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        await self.view.wait_for_selector("#screen:not([hidden])", timeout=10000)

    async def test_the_site_learns_nothing_of_the_phone(self):
        """Mouse events only, no touch, and no number of the phone's: its screen, density or zoom."""
        env = "JSON.stringify([innerWidth, innerHeight, screen.width, screen.height, devicePixelRatio, navigator.userAgent, navigator.maxTouchPoints])"
        before = await self.job.evaluate(env)
        await self.pinch(await self.finger(420, 300), 30, 90)
        await self.tap(await self.finger(420, 300))
        await self.job_says("seen.filter(e => e.type === 'click').length", lambda n: n == 1)
        await self.pinch((195, 300), 120, 20)
        await self.swipe(await self.finger(200, 450), await self.finger(200, 250))
        await self.job_says("scrollY", lambda y: y > 100)
        self.assertEqual(await self.job.evaluate(env), before)
        seen = json.loads(await self.job.evaluate("JSON.stringify(seen)"))
        self.assertFalse([e for e in seen if e["type"].startswith("touch")])
        self.assertEqual({e["pointerType"] for e in seen if e["type"] in ("pointerdown", "pointerup", "pointermove")}, {"mouse"})
        for e in seen:
            if e["type"].startswith("pointer"):
                self.assertEqual((e["clientX"], e["clientY"]), (int(e["clientX"]), int(e["clientY"])))
            if e["type"] == "wheel":
                self.assertEqual((e["deltaY"], e["deltaX"]), (int(e["deltaY"]), int(e["deltaX"])))
                self.assertEqual(e["deltaMode"], 0)


if __name__ == "__main__":
    unittest.main()
