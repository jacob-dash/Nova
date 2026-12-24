"""Reminders. Nova speaks up when one comes due. They are kept in
data/reminders.json, so they survive a restart; one that came due while she was
off is delivered, marked late, as soon as she runs again.

Each one arrives, one way or the other (tests/test_silence.py): said aloud when the
user is at the desk, otherwise as a Discord DM. Only one she broke off in the middle
comes both ways: half a reminder may not have been understood. The DM goes out

- at once when they are away: no keyboard, mouse or word to her for
  "reminder_away_minutes" (config.json, 30 by default; 0 switches this test off),
- at once when she tried to say it and the model call failed,
- after "reminder_phone_minutes" (2) when she cannot speak: no page open, quiet
  company, a full-screen game, or a long job of hers.

"reminder_discord": false keeps them for her voice alone, however long that takes.
A reminder leaves the list only once it was said or its DM was queued."""
import asyncio
import json
import threading
import time
from datetime import datetime, timedelta

from app import discord_outbox, presence, toolkit
from app.sphere_kit import write_json

CHECK_SECONDS = 5
LATE_SECONDS = 120          # past this she mentions that the reminder is late
BROKEN_AFTER = 300          # a list that cannot be read or delivered for this long is told
PHONE_MINUTES = 2           # default for "reminder_phone_minutes"
REPEATS = {"hourly": timedelta(hours=1), "daily": timedelta(days=1), "weekly": timedelta(weeks=1)}
CLOCK_FORMATS = ("%H:%M", "%I:%M %p", "%I:%M%p", "%I %p", "%I%p")
# The tools run in worker threads and the clock on the event loop. Each reads
# the list, changes it and writes it back, which only one may do at a time: or
# a reminder set at the wrong moment is lost, or one already told comes back.
_changing = threading.Lock()


def _load(ctx) -> list:
    """The list. A file that is there but cannot be read raises: taken for an empty list, the next
    reminder set would write over all the others."""
    try:
        items = json.loads((ctx.data_dir / "reminders.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    return items if isinstance(items, list) else []


def _save(ctx, items):
    ctx.data_dir.mkdir(exist_ok=True)
    write_json(ctx.data_dir / "reminders.json", items, pretty=True)  # never a half-written list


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


def _is_due(item, now) -> bool:
    try:
        return float(item["due"]) <= now and bool(str(item["text"]).strip())
    except (KeyError, TypeError, ValueError):   # damaged by hand: left alone, and in nobody's way
        return False


def _dm(due, now) -> str:
    lines = [str(i["text"]) + (f" (was due {_when(i['due'])})" if now - i["due"] > LATE_SECONDS else "") for i in due]
    return f"**Reminder:** {lines[0]}" if len(lines) == 1 else "**Reminders:**\n" + "\n".join(f"- {line}" for line in lines)


def _note(due, now) -> str:
    told = "; ".join(f'"{i["text"]}"' + (
        f" (it was due {_when(i['due'])}, {int((now - i['due']) // 60)} minutes ago; say that it is late)"
        if now - i["due"] > LATE_SECONDS else "") for i in due)
    return (f"(A reminder the user asked you for has just come due: {told}. "
            "Tell them now, in your own voice, in a sentence or two. Do not mention this note.)")


def _done(ctx, delivered, now):
    """Take delivered reminders off the list, or move a repeating one on. The list is read again: it may
    have changed while she was talking."""
    items = []
    with _changing:
        for item in _load(ctx):
            if any(item.get("id") == d["id"] and item.get("due") == d["due"] for d in delivered):
                step = REPEATS.get(item.get("repeat") or "")
                if not step:
                    continue
                while item["due"] <= now:
                    item["due"] = (datetime.fromtimestamp(item["due"]) + step).timestamp()
            items.append(item)
        _save(ctx, items)


_delivered = {}   # (id, due) -> the reminder: told, but the list could not be saved without it yet


def _finish(ctx, due, now):
    _delivered.update({(i["id"], i["due"]): i for i in due})
    _done(ctx, list(_delivered.values()), now)
    _delivered.clear()


async def look(ctx, now=None):
    """Deliver what is due: aloud, or by DM (see the top of this file)."""
    now = time.time() if now is None else now
    if _delivered:
        _finish(ctx, [], now)
    due = [i for i in _load(ctx) if _is_due(i, now)]
    if not due:
        return
    phone = ctx.cfg.get("reminder_discord") is not False
    if not presence.away(ctx):
        said = await ctx.tell(_note(due, now), notice="Reminder: " + "; ".join(str(i["text"]) for i in due))
        if said:
            _finish(ctx, due, now)
            return
        if said is None:   # she cannot speak just now: a moment's patience, then the phone
            patience = float(ctx.cfg.get("reminder_phone_minutes", PHONE_MINUTES)) * 60
            due = [i for i in due if now - i["due"] >= patience]
    if due and phone and await asyncio.to_thread(
            discord_outbox.post, _dm(due, now), "reminder", ctx.data_dir) is not None:
        _finish(ctx, due, now)


@toolkit.background
async def watch(ctx):
    """The reminder clock."""
    said = failing = None
    told = False
    while True:
        await asyncio.sleep(CHECK_SECONDS)
        try:
            await look(ctx)
            said = failing = None
            told = False
        except Exception as e:   # an unreadable file for a moment must not end the clock
            failing = failing or time.monotonic()
            if not told and time.monotonic() - failing >= BROKEN_AFTER:
                told = await asyncio.to_thread(discord_outbox.post, "**Reminders are not working:** the list cannot be read or saved, "
                                               "so none may arrive until it is repaired.", "reminder", ctx.data_dir) is not None
            if said != type(e):
                print(f"[reminders] look failed: {type(e).__name__}: {e}", flush=True)
            said = type(e)
