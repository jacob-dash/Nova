"""The live desktop loop: several clicks, keys and typed lines per model turn,
with the screen looked at again only when it changed.

The old way (computer_click, computer_type, computer_key) is look, act, look
again: one screenshot and one model round per step, each with a sentence said
aloud. Here she starts a session on one monitor or window, gets one frame, and
then sends batches of steps. Between steps nothing goes to the model: the
watcher (app/live_frames.py) waits for the screen to settle and the batch goes
on. After the batch she gets a new frame only if the screen differs from the
one she has. A batch stops early, and she is shown why, when:

    a step needs the user's OK    it runs only when sent by itself, so the
                                  approval card is about exactly that step
    the user takes the mouse      the pointer is not where she left it
    another window comes forward  the next positions would land somewhere else
    a step that had to change the screen changed nothing
    the stop key is pressed, the time is up, or the frame cost passes a cap

The last three end the session, and after the stop key or a cost cap a new one
starts only once the user has spoken again: she cannot restart herself.

Short status: while a session is on and nothing needs the user, what she writes
between tool calls is not sent to the page or spoken (app/server.py asks
hushed()). She is heard at the start, on a blocker and at the end.

This file knows nothing about Windows. plugins/desktop_live.py gives run_batch
its "hands" (the real mouse, keyboard and risk checks from plugins/_input.py);
the tests give it made-up ones.
"""
import json
import threading
import time

from . import live_frames

BUTTONS = ("left", "right", "middle", "double")
EFFECTS = ("none", "delete", "purchase", "send", "settings")
MAX_TEXT = 2000
# Why a batch stopped, for the ones the user has to hear about.
SPOKEN = {"stopped", "time", "cost", "user", "needs_ok"}


class StepError(ValueError):
    """A batch that cannot be run as written. The message is for the model."""


def _number(value, what):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise StepError(f"{what} must be a number")
    return float(value)


def _xy(value, what):
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise StepError(f'{what} takes a position, as in {{"{what}": [640, 360]}}')
    return _number(value[0], f"{what} x"), _number(value[1], f"{what} y")


