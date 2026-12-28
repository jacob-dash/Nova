"""Measure how well Nova finds old conversations (Memory.search, app/memory.py).

    python -m evals.memory_search <folder> [--set dev|held|all] [--by query|question] [--old] [--down] [--show] [--notes]

<folder> holds two private files, never in this repo (they are the owner's conversations):

    corpus.json      {"upto": <last id folded into the summary>, "rows": [[id, ts, role, content], ...]}
                     the user and assistant lines, dumped over a read-only connection
    questions.json   [{"id", "kind", "set": "dev" or "held", "question": as the owner would say it,
                       "query": what she would send to search_memory,
                       "answers": [[first id, last id], ...] the lines of the right conversation; [] when the
                                  right answer is "nothing found",
                       "asof": id of the question itself when it was really asked, else null}]

The rows go into a throwaway schema (dropped at exit; the next run clears what a killed one left) on the PostgreSQL
that SPHERE_TEST_PG_URL names, never the live one (app/throwaway_pg.py). Each question is asked as
it is in use: only what was said before it exists, and the question itself is the newest line. A result is right
when its line lies in the right conversation. Only numbers and question ids are printed; --show adds the results'
line ids. --notes measures the notes she saved (Memory.search_facts) with two more private files: notes.json
([[id, ts, text, pinned], ...]) and note_questions.json (as questions.json, "answers" being note ids). --old measures the search as it was until 2026-12-25; --down the answer while PostgreSQL is away.
"""
import argparse
import json
import os
import re
import statistics
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("NOVA_PG_SCHEMA", f"nova_test_msearch_{os.getpid()}")

from app import recall  # noqa: E402
from app.memory import Memory  # noqa: E402


def old_search(memory, query, limit=8):
    """The search before: any word of the query, ts_rank, one line per result."""
    words = list(dict.fromkeys(w.lower() for w in re.findall(r"\w{3,}", query)))[:8]
    if not words:
        return []
    expression = " | ".join("'" + w.replace("'", "''") + "':*" for w in words)
    rows = memory.db.query(
        "SELECT id, extract(epoch FROM ts)::float8, role, content FROM messages "
        "WHERE fts @@ to_tsquery('simple', %s) AND role IN ('user','assistant') "
        "ORDER BY ts_rank(fts, to_tsquery('simple', %s)) DESC, id DESC LIMIT %s", (expression, expression, limit), timeout=3)
    return [{"id": i, "ts": ts, "role": role, "content": content} for i, ts, role, content in rows]


def old_search_facts(memory, query, limit=8):
    """The notes before: every note that shares a word with the query, the most shared words first."""
    common = set("the and for are was were has have had does did what who whom whose when where which why how that this "
                 "these those with from about you your his her their they them user user's any all can could would "
                 "should tell remember know said say".split())
    words = [w for w in dict.fromkeys(re.findall(r"\w{3,}", query.lower())) if w not in common]
    found = []
    for fact in memory.facts():
        text = set(re.findall(r"\w{3,}", fact["text"].lower()))
        hits = sum(any(t.startswith(w) or (len(t) > 3 and w.startswith(t)) for t in text) for w in words)
        if hits:
            found.append((hits, fact["ts"], fact))
    found.sort(key=lambda f: f[:2], reverse=True)
    return [fact for _, _, fact in found[:limit]]


class Store:
    """The corpus in a throwaway schema, cut back to what existed when a question was asked."""

    def __init__(self, corpus):
        self.rows = [tuple(r) for r in corpus["rows"]]
        self.upto = int(corpus.get("upto") or 0)
        self.temp = tempfile.TemporaryDirectory()
        self.memory = Memory(self.temp.name)
        end = time.monotonic() + 15
        while not (self.memory.db.ready and self.memory.db.up()):
            if time.monotonic() > end:
                raise SystemExit("no throwaway PostgreSQL: name one in SPHERE_TEST_PG_URL (tests/pg_server.py)")
            time.sleep(0.05)
        if self.memory.db.schema == "public":
            raise SystemExit("refusing to run on the live schema")
        self.cut = None          # the last line left, once a question from an earlier day took the later ones away
        self._insert(self.rows)

    def _insert(self, rows):
        with self.memory.db.connection() as conn, conn.cursor() as cur:
            cur.executemany("INSERT INTO messages(id,ts,role,content,raw) VALUES(%s,to_timestamp(%s),%s,%s,'{}')", rows)

    def ask(self, question, asof):
        """Make the store look as it did when the question was asked; returns the time of asking."""
        if self.cut and (asof or 1 << 60) > self.cut:
            raise ValueError("the lines this question needs are gone from the store: ask the newest questions first")
        self.cut = asof or self.cut
        with self.memory.db.connection() as conn:
            conn.execute("DELETE FROM messages WHERE id > %s", (asof or self.rows[-1][0],))
        if asof:
            rows = [r for r in self.rows if r[0] <= asof]
        else:
            rows = self.rows + [(self.rows[-1][0] + 1, self.rows[-1][1] + 60, "user", question)]
            self._insert(rows[-1:])
        with self.memory.lock:
            mem = self.memory.mem
            mem["recent"].clear()
            mem["recent"].extend(rows[-(mem["recent"].maxlen or 200):])
            mem["upto"] = min(self.upto, rows[-1][0] - 40)
            mem["rows"] = [(i, "{}", ts, role, content) for i, ts, role, content in rows if i > mem["upto"]]
            mem["max_msg"] = rows[-1][0]
        self.memory._vocabulary = type(self.memory._vocabulary)()   # the words said until then, not those of the last question
        return rows[-1][1]

    def close(self):
        self.memory.close()
        self.temp.cleanup()


