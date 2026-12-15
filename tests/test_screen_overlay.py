"""The on-screen note (app/screen_overlay.py, tool screen_popup).

The request, the placement and the picture are checked without a screen. The window itself (it
shows, it takes no focus, a click closes it, its time closes it, a newer note replaces it) is
checked on the real desktop only when NOVA_OVERLAY_LIVE=1, because it puts a note on the primary
monitor for a moment. No network, no services.
"""
import ctypes
import io
import json
import os
import subprocess
import sys
import time
import unittest
from ctypes import wintypes

from app import screen_overlay as so


class Request(unittest.TestCase):
    def test_text_is_needed(self):
        for args in ({}, {"text": ""}, {"text": "  \n "}, None):
            with self.assertRaises(ValueError):
                so.plan(args)

    def test_duration_is_optional_and_fits_the_text(self):
        short = so.plan({"text": "Done."})
        long = so.plan({"text": "word " * 60})
        self.assertEqual(short["seconds"], 6)
        self.assertGreater(long["seconds"], short["seconds"])
        self.assertLessEqual(so.plan({"text": "word " * 119})["seconds"], 30)
        self.assertEqual(so.plan({"text": "x", "seconds": 2.5})["seconds"], 2.5)
        self.assertEqual(so.plan({"text": "x", "seconds": "12"})["seconds"], 12)

    def test_a_duration_out_of_range_is_refused(self):
        for seconds in (0, -1, 601, "soon", float("inf"), float("nan")):
            with self.assertRaises(ValueError, msg=seconds):
                so.plan({"text": "x", "seconds": seconds})

    def test_text_is_cut_and_cleaned(self):
        spec = so.plan({"text": "a\x00b\x07c‮\r\nnext\tline  ", "title": " two\nlines \x1b "})
        self.assertEqual(spec["text"], "abc\nnext line")
        self.assertEqual(spec["heading"], "two lines")
        self.assertEqual(len(so.plan({"text": "x" * 5000})["text"]), so.MAX_TEXT)
        self.assertEqual(len(so.plan({"text": "x", "title": "t" * 500})["heading"]), so.MAX_HEADING)


