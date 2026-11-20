"""Window and volume control.

window_control   list the open windows, focus one, move it to a monitor or a
                 half of one, minimize, maximize or restore it. It does not
                 close windows.
look_at_window   a picture of one window, sharper than a whole-monitor
                 screenshot, and what computer_click aims with.
volume_control   the PC's master volume, or one program's volume in the Windows
                 mixer: mute, unmute, set, up, down.

The user's layout lock (Documents/ChatGPT/Pepsi/screen_layout.py) keeps certain
windows pinned to their tiles and moves them straight back, so a move is
checked a moment later and reported honestly if it did not stick."""
import time

import _win

from app import toolkit

PLACES = {
    "full": (0, 0, 1, 1), "left": (0, 0, .5, 1), "right": (.5, 0, .5, 1), "top": (0, 0, 1, .5),
    "bottom": (0, .5, 1, .5), "center": (.15, .1, .7, .8),
    "top left": (0, 0, .5, .5), "top right": (.5, 0, .5, .5),
    "bottom left": (0, .5, .5, .5), "bottom right": (.5, .5, .5, .5),
}


def _monitor_of(window, screens) -> int:
    cx, cy = window["left"] + window["width"] // 2, window["top"] + window["height"] // 2
    for number, m in enumerate(screens, 1):
        if m["left"] <= cx < m["left"] + m["width"] and m["top"] <= cy < m["top"] + m["height"]:
            return number
    return 0


def _line(window, screens) -> str:
    state = "minimized" if window["minimized"] else "maximized" if window["maximized"] else \
        f"{window['width']}x{window['height']} at {window['left']},{window['top']}"
    where = _monitor_of(window, screens)
    return (f"- {window['title'][:80]} [{window['exe'].removesuffix('.exe')}] "
            + (f"monitor {where}, " if where and not window["minimized"] else "") + state)


@toolkit.tool(
    "window_control",
    "See and arrange the windows on the user's PC: list the open windows and "
    "which monitor each is on, bring one to the front, move it to a monitor or "
    "to half of one, or minimize, maximize or restore it. It cannot close a "
    "window.",
    {
        "action": ("string", "One of: list, focus, move, minimize, maximize, restore"),
        "window": ("string", "Which window, by part of its title or its program name (such as 'librewolf'). Not needed for list"),
        "monitor": ("integer", "For move: which monitor, 1 is the leftmost. Leave out to keep it on its own monitor"),
        "place": ("string", f"For move: where on the monitor. One of: {', '.join(PLACES)}"),
    },
    required=["action"],
    approval="safe",
    keywords=["window", "windows", "monitor", "monitors", "minimize", "maximize", "focus", "foreground", "arrange", "snap"],
    guide="Use window_control to see what windows are open, bring one to the "
    "front, or move, minimize or maximize one. Some of the user's windows are "
    "pinned by their layout lock and go straight back; the tool tells you when "
    "that happens, so say so rather than trying again.",
)
def window_control(args, ctx):
    action = str(args["action"]).strip().lower()
    screens = _win.monitors()
    if action == "list":
        front = _win.foreground().get("hwnd")
        lines = [_line(w, screens) + (" (has the keyboard)" if w["hwnd"] == front else "") for w in _win.windows()]
        layout = ", ".join(f"{n} is {m['width']}x{m['height']}" for n, m in enumerate(screens, 1))
        return f"Monitors, left to right: {layout}.\nOpen windows, front to back:\n" + "\n".join(lines or ["(none)"])
    if action not in ("focus", "move", "minimize", "maximize", "restore"):
        return "Error: action must be one of list, focus, move, minimize, maximize, restore."
    window = _win.find(str(args.get("window") or ""))
    if not window:
        return f"No open window matches '{args.get('window') or ''}'. Use action 'list' to see what is open."
    hwnd, name = window["hwnd"], window["title"][:70]
    if action == "focus":
        ok = _win.focus(hwnd)
        return f"'{name}' is in front and has the keyboard." if ok else f"Windows would not give '{name}' the keyboard."
    if action in ("minimize", "maximize", "restore"):
        _win.user32.ShowWindow(hwnd, {"minimize": 6, "maximize": 3, "restore": 9}[action])
        return f"Done: '{name}' is {action}d."

    place = str(args.get("place") or "full").strip().lower().replace("-", " ").replace("_", " ")
    place = {"left half": "left", "right half": "right", "top half": "top", "bottom half": "bottom",
             "fullscreen": "full", "full screen": "full", "centre": "center"}.get(place, place)
    if place not in PLACES:
        return f"Error: place must be one of {', '.join(PLACES)}."
    number = int(args.get("monitor") or _monitor_of(window, screens) or 1)
    if not 1 <= number <= len(screens):
        return f"Error: there are {len(screens)} monitors, numbered from 1 at the left."
    mon, (fx, fy, fw, fh) = screens[number - 1], PLACES[place]
    left, top = round(mon["left"] + fx * mon["width"]), round(mon["top"] + fy * mon["height"])
    width, height = round(fw * mon["width"]), round(fh * mon["height"])
    _win.user32.ShowWindow(hwnd, 9)  # out of minimized or maximized, so it can be placed
    _win.user32.SetWindowPos(hwnd, None, left, top, width, height, 0x0004 | 0x0010)  # keep order, no focus
    if place == "full":
        _win.user32.ShowWindow(hwnd, 3)
    time.sleep(1.3)  # the layout lock looks every half second
    now = _win.describe(hwnd)
    stuck = place == "full" or (abs(now["left"] - left) < 40 and abs(now["top"] - top) < 40)
    if _monitor_of(now, screens) != number or not stuck:
        return (f"'{name}' did not stay: it is back on monitor {_monitor_of(now, screens)} at {now['left']},{now['top']}. "
                "It is pinned there by the user's layout lock, which would have to be unlocked first.")
    return f"Moved '{name}' to {place} of monitor {number}."