def parse_steps(raw, limit=12) -> list:
    """The model's batch -> a checked list of steps. Each step is one of
        {"click": [x, y]}                 with "button": right, middle or double
        {"scroll": [x, y], "by": -3}      notches; negative is down
        {"type": "text"}                  with "enter": true to press Enter after
        {"key": "ctrl+s"}                 with "times": 3
        {"wait": 1.5}                     seconds, for something slow
    and may add "effect" (none, delete, purchase, send, settings), "expect":
    "change" (stop the batch if the screen did not change) and "opens": true
    (this step brings another window forward, carry on)."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raise StepError("steps must be a JSON list of steps") from None
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list) or not raw:
        raise StepError("steps must be a JSON list with at least one step")
    if len(raw) > limit:
        raise StepError(f"at most {limit} steps in one batch; send the rest in the next")
    steps = []
    for number, item in enumerate(raw, 1):
        if not isinstance(item, dict):
            raise StepError(f"step {number} is not an object")
        kinds = [k for k in ("click", "scroll", "type", "key", "wait") if k in item]
        if len(kinds) != 1:
            raise StepError(f"step {number} must have exactly one of click, scroll, type, key, wait")
        kind = kinds[0]
        try:
            if kind == "click":
                x, y = _xy(item["click"], "click")
                button = str(item.get("button") or "left").strip().lower()
                if button not in BUTTONS:
                    raise StepError(f"button must be one of {', '.join(BUTTONS)}")
                step = {"do": "click", "x": x, "y": y, "button": button}
            elif kind == "scroll":
                x, y = _xy(item["scroll"], "scroll")
                by = int(_number(item.get("by", -3), "by"))
                if not by or abs(by) > 30:
                    raise StepError("by is notches, from -30 (down) to 30 (up), not 0")
                step = {"do": "scroll", "x": x, "y": y, "by": by}
            elif kind == "type":
                text = item["type"]
                if not isinstance(text, str) or not text:
                    raise StepError("type takes the text to type")
                if len(text) > MAX_TEXT:
                    raise StepError(f"type at most {MAX_TEXT} characters in one step")
                step = {"do": "type", "text": text.replace("\r\n", "\n").replace("\r", "\n"),
                        "enter": item.get("enter") is True}
            elif kind == "key":
                keys = item["key"]
                if not isinstance(keys, str) or not keys.strip():
                    raise StepError("key takes a key or shortcut, such as 'ctrl+s'")
                times = int(_number(item.get("times", 1), "times"))
                step = {"do": "key", "keys": keys.strip(), "times": max(1, min(50, times))}
            else:
                seconds = _number(item["wait"], "wait")
                step = {"do": "wait", "seconds": max(0.0, min(10.0, seconds))}
            effect = str(item.get("effect") or "none").strip().lower()
            if effect in ("", "no", "nothing"):
                effect = "none"
            if effect not in EFFECTS:
                raise StepError(f"effect must be one of {', '.join(EFFECTS)}")
            expect = item.get("expect")
            if expect not in (None, "", "change"):
                raise StepError('expect can only be "change"')
            step.update(effect=effect, expect=expect or None, opens=item.get("opens") is True)
        except StepError as e:
            raise StepError(f"step {number}: {e}") from None
        steps.append(step)
    return steps


def describe(step) -> str:
    """A step in a few words, for the approval card and the result."""
    if step["do"] == "click":
        return f"{step['button']} click at {step['x']:g}, {step['y']:g}"
    if step["do"] == "scroll":
        return f"scroll {'up' if step['by'] > 0 else 'down'} {abs(step['by'])} at {step['x']:g}, {step['y']:g}"
    if step["do"] == "type":
        return f"type {len(step['text'])} characters" + (" and Enter" if step["enter"] else "")
    if step["do"] == "key":
        return f"press {step['keys']}" + (f" x{step['times']}" if step["times"] > 1 else "")
    return f"wait {step['seconds']:g} s"


class Session:
    """One live session: what is watched, what the model has seen, what it cost."""

    def __init__(self, task, target, grab, settings=None, usd_per_mtok=0.0,
                 clock=time.monotonic, sleep=time.sleep, on_wake=None, on_sleep=None):
        self.task, self.target = str(task or "")[:200], target
        self.set = dict(live_frames.DEFAULTS, **(settings or {}))
        self.clock, self.sleep = clock, sleep
        self.watcher = live_frames.Watcher(grab, self.set["fps"], clock, sleep)
        self.budget = live_frames.Budget(self.set["tokens_per_minute"], self.set["usd_per_minute"],
                                         self.set["usd_per_task"], usd_per_mtok, clock)
        self.halt = threading.Event()   # set by the stop key or a cancelled reply
        self.on = True
        self.ended_why = None
        self.locked = False             # ended in a way only the user's word undoes
        self.seen = None                # the frame the model has
        self.seen_changes = 0           # the watcher's change count when she got it
        self.speak = False              # something happened the user has to hear about
        self.left_at = None             # where she left the pointer
        self.steps_run = self.batches = self.unchanged = 0
        self.started = self.touched = clock()
        self.awake = False
        self.on_wake, self.on_sleep = on_wake, on_sleep

    @property
    def max_edge(self):
        return int(self.set["max_edge"])

    # -- life -------------------------------------------------------------
    def wake(self):
        """Called on every tool call: the watcher and the stop key run again."""
        self.touched = self.clock()
        if self.on and not self.awake:
            self.awake = True
            if self.on_wake:
                self.on_wake(self)

    def doze(self):
        """No call for a while: the watcher and the stop key are let go until the next call."""
        if self.awake:
            self.awake = False
            self.watcher.stop()
            if self.on_sleep:
                self.on_sleep(self)

    def idle(self) -> bool:
        return self.on and self.awake and self.clock() - self.touched > float(self.set["idle_seconds"])

    def over(self):
        """(kind, why) when the session may not go on, else None."""
        if self.halt.is_set():
            return "stopped", "the stop key was pressed or the reply was cancelled"
        if self.clock() - self.started > float(self.set["max_minutes"]) * 60:
            return "time", f"the session ran for {self.set['max_minutes']:g} minutes, the most one may"
        return None

    def end(self, why, locked=False):
        """locked: only the user's next message allows another session (may_start)."""
        global _locked_at
        if not self.on:
            return
        self.on, self.ended_why, self.locked = False, why, locked
        if locked:
            _locked_at = time.time()
        self.speak = True
        self.doze()
        self.watcher.stop()

    # -- frames ------------------------------------------------------------
    def show(self, frame, force=False):
        """(text, picture or None) for a tool result: the frame, if the screen
        changed since the one the model has and the budget allows it. frame is
        the watcher's newest capture. "Changed" is the watcher's own count: some
        capture since then differed from the one before it outside the restless
        areas. Comparing the two frames directly would count every slow drift
        of a desktop with live content on it."""
        change = live_frames.compare(self.seen, frame, self.watcher.calm)
        fresh = self.seen is None or self.watcher.changes != self.seen_changes or change.share >= 1.0
        if not fresh and not force:
            self.unchanged += 1
            moving = self.watcher.restless
            if moving >= 0.01:
                return (f"The screen is the same as the frame you have, apart from what keeps moving by itself "
                        f"(about {max(1, round(moving * 100))}% of it); action look sends the frame anyway."), None
            return "The screen is the same as the frame you have.", None
        tokens = frame.tokens(self.max_edge)
        over = self.budget.fits(tokens)
        if over:
            self.end(f"the next frame would pass {over}", locked=True)
            return (f"Stopped: {self.ended_why}. Nothing more is done. Tell the user in one line how far you got; "
                    "a new session needs their say."), None
        self.budget.charge(tokens)
        picture = frame.picture(self.max_edge)
        where = ""
        if self.seen is not None and change and change.box and change.share < 0.5:
            factor = frame.factor(self.max_edge)
            left, top, right, bottom = (round(v / factor) for v in change.box)
            where = f" What changed is inside {left},{top} to {right},{bottom}."
        self.seen, self.seen_changes = frame, self.watcher.changes
        frame.drop_image()
        return f"Frame attached, {picture.size[0]}x{picture.size[1]}: positions are pixels in it.{where}", picture

    def point(self, step):
        """The real screen pixel a click or scroll step is aimed at."""
        if self.seen is None:
            raise StepError("there is no frame to aim from yet")
        factor = self.seen.factor(self.max_edge)
        width, height = self.seen.width / factor, self.seen.height / factor
        if not (0 <= step["x"] < width and 0 <= step["y"] < height):
            raise StepError(f"{step['x']:g}, {step['y']:g} is outside the frame ({width:.0f}x{height:.0f})")
        return self.seen.to_screen(step["x"], step["y"], self.max_edge)

    def report(self) -> str:
        cost = self.budget.report()
        seconds = self.clock() - self.started
        return (f"{self.steps_run} steps in {self.batches} batches over {seconds:.0f} s; {cost['frames']} frames sent "
                f"(about {cost['tokens']} tokens, ${cost['usd']:.3f}), {self.unchanged} looks cost nothing.")


