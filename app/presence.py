"""Whether the user is at the PC: how long since the keyboard or mouse moved
anywhere in Windows, or since they last said something to her. The plugins
that speak unprompted (reminders, agent news, repairs, the morning brief) hold
their news for an empty desk with this."""
import ctypes
import time

AWAY_MINUTES = 30   # default for "reminder_away_minutes" in config.json


class _LastInput(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]


def input_idle_seconds() -> float | None:
    """Seconds since the last keyboard or mouse input, or None when Windows
    will not say."""
    try:
        info = _LastInput(ctypes.sizeof(_LastInput), 0)
        if ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
            return ((ctypes.windll.kernel32.GetTickCount() - info.dwTime) & 0xFFFFFFFF) / 1000
    except (AttributeError, OSError):
        pass
    return None


def away(ctx) -> bool:
    """No keyboard, mouse or word to her for "reminder_away_minutes" (0 turns
    the test off). When it cannot be told, they count as here."""
    limit = ctx.cfg.get("reminder_away_minutes", AWAY_MINUTES)
    if not limit:
        return False
    idle = input_idle_seconds()
    if idle is None:
        return False
    return min(idle, time.time() - getattr(ctx, "last_heard", 0.0)) >= float(limit) * 60
