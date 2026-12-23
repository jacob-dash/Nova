"""4chan thread tracker, the user's thread relay on this PC (its own project:
~/.t3/projects/4chan-thread-tracker, github jacob-dash/4chan-thread-tracker).

It watches 4chan threads and relays every new post to a Discord channel under
the "Nova" category on the spherein.space server, through a webhook. Asked to
track a thread, it finds the thread on the board by some words, makes the
channel (named by the user, such as "buyfags") and its webhook, and posts the
opening post plus the latest few replies. When a general dies or hits the bump
limit it follows the next thread with the same words by itself.

These tools ask its local server:

    GET  /api/trackers   what is tracked
    GET  /api/find       live threads on a board matching some words
    POST /api/track      start one (admin token)
    POST /api/untrack    stop one (admin token)

config.json: "thread_tracker_url" (http://127.0.0.1:8875; loopback only) and
"thread_tracker_key_file" (its admin token, %LOCALAPPDATA%\\thread-tracker\\admin-token.txt
by default). The token is read when a tool runs, sent only to the local
server and never shown to the model. The two changing tools are refused for
a page opened over the internet."""
import os
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from app import toolkit

DEFAULT_URL = "http://127.0.0.1:8875"
DEFAULT_KEY = r"%LOCALAPPDATA%\thread-tracker\admin-token.txt"
NOT_RUNNING = ("The thread tracker is not running (scheduled task ThreadTracker; "
               "start it with: schtasks /Run /TN ThreadTracker).")


class SetupError(Exception):
    pass


def _base(ctx) -> str:
    raw = str((ctx.cfg or {}).get("thread_tracker_url") or DEFAULT_URL).strip().rstrip("/")
    parts = urlsplit(raw)
    if (parts.scheme != "http" or parts.hostname not in ("127.0.0.1", "localhost", "::1")
            or parts.username or parts.password or parts.path or parts.query):
        raise SetupError("thread_tracker_url in config.json has to be a local address such as http://127.0.0.1:8875.")
    return raw


def _token(ctx) -> str:
    key_file = str((ctx.cfg or {}).get("thread_tracker_key_file") or DEFAULT_KEY)
    try:
        token = Path(os.path.expandvars(os.path.expanduser(key_file))).read_text(encoding="utf-8-sig").strip()
    except OSError:
        token = ""
    if not token:
        raise SetupError("The thread tracker's admin token could not be read (thread_tracker_key_file).")
    return token


async def _call(ctx, method, path, body=None, params=None):
    headers = {"x-admin-token": _token(ctx)} if method == "POST" else {}
    try:
        async with httpx.AsyncClient(timeout=90) as client:
            reply = await client.request(method, _base(ctx) + path, json=body, params=params, headers=headers)
    except httpx.TransportError:
        raise SetupError(NOT_RUNNING) from None
    try:
        data = reply.json()
    except ValueError:
        data = {"error": f"the tracker answered {reply.status_code}"}
    if reply.status_code >= 400 or data.get("error"):
        raise SetupError(str(data.get("error") or reply.status_code))
    return data


def _line(t) -> str:
    where = (f"No.{t.get('thread')} \"{t.get('subject') or '?'}\"" if t.get("thread")
             else "between threads, looking for the next one")
    state = {"live": "", "searching": " (searching)", "stopped": " (stopped)"}.get(t.get("state"), "")
    text = (f"#{t.get('name')}: /{t.get('board')}/ \"{t.get('query')}\", {where}{state}, "
            f"{t.get('relayed') or 0} posts relayed")
    if t.get("error"):
        text += f". Last problem: {t['error'][:160]}"
    return text


