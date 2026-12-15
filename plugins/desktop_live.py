"""desktop_live: work the PC in batches while a watcher keeps an eye on the screen.

The step-at-a-time tools (computer.py) cost one screenshot, one model round and
one spoken sentence per click. This tool is for jobs of several steps:

    start   watch one monitor or one window; she gets the first frame
    act     a batch of steps (click, scroll, type, key, wait), run in order with
            no model round between them; afterwards she gets a new frame only
            if the screen differs from the one she has
    wait    until the screen changes (a slow page, an install), then the frame
    look    the frame again, whatever changed
    stop    end the session and get the tally

How the loop, the budget and the short-status mode work is described in
app/live_control.py and app/live_frames.py. What this file adds is Windows:
the captures, the real mouse and keyboard (_input.py), and the stop key.

Safety is the computer tools' own, step by step (see computer.py and _win.py):
a step that could delete, buy, send or change settings never runs inside a
batch. The batch stops in front of it, and it runs only when sent by itself,
which puts exactly that step on an approval card. The same checks run again
right before every step, on the window it would land in at that moment.

The stop key ("live_desktop": {"stop_hotkey"}, ctrl+alt+esc unless changed) is
claimed only while a session is awake. Pressing it stops the batch between two
steps, ends the session and cuts her reply off; a new session then needs the
user to ask again, and so does one that ended on a cost cap. With the key set
and not claimable (another program has it) no session starts. "" switches the
key off.

"live_desktop" in config.json holds the settings (app/live_frames.DEFAULTS):
fps, max_edge, tokens_per_minute, usd_per_minute, usd_per_task, max_minutes,
max_steps, max_rounds, short_status, stop_hotkey, yield_to_user, and
usd_per_mtok to set the price by hand."""
import asyncio
import json
import time

import _input
import _win

from app import live_control, live_frames, toolkit

ACTIONS = ("start", "act", "wait", "look", "stop")
STEPS_EXAMPLE = '[{"click":[412,300]},{"type":"hello","enter":true},{"key":"ctrl+s"},{"scroll":[640,400],"by":-3},{"wait":1}]'
_checked = None      # (the batch of one the approval check last looked at, when)
_loop = None         # Nova's event loop, for the stop key to cut her reply off from its own thread


def _settings(ctx) -> dict:
    chosen = live_frames.settings(ctx.cfg)
    # The server shrinks any picture past image_max_edge again, which would move every position.
    chosen["max_edge"] = max(320, min(int(chosen["max_edge"]), int(ctx.cfg.get("image_max_edge") or 1568)))
    return chosen


def _price(cfg) -> float:
    """USD per million input tokens of the model that does her tool turns."""
    custom = (cfg.get("live_desktop") or {}).get("usd_per_mtok") if isinstance(cfg.get("live_desktop"), dict) else None
    if isinstance(custom, (int, float)) and not isinstance(custom, bool) and custom >= 0:
        return float(custom)
    try:
        from app import llm   # here, not at the top: app.llm is what loads the plugins

        cost = llm.claude_cost(cfg, llm.claude_models(cfg)[1], 1_000_000, 0)
        if cost:
            return float(cost)
    except Exception:
        pass
    return 10.0   # no price known: count as a dear model, so the caps bite early


# ---------------------------------------------------------------- target ----
def _target(args):
    """(label, grab) for what the session watches. Raises ValueError with words for the model."""
    name = str(args.get("window") or "").strip()
    if name:
        window = _win.find(name)
        if not window:
            raise ValueError(f"no open window matches '{name}'; window_control with action list shows what is open")
        hwnd, title = window["hwnd"], window["title"][:60]
        _win.focus(hwnd)
        time.sleep(0.4)

        def grab():
            now = _win.describe(hwnd)
            if now["minimized"] or now["width"] < 8 or now["height"] < 8:
                raise RuntimeError("the watched window is minimized or closed")
            return live_frames.grab_region(now["left"], now["top"], now["width"], now["height"])

        return f"the window '{title}'", grab
    screens = _win.monitors()
    if args.get("monitor"):
        number = int(args["monitor"])
    else:   # the monitor the window with the keyboard is on
        front = _win.foreground()
        cx, cy = front.get("left", 0) + front.get("width", 0) // 2, front.get("top", 0) + front.get("height", 0) // 2
        number = next((n for n, m in enumerate(screens, 1)
                       if m["left"] <= cx < m["left"] + m["width"] and m["top"] <= cy < m["top"] + m["height"]), 1)
    if not 1 <= number <= len(screens):
        raise ValueError(f"there are {len(screens)} monitors, numbered from 1 at the left")
    mon = screens[number - 1]
    return (f"monitor {number} of {len(screens)} ({mon['width']}x{mon['height']})",
            lambda: live_frames.grab_region(mon["left"], mon["top"], mon["width"], mon["height"]))


