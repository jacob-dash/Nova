"""Scheduled jobs: turns she runs by herself at set times (app/schedules.py; run by server.py)."""
import json
import time

from app import toolkit
from app.schedules import Schedules, describe


def jobs(ctx):
    return Schedules(ctx.data_dir)


def _asks(name):
    from app.tools import approval_level
    return approval_level(name) != "safe"


def _tools(args):
    raw = args.get("tools") or ""
    return [t.strip() for t in (raw.split(",") if isinstance(raw, str) else raw) if str(t).strip()]


def _risk(args, ctx):
    action = str(args.get("action") or "").strip().lower()
    if action != "add":
        return None
    asking = [t for t in _tools(args) if _asks(t)]
    if asking:
        return (f"run by itself on a schedule ({args.get('when')}) and use these without asking each time: "
                + ", ".join(asking))
    return None


def _when(stamp):
    return time.strftime("%a %Y-%m-%d %H:%M", time.localtime(stamp)) if stamp else "not scheduled"


def _line(job):
    last = job.get("last")
    ran = f"; last run {_when(last['at'])} {'ok' if last['ok'] else 'FAILED'}" if last else ""
    return (f"{job['id']} \"{job['title']}\": {describe(job['when'])}, {job['state']}, next {_when(job.get('next'))}"
            f"{ran}; delivers {job['deliver']}" + (f"; may use {', '.join(job['tools'])}" if job["tools"] else ""))


@toolkit.tool(
    "schedule",
    "Jobs you run by yourself on a schedule: at the set time you are given the job's prompt, do it "
    "with your tools and report. Actions: add, list, show (last results), pause, resume, cancel, run "
    "(once, now).",
    {"action": ("string", "add, list, show, pause, resume, cancel or run"),
     "job": ("string", "For show, pause, resume, cancel, run: the job's id or exact title"),
     "title": ("string", "For add: a short name"),
     "prompt": ("string", "For add: what to do each time, written as a full instruction to yourself"),
     "when": ("string", "For add: five-field cron in local time ('0 9 * * 1-5'), 'every 30m', 'every 2h', or 'once YYYY-MM-DD HH:MM'"),
     "tools": ("string", "For add, optional: comma-separated tools the job may use that normally ask first (e.g. run_powershell). Tools that never ask are always allowed"),
     "deliver": ("string", "For add, optional: auto (say it when the user is at the PC, else Discord DM), discord (always DM) or quiet (only keep the result)")},
    required=["action"], approval="ask", risk=_risk,
    keywords=["schedule", "scheduled", "cron", "every", "weekday", "weekdays", "daily", "nightly", "hourly", "weekly",
              "regularly", "yourself", "unattended", "recurring"],
    guide="When the user wants something done regularly or at a later time by yourself (check, look up, "
    "summarise, report), not just to be told a sentence, add a job with schedule: write the prompt as a "
    "complete instruction, because you will read it with no memory of this conversation's details. Use "
    "set_reminder for a plain reminder. A job runs with nobody to press Allow, so list under tools only "
    "what it truly needs, and tell the user when and how it will report.",
)
def schedule(args, ctx):
    from app.tools import TOOL_NAMES
    db, action = jobs(ctx), str(args.get("action") or "").strip().lower()
    if action == "add":
        job = db.add(args.get("title"), args.get("prompt"), args.get("when"), _tools(args),
                     str(args.get("deliver") or "auto").strip().lower(), TOOL_NAMES)
        return "Scheduled. " + _line(job)
    if action == "list":
        return "\n".join(_line(j) for j in db.list() if j["state"] != "done") or "No scheduled jobs."
    job = db.get(args.get("job"))
    if action == "show":
        runs = [dict(at=_when(r["at"]), ok=r["ok"], said=r["text"][:900]) for r in (job.get("history") or [])[:4]]
        return json.dumps(dict(job=_line(job), prompt=job["prompt"], runs=runs), ensure_ascii=False)
    if action == "pause":
        return "Paused. " + _line(db.set_state(job["id"], "paused"))
    if action == "resume":
        return "Resumed. " + _line(db.set_state(job["id"], "on"))
    if action == "cancel":
        db.delete(job["id"])
        return f"Cancelled \"{job['title']}\"."
    if action == "run":
        db.run_now(job["id"])
        return f"\"{job['title']}\" will run as soon as this reply is finished."
    raise ValueError("action must be add, list, show, pause, resume, cancel or run")


def missed_text(missed):
    """One message for the daily and weekly jobs whose time passed while she was off, or None. The
    "every 2h" kind runs again soon enough, and "quiet" jobs asked for no messages."""
    named = [f"{j['title']} (due {_when(j['missed'])})" for j in missed or ()
             if j["deliver"] != "quiet" and not str(j["when"]).lower().startswith("every")]
    if not named:
        return None
    more = f" and {len(named) - 10} more" if len(named) > 10 else ""
    return "**Missed while I was off:** " + ", ".join(named[:10]) + more + ". Ask me to run it now if you still want it."


@toolkit.background
async def runner(ctx):
    """Start each job when it comes due and she is free (server.run_job does the turn)."""
    import asyncio
    db = jobs(ctx)

    def at_start():
        for job in db.release_stale():   # under way when she stopped: told once, not run again
            print(time.strftime("%H:%M:%S"), f"[schedule] '{job['title']}' was interrupted by a restart", flush=True)
            try:
                from app import discord_outbox
                later = f" It runs next {_when(job['next'])}." if job.get("next") else ""
                discord_outbox.post(f"**{job['title']}** was interrupted by a restart and was not run again, "
                                    f"since it may already have acted.{later}", kind="schedule")
            except Exception as error:
                print(f"[schedule] could not report the interrupted run: {type(error).__name__}", flush=True)
        text = missed_text(db.skip_missed())
        if text:
            from app import discord_outbox
            discord_outbox.post(text, kind="schedule")

    db.store.db.when_ready(at_start)
    while True:
        await asyncio.sleep(20)
        run = getattr(ctx, "run_job", None)
        free = getattr(ctx, "can_run_job", None)
        if run is None or not db.store.db.ready:
            continue
        try:
            due = db.due()
        except Exception as error:   # one bad job or look must not end the clock for all of them
            print(f"[schedule] look failed: {type(error).__name__}: {error}", flush=True)
            continue
        for job in due:
            if free is not None and not free():
                break   # she is talking or working: look again shortly
            claimed = db.claim(job["id"])   # next time set before the turn: a restart mid-run never repeats it
            if claimed is None:
                continue
            try:
                if not await run(claimed):
                    db.release(job["id"])
                    break
            except Exception as error:   # recorded, so a broken job cannot come due every 20 s for ever
                print(time.strftime("%H:%M:%S"), f"[schedule] '{job['title']}' failed: {type(error).__name__}: {error}", flush=True)
                db.finished(job["id"], False, f"It could not run: {type(error).__name__}: {error}")
                if db.tell_failure(job["id"]):
                    from app import discord_outbox
                    discord_outbox.post(f"**{job['title']}** did not finish: it could not run "
                                        f"({type(error).__name__}).", kind="schedule")
