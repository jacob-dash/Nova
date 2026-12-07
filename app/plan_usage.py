"""How much of the Claude subscription is left, read the way Claude Code reads
it: one GET to Anthropic's usage endpoint with the sign-in Claude Code keeps in
~/.claude/.credentials.json.

The token is only read from that file and sent to api.anthropic.com. It is
never logged, returned, stored or refreshed here (refreshing would rotate
Claude Code's own sign-in); when it has expired the answer says to open Claude
Code once. Answers are kept for five minutes.

Three kinds of limit are reported: the 5-hour one, the weekly one for all
models, and any weekly one that counts a single model (on Max: Fable)."""
import json
import os
import time
from datetime import datetime
from pathlib import Path

import httpx

URL = "https://api.anthropic.com/api/oauth/usage"
CREDENTIALS = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / ".credentials.json"
KEEP = 300
NAMES = {"five_hour": "5-hour", "seven_day": "weekly", "seven_day_opus": "weekly Opus",
         "seven_day_sonnet": "weekly Sonnet"}
_cache = {"at": 0.0, "value": None}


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


async def claude(fresh=False):
    """{"ok": bool, "plan": str, "windows": [...], "limits": [...], "note": str}.
    "limits" (see limits()) is only there on an answer that was read."""
    if not fresh and _cache["value"] is not None and time.time() - _cache["at"] < KEEP:
        return _cache["value"]
    token, plan, problem = _token()
    if not token:
        value = dict(ok=False, plan=plan, windows=[], note=problem or "No Claude Code sign-in was found.")
    else:
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                response = await client.get(URL, headers={"Authorization": f"Bearer {token}",
                                                          "anthropic-beta": "oauth-2025-04-20",
                                                          "User-Agent": "nova-plan-usage"})
            if response.status_code == 401:
                value = dict(ok=False, plan=plan, windows=[],
                             note="Anthropic refused the sign-in. Open Claude Code once and this works again.")
            elif response.status_code != 200:
                value = dict(ok=False, plan=plan, windows=[], note=f"Anthropic answered {response.status_code}.")
            else:
                data = response.json()
                value = dict(ok=True, plan=plan, windows=parse(data), limits=limits(data), note="")
        except (httpx.HTTPError, ValueError) as exc:
            value = dict(ok=False, plan=plan, windows=[], note=f"Could not reach Anthropic ({type(exc).__name__}).")
    _cache.update(at=time.time(), value=value)
    return value


def _when(text):
    try:
        moment = datetime.fromisoformat(text).astimezone()
    except ValueError:
        return text
    return moment.strftime("%a %d %b %H:%M")


def describe(usage):
    """Plain lines for her, Discord or the page."""
    if not usage["ok"]:
        return "Claude plan usage: unknown. " + usage["note"]
    plan = f" ({usage['plan']} plan)" if usage["plan"] else ""
    if not usage["windows"]:
        return f"Claude plan usage{plan}: no limit is being counted right now (5-hour, weekly or per-model weekly)."
    lines = [f"Claude plan usage{plan}:"]
    counted = {window["name"] for window in usage["windows"]}
    # Anthropic leaves a window out while nothing is counted against it.
    lines += [f"- {name}: nothing counted right now" for name in ("5-hour", "weekly") if name not in counted]
    for window in usage["windows"]:
        reset = f", resets {_when(window['resets_at'])}" if window["resets_at"] else ""
        used = round(window["percent"])
        lines.append(f"- {window['name']}: {used}% used, {max(0, 100 - used)}% left{reset}")
    if not any(window.get("model") for window in usage["windows"]):
        lines.append("- per-model weekly limit: Anthropic's usage answer does not list one right now")
    return "\n".join(lines)[:1900]