def run_batch(session, steps, hands, approved_first=False) -> dict:
    """Run steps in order until one may not run. hands does the real work:

        hands.cursor() -> (x, y)            where the pointer is
        hands.foreground() -> window id     which window has the keyboard
        hands.refuse(step) -> reason        a step that is never run (a key the user's helpers own)
        hands.risk(step, point) -> reason   a step that needs the user's OK
        hands.do(step, point)               the click, keys or text

    approved_first: the first step was shown to the user on an approval card
    (a batch of one), so it is not held back here. Returns {"ran", "total",
    "kind", "why"}; kind is None when every step ran."""
    session.batches += 1
    ran, kind, why = 0, None, None
    watcher = session.watcher
    for index, step in enumerate(steps):
        number = index + 1
        over = session.over()
        if over:
            kind, why = over
            break
        if session.set["yield_to_user"] and session.left_at is not None:
            x, y = hands.cursor()
            if abs(x - session.left_at[0]) > 4 or abs(y - session.left_at[1]) > 4:
                kind, why = "user", "the user moved the mouse, so they are using the PC"
                session.left_at = None   # said once; their go-ahead starts from where the pointer is then
                break
        if step["do"] == "wait":
            until = session.clock() + step["seconds"]
            while session.clock() < until and not session.halt.is_set():
                session.sleep(min(0.1, max(0.0, until - session.clock())))
            ran += 1
            continue
        try:
            point = session.point(step) if step["do"] in ("click", "scroll") else None
        except StepError as e:
            kind, why = "refused", f"step {number}: {e}"
            break
        refusal = hands.refuse(step)
        if refusal:
            kind, why = "refused", f"step {number} ({describe(step)}) is not done: {refusal}"
            break
        if not (approved_first and index == 0):
            risk = hands.risk(step, point)
            if risk:
                kind = "needs_ok"
                why = (f"step {number} ({describe(step)}) needs the user's OK: {risk}. Send that step by itself, as a "
                       "batch of one, and they are asked")
                break
        before = watcher.tick()
        front = hands.foreground()
        watcher.acting = True    # what changes from here to the settled screen is her doing, not the desktop's
        try:
            hands.do(step, point)
            after, _ = watcher.settle(float(session.set["settle_quiet"]), float(session.set["settle_max"]), session.halt)
        except Exception as e:
            kind, why = "refused", f"step {number} ({describe(step)}) failed: {e}"
            break
        finally:
            watcher.acting = False
        ran += 1
        session.steps_run += 1
        session.left_at = hands.cursor()
        if step["expect"] == "change" and not live_frames.compare(before, after, watcher.calm):
            kind, why = "no_change", f"step {number} ({describe(step)}) changed nothing on the screen"
            break
        if hands.foreground() != front and index + 1 < len(steps) and not step["opens"]:
            kind, why = "window", f"step {number} ({describe(step)}) brought another window forward"
            break
    over = session.over()
    if over and kind not in ("stopped", "time"):
        kind, why = over
    if kind in SPOKEN:
        session.speak = True
    elif ran:
        session.speak = False   # working again: quiet until the next blocker
    if kind in ("stopped", "time"):
        session.end(why, locked=kind == "stopped")
    return {"ran": ran, "total": len(steps), "kind": kind, "why": why}


