"""How much of the Claude subscription is left, read the way Claude Code reads
it: one GET to Anthropic's usage endpoint with the sign-in Claude Code keeps in
~/.claude/.credentials.json.

The token is only read from that file and sent to api.anthropic.com. It is
never logged, returned, stored or refreshed here (refreshing would rotate
Claude Code's own sign-in); when it has expired the answer says to open Claude
Code once.

The endpoint answers 429 when it is asked often, and Claude Code, the desk
strip and Nova's own watcher all ask it with the same sign-in. So Anthropic is
asked at most once a minute here, a 429 is waited out (Retry-After, else 5
minutes, doubling up to an hour), and the last answer that was read is kept in
memory and in data/plan_usage.json (figures only), shared with the Discord
bridge's lookup process. When nothing new can be read, that answer is given
with its age and the reason instead of "unknown".

Three kinds of limit are reported: the 5-hour one, the weekly one for all
models, and any weekly one that counts a single model (on Max: Fable)."""
import asyncio
import json
import os
import sys
import time
import weakref
from datetime import datetime
from email.utils import parsedate_to_datetime
from pathlib import Path

import httpx

from .sphere_kit import read_json, write_json

URL = "https://api.anthropic.com/api/oauth/usage"
CREDENTIALS = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / ".credentials.json"
# Where the last answer is kept between processes and restarts ("" = memory only, as in the tests).
STORE = os.environ.get("NOVA_PLAN_USAGE_FILE", str(Path(__file__).resolve().parent.parent / "data" / "plan_usage.json"))
KEEP = 300        # an answer this fresh is given to callers that did not ask for a fresh one
MIN_GAP = 60      # and this fresh to those that did: Anthropic is never asked more often
WAIT = 300        # after a failure without Retry-After; doubles each time in a row
MAX_WAIT = 3600
NAMES = {"five_hour": "5-hour", "seven_day": "weekly", "seven_day_opus": "weekly Opus",
         "seven_day_sonnet": "weekly Sonnet"}
_cache = {"at": 0.0, "value": None}   # also tried, wait_until, fails, problem once something was asked
_locks = weakref.WeakKeyDictionary()   # one request at a time per event loop


def _token():
    try:
        sign_in = json.loads(CREDENTIALS.read_text(encoding="utf-8")).get("claudeAiOauth") or {}
    except (OSError, ValueError):
        return "", "", "Claude Code is not signed in on this PC."
    expires = sign_in.get("expiresAt") or 0
    if expires and expires / 1000 < time.time():
        return "", "", "Claude Code's sign-in has expired. Open Claude Code once and this works again."
    return sign_in.get("accessToken") or "", str(sign_in.get("subscriptionType") or ""), ""


def _plain(text):
    return " ".join(str(text or "").encode("ascii", "ignore").decode().split())[:40]


def _scoped(data):
    """The limits that count one model only (Max has a weekly one for Fable),
    from the answer's "limits" list: {"kind": "weekly_scoped", "group":
    "weekly", "percent": 72, "resets_at": ..., "scope": {"model":
    {"display_name": "Fable"}}}. The model's name is Anthropic's own."""
    windows = []
    for limit in data.get("limits") or []:
        scope = limit.get("scope") if isinstance(limit, dict) else None
        model = scope.get("model") if isinstance(scope, dict) else None
        model = _plain(model.get("display_name") or model.get("id")) if isinstance(model, dict) else ""
        percent = limit.get("percent") if model else None
        if not isinstance(percent, (int, float)):
            continue
        windows.append(dict(name=f"{_plain(limit.get('group')) or 'weekly'} {model}", percent=float(percent),
                            resets_at=str(limit.get("resets_at") or ""), model=model))
    return windows


def parse(data):
    """The usage windows that are in use, as [{name, percent, resets_at}]; one
    that counts a single model also has "model"."""
    windows = []
    for key, name in NAMES.items():
        window = data.get(key)
        if isinstance(window, dict) and window.get("utilization") is not None:
            windows.append(dict(name=name, percent=float(window["utilization"]),
                                resets_at=str(window.get("resets_at") or "")))
            if name.startswith("weekly "):
                windows[-1]["model"] = name[7:]
    known = {window["name"] for window in windows}
    return windows + [window for window in _scoped(data) if window["name"] not in known]


LIMIT_KINDS = {"session": "5-hour", "five_hour": "5-hour", "weekly_all": "weekly", "weekly_scoped": "weekly"}