# ----------------------------------------------------------------- hands ----
class Hands:
    """The real mouse and keyboard for live_control.run_batch, with computer.py's checks."""

    def __init__(self, cfg, stop_key=""):
        self.cfg, self.stop_key = cfg, stop_key

    def cursor(self):
        return _input.cursor()

    def foreground(self):
        return _win.user32.GetForegroundWindow()

    def refuse(self, step):
        if step["do"] == "key":
            try:
                names = [name for name, _, _ in _input.combos(step["keys"])]
            except ValueError as e:
                return str(e)
            taken = _input.reserved_key(step["keys"], self.cfg)
            if taken:
                return f"'{taken}' is taken by the user's own hotkeys on this PC; do it another way, such as a menu"
            if self.stop_key and any(live_control.same_keys(self.stop_key, name) for name in names):
                return "that is the stop key, and pressing it would stop you"
        if step["do"] in ("key", "type") and _input.own_window(_win.foreground(), self.cfg):
            return "the keyboard is in your own window; click into the window you mean first"
        return None

    def risk(self, step, point):
        declared = _input.declared(step["effect"])
        if declared:
            return declared
        if step["do"] == "click":
            return _input.click_risk(point[0], point[1], step["button"])
        if step["do"] == "type":
            return _input.type_risk(step["text"], step["enter"])
        if step["do"] == "key":
            return _input.key_risk(step["keys"])
        return None

    def do(self, step, point):
        if step["do"] == "click":
            _input.click_at(point[0], point[1], step["button"])
        elif step["do"] == "scroll":
            _input.scroll_at(point[0], point[1], step["by"])
        elif step["do"] == "type":
            _input.type_text(step["text"], step["enter"])
        elif step["do"] == "key":
            _input.press(step["keys"], step["times"])


# -------------------------------------------------------------- stop key ----
def _log(text):
    print(time.strftime("%H:%M:%S"), f"[live] {text}", flush=True)


def _hooks(ctx, spec):
    """(on_wake, on_sleep) for a session: the watcher thread and the stop key
    run only while calls are coming. on_wake raises when the key cannot be claimed."""
    held = {}

    def pressed():
        session = live_control.current()
        if session is not None:
            session.halt.set()
            session.end("the stop key was pressed", locked=True)
            _log(f"stop key. {session.report()}")
        if _loop is not None:
            asyncio.run_coroutine_threadsafe(ctx.stop_all(), _loop)

    def wake(session):
        if spec:
            key = live_control.StopKey(spec, pressed)
            if not key.start():
                raise RuntimeError(f"the stop key {spec} could not be claimed ({key.error or 'no answer'})")
            held["key"] = key
        session.watcher.start()

    def sleep(session):
        key = held.pop("key", None)
        if key is not None:
            key.stop()

    return wake, sleep


# ------------------------------------------------------------------ risk ----
def _risk(args, ctx):
    """An approval card for a session on a private window, and for a batch of
    one step that is risky. A risky step inside a longer batch is not asked
    about here: the batch stops in front of it (live_control.run_batch)."""
    global _checked
    action = str(args.get("action") or "").strip().lower()
    if action == "start" and args.get("window"):
        window = _win.find(str(args["window"]))
        if window and _win.sensitive(window):
            return f"'{window['title'][:60]}' may show private messages or account details"
        return None
    if action != "act":
        return None
    session = live_control.current()
    try:
        steps = live_control.parse_steps(args.get("steps"), 1)
    except live_control.StepError:
        return None   # more than one step, or not a batch at all: the handler says so
    _checked = (json.dumps(steps, sort_keys=True), time.monotonic())
    if session is None:
        return None
    step = steps[0]
    try:
        point = session.point(step) if step["do"] in ("click", "scroll") else None
    except live_control.StepError:
        return None
    return Hands(ctx.cfg).risk(step, point)


