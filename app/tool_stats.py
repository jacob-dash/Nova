"""How each tool is used: calls, failures, declines and time taken.

One row per tool call in data/tool_stats.db (a few dozen bytes a call). The
gear's tool list and GET /api/tools show the last 30 days per tool, and flag
tools nobody has called in that time, so an unused tool can be retired or a
broken one noticed. The first time it runs it fills itself in from the tool
results already in memory.db, which carry the outcome but not the time taken.

outcome is one of: ok, failed, declined (the user said no), held (the taint
guard held it back), invalid (bad arguments, unknown tool).
"""
import json
import os
import sqlite3
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# NOVA_TOOL_STATS_DB moves it (the tests point it at a scratch file, see tests/__init__.py).
DB = Path(os.environ.get("NOVA_TOOL_STATS_DB") or ROOT / "data" / "tool_stats.db")
WINDOW_DAYS = 30
OUTCOMES = ("ok", "failed", "declined", "held", "invalid")
_FAILED = ("Error:", "Missing argument:", "Unknown tool", "Invalid arguments:", "The command timed out",
           "Cancelled by the user")

_lock = threading.Lock()
_conn = None
_path = None


def _db(path=None):
    global _conn, _path
    path = Path(path or DB)
    if _conn is None or _path != path:
        path.parent.mkdir(parents=True, exist_ok=True)
        fresh = not path.exists()
        _conn = sqlite3.connect(str(path), check_same_thread=False)
        _conn.execute("PRAGMA journal_mode=WAL")
        _conn.execute("""CREATE TABLE IF NOT EXISTS calls(
            ts REAL NOT NULL, tool TEXT NOT NULL, outcome TEXT NOT NULL,
            ms REAL, via TEXT, origin TEXT)""")
        _conn.execute("CREATE INDEX IF NOT EXISTS calls_tool_ts ON calls(tool, ts)")
        _conn.execute("CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        _conn.commit()
        _path = path
        if fresh:
            _conn.execute("INSERT OR REPLACE INTO meta VALUES('since', ?)", (str(time.time()),))
            _conn.commit()
    return _conn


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
        with _lock:
            conn = _db(path)
            conn.execute("INSERT INTO calls VALUES(?,?,?,?,?,?)",
                         (time.time(), str(tool), outcome if outcome in OUTCOMES else "failed",
                          None if ms is None else round(float(ms), 1), via, origin))
            conn.commit()
    except (sqlite3.Error, OSError, ValueError) as e:
        print(f"[tool stats] {type(e).__name__}: {e}")


def backfill(memory_db, path=None):
    """Fill an empty stats file from the tool results kept in memory.db. Once."""
    try:
        with _lock:
            conn = _db(path)
            if conn.execute("SELECT value FROM meta WHERE key='backfilled'").fetchone():
                return 0
            src = sqlite3.connect(f"file:{Path(memory_db).as_posix()}?mode=ro", uri=True)
            rows = []
            first = None
            for ts, raw, content in src.execute("SELECT ts, raw, content FROM messages WHERE role='tool' ORDER BY ts"):
                try:
                    name = json.loads(raw).get("tool_name") if raw else None
                except ValueError:
                    name = None
                if not name:
                    continue
                first = ts if first is None else first
                rows.append((ts, name, outcome_of(content, True), None, None, "history"))
            src.close()
            conn.executemany("INSERT INTO calls VALUES(?,?,?,?,?,?)", rows)
            conn.execute("INSERT OR REPLACE INTO meta VALUES('backfilled', ?)", (str(len(rows)),))
            if first is not None:
                since = conn.execute("SELECT value FROM meta WHERE key='since'").fetchone()
                if not since or float(since[0]) > first:
                    conn.execute("INSERT OR REPLACE INTO meta VALUES('since', ?)", (str(first),))
            conn.commit()
            return len(rows)
    except (sqlite3.Error, OSError) as e:
        print(f"[tool stats] backfill: {type(e).__name__}: {e}")
        return 0


def summary(days=WINDOW_DAYS, path=None):
    """{tool: {calls, ok, failed, declined, held, invalid, avg_ms, last}} over the
    last `days` days, plus "_since": when stats begin."""
    out = {}
    try:
        with _lock:
            conn = _db(path)
            cutoff = time.time() - days * 86400
            for tool, outcome, n, avg_ms, last in conn.execute(
                    "SELECT tool, outcome, COUNT(*), AVG(ms), MAX(ts) FROM calls WHERE ts >= ? GROUP BY tool, outcome",
                    (cutoff,)):
                row = out.setdefault(tool, dict(calls=0, last=0.0, avg_ms=None, **{o: 0 for o in OUTCOMES}))
                row["calls"] += n
                row[outcome] = row.get(outcome, 0) + n
                row["last"] = max(row["last"], last or 0.0)
                if avg_ms is not None and outcome == "ok":
                    row["avg_ms"] = round(avg_ms)
            since = conn.execute("SELECT value FROM meta WHERE key='since'").fetchone()
            out["_since"] = float(since[0]) if since else time.time()
    except (sqlite3.Error, OSError) as e:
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
