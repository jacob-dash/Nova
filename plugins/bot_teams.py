"""Nova manages persistent teams of T3 Code jobs through the existing CLI."""
import asyncio
import json

from app import bot_teams as teams, issue_worker, plan_usage, t3, task_inbox, toolkit, workspec


def _agent_risk(args, ctx):
    """A team starts coding agents with full access to this PC, so it is
    always checked with the owner, whatever auto-approve says."""
    where = " ".join(str(args.get("project") or "").split())[:80]
    return f"start a team of coding agents with full access to this PC{' in ' + where if where else ''}"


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
     "max_parallel": ("integer", "1–4 jobs per team, default 3; also subject to global cap"),
     "start_at": ("string", 'When to start: "now" (default), "tonight" (off-hours), HH:MM or an ISO date and time'),
     "review": ("boolean", "true to follow every writing job with an independent read-only reviewer agent "
                           "(does it meet the assignment, then is it built well). A job sent back fixes the "
                           'findings (up to bot_team_review_rounds rounds). Runs on a second model when one is '
                           'switched on in T3. One more agent per job; a job in plan_json can opt out with "review":false'),
     "spec_json": ("string", 'The spec, written before any job: {"goal","rules":[...],"risk","must_not_break",'
                   '"asks":[{"id":"a1","text","check":"how it is checked","proof":"test|ui|review|manual"}],'
                   '"out_of_scope":[...],"assumptions":[...]}. Omit to have one drafted from the request; '
                   '"none" only for a trivial job')},
    required=["title", "project", "request", "plan_json"], approval="ask", risk=_agent_risk,
    keywords=["team", "teams", "bots", "parallel", "t3", "jobs"],
    guide="For substantial coding requests that benefit from independent assignments, use t3_team_start. "
          "Keep simple work in t3_start. Choose a small team with clear ownership, acceptance criteria and dependencies. "
          "Use worktree for independent Git coding jobs, read_only for inspection, shared for sequential edits or final integration. "
          "Worktrees start at the specified Git ref and do not include uncommitted project changes; use shared when those changes are needed. "
          "Always add a final shared review/integration/test job depending on every worktree job before calling the overall request done. "
          "Include the full user request and stay within its scope. Tell the user the split briefly; then use t3_team_status to check progress. "
          "Failures block dependents, approvals remain for the user in T3, and ambiguous launches must be reconciled rather than duplicated. "
          "When the user wants it done overnight or later, pass start_at (\"tonight\" or a time). "
          "Nova runs the project's configured checks on each finished job before marking it completed. "
          "Pass review=true when the change is large or risky (auth, money, data, many files) or the user asks for "
          "a review or for it to be done carefully; leave it off for small jobs, since each review is another agent. "
          "A job whose review still fails after one fix round stops with state failed_review: tell the user what "
          "the reviewer found and let them choose accept or retry. "
          "Spec first: pass spec_json (from work_spec, or written yourself) so every agent gets the goal, the rules, "
          "the riskiest part and how each ask is checked; when the team is done, run team_finish before saying it works.",
)
async def t3_team_start(args, ctx):
    raw = args["plan_json"]
    if len(raw) > 60000:
        raise ValueError("Team plan is too large")
    spec_text = str(args.get("spec_json") or "").strip()
    drafted = False
    if spec_text.lower() == "none":
        spec = None
    elif spec_text:
        spec = workspec.validate(spec_text)
    else:
        try:
            spec = await workspec.draft(ctx.cfg, args["request"], args["project"])
            drafted = True
        except Exception as exc:
            raise ValueError(f"No spec was given and none could be drafted ({str(exc)[:200]}). Write spec_json "
                             'yourself (or call work_spec), or pass "none" for a trivial job.') from None
    async with teams.LOCK:
        db = teams.Teams(ctx.data_dir)
        team = db.create(args["title"], args["project"], args["request"], json.loads(raw),
                         args.get("max_parallel", 3), ctx.origin,
                         start_after=teams.start_time(args.get("start_at", ""), ctx.cfg),
                         review=args.get("review") is True, spec=spec)
    if drafted:
        teams._file(ctx.data_dir, team, lambda ev: ev.decide("the spec was drafted by the chat model from the request",
                                                            "no spec_json was given", by="nova"))
    when = f" It starts at {teams.describe(team)['starts_at']}." if team["start_after"] else ""
    return json.dumps(teams.describe(team)) + f"\nTeam queued; Nova's background scheduler starts eligible jobs.{when}"


