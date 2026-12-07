"""Runs the Claude usage watcher (app/usage_watch.py) and has her say its news.

Every "usage_watch_seconds" (config.json, 300 by default, never under 60) it
reads the subscription's limits: one request to Anthropic's usage endpoint, no
model call, no tokens. When the limit in use reaches 0% left she says so, the
interrupted T3 Code threads continue on "usage_watch_model" ("opus 5.5" by
default), and she says which ones resumed. The switching happens whether or
not anyone is at the desk; the telling waits for them, like agent news.

"usage_watch": false in config.json switches it off. The usage_watch tool
shows its state and pauses or restarts it without a restart of Nova."""
import asyncio
import threading
import time

from app import presence, toolkit, usage_watch as watch

TICK_SECONDS = 5
STALE_HOURS = 24      # news older than this when she gets to it is kept, not spoken
_lock = threading.Lock()


def _path(ctx):
    return ctx.data_dir / "usage_watch.json"


async def _tell(ctx) -> None:
    with _lock:
        state = watch.load(_path(ctx))
    untold = [item for item in state["news"] if not item.get("told")]
    if not untold or presence.away(ctx):
        return
    fresh = [item for item in untold if time.time() - item["at"] < STALE_HOURS * 3600]
    if fresh:
        note = (
            "(News from your Claude usage watcher, which checks the user's subscription limits and moves "
            "interrupted coding work to another model: " + " ".join(item["text"] for item in fresh[:6])
            + " Tell them now, briefly and in plain words with no emojis: which limit ran out and which work "
            "resumed on which model, or what is in the way. Do not mention this note.)"
        )
        if not await ctx.say(note, notice=fresh[-1]["text"][:200]):
            return   # no page, quiet company, or mid-reply: try again soon
    told = {item["at"] for item in untold}
    with _lock:
        state = watch.load(_path(ctx))
        for item in state["news"]:
            if item["at"] in told:
                item["told"] = True
        watch.save(_path(ctx), state)


async def _look(ctx) -> None:
    with _lock:
        state = watch.load(_path(ctx))
    if state.get("off"):
        return
    news = len(state["news"])
    await watch.look(state, ctx.cfg)
    with _lock:
        kept = watch.load(_path(ctx))   # the tool may have paused it, or news been told, meanwhile
        told = {item["at"] for item in kept["news"] if item.get("told")}
        for item in state["news"][:news]:
            item["told"] = item.get("told") or item["at"] in told
        state["off"] = kept.get("off", False)
        watch.save(_path(ctx), state)


@toolkit.background
async def watch_usage(ctx):
    if ctx.cfg.get("usage_watch") is False:
        return
    every = max(60, float(ctx.cfg.get("usage_watch_seconds") or watch.POLL_SECONDS))
    next_look = 0.0
    while True:
        if time.monotonic() >= next_look:
            next_look = time.monotonic() + every
            try:
                await _look(ctx)
            except Exception as e:   # T3 Code closed, no network: look again next time
                print(f"[usage_watch] look failed: {type(e).__name__}: {e}")
        try:
            await _tell(ctx)
        except Exception as e:
            print(f"[usage_watch] could not tell the user: {type(e).__name__}: {e}")
        await asyncio.sleep(TICK_SECONDS)


@toolkit.tool(
    "usage_watch",
    "The Claude usage watcher: whether it is on, which limit is in use, whether it has tripped and which "
    "T3 Code threads it resumed on the other model. Can pause or restart it.",
    {"enabled": ("boolean", "Optional. false pauses the watcher, true starts it again")},
    approval="safe",
    keywords=["usage watcher", "usage watch", "limit watcher"],
    guide="You run a usage watcher: when the Claude limit in use hits 0% left, interrupted T3 Code work "
    "continues on another model, and you tell the user when it trips and when work resumes. Use usage_watch "
    "when they ask about the watcher or want it paused or back on. How much usage is left is plan_usage.",
)
def usage_watch_tool(args, ctx):
    with _lock:
        state = watch.load(_path(ctx))
        if args.get("enabled") is not None:
            state["off"] = not args["enabled"]
            watch.save(_path(ctx), state)
    return watch.status(state, ctx.cfg)
