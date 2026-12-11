"""Durable research workspace, deliberately separate from companion memory.

Kept in PostgreSQL (docs table, store "research"; each body carries kind, investigation and
created), read from RAM (app/db.py). Search scores items by how many of the words they contain."""
import json
import re
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from .db import DocStore

FIXED = {"id", "kind", "investigation", "created", "updated"}


class ResearchStore:
    def __init__(self, path):
        """path: the data folder (or, as before, a research.db path inside it)."""
        folder = Path(path)
        if folder.suffix == ".db":
            folder = folder.parent
        self.docs = DocStore(folder, "research")
        self.lock = threading.RLock()
        self.fts = False

    @staticmethod
    def _decode(ident, updated, body):
        if body is None:
            raise ValueError("No research item with that id.")
        values = {k: v for k, v in body.items() if k not in FIXED}
        return dict(values, id=ident, kind=body.get("kind", ""), investigation=body.get("investigation", ""),
                    created=body.get("created", updated), updated=updated)

    def get(self, item_id, kind=None):
        with self.lock:
            with self.docs.db.lock:
                row = self.docs.db.docs[self.docs.name].get(item_id)
            if row is None:
                raise ValueError("No research item with that id.")
            item = self._decode(item_id, row[0], json.loads(row[1]))
        if kind and item["kind"] != kind:
            raise ValueError(f"Expected a {kind} id.")
        return item

    @contextmanager
    def transaction(self):
        """Grouped changes happen under one lock (RAM first, then queued in order)."""
        with self.lock:
            yield

    def put(self, kind, body, investigation="", item_id=None):
        with self.transaction():
            now = time.time()
            if investigation:
                self.get(investigation, "investigation")
            item_id = item_id or uuid.uuid4().hex[:16]
            try:
                created = self.get(item_id)["created"]
            except ValueError:
                created = now
            values = {k: v for k, v in body.items() if k not in FIXED}
            # As before: an existing item keeps its kind and investigation; only the body changes.
            try:
                old = self.get(item_id)
                kind, investigation = old["kind"], old["investigation"]
            except ValueError:
                pass
            self.docs.put(item_id, dict(values, kind=kind, investigation=investigation, created=created), now)
            return self.get(item_id)

    def update(self, item_id, **fields):
        with self.transaction():
            old = self.get(item_id)
            return self.put(old["kind"], dict(old, **fields), old["investigation"], item_id)

    def _all(self):
        with self.docs.db.lock:
            rows = list(self.docs.db.docs[self.docs.name].items())
        items = [self._decode(i, u, json.loads(t)) for i, (u, t) in rows]
        items.sort(key=lambda r: r["updated"], reverse=True)
        return items

    def list(self, kind=None, investigation=None, limit=100, offset=0):
        items = [r for r in self._all() if (kind is None or r["kind"] == kind)
                 and (investigation is None or r["investigation"] == investigation)]
        offset, limit = max(0, offset), min(1000, max(1, limit))
        return items[offset:offset + limit]

    def search(self, query, investigation=None, limit=30):
        words = [w.lower() for w in re.findall(r"\w+", str(query), re.UNICODE)[:12]]
        if not words:
            return []
        scored = []
        for item in self._all():
            if investigation and item["investigation"] != investigation:
                continue
            text = json.dumps({k: v for k, v in item.items() if k not in FIXED}, ensure_ascii=False).lower()
            hits = sum(w in text for w in words)
            if hits:
                scored.append((hits, item["updated"], item))
        scored.sort(key=lambda r: (r[0], r[1]), reverse=True)
        return [item for _, _, item in scored[:min(100, max(1, limit))]]

    def close(self):
        pass


_stores = {}
_store_lock = threading.Lock()


def store(ctx):
    path = str(Path(ctx.data_dir) / "research.db")   # the key the tests use
    with _store_lock:
        if path not in _stores:
            _stores[path] = ResearchStore(path)
        return _stores[path]
