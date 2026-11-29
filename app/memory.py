"""Persistent memory: full conversation log, long-term facts, rolling summary."""
import json
import re
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path


class Memory:
    def __init__(self, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False, timeout=30)
        self.lock = threading.Lock()
        with self.lock, self.db:
            self.db.executescript(
                """
                CREATE TABLE IF NOT EXISTS messages(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    raw TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS facts(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    text TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS usage(
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL,
                    model TEXT NOT NULL,
                    input INTEGER NOT NULL,
                    output INTEGER NOT NULL,
                    cache_write INTEGER NOT NULL,
                    cache_read INTEGER NOT NULL,
                    cost REAL
                );
                """
            )
            # Calls paid for by a subscription: cost is 0 and this holds what
            # they would have cost per token. NULL for calls billed as usual.
            if "covered" not in [c[1] for c in self.db.execute("PRAGMA table_info(usage)")]:
                self.db.execute("ALTER TABLE usage ADD COLUMN covered REAL")
            if "pinned" not in [c[1] for c in self.db.execute("PRAGMA table_info(facts)")]:
                self.db.execute("ALTER TABLE facts ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0")
            self.fts = False
            try:
                exists = self.db.execute("SELECT 1 FROM sqlite_master WHERE name='messages_fts'").fetchone()
                self.db.executescript("""
                    CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
                        content, content='messages', content_rowid='id');
                    CREATE TRIGGER IF NOT EXISTS messages_fts_insert AFTER INSERT ON messages BEGIN
                        INSERT INTO messages_fts(rowid,content) VALUES(new.id,new.content);
                    END;
                    CREATE TRIGGER IF NOT EXISTS messages_fts_delete AFTER DELETE ON messages BEGIN
                        INSERT INTO messages_fts(messages_fts,rowid,content) VALUES('delete',old.id,old.content);
                    END;
                    CREATE TRIGGER IF NOT EXISTS messages_fts_update AFTER UPDATE ON messages BEGIN
                        INSERT INTO messages_fts(messages_fts,rowid,content) VALUES('delete',old.id,old.content);
                        INSERT INTO messages_fts(rowid,content) VALUES(new.id,new.content);
                    END;
                """)
                if not exists:
                    self.db.execute("INSERT INTO messages_fts(messages_fts) VALUES('rebuild')")
                self.fts = True
            except sqlite3.OperationalError:
                pass  # Python builds without FTS5 retain the existing keyword search.

    # ---- meta -------------------------------------------------------------
    def _get_meta(self, key, default=""):
        row = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row[0] if row else default

    def _set_meta(self, key, value):
        self.db.execute(
            "INSERT INTO meta(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)),
        )

    # ---- messages ---------------------------------------------------------
    def add_message(self, msg: dict) -> int:
        """Store one chat message exactly as it is sent to the model."""
        with self.lock, self.db:
            cur = self.db.execute(
                "INSERT INTO messages(ts,role,content,raw) VALUES(?,?,?,?)",
                (time.time(), msg["role"], msg.get("content") or "", json.dumps(msg)),
            )
            return cur.lastrowid

    def context_rows(self):
        """Messages not yet folded into the summary, as (id, message) pairs."""
        with self.lock:
            upto = int(self._get_meta("summarized_upto", "0"))
            rows = self.db.execute(
                "SELECT id, raw FROM messages WHERE id>? ORDER BY id", (upto,)
            ).fetchall()
        out = [(i, json.loads(raw)) for i, raw in rows]
        # A tool result is only valid right after the call that produced it.
        while out and out[0][1]["role"] == "tool":
            out.pop(0)
        return out

    def summary(self) -> str:
        with self.lock:
            return self._get_meta("summary", "")

    def set_summary(self, text: str, upto_id: int):
        with self.lock, self.db:
            self._set_meta("summary", text)
            self._set_meta("summarized_upto", upto_id)

    def history_for_ui(self, limit=60):
        with self.lock:
            rows = self.db.execute(
                "SELECT role, content, ts FROM messages "
                "WHERE role IN ('user','assistant') AND content<>'' "
                "ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [{"role": r, "content": c, "ts": t} for r, c, t in reversed(rows)]

    def search(self, query: str, limit=8):
        """Keyword search over everything ever said, best matches first."""
        words = list(dict.fromkeys(w.lower() for w in re.findall(r"\w{3,}", query)))[:8]
        if not words:
            return []
        if self.fts:
            expression = " OR ".join('"' + w + '"*' for w in words)
            with self.lock:
                rows = self.db.execute("""SELECT m.ts,m.role,m.content FROM messages_fts f
                    JOIN messages m ON m.id=f.rowid WHERE messages_fts MATCH ?
                    AND m.role IN ('user','assistant') ORDER BY bm25(messages_fts),m.id DESC LIMIT ?""",
                    (expression, max(1, min(100, int(limit))))).fetchall()
            return [{"ts": ts, "role": role, "content": content} for ts, role, content in rows]
        where = " OR ".join("lower(content) LIKE ?" for _ in words)
        with self.lock:
            rows = self.db.execute(
                "SELECT id, ts, role, content FROM messages "
                f"WHERE role IN ('user','assistant') AND ({where}) "
                "ORDER BY id DESC LIMIT 400",
                [f"%{w}%" for w in words],
            ).fetchall()
        scored = []
        for i, ts, role, content in rows:
            low = content.lower()
            scored.append((sum(w in low for w in words), i, ts, role, content))
        scored.sort(key=lambda r: (r[0], r[1]), reverse=True)
        return [
            {"ts": ts, "role": role, "content": content}
            for _, _, ts, role, content in scored[:limit]
        ]

    # ---- facts ------------------------------------------------------------
    def facts(self):
        with self.lock:
            rows = self.db.execute("SELECT id, ts, text, pinned FROM facts ORDER BY pinned DESC, id").fetchall()
        return [{"id": i, "ts": ts, "text": text, "pinned": bool(pinned)} for i, ts, text, pinned in rows]

    def update_fact(self, fact_id, text, pinned=False):
        text = str(text).strip()
        if not text or len(text) > 4000:
            raise ValueError('Memory must contain 1–4000 characters')
        with self.lock, self.db:
            return self.db.execute('UPDATE facts SET text=?, pinned=? WHERE id=?',
                                   (text, int(bool(pinned)), fact_id)).rowcount > 0

    def add_fact(self, text: str) -> int:
        with self.lock, self.db:
            return self.db.execute(
                "INSERT INTO facts(ts,text) VALUES(?,?)", (time.time(), text.strip())
            ).lastrowid

    def delete_fact(self, fact_id: int) -> bool:
        with self.lock, self.db:
            return self.db.execute("DELETE FROM facts WHERE id=?", (fact_id,)).rowcount > 0

    # ---- token usage ------------------------------------------------------
    def add_usage(self, model, input, output, cache_write=0, cache_read=0, cost=None, covered=None):
        """Log one model call. `input` is the uncached part of the prompt; the
        cached parts are counted separately. cost is in USD, priced when the
        call was made, or None when the model's price is unknown. covered is
        given for a call a subscription paid for: its cost is 0 and covered is
        what it would have cost per token."""
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO usage(ts,model,input,output,cache_write,cache_read,cost,covered) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (time.time(), model, input, output, cache_write, cache_read, cost, covered),
            )

    def usage_totals(self):
        """Running totals, for today (since local midnight) and for all time."""
        midnight = datetime.combine(datetime.now().date(), datetime.min.time()).timestamp()
        out = {}
        with self.lock:
            for name, since in (("today", midnight), ("total", 0)):
                row = self.db.execute(
                    "SELECT COUNT(*), SUM(input), SUM(output), SUM(cache_write), "
                    "SUM(cache_read), SUM(cost), SUM(cost IS NULL), MIN(ts), "
                    "SUM(covered IS NOT NULL), SUM(covered), "
                    "SUM(CASE WHEN covered IS NOT NULL "
                    "THEN input+output+cache_write+cache_read ELSE 0 END) "
                    "FROM usage WHERE ts>=?",
                    (since,),
                ).fetchone()
                (calls, inp, outp, written, read, cost, unpriced, first,
                 sub_calls, covered, sub_tokens) = (v or 0 for v in row)
                out[name] = {
                    "calls": calls,
                    "input": inp + written + read,     # the whole prompt, cached or not
                    "output": outp,
                    "cache_write": written,
                    "cache_read": read,
                    "cost": cost,
                    "unpriced_calls": unpriced,
                    "since": first or None,
                    # The part a Claude subscription paid for (not in cost).
                    "subscription_calls": sub_calls,
                    "subscription_tokens": sub_tokens,
                    "subscription_value": covered,
                }
        return out
