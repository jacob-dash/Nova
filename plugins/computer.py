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
in config.json lists them."""
import ctypes
import time
from ctypes import wintypes

import _win

from app import toolkit

EFFECTS = {"delete": "delete something", "purchase": "spend money", "send": "send a message",
           "settings": "change system settings"}
MAX_TEXT = 2000
RESERVED = ["delete", "home", "end", "pause", "scrolllock"]

MODIFIERS = {"ctrl": 0x11, "control": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B, "windows": 0x5B}
KEYS = {
    "enter": 0x0D, "return": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B, "space": 0x20,
    "backspace": 0x08, "delete": 0x2E, "del": 0x2E, "insert": 0x2D, "home": 0x24, "end": 0x23,
    "pageup": 0x21, "pgup": 0x21, "pagedown": 0x22, "pgdn": 0x22, "up": 0x26, "down": 0x28,
    "left": 0x25, "right": 0x27, "pause": 0x13, "scrolllock": 0x91, "printscreen": 0x2C,
    "capslock": 0x14, "menu": 0x5D,
    **{f"f{n}": 0x6F + n for n in range(1, 13)},
    **{c: ord(c.upper()) for c in "abcdefghijklmnopqrstuvwxyz0123456789"},
    "-": 0xBD, "=": 0xBB, ",": 0xBC, ".": 0xBE, "/": 0xBF, ";": 0xBA, "'": 0xDE, "[": 0xDB, "]": 0xDD,
    "\\": 0xDC, "`": 0xC0,
}
ALIASES = {"del": "delete", "return": "enter", "escape": "esc", "pgup": "pageup", "pgdn": "pagedown",
           "control": "ctrl", "windows": "win", "page up": "pageup", "page down": "pagedown",
           "scroll lock": "scrolllock", "plus": "="}
EXTENDED = {0x2E, 0x2D, 0x24, 0x23, 0x21, 0x22, 0x26, 0x28, 0x25, 0x27, 0x5B, 0x5D}
# In a sensitive window these are the only keys that go through unasked.
NAVIGATION = {"up", "down", "left", "right", "tab", "shift+tab", "esc", "ctrl+c", "ctrl+a", "ctrl+f", "ctrl+tab"}
# Shortcuts that open something which runs typed text: Run, the power-user
# menu, the Start menu and search, and Ctrl+Esc, which is the Start menu too.
LAUNCHERS = {"win+r", "win+x", "win", "win+s", "win+q", "ctrl+esc"}


# ---------------------------------------------------------------- input ----
class _Mouse(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("data", wintypes.DWORD),
                ("flags", wintypes.DWORD), ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]


class _Keyboard(ctypes.Structure):
    _fields_ = [("vk", wintypes.WORD), ("scan", wintypes.WORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]


class _Union(ctypes.Union):
    _fields_ = [("mouse", _Mouse), ("keyboard", _Keyboard)]


class _Input(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _Union)]


def _send(*events):
    batch = (_Input * len(events))(*events)
    sent = _win.user32.SendInput(len(events), batch, ctypes.sizeof(_Input))
    if sent != len(events):
        raise RuntimeError("Windows blocked the input (the window may belong to an administrator program)")


def _mouse(flags, data=0):
    return _Input(0, _Union(mouse=_Mouse(0, 0, data & 0xFFFFFFFF, flags, 0, 0)))


def _key(vk, up=False):
    flags = (2 if up else 0) | (1 if vk in EXTENDED else 0)
    return _Input(1, _Union(keyboard=_Keyboard(vk, 0, flags, 0, 0)))


def _char(unit, up=False):
    return _Input(1, _Union(keyboard=_Keyboard(0, unit, 4 | (2 if up else 0), 0, 0)))


# ---------------------------------------------------------------- shared ----
def _declared(args):
    effect = str(args.get("effect") or "none").strip().lower()
    if effect in ("none", "", "nothing", "no"):
        return None
    return f"she says this would {EFFECTS.get(effect, effect)}"


def _own_window(window, ctx) -> bool:
    title, name = window.get("title", "").lower(), str(ctx.cfg.get("name", "nova")).lower()
    # Her page lives in the Market Wall's window, or in a browser tab titled with her name.
    return title in ("market wall", name) or title.startswith((name + " — ", name + " - "))


def _where(window) -> str:
    return f"'{window['title'][:70]}'" if window.get("title") else "the desktop"


def _point(args, ctx):
    """The real screen pixel a click is aimed at, and a word on how it was read."""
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


def _combo(text):
    """'Ctrl+Shift+S' -> (canonical name, [modifier codes], key code)."""
    parts = [ALIASES.get(p.strip().lower(), p.strip().lower()) for p in text.replace(" + ", "+").split("+") if p.strip()]
    if not parts:
        raise ValueError("no key given")
    *mods, key = parts
    unknown = [m for m in mods if m not in MODIFIERS]
    if unknown or (key not in KEYS and key not in MODIFIERS):
        raise ValueError(f"unknown key '{(unknown or [key])[0]}' in '{text}'")
    return "+".join(mods + [key]), [MODIFIERS[m] for m in mods], KEYS.get(key) or MODIFIERS[key]


def _combos(args):
    return [_combo(part) for part in str(args["keys"]).split(",") if part.strip()]


# ---------------------------------------------------------------- click ----
def _click_risk(args, ctx):
    declared = _declared(args)
    if declared:
        return declared
    if str(args.get("button") or "left").lower().startswith("scroll"):
        return None
    x, y, _ = _point(args, ctx)
    window = _win.window_at(x, y)
    danger = _win.sensitive(window)
    return f"a click in {_where(window)} could {danger}" if danger else None


@toolkit.tool(
    "computer_click",
    "Click or scroll the mouse at a spot on the user's screen. Read the spot off "
    "a screenshot you have just taken: x and y are pixels in that picture, and "
    "you say which picture with 'window' (from look_at_window, the more exact) "
    "or 'monitor' (from look_at_screen). Anything risky waits for the user's OK.",
    {
        "x": ("number", "Pixels from the left edge of the screenshot"),
        "y": ("number", "Pixels from the top edge of the screenshot"),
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
    guide="You can work the user's PC by hand with computer_click, computer_type "
    "and computer_key, for things your other tools cannot do. Look before you "
    "act: take a picture with look_at_window (or look_at_screen), read the "
    "position from it, act, then look again to check it worked. Go one step at "
    "a time and never guess a position. Fill in 'effect' truthfully: anything "
    "that deletes, buys, sends a message or changes a system setting needs the "
    "user's OK, which they are asked for; if they say no, stop. Never type a "
    "password or a card number. Prefer a purpose-built tool when there is one.",
)
def computer_click(args, ctx):
    x, y, frame = _point(args, ctx)
    button = str(args.get("button") or "left").strip().lower()
    window = _win.window_at(x, y)
    _win.user32.SetCursorPos(x, y)
    time.sleep(0.05)
    if button in ("scroll_up", "scroll_down"):
        notches = max(1, min(30, int(args.get("amount") or 3)))
        _send(_mouse(0x0800, 120 * notches * (1 if button == "scroll_up" else -1)))
        return f"Scrolled {button[7:]} {notches} notches over {_where(window)}."
    down, up = {"left": (2, 4), "double": (2, 4), "right": (8, 16), "middle": (32, 64)}.get(button, (None, None))
    if down is None:
        return f"Error: unknown button '{button}'."
    for _ in range(2 if button == "double" else 1):
        _send(_mouse(down), _mouse(up))
        time.sleep(0.06)
    return (f"Clicked ({button}) {frame} at {args['x']:g}, {args['y']:g}, which is screen pixel {x}, {y}, "
            f"in {_where(window)}. Look again to see what it did.")


# ----------------------------------------------------------------- type ----
def _type_risk(args, ctx):
    declared = _declared(args)
    if declared:
        return declared
    # A lone carriage return is Enter to whatever receives it, so it counts.
    text = str(args.get("text", ""))
    enters = args.get("press_enter") in (True, "true", "True") or "\n" in text or "\r" in text
    window = _win.foreground()
    danger = _win.sensitive(window)
    return f"typing this and pressing Enter in {_where(window)} could {danger}" if enters and danger else None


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
    if _own_window(window, ctx):
        return ("Error: the keyboard is in your own window, so this would be typed to yourself. "
                "Focus the window you mean first (window_control) or click into it.")
    for ch in text:
        if ch == "\n":
            _send(_key(0x0D), _key(0x0D, True))
        else:
            units = ch.encode("utf-16-le")
            for i in range(0, len(units), 2):
                unit = int.from_bytes(units[i:i + 2], "little")
                _send(_char(unit), _char(unit, True))
        time.sleep(0.004)
    if args.get("press_enter") in (True, "true", "True"):
        time.sleep(0.05)
        _send(_key(0x0D), _key(0x0D, True))
    return f"Typed {len(text)} characters into {_where(window)}" + (
        " and pressed Enter." if args.get("press_enter") in (True, "true", "True") else ".")


# ------------------------------------------------------------------ key ----
def _key_risk(args, ctx):
    declared = _declared(args)
    if declared:
        return declared
    names = [name for name, _, _ in _combos(args)]
    if any(name.split("+")[-1] == "delete" for name in names):
        return "the Delete key can delete things"
    # Win+R, Win+X and the Start menu take typed text and run it, so a page
    # she read could otherwise have her open one and type a command into it.
    launchers = [name for name in names if name in LAUNCHERS]
    if launchers:
        return f"{', '.join(launchers)} opens a box that runs whatever is typed into it"
    window = _win.foreground()
    danger = _win.sensitive(window)
    pressed = [name for name in names if name not in NAVIGATION]
    return f"pressing {', '.join(pressed)} in {_where(window)} could {danger}" if danger and pressed else None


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
    combos = _combos(args)
    reserved = {ALIASES.get(k, k) for k in ctx.cfg.get("computer_reserved_keys", RESERVED)}
    for name, mods, _ in combos:
        key = name.split("+")[-1]
        if key in reserved and not mods:
            return (f"Error: '{name}' is taken by the user's own hotkeys on this PC (privacy covers and media), "
                    "so pressing it would trigger those instead. Do it another way, such as a menu or a right-click.")
    window = _win.foreground()
    if _own_window(window, ctx):
        return ("Error: the keyboard is in your own window. Focus the window you mean first "
                "(window_control) or click into it.")
    repeat = max(1, min(50, int(args.get("repeat") or 1)))
    for _ in range(repeat):
        for _, mods, key in combos:
            _send(*[_key(m) for m in mods], _key(key), _key(key, True), *[_key(m, True) for m in reversed(mods)])
            time.sleep(0.05)
    names = ", ".join(name for name, _, _ in combos)
    return f"Pressed {names}" + (f" {repeat} times" if repeat > 1 else "") + f" in {_where(window)}."