def right(hit, answers):
    return any(a == hit["id"] if isinstance(a, int) else a[0] <= hit["id"] <= a[1] for a in answers)


def measure(store, questions, search):
    """One record per question: the place of the first right result (None: not found), how many came, ms."""
    out = []
    # Newest first: every question only takes lines away from the store.
    for q in sorted(questions, key=lambda q: -(q.get("asof") or 1 << 60)):
        now = store.ask(q["question"], q.get("asof"))
        search(q, now)                                      # the first call warms caches, as in a running Nova
        started = time.perf_counter()
        hits = search(q, now)
        took = (time.perf_counter() - started) * 1000
        place = next((n for n, h in enumerate(hits, 1) if right(h, q["answers"])), None)
        out.append(dict(id=q["id"], kind=q["kind"], set=q["set"], nothing=not q["answers"], place=place,
                        hits=len(hits), wrong=sum(not right(h, q["answers"]) for h in hits), ms=took, ids=[h["id"] for h in hits]))
    return sorted(out, key=lambda r: r["id"])


def report(records, title):
    real, empty = [r for r in records if not r["nothing"]], [r for r in records if r["nothing"]]
    first = sum(r["place"] == 1 for r in real)
    five = sum(bool(r["place"]) and r["place"] <= 5 for r in real)
    false = sum(r["hits"] > 0 for r in empty)
    times = [r["ms"] for r in records]
    print(f"{title}: first {first}/{len(real)}, top five {five}/{len(real)}, false finds {false}/{len(empty)}, "
          f"median {statistics.median(times):.0f} ms, slowest {max(times):.0f} ms")
    return first, five, false


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("folder")
    parser.add_argument("--set", default="dev", choices=("dev", "held", "all"))
    parser.add_argument("--by", default="query", choices=("query", "question", "recall"),
                        help="what is searched for: her keywords, the owner's sentence, or app/recall.py's lines for it")
    parser.add_argument("--old", action="store_true")
    parser.add_argument("--down", action="store_true")
    parser.add_argument("--show", action="store_true")
    parser.add_argument("--notes", action="store_true")
    args = parser.parse_args()
    if args.old and args.by == "recall":
        parser.error("--old measures the search only")
    if args.notes and args.by == "recall":
        parser.error("recall does not look at the notes")
    folder = Path(args.folder)
    corpus = json.loads((folder / "corpus.json").read_text(encoding="utf-8"))
    questions = [q for q in json.loads((folder / ("note_questions.json" if args.notes else "questions.json")).read_text(encoding="utf-8"))
                 if args.set in ("all", q["set"])]
    store = Store(corpus)
    try:
        memory = store.memory
        if args.notes:
            notes = json.loads((folder / "notes.json").read_text(encoding="utf-8"))
            memory.mem["facts"] = {i: (ts, text, pinned) for i, ts, text, pinned in notes}
        ids = {(round(ts, 3), content): i for i, ts, _, content in store.rows}

        def search(q, now):
            if args.by == "recall":
                return [{"id": ids.get((round(ts, 3), content), -1)} for ts, _, content in recall.find(memory, q["question"], now=now)]
            text = q[args.by]
            if args.notes:
                return old_search_facts(memory, text) if args.old else memory.search_facts(text, in_turn=True, now=now)
            return old_search(memory, text) if args.old else memory.search(text, in_turn=True, now=now)

        if args.down:
            memory.db.state = "down"
            real_ask = store.ask

            def ask(question, asof):
                memory.db.state = "up"
                try:
                    return real_ask(question, asof)
                finally:
                    memory.db.state = "down"
            store.ask = ask
        records = measure(store, questions, search)
        if args.show:
            for r in records:
                print(r["id"], r["set"], r["kind"], "place", r["place"], "hits", r["hits"], f"{r['ms']:.0f} ms", r["ids"])
        for name in ("dev", "held"):
            part = [r for r in records if r["set"] == name]
            if part:
                report(part, name)
                if args.notes:
                    print(f"  notes listed that do not answer: {sum(r['wrong'] for r in part)}")
        for kind in dict.fromkeys(r["kind"] for r in records):
            report([r for r in records if r["kind"] == kind], f"  {kind}") if any(
                r["kind"] == kind and not r["nothing"] for r in records) else None
    finally:
        store.memory.db.state = "up"
        store.close()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
