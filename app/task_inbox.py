"""Hand Nova work without talking to her: a drop folder, and the helper the
local tasks MCP server (app/mcp_tasks.py) uses too.

Off unless config.json has "task_inbox": true. Nova then watches
data/inbox. A file there becomes a team:

- name.txt or name.md: optional header lines, a blank line, then the request.
      project: Nova            (required: a T3 project name or folder)
      title: Fix the spelling  (optional)
      mode: shared             (shared, the default, or read_only)
      start: tonight           (optional: now, tonight, HH:MM or an ISO time)
      review: yes              (optional: an independent reviewer after each writing job)
- name.json: the same fields as Nova's t3_team_start tool
  ({"title", "project", "request", "plan": [...], "max_parallel", "start_at", "review"}),
  or {"project", "request", "mode", "start_at"} for a single job.

A file is taken once it has not changed for a few seconds. It is moved to
data/inbox/done (with the team id in its name) or data/inbox/failed (next to a
.error.txt that says why). Anything that can write to this folder can start
an agent with full access to the project, so it is off by default."""
import json
import re
import shutil
import time
from pathlib import Path

from app import bot_teams as teams

SETTLE = 3            # seconds a file must stay unchanged before it is read
MAX_BYTES = 80_000
KINDS = {".txt", ".md", ".json"}


def enabled(cfg):
    return bool(cfg.get("task_inbox"))


def folder(data_dir):
    return Path(data_dir) / "inbox"


def queue(db, cfg, spec, origin):
    """Make a team from a task spec (dict). Raises ValueError on a bad one."""
    if not isinstance(spec, dict):
        raise ValueError("A task must be an object")
    project = str(spec.get("project") or "").strip()
    request = str(spec.get("request") or "").strip()
    if not project or not request:
        raise ValueError("A task needs a project and a request")
    title = str(spec.get("title") or request.splitlines()[0])[:120]
    plan = spec.get("plan")
    if plan is None:
        mode = str(spec.get("mode") or "shared")
        if mode not in {"shared", "read_only"}:
            raise ValueError("A single-job task's mode must be shared or read_only")
        plan = [dict(id="task", mode=mode, message=request)]
    limit = spec.get("max_parallel", 3 if len(plan) > 1 else 1)
    review = spec.get("review") is True or str(spec.get("review") or "").strip().lower() in {"yes", "true", "on"}
    return db.create(title, project, request, plan, limit, origin, review=review,
                     start_after=teams.start_time(spec.get("start_at") or spec.get("start") or "", cfg))


def parse_text(text):
    """Header lines (key: value) up to the first blank line, then the request."""
    spec, lines = {}, text.replace("\r\n", "\n").split("\n")
    for index, line in enumerate(lines):
        found = re.fullmatch(r"\s*(project|title|mode|start|start_at|review)\s*:\s*(.*?)\s*", line, re.I)
        if found:
            spec[found.group(1).lower()] = found.group(2)
            continue
        rest = lines[index + 1:] if not line.strip() else lines[index:]
        spec["request"] = "\n".join(rest).strip()
        return spec
    spec["request"] = ""
    return spec


def _move(path, where, suffix=""):
    target = path.parent / where
    target.mkdir(exist_ok=True)
    name = f"{path.stem}{suffix}{path.suffix}"
    destination = target / name
    if destination.exists():
        destination = target / f"{path.stem}{suffix}-{int(time.time())}{path.suffix}"
    shutil.move(str(path), destination)
    return destination


def take(db, cfg, data_dir, now=None):
    """Turn settled files in the inbox into teams. Caller holds teams.LOCK.
    Returns [(file name, team or None, error)]."""
    box = folder(data_dir)
    box.mkdir(parents=True, exist_ok=True)
    now = now or time.time()
    results = []
    for path in sorted(box.iterdir()):
        if not path.is_file() or path.suffix.lower() not in KINDS or path.name.startswith("."):
            continue
        try:
            if now - path.stat().st_mtime < SETTLE:
                continue
            if path.stat().st_size > MAX_BYTES:
                raise ValueError(f"The file is over {MAX_BYTES // 1000} KB")
            text = path.read_text(encoding="utf-8-sig")
            spec = json.loads(text) if path.suffix.lower() == ".json" else parse_text(text)
            team = queue(db, cfg, spec, None)
            _move(path, "done", f"-{team['id']}")
            results.append((path.name, team, ""))
        except Exception as exc:
            error = f"{type(exc).__name__}: {str(exc)[:400]}"
            try:
                moved = _move(path, "failed")
                moved.with_name(moved.stem + ".error.txt").write_text(error + "\n", encoding="utf-8")
            except OSError as move_error:   # locked: tried again at the next look, the rest still run
                error += f" (could not move it aside: {move_error})"
            results.append((path.name, None, error))
    return results
