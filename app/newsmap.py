"""Bridge to NewsMap, the live world-news map on this PC. The news events on
the map come from its local web server, the anime list from the AniList
account connected to it, and the user's notes from the same server, which is
also where a new note is added."""
import base64
import hashlib
import hmac
import json
import secrets
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx

ANILIST = "https://graphql.anilist.co"
MAX_CHARS = 3800          # under the tool output limit, so nothing is cut mid-line
LIST_TTL = 600            # NewsMap caches the list for ten minutes as well
LIST_QUERY = """query ($userId: Int) {
  MediaListCollection(userId: $userId, type: ANIME) {
    lists { name status entries { status progress score(format: POINT_10) updatedAt
      media { title { romaji english native } format episodes status
              nextAiringEpisode { episode airingAt } } } }
  }
}"""
# What the user would say, to AniList's own names. Longer words match by prefix.
STATUSES = {
    "watching": "CURRENT", "current": "CURRENT", "planning": "PLANNING", "planned": "PLANNING",
    "plan": "PLANNING", "completed": "COMPLETED", "finished": "COMPLETED", "paused": "PAUSED",
    "hold": "PAUSED", "on hold": "PAUSED", "dropped": "DROPPED", "rewatching": "REPEATING", "repeating": "REPEATING",
}
LABELS = {
    "CURRENT": "Watching", "PLANNING": "Planning", "COMPLETED": "Completed",
    "PAUSED": "Paused", "DROPPED": "Dropped", "REPEATING": "Rewatching",
}

_lists = None   # (fetched at, lists)


SESSION_KEYS = ("SESSION_SECRET", "ADMIN_PASSWORD_HASH", "OAUTH_GOOGLE_CLIENT_SECRET", "OAUTH_GITHUB_CLIENT_SECRET")


def _env(folder: Path, wanted=("PORT", "BIND_HOST", "PUBLIC_URL")) -> dict:
    """The few settings asked for, and nothing else in the file."""
    found = {}
    try:
        for line in (folder / ".env").read_text(encoding="utf-8-sig", errors="replace").splitlines():
            key, _, value = line.partition("=")
            if key.strip() in wanted:
                value = value.strip()
                if len(value) > 1 and value[0] == value[-1] and value[0] in "\"'":
                    value = value[1:-1]
                found[key.strip()] = value
    except OSError:
        pass
    return found


def _session(folder: Path) -> str:
    """A sign-in for the private routes (the notes), signed the way NewsMap
    signs its own (see sign() in its server/auth.js). It lasts two minutes and
    is used for the one request: never stored, logged or shown to the model."""
    env = _env(folder, SESSION_KEYS)
    if not any(env.get(k) for k in SESSION_KEYS[1:]):
        raise RuntimeError("NewsMap has no login set up, so its notes are closed to everyone.")
    b64 = lambda raw: base64.urlsafe_b64encode(raw).rstrip(b"=").decode()
    key = hashlib.sha256(
        "{}|nm-session|{}|{}|{}".format(*(env.get(k, "").strip() for k in SESSION_KEYS)).encode()
    ).hexdigest()
    now = int(time.time() * 1000)
    payload = b64(json.dumps(
        {"u": "admin", "v": "password", "j": secrets.token_hex(16), "i": now, "e": now + 120_000}
    ).encode())
    return f"{payload}.{b64(hmac.new(key.encode(), payload.encode(), hashlib.sha256).digest())}"


async def _request(cfg: dict, method: str, path: str, params=None, body=None, private=False, what="news"):
    """Ask the NewsMap server directly on this machine. It only answers
    requests addressed to its public URL, so that goes in the Host header."""
    folder = Path(cfg["newsmap_dir"])
    env = _env(folder)
    port = env.get("PORT") or "3000"
    host = env.get("BIND_HOST") or "127.0.0.1"
    if host in ("0.0.0.0", "::"):
        host = "127.0.0.1"
    headers = {"Host": urlsplit(env.get("PUBLIC_URL") or f"http://localhost:{port}").netloc}
    if private:
        headers["Cookie"] = f"nm_auth={_session(folder)}"
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            reply = await client.request(method, f"http://{host}:{port}{path}", params=params, json=body, headers=headers)
    except httpx.TransportError:
        raise RuntimeError(
            f"NewsMap is not running, so its {what} can't be reached right now. "
            "Nothing was read or saved. It has to be started first."
        )
    if reply.status_code == 401:
        raise RuntimeError(
            "NewsMap did not accept the sign-in, so nothing was read or saved. Its login settings may have changed."
        )
    if reply.status_code not in (200, 201, 204):
        try:
            detail = reply.json().get("error") or ""
        except (ValueError, AttributeError):
            detail = ""
        raise RuntimeError(f"NewsMap answered with HTTP {reply.status_code}{': ' + detail if detail else ''}.")
    return reply.json() if reply.content else None


