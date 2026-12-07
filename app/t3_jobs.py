"""The T3 Code jobs sheet on her page (web/jobs.js), made for a phone: every
project's threads sorted into what needs the user, what is working, what
stopped or failed and what finished lately, and for one thread what was asked
and what the agent said last.

    GET /api/t3/jobs?hours=24&refresh=0    the sorted list
    GET /api/t3/jobs/{thread id}           one thread: request, last answer, questions waiting

Read-only: nothing here starts, messages or archives a thread. The list comes
from the agent watcher's last sweep (plugins/agent_watch.py looks every 30
seconds anyway), so an open page costs no extra `t3` calls; only when that is
stale, or the page asks for a fresh look, are the projects listed again. Which
threads wait on the user is the watcher's note in data/agent_watch.json. No
language model is involved."""
import asyncio
import json
import time

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from . import t3, toolkit
from .brief import BAD, QUIET, _title, _when

FRESH_SECONDS = 45        # a list this young is served as it is
FORCED_SECONDS = 5        # even a "fresh look" reuses a list this young
DEFAULT_HOURS, MAX_HOURS = 24, 24 * 30
MAX_SHOWN = {"needs": 50, "working": 50, "failed": 30, "done": 60}
MESSAGES = 6              # how far back to look for the request and the answer
MESSAGE_CHARS = 6000
NAMES_SECONDS = 300
_own = {"threads": [], "problems": [], "at": 0.0}     # this module's own last listing
_names = {"by_slug": {}, "at": 0.0}                   # model slug -> the name T3 Code shows
_listing = asyncio.Lock()


def _watched():
    """The agent watcher's last sweep, when that plugin is running."""
    entry = toolkit.registry.get("coding_agents")
    latest = entry.handler.__globals__.get("_latest") if entry else None
    return latest if isinstance(latest, dict) and latest.get("at") else None


async def listing(fresh: bool = False) -> tuple[list[dict], list[str], float]:
    """(threads, problems, when listed), from whichever source looked last."""
    limit = FORCED_SECONDS if fresh else FRESH_SECONDS
    newest = max((s for s in (_watched(), _own) if s), key=lambda s: s["at"])
    if time.time() - newest["at"] <= limit:
        return newest["threads"], newest["problems"], newest["at"]
    async with _listing:   # several pages asking at once share one listing
        if time.time() - _own["at"] > FORCED_SECONDS:
            threads, problems = await t3.all_threads()
            _own.update(threads=threads, problems=problems, at=time.time())
    return _own["threads"], _own["problems"], _own["at"]


def _asked() -> set:
    """Ids of the threads the watcher found waiting on the user."""
    try:
        seen = json.loads((toolkit.ctx.data_dir / "agent_watch.json").read_text(encoding="utf-8")).get("seen", {})
        return {tid for tid, record in seen.items() if isinstance(record, dict) and record.get("asked")}
    except (OSError, ValueError, AttributeError):
        return set()


def _model_names() -> dict:
    if time.time() - _names["at"] > NAMES_SECONDS:
        try:
            _names.update(by_slug={m["slug"]: m["name"] for m in t3.models()}, at=time.time())
        except Exception:
            _names["at"] = time.time()   # unreadable settings: show slugs, look again later
    return _names["by_slug"]


def sort_jobs(threads: list[dict], asked=(), names=None, hours: float = DEFAULT_HOURS, now: float | None = None) -> dict:
    """Threads into the sheet's four groups, newest first. Working threads are
    always shown; stopped and finished ones only when active in the last `hours`."""
    now, names = now or time.time(), names or {}
    cutoff = now - hours * 3600
    groups = {"needs": [], "working": [], "failed": [], "done": []}
    for thread in threads:
        status, updated = thread.get("status") or "", _when(thread.get("updatedAt"))
        if status not in QUIET:
            state = "needs" if thread["threadId"] in asked else "working"
        elif updated < cutoff:
            continue
        elif status in BAD:
            state = "failed"
        elif status == "completed":
            state = "done"
        else:
            continue   # idle: made but never run
        model = thread.get("model") or ""
        link = thread.get("link") or ""
        groups[state].append({
            "id": thread["threadId"], "title": _title(thread.get("title")), "project": thread.get("project") or "",
            "status": status.replace("_", " "), "state": state, "updated": updated,
            "created": _when(thread.get("createdAt")), "model": names.get(model) or model,
            "link": link if link.startswith("https://") else "",
        })
    counts = {}
    for state, cards in groups.items():
        cards.sort(key=lambda card: card["updated"], reverse=True)
        counts[state] = len(cards)
        del cards[MAX_SHOWN[state]:]
    projects = sorted({card["project"] for cards in groups.values() for card in cards if card["project"]}, key=str.lower)
    return {"hours": hours, "counts": counts, "groups": groups, "projects": projects}


def _clip(text, limit=MESSAGE_CHARS) -> str:
    text = str(text or "").strip()
    return text if len(text) <= limit else text[:limit].rstrip() + "\n... (cut here; the rest is in T3 Code)"


def one_job(detail: dict) -> dict:
    """`t3 thread show` down to what the sheet shows: the last thing the user
    asked, the last thing the agent said, and whether it is waiting."""
    info = detail.get("thread") or {}
    said = {}
    for message in detail.get("messages") or []:   # oldest first; keep the last of each
        if message.get("role") in ("user", "assistant") and str(message.get("text") or "").strip():
            said[message["role"]] = _clip(message["text"])
    error = detail.get("error")
    if isinstance(error, dict):
        error = error.get("message") or json.dumps(error)
    return {
        "id": info.get("threadId") or "", "title": _title(info.get("title")), "status": str(info.get("status") or "").replace("_", " "),
        "pending": int(info.get("pendingRequestCount") or 0), "branch": info.get("branch") or "",
        "runs": int(info.get("runCount") or 0), "error": _clip(error, 600) if error else "",
        "asked": said.get("user", ""), "said": said.get("assistant", ""),
    }


def make_router() -> APIRouter:
    router = APIRouter()

    @router.get("/api/t3/jobs")
    async def jobs(hours: float = DEFAULT_HOURS, refresh: int = 0):
        hours = min(max(hours, 1.0), MAX_HOURS) if hours == hours else DEFAULT_HOURS   # NaN is not a range
        try:
            threads, problems, at = await listing(fresh=bool(refresh))
        except Exception as e:   # T3 Code closed, its database locked, its CLI missing
            return JSONResponse({"error": f"T3 Code could not be read: {str(e)[:200] or type(e).__name__}"}, status_code=502)
        names = await asyncio.to_thread(_model_names)
        return {**sort_jobs(threads, _asked(), names, hours), "at": at, "problems": [str(p)[:200] for p in problems[:5]]}

    @router.get("/api/t3/jobs/{thread_id}")
    async def job(thread_id: str):
        try:
            thread_id = t3._thread_id(thread_id)
        except ValueError:
            return JSONResponse({"error": "That is not a T3 Code thread id."}, status_code=404)
        try:
            return one_job(await t3.thread_detail(thread_id, messages=MESSAGES))
        except Exception as e:
            return JSONResponse({"error": f"T3 Code could not show that thread: {str(e)[:200] or type(e).__name__}"}, status_code=502)

    return router
