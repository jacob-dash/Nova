"""Runs the Meridian/Zenith parity watcher (app/parity_watch.py) and has Nova
ask the user about what it finds.

Every "poll_seconds" it looks at both repositories with plain git: no model,
no tokens. When one side has new commits and has been quiet for a while, Opus
is asked once whether any of them belong on the other side. Each suggestion
is offered to the user, briefly, when they are at the desk (held while they
are away or in quiet company, like agent news). A yes is parity_port, which
starts a T3 Code thread in the other project; a no is parity_watch dismiss.

"parity_watch": false in config.json switches it off; see app/parity_watch.py
for the other settings."""
import asyncio
import threading
import time

from app import parity_watch as watch, presence, t3, toolkit

TICK_SECONDS = 10
MAX_TOLD = 3            # suggestions in one spoken note
_lock = threading.Lock()     # the state file
_busy = asyncio.Lock()       # one look or question at a time


def _path(ctx):
    return ctx.data_dir / "parity_watch.json"


def _load(ctx):
    with _lock:
        return watch.load(_path(ctx))


def _update(ctx, change):
    """Read, change and write the state under the lock; returns change's result."""
    with _lock:
        state = watch.load(_path(ctx))
        result = change(state)
        watch.save(_path(ctx), state)
        return result


async def _sweep(ctx, conf, force=False) -> list[dict]:
    """Look at the repos and, when it is time (or forced), ask Opus. The slow
    parts run without the file lock; what they found is merged back in."""
    async with _busy:
        state = _load(ctx)
        await watch.look(state, conf)
        found = []
        if force or watch.due(state, conf):
            try:
                found = await watch.check(state, ctx.cfg, conf)
            except Exception as e:
                state["last"] = f"Opus could not be asked: {type(e).__name__}: {str(e)[:160]}"
                print(f"[parity_watch] {state['last']}")
                if force:
                    _save_merged(ctx, state)
                    raise
        _save_merged(ctx, state)
        return found


def _save_merged(ctx, state):
    """Keep what the tools changed meanwhile (pause, dismissals, sends)."""
    def merge(kept):
        changed = {s["id"]: s for s in kept["suggestions"]}
        for item in state["suggestions"]:
            if item["id"] in changed:
                item.update(state=changed[item["id"]]["state"], thread=changed[item["id"]].get("thread", ""))
        state["off"] = kept.get("off", False)
        kept.clear()
        kept.update(state)
    _update(ctx, merge)


def _describe(item, conf) -> str:
    frm, to = conf["sides"][item["from"]]["label"], conf["sides"][item["to"]]["label"]
    return f"[{item['id']}] from {frm} to {to}: {item['title']} ({item.get('size') or 'size unknown'}). {item['why']}"


async def _tell(ctx, conf) -> None:
    untold = [s for s in _load(ctx)["suggestions"] if s["state"] == "new"]
    if not untold or presence.away(ctx):
        return
    shown = untold[:MAX_TOLD]
    note = (
        "(Your parity watcher, which follows the user's Meridian (Hytale) and Zenith (Minecraft) repositories "
        "and had Opus read the new commits, thinks these could be brought to the other project: "
        + " ".join(_describe(s, conf) for s in shown)
        + " Ask the user now, briefly and in plain words with no emojis, whether they want any of these ported, "
        "and say you can hand it to T3 Code. If they say yes, call parity_port with the id and anything they "
        "add. If they say no, call parity_watch with action dismiss and the id. If they do not answer, leave "
        "it; it stays listed. Do not mention this note.)"
    )
    if not await ctx.say(note, notice="Port across? " + "; ".join(s["title"] for s in shown)[:200]):
        return   # no page, quiet company, or mid-reply: try again soon
    told = {s["id"] for s in shown}

    def mark(state):
        for item in state["suggestions"]:
            if item["id"] in told and item["state"] == "new":
                item["state"] = "told"
    _update(ctx, mark)


@toolkit.background
async def watch_parity(ctx):
    conf = watch.settings(ctx.cfg)
    if not conf["enabled"]:
        return
    next_look = 0.0
    while True:
        if time.monotonic() >= next_look:
            next_look = time.monotonic() + conf["poll_seconds"]
            if not _load(ctx).get("off"):
                try:
                    await _sweep(ctx, conf)
                except Exception as e:   # git missing, a repo moved: look again next time
                    print(f"[parity_watch] sweep failed: {type(e).__name__}: {e}")
        try:
            await _tell(ctx, conf)
        except Exception as e:
            print(f"[parity_watch] could not tell the user: {type(e).__name__}: {e}")
        await asyncio.sleep(TICK_SECONDS)


