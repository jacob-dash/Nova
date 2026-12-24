"""Unhandled errors in the sphere apps: what is new, and when to say so.

Each app records its own unhandled errors and 500s in a table sphere_errors, one row per distinct problem
(auth-spherein-space docs/errors.md), in its own database. Nova's role may read that table there and set
resolved_ms, nothing else. An app without PostgreSQL keeps the same table in a SQLite file of its own.

Alert once when a problem first appears and once more each time it comes back after being resolved. Everything
found in one look is one message; after a message the next one waits, longer each time while new ones keep
coming, so a bad deploy is one message now and one summary later, not fifty.

plugins/error_watch.py runs it. A message names the app, the error type and how often: no paths, ports or text."""
from __future__ import annotations

import os
import re
import sqlite3
import time
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

# app -> its database on the shared server, or the path of its SQLite file.
APPS = {
    "west": "west",
    "crm": "crm",
    "music": "music",
    "relays": "relays",
    "flights": "flights",
    "manga": "manga",
    "anime": "anime",
    "newsmap": "newsmap",   # the Windows server and the public tier
    "auth": "gateway",      # the gateway's own
    "jobs": Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "sphere-jobs" / "errors.db",
}
DEFAULTS = {
    "check_seconds": 60,
    "gap_minutes": 10,        # after a message, the next waits at least this long, doubling ...
    "gap_max_minutes": 60,    # ... to this while new problems keep coming
    "lines": 5,               # problems named in one message; the rest are counted
}
BLIND_AFTER = 3600        # an app whose records cannot be read for this long is told, once, or nobody would know
COLUMNS = ("fingerprint", "kind", "message", "frames", "route", "count", "first_seen_ms", "last_seen_ms", "first_build",
           "last_build", "trace_id", "resolved_ms", "reopened_ms", "reopens")
MAX_ROWS = 500


def settings(cfg) -> dict:
    given = cfg.get("error_watch")
    return {**DEFAULTS, **(given if isinstance(given, dict) else {})}


# ---- the tables ----------------------------------------------------------------------------------------

def database_url(url: str, database: str) -> str:
    """Nova's own connection string, pointed at another app's database (her role, her rights there)."""
    return urlunsplit(urlsplit(url)._replace(path="/" + database))


def _run(where, url, sql, params=()):
    """One statement against an app's table: rows for a SELECT, the changed count for an UPDATE. Raises when it
    cannot be reached; [] or 0 when the app has not made its table yet."""
    if isinstance(where, Path):
        if not where.is_file():
            return [] if sql.startswith("select") else 0
        conn = sqlite3.connect(where, timeout=2)
        try:
            with conn:
                cur = conn.execute(sql.replace("%s", "?"), params)
                return cur.fetchall() if sql.startswith("select") else cur.rowcount
        except sqlite3.OperationalError as e:
            if "no such table" in str(e):
                return [] if sql.startswith("select") else 0
            raise
        finally:
            conn.close()
    import psycopg
    if not url:
        raise OSError("no database settings")
    kw = {"connect_timeout": 5, "application_name": "nova-errors", "options": "-c statement_timeout=5000"}
    if urlsplit(url).hostname == "localhost" and "hostaddr=" not in url:
        kw["hostaddr"] = "127.0.0.1"
    try:
        with psycopg.connect(database_url(url, where), **kw) as conn:
            cur = conn.execute(sql, params)
            return cur.fetchall() if sql.startswith("select") else cur.rowcount
    except psycopg.errors.UndefinedTable:
        return [] if sql.startswith("select") else 0


def read(apps: dict, url, resolved=False) -> tuple[dict, list[str]]:
    """({app: [row, ...]} newest first, [apps that could not be read]). Open problems only, unless resolved."""
    sql = (f"select {', '.join(COLUMNS)} from sphere_errors {'' if resolved else 'where resolved_ms is null '}"
           f"order by last_seen_ms desc limit {MAX_ROWS}")
    found, failed = {}, []
    for app, where in apps.items():
        try:
            found[app] = [dict(zip(COLUMNS, r)) for r in _run(where, url, sql)]
        except Exception:   # noqa: BLE001 - one app away must not hide the others
            failed.append(app)
    return found, failed


def resolve(apps: dict, url, app: str, fingerprints: list[str], now: float | None = None) -> int:
    now_ms = int((now or time.time()) * 1000)
    return sum(_run(apps[app], url, "update sphere_errors set resolved_ms = %s where fingerprint = %s and resolved_ms is null",
                    (now_ms, f)) for f in fingerprints)


# ---- what to say, and when -----------------------------------------------------------------------------

def _clean(text, limit=60) -> str:
    return re.sub(r"[^A-Za-z0-9_.:\[\]-]", "", str(text or ""))[:limit]


def times(n) -> str:
    return "once" if int(n) == 1 else f"{int(n)} times"


