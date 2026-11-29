"""Persistent, sequential background plans with explicit restart recovery."""
import json
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

# Only read operations are replayable. Interactive actions stay in the chat loop.
ALLOWED = {"web_search", "read_web_page", "list_directory", "knowledge_search", "usage_report"}


class TaskQueue:
    def __init__(self, data_dir):
        path = Path(data_dir) / "tasks.db"
        path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path
        with self.connect() as db:
            db.execute("CREATE TABLE IF NOT EXISTS tasks(id TEXT PRIMARY KEY, updated REAL, body TEXT)")

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        try:
            with db:
                yield db
        finally:
            db.close()

    def put(self, job):
        job['updated'] = time.time()
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO tasks VALUES(?,?,?)", (job['id'], job['updated'], json.dumps(job)))
        return job

    def get(self, key):
        with self.connect() as db:
            row = db.execute("SELECT body FROM tasks WHERE id=?", (key,)).fetchone()
        if row is None:
            raise ValueError("Unknown task id")
        return json.loads(row[0])

    def list(self):
        with self.connect() as db:
            return [json.loads(r[0]) for r in db.execute("SELECT body FROM tasks ORDER BY updated DESC LIMIT 200")]

    def submit(self, title, plan, origin, validate):
        if not isinstance(plan, list) or not 1 <= len(plan) <= 20:
            raise ValueError("A plan must contain 1–20 tool steps")
        for step in plan:
            if not isinstance(step, dict) or step.get('tool') not in ALLOWED or not isinstance(step.get('args'), dict):
                raise ValueError("Only supported read-only tools with explicit args can run in background")
            problem = validate(step['tool'], step['args'])
            if problem:
                raise ValueError(problem)
        return self.put({"id": uuid.uuid4().hex[:12], "title": str(title)[:200], "state": "queued", "origin": origin,
                         "notified": False, "steps": [dict(tool=s['tool'], args=s['args'], state='pending') for s in plan]})

    def recover(self):
        for job in self.list():
            if job['state'] == 'running':
                job['state'] = 'interrupted'
                self.put(job)

    def resume(self, key):
        job = self.get(key)
        if job['state'] not in {'interrupted', 'failed', 'cancelled'}:
            raise ValueError("Only interrupted, failed or cancelled tasks can resume")
        for step in job['steps']:
            if step['state'] != 'done':
                step['state'] = 'pending'
                step.pop('result', None)
        job.update(state='queued', notified=False)
        return self.put(job)