async def _get(cfg: dict, path: str, params: dict):
    return await _request(cfg, "GET", path, params)


def _ago(iso: str) -> str:
    try:
        minutes = (time.time() - datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()) / 60
    except (ValueError, AttributeError):
        return "?"
    if minutes < 60:
        return f"{max(1, round(minutes))} min ago"
    if minutes < 48 * 60:
        return f"{round(minutes / 60)} h ago"
    return f"{round(minutes / 1440)} days ago"


def _matches(event: dict, terms: list[str]) -> int:
    hay = " ".join(
        str(event.get(k) or "") for k in ("headline", "summary", "place", "country", "category")
    ).lower()
    return sum(term in hay for term in terms)


def _event_line(e: dict) -> str:
    where = ", ".join(x for x in (e.get("place"), e.get("country")) if x)
    count = e.get("sourceCount") or len(e.get("sources") or []) or 1
    backing = "1 source, unconfirmed" if count == 1 else f"{count} sources, {e.get('status', '?')}"
    line = (
        f"- [severity {e.get('severity', '?')}, {e.get('category', '?')}, {backing}, "
        f"{_ago(e.get('lastUpdate'))}{', ' + where if where else ''}] {e.get('headline', '')}"
    )
    summary = (e.get("summary") or "").strip()
    return f"{line}. {summary}" if summary else line


def _fit(header: str, lines: list[str], total: int) -> str:
    """As many whole lines as fit, and an honest note about the rest."""
    out, size = [], len(header)
    for line in lines:
        if size + len(line) > MAX_CHARS:
            break
        out.append(line)
        size += len(line) + 1
    if len(out) < total:
        out.append(f"({total - len(out)} more not shown. Narrow it with a query or fewer hours.)")
    return "\n".join([header, *out])


async def news(cfg: dict, query: str = "", hours=None) -> str:
    """The events on the map, most severe first. With a query, the events that
    mention it, reaching back into the archive of past days when the live map
    has little."""
    terms = [t for t in str(query or "").lower().split() if t]
    try:
        hours = max(1, min(int(hours), 72)) if hours else None
    except (TypeError, ValueError):
        hours = None
    window = hours or (72 if terms else 24)   # the server caps this at what it keeps
    events = (await _get(cfg, "/api/events", {"hours": window}))["events"]
    order = lambda e: (e.get("severity") or 0, e.get("lastUpdate") or "")

    if not terms:
        if not events:
            return f"NewsMap has no events from the last {window} hours."
        events.sort(key=order, reverse=True)
        by_severity = ", ".join(
            f"{n} at severity {s}"
            for s in (5, 4, 3)
            if (n := sum(1 for e in events if e.get("severity") == s))
        )
        header = (
            f"NewsMap: {len(events)} events in the last {window} hours ({by_severity}). "
            "Severity runs 1 to 5. Most severe first:"
        )
        return _fit(header, [_event_line(e) for e in events[:25]], len(events))

    # Every word if anything has them all, otherwise whatever has the most.
    scored = [(n, e) for e in events if (n := _matches(e, terms))]
    best = max((n for n, _ in scored), default=0)
    hits = [e for n, e in scored if n == best]
    hits.sort(key=order, reverse=True)
    note = "" if best in (0, len(terms)) else " (no event has every word; these match some)"
    lines = [_event_line(e) for e in hits[:25]]
    total = len(hits)
    if len(hits) < 8 and not hours:
        old = (await _get(cfg, "/api/archive", {"q": " ".join(terms), "limit": 15}))["events"]
        seen = {e.get("id") for e in hits}
        old = [e for e in old if e.get("id") not in seen]
        lines += [_event_line(e) + " (from the archive)" for e in old]
        total += len(old)
    if not lines:
        return f"NewsMap has nothing about '{query}' on the live map or in its archive."
    return _fit(f"NewsMap events about '{query}'{note}, most severe first:", lines, total)


