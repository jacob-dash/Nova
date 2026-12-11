"""Persistent, sequential background plans with explicit restart recovery."""
import time
import uuid
from pathlib import Path
from .db import DocStore

# Only read operations are replayable. Interactive actions stay in the chat loop.
ALLOWED = {"web_search", "read_web_page", "list_directory", "knowledge_search", "usage_report"}


class TaskQueue:
    """Kept in PostgreSQL (docs table, store "tasks"), read from RAM (app/db.py)."""

    def __init__(self, data_dir):
        self.store = DocStore(Path(data_dir), "tasks")
        self.db = self.store.db

    def stamp(self):
        return self.store.stamp()

    def put(self, job):
        job['updated'] = time.time()
        self.store.put(job['id'], job, job['updated'])
        return job

    def get(self, key):
        job = self.store.get(key)
        if job is None:
            raise ValueError("Unknown task id")
        return job

    def list(self):
        return [body for _, body in self.store.all(200)]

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
        """Jobs left running by the last Nova: once her records are loaded."""
        self.db.when_ready(self._recover)

    def _recover(self):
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
