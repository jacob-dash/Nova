"""Nova manages persistent teams of T3 Code jobs through the existing CLI."""
import asyncio
import json

from app import bot_teams as teams, t3, toolkit


@toolkit.tool(
    "t3_team_start",
    "Split an authorized request into a persistent team of T3 Code jobs with dependencies. "
    "Ready jobs run in parallel within limits. Separate worktrees need a final integration/test job.",
    {"title": ("string", "Team name"), "project": ("string", "Default existing T3 project name or path"),
     "request": ("string", "Full user request, including every constraint"),
     "plan_json": ("string", 'JSON array of jobs: {"id":"backend","message":"Exact assignment and acceptance criteria",'
                   '"mode":"worktree","base":"HEAD","depends_on":[],"project":"optional override"}. '
                   'mode: shared (project folder; serialized), read_only (instruction only), worktree (isolated Git branch). '
                   'Add a shared integration/test job depending on all worktree jobs; branches are never merged automatically.'),
     "max_parallel": ("integer", "1–4 jobs per team, default 3; also subject to global cap")},
    required=["title", "project", "request", "plan_json"], approval="ask",
    keywords=["team", "teams", "bots", "parallel", "t3", "jobs"],
    guide="For substantial coding requests that benefit from independent assignments, use t3_team_start. "
          "Keep simple work in t3_start. Choose a small team with clear ownership, acceptance criteria and dependencies. "
          "Use worktree for independent Git coding jobs, read_only for inspection, shared for sequential edits or final integration. "
          "Worktrees start at the specified Git ref and do not include uncommitted project changes; use shared when those changes are needed. "
          "Always add a final shared review/integration/test job depending on every worktree job before calling the overall request done. "
          "Include the full user request and stay within its scope. Tell the user the split briefly; then use t3_team_status to check progress. "
          "Failures block dependents, approvals remain for the user in T3, and ambiguous launches must be reconciled rather than duplicated.",
)
async def t3_team_start(args, ctx):
    raw = args["plan_json"]
    if len(raw) > 60000:
        raise ValueError("Team plan is too large")
    async with teams.LOCK:
        db = teams.Teams(ctx.data_dir)
        team = db.create(args["title"], args["project"], args["request"], json.loads(raw),
                         args.get("max_parallel", 3), ctx.origin)
    return json.dumps(teams.describe(team)) + "\nTeam queued; Nova's background scheduler starts eligible jobs."


@toolkit.tool("t3_team_status", "List teams or read a team's jobs, dependencies, thread ids, reports and blockers.",
    {"team_id": ("string", "Optional team id; omit to list recent teams")}, approval="safe",
    keywords=["team", "teams", "bots", "jobs"],
)
async def t3_team_status(args, ctx):
    db = teams.Teams(ctx.data_dir)
    if args.get("team_id"):
        return json.dumps(teams.describe(db.get(args["team_id"])))
    return json.dumps([dict(id=t["id"], title=t["title"], state=teams.state(t)) for t in db.list()[:30]])


@toolkit.tool("t3_team_manage", "Pause/resume queued team launches, retry a failed job, or attach a recovered T3 thread. "
    "Pause does not stop running T3 agents. Retry never repeats completed or uncertain launches.",
    {"team_id": ("string", "Team id"), "action": ("string", "pause, resume, retry, attach"),
     "job_id": ("string", "Required for retry/attach"), "thread_id": ("string", "Existing T3 thread id for attach")},
    required=["team_id", "action"], approval="ask", keywords=["team", "teams", "bots"],
)
async def t3_team_manage(args, ctx):
    async with teams.LOCK:
        db = teams.Teams(ctx.data_dir)
        team = db.get(args["team_id"])
        action = args["action"]
        if action in {"pause", "resume"}:
            team["paused"] = action == "pause"
        elif action in {"retry", "attach"}:
            job = next((j for j in team["jobs"] if j["id"] == args.get("job_id")), None)
            if job is None:
                raise ValueError("Unknown job id")
            if action == "retry":
                if job["state"] not in teams.FAILED:
                    raise ValueError("Only a confirmed failed/interrupted/cancelled job can be retried; attach uncertain launches")
                # A new worktree attempt must get a distinct branch; keep old branch and thread visible in history.
                job.setdefault("attempts", []).append(dict(thread_id=job["thread_id"], branch=job["branch"], summary=job["summary"]))
                if job["branch"]:
                    job["branch"] = f"nova/{team['id']}/{job['id']}-retry{len(job['attempts'])}"
                job.update(state="queued", thread_id=None, summary="", error="")
            else:
                if job["state"] != "uncertain":
                    raise ValueError("Attach is only for an uncertain launch")
                tid = str(args.get("thread_id") or "").strip()
                if not tid:
                    raise ValueError("thread_id is required")
                if any(j.get("thread_id") == tid for t in db.list() for j in t["jobs"]):
                    raise ValueError("That thread is already attached to a team job")
                await t3.thread_detail(tid, messages=0)
                job.update(thread_id=tid, state="running", error="")
        else:
            raise ValueError("Unknown team action")
        db.put(team)
        return json.dumps(teams.describe(team))


@toolkit.background
async def team_scheduler(ctx):
    db = teams.Teams(ctx.data_dir)
    while True:
        try:
            # Disabling the submission tool also prevents previously queued actions from launching.
            if "t3_team_start" in toolkit.registry:
                async with teams.LOCK:
                    await teams.tick(db, ctx.cfg)
            for team in db.list():
                if teams.state(team) == "completed" and not team["notified"] and team["origin"] is None:
                    if await ctx.say("(The T3 team has completed every planned job, including its final job. "
                                     "Tell the user briefly; these are agent reports, not independent proof of correctness. "
                                     "Do not start more work from this notification. Team data: " +
                                     json.dumps(teams.describe(team)) + ")", notice=f"Team finished: {team['title']}"):
                        async with teams.LOCK:
                            current = db.get(team["id"])
                            current["notified"] = True
                            db.put(current)
        except Exception as exc:
            print(f"[bot_teams] {type(exc).__name__}: {exc}")
        await asyncio.sleep(10)