# ---- Anime list ----
def _unseal(sealed: str) -> bytes:
    """NewsMap seals its AniList sign-in with Windows DPAPI for this Windows
    account. Opening it here works for the same reason it does there."""
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_char))]

    raw = base64.b64decode(sealed)
    buffer = ctypes.create_string_buffer(raw, len(raw))
    source, opened = Blob(len(raw), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char))), Blob()
    if not ctypes.windll.crypt32.CryptUnprotectData(
        ctypes.byref(source), None, None, None, None, 0, ctypes.byref(opened)
    ):
        raise RuntimeError("NewsMap's AniList sign-in could not be opened from this Windows account.")
    try:
        return ctypes.string_at(opened.data, opened.size)
    finally:
        free = ctypes.windll.kernel32.LocalFree
        free.argtypes = [ctypes.c_void_p]
        free(ctypes.cast(opened.data, ctypes.c_void_p))


def _account(cfg: dict) -> dict:
    """The AniList account connected in NewsMap. The token stays in memory for
    the one request and is never stored, logged or shown to the model."""
    try:
        saved = json.loads((Path(cfg["newsmap_dir"]) / "data" / "anilist.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise RuntimeError("No AniList account is connected in NewsMap. Connect one from its anime calendar.")
    if isinstance(saved.get("dpapi"), str):
        if sys.platform != "win32":
            raise RuntimeError("NewsMap's AniList sign-in is sealed for Windows.")
        saved = json.loads(_unseal(saved["dpapi"]))
    expires = saved.get("expiresAt")
    if not saved.get("accessToken") or not (saved.get("user") or {}).get("id"):
        raise RuntimeError("No AniList account is connected in NewsMap. Connect one from its anime calendar.")
    if expires and datetime.fromisoformat(expires.replace("Z", "+00:00")).timestamp() < time.time():
        raise RuntimeError("NewsMap's AniList sign-in has expired. Reconnect it from the anime calendar.")
    return saved


async def _anime_lists(cfg: dict) -> list[dict]:
    global _lists
    if _lists and time.time() - _lists[0] < LIST_TTL:
        return _lists[1]
    account = _account(cfg)
    try:
        async with httpx.AsyncClient(timeout=30) as client:
            reply = await client.post(
                ANILIST,
                json={"query": LIST_QUERY, "variables": {"userId": account["user"]["id"]}},
                headers={"Authorization": f"Bearer {account['accessToken']}", "Accept": "application/json"},
            )
    except httpx.TransportError:
        raise RuntimeError("AniList could not be reached (check the internet connection).")
    body = reply.json() if "json" in reply.headers.get("content-type", "") else {}
    if reply.status_code != 200 or body.get("errors"):
        detail = "; ".join(e.get("message", "") for e in body.get("errors") or []) or f"HTTP {reply.status_code}"
        raise RuntimeError(f"AniList refused the request: {detail}")
    lists = (body["data"]["MediaListCollection"] or {}).get("lists") or []
    _lists = (time.time(), lists)
    return lists


def _entry_line(entry: dict, with_status: bool = False) -> str:
    media = entry["media"]
    title = media["title"].get("english") or media["title"].get("romaji") or media["title"].get("native") or "?"
    parts = [f"episode {entry.get('progress') or 0} of {media.get('episodes') or '?'}"]
    if with_status:
        parts.insert(0, LABELS.get(entry.get("status"), entry.get("status") or "?").lower())
    if entry.get("score"):
        parts.append(f"scored {entry['score']:g}/10")
    upcoming = media.get("nextAiringEpisode")
    if upcoming:
        when = datetime.fromtimestamp(upcoming["airingAt"]).strftime("%a %b %d, %I:%M %p")
        parts.append(f"episode {upcoming['episode']} airs {when}")
    elif media.get("status") == "NOT_YET_RELEASED":
        parts.append("not out yet")
    return f"- {title} ({', '.join(parts)})"


async def anime_list(cfg: dict, status: str = "", query: str = "") -> str:
    """The user's anime list as NewsMap shows it under My list."""
    lists = await _anime_lists(cfg)
    entries = [e for l in lists for e in l.get("entries") or [] if e.get("media")]
    if not entries:
        return "The anime list is empty."
    entries.sort(key=lambda e: e.get("updatedAt") or 0, reverse=True)
    counts = ", ".join(
        f"{n} {label.lower()}"
        for key, label in LABELS.items()
        if (n := sum(1 for e in entries if e.get("status") == key))
    )

    terms = [t for t in str(query or "").lower().split() if t]
    if terms:
        def text(e):
            return " ".join(str(v or "") for v in e["media"]["title"].values()).lower()
        hits = [e for e in entries if all(t in text(e) for t in terms)]
        if not hits:
            return f"Nothing on the anime list matches '{query}'. The list has {counts}."
        return _fit(f"On the anime list matching '{query}':", [_entry_line(e, True) for e in hits], len(hits))

    word = str(status or "").strip().lower()
    wanted = next((v for k, v in STATUSES.items() if word and (word.startswith(k) or k.startswith(word))), None)
    if word and not wanted:
        return f"Unknown status '{status}'. Use one of: watching, planning, completed, paused, dropped, rewatching."
    wanted = wanted or "CURRENT"
    chosen = [e for e in entries if e.get("status") == wanted]
    header = f"Anime list: {counts}. {LABELS[wanted]} ({len(chosen)}), most recently updated first:"
    return _fit(header, [_entry_line(e) for e in chosen] or ["(none)"], len(chosen))


# ---- Notes ----
def _note_title(note: dict) -> str:
    return (note.get("title") or "").strip() or "(untitled)"


def _note_head(note: dict) -> str:
    pinned = ", pinned" if note.get("pinned") else ""
    return f"{_note_title(note)} (edited {_ago(note.get('updatedAt'))}{pinned})"


async def notes(cfg: dict, action: str = "list", title: str = "", body: str = "", query: str = "") -> str:
    """The user's notes in NewsMap, through the running server, so its own
    copy and the file on disk stay in step. Never edit data/notes.json."""
    action = str(action or "list").strip().lower()
    if action == "add":
        title, body = str(title or "").strip(), str(body or "").strip()
        if not title and not body:
            return "Nothing to save: a note needs a title or a body."
        note = await _request(cfg, "POST", "/api/notes", body={"title": title, "body": body}, private=True, what="notes")
        return f"Saved the note '{_note_title(note)}' in NewsMap ({len(note.get('body') or '')} characters of text)."
    if action != "list":
        return f"Unknown action '{action}'. Use 'list' or 'add'."

    found = (await _request(cfg, "GET", "/api/notes", private=True, what="notes"))["notes"]
    if not found:
        return "There are no notes in NewsMap yet."
    terms = [t for t in str(query or "").lower().split() if t]
    if not terms:
        lines = []
        for n in found:
            preview = " ".join((n.get("body") or "").split())
            lines.append(f"- {_note_head(n)}: {preview[:120]}{'...' if len(preview) > 120 else ''}")
        header = f"NewsMap has {len(found)} notes, pinned first, then newest. Give a query to read one in full:"
        return _fit(header, lines, len(found))

    hits = [n for n in found if all(t in f"{n.get('title', '')} {n.get('body', '')}".lower() for t in terms)]
    if not hits:
        return f"No note mentions '{query}'. NewsMap has {len(found)} notes."
    room = max(400, (MAX_CHARS - 200) // min(len(hits), 5))
    blocks = []
    for n in hits:
        text = (n.get("body") or "").strip() or "(empty)"
        if len(text) > room:
            text = text[:room] + f"\n(cut here: the note is {len(text)} characters long)"
        blocks.append(f"## {_note_head(n)}\n{text}")
    return _fit(f"Notes mentioning '{query}':", blocks, len(hits))