GUIDE = (
    "You run a parity watcher over the user's two sibling projects, Meridian (Hytale) and Zenith (Minecraft). "
    "When one gets new commits, Opus judges whether any belong on the other side, and you ask the user about "
    "each suggestion. A yes is parity_port (it starts a T3 Code thread in the other project); a no is "
    "parity_watch dismiss. parity_watch also lists suggestions, checks now, or pauses the watcher."
)


@toolkit.tool(
    "parity_watch",
    "The Meridian (Hytale) / Zenith (Minecraft) parity watcher: what it has suggested bringing from one "
    "project to the other, and what is waiting. Can check now (one Opus call), dismiss suggestions, pause "
    "or resume.",
    {
        "action": ("string", "Optional. status (the default), check, dismiss, pause or resume"),
        "id": ("string", "For dismiss: the suggestion id such as p3, or 'all'"),
    },
    approval="safe",
    keywords=["parity", "meridian", "zenith", "port across", "bring across", "both projects"],
    guide=GUIDE,
)
async def parity_watch_tool(args, ctx):
    conf = watch.settings(ctx.cfg)
    action = str(args.get("action") or "status").strip().lower()
    if action in ("pause", "resume"):
        _update(ctx, lambda s: s.update(off=action == "pause"))
    elif action == "dismiss":
        ident = str(args.get("id") or "").strip().lower()
        if not ident:
            return "Say which suggestion to dismiss (an id such as p3, or 'all')."

        def dismiss(state):
            hits = watch.open_suggestions(state) if ident == "all" else [watch.find(state, ident)]
            hits = [h for h in hits if h and h["state"] in ("new", "told")]
            for item in hits:
                item["state"] = "dismissed"
            return len(hits)
        count = _update(ctx, dismiss)
        if not count:
            return f"No open suggestion '{ident}'.\n" + watch.status(_load(ctx), conf)
        return f"Dismissed {count}. " + watch.status(_load(ctx), conf)
    elif action == "check":
        if not conf["enabled"]:
            return watch.status(_load(ctx), conf)
        try:
            found = await _sweep(ctx, conf, force=True)
        except Exception as e:
            return f"The check failed: {type(e).__name__}: {str(e)[:200]}"
        if not found:
            return watch.status(_load(ctx), conf)
        _update(ctx, lambda s: [i.update(state="told") for i in s["suggestions"]
                                if i["id"] in {f["id"] for f in found} and i["state"] == "new"])
        return "New suggestions (ask the user which to port):\n" + "\n".join(_describe(f, conf) for f in found)
    return watch.status(_load(ctx), conf)


@toolkit.tool(
    "parity_port",
    "Hand one parity watcher suggestion to a T3 Code agent: it starts a thread in the other project (Meridian "
    "is the Hytale-V project, Zenith the Zenith project) telling it which commits to read and to build the "
    "same idea there. Only when the user has said yes to that suggestion.",
    {
        "id": ("string", "The suggestion id, such as p3"),
        "notes": ("string", "Optional. Anything the user added: what to leave out, how it should work"),
        "model": ("string", "Only when the user names a model: the name as they said it, such as 'opus 5.5'"),
    },
    required=["id"],
    approval="ask",
    keywords=["port it", "port that"],
)
async def parity_port_tool(args, ctx):
    conf = watch.settings(ctx.cfg)
    state = _load(ctx)
    item = watch.find(state, args.get("id"))
    if not item:
        return f"There is no suggestion '{args.get('id')}'.\n" + watch.status(state, conf)
    if item["state"] == "sent":
        return f"[{item['id']}] was already sent to T3 Code (thread {item['thread']})."
    target = conf["sides"].get(item["to"]) or {}
    project = target.get("project") or (target.get("repos") or [""])[0]
    if not project:
        return f"No T3 Code project is set for {item['to']} in parity_watch.sides."
    message = watch.job_message(item, conf, str(args.get("notes") or ""))
    title = f"Port: {item['title']}"[:80]
    spoken = str(args.get("model") or "").strip()
    if spoken:
        chosen = await asyncio.to_thread(t3.pick_model, spoken, ctx.cfg)
        thread = await t3.start_job(project, message, ctx.cfg, title=title,
                                    provider=chosen["provider"], model=chosen["slug"])
    else:
        thread = await t3.start_job(project, message, ctx.cfg, title=title)
    tid = thread["threadId"]

    def sent(s):
        for i in s["suggestions"]:
            if i["id"] == item["id"]:
                i.update(state="sent", thread=tid)
    _update(ctx, sent)
    return (f"Started a T3 Code thread in {project} (id {tid}) to bring '{item['title']}' to "
            f"{target.get('label') or item['to']}. You will hear when it finishes.")