def _was_checked(steps) -> bool:
    """Did the approval check just look at exactly this batch of one? Only then
    was the user asked about it if it was risky (a tool run outside a turn is not)."""
    global _checked
    seen, _checked = _checked, None
    return bool(len(steps) == 1 and seen and seen[0] == json.dumps(steps, sort_keys=True)
                and time.monotonic() - seen[1] < 900)


# ------------------------------------------------------------------ tool ----
def _frame(session, force=False):
    """(text, pictures) of the newest frame, or the reason there is none."""
    try:
        frame = session.watcher.tick()
    except Exception as e:
        session.end(f"the screen could not be captured ({e})")
        return f"The session is over: {session.ended_why}.", []
    text, picture = session.show(frame, force)
    if not session.on:
        _log(f"ended: {session.ended_why}. {session.report()}")
    return text, ([(picture, f"The screen now ({session.target}):")] if picture is not None else [])


def _answer(text, pictures):
    return toolkit.Pictures(text, pictures) if pictures else text


def _start(args, ctx):
    if ctx.job is not None:
        return "Error: a scheduled job may not drive the PC."
    if not live_control.may_start(ctx.last_heard):
        return ("Not started: the last session was ended by the stop key or a cost cap, so a new one needs the "
                "user to ask again. Tell them in one line.")
    chosen = _settings(ctx)
    try:
        label, grab = _target(args)
    except (ValueError, TypeError) as e:
        return f"Error: {e}."
    spec = str(chosen["stop_hotkey"] or "").strip()
    if spec:
        try:
            live_control.parse_key(spec)
        except ValueError as e:
            return f"Error: the stop key in config.json, \"{spec}\", cannot be used ({e}). Not started."
    wake, sleep = _hooks(ctx, spec)
    session = live_control.Session(args.get("task"), label, grab, chosen, _price(ctx.cfg), on_wake=wake, on_sleep=sleep)
    live_control.begin(session)
    try:
        session.wake()
    except RuntimeError as e:
        session.end(str(e))
        return f"Error: {e}. Not started; tell the user."
    session.watcher.settle(float(chosen["settle_quiet"]), 1.5)
    text, pictures = _frame(session, force=True)
    if not session.on:
        return text
    _log(f"started on {label.split(' (')[0] if label.startswith('monitor') else 'a window'}")
    key = f" The user can stop you with {spec}." if spec else ""
    return _answer(f"Watching {label}.{key} {text} Now send batches with action act and steps such as "
                   f"{STEPS_EXAMPLE}, and write nothing between them.", pictures)


def _act(session, args, ctx):
    chosen = session.set
    try:
        steps = live_control.parse_steps(args.get("steps"), int(chosen["max_steps"]))
    except live_control.StepError as e:
        return f"Error: {e}."
    if session.seen is None:
        return "Error: there is no frame yet; use action look first."
    hands = Hands(ctx.cfg, str(chosen["stop_hotkey"] or "").strip())
    result = live_control.run_batch(session, steps, hands, approved_first=_was_checked(steps))
    ran, total, kind = result["ran"], result["total"], result["kind"]
    head = f"All {total} steps ran." if kind is None else f"{ran} of {total} steps ran. Stopped: {result['why']}."
    if not session.on:
        _log(f"ended: {session.ended_why}. {session.report()}")
        return (f"{head} The session is over. {session.report()} Do nothing more; tell the user in one line "
                "how far you got.")
    text, pictures = _frame(session)
    if kind == "user":
        text += " Do nothing more now: tell the user in one line where you are, and go on when they say so."
    return _answer(f"{head} {text}", pictures)


def _wait(session, args):
    try:
        seconds = max(0.0, min(30.0, float(args.get("seconds") or 5)))
    except (TypeError, ValueError):
        return "Error: seconds must be a number."
    try:
        _, change = session.watcher.wait_change(session.seen, seconds, session.halt)
        if change:
            session.watcher.settle(float(session.set["settle_quiet"]), float(session.set["settle_max"]), session.halt)
    except Exception as e:
        session.end(f"the screen could not be captured ({e})")
        return f"The session is over: {session.ended_why}."
    text, pictures = _frame(session)
    lead = "" if change else f"Nothing changed in {seconds:g} s. "
    return _answer(lead + text, pictures)


