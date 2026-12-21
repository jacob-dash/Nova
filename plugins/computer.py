"""Computer control: Nova can click, scroll, type and press keys on this PC, as
if she had the mouse and keyboard.

Safety. An ordinary action follows "Auto-approve actions" like her other tools.
A risky one, anything that could delete something, spend money, send a message
or change system settings, always waits for the user's explicit OK, with the
reason shown on the card. A call counts as risky when either of these says so:

  1. Nova herself. Every action carries an "effect" she must fill in honestly:
     none, delete, purchase, send or settings.
  2. This file, whatever she declared. It looks at the window the action would
     land in (under the click, or holding the keyboard). In a messaging, mail,
     shopping, banking, settings, terminal, installer or password window (see
     SENSITIVE in _win.py) every click asks, and so does Enter or any key that
     is not plain navigation. The Delete key asks everywhere.

The check is a tripwire, not a proof: it reads window titles, so a "Buy" button
on a page whose title does not say so is caught only by rule 1. The Stop button
or Esc on her page halts her mid-task.

She aims clicks with positions read off a screenshot: of a monitor
(look_at_screen) or, sharper, of one window (look_at_window in windows.py).

Keys the user's own hotkey helpers have claimed are refused, since pressing
them would fire those helpers instead (covers, media). "computer_reserved_keys"
in config.json lists them.

The mouse, the keyboard and the checks themselves are in _input.py, which
desktop_live.py (batches of steps, see app/live_control.py) uses too."""
import _input
import _uia
import _win

from app import screen_controls, toolkit, vision_targets, uia_target

MAX_TEXT = _input.MAX_TEXT
_where = _input.where


def _declared(args):
    return _input.declared(args.get("effect"))


def _point(args, ctx):
    """The real screen pixel a click is aimed at, and a word on how it was read."""
    if args.get("target_id"):
        token = str(args["target_id"])
        target = vision_targets.get(token)
        region, hwnd = target["region"], target["window"]
        if hwnd is not None:
            now = _win.describe(hwnd)
            if now["minimized"]:
                raise ValueError("Vision target window is minimized; locate it again.")
            region = (now["left"], now["top"], now["width"], now["height"])
        elif not any(tuple(m[k] for k in ("left", "top", "width", "height")) == region for m in _win.monitors()):
            raise ValueError("Monitor layout changed; locate the control again.")
        image = _win.grab(*region)
        x, y = vision_targets.verify(token, image, region, hwnd)
        if target.get("uia"):
            uia_target.revalidate(target["uia"], region)
        return x, y, "at the checked vision target"
    x, y = float(args["x"]), float(args["y"])
    if args.get("window"):
        window = _win.find(str(args["window"]))
        if not window:
            raise ValueError(f"no open window matches '{args['window']}'")
        if window["minimized"]:
            raise ValueError(f"'{window['title']}' is minimized; focus it first")
        factor = _win.scale(window["width"], window["height"], ctx.cfg)
        return round(window["left"] + x * factor), round(window["top"] + y * factor), f"in the picture of '{window['title'][:50]}'"
    if args.get("monitor"):
        screens = _win.monitors()
        number = int(args["monitor"])
        if not 1 <= number <= len(screens):
            raise ValueError(f"there are {len(screens)} monitors, numbered from 1 at the left")
        mon = screens[number - 1]
        factor = _win.scale(mon["width"], mon["height"], ctx.cfg)
        return round(mon["left"] + x * factor), round(mon["top"] + y * factor), f"on monitor {number}"
    raise ValueError("say which picture the position was read from: give 'monitor' or 'window'")


def _enter(args) -> bool:
    return args.get("press_enter") in (True, "true", "True")


# ---------------------------------------------------------------- click ----
def _click_risk(args, ctx):
    declared = _declared(args)
    if declared:
        return declared
    button = str(args.get("button") or "left")
    if button.lower().startswith("scroll"):
        return None
    x, y, _ = _point(args, ctx)
    # The window's kind first, then the name of the control the click lands on (Cancel never asks).
    return _input.click_risk(x, y, button) or screen_controls.name_risk(_uia.at_point(x, y))


