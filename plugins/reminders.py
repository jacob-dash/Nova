"""Reminders. Nova speaks up when one comes due. They are kept in
data/reminders.json, so they survive a restart; one that came due while she was
off, or while no page was open, is delivered as soon as she can speak again.

Nothing is announced to an empty desk. Once the user has not touched the
keyboard or mouse, or said anything to her, for "reminder_away_minutes"
(config.json, 30 by default; 0 switches this off), reminders that come due are
held quietly and delivered together when they are back."""
import asyncio
import ctypes
import json
import threading
import time
from datetime import datetime, timedelta

from app import toolkit

CHECK_SECONDS = 5
LATE_SECONDS = 120          # past this she mentions that the reminder is late
AWAY_MINUTES = 30           # default for "reminder_away_minutes"
REPEATS = {"hourly": timedelta(hours=1), "daily": timedelta(days=1), "weekly": timedelta(weeks=1)}
CLOCK_FORMATS = ("%H:%M", "%I:%M %p", "%I:%M%p", "%I %p", "%I%p")
# The tools run in worker threads and the clock on the event loop. Each reads
# the list, changes it and writes it back, which only one may do at a time: or
# a reminder set at the wrong moment is lost, or one already told comes back.
_changing = threading.Lock()


def _load(ctx) -> list:
    try:
        items = json.loads((ctx.data_dir / "reminders.json").read_text(encoding="utf-8"))
        return items if isinstance(items, list) else []
    except (OSError, ValueError):
        return []


def _save(ctx, items):
    ctx.data_dir.mkdir(exist_ok=True)
    scratch = ctx.data_dir / "reminders.json.tmp"
    scratch.write_text(json.dumps(items, indent=2), encoding="utf-8")
    scratch.replace(ctx.data_dir / "reminders.json")  # never a half-written list


class _LastInput(ctypes.Structure):
    _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]


def _quiet_seconds(ctx) -> float:
    """How long since the user last did anything: touched the keyboard or mouse
    anywhere in Windows, or sent her a message (speaking to her moves neither)."""
    quiet = time.time() - getattr(ctx, "last_heard", 0.0)
    try:
        info = _LastInput(ctypes.sizeof(_LastInput), 0)
        if ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
            ticks = (ctypes.windll.kernel32.GetTickCount() - info.dwTime) & 0xFFFFFFFF
            quiet = min(quiet, ticks / 1000)
    except (AttributeError, OSError):
        return 0.0  # cannot tell: carry on as if they are here
    return quiet


def _away(ctx) -> bool:
    limit = ctx.cfg.get("reminder_away_minutes", AWAY_MINUTES)
    return bool(limit) and _quiet_seconds(ctx) >= float(limit) * 60


def _when(stamp: float) -> str:
    due = datetime.fromtimestamp(stamp)
    days = (due.date() - datetime.now().date()).days
    day = {0: "today", 1: "tomorrow"}.get(days) or due.strftime("%A, %B %d")
    return f"{day} at {due.strftime('%I:%M %p').lstrip('0')}"


def _parse_at(text: str) -> datetime:
    text = text.strip()
    try:
        return datetime.fromisoformat(text)  # 2026-11-21 15:30
    except ValueError:
        pass
    for fmt in CLOCK_FORMATS:  # a time alone: today, or tomorrow if it has passed
        try:
            clock = datetime.strptime(text.upper(), fmt).time()
        except ValueError:
            continue
        due = datetime.combine(datetime.now().date(), clock)
        return due if due > datetime.now() else due + timedelta(days=1)
    raise ValueError(f"could not read '{text}' as a time; use YYYY-MM-DD HH:MM")


def _line(item) -> str:
    repeat = f", repeats {item['repeat']}" if item.get("repeat") else ""
    return f"#{item['id']}: {item['text']} ({_when(item['due'])}{repeat})"


