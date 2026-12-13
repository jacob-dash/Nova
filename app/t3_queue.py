"""T3 Code jobs that wait their turn: "once the current NewsMap changes are done, send this".

t3_start with `after` does not start the thread. The job is kept here and started by itself when
what it waits for has finished:

    after="project"       the threads at work in that project when the job was queued, and any
                          job queued for that project before this one (so queued jobs run in order)
    after="<thread id>"   that one thread

Nothing waits when nothing is at work: the thread then starts at once, as without `after`.
The message, project and model are the ones the owner's turn approved; nothing is added later.
A bad model name is refused when the job is queued, not hours later.

Each look costs nothing while the pin watcher's thread table is live (app/t3_feed.py); only
without it is the `t3` tool asked, once per waited thread. A job that has not started after
GIVE_UP is dropped and the owner is told. Kept in her database (store "t3_queue"), so a restart
loses nothing. t3_projects (no project) lists what waits; t3_stop with the queue id (q3) cancels.
"""
import asyncio
import json
import re
import time

from .db import DocStore

BUSY = {"running", "preparing", "queued", "waiting", "starting"}
FAILED = {"failed", "rolled_back", "cancelled", "interrupted"}
LOOK_EVERY = 30          # seconds between looks while anything waits
QUIET_DONE = 180         # a thread this queue started that never showed as busy counts as done after this
UNKNOWN_LOOKS = 10       # a waited thread T3 Code no longer knows (archived, deleted) is let go after this many looks
GIVE_UP = 24 * 3600
MAX_WAITING = 20
KEEP_DONE = 7 * 86400
PROJECT_WORDS = {"project", "the project", "this project", "current", "running", "all"}
ID = re.compile(r"q\d{1,6}")


class Queue:
    def __init__(self, data_dir, hooks, clock=time.time):
        """hooks: busy_threads(project) -> ids at work there now; status(thread id) -> str or None;
        check_model(model) raises when no such model; start(project, message, model) -> (thread id,
        what to say); announce(text)."""
        self.store = DocStore(data_dir, "t3_queue")
        self.hooks = hooks
        self.clock = clock
        self.lock = asyncio.Lock()

    # ---- reading ----
    def items(self, state=None):
        found = [body for _, body in self.store.all()]
        found.sort(key=lambda i: i.get("made", 0))
        return [i for i in found if state is None or i.get("state") == state]

    def waiting(self):
        return self.items("waiting")

    def listing(self) -> str:
        rows = self.waiting()
        if not rows:
            return ""
        lines = ["Queued jobs, not started yet (cancel one with t3_stop and its id):"]
        for item in rows:
            on = len(item.get("threads") or []) + len(item.get("items") or [])
            lines.append(f"{item['id']}  {item['project']}: {_title(item['message'])}  (waits on {on} job{'s' if on != 1 else ''})")
        return "\n".join(lines)

    # ---- changing ----
    async def add(self, project, message, model="", after="") -> str:
        project, message, model = str(project).strip(), str(message), str(model or "").strip()
        after = str(after or "").strip()
        if model:
            self.hooks["check_model"](model)
        async with self.lock:
            now = self.clock()
            if after.lower() in PROJECT_WORDS:
                threads = [dict(id=t) for t in await self.hooks["busy_threads"](project)]
                earlier = [i["id"] for i in self.waiting() if i["project"].casefold() == project.casefold()]
            else:
                status = await self.hooks["status"](after)
                if status is None:
                    return (f"Error: T3 Code has no thread '{after[:60]}' to wait for. Use after='project' for the work "
                            "running in that project, or a thread id from t3_projects with the project. Nothing was queued.")
                threads, earlier = ([dict(id=after)] if status in BUSY else []), []
            if not threads and not earlier:
                _, said = await self.hooks["start"](project, message, model)
                return "Nothing was running to wait for. " + said
            if len(self.waiting()) >= MAX_WAITING:
                return f"Error: {MAX_WAITING} jobs are queued already. Nothing was queued; cancel one first or start this without after."
            ident = "q" + str(1 + max([int(i["id"][1:]) for i in self.items() if ID.fullmatch(str(i.get("id")))] or [0]))
            self.store.put(ident, dict(id=ident, project=project, message=message, model=model, state="waiting", made=now,
                                       threads=threads, items=earlier))
        parts = []
        if threads:
            parts.append(f"{len(threads)} thread{'s' if len(threads) != 1 else ''} at work in {project}")
        if earlier:
            parts.append(f"{len(earlier)} job{'s' if len(earlier) != 1 else ''} queued before it")
        return (f"Queued as {ident}, not started yet: it starts by itself when {' and '.join(parts)} "
                f"{'has' if len(threads) + len(earlier) == 1 else 'have'} finished, and the user is told then. "
                f"To cancel it, call t3_stop with thread {ident}.")

    def cancel(self, ident) -> str:
        item = self.store.get(str(ident).strip().lower())
        if not item:
            return f"No queued job {ident}."
        if item["state"] != "waiting":
            return f"Queued job {item['id']} is not waiting any more ({item['state']})."
        self.store.put(item["id"], dict(item, state="cancelled", ended=self.clock()))
        return f"Cancelled queued job {item['id']} for {item['project']}; nothing was started."

    async def tick(self):
        """One look at everything that waits. Starts what is due."""
        async with self.lock:
            now = self.clock()
            for _, old in self.store.all():
                if old.get("state") != "waiting" and now - old.get("ended", old.get("made", now)) > KEEP_DONE:
                    self.store.delete(old["id"])
            for item in self.waiting():
                try:
                    await self._look(item, now)
                except Exception as e:      # one job's trouble never stops the others
                    print(time.strftime("%H:%M:%S"), f"[t3 queue] {item['id']}: {type(e).__name__}: {e}", flush=True)

    async def _look(self, item, now):
        if now - item["made"] > GIVE_UP:
            self.store.put(item["id"], dict(item, state="expired", ended=now))
            await self.hooks["announce"](
                f"The job queued for {item['project']} ({_title(item['message'])}) was not started: what it waited for "
                f"was still at work after {GIVE_UP // 3600} hours. Ask again if it should start anyway.")
            return
        # Jobs queued before it: once one has started, its thread is what is waited for; one that ended is let go.
        still = []
        for ident in item.get("items") or []:
            other = self.store.get(ident)
            if other and other["state"] == "waiting":
                still.append(ident)
            elif other and other["state"] == "started" and other.get("thread"):
                item["threads"].append(dict(id=other["thread"], fresh=True, since=other.get("ended", now)))
        item["items"] = still
        left, trouble = [], item.get("trouble") or []
        for thread in item["threads"]:
            status = await self.hooks["status"](thread["id"])
            if status in BUSY:
                left.append(dict(thread, busy=True, unknown=0))
            elif status is None and thread.get("unknown", 0) + 1 < UNKNOWN_LOOKS:
                left.append(dict(thread, unknown=thread.get("unknown", 0) + 1))
            elif status is not None and thread.get("fresh") and not thread.get("busy") and now - thread.get("since", now) < QUIET_DONE:
                left.append(thread)      # just started by this queue and not seen at work yet
            elif status in FAILED:
                trouble.append(status)
        item["threads"] = left
        if left or still:
            self.store.put(item["id"], dict(item, trouble=trouble))
            return
        try:
            thread, said = await self.hooks["start"](item["project"], item["message"], item.get("model") or "")
        except Exception as e:
            self.store.put(item["id"], dict(item, state="failed", ended=now, why=f"{type(e).__name__}: {e}"[:300]))
            await self.hooks["announce"](f"The job queued for {item['project']} ({_title(item['message'])}) could not be "
                                         f"started when its turn came: {str(e)[:200]}")
            return
        self.store.put(item["id"], dict(item, state="started", ended=now, thread=thread, trouble=trouble))
        note = f" One thing it waited for ended as {trouble[0]}." if trouble else ""
        await self.hooks["announce"](f"The job queued for {item['project']} has its turn now ({_title(item['message'])}). {said}{note}")


