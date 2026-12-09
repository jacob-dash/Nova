"""Background read-only tasks that survive foreground conversation changes."""
import asyncio
import json
import os
import time

from app import toolkit
from app.task_queue import ALLOWED, TaskQueue

_running = {}


def queue(ctx):
    return TaskQueue(ctx.data_dir)


def task_risk(args, ctx):
    if args.get('action') in {'submit', 'resume'}:
        return "run the displayed read-only task plan in the background, including access to its specified sources"


@toolkit.tool("background_task", "Submit, list, show, cancel or resume persistent background tasks. Plans contain exact read-only tool calls; completed steps are retained. Interrupted work requires resume. Results are saved and local tasks notify the page.",
    {"action": ("string", "submit, list, show, cancel, resume"), "task_id": ("string", "Id for show/cancel/resume"),
     "title": ("string", "Short task title"), "step": ("integer", "For show: zero-based step to read; omit for summary"),
     "offset": ("integer", "For show with step: result character offset"),
     "plan_json": ("string", 'JSON array of {"tool":"web_search","args":{"query":"..."}}. Allowed: web_search, read_web_page, list_directory, knowledge_search, usage_report.')},
    required=["action"], approval="ask", risk=task_risk, keywords=["background", "task"],
    guide="Use background_task for explicit read-only plans that should continue while chatting. Submit exact tool calls, never shell commands or browser/desktop actions. Show saved results when asked; resume interrupted work only when requested.")
async def background_task(args, ctx):
    from app.tools import validate_args
    db, action = queue(ctx), args['action']
    if action == 'submit':
        if len(args.get('plan_json', '')) > 30000:
            raise ValueError("Plan is too large")
        job = db.submit(args.get('title', 'Background task'), json.loads(args['plan_json']), ctx.origin, validate_args)
    elif action == 'list':
        return json.dumps([{k: j[k] for k in ('id', 'title', 'state', 'updated')} for j in db.list()][:50])
    elif action == 'show':
        job = db.get(args['task_id'])
        if 'step' in args:
            index = int(args['step'])
            if not 0 <= index < len(job['steps']):
                raise ValueError('Invalid step index')
            step = job['steps'][index]
            offset = max(0, int(args.get('offset', 0)))
            text = step.get('result', '')
            return json.dumps(dict(state=step['state'], tool=step['tool'], result=text[offset:offset+2500],
                                   next_offset=offset+2500 if len(text) > offset+2500 else None))
        return json.dumps(dict(id=job['id'], title=job['title'], state=job['state'], error=job.get('error'),
                               steps=[dict(index=i, tool=s['tool'], state=s['state']) for i, s in enumerate(job['steps'])]))
    elif action == 'resume':
        job = db.resume(args['task_id'])
    elif action == 'cancel':
        job = db.get(args['task_id'])
        if job['state'] in {'done', 'failed', 'cancelled'}:
            return json.dumps(job)
        job['state'] = 'cancelled'
        db.put(job)
        if job['id'] in _running:
            _running[job['id']].cancel()
    else:
        raise ValueError("Unknown task action")
    return json.dumps({k: job[k] for k in ('id', 'title', 'state')}, ensure_ascii=False)


async def execute(ctx, db, job):
    from app.tools import run_tool, validate_args, TOOL_NAMES
    job['state'] = 'running'
    db.put(job)
    try:
        for step in job['steps']:
            if step['state'] == 'done':
                continue
            name, args = step['tool'], step['args']
            if name not in ALLOWED or name not in TOOL_NAMES or validate_args(name, args):
                raise ValueError("Step is unavailable or invalid; edit configuration before resuming")
            # Re-check plugin tripwires at execution time; background work cannot dismiss them.
            if toolkit.risk(name, args):
                raise ValueError("Step now requires interactive approval; run it in chat")
            step['state'] = 'running'
            db.put(job)
            try:
                result = await asyncio.wait_for(run_tool(name, args, ctx.memory, ctx.cfg), 180)
                if result.startswith(('Error:', 'Missing argument:', 'Unknown tool', 'The command timed out')):
                    raise ValueError(result)
                step.update(state='done', result=result[:12000])
            except Exception as exc:
                step.update(state='failed', result=f"{type(exc).__name__}: {str(exc)[:1000]}")
                raise
            db.put(job)
        job['state'] = 'done'
    except asyncio.CancelledError:
        job['state'] = 'cancelled' if db.get(job['id'])['state'] == 'cancelled' else 'interrupted'
        raise
    except Exception as exc:
        job.update(state='failed', error=f"{type(exc).__name__}: {str(exc)[:1000]}")
    finally:
        db.put(job)


def _stamp(path):
    """What changes whenever the database file is written: its size and time (and its WAL's)."""
    out = []
    for p in (path, path.with_name(path.name + '-wal')):
        try:
            st = os.stat(p)
            out += [st.st_mtime_ns, st.st_size]
        except OSError:
            out += [None, None]
    return tuple(out)


FULL_LOOK_SECONDS = 60   # a full read now and then, whatever the file says


@toolkit.background
async def task_worker(ctx):
    db = queue(ctx)
    db.recover()
    # Every 2 s this used to open tasks.db and read up to 200 jobs on her main loop, nearly always to
    # find nothing. Now it reads only when the file has changed, when something it found still needs
    # doing (a page that was not open to be told), or once a minute.
    seen, owed, looked = None, True, 0.0
    try:
        while True:
            stamp = _stamp(db.path)
            if not owed and stamp == seen and time.monotonic() - looked < FULL_LOOK_SECONDS:
                await asyncio.sleep(2)
                continue
            seen, looked = stamp, time.monotonic()
            jobs = db.list()
            owed = False
            for job in jobs:
                if job['state'] in {'done', 'failed', 'interrupted'} and not job['notified'] and job['origin'] is None:
                    if await ctx.tell_page(type='background_task_done', task_id=job['id'], state=job['state'], title=job['title']):
                        job['notified'] = True
                        db.put(job)
                    else:
                        owed = True   # try again next round, as before
            waiting = [j for j in jobs if j['state'] == 'queued']
            if not waiting:
                await asyncio.sleep(2)
                continue
            owed = True   # after a job, look again at once
            job = min(waiting, key=lambda j: j['updated'])
            task = asyncio.create_task(execute(ctx, db, job))
            _running[job['id']] = task
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                    raise
            finally:
                _running.pop(job['id'], None)
    finally:
        for task in _running.values():
            task.cancel()