# -- the one session ----------------------------------------------------------
_session = None
_locked_at = 0.0     # time.time() of a stop only the user's word undoes


def current():
    """The session that is on, or None."""
    return _session if _session is not None and _session.on else None


def last():
    return _session


def begin(session):
    global _session
    if _session is not None and _session.on:
        _session.end("a new session was started")
    _session = session
    return session


def may_start(last_heard) -> bool:
    """After a stop key or a cost cap, only once the user has said something since."""
    return not _locked_at or float(last_heard or 0) > _locked_at


def reset():
    """For the tests."""
    global _session, _locked_at
    if _session is not None:
        _session.end("reset")
    _session, _locked_at = None, 0.0


def hushed() -> bool:
    """Should what she writes before a tool call stay unsaid right now?"""
    session = current()
    return bool(session and session.set["short_status"] and not session.speak)


def round_limit(default: int) -> int:
    """How many tool rounds a turn may take: more while a session is on, since
    each round is a whole batch and the caps bound the cost."""
    session = current()
    return max(default, int(session.set["max_rounds"])) if session else default


# -- the stop key ---------------------------------------------------------------
KEY_MODIFIERS = {"alt": 0x1, "ctrl": 0x2, "control": 0x2, "shift": 0x4, "win": 0x8}
KEY_CODES = {
    "esc": 0x1B, "escape": 0x1B, "pause": 0x13, "scrolllock": 0x91, "space": 0x20, "backspace": 0x08,
    "end": 0x23, "home": 0x24, "insert": 0x2D, "delete": 0x2E,
    **{f"f{n}": 0x6F + n for n in range(1, 25)},
    **{chr(c): c for c in range(ord("0"), ord("9") + 1)},
    **{chr(c).lower(): c for c in range(ord("A"), ord("Z") + 1)},
}
KEY_ALIASES = {"escape": "esc", "control": "ctrl", "windows": "win", "del": "delete", "return": "enter"}


def parse_key(spec):
    """'ctrl+alt+esc' -> (modifier flags, key code, canonical name). ValueError says why not."""
    parts = [KEY_ALIASES.get(p, p) for p in str(spec).lower().replace(" ", "").split("+") if p]
    if not parts:
        raise ValueError("no key named")
    *mods, key = parts
    unknown = [m for m in mods if m not in KEY_MODIFIERS]
    if unknown or key not in KEY_CODES:
        raise ValueError(f"'{(unknown or [key])[0]}' is not a key it knows")
    flags = 0
    for m in mods:
        flags |= KEY_MODIFIERS[m]
    return flags, KEY_CODES[key], "+".join(sorted(set(mods)) + [key])


def same_keys(spec, pressed) -> bool:
    """Is the shortcut she wants to press the stop key? (Pressing it would stop her.)"""
    try:
        return parse_key(spec)[:2] == parse_key(pressed)[:2]
    except ValueError:
        return False


class StopKey:
    """Claims a key for as long as a session is awake. Windows gives a claimed
    key to the claiming thread and to no other program, so it is held only
    while she is working. press() runs on the key's own thread."""

    def __init__(self, spec, press):
        self.spec, self.press = spec, press
        self.flags, self.code, self.name = parse_key(spec)
        self.error = None
        self._thread_id = None
        self._thread = None

    def start(self, wait=3.0) -> bool:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
        user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
        claimed = threading.Event()

        def pump():
            self._thread_id = ctypes.windll.kernel32.GetCurrentThreadId()
            if not user32.RegisterHotKey(None, 1, self.flags | 0x4000, self.code):   # 0x4000: no auto-repeat
                code = ctypes.get_last_error()
                self.error = "another program already has that key" if code == 1409 else f"Windows error {code}"
                claimed.set()
                return
            claimed.set()
            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                if msg.message == 0x0312:   # WM_HOTKEY
                    try:
                        self.press()
                    except Exception as e:
                        print(f"[live] stop key: {type(e).__name__}: {e}", flush=True)
            user32.UnregisterHotKey(None, 1)

        self.error = None
        self._thread = threading.Thread(target=pump, name="live-desktop-stop-key", daemon=True)
        self._thread.start()
        claimed.wait(wait)
        return self.error is None and claimed.is_set()

    def stop(self):
        if self._thread_id and self._thread and self._thread.is_alive():
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
            user32.PostThreadMessageW(self._thread_id, 0x0012, 0, 0)   # WM_QUIT
            if self._thread is not threading.current_thread():
                self._thread.join(2)
        self._thread = self._thread_id = None
