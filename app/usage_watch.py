"""Watches the Claude subscription's limits and, when the one in use runs out,
carries the interrupted T3 Code work on with another model.

Each look is one GET to Anthropic's usage endpoint (app/plan_usage.py, the
source of the plan_usage tool). No model is asked anything, so looking costs
no tokens.

    in use      the limit Anthropic marks as active (for example the weekly
                limit of one model family); without a mark, the fullest one
    trips       when that limit reaches 100% used, 0% left. Once per limit:
                it has to drop below 100% before it can trip again
    resumes     threads on the limited model that stopped since shortly before
                the trip are switched to the other model ("usage_watch_model"
                in config.json, "opus 5.5" by default) and told to continue.
                Same thread, same history: nothing starts over
    waits       when the other model is out too (a limit for every model, or
                its own), nothing is sent until that limit is counted again

Which threads count as interrupted: status failed, or interrupted/completed
with an error or a short last message that reads like a limit notice. Every
trip, resume and problem becomes a line of news for the user (plain text),
kept with the rest in data/usage_watch.json. plugins/usage_watch.py runs the
timer and has her say the news."""
import asyncio
import json
import re
import time
from datetime import datetime

from . import plan_usage, t3

POLL_SECONDS = 300        # the usage endpoint answers 429 when asked every few seconds
MODEL = "opus 5.5"
GRACE_SECONDS = 15 * 60   # a thread that stopped this long before the trip still counts
MAX_RESUMES = 10          # per trip
MAX_TRIES = 3             # per thread
KEEP_NEWS = 50
NOTICE = re.compile(r"usage limit|rate limit|limit reached|hit your limit|reached your limit|out of (extra )?usage|"
                    r"limit (will )?resets?", re.I)
NOTICE_CHARS = 400        # a longer last message is an answer, not a limit notice


# ------------------------------------------------------------------ state ----
def load(path) -> dict:
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        state = {}
    if not isinstance(state, dict):
        state = {}
    state.setdefault("trip", None)
    state.setdefault("news", [])
    return state


def save(path, state) -> None:
    path.parent.mkdir(exist_ok=True)
    scratch = path.with_suffix(".tmp")
    scratch.write_text(json.dumps(state, indent=1), encoding="utf-8")
    scratch.replace(path)


def _news(state, text, now) -> None:
    print(f"[usage_watch] {text}")
    state["news"] = (state["news"] + [{"at": now, "text": text, "told": False}])[-KEEP_NEWS:]


# ---------------------------------------------------------------- trigger ----
def in_use(limits):
    """The limit being run against now, or None when nothing is counted."""
    marked = [limit for limit in limits if limit.get("active")] or limits
    return max(marked, key=lambda limit: limit["percent"], default=None)


def exhausted(limit) -> bool:
    return limit["percent"] >= 100


def _same(limit, trip) -> bool:
    return limit["kind"] == trip["kind"] and limit["model"] == trip["model"]


def trigger(state, limits, now):
    """Record a trip when the limit in use has run out and is not the one
    already tripped. Returns the new trip, or None."""
    limit = in_use(limits)
    if not limit or not exhausted(limit) or (state["trip"] and _same(limit, state["trip"])):
        return None
    state["trip"] = {"kind": limit["kind"], "name": limit["name"], "model": limit["model"],
                     "resets_at": limit["resets_at"], "at": now, "resumed": {}, "tries": {}, "said": []}
    return state["trip"]


def cleared(state, limits) -> bool:
    """Forget the trip once its limit is counted below 100% again (or not at all)."""
    trip = state["trip"]
    if trip and not any(_same(limit, trip) and exhausted(limit) for limit in limits):
        state["trip"] = None
        return True
    return False


def blocked(limits, model_name) -> str:
    """Why work cannot continue on `model_name` either, or ""."""
    words = t3._words(model_name)
    for limit in limits:
        if exhausted(limit) and (not limit["model"] or limit["model"].lower() in words):
            if not limit["model"]:
                return f"the {limit['name']} limit covers every model and is at 0% left"
            return f"the {limit['name']} limit is at 0% left too"
    return ""