def _title(message) -> str:
    text = " ".join(str(message).split())
    return text[:70] + ("..." if len(text) > 70 else "")


# ------------------------------------------------------------- the real one ----
_shared = {}


async def thread_status(thread_id):
    """A thread's status from the pushed table, else from the `t3` tool; None when T3 Code does not know it."""
    from . import t3, t3_feed
    rows = await asyncio.to_thread(t3_feed.read)
    if rows is not None:
        row = next((r for r in rows if r.get("threadId") == thread_id), None)
        if row is not None:
            return row.get("status")
    try:
        detail = await t3.thread_detail(thread_id, messages=0)
        return (detail.get("thread") or {}).get("status")
    except Exception:
        return None


async def _busy_threads(project):
    from . import t3
    threads = json.loads(await t3._t3("thread", "list", "--project", t3._project_path(project), "--json"))
    return [t["threadId"] for t in threads if t.get("status") in BUSY]


async def _announce(ctx, text):
    """Aloud when the owner is at the PC, else (or when that cannot happen) a Discord DM."""
    from . import discord_outbox
    try:
        here = bool(ctx.owner_here())
    except Exception:
        here = False
    if here:
        try:
            if await ctx.say(f"(Your own system: tell the user this in a sentence, adding nothing. {text})", text):
                return
        except Exception:
            pass
    discord_outbox.post(f"**T3 queue**\n{text}", kind="t3-queue", data_dir=ctx.data_dir)


def shared(ctx=None) -> Queue:
    """Nova's own queue (toolkit.ctx's data folder and settings)."""
    from . import t3, toolkit
    ctx = ctx or toolkit.ctx
    key = str(ctx.data_dir)
    if key not in _shared:
        async def start(project, message, model):
            thread, said = await t3.start_named(project, message, ctx.cfg, model)
            return thread["threadId"], said

        _shared[key] = Queue(ctx.data_dir, dict(
            busy_threads=_busy_threads, status=thread_status, start=start,
            check_model=lambda model: t3.pick_model(model, ctx.cfg), announce=lambda text: _announce(ctx, text)))
    return _shared[key]
