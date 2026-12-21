"""desktop_live's newer screen-agent steps (app/live_control.py with app/screen_controls.py):
steps that name a control by number, the re-read before acting, background and guide sessions,
raw clicks only near a listed control, and the per-step timing. Made-up screens, hands and clock;
nothing here touches the real desktop."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import tests  # noqa: F401  throwaway schema and registry
from app import live_control, screen_controls
from tests.test_live_desktop import Clock, Hands, Screen, session

sys.path.append(str(Path(__file__).resolve().parent.parent / "plugins"))
from plugins import desktop_live  # noqa: E402

_input, _win = desktop_live._input, desktop_live._win

REGION = (0, 0, 1920, 1080)
SAVE = {"role": "Button", "name": "Save", "value": "", "enabled": True, "bounds": (900, 600, 120, 40),
        "runtime_id": (42, 7), "password": False, "offscreen": False, "dialog": ""}
NAME = {"role": "Edit", "name": "File name", "value": "old.txt", "enabled": True, "bounds": (300, 200, 600, 40),
        "runtime_id": (42, 8), "password": False, "offscreen": False, "dialog": ""}


class ControlHands(Hands):
    """Made-up hands that can also read a control again and show an outline."""

    def __init__(self, screen, clock):
        super().__init__(screen, clock)
        self.now = {SAVE["runtime_id"]: dict(SAVE), NAME["runtime_id"]: dict(NAME)}
        self.shown = []

    def reread(self, control):
        found = self.now.get(control["runtime_id"])
        return dict(found) if found else None

    def show(self, step, point):
        self.shown.append((step["do"], point))

    def do(self, step, point):
        self.done.append((step["do"], point, (step.get("control") or {}).get("name")))
        self.effect(step, point)


class StepParsing(unittest.TestCase):
    def test_control_steps(self):
        steps = live_control.parse_steps('[{"press":3},{"press":"#4"},{"focus":2},{"type":"hi","into":"#5"}]')
        self.assertEqual([(s["do"], s["n"]) for s in steps], [("press", 3), ("press", 4), ("focus", 2), ("type", 5)])
        self.assertIsNone(live_control.parse_steps('[{"type":"hi"}]')[0]["n"])
        self.assertEqual(live_control.describe(steps[0]), "press control #3")
        self.assertEqual(live_control.describe(steps[3]), "type 2 characters into control #5")

    def test_bad_numbers_are_refused(self):
        for raw in ('{"press":0}', '{"press":"save"}', '{"focus":true}', '{"type":"x","into":-1}'):
            with self.assertRaises(live_control.StepError, msg=raw):
                live_control.parse_steps(raw)


class ControlSteps(unittest.TestCase):
    def setUp(self):
        live_control.reset()
        self.clock, self.screen = Clock(), Screen()
        self.hands = ControlHands(self.screen, self.clock)
        self.session = session(self.screen, self.clock)
        self.session.show(self.session.watcher.tick(), force=True)
        self.session.controls = screen_controls.numbered([dict(NAME), dict(SAVE)], REGION)   # #1 name, #2 save

    def tearDown(self):
        live_control.reset()

    def run_steps(self, raw, **more):
        return live_control.run_batch(self.session, live_control.parse_steps(raw), self.hands, **more)

    def test_a_listed_control_is_read_again_then_used(self):
        result = self.run_steps('[{"type":"new.txt","into":1},{"press":2}]')
        self.assertEqual(result["kind"], None)
        self.assertEqual(self.hands.done, [("type", (600, 220), "File name"), ("press", (960, 620), "Save")])

    def test_a_number_not_in_the_list_is_refused(self):
        result = self.run_steps('[{"press":9}]')
        self.assertEqual(result["kind"], "refused")
        self.assertIn("no control #9", result["why"])
        self.assertEqual(self.hands.done, [])

    def test_a_control_that_changed_since_the_list_is_refused(self):
        self.hands.now[SAVE["runtime_id"]]["name"] = "Delete"
        result = self.run_steps('[{"press":2}]')
        self.assertEqual(result["kind"], "refused")
        self.assertIn("changed since", result["why"])
        self.assertIn("name", result["why"])
        self.hands.now[SAVE["runtime_id"]].update(name="Save", bounds=(900, 640, 120, 40))
        self.assertIn("moved", self.run_steps('[{"press":2}]')["why"])
        del self.hands.now[SAVE["runtime_id"]]
        self.assertIn("gone", self.run_steps('[{"press":2}]')["why"])
        self.assertEqual(self.hands.done, [])

    def test_the_risk_check_sees_the_control_read_again(self):
        seen = []
        self.hands.risky = lambda step, point: seen.append(step.get("control", {}).get("name")) or None
        self.run_steps('[{"press":2}]')
        self.assertEqual(seen, ["Save"])

    def test_without_a_list_numbered_steps_are_refused(self):
        self.session.controls = []
        self.assertIn("no control #1", self.run_steps('[{"press":1}]')["why"])


class Background(unittest.TestCase):
    def setUp(self):
        live_control.reset()
        self.clock, self.screen = Clock(), Screen()
        self.hands = ControlHands(self.screen, self.clock)
        self.session = session(self.screen, self.clock)
        self.session.background = True
        self.session.show(self.session.watcher.tick(), force=True)
        self.session.controls = screen_controls.numbered([dict(NAME), dict(SAVE)], REGION)

    def tearDown(self):
        live_control.reset()

    def run_steps(self, raw):
        return live_control.run_batch(self.session, live_control.parse_steps(raw), self.hands)

    def test_modifier_shortcuts_are_refused(self):
        for keys in ("ctrl+s", "alt+f4", "win+r", "shift+tab"):
            result = self.run_steps(f'[{{"key":"{keys}"}}]')
            self.assertEqual(result["kind"], "refused", keys)
            self.assertIn("background", result["why"])
        self.assertEqual(self.run_steps('[{"key":"tab"}]')["kind"], None)

    def test_focus_and_enter_after_typing_into_a_control_are_refused(self):
        self.assertIn("background", self.run_steps('[{"focus":1}]')["why"])
        self.assertIn("background", self.run_steps('[{"type":"a","into":1,"enter":true}]')["why"])
        self.assertEqual(self.run_steps('[{"type":"a","into":1}]')["kind"], None)

    def test_the_users_own_mouse_and_windows_do_not_stop_her(self):
        self.hands.effect = lambda step, point: setattr(self.hands, "front", self.hands.front + 1)
        self.session.left_at = (5, 5)
        self.hands.pointer = (700, 700)                                  # the user is using the mouse
        result = self.run_steps('[{"click":[10,10]},{"click":[20,20]}]')
        self.assertEqual((result["ran"], result["kind"]), (2, None))


class GuideMode(unittest.TestCase):
    def setUp(self):
        live_control.reset()
        self.clock, self.screen = Clock(), Screen()
        self.hands = ControlHands(self.screen, self.clock)
        self.session = session(self.screen, self.clock)
        self.session.guide = True
        self.session.show(self.session.watcher.tick(), force=True)
        self.session.controls = screen_controls.numbered([dict(NAME), dict(SAVE)], REGION)

    def tearDown(self):
        live_control.reset()

    def test_it_shows_where_and_never_acts(self):
        result = live_control.run_batch(self.session, live_control.parse_steps('[{"click":[640,360]},{"press":2}]'),
                                        self.hands)
        self.assertEqual(result["kind"], None)
        self.assertEqual(self.hands.done, [])
        self.assertEqual(self.hands.shown, [("click", (960, 540)), ("press", (960, 620))])

    def test_typing_keys_and_scrolling_are_left_to_the_user(self):
        for raw in ('[{"type":"x"}]', '[{"key":"tab"}]', '[{"scroll":[10,10],"by":-3}]'):
            result = live_control.run_batch(self.session, live_control.parse_steps(raw), self.hands)
            self.assertEqual(result["kind"], "refused", raw)
            self.assertIn("guide", result["why"])
        self.assertEqual(self.hands.done, [])


class RawClicksNearControls(unittest.TestCase):
    def setUp(self):
        live_control.reset()
        self.clock, self.screen = Clock(), Screen()
        self.hands = ControlHands(self.screen, self.clock)
        self.session = session(self.screen, self.clock, raw_clicks="near_controls")
        self.session.show(self.session.watcher.tick(), force=True)
        self.session.controls = screen_controls.numbered([dict(SAVE)], REGION)

    def tearDown(self):
        live_control.reset()

    def test_a_click_off_every_listed_control_is_refused(self):
        far = live_control.run_batch(self.session, live_control.parse_steps('[{"click":[10,10]}]'), self.hands)
        self.assertEqual(far["kind"], "refused")
        self.assertIn("listed control", far["why"])
        on = live_control.run_batch(self.session, live_control.parse_steps('[{"click":[640,413]}]'), self.hands)
        self.assertEqual(on["kind"], None)                                  # 960, 620: on Save

    def test_by_default_clicks_go_anywhere(self):
        self.session.set["raw_clicks"] = "anywhere"
        far = live_control.run_batch(self.session, live_control.parse_steps('[{"click":[10,10]}]'), self.hands)
        self.assertEqual(far["kind"], None)


class Timing(unittest.TestCase):
    def test_each_step_has_its_stages_timed(self):
        live_control.reset()
        clock, screen = Clock(), Screen()
        hands = ControlHands(screen, clock)
        made = session(screen, clock)
        made.show(made.watcher.tick(), force=True)
        result = live_control.run_batch(made, live_control.parse_steps('[{"click":[1,1]},{"wait":0.5}]'), hands)
        self.assertEqual([t["step"] for t in result["timing"]], [1, 2])
        self.assertEqual(set(result["timing"][0]), {"step", "do", "check", "act", "settle"})
        self.assertGreaterEqual(result["timing"][0]["settle"], 0)
        live_control.reset()


class PluginSide(unittest.TestCase):
    """plugins/desktop_live.py's Windows hands with Windows patched out."""

    def setUp(self):
        live_control.reset()
        self.ctx = SimpleNamespace(cfg={"name": "Nova"}, job=None, last_heard=0.0)
        self.front = {"title": "notes.txt - Notepad", "exe": "notepad.exe"}
        self.patches = [patch.object(_win, "foreground", lambda: self.front),
                        patch.object(_win, "window_at", lambda x, y: self.front)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        live_control.reset()

    def test_a_pixel_click_is_asked_about_by_the_name_under_it(self):
        hands = desktop_live.Hands(self.ctx.cfg)
        step = live_control.parse_steps('{"click":[1,1]}')[0]
        with patch.object(desktop_live._uia, "at_point", lambda x, y: {"role": "Button", "name": "Delete account"}):
            self.assertIn("Delete account", hands.risk(step, (10, 10)))
        with patch.object(desktop_live._uia, "at_point",
                          lambda x, y: {"role": "Button", "name": "Cancel", "dialog": "Delete account?"}):
            self.assertIsNone(hands.risk(step, (10, 10)))
        with patch.object(desktop_live._uia, "at_point", lambda x, y: None):   # nothing readable there
            self.assertIsNone(hands.risk(step, (10, 10)))

    def test_a_named_control_is_asked_about_by_its_name(self):
        hands = desktop_live.Hands(self.ctx.cfg)
        step = dict(live_control.parse_steps('{"press":2}')[0], control=dict(SAVE, name="Send"))
        self.assertIn("Send", hands.risk(step, (960, 620)))
        step["control"] = dict(SAVE)
        self.assertIsNone(hands.risk(step, (960, 620)))

    def test_computer_click_has_the_same_name_check(self):
        from plugins import computer
        with patch.object(computer, "_point", lambda args, ctx: (10, 10, "on monitor 1")), \
                patch.object(desktop_live._uia, "at_point", lambda x, y: {"role": "Button", "name": "Buy now"}):
            self.assertIn("Buy now", computer._click_risk({"x": 1, "y": 1, "monitor": 1, "effect": "none"}, self.ctx))

    def test_frames_mask_password_fields_and_list_controls(self):
        from PIL import Image
        from app import live_frames
        clock, screen = Clock(), Screen()
        made = session(screen, clock)
        made.hwnd = 77
        records = [dict(NAME), dict(SAVE), {**NAME, "name": "Password", "password": True, "value": "hunter2",
                                            "bounds": (300, 300, 600, 40), "runtime_id": (42, 9)}]
        screen.image = Image.new("RGB", (1920, 1080), (255, 255, 255))
        with patch.object(desktop_live._uia, "read", lambda hwnd, timeout=None: records):
            text, pictures = desktop_live._frame(made, force=True)
        self.assertIn('#1 Edit "File name"', text)
        self.assertIn('#2 Button "Save"', text)
        self.assertNotIn("hunter2", text)
        self.assertNotIn("Password", text)
        picture = pictures[0][0]
        factor = 1920 / picture.size[0]
        self.assertEqual(picture.getpixel((round(600 / factor), round(320 / factor))), screen_controls.MASK)
        self.assertEqual(len(made.controls), 2)
        self.assertIsInstance(made.watcher, live_frames.Watcher)


if __name__ == "__main__":
    unittest.main()
