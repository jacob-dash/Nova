"""The mouse and keyboard, and the checks on what they may do unasked. Shared by
computer.py (one action per call) and desktop_live.py (batches). Not a plugin
itself: files whose name starts with an underscore are not loaded as tools.

The safety rules are described at the top of computer.py."""
import ctypes
import time
from ctypes import wintypes

import _win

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
BUTTON_FLAGS = {"left": (2, 4), "double": (2, 4), "right": (8, 16), "middle": (32, 64)}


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
def declared(effect):
    """The reason to ask when she herself says an action deletes, buys, sends or changes settings."""
    effect = str(effect or "none").strip().lower()
    if effect in ("none", "", "nothing", "no"):
        return None
    return f"she says this would {EFFECTS.get(effect, effect)}"


def own_window(window, cfg) -> bool:
    title, name = window.get("title", "").lower(), str(cfg.get("name", "nova")).lower()
    # Her page lives in the Market Wall's window, or in a browser tab titled with her name.
    return title in ("market wall", name) or title.startswith((name + " — ", name + " - "))


def where(window) -> str:
    return f"'{window['title'][:70]}'" if window.get("title") else "the desktop"


def combo(text):
    """'Ctrl+Shift+S' -> (canonical name, [modifier codes], key code)."""
    parts = [ALIASES.get(p.strip().lower(), p.strip().lower()) for p in text.replace(" + ", "+").split("+") if p.strip()]
    if not parts:
        raise ValueError("no key given")
    *mods, key = parts
    unknown = [m for m in mods if m not in MODIFIERS]
    if unknown or (key not in KEYS and key not in MODIFIERS):
        raise ValueError(f"unknown key '{(unknown or [key])[0]}' in '{text}'")
    return "+".join(mods + [key]), [MODIFIERS[m] for m in mods], KEYS.get(key) or MODIFIERS[key]


def combos(keys):
    return [combo(part) for part in str(keys).split(",") if part.strip()]


def cursor():
    point = wintypes.POINT()
    _win.user32.GetCursorPos(ctypes.byref(point))
    return point.x, point.y


# ----------------------------------------------------------------- risks ----
def click_risk(x, y, button="left"):
    """Why a click at this real screen pixel has to be asked about, or None."""
    if str(button or "left").lower().startswith("scroll"):
        return None
    window = _win.window_at(x, y)
    danger = _win.sensitive(window)
    return f"a click in {where(window)} could {danger}" if danger else None


def type_risk(text, enter=False):
    # A lone carriage return is Enter to whatever receives it, so it counts.
    text = str(text)
    enters = bool(enter) or "\n" in text or "\r" in text
    window = _win.foreground()
    danger = _win.sensitive(window)
    return f"typing this and pressing Enter in {where(window)} could {danger}" if enters and danger else None


def key_risk(keys):
    names = [name for name, _, _ in combos(keys)]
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
    return f"pressing {', '.join(pressed)} in {where(window)} could {danger}" if danger and pressed else None


def reserved_key(keys, cfg):
    """The first key in the list that the user's own hotkey helpers have claimed, or None."""
    taken = {ALIASES.get(k, k) for k in cfg.get("computer_reserved_keys", RESERVED)}
    for name, mods, _ in combos(keys):
        if name.split("+")[-1] in taken and not mods:
            return name
    return None


# --------------------------------------------------------------- actions ----
def click_at(x, y, button="left"):
    """Click the real screen pixel. button: left, right, middle or double."""
    down, up = BUTTON_FLAGS[button]
    _win.user32.SetCursorPos(int(x), int(y))
    time.sleep(0.05)
    for _ in range(2 if button == "double" else 1):
        _send(_mouse(down), _mouse(up))
        time.sleep(0.06)


def scroll_at(x, y, notches):
    """Turn the wheel over the real screen pixel: positive is up."""
    _win.user32.SetCursorPos(int(x), int(y))
    time.sleep(0.05)
    _send(_mouse(0x0800, 120 * int(notches)))


def type_text(text, enter=False):
    for ch in text:
        if ch == "\n":
            _send(_key(0x0D), _key(0x0D, True))
        else:
            units = ch.encode("utf-16-le")
            for i in range(0, len(units), 2):
                unit = int.from_bytes(units[i:i + 2], "little")
                _send(_char(unit), _char(unit, True))
        time.sleep(0.004)
    if enter:
        time.sleep(0.05)
        _send(_key(0x0D), _key(0x0D, True))


def press(keys, repeat=1):
    """Press each shortcut in the comma-separated list, in order, repeat times."""
    parsed = combos(keys)
    for _ in range(max(1, min(50, int(repeat)))):
        for _, mods, key in parsed:
            _send(*[_key(m) for m in mods], _key(key), _key(key, True), *[_key(m, True) for m in reversed(mods)])
            time.sleep(0.05)
    return ", ".join(name for name, _, _ in parsed)