def limits(data):
    """Every limit being counted, as [{kind, name, model, percent, resets_at,
    active}]. `model` is the model family a limit is for ("" when it covers
    every model) and `active` marks the one the account is running against
    now. Read from the answer's own "limits" list; an answer without one gives
    the windows of parse(), none marked active."""
    found = []
    for item in data.get("limits") or []:
        if not isinstance(item, dict) or item.get("percent") is None:
            continue
        scope = item.get("scope") if isinstance(item.get("scope"), dict) else {}
        model = str((scope.get("model") or {}).get("display_name") or "")
        kind = str(item.get("kind") or "")
        label = LIMIT_KINDS.get(kind) or str(item.get("group") or kind).replace("_", " ")
        found.append(dict(kind=kind, name=f"{model} {label}".strip(), model=model, percent=float(item["percent"]),
                          resets_at=str(item.get("resets_at") or ""), active=bool(item.get("is_active"))))
    if not found:
        found = [dict(kind=w["name"], name=w["name"], model=w.get("model", ""), percent=w["percent"],
                      resets_at=w["resets_at"], active=False) for w in parse(data)]
    return found


def forget():
    """Start over: no kept answer, no wait. For tests."""
    _cache.clear()
    _cache.update(at=0.0, value=None)


def _shared():
    """Take over what another process (the Discord bridge's lookup, Nova
    herself) kept in the file when it is newer than what is in memory."""
    if not STORE:
        return
    kept = read_json(STORE)
    if not isinstance(kept, dict):
        return
    if isinstance(kept.get("value"), dict) and float(kept.get("at") or 0) > _cache["at"]:
        _cache.update(at=float(kept["at"]), value=kept["value"])
    if float(kept.get("tried") or 0) > _cache.get("tried", 0.0):
        _cache.update(tried=float(kept["tried"]), wait_until=float(kept.get("wait_until") or 0),
                      fails=int(kept.get("fails") or 0), problem=str(kept.get("problem") or ""))


def _keep():
    if not STORE:
        return
    try:
        write_json(STORE, {key: _cache.get(key) for key in ("at", "value", "tried", "wait_until", "fails", "problem")})
    except OSError:
        pass   # the next process asks for itself


def _retry_after(header, now):
    """Seconds Anthropic asked for in Retry-After (a number or a date), or None."""
    header = str(header or "").strip()
    if not header:
        return None
    try:
        seconds = float(header)
    except ValueError:
        try:
            seconds = parsedate_to_datetime(header).timestamp() - now
        except (TypeError, ValueError):
            return None
    return min(MAX_WAIT, max(MIN_GAP, seconds))


def _ago(seconds):
    if seconds < 90:
        return "a minute ago" if seconds >= 45 else "just now"
    if seconds < 90 * 60:
        return f"{round(seconds / 60)} minutes ago"
    if seconds < 36 * 3600:
        return f"{round(seconds / 3600)} hours ago"
    return f"{round(seconds / 86400)} days ago"


def _in(seconds):
    if seconds < 90:
        return "under a minute" if seconds < 45 else "about a minute"
    return f"about {round(seconds / 60)} minutes" if seconds < 5400 else f"about {round(seconds / 3600)} hours"


def _good(now):
    return {**_cache["value"], "at": _cache["at"], "stale": False}


def _without(plan, note, now):
    """The answer when nothing new could be read: the last one that was, marked
    stale with its time and the reason, or ok=False when there never was one."""
    wait = _cache.get("wait_until", 0.0) - now
    if wait > 0:
        note = f"{note} It is asked again in {_in(wait)}."
    if _cache["value"] is None:
        return dict(ok=False, plan=plan, windows=[], note=note)
    return {**_cache["value"], "note": note, "at": _cache["at"], "stale": True}


def _failed(problem, now, wait=None):
    """Remember a failed request and how long to leave Anthropic alone: what it
    asked for, else twice as long each time in a row (WAIT up to MAX_WAIT)."""
    fails = _cache.get("fails", 0) + 1
    if wait is None:
        wait = min(MAX_WAIT, WAIT * 2 ** (fails - 1))
    _cache.update(tried=now, fails=fails, problem=problem, wait_until=now + wait)
    _keep()


def _lock():
    loop = asyncio.get_running_loop()
    if loop not in _locks:
        _locks[loop] = asyncio.Lock()
    return _locks[loop]