def _run(action, args, ctx):
    session = live_control.current()
    if action == "start":
        return _start(args, ctx)
    if session is None:
        ended = live_control.last()
        why = f" The last one ended: {ended.ended_why}." if ended is not None and ended.ended_why else ""
        return f"Error: no live session is on.{why} Use action start" + (
            "." if not ended or not ended.locked else ", once the user has asked again.")
    if action == "stop":
        session.end(f"she finished ({str(args.get('outcome') or 'done')[:60]})")
        _log(f"ended: stop. {session.report()}")
        return f"Session over. {session.report()} Now tell the user the outcome in a sentence or two."
    over = session.over()
    if over:
        session.end(over[1], locked=over[0] == "stopped")
        _log(f"ended: {session.ended_why}. {session.report()}")
        return f"The session is over: {over[1]}. {session.report()} Tell the user in one line how far you got."
    try:
        session.wake()
    except RuntimeError as e:
        session.end(str(e))
        return f"The session is over: {e}. Tell the user."
    if action == "act":
        return _act(session, args, ctx)
    if action == "wait":
        return _wait(session, args)
    text, pictures = _frame(session, force=True)
    return _answer(text, pictures)


@toolkit.tool(
    "desktop_live",
    "Work the user's PC by hand for a job of several steps: watch one monitor or window, "
    "run clicks, typing and keys in batches without a round between steps, and get a new "
    "frame only when the screen changed. Faster and cheaper than computer_click for "
    "anything longer than a step or two.",
    {
        "action": ("string", "start (watch a monitor or window, get the first frame), act (run a batch), wait "
                             "(until the screen changes), look (the frame again) or stop (end, get the tally)"),
        "task": ("string", "For start: the job, in a few words the user will see"),
        "window": ("string", "For start: the window to watch, by title or program name. Sharper than a monitor"),
        "monitor": ("integer", "For start: or a whole monitor, 1 is the leftmost. Neither: the monitor in use"),
        "steps": ("string", 'For act: a JSON list, run in order: {"click":[x,y]}, {"scroll":[x,y],"by":-3}, '
                            '{"type":"text","enter":true}, {"key":"ctrl+s"}, {"wait":1}. x,y: pixels in the last frame'),
        "seconds": ("number", "For wait: how long at most, 5 by default, up to 30"),
        "outcome": ("string", "For stop: done, blocked or gave up, in a word or two"),
    },
    required=["action"],
    approval="ask",
    risk=_risk,
    keywords=["live desktop", "drive the pc", "work the pc", "fill in the form", "click through", "set up the app"],
    guide='Steps: {"click":[x,y]} (add "button":"right", "middle" or "double"), {"scroll":[x,y],"by":-3} '
    '(negative is down), {"type":"text"} (add "enter":true), {"key":"ctrl+s"} (add "times":3), {"wait":1.5}. '
    'Any step may add "expect":"change" (stop the batch if the screen did not change), "opens":true (it '
    'brings another window forward, carry on) and "effect": delete, purchase, send or settings when it '
    "would do one of those; be honest. Plan as many steps per batch as you can see the way for, up to 12: a "
    "batch stops by itself when a step fails, another window comes forward or the user takes the mouse, and "
    "you get the frame. A step that deletes, buys, sends or changes a setting is never run inside a batch: "
    "send it as a batch of one and the user is asked. Say one short line when you start, then write nothing "
    "between batches; speak again only when you are blocked or done, and call stop when done. If a result "
    "says the session is over, do not start another: tell the user. Never type a password or a card number.",
)
async def desktop_live(args, ctx):
    global _loop
    action = str(args.get("action") or "").strip().lower()
    if action not in ACTIONS:
        return f"Error: action must be one of {', '.join(ACTIONS)}."
    _loop = asyncio.get_running_loop()
    try:
        return await asyncio.to_thread(_run, action, args, ctx)
    except asyncio.CancelledError:
        # The reply was cancelled (Stop on her page, her stop key): the batch ends before its next step.
        session = live_control.current()
        if session is not None:
            session.halt.set()
        raise


@toolkit.background
async def live_desktop_idle(ctx):
    """Lets the watcher and the stop key go when no call came for a while, and
    ends a session whose time is up."""
    while True:
        await asyncio.sleep(5)
        session = live_control.current()
        if session is None:
            continue
        over = session.over()
        if over:
            await asyncio.to_thread(session.end, over[1], over[0] == "stopped")
            _log(f"ended: {session.ended_why}. {session.report()}")
        elif session.idle():
            await asyncio.to_thread(session.doze)