@toolkit.tool(
    "set_reminder",
    "Set a reminder for the user. When it comes due you speak up and tell them, "
    "even if they have said nothing. Give either in_minutes or at.",
    {
        "text": ("string", "What to remind them of, as you would say it to them"),
        "in_minutes": ("number", "Minutes from now. For 'in 20 minutes', 'in two hours'"),
        "at": ("string", "A set time in the user's local time: 'YYYY-MM-DD HH:MM' (24 hour), or 'HH:MM' alone for the next time the clock reads that"),
        "repeat": ("string", "Optional. 'hourly', 'daily' or 'weekly' to keep repeating. Leave out for once"),
    },
    required=["text"],
    approval="safe",
    keywords=["reminder", "reminders", "timer", "alarm", "wake me"],
    guide="When the user asks to be reminded of something, or for a timer or an "
    "alarm, set it with set_reminder and tell them when it will go off. Work the "
    "time out from the current time you are given. list_reminders shows what is "
    "pending and cancel_reminder removes one. Never promise to remind them "
    "without setting one.",
)
def set_reminder(args, ctx):
    text = str(args["text"]).strip()
    if not text:
        return "Error: the reminder needs some text."
    repeat = str(args.get("repeat") or "").strip().lower()
    if repeat in ("none", "once", "no"):
        repeat = ""
    if repeat and repeat not in REPEATS:
        return f"Error: repeat must be one of {', '.join(REPEATS)}, or left out."
    if args.get("in_minutes") not in (None, ""):
        minutes = float(args["in_minutes"])
        if minutes <= 0:
            return "Error: in_minutes must be more than zero."
        due = datetime.now() + timedelta(minutes=minutes)
    elif args.get("at"):
        due = _parse_at(str(args["at"]))
        if due <= datetime.now():
            return f"Error: {due:%Y-%m-%d %H:%M} has already passed. It is now {datetime.now():%Y-%m-%d %H:%M}."
    else:
        return "Error: give either in_minutes or at."
    with _changing:
        items = _load(ctx)
        item = {
            "id": max((i["id"] for i in items), default=0) + 1,
            "text": text, "due": due.timestamp(), "repeat": repeat, "created": time.time(),
        }
        _save(ctx, items + [item])
    return f"Reminder set. {_line(item)}"


@toolkit.tool(
    "list_reminders",
    "List the reminders that are still waiting to go off, with their ids.",
    approval="safe",
)
def list_reminders(args, ctx):
    items = sorted(_load(ctx), key=lambda i: i["due"])
    return "\n".join(_line(i) for i in items) or "No reminders are set."


@toolkit.tool(
    "cancel_reminder",
    "Cancel a reminder by its id, from list_reminders.",
    {"reminder_id": ("integer", "The id shown next to the reminder")},
    required=["reminder_id"],
    approval="safe",
)
def cancel_reminder(args, ctx):
    with _changing:
        items = _load(ctx)
        kept = [i for i in items if i["id"] != int(args["reminder_id"])]
        if len(kept) == len(items):
            return "No reminder with that id."
        _save(ctx, kept)
    return "Cancelled."


@toolkit.background
async def watch(ctx):
    """Tell the user about reminders as they come due, unless they are away."""
    held = False  # something came due while the desk was empty
    while True:
        await asyncio.sleep(CHECK_SECONDS)
        now = time.time()
        due = [i for i in _load(ctx) if i["due"] <= now]
        if not due:
            held = False
            continue
        if _away(ctx):
            held = True  # say nothing and show nothing until they are back
            continue
        told = []
        for item in due:
            late = now - item["due"]
            told.append(f'"{item["text"]}"' + (
                f" (it was due {_when(item['due'])}, {int(late // 60)} minutes ago; say that it is late)"
                if late > LATE_SECONDS else ""
            ))
        note = (
            "(A reminder the user asked you for has just come due: " + "; ".join(told) + ". "
            + ("The user was away from their desk and has only just come back, so you held it for them. " if held else "")
            + "Tell them now, in your own voice, in a sentence or two. Do not mention this note.)"
        )
        notice = "Reminder: " + "; ".join(i["text"] for i in due)
        if not await ctx.say(note, notice=notice):
            continue  # no page open, or she is mid-reply: try again shortly
        held = False
        # Read the list again: it may have changed while she started talking.
        done, items = {i["id"] for i in due}, []
        with _changing:
            for item in _load(ctx):
                if item["id"] in done:
                    step = REPEATS.get(item.get("repeat") or "")
                    if not step:
                        continue
                    while item["due"] <= now:
                        item["due"] = (datetime.fromtimestamp(item["due"]) + step).timestamp()
                items.append(item)
            _save(ctx, items)
