"""Whether the user is at the PC: how long since the keyboard or mouse moved
anywhere in Windows, or since they last said something to her. The plugins
that speak unprompted (reminders, agent news, repairs, the morning brief) hold
their news for an empty desk with this.

Windows keeps the last input per session. Started at boot she runs in the background
session, where nobody ever types: there the input says nothing about the owner, and only
what they say to her does (background, away)."""
import ctypes
import os
import time

AWAY_MINUTES = 30   # default for "reminder_away_minutes" in config.json


class _LastInput(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]


def background() -> bool:
    """Whether this process runs in Windows' background session (0): no desktop, keyboard or mouse."""
    try:
        session = ctypes.c_uint(1)
        ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(session))
        return session.value == 0
    except (AttributeError, OSError):
        return False


def input_idle_seconds() -> float | None:
    """Seconds since the last keyboard or mouse input, or None when Windows
    will not say (from the background session it cannot)."""
    if background():
        return None
    try:
        info = _LastInput(ctypes.sizeof(_LastInput), 0)
        if ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
            return ((ctypes.windll.kernel32.GetTickCount() - info.dwTime) & 0xFFFFFFFF) / 1000
    except (AttributeError, OSError):
        pass
    return None


def away(ctx) -> bool:
    """No keyboard, mouse or word to her for "reminder_away_minutes" (0 turns
    the test off). When it cannot be told, they count as here; from the background
    session, where it never can, only their words to her count."""
    limit = ctx.cfg.get("reminder_away_minutes", AWAY_MINUTES)
    if not limit:
        return False
    idle, unheard = input_idle_seconds(), time.time() - getattr(ctx, "last_heard", 0.0)
    if idle is None:
        return background() and unheard >= float(limit) * 60
    return min(idle, unheard) >= float(limit) * 60
