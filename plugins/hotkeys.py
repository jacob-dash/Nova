"""Keys that work from anywhere on the PC, whichever window has the keyboard.

The mic key switches her listening off and on: press it once and the mic goes
off, again and it is back on. It is F24, a key no keyboard has, so nothing on
the keyboard is taken: on this PC Mouse Button 5 presses it (nova_mic_button.py
in the Pepsi folder). It used to be Insert, which is an ordinary key again.
A stop key cuts her off at once, as the Stop button
does, both her voice (what is playing and what was queued, on the page and in
a Discord call) and the reply she was still writing. No stop key is set by
default (it used to be Page Down, which is an ordinary key again): name one
as "stop_hotkey" in config.json to have it.

Windows hands a claimed key to Nova and to nothing else while she runs, so it
no longer reaches other programs; with Shift, Ctrl or Alt held it still does
and when she is not running it is an ordinary key again.

"listen_hotkey" and "stop_hotkey" in config.json name the keys ("f9",
"ctrl+alt+m") and "" switches one off. The mic lives in her page, so that
press is passed on to the page, which flips it and shows the new state; the
stop key goes to the server (ctx.stop_all). No tools here."""
import asyncio
import ctypes
import threading
from ctypes import wintypes

from app import toolkit

DEFAULT = "f24"          # not on any keyboard; the Mouse Button 5 helper presses it
DEFAULT_STOP = ""        # no stop key unless config.json names one
MODIFIERS = {"alt": 0x1, "ctrl": 0x2, "control": 0x2, "shift": 0x4, "win": 0x8}
NO_REPEAT = 0x4000   # holding the key down counts as one press
KEYS = {
    "insert": 0x2D, "ins": 0x2D, "pause": 0x13, "scrolllock": 0x91, "capslock": 0x14,
    "pagedown": 0x22, "pgdn": 0x22, "pageup": 0x21, "pgup": 0x21,
    "home": 0x24, "end": 0x23, "delete": 0x2E, "del": 0x2E,
    "numlock": 0x90, "space": 0x20, "tab": 0x09, "apps": 0x5D, "menu": 0x5D,
    **{f"f{n}": 0x6F + n for n in range(1, 25)},
    **{chr(c): c for c in range(ord("0"), ord("9") + 1)},
    **{chr(c).lower(): c for c in range(ord("A"), ord("Z") + 1)},
}
WM_HOTKEY, WM_QUIT = 0x0312, 0x0012
ALREADY_TAKEN = 1409

user32 = ctypes.WinDLL("user32", use_last_error=True)
user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
user32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]


def parse(spec: str):
    """'ctrl+alt+m' -> (modifier flags, key code). Raises ValueError with the reason."""
    *mods, key = [part.strip() for part in spec.lower().replace(" ", "").split("+")]
    unknown = [m for m in mods if m not in MODIFIERS]
    if unknown or key not in KEYS:
        raise ValueError(f"'{(unknown or [key])[0]}' is not a key it knows")
    flags = 0
    for m in mods:
        flags |= MODIFIERS[m]
    return flags, KEYS[key]


def _pump(flags, key, on_press, state, started):
    """Claim the key and wait for presses. A hotkey belongs to the thread that
    registered it, so this thread keeps its own message loop until told to quit."""
    state["thread"] = ctypes.windll.kernel32.GetCurrentThreadId()
    if not user32.RegisterHotKey(None, 1, flags | NO_REPEAT, key):
        state["error"] = ctypes.get_last_error()
        started.set()
        return
    started.set()
    msg = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        if msg.message == WM_HOTKEY:
            on_press()
    user32.UnregisterHotKey(None, 1)


async def _watch(ctx, setting, default, what, announce, action):
    """Claim the key config.json names under setting and run action on each press."""
    spec = str(ctx.cfg.get(setting, default) or "").strip()
    if not spec:
        return
    try:
        flags, key = parse(spec)
    except ValueError as e:
        print(f"[hotkeys] {setting} \"{spec}\": {e}. The {what} key is off.")
        return

    loop = asyncio.get_running_loop()
    presses = asyncio.Queue()

    def on_press():
        try:
            loop.call_soon_threadsafe(presses.put_nowait, None)
        except RuntimeError:
            pass  # she is shutting down

    state, started = {}, threading.Event()
    threading.Thread(target=_pump, args=(flags, key, on_press, state, started), daemon=True).start()
    await asyncio.to_thread(started.wait, 5)
    if "error" in state:
        why = "another program already has that key" if state["error"] == ALREADY_TAKEN else f"Windows error {state['error']}"
        print(f"[hotkeys] Could not claim {spec} for the {what} key: {why}.")
        return
    print(announce.format(key=spec))
    try:
        while True:
            await presses.get()
            try:
                await action()
            except Exception as e:  # one bad press must not cost her the key
                print(f"[hotkeys] {what} key: {type(e).__name__}: {e}")
    finally:
        user32.PostThreadMessageW(state["thread"], WM_QUIT, 0, 0)


@toolkit.background
async def listen_key(ctx):
    await _watch(ctx, "listen_hotkey", DEFAULT, "mic",
                 "Mic key: {key} switches her listening on and off, from any window.",
                 lambda: ctx.tell_page(type="mic_toggle"))


@toolkit.background
async def stop_key(ctx):
    await _watch(ctx, "stop_hotkey", DEFAULT_STOP, "stop",
                 "Stop key: {key} cuts her off at once, from any window.",
                 lambda: ctx.stop_all())
