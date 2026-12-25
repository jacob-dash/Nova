"""Persistent memory: full conversation log, long-term facts, rolling summary.

Kept in PostgreSQL (app/db.py: tables messages, facts, meta, usage). What a turn needs is held in
RAM (the summary, the messages after it, the last 200 lines, the facts and the token totals), so
a turn never waits on the database and keeps working while it is down; writes are queued and, while
the database is down, spooled and replayed later. Searching everything ever said asks PostgreSQL
(full-text index) and falls back to the lines in RAM when it can't."""
import json
import re
import threading
import time
from datetime import datetime
from pathlib import Path

from . import memory_search
from .db import Unavailable, _add_agg, _usage_agg, clean, database

# Words that say nothing about which saved note is meant: most notes start with "The user wants".
_NOTE_WORDS = re.compile(r"\b(user|owner)(['\u2019]?s)?\b|\bwants\b", re.I)
TURN_SECONDS = 3600     # the owner's newest message is what she is answering for this long
WAIT_FOR_LOAD = 5.0     # at start, how long to wait for the first load before going on without it


class Memory:
    def __init__(self, path=None):
        """path: Nova's data folder (or, as before, a memory.db path inside it)."""
        folder = Path(path) if path else None
        if folder is not None and folder.suffix == ".db":
            folder = folder.parent
        self.db = database(folder)
        self.lock = self.db.lock
        self._vocabulary, self._vocabulary_lock = memory_search.Vocabulary(), threading.RLock()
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

    def _current_turn(self, now=None):
        """(id of the first line of the turn she is in, the owner's words in it): the newest message of the
        owner's with what follows it. It is in front of her, so no search should find it. (None, "") when
        there is none: nothing was said yet, or she is at work on her own (a reminder) long after the last message."""
        now = time.time() if now is None else now
        with self.lock:
            recent = list(self.mem["recent"])
        n = next((k for k in range(len(recent) - 1, -1, -1) if recent[k][2] == "user"), None)
        if n is None or now - recent[n][1] > TURN_SECONDS:
            return None, ""
        said = [recent[n][3]]
        while n > 0 and recent[n - 1][2] == "user" and recent[n][1] - recent[n - 1][1] < 60:
            n -= 1                                  # one message heard in two parts
            said.insert(0, recent[n][3])
        # Without the post they reply to and the bridge's note on where it was said.
        return recent[n][0], " ".join(s.split("(The user is replying")[0].split("[written in")[0].strip() for s in said)

    def _words(self, last):
        """The table of every word said up to line `last` (app/memory_search.py), brought up to date from the index.
        The question being asked must not be in it: a misspelt word in it would count as a word that was said."""
        with self._vocabulary_lock:                 # held by _question() too
            vocabulary = self._vocabulary
            newest = self.db.query("SELECT coalesce(max(id), 0) FROM messages WHERE id <= %s", (last,), timeout=3)[0][0]
            if newest < vocabulary.upto:            # another store was loaded under it (tests, a restored copy)
                vocabulary = self._vocabulary = memory_search.Vocabulary()
            if newest > vocabulary.upto:
                lines = f"role IN ('user','assistant') AND content <> '' AND id > {int(vocabulary.upto)} AND id <= {int(newest)}"
                rows = self.db.query("SELECT word, ndoc FROM ts_stat(%s)", (f"SELECT fts FROM messages WHERE {lines}",), timeout=3)
                count = self.db.query(f"SELECT count(*) FROM messages WHERE {lines}", timeout=3)[0][0]
                for word, number in rows:
                    vocabulary.add(word, number)
                vocabulary.lines += count
                vocabulary.upto = newest
            return vocabulary

    def _question(self, query, last, now, asked):
        with self._vocabulary_lock:                 # another search may add words to the table meanwhile
            return memory_search.Question(query, self._words(last), now, asked)

    def _held(self, last):
        """(the lines in RAM up to line `last`, the table of their words), for when the database is down."""
        with self.lock:
            held = {i: (i, ts, role, content) for i, ts, role, content in self.mem["recent"]}
            held.update({i: (i, ts, role, content) for i, _, ts, role, content in self.mem["rows"]
                         if role in ("user", "assistant") and content})
        rows = sorted(r for r in held.values() if r[0] <= last)
        vocabulary = memory_search.Vocabulary()
        for row in rows:
            vocabulary.add_line(row[3])
        return rows, vocabulary

    def search(self, query: str, limit=8, in_turn=False, upto=None, now=None, min_cover=memory_search.MIN_COVER):
        """The old conversations a text is about, best first: {"id", "ts", "role", "content", "at", "reply": the
        line that goes with it or None, "score", "cover"}. Nothing when it was never talked about.
        in_turn: she is answering the owner, so their newest message is the question and is left out. upto: only lines
        up to this id. How it ranks: app/memory_search.py."""
        limit = max(1, min(100, int(limit)))
        current, asked = self._current_turn(now) if in_turn else (None, "")
        before = current - 1 if current else 1 << 62
        last = before if upto is None else min(before, upto)
        try:
            if self.db.up():
                self.db.flush(1.0)      # lines just said are found too, as with SQLite
            question = self._question(query, before, now, asked)
            columns = "id, extract(epoch FROM ts)::float8, role, content"
            lines = "role IN ('user','assistant') AND content <> '' AND id <= %s"
            if not question.terms:
                if not question.span:
                    return []
                return memory_search.in_time(question, self.db.query(
                    f"SELECT {columns} FROM messages WHERE {lines} AND ts >= to_timestamp(%s) AND ts < to_timestamp(%s) "
                    "ORDER BY id LIMIT 2000", (last, *question.span), timeout=3), limit)
            expression = question.expression()
            if not expression:
                return []
            rows = self.db.query(
                f"SELECT {columns} FROM messages WHERE fts @@ %s::tsquery AND {lines} "
                "ORDER BY ts_rank(fts, %s::tsquery) DESC, id DESC LIMIT %s",
                (expression, last, expression, memory_search.CANDIDATES), timeout=3)

            def around(ids):
                near = sorted({i + k for i in ids for k in range(-memory_search.NEAR_IDS, memory_search.NEAR_IDS + 1)})
                return self.db.query(f"SELECT {columns} FROM messages WHERE {lines} AND id = ANY(%s)", (last, near), timeout=3)

            return memory_search.answered(memory_search.rank(question, rows, around, limit, min_cover), asked)
        except Unavailable:
            pass
        # The database is down: the lines held in RAM only.
        rows, vocabulary = self._held(last)
        question = memory_search.Question(query, vocabulary, now, asked)
        if not question.terms:
            return memory_search.in_time(question, rows, limit) if question.span else []
        return memory_search.answered(memory_search.rank(question, rows, lambda ids: rows, limit, min_cover), asked)

    # ---- facts ------------------------------------------------------------
    def search_facts(self, query: str, limit=8, in_turn=False, now=None, min_cover=memory_search.NOTE_COVER):
        """Saved memories that a text is about, best first, judged like the conversations (search): a word rarely
        said counts for more, and a note must hold enough of the question. The prompt shows only the newest ones
        (app/context_budget.py); this is how she reaches the rest."""
        facts = self.facts()
        if not facts:
            return []
        current = self._current_turn(now)[0] if in_turn else None
        last = current - 1 if current else 1 << 62
        try:
            with self._vocabulary_lock:
                vocabulary = self._words(last).with_lines(f["text"] for f in facts)
        except Unavailable:
            vocabulary = self._held(last)[1].with_lines(f["text"] for f in facts)
        text = _NOTE_WORDS.sub(" ", query)
        question = memory_search.Question(text, vocabulary, now)
        if not question.terms:                      # "what is my name", "December 3"
            question = memory_search.Question(text, vocabulary, now, small=True)
        return memory_search.rank_notes(question, facts, limit, min_cover)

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