class Placement(unittest.TestCase):
    def test_top_centre_of_the_work_area(self):
        x, y = so.place((700, 200), (0, 0, 3840, 2100), 1.5)
        self.assertEqual(x, (3840 - 700) // 2)
        self.assertTrue(0 <= y < 60)

    def test_a_primary_monitor_that_does_not_start_at_zero(self):
        work = (-2560, 40, 0, 1400)
        x, y = so.place((700, 200), work, 1.0)
        self.assertTrue(work[0] <= x and x + 700 <= work[2])
        self.assertTrue(work[1] <= y and y + 200 <= work[3])

    def test_it_never_leaves_a_small_work_area(self):
        work = (0, 0, 500, 180)
        picture = so.render(so.plan({"text": "word " * 100}), 2.0, room=500)
        x, y = so.place(picture.size, work, 2.0)
        self.assertGreaterEqual(x, 0)
        self.assertLessEqual(x + picture.size[0], 500)
        self.assertGreaterEqual(y, 0)


class Picture(unittest.TestCase):
    def test_a_rounded_panel_with_a_soft_edge(self):
        picture = so.render(so.plan({"text": "Build finished."}), 1.0)
        width, height = picture.size
        self.assertEqual(picture.mode, "RGBA")
        self.assertEqual(width, so.WIDTH + 2 * so.SHADOW)
        self.assertEqual(picture.getpixel((0, 0))[3], 0)                       # outside: clear
        self.assertEqual(picture.getpixel((width - 1, height - 1))[3], 0)
        middle = picture.getpixel((width // 2, so.SHADOW + 4))
        self.assertEqual(middle[3], 255)                                       # the panel: solid
        self.assertEqual(middle[:3], (0x22, 0x21, 0x1e))
        corner = picture.getpixel((so.SHADOW + 1, so.SHADOW + 1))              # just inside the square corner
        self.assertLess(corner[3], 255)                                        # rounded away, shadow only
        below = picture.getpixel((width // 2, height - so.SHADOW + 6))
        self.assertTrue(0 < below[3] < 255)                                    # the shadow under it

    def test_the_text_is_drawn_and_signed(self):
        blank = so.render(dict(text=" ", heading="", seconds=5), 1.0)
        said = so.render(so.plan({"text": "Hello there"}), 1.0)
        ink = lambda picture: sum(1 for r, g, b, a in picture.getdata() if a == 255 and r > 200 and g > 200 and b > 190)  # noqa: E731
        accent = lambda picture: sum(1 for r, g, b, a in picture.getdata() if a == 255 and r > 190 and 90 < g < 150 and b < 120)  # noqa: E731
        self.assertEqual(ink(blank), 0)
        self.assertGreater(ink(said), 40)
        self.assertGreater(accent(blank), 40)       # the bar and her name are there whatever it says

    def test_more_text_makes_it_taller_up_to_a_limit(self):
        one = so.render(so.plan({"text": "One line."}), 1.0).size[1]
        many = so.render(so.plan({"text": "word " * 40}), 1.0).size[1]
        most = so.render(so.plan({"text": "word " * 119}), 1.0).size[1]
        headed = so.render(so.plan({"text": "One line.", "title": "Heading"}), 1.0).size[1]
        self.assertGreater(many, one)
        self.assertGreater(headed, one)
        self.assertLessEqual(most, 2 * so.SHADOW + 2 * so.PAD + 30 + so.MAX_LINES * 22)

    def test_wrapping(self):
        from PIL import ImageFont
        font = ImageFont.load_default()
        lines = so.wrap("alpha beta gamma delta " * 6, font, 120)
        self.assertTrue(all(font.getlength(line) <= 120 for line in lines))
        self.assertEqual(" ".join(lines).split(), ("alpha beta gamma delta " * 6).split())
        cut = so.wrap("x" * 400, font, 120)
        self.assertTrue(all(font.getlength(line) <= 120 for line in cut))
        capped = so.wrap("word " * 400, font, 120, limit=3)
        self.assertEqual(len(capped), 3)
        self.assertTrue(capped[-1].endswith("…"))
        self.assertEqual(so.wrap("a\n\nb", font, 120), ["a", "", "b"])

    def test_it_scales_with_the_monitor(self):
        small = so.render(so.plan({"text": "Same words"}), 1.0).size
        large = so.render(so.plan({"text": "Same words"}), 2.0).size
        self.assertEqual(large[0], small[0] * 2)

    def test_pixels_for_windows_are_premultiplied_bgra(self):
        from PIL import Image
        picture = Image.new("RGBA", (2, 1), (0, 0, 0, 0))
        picture.putpixel((0, 0), (200, 100, 50, 128))
        picture.putpixel((1, 0), (10, 20, 30, 255))
        raw = so.premultiplied(picture)
        self.assertEqual(len(raw), 8)
        self.assertEqual(tuple(raw[4:8]), (30, 20, 10, 255))
        blue, green, red, alpha = raw[0:4]
        self.assertEqual(alpha, 128)
        self.assertTrue(abs(red - 100) <= 1 and abs(green - 50) <= 1 and abs(blue - 25) <= 1)


class FakeChild:
    def __init__(self, says, alive=True):
        self.stdin, self.stdout, self.alive, self.killed = io.StringIO(), io.StringIO(says), alive, False
        self.stdin.close = lambda: None           # keep what was written readable

    def poll(self):
        return None if self.alive else 1

    def kill(self):
        self.killed, self.alive = True, False


class Showing(unittest.TestCase):
    def test_the_child_gets_the_checked_request_and_she_is_not_kept_waiting(self):
        made = []

        def spawn(command, **how):
            made.append((command, how, FakeChild("shown\n")))
            return made[-1][2]
        began = time.monotonic()
        answer = so.show({"text": "Tea is ready", "seconds": 300}, spawn=spawn)
        self.assertLess(time.monotonic() - began, 1)            # not the 300 s the note stays
        command, how, child = made[0]
        self.assertEqual(command[1:], ["-m", "app.screen_overlay"])
        self.assertEqual(json.loads(child.stdin.getvalue()), dict(text="Tea is ready", heading="", seconds=300.0))
        self.assertIn("300 s", answer)
        self.assertIn("click", answer)

    def test_a_bad_request_starts_nothing(self):
        def spawn(*a, **k):
            raise AssertionError("no child for a request that was refused")
        with self.assertRaises(ValueError):
            so.show({"text": ""}, spawn=spawn)

    def test_a_window_that_did_not_open_is_an_error_with_the_reason(self):
        with self.assertRaises(RuntimeError) as failed:
            so.show({"text": "x"}, spawn=lambda *a, **k: FakeChild("OSError: the window could not be made\n", alive=False))
        self.assertIn("could not be made", str(failed.exception))


class Replies(unittest.TestCase):
    """Her replies shown instead of spoken ("Silent replies" with the pop-up choice)."""

    def setUp(self):
        so._last_reply.update(text=None, at=0.0)

    def spawner(self):
        made = []

        def spawn(command, **how):
            made.append(FakeChild("shown\n"))
            return made[-1]
        return made, spawn

    def test_a_reply_has_more_room_than_a_note_and_clears_after_20_seconds(self):
        long = "word " * 200
        reply, note = so.plan({"text": long}, reply=True), so.plan({"text": long})
        self.assertTrue(reply["reply"])
        self.assertNotIn("reply", note)
        self.assertGreater(len(reply["text"]), len(note["text"]))
        self.assertLessEqual(len(so.plan({"text": "x" * 5000}, reply=True)["text"]), so.REPLY_TEXT)
        # Short or long, a reply stays 20 s unless clicked away first.
        self.assertEqual(reply["seconds"], 20)
        self.assertEqual(so.plan({"text": "Hi."}, reply=True)["seconds"], 20)
        self.assertEqual(so.plan({"text": "Hi.", "seconds": 300}, reply=True)["seconds"], 20)
        with self.assertRaises(ValueError):
            so.plan({"text": "  "}, reply=True)

    def test_tool_args_cannot_make_a_reply(self):
        self.assertNotIn("reply", so.plan({"text": "x", "reply": True}))

    def test_a_reply_is_wider_and_sits_at_the_top_centre(self):
        spec = so.plan({"text": "word " * 200}, reply=True)
        picture = so.render(spec, 1.0)
        self.assertEqual(picture.size[0], so.REPLY_WIDTH + 2 * so.SHADOW)
        self.assertLessEqual(picture.size[1], 2 * so.SHADOW + 2 * so.PAD + 30 + so.REPLY_LINES * 22)
        work = (0, 40, 1920, 1040)
        x, y = so.place(picture.size, work, 1.0)
        self.assertEqual(x, (1920 - picture.size[0]) // 2)
        self.assertEqual(y, 40 + so.MARGIN - (so.SHADOW - so.SHADOW_DROP))
        # The window asks for the reply's place the same way as for a note's: no "middle".
        import inspect
        self.assertNotIn("middle", inspect.signature(so.place).parameters)

    def test_the_child_is_told_it_is_a_reply(self):
        made, spawn = self.spawner()
        self.assertTrue(so.show_reply("Here you go.", spawn=spawn))
        self.assertTrue(json.loads(made[0].stdin.getvalue())["reply"])

    def test_the_same_reply_from_a_second_page_shows_once(self):
        made, spawn = self.spawner()
        now = [100.0]
        clock = lambda: now[0]   # noqa: E731
        self.assertTrue(so.show_reply("Same words", spawn=spawn, clock=clock))
        self.assertFalse(so.show_reply("Same words", spawn=spawn, clock=clock))
        self.assertTrue(so.show_reply("Other words", spawn=spawn, clock=clock))
        now[0] += so.REPLY_REPEAT_SECONDS + 1
        self.assertTrue(so.show_reply("Other words", spawn=spawn, clock=clock))
        self.assertEqual(len(made), 3)

    def test_a_failed_note_is_not_counted_as_shown(self):
        with self.assertRaises(RuntimeError):
            so.show_reply("x", spawn=lambda *a, **k: FakeChild("OSError: no\n", alive=False))
        made, spawn = self.spawner()
        self.assertTrue(so.show_reply("x", spawn=spawn))


class Tool(unittest.TestCase):
    def test_she_has_it_and_it_never_asks(self):
        from app import llm, taint, toolkit, tools  # noqa: F401 (llm loads the plugins in order)
        if "screen_popup" not in toolkit.registry:
            self.skipTest("companion plugin not loaded")
        self.assertEqual(tools.approval_level("screen_popup"), "safe")
        self.assertIn("screen_popup", taint.HARMLESS)
        self.assertNotIn("screen_popup", taint.SOURCES)
        self.assertTrue(toolkit.mentions("pop up a note saying lunch"))
        self.assertIn("text", tools.validate_args("screen_popup", {}) or "")
        self.assertIsNone(tools.validate_args("screen_popup", {"text": "x"}))


@unittest.skipUnless(os.environ.get("NOVA_OVERLAY_LIVE") == "1" and sys.platform == "win32",
                     "puts a note on the primary monitor: NOVA_OVERLAY_LIVE=1 to run")
class Live(unittest.TestCase):
    def setUp(self):
        self.user = ctypes.windll.user32
        self.user.FindWindowW.restype = wintypes.HWND
        self.user.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        self.user.GetForegroundWindow.restype = wintypes.HWND
        self.user.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        self.user.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, ctypes.c_size_t, ctypes.c_ssize_t]
        self.user.IsWindowVisible.argtypes = [wintypes.HWND]
        self.user.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        self.children = []

    def tearDown(self):
        for child in self.children:
            if child.poll() is None:
                child.kill()

    def start(self, **spec):
        child = subprocess.Popen([sys.executable, "-m", "app.screen_overlay"], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.children.append(child)
        child.stdin.write(json.dumps(so.plan(spec)))
        child.stdin.close()
        self.assertEqual(child.stdout.readline().strip(), "shown")
        return child

    def window(self):
        return self.user.FindWindowW(so.WINDOW_CLASS, None)

    def test_shows_on_the_primary_monitor_without_focus_and_a_click_closes_it(self):
        before = self.user.GetForegroundWindow()
        child = self.start(text="Overlay check: this closes by itself.", seconds=30)
        time.sleep(0.5)
        hwnd = self.window()
        self.assertTrue(hwnd and self.user.IsWindowVisible(hwnd))
        self.assertEqual(self.user.GetForegroundWindow(), before)             # the keyboard stayed where it was
        style = self.user.GetWindowLongW(hwnd, -20) & 0xFFFFFFFF
        for flag, name in ((0x08000000, "no activate"), (0x00000008, "topmost"), (0x00080000, "layered"), (0x00000080, "tool window")):
            self.assertTrue(style & flag, name)
        rect, work = wintypes.RECT(), wintypes.RECT()
        self.user.GetWindowRect(hwnd, ctypes.byref(rect))
        self.user.SystemParametersInfoW(0x30, 0, ctypes.byref(work), 0)       # the primary monitor's work area
        self.assertTrue(work.left <= rect.left and rect.right <= work.right)
        self.assertTrue(work.top <= rect.top and rect.bottom <= work.bottom)
        # What a click on it sends: asked whether to activate (it must say no), then the button going up.
        answer = self.user.SendMessageW(hwnd, 0x0021, 0, 0)
        self.assertEqual(answer, 3)                                           # MA_NOACTIVATE
        self.user.PostMessageW(hwnd, 0x0202, 0, 0)
        self.assertEqual(child.wait(timeout=3), 0)                            # closed 27 s before its time
        self.assertEqual(self.user.GetForegroundWindow(), before)

    def test_its_time_closes_it(self):
        began = time.monotonic()
        child = self.start(text="Overlay check: one second.", seconds=1)
        self.assertEqual(child.wait(timeout=5), 0)
        self.assertTrue(1.0 <= time.monotonic() - began < 3.5)
        self.assertFalse(self.window())

    def test_a_newer_note_replaces_the_one_showing(self):
        first = self.start(text="Overlay check: first.", seconds=30)
        second = self.start(text="Overlay check: second.", seconds=30)
        self.assertEqual(first.wait(timeout=3), 0)
        self.assertIsNone(second.poll())
        self.user.PostMessageW(self.window(), 0x0202, 0, 0)
        self.assertEqual(second.wait(timeout=3), 0)


if __name__ == "__main__":
    unittest.main()