# ------------------------------------------------------------ background ----
# A desktop_live session in the background (plugins/desktop_live.py) works one window that is not
# in front: clicks, scrolling, typing and plain keys are posted to it as window messages. The
# pointer never moves and the keyboard is never used. A click or scroll goes only where the
# window under the point belongs to that window; a modifier shortcut is never sent (a message
# cannot hold ctrl down, so it would arrive as a plain key).
class _GuiThreadInfo(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("flags", wintypes.DWORD), ("active", wintypes.HWND),
                ("focus", wintypes.HWND), ("capture", wintypes.HWND), ("menu", wintypes.HWND),
                ("move", wintypes.HWND), ("caret", wintypes.HWND), ("rect", wintypes.RECT)]


_win.user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_win.user32.ScreenToClient.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
_win.user32.GetGUIThreadInfo.argtypes = [wintypes.DWORD, ctypes.POINTER(_GuiThreadInfo)]
POSTED_BUTTONS = {"left": (0x201, 0x202, 0x203, 0x1), "double": (0x201, 0x202, 0x203, 0x1),
                  "right": (0x204, 0x205, 0x206, 0x2), "middle": (0x207, 0x208, 0x209, 0x10)}


def _post(hwnd, message, wparam=0, lparam=0):
    if not _win.user32.PostMessageW(hwnd, message, wparam, lparam):
        raise RuntimeError("Windows would not pass the input to that window")


def _owned(target, x, y):
    """The window under the point, which must belong to the target window."""
    under, root = _win.root_at(x, y)
    if not under or root != target:
        raise RuntimeError("another window is over that spot, so it cannot be worked in the background")
    return under


def _focus_of(target):
    pid = wintypes.DWORD()
    thread = _win.user32.GetWindowThreadProcessId(target, ctypes.byref(pid))
    info = _GuiThreadInfo(size=ctypes.sizeof(_GuiThreadInfo))
    if thread and _win.user32.GetGUIThreadInfo(thread, ctypes.byref(info)) and info.focus:
        if _win.user32.GetAncestor(info.focus, 2) == target:
            return info.focus
    raise RuntimeError("no box in that window has the keyboard; type into a control by its number instead")


def post_click(target, x, y, button="left"):
    under = _owned(target, x, y)
    point = wintypes.POINT(int(x), int(y))
    _win.user32.ScreenToClient(under, ctypes.byref(point))
    where = ((point.y & 0xFFFF) << 16) | (point.x & 0xFFFF)
    down, up, double, held = POSTED_BUTTONS[button]
    _post(under, 0x200, 0, where)   # WM_MOUSEMOVE: some controls light up before they take a click
    _post(under, down, held, where)
    _post(under, up, 0, where)
    if button == "double":
        _post(under, double, held, where)
        _post(under, up, 0, where)


def post_scroll(target, x, y, notches):
    under = _owned(target, x, y)
    where = ((int(y) & 0xFFFF) << 16) | (int(x) & 0xFFFF)   # WM_MOUSEWHEEL takes screen positions
    _post(under, 0x20A, ((120 * int(notches)) & 0xFFFF) << 16, where)


def _post_key(hwnd, vk):
    scan = _win.user32.MapVirtualKeyW(vk, 0) & 0xFF
    extended = (1 << 24) if vk in EXTENDED else 0
    _post(hwnd, 0x100, vk, 1 | (scan << 16) | extended)
    if vk == 0x0D:
        _post(hwnd, 0x102, 0x0D, 1 | (scan << 16))
    _post(hwnd, 0x101, vk, 1 | (scan << 16) | extended | (1 << 30) | (1 << 31))


def post_text(target, text, enter=False):
    focus = _focus_of(target)
    for ch in text:
        if ch == "\n":
            _post_key(focus, 0x0D)
            continue
        units = ch.encode("utf-16-le")
        for i in range(0, len(units), 2):
            _post(focus, 0x102, int.from_bytes(units[i:i + 2], "little"), 1)
    if enter:
        _post_key(focus, 0x0D)


def post_keys(target, keys, repeat=1):
    parsed = combos(keys)
    if any(mods or key in MODIFIERS.values() for _, mods, key in parsed):
        raise RuntimeError("a shortcut with ctrl, alt, shift or win cannot be sent to a window in the background")
    focus = _focus_of(target)
    for _ in range(max(1, min(50, int(repeat)))):
        for _, _, key in parsed:
            _post_key(focus, key)
    return ", ".join(name for name, _, _ in parsed)
