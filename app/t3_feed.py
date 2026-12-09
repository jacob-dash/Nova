"""The thread table the T3 pin watcher keeps (Infrastructure/t3-pin-watcher, run inside NewsMap).

That watcher is told about every change to a T3 Code thread over the app's own
WebSocket, the moment it happens, and writes what it knows to threads.json:
one row per top-level thread, named as `t3 thread list --json` names them.
Reading that file costs a millisecond. Asking the `t3` command-line tool costs
a process per project (0.9 s of processor time and 240 MB each while it runs),
which the agent watcher did every 30 s.

read() gives the rows, or None when the table cannot be trusted: no file, a
watcher that has stopped (it touches the file every 20 s while its stream is
connected, and marks it "synced": false when the stream drops), or anything
unreadable. The caller then asks the command-line tool, as it always did."""
import json
import os
import time
from pathlib import Path

# waifu/app/t3_feed.py -> the folder that holds waifu, NewsMap, t3-pin-watcher and data
FEED_FILE = Path(os.environ.get("T3_THREAD_FEED") or
                 Path(__file__).resolve().parent.parent.parent / "data" / "t3-pin-watcher" / "threads.json")
STALE_SECONDS = 120


def read(path: Path | None = None, now: float | None = None, stale: float = STALE_SECONDS) -> list[dict] | None:
    path = path or FEED_FILE
    try:
        touched = path.stat().st_mtime
        if (now or time.time()) - touched > stale:
            return None
        table = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(table, dict) or table.get("version") != 1 or table.get("synced") is not True:
            return None
        rows = table.get("threads")
        if not isinstance(rows, list):
            return None
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("threadId"), str) or not isinstance(row.get("status"), str):
                return None
        return rows
    except (OSError, ValueError):   # missing, half-replaced on Windows, or not JSON: not to be trusted this time
        return None
