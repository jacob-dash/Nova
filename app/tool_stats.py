"""How each tool is used: calls, failures, declines and time taken.

One row per tool call in PostgreSQL (app/db.py: tool_calls; written behind, spooled while the
database is down). The gear's tool list and GET /api/tools show the last 30 days per tool, and
flag tools nobody has called in that time, so an unused tool can be retired or a broken one
noticed. (Calls from before 2026-12-08 were filled in once from memory.db's tool results, and
came over with the SQLite import.)

outcome is one of: ok, failed, declined (the user said no), held (the taint
guard held it back), invalid (bad arguments, unknown tool).
"""
import time
from pathlib import Path

from .db import Unavailable, database

WINDOW_DAYS = 30
OUTCOMES = ("ok", "failed", "declined", "held", "invalid")
_FAILED = ("Error:", "Missing argument:", "Unknown tool", "Invalid arguments:", "The command timed out",
           "Cancelled by the user")


def _db(path=None):
    """Nova's database, or (tests) the one of the data folder `path` names."""
    return database(Path(path) if path else None)


def outcome_of(text: str, ok: bool) -> str:
    text = str(text or "")
    if text.startswith("The user declined"):
        return "declined"
    if text.startswith(("Invalid arguments:", "Unknown tool")):
        return "invalid"
    return "ok" if ok and not text.startswith(_FAILED) else "failed"


def record(tool, outcome, ms=None, via=None, origin=None, path=None):
    """Note one call. Never raises: stats must not cost a tool call."""
    try:
        db = _db(path)
        db.submit("call", db.uid(), time.time(), str(tool), outcome if outcome in OUTCOMES else "failed",
                  None if ms is None else round(float(ms), 1), via, origin)
    except (OSError, ValueError, TypeError) as e:
        print(f"[tool stats] {type(e).__name__}: {e}")


def backfill(memory_db=None, path=None):
    """Was: fill an empty stats file from memory.db's tool results. Those rows came over with the
    SQLite import (app/pg_import.py), so there is nothing left to do."""
    return 0


def summary(days=WINDOW_DAYS, path=None):
    """{tool: {calls, ok, failed, declined, held, invalid, avg_ms, last}} over the
    last `days` days, plus "_since": when stats begin. Empty while the database is down."""
    out = {}
    try:
        db = _db(path)
        db.flush(2.0)                 # calls just recorded are counted
        cutoff = time.time() - days * 86400
        for tool, outcome, n, avg_ms, last in db.query(
                "SELECT tool, outcome, count(*), avg(ms), extract(epoch FROM max(ts))::float8 FROM tool_calls "
                "WHERE ts >= to_timestamp(%s) GROUP BY tool, outcome", (cutoff,), timeout=3):
            row = out.setdefault(tool, dict(calls=0, last=0.0, avg_ms=None, **{o: 0 for o in OUTCOMES}))
            row["calls"] += n
            row[outcome] = row.get(outcome, 0) + n
            row["last"] = max(row["last"], last or 0.0)
            if avg_ms is not None and outcome == "ok":
                row["avg_ms"] = round(avg_ms)
        first, since = db.query("SELECT extract(epoch FROM min(ts))::float8, "
                                "(SELECT value FROM meta WHERE key='tool_stats_since') FROM tool_calls", timeout=3)[0]
        known = [float(x) for x in (first, since) if x is not None]
        out["_since"] = min(known) if known else time.time()
    except (Unavailable, ValueError) as e:
        print(f"[tool stats] {type(e).__name__}: {e}")
        out["_since"] = time.time()
    return out


def annotate(catalog, days=WINDOW_DAYS, path=None):
    """Add each tool's usage to the gear's catalog. A family counts its members'
    calls too. "unused" is set only once stats cover the whole window."""
    stats = summary(days, path)
    since = stats.pop("_since", time.time())
    covered = time.time() - since >= days * 86400
    for item in catalog:
        names = [item["name"], *item.get("members", [])]
        rows = [stats[n] for n in names if n in stats]
        calls = sum(r["calls"] for r in rows)
        item["usage"] = {
            "calls": calls,
            "failed": sum(r["failed"] + r["invalid"] for r in rows),
            "declined": sum(r["declined"] for r in rows),
            "avg_ms": next((r["avg_ms"] for r in rows if r["avg_ms"] is not None), None),
            "last": max((r["last"] for r in rows), default=None) or None,
        }
        item["unused"] = covered and calls == 0 and item.get("offer") != "hidden"
    return {"days": days, "since": since, "covered": covered}