def notice(state: dict, found: dict) -> None:
    """Moves what has not been told yet from the tables into state["pending"]. state["told"] remembers each open
    problem's current episode: when it first appeared, or when it last came back."""
    told, pending = state.setdefault("told", {}), state.setdefault("pending", {})
    for app, rows in found.items():
        open_keys = set()
        for r in rows:
            key = f"{app}:{r['fingerprint']}"
            open_keys.add(key)
            episode = int(r["reopened_ms"] or r["first_seen_ms"])
            if told.get(key) != episode:
                told[key] = episode
                pending[key] = {}
            if key in pending:
                pending[key] = {"app": app, "kind": _clean(r["kind"]), "count": int(r["count"]),
                                "back": bool(r["reopened_ms"]), "id": r["fingerprint"][:8]}
        for key in [k for k in told if k.startswith(app + ":") and k not in open_keys]:
            told.pop(key)            # resolved or expired: nothing left to tell
            pending.pop(key, None)


def blind(state: dict, failed: list[str], now: float) -> None:
    """Apps whose records cannot be read: an hour of that is a line in the next message, once per spell."""
    since = state.get("blind") or {}
    state["blind"] = {app: since.get(app) or {"since": now, "told": False} for app in failed}
    for app, spell in state["blind"].items():
        if not spell["told"] and now - spell["since"] >= BLIND_AFTER:
            spell["told"] = True
            state.setdefault("unread", []).append(app)
    state["unread"] = [app for app in state.get("unread") or [] if app in state["blind"]]


def message(pending: dict, lines: int, unread=()) -> str:
    items = list(pending.values())
    if unread:
        blind_line = (f"**Error records not readable** for an hour: {', '.join(sorted(unread))}. "
                      "New errors there would go unseen.")
        return "\n".join([message(pending, lines), blind_line]) if items else blind_line
    apps = sorted({p["app"] for p in items})
    out = [f"**{'New error' if len(items) == 1 else f'{len(items)} new errors'}** in {', '.join(apps)}"]
    for p in items[:lines]:
        how = f"came back after being resolved ({times(p['count'])} in all)" if p["back"] else times(p["count"])
        out.append(f"- {p['app']}: {p['kind']}, {how} ({p['id']})")
    if len(items) > lines:
        out.append(f"- and {len(items) - lines} more")
    out.append("Ask me about app errors for details.")
    return "\n".join(out)


def due(state: dict, conf: dict, now: float, quiet: bool) -> str | None:
    """The message to send now, if any; everything pending goes into it."""
    if quiet or not (state.get("pending") or state.get("unread")) or now < state.get("next_at", 0):
        return None
    first, most = float(conf["gap_minutes"]) * 60, float(conf["gap_max_minutes"]) * 60
    gap = float(state.get("gap") or 0)
    # Still in the same spell when this one was waiting for the last one's gap, or nearly.
    same_spell = gap and now - state.get("sent_at", 0) < 2 * gap
    state["gap"] = min(gap * 2, most) if same_spell else first
    state["sent_at"], state["next_at"] = now, now + state["gap"]
    text = message(state.get("pending") or {}, int(conf["lines"]), state.get("unread") or ())
    state["pending"], state["unread"] = {}, []
    return text


# ---- answers -------------------------------------------------------------------------------------------

def ago(ms, now: float) -> str:
    s = max(0, now - int(ms) / 1000)
    for size, name in ((86400, "day"), (3600, "hour"), (60, "minute")):
        if s >= size:
            n = int(s // size)
            return f"{n} {name}{'' if n == 1 else 's'} ago"
    return "just now"


def list_text(found: dict, failed: list[str], now: float) -> str:
    rows = sorted(((app, r) for app, rs in found.items() for r in rs), key=lambda x: -int(x[1]["last_seen_ms"]))
    out = [f"{len(rows)} open error{'' if len(rows) == 1 else 's'}." if rows else "No open errors."]
    for app, r in rows[:20]:
        out.append(f"- {app} {r['fingerprint'][:8]}: {r['kind']}{' at ' + r['route'] if r['route'] else ''}"
                   f"{': ' + r['message'][:100] if r['message'] else ''} ({times(r['count'])}, last {ago(r['last_seen_ms'], now)})")
    if len(rows) > 20:
        out.append(f"- and {len(rows) - 20} more")
    if failed:
        out.append(f"Could not read: {', '.join(failed)}.")
    return "\n".join(out)


def show_text(app: str, r: dict, now: float) -> str:
    out = [f"{app} {r['fingerprint'][:8]}: {r['kind']}", f"Message: {r['message'] or 'not kept'}"]
    if r["route"]:
        out.append(f"Route: {r['route']}")
    if r["frames"]:
        out.append("Where (file:function:line, innermost first): " + ", ".join(r["frames"].split("\n")))
    out.append(f"Seen {times(r['count'])}: first {ago(r['first_seen_ms'], now)} on build {r['first_build'] or 'unknown'}, "
               f"last {ago(r['last_seen_ms'], now)} on build {r['last_build'] or 'unknown'}")
    if r["reopens"]:
        out.append(f"Came back after being resolved: {times(r['reopens'])}")
    if r["trace_id"]:
        out.append(f"Latest request id (gateway request log): {r['trace_id']}")
    out.append("State: " + (f"resolved {ago(r['resolved_ms'], now)}" if r["resolved_ms"] else "open"))
    return "\n".join(out)


def pick(found: dict, ident: str) -> list[tuple[str, dict]]:
    """The rows whose id starts with ident (at least 6 of its hex digits)."""
    ident = str(ident or "").strip().lower()
    if not re.fullmatch(r"[0-9a-f]{6,32}", ident):
        return []
    return [(app, r) for app, rows in found.items() for r in rows if r["fingerprint"].startswith(ident)]
