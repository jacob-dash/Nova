"""Persistent memory: full conversation log, long-term facts, rolling summary.

Kept in PostgreSQL (app/db.py: tables messages, facts, meta, usage). What a turn needs is held in
RAM (the summary, the messages after it, the last 200 lines, the facts and the token totals), so
a turn never waits on the database and keeps working while it is down; writes are queued and, while
the database is down, spooled and replayed later. Searching everything ever said asks PostgreSQL
(full-text index) and falls back to the lines in RAM when it can't."""
import json
import re
import time
from datetime import datetime
from pathlib import Path

from .db import Unavailable, _add_agg, _usage_agg, clean, database

# Words of a question that say nothing about which memory is meant.
_COMMON = frozenset("the and for are was were has have had does did what who whom whose when where which why how that this "
                    "these those with from about you your his her their they them user user's any all can could would "
                    "should tell remember know said say".split())
WAIT_FOR_LOAD = 5.0     # at start, how long to wait for the first load before going on without it


class Memory:
    def __init__(self, path=None):
        """path: Nova's data folder (or, as before, a memory.db path inside it)."""
        folder = Path(path) if path else None
        if folder is not None and folder.suffix == ".db":
            folder = folder.parent
        self.db = database(folder)
        self.lock = self.db.lock
        self._wait(WAIT_FOR_LOAD)

    def _wait(self, timeout):
        end = time.monotonic() + timeout
        while not self.db.ready and self.db.state in ("starting", "up") and time.monotonic() < end:
            time.sleep(0.02)

    @property
    def mem(self):
        return self.db.mem

    def status(self):
        return self.db.status()

    def close(self):
        self.db.close()

    # ---- messages ---------------------------------------------------------
    def add_message(self, msg: dict) -> int:
        """Store one chat message exactly as it is sent to the model."""
        now = time.time()
        content = msg.get("content") or ""
        if not isinstance(content, str):
            content = json.dumps(content, ensure_ascii=False)
        content = clean(content)
        with self.lock:
            ident = self.db.next_id("max_msg")
            mem = self.mem
            raw = json.dumps(clean(msg), ensure_ascii=False)   # jsonb can't hold NUL (NUL)
            mem["rows"].append((ident, raw, now, msg["role"], content))
            if msg["role"] in ("user", "assistant") and content:
                mem["recent"].append((ident, now, msg["role"], content))
            self.db.submit("msg", ident, now, msg["role"], content, raw)
        self.db.bump("memory")
        return ident

    def context_rows(self):
        """Messages not yet folded into the summary, as (id, message) pairs."""
        with self.lock:
            upto = self.mem["upto"]
            rows = [(i, raw) for i, raw, _, _, _ in self.mem["rows"] if i > upto]
        # A fresh copy each time (callers may change what they get), as when it came from SQLite.
        out = [(i, json.loads(raw) if isinstance(raw, str) else json.loads(json.dumps(raw))) for i, raw in rows]
        # A tool result is only valid right after the call that produced it.
        while out and out[0][1]["role"] == "tool":
            out.pop(0)
        return out

    def summary(self) -> str:
        with self.lock:
            return self.mem["summary"]

    def set_summary(self, text: str, upto_id: int):
        with self.lock:
            mem = self.mem
            mem["summary"], mem["upto"] = text, int(upto_id)
            mem["rows"] = [r for r in mem["rows"] if r[0] > mem["upto"]]
            if self.db.ready:
                # Before the first load this summary only covers the lines said since the start;
                # the stored one stays and is loaded with them later.
                self.db.submit("meta", "summary", text)
                self.db.submit("meta", "summarized_upto", str(int(upto_id)))

    def history_for_ui(self, limit=60):
        with self.lock:
            rows = list(self.mem["recent"])[-max(0, int(limit)):] if limit else []
        return [{"role": r, "content": c, "ts": t} for _, t, r, c in rows]

    def recent_messages(self, limit=128):
        """The last user/assistant lines, newest first, as (id, ts, role, content)."""
        with self.lock:
            return list(reversed(list(self.mem["recent"])[-limit:]))

    def search(self, query: str, limit=8):
        """Keyword search over everything ever said, best matches first."""
        words = list(dict.fromkeys(w.lower() for w in re.findall(r"\w{3,}", query)))[:8]
        if not words:
            return []
        limit = max(1, min(100, int(limit)))
        try:
            if self.db.up():
                self.db.flush(1.0)      # lines just said are found too, as with SQLite
            expression = " | ".join("'" + w.replace("'", "''") + "':*" for w in words)
            rows = self.db.query(
                "SELECT extract(epoch FROM ts)::float8, role, content FROM messages "
                "WHERE fts @@ to_tsquery('simple', %s) AND role IN ('user','assistant') "
                "ORDER BY ts_rank(fts, to_tsquery('simple', %s)) DESC, id DESC LIMIT %s",
                (expression, expression, limit), timeout=3)
            return [{"ts": ts, "role": role, "content": content} for ts, role, content in rows]
        except Unavailable:
            pass
        # The database is down: the lines held in RAM only.
        with self.lock:
            seen = {}
            for i, ts, role, content in self.mem["recent"]:
                seen[i] = (ts, role, content)
            for i, raw, ts, role, content in self.mem["rows"]:
                if role in ("user", "assistant") and content:
                    seen[i] = (ts, role, content)
        scored = []
        for i, (ts, role, content) in seen.items():
            low = content.lower()
            hits = sum(w in low for w in words)
            if hits:
                scored.append((hits, i, ts, role, content))
        scored.sort(key=lambda r: (r[0], r[1]), reverse=True)
        return [{"ts": ts, "role": role, "content": content} for _, _, ts, role, content in scored[:limit]]

    # ---- facts ------------------------------------------------------------
    def search_facts(self, query: str, limit=8):
        """Saved memories that share a word with the query, best matches first. The prompt shows only the
        newest ones (app/context_budget.py); this is how she reaches the rest."""
        words = [w for w in dict.fromkeys(re.findall(r"\w{3,}", query.lower())) if w not in _COMMON]
        found = []
        for fact in self.facts():
            text = set(re.findall(r"\w{3,}", fact["text"].lower()))
            hits = sum(any(t.startswith(w) or (len(t) > 3 and w.startswith(t)) for t in text) for w in words)
            if hits:
                found.append((hits, fact["ts"], fact))
        found.sort(key=lambda f: f[:2], reverse=True)
        return [fact for _, _, fact in found[:limit]]

    def facts(self):
        with self.lock:
            items = sorted(self.mem["facts"].items(), key=lambda kv: (not kv[1][2], kv[0]))
        return [{"id": i, "ts": ts, "text": text, "pinned": bool(pinned)} for i, (ts, text, pinned) in items]

    def update_fact(self, fact_id, text, pinned=False):
        text = str(text).strip()
        if not text or len(text) > 4000:
            raise ValueError('Memory must contain 1–4000 characters')
        with self.lock:
            old = self.mem["facts"].get(fact_id)
            if old is None:
                return False
            self.mem["facts"][fact_id] = (old[0], text, bool(pinned))
            self.db.submit("fact_set", text, bool(pinned), fact_id)
        return True

    def add_fact(self, text: str) -> int:
        now, text = time.time(), text.strip()
        with self.lock:
            ident = self.db.next_id("max_fact")
            self.mem["facts"][ident] = (now, text, False)
            self.db.submit("fact", ident, now, text, False)
        return ident

    def delete_fact(self, fact_id: int) -> bool:
        with self.lock:
            if self.mem["facts"].pop(fact_id, None) is None:
                return False
            self.db.submit("fact_del", fact_id)
        return True

    # ---- token usage ------------------------------------------------------
    def add_usage(self, model, input, output, cache_write=0, cache_read=0, cost=None, covered=None):
        """Log one model call. `input` is the uncached part of the prompt; the
        cached parts are counted separately. cost is in USD, priced when the
        call was made, or None when the model's price is unknown. covered is
        given for a call a subscription paid for: its cost is 0 and covered is
        what it would have cost per token."""
        now = time.time()
        row = (now, int(input or 0), int(output or 0), int(cache_write or 0), int(cache_read or 0), cost, covered)
        with self.lock:
            self.mem["usage_recent"].append(row)
            self.db.submit("usage", self.db.uid(), now, str(model), *row[1:])

    def usage_month(self):
        """Totals for this calendar month (local time), the same fields as usage_totals plus "month"
        ("YYYY-MM"). RAM keeps only the last USAGE_RECENT_DAYS of rows, so the part of the month older
        than that is read from PostgreSQL once per month and load (it can't change), then kept.
        Raises Unavailable while the database is down and that part is not known yet."""
        today = datetime.now().date()
        start = datetime.combine(today.replace(day=1), datetime.min.time()).timestamp()
        with self.lock:
            cut = float(self.mem.get("usage_cut") or 0.0)
            recent = [r for r in self.mem["usage_recent"] if r[0] >= start]
        key = (start, cut)
        cached = getattr(self, "_month_base", None)
        if not cached or cached[0] != key:
            older = []
            if cut > start:
                older = [tuple(r) for r in self.db.query(
                    "SELECT extract(epoch FROM ts)::float8, input, output, cache_write, cache_read, cost, covered "
                    "FROM usage WHERE ts >= to_timestamp(%s) AND ts < to_timestamp(%s)", (start, cut))]
            cached = self._month_base = (key, _usage_agg(older))
        (calls, inp, outp, written, read, cost, unpriced, first,
         sub_calls, covered, sub_tokens) = (v or 0 for v in _add_agg(cached[1], _usage_agg(recent)))
        return {"month": today.strftime("%Y-%m"), "calls": calls, "input": inp + written + read, "output": outp,
                "cache_write": written, "cache_read": read, "cost": cost, "unpriced_calls": unpriced,
                "since": first or None, "subscription_calls": sub_calls, "subscription_tokens": sub_tokens,
                "subscription_value": covered}

    def usage_totals(self):
        """Running totals, for today (since local midnight) and for all time."""
        midnight = datetime.combine(datetime.now().date(), datetime.min.time()).timestamp()
        with self.lock:
            recent = list(self.mem["usage_recent"])
            base = list(self.mem["usage_base"])
        out = {}
        for name, agg in (("today", _usage_agg([r for r in recent if r[0] >= midnight])),
                          ("total", _add_agg(base, _usage_agg(recent)))):
            (calls, inp, outp, written, read, cost, unpriced, first,
             sub_calls, covered, sub_tokens) = (v or 0 for v in agg)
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