def _look_risk(args, ctx):
    window = _win.find(str(args.get("window") or ""))
    return f"'{window['title'][:60]}' may show private messages or account details" if window and _win.sensitive(window) else None


@toolkit.tool(
    "look_at_window",
    "Take a picture of one window and look at it. Sharper than look_at_screen, "
    "and the picture to read positions from for computer_click. The window is "
    "brought to the front first so nothing covers it.",
    {"window": ("string", "Which window, by part of its title or its program name")},
    required=["window"],
    approval="ask",
    risk=_look_risk,
)
def look_at_window(args, ctx):
    window = _win.find(str(args["window"]))
    if not window:
        return f"No open window matches '{args['window']}'. Use window_control with action 'list'."
    _win.focus(window["hwnd"])
    time.sleep(0.4)
    window = _win.describe(window["hwnd"])
    if window["width"] < 8 or window["height"] < 8:
        return f"'{window['title']}' has no visible area to look at."
    image = _win.grab(window["left"], window["top"], window["width"], window["height"])
    title = window["title"][:60]
    return toolkit.Pictures(
        f"Took a picture of the window '{title}', attached. To click in it, give computer_click "
        f"window='{title}' and the position as pixels in this picture.",
        [(image, f"Window '{title}', {window['width']}x{window['height']} pixels on screen:")],
    )


# --------------------------------------------------------------- volume ----
def _master():
    from pycaw.pycaw import AudioUtilities

    speakers = AudioUtilities.GetSpeakers()
    volume = getattr(speakers, "EndpointVolume", None)
    if volume is None:  # older pycaw hands back the raw device
        from ctypes import POINTER, cast

        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import IAudioEndpointVolume

        volume = cast(speakers.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None), POINTER(IAudioEndpointVolume))
    return volume


@toolkit.tool(
    "volume_control",
    "Change the sound volume on the user's PC: mute, unmute, set it to a level, "
    "or turn it up or down. Acts on the whole PC unless a program is named, in "
    "which case only that program's volume changes.",
    {
        "action": ("string", "One of: status, mute, unmute, set, up, down"),
        "level": ("integer", "For set: the volume, 0 to 100"),
        "amount": ("integer", "Optional, for up and down: how many points, 10 by default"),
        "app": ("string", "Optional. One program to act on, by name, such as 'discord' or 'librewolf'. Leave out for the whole PC"),
    },
    required=["action"],
    approval="safe",
    keywords=["volume", "louder", "quieter", "mute", "unmute", "muted", "sound", "loud", "quiet"],
    guide="Use volume_control for the PC's volume, or one program's when the "
    "user names it. Muting the whole PC silences your own voice too, so say so. "
    "For 'mute the video' or 'mute the browser' use media_control instead.",
)
def volume_control(args, ctx):
    import comtypes
    from pycaw.pycaw import AudioUtilities

    action = str(args["action"]).strip().lower()
    if action not in ("status", "mute", "unmute", "set", "up", "down"):
        return "Error: action must be one of status, mute, unmute, set, up, down."
    app = str(args.get("app") or "").strip().lower().removesuffix(".exe")
    comtypes.CoInitialize()
    try:
        if app:
            targets = [s.SimpleAudioVolume for s in AudioUtilities.GetAllSessions()
                       if s.Process and app in s.Process.name().lower()]
            if not targets:
                playing = sorted({s.Process.name().removesuffix(".exe") for s in AudioUtilities.GetAllSessions() if s.Process})
                return f"No program called '{app}' is making sound. In the mixer now: {', '.join(playing) or 'nothing'}."
            read = lambda: (max(t.GetMasterVolume() for t in targets), any(t.GetMute() for t in targets))
            set_level = lambda v: [t.SetMasterVolume(v, None) for t in targets]
            set_mute = lambda m: [t.SetMute(m, None) for t in targets]
            what = f"{app}'s volume"
        else:
            master = _master()
            read = lambda: (master.GetMasterVolumeLevelScalar(), bool(master.GetMute()))
            set_level = lambda v: master.SetMasterVolumeLevelScalar(v, None)
            set_mute = lambda m: master.SetMute(m, None)
            what = "The PC's volume"
        level, _ = read()
        if action in ("mute", "unmute"):
            set_mute(1 if action == "mute" else 0)
        elif action == "set":
            if args.get("level") is None:
                return "Error: give a level from 0 to 100."
            set_level(max(0, min(100, int(args["level"]))) / 100)
        elif action in ("up", "down"):
            step = max(1, min(100, int(args.get("amount") or 10))) / 100
            set_level(max(0.0, min(1.0, level + (step if action == "up" else -step))))
        level, muted = read()
        return f"{what} is at {round(level * 100)} percent" + (", muted" if muted else "") + (
            ". Your own voice is muted with it." if muted and not app else ".")
    finally:
        comtypes.CoUninitialize()
