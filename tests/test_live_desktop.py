"""The live desktop loop (app/live_frames.py, app/live_control.py, plugins/desktop_live.py):
made-up screens, a made-up mouse and a made-up clock. Nothing here captures the real screen,
moves the real mouse or calls a model."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image, ImageDraw

from app import live_control, live_frames

sys.path.append(str(Path(__file__).resolve().parent.parent / "plugins"))
from plugins import desktop_live  # noqa: E402

_input, _win = desktop_live._input, desktop_live._win


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class Screen:
    """A 1920x1080 desktop that tests draw on. grab() is what a capture sees."""

    def __init__(self, size=(1920, 1080)):
        self.image = Image.new("RGB", size, (30, 30, 30))
        self.grabs = 0

    def draw(self, box, colour=(240, 240, 240)):
        ImageDraw.Draw(self.image).rectangle(box, fill=colour)

    def grab(self):
        self.grabs += 1
        return live_frames.Frame(self.image.copy(), 0, 0)


class Hands:
    """The mouse and keyboard, on paper. Each do() may change the screen."""

    def __init__(self, screen, clock):
        self.screen, self.clock = screen, clock
        self.done, self.pointer, self.front = [], (5, 5), 1
        self.risky = lambda step, point: None
        self.refused = lambda step: None
        self.effect = lambda step, point: None   # what the step does to the screen

    def cursor(self):
        return self.pointer

    def foreground(self):
        return self.front

    def refuse(self, step):
        return self.refused(step)

    def risk(self, step, point):
        return self.risky(step, point)

    def do(self, step, point):
        self.done.append((step["do"], point))
        if point:
            self.pointer = point
        self.effect(step, point)


def session(screen, clock, **settings):
    chosen = dict(settle_quiet=0.3, settle_max=2.0, **settings)
    made = live_control.Session("test", "monitor 1", screen.grab, chosen, usd_per_mtok=2.0,
                                clock=clock, sleep=clock.sleep)
    live_control.begin(made)
    return made


class FrameTests(unittest.TestCase):
    def test_the_same_picture_is_no_change(self):
        screen = Screen()
        self.assertFalse(live_frames.compare(screen.grab(), screen.grab()))

    def test_a_small_change_is_seen_and_placed(self):
        screen = Screen()
        before = screen.grab()
        screen.draw((900, 500, 912, 516))            # about one typed letter
        change = live_frames.compare(before, screen.grab())
        self.assertTrue(change)
        left, top, right, bottom = change.box
        self.assertTrue(left <= 900 and right >= 912 and top <= 500 and bottom >= 516, change.box)
        self.assertLess(right - left, 60)
        self.assertLess(change.share, 0.01)

    def test_noise_below_the_step_is_no_change(self):
        screen = Screen()
        before = screen.grab()
        screen.image = Image.new("RGB", screen.image.size, (34, 34, 34))   # a 4-level flicker
        self.assertFalse(live_frames.compare(before, screen.grab()))

    def test_another_size_always_differs(self):
        self.assertTrue(live_frames.compare(Screen().grab(), Screen((1280, 720)).grab()))
        self.assertTrue(live_frames.compare(None, Screen().grab()))

    def test_the_model_picture_is_shrunk_and_positions_map_back(self):
        frame = live_frames.Frame(Image.new("RGB", (3840, 2160)), left=-2160, top=40)
        self.assertEqual(frame.picture(1280).size, (1280, 720))
        self.assertEqual(frame.tokens(1280), 1229)                      # 1280 * 720 / 750, rounded up
        self.assertEqual(frame.to_screen(640, 360, 1280), (-2160 + 1920, 40 + 1080))
        small = live_frames.Frame(Image.new("RGB", (800, 600)))
        self.assertEqual(small.picture(1280).size, (800, 600))          # never enlarged
        self.assertEqual(small.to_screen(10, 20, 1280), (10, 20))

    def test_settings_come_from_config_over_the_defaults(self):
        chosen = live_frames.settings({"live_desktop": {"fps": 4, "nonsense": 1, "max_edge": None}})
        self.assertEqual((chosen["fps"], chosen["max_edge"]), (4, 1280))
        self.assertNotIn("nonsense", chosen)
        self.assertEqual(live_frames.settings({})["stop_hotkey"], "ctrl+alt+esc")


class WatcherTests(unittest.TestCase):
    def setUp(self):
        self.clock, self.screen = Clock(), Screen()
        self.watcher = live_frames.Watcher(self.screen.grab, 2.0, self.clock, self.clock.sleep)

    def test_unchanged_captures_are_counted_and_cost_nothing(self):
        for _ in range(10):
            self.watcher.tick()
            self.clock.sleep(0.5)
        self.assertEqual((self.watcher.captures, self.watcher.changes), (10, 1))   # only the first is new

    def test_settle_waits_for_the_screen_to_stop_changing(self):
        self.watcher.tick()
        moves = iter(range(3))
        real = self.screen.grab

        def animating():
            step = next(moves, None)
            if step is not None:
                self.screen.draw((100 + 200 * step, 100, 250 + 200 * step, 250))
            return real()

        self.watcher.grab = animating
        began = self.clock()
        _, settled = self.watcher.settle(0.3, 5.0)
        self.assertTrue(settled)
        self.assertGreaterEqual(self.clock() - began, 0.3)
        self.assertLess(self.clock() - began, 2.0)

    def test_settle_gives_up_on_a_screen_that_never_rests(self):
        flip = [0]
        real = self.screen.grab

        def video():   # something new somewhere else with every capture: a page still loading
            flip[0] += 1
            self.screen.draw((40 * flip[0], 0, 40 * flip[0] + 30, 400), (255, 255, 255))
            return real()

        self.watcher.grab = video
        began = self.clock()
        _, settled = self.watcher.settle(0.3, 1.0)
        self.assertFalse(settled)
        self.assertLess(self.clock() - began, 1.5)

    def test_wait_change_returns_when_something_moves(self):
        seen = self.watcher.tick()
        count = [0]
        real = self.screen.grab

        def later():
            count[0] += 1
            if count[0] == 4:
                self.screen.draw((500, 500, 700, 700))
            return real()

        self.watcher.grab = later
        _, change = self.watcher.wait_change(seen, 30)
        self.assertTrue(change)
        self.assertEqual(count[0], 4)
        _, change = self.watcher.wait_change(self.watcher.latest, 2)
        self.assertFalse(change)


class RestlessTests(unittest.TestCase):
    """A desktop with something that never holds still on it (a video, a ticker)."""

    def setUp(self):
        self.clock, self.screen = Clock(), Screen()
        self.playing, self.flip = True, 0
        real = self.screen.grab

        def grab():
            if self.playing:
                self.flip += 1
                self.screen.draw((1200, 100, 1800, 500), (200, 40, 40) if self.flip % 2 else (40, 40, 200))
            return real()

        self.watcher = live_frames.Watcher(grab, 2.0, self.clock, self.clock.sleep)

    def test_a_playing_video_stops_counting_after_two_changes(self):
        changed = []
        for _ in range(8):
            before = self.watcher.changes
            self.watcher.tick()
            changed.append(self.watcher.changes > before)
            self.clock.sleep(0.5)
        self.assertEqual(changed, [True, True] + [False] * 6)             # the first capture, one change, then it is known
        self.assertGreater(self.watcher.restless, 0.05)
        _, settled = self.watcher.settle(0.3, 2.0)
        self.assertTrue(settled)                                          # the screen settles although the video plays

    def test_a_change_beside_the_video_is_still_seen(self):
        for _ in range(6):
            seen = self.watcher.tick()
        self.screen.draw((100, 800, 400, 860))                           # a dialog, away from the video
        change = live_frames.compare(seen, self.watcher.tick(), self.watcher.calm)
        self.assertTrue(change)
        self.assertLess(change.box[2], 500)                               # and placed without the video in it

    def test_the_video_counts_again_once_it_holds_still(self):
        for _ in range(6):
            seen = self.watcher.tick()
        self.assertFalse(live_frames.compare(seen, self.watcher.tick(), self.watcher.calm))
        self.playing = False                                              # paused
        self.screen.draw((1200, 100, 1800, 500), (250, 250, 250))         # and showing something new
        self.watcher.tick()
        self.assertIsNotNone(self.watcher.calm)                           # not at once: a video has still moments
        for _ in range(20):
            self.watcher.tick()                                           # a few seconds without a change clear it
        self.assertIsNone(self.watcher.calm)
        self.assertTrue(live_frames.compare(seen, self.watcher.latest, self.watcher.calm))

    def test_her_own_changes_never_become_restless(self):
        self.playing = False
        live_control.reset()
        made = live_control.Session("t", "monitor 1", self.watcher.grab, {"settle_quiet": 0.3}, 2.0,
                                    self.clock, self.clock.sleep)
        hands = Hands(self.screen, self.clock)
        typed = [0]

        def type_more(step, point):
            self.assertTrue(made.watcher.acting)
            typed[0] += 1
            self.screen.draw((300, 300, 320 + 10 * typed[0], 330))        # the same field grows with every step

        hands.effect = type_more
        made.show(made.watcher.tick(), force=True)
        result = live_control.run_batch(made, live_control.parse_steps([{"type": "ab"}] * 10), hands)
        self.assertEqual(result["ran"], 10)
        self.assertFalse(made.watcher.acting)
        self.assertEqual(made.watcher.restless, 0.0)
        _, picture = made.show(made.watcher.tick())
        self.assertIsNotNone(picture)                                     # and the change reaches her

    def test_the_session_says_so_and_sends_nothing(self):
        live_control.reset()
        made = live_control.Session("t", "monitor 1", self.watcher.grab, {}, 2.0, self.clock, self.clock.sleep)
        for _ in range(5):
            made.watcher.tick()
        made.show(made.watcher.tick(), force=True)
        text, picture = made.show(made.watcher.tick())
        self.assertIsNone(picture)
        self.assertIn("keeps moving by itself", text)
        self.assertEqual(made.budget.frames, 1)


class BudgetTests(unittest.TestCase):
    def test_the_minute_cap_holds_and_frees_up_again(self):
        clock = Clock()
        budget = live_frames.Budget(3000, 0, 0, 2.0, clock)
        for _ in range(2):
            self.assertIsNone(budget.fits(1229))
            budget.charge(1229)
        self.assertIn("3000 frame tokens a minute", budget.fits(1229))
        clock.sleep(61)
        self.assertIsNone(budget.fits(1229))

    def test_the_money_caps_hold(self):
        clock = Clock()
        budget = live_frames.Budget(0, 0.01, 0, 8.0, clock)          # $8 a million: 1229 tokens is about a cent
        budget.charge(1229)
        self.assertIn("$0.01 a minute", budget.fits(1229))
        task = live_frames.Budget(0, 0, 0.02, 8.0, clock)
        task.charge(1229)
        task.charge(1229)
        clock.sleep(600)
        self.assertIn("for one task", task.fits(1229))                # the task cap does not free up with time

    def test_the_report_gives_cost_a_minute(self):
        clock = Clock()
        budget = live_frames.Budget(0, 0, 0, 2.0, clock)
        for _ in range(6):
            budget.charge(1000)
            clock.sleep(20)
        report = budget.report()
        self.assertEqual((report["frames"], report["tokens"], report["minutes"]), (6, 6000, 2.0))
        self.assertEqual(report["tokens_per_minute"], 3000)
        self.assertAlmostEqual(report["usd_per_minute"], 0.006)
        self.assertEqual(report["peak_minute_tokens"], 3000)


class StepTests(unittest.TestCase):
    def test_every_kind_of_step(self):
        steps = live_control.parse_steps(
            '[{"click":[10,20]},{"click":[1,2],"button":"double"},{"scroll":[5,5],"by":-3},'
            '{"type":"hi\\r\\nthere","enter":true},{"key":"ctrl+s","times":2},{"wait":1.5,"expect":"change"}]')
        self.assertEqual([s["do"] for s in steps], ["click", "click", "scroll", "type", "key", "wait"])
        self.assertEqual(steps[1]["button"], "double")
        self.assertEqual(steps[3], {"do": "type", "text": "hi\nthere", "enter": True, "effect": "none",
                                    "expect": None, "opens": False, "n": None})
        self.assertEqual(steps[5]["expect"], "change")
        self.assertEqual(len(live_control.parse_steps([{"key": "f5"}])), 1)       # a real list is fine too
        self.assertEqual(len(live_control.parse_steps({"key": "f5"})), 1)         # and so is one bare step

    def test_bad_batches_say_what_is_wrong(self):
        for raw, word in (("nope", "JSON list"), ("[]", "at least one"), ('[{"click":[1]}]', "step 1"),
                          ('[{"click":[1,2],"type":"x"}]', "exactly one"), ('[{"key":"a","effect":"explode"}]', "effect"),
                          ('[{"click":[1,2],"button":"scroll_up"}]', "button"), ('[{"scroll":[1,2],"by":0}]', "notches"),
                          ('[{"type":""}]', "text"), ('[{"click":[true,2]}]', "number"), ('[{"wait":1,"expect":"x"}]', "expect")):
            with self.assertRaises(live_control.StepError, msg=raw) as e:
                live_control.parse_steps(raw)
            self.assertIn(word, str(e.exception), raw)
        with self.assertRaises(live_control.StepError) as e:
            live_control.parse_steps([{"wait": 1}] * 13, 12)
        self.assertIn("at most 12", str(e.exception))


class BatchTests(unittest.TestCase):
    def setUp(self):
        live_control.reset()
        self.clock, self.screen = Clock(), Screen()
        self.hands = Hands(self.screen, self.clock)
        self.session = session(self.screen, self.clock)
        self.session.show(self.session.watcher.tick(), force=True)       # the first frame, as start does

    def tearDown(self):
        live_control.reset()

    def run_steps(self, raw, **more):
        return live_control.run_batch(self.session, live_control.parse_steps(raw), self.hands, **more)

    def test_a_batch_runs_every_step_with_one_frame_at_the_end(self):
        self.hands.effect = lambda step, point: self.screen.draw((300, 300, 420, 340)) if step["do"] == "type" else None
        sent = self.session.budget.frames
        result = self.run_steps('[{"click":[100,100]},{"type":"hello"},{"key":"tab"},{"click":[200,220]},{"key":"ctrl+s"}]')
        self.assertEqual((result["ran"], result["kind"]), (5, None))
        self.assertEqual([d[0] for d in self.hands.done], ["click", "type", "key", "click", "key"])
        self.assertEqual(self.session.budget.frames, sent)                # nothing went to the model during the batch
        text, picture = self.session.show(self.session.watcher.tick())
        self.assertIsNotNone(picture)
        self.assertIn("What changed is inside", text)
        self.assertEqual(self.session.budget.frames, sent + 1)

    def test_positions_are_read_off_the_frame_the_model_has(self):
        self.run_steps('[{"click":[640,360]}]')
        self.assertEqual(self.hands.done, [("click", (960, 540))])        # 1920 wide shown at 1280: times 1.5

    def test_no_change_means_no_new_frame(self):
        result = self.run_steps('[{"key":"shift"}]')
        self.assertIsNone(result["kind"])
        tokens = self.session.budget.total_tokens
        text, picture = self.session.show(self.session.watcher.tick())
        self.assertIsNone(picture)
        self.assertIn("same as the frame you have", text)
        self.assertEqual(self.session.budget.total_tokens, tokens)

    def test_a_risky_step_stops_the_batch_in_front_of_it(self):
        self.hands.risky = lambda step, point: "a click in 'Discord' could send a message" if step["do"] == "click" and point[0] > 1000 else None
        result = self.run_steps('[{"click":[100,100]},{"click":[900,100]},{"key":"enter"}]')
        self.assertEqual((result["ran"], result["kind"]), (1, "needs_ok"))
        self.assertIn("step 2", result["why"])
        self.assertIn("batch of one", result["why"])
        self.assertEqual(len(self.hands.done), 1)
        self.assertTrue(self.session.speak)                               # the user has to hear about it

    def test_a_declared_effect_is_held_like_any_risk(self):
        self.hands.risky = lambda step, point: "she says this would delete something" if step["effect"] == "delete" else None
        result = self.run_steps('[{"key":"a"},{"click":[10,10],"effect":"delete"}]')
        self.assertEqual((result["ran"], result["kind"]), (1, "needs_ok"))

    def test_a_batch_of_one_the_user_was_asked_about_runs(self):
        self.hands.risky = lambda step, point: "it could send a message"
        self.assertEqual(self.run_steps('[{"key":"enter"}]')["kind"], "needs_ok")
        self.assertEqual(self.hands.done, [])
        result = self.run_steps('[{"key":"enter"}]', approved_first=True)
        self.assertEqual((result["ran"], result["kind"]), (1, None))
        self.assertFalse(self.session.speak)

    def test_only_the_first_step_is_ever_let_through(self):
        self.hands.risky = lambda step, point: "it could send a message"
        result = self.run_steps('[{"key":"enter"},{"key":"enter"}]', approved_first=True)
        self.assertEqual((result["ran"], result["kind"]), (1, "needs_ok"))

    def test_the_user_taking_the_mouse_stops_the_batch(self):
        self.run_steps('[{"click":[100,100]}]')
        self.hands.pointer = (1500, 900)                                  # they moved it while she was thinking
        result = self.run_steps('[{"click":[200,200]},{"key":"enter"}]')
        self.assertEqual((result["ran"], result["kind"]), (0, "user"))
        self.assertTrue(self.session.speak)
        self.assertTrue(self.session.on)                                  # paused, not over
        self.assertEqual(self.run_steps('[{"click":[200,200]}]')["kind"], None)   # their go-ahead: she carries on

    def test_another_window_coming_forward_stops_the_batch(self):
        def popup(step, point):
            if step["do"] == "click":
                self.hands.front = 2
        self.hands.effect = popup
        result = self.run_steps('[{"click":[100,100]},{"click":[300,300]}]')
        self.assertEqual((result["ran"], result["kind"]), (1, "window"))
        self.assertFalse(self.session.speak)                              # she re-plans from the frame, quietly
        self.hands.front = 1
        result = self.run_steps('[{"click":[100,100],"opens":true},{"key":"tab"}]')
        self.assertEqual((result["ran"], result["kind"]), (2, None))

    def test_expect_change_stops_when_nothing_happened(self):
        result = self.run_steps('[{"click":[100,100],"expect":"change"},{"type":"x"}]')
        self.assertEqual((result["ran"], result["kind"]), (1, "no_change"))
        self.hands.effect = lambda step, point: self.screen.draw((50, 50, 400, 400))
        self.assertIsNone(self.run_steps('[{"click":[100,100],"expect":"change"}]')["kind"])

    def test_a_refused_key_and_a_position_off_the_frame(self):
        self.hands.refused = lambda step: "that is the stop key" if step["do"] == "key" else None
        result = self.run_steps('[{"click":[10,10]},{"key":"ctrl+alt+esc"}]')
        self.assertEqual((result["ran"], result["kind"]), (1, "refused"))
        result = self.run_steps('[{"click":[1900,100]}]')                 # the frame is 1280 wide
        self.assertEqual((result["ran"], result["kind"]), (0, "refused"))
        self.assertIn("outside the frame", result["why"])

    def test_the_stop_key_ends_the_batch_and_locks(self):
        def press(step, point):
            if len(self.hands.done) == 2:
                self.session.halt.set()                                   # what the key's thread does
        self.hands.effect = press
        heard = 50.0
        with patch.object(live_control.time, "time", return_value=1000.0):
            result = self.run_steps('[{"key":"a"},{"key":"b"},{"key":"c"},{"key":"d"}]')
        self.assertEqual((result["ran"], result["kind"]), (2, "stopped"))
        self.assertFalse(self.session.on)
        self.assertIsNone(live_control.current())
        self.assertFalse(live_control.may_start(heard))                   # she cannot restart herself
        self.assertTrue(live_control.may_start(1001.0))                   # the user spoke since

    def test_a_wait_step_waits_without_touching_anything(self):
        began = self.clock()
        result = self.run_steps('[{"wait":2}]')
        self.assertEqual((result["ran"], self.hands.done), (1, []))
        self.assertGreaterEqual(self.clock() - began, 2)

    def test_time_runs_out(self):
        self.clock.sleep(16 * 60)
        result = self.run_steps('[{"key":"a"}]')
        self.assertEqual((result["ran"], result["kind"]), (0, "time"))
        self.assertFalse(self.session.on)
        self.assertTrue(live_control.may_start(0))                        # time is not a lock


class CostCapTests(unittest.TestCase):
    def setUp(self):
        live_control.reset()
        self.clock, self.screen = Clock(), Screen()

    def tearDown(self):
        live_control.reset()

    def test_the_cap_is_a_hard_stop(self):
        made = session(self.screen, self.clock, tokens_per_minute=2500)
        with patch.object(live_control.time, "time", return_value=2000.0):
            for n in range(3):
                self.screen.draw((100 * n, 0, 100 * n + 90, 90))
                text, picture = made.show(made.watcher.tick())
                if n < 2:
                    self.assertIsNotNone(picture, n)
        self.assertIsNone(picture)
        self.assertIn("Stopped", text)
        self.assertIn("2500 frame tokens a minute", text)
        self.assertFalse(made.on)
        self.assertEqual(made.budget.frames, 2)                           # the third was never sent
        self.assertFalse(live_control.may_start(1999.0))
        self.assertTrue(live_control.may_start(2001.0))

    def test_an_unchanged_screen_never_reaches_the_cap(self):
        made = session(self.screen, self.clock, tokens_per_minute=1300)
        made.show(made.watcher.tick(), force=True)
        for _ in range(50):
            _, picture = made.show(made.watcher.tick())
            self.assertIsNone(picture)
        self.assertTrue(made.on)
        self.assertEqual((made.budget.frames, made.unchanged), (1, 50))

    def test_a_simulated_minute_of_work(self):
        """Twelve batches of four steps in a minute, one of which changes the screen in three:
        what the old loop and this one send to the model."""
        made = session(self.screen, self.clock)
        hands = Hands(self.screen, self.clock)
        made.show(made.watcher.tick(), force=True)
        batch = '[{"click":[100,100]},{"type":"abc"},{"key":"tab"},{"key":"enter"}]'
        for n in range(12):
            if n % 3 == 0:
                hands.effect = lambda step, point, n=n: self.screen.draw((20 * n, 600, 20 * n + 15, 620))
            else:
                hands.effect = lambda step, point: None
            self.assertIsNone(live_control.run_batch(made, live_control.parse_steps(batch), hands)["kind"])
            made.show(made.watcher.tick())
            self.clock.sleep(max(0.0, 100.0 + 5 * (n + 1) - self.clock()))
        report = made.budget.report()
        self.assertEqual(made.steps_run, 48)
        self.assertEqual(report["frames"], 1 + 4)                         # the first, and one per changing batch
        self.assertEqual(report["tokens"], 5 * 1229)
        old_way = 48 * live_frames.tokens_for(1568, 882)                  # a look_at_screen frame per step
        self.assertLess(report["tokens"] * 10, old_way)


class HushTests(unittest.TestCase):
    def setUp(self):
        live_control.reset()
        self.clock, self.screen = Clock(), Screen()

    def tearDown(self):
        live_control.reset()

    def test_quiet_only_while_a_session_is_working(self):
        self.assertFalse(live_control.hushed())
        self.assertEqual(live_control.round_limit(6), 6)
        made = session(self.screen, self.clock)
        self.assertTrue(live_control.hushed())
        self.assertEqual(live_control.round_limit(6), 40)
        made.speak = True                                                 # a blocker: she is heard
        self.assertFalse(live_control.hushed())
        made.speak = False
        made.end("done")
        self.assertFalse(live_control.hushed())
        self.assertEqual(live_control.round_limit(6), 6)

    def test_short_status_can_be_switched_off(self):
        session(self.screen, self.clock, short_status=False)
        self.assertFalse(live_control.hushed())

    def test_wake_and_doze_call_the_hooks(self):
        events = []
        made = live_control.Session("t", "m", self.screen.grab, {"idle_seconds": 90}, clock=self.clock, sleep=self.clock.sleep,
                                    on_wake=lambda s: events.append("wake"), on_sleep=lambda s: events.append("sleep"))
        made.wake()
        made.wake()
        self.assertFalse(made.idle())
        self.clock.sleep(91)
        self.assertTrue(made.idle())
        made.doze()
        made.wake()
        made.end("done")
        self.assertEqual(events, ["wake", "sleep", "wake", "sleep"])


class StopKeyTests(unittest.TestCase):
    def test_keys_parse(self):
        self.assertEqual(live_control.parse_key("Ctrl + Alt + Esc"), (0x3, 0x1B, "alt+ctrl+esc"))
        self.assertEqual(live_control.parse_key("f9")[:2], (0, 0x78))
        for bad in ("", "ctrl+", "hyper+x", "ctrl+banana"):
            with self.assertRaises(ValueError, msg=bad):
                live_control.parse_key(bad)

    def test_she_may_not_press_the_stop_key_herself(self):
        self.assertTrue(live_control.same_keys("ctrl+alt+esc", "alt+ctrl+escape"))
        self.assertFalse(live_control.same_keys("ctrl+alt+esc", "esc"))
        self.assertFalse(live_control.same_keys("ctrl+alt+esc", "enter"))   # a key the stop-key table lacks


class PluginTests(unittest.TestCase):
    """plugins/desktop_live.py with Windows patched out."""

    def setUp(self):
        live_control.reset()
        self.clock, self.screen = Clock(), Screen()
        self.ctx = SimpleNamespace(cfg={"name": "Nova"}, job=None, last_heard=0.0)
        self.windows = {"front": {"title": "notes.txt - Notepad", "exe": "notepad.exe"}}
        self.patches = [patch.object(_win, "foreground", lambda: self.windows["front"]),
                        patch.object(_win, "window_at", lambda x, y: self.windows["front"])]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        live_control.reset()

    def test_the_real_checks_are_the_computer_tools_own(self):
        hands = desktop_live.Hands(self.ctx.cfg, "ctrl+alt+esc")
        step = lambda raw: live_control.parse_steps(raw)[0]
        self.assertIsNone(hands.risk(step('{"click":[1,1]}'), (10, 10)))
        self.assertIsNone(hands.risk(step('{"type":"hello","enter":true}'), None))
        self.assertIn("Delete", hands.risk(step('{"key":"delete"}'), None))
        self.assertIn("runs whatever is typed", hands.risk(step('{"key":"win+r"}'), None))
        self.assertIn("send a message", hands.risk(step('{"click":[1,1],"effect":"send"}'), (10, 10)))
        self.windows["front"] = {"title": "#general - Discord", "exe": "Discord.exe"}
        self.assertIn("send a message", hands.risk(step('{"click":[1,1]}'), (10, 10)))
        self.assertIn("send a message", hands.risk(step('{"type":"hi","enter":true}'), None))
        self.assertIsNone(hands.risk(step('{"type":"hi"}'), None))        # typing without Enter sends nothing
        self.assertIsNone(hands.risk(step('{"scroll":[1,1],"by":-3}'), (10, 10)))
        self.windows["front"] = {"title": "Checkout - Shop", "exe": "librewolf.exe"}
        self.assertIn("spend money", hands.risk(step('{"key":"enter"}'), None))

    def test_refusals(self):
        hands = desktop_live.Hands(self.ctx.cfg, "ctrl+alt+esc")
        step = lambda raw: live_control.parse_steps(raw)[0]
        self.assertIn("stop key", hands.refuse(step('{"key":"ctrl+alt+esc"}')))
        self.assertIn("own hotkeys", hands.refuse(step('{"key":"pause"}')))
        self.assertIn("unknown key", hands.refuse(step('{"key":"ctrl+banana"}')))
        self.assertIsNone(hands.refuse(step('{"key":"ctrl+s"}')))
        self.windows["front"] = {"title": "Nova", "exe": "msedge.exe"}
        self.assertIn("own window", hands.refuse(step('{"type":"hello"}')))

    def test_only_a_batch_of_one_gets_a_card(self):
        made = session(self.screen, self.clock)
        made.show(made.watcher.tick(), force=True)
        self.windows["front"] = {"title": "#general - Discord", "exe": "Discord.exe"}
        one = {"action": "act", "steps": '[{"key":"enter"}]'}
        self.assertIn("send a message", desktop_live._risk(one, self.ctx))
        self.assertTrue(desktop_live._was_checked(live_control.parse_steps(one["steps"])))
        self.assertFalse(desktop_live._was_checked(live_control.parse_steps(one["steps"])))   # once only
        two = {"action": "act", "steps": '[{"key":"enter"},{"key":"enter"}]'}
        self.assertIsNone(desktop_live._risk(two, self.ctx))              # held at run time instead
        self.assertFalse(desktop_live._was_checked(live_control.parse_steps(two["steps"])))
        desktop_live._risk(one, self.ctx)
        self.assertFalse(desktop_live._was_checked(live_control.parse_steps('[{"key":"tab"}]')))   # another step

    def test_a_step_run_outside_a_turn_is_never_let_through(self):
        """A tool run without the approval check (plugins/background_tasks.py) gets no pass."""
        self.assertFalse(desktop_live._was_checked(live_control.parse_steps('[{"key":"enter"}]')))

    def test_start_is_refused_after_a_lock_and_in_a_job(self):
        with patch.object(live_control, "_locked_at", 500.0):
            self.ctx.last_heard = 400.0
            self.assertIn("needs the user to ask again", desktop_live._start({}, self.ctx))
        self.ctx.job = {"id": "j1"}
        self.assertIn("scheduled job", desktop_live._start({}, self.ctx))

    def test_start_fails_closed_when_the_stop_key_cannot_be_claimed(self):
        class NoKey:
            error = "another program already has that key"

            def __init__(self, spec, press):
                pass

            def start(self):
                return False

        with patch.object(desktop_live, "_target", lambda args: ("monitor 1 of 1 (1920x1080)", self.screen.grab)), \
                patch.object(live_control, "StopKey", NoKey):
            out = desktop_live._start({"task": "t"}, self.ctx)
        self.assertIn("could not be claimed", out)
        self.assertIsNone(live_control.current())

    def test_start_act_stop_through_the_tool(self):
        class Key:
            error = None
            started = stopped = 0

            def __init__(self, spec, press):
                pass

            def start(self):
                Key.started += 1
                return True

            def stop(self):
                Key.stopped += 1

        done = []
        with patch.object(desktop_live, "_target", lambda args: ("monitor 1 of 1 (1920x1080)", self.screen.grab)), \
                patch.object(live_control, "StopKey", Key), \
                patch.object(live_frames.Watcher, "start", lambda self: None), \
                patch.object(_input, "cursor", lambda: (0, 0)), \
                patch.object(_win.user32, "GetForegroundWindow", lambda: 1), \
                patch.object(_input, "click_at", lambda x, y, button: done.append(("click", x, y))), \
                patch.object(_input, "type_text", lambda text, enter: (done.append(("type", text)), self.screen.draw((0, 0, 300, 60)))), \
                patch.object(live_frames.time, "sleep", lambda s: None):
            first = desktop_live._run("start", {"task": "rename the file"}, self.ctx)
            self.assertEqual(len(first.images), 1)
            self.assertIn("ctrl+alt+esc", first.text)
            made = live_control.current()
            made.clock = made.watcher.clock = made.budget.clock = self.clock     # the made-up clock from here on
            made.sleep = made.watcher.sleep = self.clock.sleep
            made.started = made.touched = made.budget.began = made.watcher.changed_at = self.clock()
            out = desktop_live._run("act", {"steps": '[{"click":[640,360]},{"type":"report.txt"}]'}, self.ctx)
            self.assertIn("All 2 steps ran.", out.text)
            self.assertEqual(len(out.images), 1)
            self.assertEqual(done, [("click", 960, 540), ("type", "report.txt")])
            quiet = desktop_live._run("act", {"steps": [{"wait": 0.1}]}, self.ctx)
            self.assertIsInstance(quiet, str)                                    # no change, no picture
            self.assertIn("same as the frame you have", quiet)
            end = desktop_live._run("stop", {"outcome": "done"}, self.ctx)
            self.assertIn("2 steps in 2 batches", end)
            self.assertIn("2 frames sent", end)
        self.assertEqual((Key.started, Key.stopped), (1, 1))
        self.assertIn("no live session", desktop_live._run("act", {"steps": "[]"}, self.ctx))


if __name__ == "__main__":
    unittest.main()