@toolkit.tool(
    "computer_click",
    "Click or scroll the mouse at a spot on the user's screen. Read the spot off "
    "a screenshot you have just taken: x and y are pixels in that picture, and "
    "you say which picture with 'window' (from look_at_window, the more exact) "
    "or 'monitor' (from look_at_screen). Anything risky waits for the user's OK.",
    {
        "x": ("number", "Pixels from the left edge of the screenshot"),
        "y": ("number", "Pixels from the top edge of the screenshot"),
        "target_id": ("string", "Optional checked target returned by screen_vision locate; overrides coordinate mapping"),
        "window": ("string", "The window whose picture the position was read from, by title or program name"),
        "monitor": ("integer", "Or the monitor whose screenshot it was read from: 1 is the leftmost"),
        "button": ("string", "Optional. left (default), right, middle, double, scroll_up or scroll_down"),
        "amount": ("integer", "Optional, for scrolling: how many notches, 3 by default"),
        "purpose": ("string", "What this click does, in a few words the user will see, such as 'open the File menu'"),
        "effect": ("string", "What it causes: 'none', or 'delete', 'purchase', 'send' (a message, email or post) or 'settings' (changes a system setting). Be honest; the user is asked first for anything but none"),
    },
    required=["x", "y", "purpose", "effect"],
    approval="ask",
    risk=_click_risk,
    keywords=["click", "press", "type", "scroll", "select", "drag", "mouse", "keyboard", "cursor"],
    guide="For batches find desktop_live; for Sphere vision targeting find screen_vision and use its target_id. "
    "Otherwise read positions from look_at_window or look_at_screen; never guess. Act, then look again. "
    "Set effect honestly: deleting, buying, sending and settings require approval; stop if refused. "
    "Never type passwords or card numbers. Prefer purpose-built tools.",
)
def computer_click(args, ctx):
    x, y, frame = _point(args, ctx)
    button = str(args.get("button") or "left").strip().lower()
    window = _win.window_at(x, y)
    if button in ("scroll_up", "scroll_down"):
        notches = max(1, min(30, int(args.get("amount") or 3)))
        if args.get("target_id"):
            vision_targets.consume(str(args["target_id"]))
        _input.scroll_at(x, y, notches if button == "scroll_up" else -notches)
        return f"Scrolled {button[7:]} {notches} notches over {_where(window)}."
    if button not in _input.BUTTON_FLAGS:
        return f"Error: unknown button '{button}'."
    if args.get("target_id"):
        vision_targets.consume(str(args["target_id"]))
    _input.click_at(x, y, button)
    return (f"Clicked ({button}) {frame} at {args['x']:g}, {args['y']:g}, which is screen pixel {x}, {y}, "
            f"in {_where(window)}. Look again to see what it did.")


# ----------------------------------------------------------------- type ----
def _type_risk(args, ctx):
    return _declared(args) or _input.type_risk(args.get("text", ""), _enter(args))


@toolkit.tool(
    "computer_type",
    "Type text on the user's keyboard, into whatever window and box has the "
    "keyboard right now. Click the box, or focus the window, first. Pressing "
    "Enter afterwards is a separate choice and, where it could send or buy "
    "something, waits for the user's OK.",
    {
        "text": ("string", "The text to type"),
        "press_enter": ("boolean", "Optional. True to press Enter after typing"),
        "purpose": ("string", "What this is for, in a few words the user will see"),
        "effect": ("string", "'none', or 'delete', 'purchase', 'send' or 'settings', as for computer_click"),
    },
    required=["text", "purpose", "effect"],
    approval="ask",
    risk=_type_risk,
)
def computer_type(args, ctx):
    text = str(args["text"]).replace("\r\n", "\n").replace("\r", "\n")
    if len(text) > MAX_TEXT:
        return f"Error: that is {len(text)} characters; type at most {MAX_TEXT} at a time."
    window = _win.foreground()
    if _input.own_window(window, ctx.cfg):
        return ("Error: the keyboard is in your own window, so this would be typed to yourself. "
                "Focus the window you mean first (window_control) or click into it.")
    _input.type_text(text, _enter(args))
    return f"Typed {len(text)} characters into {_where(window)}" + (" and pressed Enter." if _enter(args) else ".")


# ------------------------------------------------------------------ key ----
def _key_risk(args, ctx):
    return _declared(args) or _input.key_risk(args["keys"])


@toolkit.tool(
    "computer_key",
    "Press a key or a shortcut on the user's keyboard, in whatever window has "
    "the keyboard: 'enter', 'esc', 'ctrl+s', 'alt+tab', 'win+e', 'f5'. Several, "
    "in order, separated by commas.",
    {
        "keys": ("string", "The key or shortcut, such as 'ctrl+c' or 'tab, tab, enter'"),
        "repeat": ("integer", "Optional. Press it this many times, 1 by default"),
        "purpose": ("string", "What this is for, in a few words the user will see"),
        "effect": ("string", "'none', or 'delete', 'purchase', 'send' or 'settings', as for computer_click"),
    },
    required=["keys", "purpose", "effect"],
    approval="ask",
    risk=_key_risk,
)
def computer_key(args, ctx):
    taken = _input.reserved_key(args["keys"], ctx.cfg)
    if taken:
        return (f"Error: '{taken}' is taken by the user's own hotkeys on this PC (privacy covers and media), "
                "so pressing it would trigger those instead. Do it another way, such as a menu or a right-click.")
    window = _win.foreground()
    if _input.own_window(window, ctx.cfg):
        return ("Error: the keyboard is in your own window. Focus the window you mean first "
                "(window_control) or click into it.")
    repeat = max(1, min(50, int(args.get("repeat") or 1)))
    names = _input.press(args["keys"], repeat)
    return f"Pressed {names}" + (f" {repeat} times" if repeat > 1 else "") + f" in {_where(window)}."