@toolkit.tool("t3_team_status", "List teams or read a team's jobs, dependencies, thread ids, reports and blockers.",
    {"team_id": ("string", "Optional team id; omit to list recent teams")}, approval="safe",
    keywords=["team", "teams", "bots", "jobs"],
)
async def t3_team_status(args, ctx):
    db = teams.Teams(ctx.data_dir)
    if args.get("team_id"):
        return json.dumps(teams.describe(db.get(args["team_id"])))
    return json.dumps([dict(id=t["id"], title=t["title"], state=teams.state(t)) for t in db.list()[:30]])


@toolkit.tool("t3_team_manage", "Pause/resume queued team launches, start a scheduled team now, retry a failed job, "
    "accept a job whose review failed, or attach a recovered T3 thread. Pause does not stop running T3 agents. "
    "Retry never repeats completed or uncertain launches.",
    {"team_id": ("string", "Team id"), "action": ("string", "pause, resume, start_now, retry, accept, attach"),
     "job_id": ("string", "Required for retry/accept/attach. For accept: the review job (review-NAME) in state "
                          "failed_review, when the user says to go on despite its findings"),
     "thread_id": ("string", "Existing T3 thread id for attach")},
    required=["team_id", "action"], approval="ask", keywords=["team", "teams", "bots"],
)
async def t3_team_manage(args, ctx):
    async with teams.LOCK:
        db = teams.Teams(ctx.data_dir)
        team = db.get(args["team_id"])
        action = args["action"]
        if action in {"pause", "resume"}:
            team["paused"] = action == "pause"
        elif action == "start_now":
            team["start_after"] = 0.0
        elif action in {"retry", "accept", "attach"}:
            job = next((j for j in team["jobs"] if j["id"] == args.get("job_id")), None)
            if job is None:
                raise ValueError("Unknown job id")
            if action == "accept":
                if job["state"] != "failed_review":
                    raise ValueError("Accept is only for a review job in state failed_review")
                job.update(state="completed", verdict="accepted by the user despite the findings", error="")
            elif action == "retry":
                if job["state"] not in teams.FAILED:
                    raise ValueError("Only a confirmed failed/interrupted/cancelled job can be retried; attach uncertain launches")
                # A new worktree attempt must get a distinct branch; keep old branch and thread visible in history.
                teams.requeue(team, job)
                job.pop("verdict_asks", None)
                if team.get("issue"):
                    team["issue"].update(reported=False, error="")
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
        if action in {"retry", "accept", "attach"}:
            teams._file(ctx.data_dir, team, lambda ev: ev.decide(
                f"{action} {args.get('job_id')}" + (f" (thread {args.get('thread_id')})" if action == "attach" else ""),
                "asked by the owner through t3_team_manage", by="owner"))
        return json.dumps(teams.describe(team))


@toolkit.tool("plan_usage", "How much of the Claude subscription's 5-hour and weekly limits is used, and when they reset.",
    {}, approval="safe", keywords=["quota", "plan", "usage", "limit", "limits", "rate limit", "subscription", "claude"],
    guide="When the user asks how much Claude usage, quota or subscription they have left, how much of their limits "
          "(5-hour, weekly, rate limit) is used or left, or when a limit resets, call plan_usage and answer from its "
          "result with the percent left and the reset time; never guess or answer from memory. The result has the "
          "5-hour limit, the weekly limit for all models and any weekly limit for one model (such as weekly Fable); "
          "give each one it lists, and if it says a limit is not listed, say that. That is plan_usage, "
          "not usage_report, which is only for tokens used and what they cost.",
)
async def plan_usage_tool(args, ctx):
    return plan_usage.describe(await plan_usage.claude(fresh=True))


async def _intake(db, ctx):
    """Work handed over without a chat: labelled GitHub issues and the drop folder."""
    news = []
    async with teams.LOCK:
        news += await issue_worker.step(db, ctx.cfg)
        if task_inbox.enabled(ctx.cfg):
            for name, team, error in task_inbox.take(db, ctx.cfg, ctx.data_dir):
                news.append(f"Queued {name} from the inbox as team {team['id']}" if team
                            else f"Could not queue {name} from the inbox: {error}")
    for line in news:
        print(f"[bot_teams] {line}")
        await ctx.say(f"(Background work news, from Nova's own scheduler, not from the user: {line}. "
                      "Tell the user in one short line.)", notice=line[:120])


@toolkit.background
async def team_scheduler(ctx):
    db = teams.Teams(ctx.data_dir)
    while True:
        try:
            # Disabling the submission tool also prevents previously queued actions from launching.
            if "t3_team_start" in toolkit.registry:
                await _intake(db, ctx)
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
