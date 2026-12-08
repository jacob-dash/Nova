"""Let other AI agents on this PC hand Nova work: POST /mcp/tasks on her
local port only, Streamable HTTP, JSON-RPC.

Off unless config.json has "mcp_tasks": true. Every request needs
`Authorization: Bearer TOKEN`, where TOKEN is the one line in
%LOCALAPPDATA%\\waifu\\mcp-tasks.key (made on first start). This path is
refused through the tunnel even with the token: queuing a task starts a T3
agent with full access to a project, so it stays on this PC.

Tools: queue_task (one job, or a team plan), task_status, plan_usage.
A queued task skips Nova's approval prompt, because whoever holds the token is
already on this PC; keep the token as private as a password."""
import json
import time
from collections import deque

from fastapi.responses import JSONResponse, Response

from app import bot_teams as teams, plan_usage, task_inbox
from app.mcp_common import bearer_matches, read_token, rpc as _rpc
from app.lookups.common import HOME

PATH = "/mcp/tasks"
KEY_FILE = HOME / "mcp-tasks.key"
PER_HOUR = 20
_queued = deque()

TOOLS = [
    {"name": "queue_task",
     "description": "Queue coding work for Nova's T3 team scheduler. One job in the project folder by default; "
                    "pass plan_json for a team with dependencies. Nova runs the project's checks before calling a "
                    "job done. Returns the team id.",
     "inputSchema": {"type": "object", "properties": {
         "project": {"type": "string", "description": "T3 project name or folder"},
         "request": {"type": "string", "description": "The full task, with acceptance criteria"},
         "title": {"type": "string"},
         "mode": {"type": "string", "enum": ["shared", "read_only"], "description": "For a single job"},
         "start_at": {"type": "string", "description": "now (default), tonight, HH:MM or an ISO time"},
         "review": {"type": "boolean", "description": "Follow each writing job with an independent reviewer agent"},
         "plan_json": {"type": "string", "description": "Optional JSON array of jobs, as Nova's t3_team_start takes"}},
         "required": ["project", "request"]}},
    {"name": "task_status",
     "description": "List recent teams, or read one team's jobs, reports, checks and blockers.",
     "inputSchema": {"type": "object", "properties": {"team_id": {"type": "string"}}},
     "annotations": {"readOnlyHint": True}},
    {"name": "plan_usage",
     "description": "How much of the Claude subscription's 5-hour and weekly limits is used.",
     "inputSchema": {"type": "object", "properties": {}},
     "annotations": {"readOnlyHint": True}},
]


def enabled(cfg):
    return bool((cfg or {}).get("mcp_tasks"))


def token(create=False):
    return read_token(KEY_FILE, create)


def authorized(cfg, header):
    return enabled(cfg) and bearer_matches(header, token())


def _text(text, error=False):
    result = {"content": [{"type": "text", "text": text}]}
    if error:
        result["isError"] = True
    return result


def _room():
    now = time.monotonic()
    while _queued and now - _queued[0] > 3600:
        _queued.popleft()
    return len(_queued) < PER_HOUR


async def call(name, args, ctx):
    try:
        if name == "plan_usage":
            return _text(plan_usage.describe(await plan_usage.claude()))
        if name == "task_status":
            db = teams.Teams(ctx.data_dir)
            if args.get("team_id"):
                return _text(json.dumps(teams.describe(db.get(str(args["team_id"])))))
            return _text(json.dumps([dict(id=t["id"], title=t["title"], state=teams.state(t)) for t in db.list()[:30]]))
        if name == "queue_task":
            if not _room():
                return _text(f"More than {PER_HOUR} tasks queued in the last hour; wait.", error=True)
            spec = {k: args.get(k) for k in ("project", "request", "title", "mode", "start_at", "review") if args.get(k)}
            if args.get("plan_json"):
                if len(str(args["plan_json"])) > 60000:
                    raise ValueError("The plan is too large")
                spec["plan"] = json.loads(args["plan_json"])
            async with teams.LOCK:
                team = task_inbox.queue(teams.Teams(ctx.data_dir), ctx.cfg, spec, None)
            _queued.append(time.monotonic())
            print(f"[mcp-tasks] queued team {team['id']}: {team['title'][:80]}")
            return _text(json.dumps(teams.describe(team)) + "\nQueued; Nova's scheduler starts it when it is due.")
        return _text("Unknown tool.", error=True)
    except (ValueError, KeyError) as exc:
        return _text(f"{type(exc).__name__}: {exc}", error=True)


async def respond(body, ctx):
    if not isinstance(body, dict):
        return JSONResponse({"error": "one request at a time"}, status_code=400)
    method, request_id = body.get("method"), body.get("id")
    params = body.get("params") or {}
    if request_id is None:
        return Response(status_code=202)
    if method == "initialize":
        return JSONResponse(_rpc(request_id, {
            "protocolVersion": params.get("protocolVersion", "2025-06-18"),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "nova-tasks", "version": "1"},
            "instructions": "Queue coding work for Nova's T3 agents on this PC. Give the full request and acceptance "
                            "criteria; check progress with task_status.",
        }))
    if method == "tools/list":
        return JSONResponse(_rpc(request_id, {"tools": TOOLS}))
    if method == "ping":
        return JSONResponse(_rpc(request_id, {}))
    if method == "tools/call":
        result = await call(str(params.get("name")), params.get("arguments") or {}, ctx)
        return JSONResponse(_rpc(request_id, result))
    return JSONResponse(_rpc(request_id, error={"code": -32601, "message": f"Unknown method {method}"}))
