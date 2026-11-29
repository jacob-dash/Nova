"""Durable research workspace, deliberately separate from companion memory."""
import json
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path


class ResearchStore:
    def __init__(self, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, check_same_thread=False, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.db:
            self.db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS research(
                    id TEXT PRIMARY KEY, kind TEXT NOT NULL, investigation TEXT NOT NULL,
                    created REAL NOT NULL, updated REAL NOT NULL, body TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS research_kind ON research(kind, updated);
                CREATE INDEX IF NOT EXISTS research_case ON research(investigation, kind);
            """)
            try:
                self.db.executescript("""
                    CREATE VIRTUAL TABLE IF NOT EXISTS research_fts USING fts5(id UNINDEXED, text);
                    CREATE TRIGGER IF NOT EXISTS research_insert AFTER INSERT ON research BEGIN
                        INSERT INTO research_fts(id,text) VALUES(new.id,new.body);
                    END;
                    CREATE TRIGGER IF NOT EXISTS research_update AFTER UPDATE ON research BEGIN
                        DELETE FROM research_fts WHERE id=old.id;
                        INSERT INTO research_fts(id,text) VALUES(new.id,new.body);
                    END;
                    CREATE TRIGGER IF NOT EXISTS research_delete AFTER DELETE ON research BEGIN
                        DELETE FROM research_fts WHERE id=old.id;
                    END;
                """)
                if not self.db.execute("SELECT 1 FROM research_fts LIMIT 1").fetchone():
                    self.db.execute("INSERT INTO research_fts SELECT id,body FROM research")
                self.fts = True
            except sqlite3.OperationalError:
                self.fts = False

    def _decode(self, row):
        if row is None:
            raise ValueError("No research item with that id.")
        return dict(json.loads(row["body"]), id=row["id"], kind=row["kind"],
                    investigation=row["investigation"], created=row["created"], updated=row["updated"])

    def get(self, item_id, kind=None):
        with self.lock:
            item = self._decode(self.db.execute("SELECT * FROM research WHERE id=?", (item_id,)).fetchone())
        if kind and item["kind"] != kind:
            raise ValueError(f"Expected a {kind} id.")
        return item

    @contextmanager
    def transaction(self):
        """Keep grouped writes atomic, including against another Nova process."""
        with self.lock:
            if self.db.in_transaction:
                yield
            else:
                with self.db:
                    self.db.execute("BEGIN IMMEDIATE")
                    yield

    def put(self, kind, body, investigation="", item_id=None):
        with self.transaction():
            now = time.time()
            if investigation:
                self.get(investigation, "investigation")
            item_id = item_id or uuid.uuid4().hex[:16]
            values = {k: v for k, v in body.items() if k not in
                      {"id", "kind", "investigation", "created", "updated"}}
            self.db.execute("""INSERT INTO research VALUES(?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET updated=excluded.updated,body=excluded.body""",
                (item_id, kind, investigation, now, now, json.dumps(values, ensure_ascii=False)))
            return self.get(item_id)

    def update(self, item_id, **fields):
        with self.transaction():
            old = self.get(item_id)
            return self.put(old["kind"], dict(old, **fields), old["investigation"], item_id)

    def list(self, kind=None, investigation=None, limit=100, offset=0):
        clauses, args = [], []
        for name, value in (("kind", kind), ("investigation", investigation)):
            if value is not None:
                clauses.append(name + "=?")
                args.append(value)
        sql = "SELECT * FROM research" + (" WHERE " + " AND ".join(clauses) if clauses else "")
        with self.lock:
            return [self._decode(r) for r in self.db.execute(
                sql + " ORDER BY updated DESC LIMIT ? OFFSET ?", (*args, min(1000, max(1, limit)), max(0, offset)))]

    def search(self, query, investigation=None, limit=30):
        import re
        words = re.findall(r"\w+", str(query), re.UNICODE)[:12]
        if not words:
            return []
        args = []
        if self.fts:
            sql = "SELECT r.* FROM research r JOIN research_fts f ON f.id=r.id WHERE research_fts MATCH ?"
            args.append(" OR ".join('"' + w + '"' for w in words))
        else:
            sql = "SELECT r.* FROM research r WHERE (" + " OR ".join("lower(body) LIKE ?" for _ in words) + ")"
            args.extend("%" + w.lower() + "%" for w in words)
        if investigation:
            sql += " AND r.investigation=?"
            args.append(investigation)
        sql += " ORDER BY " + ("bm25(research_fts), " if self.fts else "") + "r.updated DESC LIMIT ?"
        with self.lock:
            return [self._decode(r) for r in self.db.execute(sql, (*args, min(100, max(1, limit))))]

    def close(self):
        self.db.close()


_stores = {}
_store_lock = threading.Lock()


def store(ctx):
    path = str(Path(ctx.data_dir) / "research.db")
    with _store_lock:
        if path not in _stores:
            _stores[path] = ResearchStore(path)
        return _stores[path]