async def claude(fresh=False):
    """{"ok": bool, "plan": str, "windows": [...], "limits": [...], "note": str,
    "at": seconds, "stale": bool}. "limits" (see limits()), "at" (when it was
    read) and "stale" are only there on an answer that was read, now or
    earlier. ok with stale=True is the last answer that could be read, with
    the reason nothing newer could in "note"; ok=False means there is none.

    Anthropic is asked at most once a minute however many callers want a fresh
    answer (`fresh` means "not older than MIN_GAP", else KEEP), one request at
    a time, and not at all while a 429 or another failure is being waited out."""
    async with _lock():
        now = time.time()
        _shared()
        age = now - _cache["at"]
        if _cache["value"] is not None and 0 <= age < (MIN_GAP if fresh else KEEP):
            return _good(now)
        token, plan, problem = _token()
        if not token:
            return _without(plan, problem or "No Claude Code sign-in was found.", now)
        if now < _cache.get("wait_until", 0.0):
            return _without(plan, _cache.get("problem") or "The last usage check failed.", now)
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                response = await client.get(URL, headers={"Authorization": f"Bearer {token}",
                                                          "anthropic-beta": "oauth-2025-04-20",
                                                          "Accept": "application/json",
                                                          "User-Agent": "nova-plan-usage"})
            status = response.status_code
            if status == 200:
                data = response.json()
                if not isinstance(data, dict):
                    raise ValueError("not an object")
                value = dict(ok=True, plan=plan, windows=parse(data), limits=limits(data), note="")
                _cache.update(at=now, value=value, tried=now, fails=0, problem="", wait_until=0.0)
                _keep()
                return _good(now)
            if status == 401:
                problem = "Anthropic refused the sign-in. Open Claude Code once and this works again."
                _failed(problem, now, wait=MIN_GAP)
            elif status == 429:
                problem = "Anthropic is rate limiting the usage check (it answered 429)."
                _failed(problem, now, wait=_retry_after(response.headers.get("retry-after"), now))
                # stderr: the Discord bridge posts what discord/lookup.py prints on stdout
                print(f"[plan_usage] rate limited (429); asked again in {round(_cache['wait_until'] - now)} s",
                      file=sys.stderr)
            else:
                problem = f"Anthropic answered {status}."
                _failed(problem, now)
        except (httpx.HTTPError, ValueError) as exc:
            problem = f"Could not reach Anthropic ({type(exc).__name__})."
            _failed(problem, now)
        return _without(plan, problem, now)


def _when(text):
    try:
        moment = datetime.fromisoformat(text).astimezone()
    except ValueError:
        return text
    return moment.strftime("%a %d %b %H:%M")


def _passed(text, now):
    try:
        return datetime.fromisoformat(text).timestamp() <= now
    except ValueError:
        return False


def describe(usage, now=None):
    """Plain lines for her, Discord or the page."""
    if not usage["ok"]:
        return "Claude plan usage: unknown. " + usage["note"]
    now = now or time.time()
    stale = bool(usage.get("stale"))
    plan = f" ({usage['plan']} plan)" if usage["plan"] else ""
    if stale:
        read = datetime.fromtimestamp(usage["at"]).strftime("%a %d %b %H:%M")
        plan += f", as last read {_ago(now - usage['at'])} ({read})"
    last = [f"- no newer figures: {usage['note']}"] if stale and usage.get("note") else []
    if not usage["windows"]:
        return "\n".join([f"Claude plan usage{plan}: no limit is being counted right now (5-hour, weekly or "
                          "per-model weekly)."] + last)[:1900]
    lines = [f"Claude plan usage{plan}:"]
    counted = {window["name"] for window in usage["windows"]}
    # Anthropic leaves a window out while nothing is counted against it.
    lines += [f"- {name}: nothing counted right now" for name in ("5-hour", "weekly") if name not in counted]
    for window in usage["windows"]:
        used = round(window["percent"])
        if stale and window["resets_at"] and _passed(window["resets_at"], now):
            lines.append(f"- {window['name']}: was {used}% used; it has reset since ({_when(window['resets_at'])})")
            continue
        reset = f", resets {_when(window['resets_at'])}" if window["resets_at"] else ""
        lines.append(f"- {window['name']}: {used}% used, {max(0, 100 - used)}% left{reset}")
    if not any(window.get("model") for window in usage["windows"]):
        lines.append("- per-model weekly limit: Anthropic's usage answer does not list one right now")
    return "\n".join(lines + last)[:1900]