@toolkit.tool(
    "thread_tracker",
    "The user's 4chan thread tracker: list the threads being relayed to Discord channels, or, given a board "
    "and words, list the live threads on that board that match (to pick one before tracking it).",
    {
        "board": ("string", "Optional. A board such as /a/, to search it"),
        "words": ("string", "Optional. Words in the thread's subject or opening post, such as buyfag"),
    },
    approval="safe",
    keywords=["4chan", "thread tracker", "tracked threads", "/a/", "general thread"],
)
async def thread_tracker(args, ctx):
    try:
        board, words = str(args.get("board") or "").strip(), str(args.get("words") or "").strip()
        if board and words:
            found = (await _call(ctx, "GET", "/api/find", params={"board": board, "q": words}))["threads"]
            if not found:
                return f"No live thread on {board} matches \"{words}\"."
            return "\n".join(f"No.{t['no']} \"{t['subject'] or '(no subject)'}\", {t['replies']} replies"
                             f"{', past bump limit' if t['bumplimit'] else ''}: {t['url']}" for t in found)
        tracked = (await _call(ctx, "GET", "/api/trackers"))["trackers"]
        if not tracked:
            return "No threads are being tracked."
        return "\n".join(_line(t) for t in tracked)
    except SetupError as e:
        return str(e)


@toolkit.tool(
    "thread_track",
    "Start relaying a 4chan thread to Discord: finds the thread on the board by the words (or takes its number "
    "or link), makes a text channel with the given name under the Nova category on the spherein.space server "
    "plus a webhook in it, and posts every new reply there with its picture. When the thread dies the tracker "
    "follows the next thread matching the same words.",
    {
        "board": ("string", "The board, such as /a/"),
        "words": ("string", "Words that find the thread, such as buyfag"),
        "name": ("string", "Optional. The channel name, one word such as buyfags; the words are used if left out"),
        "thread": ("string", "Optional. The thread's number or link, when the user gave one"),
        "webhook": ("string", "Optional. A Discord webhook URL the user gave, to post there instead of a new channel"),
    },
    required=["board"],
    approval="ask",
    keywords=["track thread", "track the thread", "watch thread", "relay thread", "keep an eye on"],
    guide="When the user asks to track or keep an eye on a 4chan thread, use thread_track. The channel name is "
    "one plain word from what they called it: '/b/uyfags' or 'the buyfags thread' becomes name buyfags with "
    "words buyfag. If they did not say the board, ask. Say the channel name and the thread it found.",
)
async def thread_track(args, ctx):
    if getattr(ctx, "web", False):
        return "Not started: tracking can only be changed from the PC or the owner's Discord."
    body = {k: str(args.get(k) or "").strip() for k in ("board", "words", "name", "thread", "webhook")}
    body["query"] = body.pop("words")
    try:
        out = await _call(ctx, "POST", "/api/track", {k: v for k, v in body.items() if v})
    except SetupError as e:
        return f"Not tracked: {e}"
    made = "made the channel" if out.get("channel_created") else "using the existing channel"
    return (f"Tracking /{out['board']}/ No.{out['thread']} \"{out.get('subject') or ''}\" ({out.get('replies')} "
            f"replies) in #{out['name']} under Nova ({made}). The opening post and latest replies are being "
            f"posted now, then every new one. Thread: {out.get('url')}")


@toolkit.tool(
    "thread_untrack",
    "Stop relaying a tracked 4chan thread and block it, so the thread scout never picks it (or its next edition) "
    "again. A thread the scout picked by itself also loses its channel; the channel of one the user tracked is "
    "kept unless delete_channel is true.",
    {
        "name": ("string", "The tracked channel's name such as buyfags, or the thread's number or link"),
        "delete_channel": ("boolean", "Optional. Also delete the Discord channel; only when the user says so"),
    },
    required=["name"],
    approval="ask",
    keywords=["untrack", "stop tracking", "block thread", "block that thread", "don't want that thread"],
    guide="When the user does not want a tracked thread any more, or says to block it, use thread_untrack. If it is "
    "not clear which one they mean, list them with thread_tracker first.",
)
async def thread_untrack(args, ctx):
    if getattr(ctx, "web", False):
        return "Not stopped: tracking can only be changed from the PC or the owner's Discord."
    try:
        out = await _call(ctx, "POST", "/api/untrack", {"id": str(args.get("name") or ""),
                                                        "delete_channel": bool(args.get("delete_channel"))})
    except SetupError as e:
        return f"Not stopped: {e}"
    return f"Stopped tracking #{out['id']}" + (" and deleted the channel." if out.get("channel_deleted") else
                                                "; the channel is kept.") + (
        " It is blocked, so it won't be picked again." if out.get("blocked") else "")
