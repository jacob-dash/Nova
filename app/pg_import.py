"""One-time import of Nova's old SQLite files into PostgreSQL (see db.py).

Runs by itself on Nova's first start with PostgreSQL, before anything is loaded, inside one
transaction under the migration lock. Every row keeps its id and is inserted with
ON CONFLICT DO NOTHING, so running it again adds nothing. After the commit it checks that every
source row is there, then renames each file (and its -wal/-shm) to *.before-postgres.db, so the
next start finds nothing to import. A file that fails the check is left in place and named in the
log; the import is tried again at the next start.

By hand (Nova stopped):  python -m app.pg_import [--dry-run] [data folder]"""
import json
import sqlite3
import sys
import time
from pathlib import Path

FILES = ("memory", "companion", "tasks", "bot_teams", "research", "tool_stats", "knowledge")


def _open(path):
    db = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=10)
    return db


def _tables(src):
    return {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def _cols(src, table):
    return [c[1] for c in src.execute(f"PRAGMA table_info({table})")]


def present(data_dir):
    return [n for n in FILES if (Path(data_dir) / f"{n}.db").is_file()]


def _rows(name, src):
    """(kind of check, [(sql, args)...], expected count, a query that counts what landed)"""
    from .db import clean, dumps
    tables = _tables(src)
    out = []        # (table label, statements, ids for the check)

    if name == "memory":
        stm = []
        for i, ts, role, content, raw in src.execute("SELECT id, ts, role, content, raw FROM messages"):
            try:
                body = json.loads(raw)
            except ValueError:
                body = {"role": role, "content": content}
            stm.append(("INSERT INTO messages(id,ts,role,content,raw) VALUES(%s,to_timestamp(%s),%s,%s,%s::jsonb) "
                        "ON CONFLICT (id) DO NOTHING", (i, ts, role, clean(content or ""), dumps(body))))
        out.append(("messages", stm, "SELECT count(*) FROM messages WHERE id <= %s",
                    src.execute("SELECT coalesce(max(id),0) FROM messages").fetchone()[0]))
        pinned = "pinned" in _cols(src, "facts")
        stm = [("INSERT INTO facts(id,ts,text,pinned) VALUES(%s,to_timestamp(%s),%s,%s) ON CONFLICT (id) DO NOTHING",
                (i, ts, clean(text), bool(p))) for i, ts, text, p in
               src.execute(f"SELECT id, ts, text, {'pinned' if pinned else '0'} FROM facts")]
        out.append(("facts", stm, None, None))
        stm = [("INSERT INTO meta(key,value) VALUES(%s,%s) ON CONFLICT (key) DO NOTHING", (k, clean(v)))
               for k, v in src.execute("SELECT key, value FROM meta")]
        out.append(("meta", stm, None, None))
        covered = "covered" in _cols(src, "usage")
        stm = [("INSERT INTO usage(id,ts,model,input,output,cache_write,cache_read,cost,covered) "
                "VALUES(%s,to_timestamp(%s),%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (id) DO NOTHING", tuple(r))
               for r in src.execute("SELECT id, ts, model, input, output, cache_write, cache_read, cost, "
                                    f"{'covered' if covered else 'NULL'} FROM usage")]
        out.append(("usage", stm, None, None))
    elif name == "companion":
        stm = [("INSERT INTO docs(store,id,updated,body) VALUES(%s,%s,to_timestamp(%s),%s::jsonb) "
                "ON CONFLICT (store,id) DO NOTHING", (f"companion.{kind}", ident, updated or time.time(),
                                                      dumps(json.loads(body))))
               for kind, ident, updated, body in src.execute("SELECT kind, id, updated, body FROM items")]
        if "settings" in tables:
            stm += [("INSERT INTO docs(store,id,updated,body) VALUES('companion.settings',%s,now(),%s::jsonb) "
                     "ON CONFLICT (store,id) DO NOTHING", (k, dumps(json.loads(v))))
                    for k, v in src.execute("SELECT key, value FROM settings")]
        out.append(("companion", stm, None, None))
    elif name in ("tasks", "bot_teams"):
        table, store = ("tasks", "tasks") if name == "tasks" else ("teams", "teams")
        stm = [("INSERT INTO docs(store,id,updated,body) VALUES(%s,%s,to_timestamp(%s),%s::jsonb) "
                "ON CONFLICT (store,id) DO NOTHING", (store, ident, updated or time.time(), dumps(json.loads(body))))
               for ident, updated, body in src.execute(f"SELECT id, updated, body FROM {table}")]
        out.append((store, stm, None, None))
    elif name == "research":
        stm = []
        for ident, kind, inv, created, updated, body in src.execute(
                "SELECT id, kind, investigation, created, updated, body FROM research"):
            doc = dict(json.loads(body), kind=kind, investigation=inv, created=created)
            stm.append(("INSERT INTO docs(store,id,updated,body) VALUES('research',%s,to_timestamp(%s),%s::jsonb) "
                        "ON CONFLICT (store,id) DO NOTHING", (ident, updated, dumps(doc))))
        out.append(("research", stm, None, None))
    elif name == "tool_stats":
        stm = [("INSERT INTO tool_calls(id,ts,tool,outcome,ms,via,origin) VALUES(%s,to_timestamp(%s),%s,%s,%s,%s,%s) "
                "ON CONFLICT (id) DO NOTHING", tuple(r))
               for r in src.execute("SELECT rowid, ts, tool, outcome, ms, via, origin FROM calls")]
        if "meta" in tables:
            since = src.execute("SELECT value FROM meta WHERE key='since'").fetchone()
            if since:
                stm.append(("INSERT INTO meta(key,value) VALUES('tool_stats_since',%s) ON CONFLICT (key) DO NOTHING",
                            (since[0],)))
        out.append(("tool_calls", stm, None, None))
    elif name == "knowledge":
        stm = [("INSERT INTO knowledge_chunks(id,source,part,text) VALUES(%s,%s,%s,%s) ON CONFLICT (id) DO NOTHING",
                (i, s, p, clean(t))) for i, s, p, t in src.execute("SELECT id, source, part, text FROM chunks")]
        if "vectors" in tables:
            stm += [("INSERT INTO knowledge_vectors(id,model,vector) VALUES(%s,%s,%s) ON CONFLICT (id,model) DO NOTHING",
                     (i, m, json.loads(v))) for i, m, v in src.execute("SELECT id, model, vector FROM vectors")]
        out.append(("knowledge", stm, None, None))
    return out


# What must be in PostgreSQL afterwards, per file: (sqlite count query, postgres count query, key)
CHECKS = {
    "memory": [("SELECT count(*) FROM messages", "SELECT count(*) FROM messages WHERE id = ANY(%s)", "SELECT id FROM messages"),
               ("SELECT count(*) FROM facts", "SELECT count(*) FROM facts WHERE id = ANY(%s)", "SELECT id FROM facts"),
               ("SELECT count(*) FROM usage", "SELECT count(*) FROM usage WHERE id = ANY(%s)", "SELECT id FROM usage")],
    "companion": [("SELECT count(*) FROM items",
                   "SELECT count(*) FROM docs WHERE store LIKE 'companion.%%' AND store<>'companion.settings' "
                   "AND (store || '/' || id) = ANY(%s)", "SELECT 'companion.' || kind || '/' || id FROM items")],
    "tasks": [("SELECT count(*) FROM tasks", "SELECT count(*) FROM docs WHERE store='tasks' AND id = ANY(%s)",
               "SELECT id FROM tasks")],
    "bot_teams": [("SELECT count(*) FROM teams", "SELECT count(*) FROM docs WHERE store='teams' AND id = ANY(%s)",
                   "SELECT id FROM teams")],
    "research": [("SELECT count(*) FROM research", "SELECT count(*) FROM docs WHERE store='research' AND id = ANY(%s)",
                  "SELECT id FROM research")],
    "tool_stats": [("SELECT count(*) FROM calls", "SELECT count(*) FROM tool_calls WHERE id = ANY(%s)",
                    "SELECT rowid FROM calls")],
    "knowledge": [("SELECT count(*) FROM chunks", "SELECT count(*) FROM knowledge_chunks WHERE id = ANY(%s)",
                   "SELECT id FROM chunks")],
}


def run(conn, data_dir, dry_run=False):
    """Import every old file found in data_dir. Returns a report, or None when there was nothing."""
    data_dir = Path(data_dir)
    names = present(data_dir)
    if not names:
        return None
    from .db import LOCK_KEY
    counts, sources = {}, {}
    with conn.transaction():
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_KEY,))
        for name in names:
            src = _open(data_dir / f"{name}.db")
            sources[name] = src
            try:
                for label, stm, _, _ in _rows(name, src):
                    groups = {}
                    for sql, args in stm:
                        groups.setdefault(sql, []).append(args)
                    with conn.cursor() as cur:
                        for sql, many in groups.items():
                            cur.executemany(sql, many)      # pipelined: one round trip per batch
                    counts[label] = counts.get(label, 0) + len(stm)
            except sqlite3.DatabaseError as e:
                # a file that isn't what it should be (an empty file, another table layout): left alone
                counts[f"{name}_error"] = str(e)[:120]
        if dry_run:
            raise _DryRun(counts)
    checked, moved, failed = {}, [], []
    for name, src in sources.items():
        ok = True
        try:
            for count_sql, pg_sql, keys_sql in CHECKS[name]:
                try:
                    want = src.execute(count_sql).fetchone()[0]
                    keys = [r[0] for r in src.execute(keys_sql)]
                except sqlite3.DatabaseError:
                    continue                      # no such table in this file: nothing to check
                got = conn.execute(pg_sql, (keys,)).fetchone()[0]
                checked[f"{name}:{count_sql.split()[-1]}"] = [want, got]
                ok = ok and got >= want
        finally:
            src.close()
        if ok and f"{name}_error" not in counts:
            try:
                for suffix in ("", "-wal", "-shm"):
                    path = data_dir / f"{name}.db{suffix}"
                    if path.exists():
                        target = data_dir / f"{name}.before-postgres.db{suffix}"
                        if target.exists():
                            target = data_dir / f"{name}.before-postgres-{int(time.time())}.db{suffix}"
                        path.rename(target)
                moved.append(name)
            except OSError as e:
                # Another program still has it open (an old Nova): imported all the same; the next
                # start imports it again, which adds nothing, and renames it then.
                failed.append(name)
                print(f"[db] {name}.db imported but not renamed: {e}")
        else:
            failed.append(name)
            print(f"[db] {name}.db did not import completely; left in place: {checked}")
    report = {"at": time.time(), "files": names, "counts": counts, "checked": checked, "moved": moved,
              "failed": failed}
    conn.execute("INSERT INTO meta(key,value) VALUES(%s,%s) ON CONFLICT (key) DO UPDATE SET value=excluded.value",
                 (f"legacy_import_{int(time.time())}", json.dumps(report)))
    return report


class _DryRun(Exception):
    def __init__(self, counts):
        super().__init__("dry run")
        self.counts = counts


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    dry = "--dry-run" in argv
    argv = [a for a in argv if a != "--dry-run"]
    from . import db as dbmod
    folder = Path(argv[0]) if argv else dbmod.LIVE_DATA
    print("files:", present(folder))
    conn = dbmod.open_connection(dbmod.read_url())
    dbmod.migrate(conn)
    try:
        report = run(conn, folder, dry_run=dry)
        print(json.dumps(report, indent=1))
    except _DryRun as d:
        print("dry run (rolled back):", json.dumps(d.counts))
    finally:
        conn.close()


if __name__ == "__main__":
    main()
