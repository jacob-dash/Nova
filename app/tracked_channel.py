"""Which tracked 4chan thread a Discord channel belongs to, for a message the owner wrote there.

The Discord bridge only tells her "[written in #name on Discord ...]". She could not know that the channel is one
the thread tracker feeds, so "drop this channel" or "stop tracking this thread" got a refusal instead of a call to
thread_untrack. Here that name is looked up in the tracker's list and the turn gets a line saying which thread it
is and how to drop it (server._respond). It names the tracker only, never the thread's subject: that is a
stranger's text, and reading it would hold the untrack back (app/taint.py).
"""
import asyncio
import re
from urllib.parse import urlsplit

import httpx

DEFAULT_URL = "http://127.0.0.1:8875"
PLACE_MOST = 32   # the bridge cuts a channel's name to this many characters (Channel::place in bridge.rs)
WAIT_SECONDS = 2.0
# The bridge adds its note after the owner's words, so the last one counts.
_WRITTEN_IN = re.compile(r"\n\[written in #([\w-]{1,32}) on Discord, where other people can read your answer\.")
_SAFE_NAME = re.compile(r"[\w-]{1,100}")


def tracker_url(cfg) -> str:
    """The tracker's address on this PC; ValueError when the setting names anything else."""
    raw = str((cfg or {}).get("thread_tracker_url") or DEFAULT_URL).strip().rstrip("/")
    parts = urlsplit(raw)
    if (parts.scheme != "http" or parts.hostname not in ("127.0.0.1", "localhost", "::1")
            or parts.username or parts.password or parts.path or parts.query):
        raise ValueError("thread_tracker_url in config.json has to be a local address such as http://127.0.0.1:8875.")
    return raw


def place(text) -> str:
    """The server channel the bridge says a message was written in, as it cut the name, or ""."""
    found = _WRITTEN_IN.findall(str(text or ""))
    return found[-1] if found else ""


def note(text, trackers) -> str:
    """The line for the turn's context, or "" when the message is not from a tracked thread's channel."""
    here = place(text)
    if not here:
        return ""
    names = [n for n in (str(t.get("name") or "") for t in trackers or ())
             if _SAFE_NAME.fullmatch(n) and n[:PLACE_MOST].casefold() == here.casefold()]
    if not names:
        return ""
    if len(names) > 1:
        return ("The channel this was written in belongs to the 4chan thread tracker, but its shortened name fits more "
                f"than one tracked thread: {', '.join(names)}. If the user asks to drop, delete or stop tracking it, "
                "ask which of these they mean, then run thread_untrack with that name.")
    return (f"The channel this was written in is where the 4chan thread tracker relays the tracked thread '{names[0]}'. "
            "The message is from the user themselves, who owns this server and the tracker. If they ask to drop, "
            "remove, delete, stop, untrack or block this channel or this thread, that request is their OK: do it now "
            f"with use_tool, name thread_untrack, arguments {{\"name\": \"{names[0]}\"}}, without listing the threads or "
            "asking first. Add \"delete_channel\": true when they want the channel itself gone (\"drop this channel\"), "
            "and leave it out when they only want the tracking stopped.")


async def hint(text, cfg) -> str:
    """note() against the tracker's live list; "" when it cannot be asked. Asks nothing for any other message."""
    if not place(text):
        return ""

    async def ask():
        async with httpx.AsyncClient(timeout=WAIT_SECONDS) as client:
            reply = await client.get(tracker_url(cfg) + "/api/trackers")
            reply.raise_for_status()
            return reply.json()["trackers"]

    try:
        return note(text, await asyncio.wait_for(ask(), WAIT_SECONDS))
    except Exception as e:   # she still answers, only without knowing the thread
        print(f"[tracked_channel] the tracker's list could not be read: {type(e).__name__}", flush=True)
        return ""