# ---------------------------------------------------------------- threads ----
def _stamp(text) -> float:
    try:
        return datetime.fromisoformat(str(text).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def candidates(threads, trip, other_slug):
    """(sure, maybe): threads on the limited model that stopped since shortly
    before the trip and have not been resumed. `sure` failed outright; `maybe`
    were interrupted or ended a turn, and need looks_limited()."""
    sure, maybe = [], []
    for thread in threads:
        tid, slug = thread.get("threadId"), str(thread.get("model") or "")
        if not tid or tid in trip["resumed"] or trip["tries"].get(tid, 0) >= MAX_TRIES or slug == other_slug:
            continue
        on_limited = trip["model"].lower() in t3._words(slug) if trip["model"] else slug.startswith("claude")
        if not on_limited or _stamp(thread.get("updatedAt")) < trip["at"] - GRACE_SECONDS:
            continue
        status = thread.get("status")
        if status == "failed":
            sure.append(thread)
        elif status in ("interrupted", "completed"):
            maybe.append(thread)
    return sure, maybe


def looks_limited(detail) -> bool:
    """Whether `t3 thread show` says the thread stopped on a usage limit."""
    error = detail.get("error")
    if isinstance(error, dict):
        error = error.get("message") or json.dumps(error)
    last = ""
    for message in detail.get("messages") or []:
        if message.get("role") == "assistant" and str(message.get("text") or "").strip():
            last = str(message["text"]).strip()
    return bool(NOTICE.search(str(error or "")) or (len(last) <= NOTICE_CHARS and NOTICE.search(last)))


def _order(trip, other_name) -> str:
    limited = f"the {trip['name']} limit" if trip["name"] else "a usage limit"
    return (
        f"Your last turn stopped because {limited} of the Claude subscription ran out. This thread now runs on "
        f"{other_name}. Continue the unfinished task from where it stopped. Check what is already done before "
        "repeating any step, and do not start over."
    )


def _once(trip, key) -> bool:
    if key in trip["said"]:
        return False
    trip["said"].append(key)
    return True


async def resume(state, cfg, now) -> None:
    """Carry the interrupted threads on with the other model."""
    trip = state["trip"]
    try:
        other = await asyncio.to_thread(t3.pick_model, cfg.get("usage_watch_model") or MODEL, cfg)
    except Exception as e:
        if _once(trip, "model"):
            _news(state, f"The usage watcher cannot resume work: {str(e)[:300]}", now)
        return
    threads, _ = await t3.all_threads()
    sure, maybe = candidates(threads, trip, other["slug"])
    for thread in maybe:
        try:
            if looks_limited(await t3.thread_detail(thread["threadId"], messages=2)):
                sure.append(thread)
        except Exception:
            pass   # unreadable now: looked at again next time
    for thread in sure:
        tid, title = thread["threadId"], str(thread.get("title") or "(untitled)")[:80]
        if len(trip["resumed"]) >= MAX_RESUMES:
            if _once(trip, "max"):
                _news(state, f"The usage watcher resumed {MAX_RESUMES} threads and leaves the rest alone.", now)
            return
        try:
            await t3.continue_on_model(tid, other["provider"], other["slug"], _order(trip, other["name"]))
        except t3.NotSignedIn:
            if _once(trip, "sign-in"):
                _news(state, "The usage watcher cannot resume work yet: T3 Code has not approved Nova, or the approval "
                             "ran out. Ask Nova to tidy the T3 Code threads once and approve her on the page that "
                             "opens; the watcher tries again by itself.", now)
            return
        except Exception as e:
            trip["tries"][tid] = trip["tries"].get(tid, 0) + 1
            if trip["tries"][tid] >= MAX_TRIES:
                _news(state, f'Could not resume "{title}" on {other["name"]}: {str(e)[:200] or type(e).__name__}. '
                             "The watcher has stopped trying that thread.", now)
            continue
        trip["resumed"][tid] = {"title": title, "project": thread.get("project") or "", "model": other["name"], "at": now}
        where = f" in the {thread['project']} project" if thread.get("project") else ""
        _news(state, f'Work resumed: "{title}"{where} continues on {other["name"]} in the same thread.', now)


# ------------------------------------------------------------------- look ----
def _reset(trip) -> str:
    return f" It resets {plan_usage._when(trip['resets_at'])}." if trip["resets_at"] else ""


async def look(state, cfg, now=None) -> dict:
    """One look at the limits, and whatever follows from it. Changes `state`
    (the caller saves it) and returns the usage answer."""
    now = now or time.time()
    usage = await plan_usage.claude(fresh=True)
    state["looked"] = now
    state["problem"] = "" if usage["ok"] else usage["note"]
    if not usage["ok"]:
        return usage   # unknown is never "ran out", and never "back"
    limits = usage.get("limits") or []
    limit = in_use(limits)
    state["in_use"] = {"name": limit["name"], "percent": limit["percent"]} if limit else None
    other_name = str(cfg.get("usage_watch_model") or MODEL)
    trip = trigger(state, limits, now)
    if trip:
        _news(state, f"The usage watcher tripped: the Claude {trip['name']} limit is at 0% left.{_reset(trip)} "
                     f"Interrupted work on it will continue on {other_name}.", now)
    trip = state["trip"]
    if trip:
        why = blocked(limits, other_name)
        if not why:
            await resume(state, cfg, now)
        elif _once(trip, "blocked"):
            _news(state, f"Nothing is resumed on {other_name} yet, because {why}. The watcher resumes the work once "
                         "that limit is counted again.", now)
        if cleared(state, limits):
            state["last_trip"] = trip
    return usage


def status(state, cfg) -> str:
    """Plain lines for the usage_watch tool."""
    if cfg.get("usage_watch") is False:
        return 'The usage watcher is switched off in config.json ("usage_watch": false).'
    lines = ["The usage watcher is paused." if state.get("off") else "The usage watcher is on."]
    lines.append(f"When the limit in use runs out, interrupted work continues on: {cfg.get('usage_watch_model') or MODEL}.")
    if state.get("looked"):
        lines.append(f"Last look: {datetime.fromtimestamp(state['looked']).strftime('%a %d %b %H:%M')}.")
    if state.get("problem"):
        lines.append(f"That look failed: {state['problem']}")
    elif state.get("in_use"):
        used = round(state["in_use"]["percent"])
        lines.append(f"Limit in use: {state['in_use']['name']}, {used}% used, {max(0, 100 - used)}% left.")
    trip = state.get("trip")
    if trip:
        lines.append(f"Tripped on the {trip['name']} limit at {datetime.fromtimestamp(trip['at']).strftime('%a %d %b %H:%M')}.{_reset(trip)}")
    for record in ((trip or state.get("last_trip") or {}).get("resumed") or {}).values():
        lines.append(f"- resumed on {record['model']}: {record['title']} [{record['project']}]")
    if not trip and not state.get("last_trip"):
        lines.append("It has not tripped yet.")
    return "\n".join(lines)
