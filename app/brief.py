"""The morning brief: one screen, at /brief, with what the user wants to know
at the start of the day. Built to fill a 4K monitor without scrolling.

    Coding agents   what changed in T3 Code since the user's last brief: what
                    needs them (waiting, failed), what finished with the gist of
                    what the agent did, and what is still working
    Today           holidays, the calendar, reminders and anime airing today
    Weather         home ("brief_city"), or where the PC's IP says it is when
                    that is far from home ("brief_location": auto|home|ip)
    Inbox           new mail since the last brief: Gmail's Important and
                    account/security mail in full, the rest counted by sender
    World news      NewsMap's own written news brief (its daily digest)
    Markets         the Market Wall, when it is running
    Flights         the best confirmed fares from Flights, when it is running,
                    and whether each changed since yesterday

Nothing here calls a language model: every part reads a local source or a
free public one, so building the brief costs no tokens. Each part is optional:
a source that is switched off (disabled_tools), not running or not set up is
shown as such and never stops the rest.

"Since your last brief" is kept in data/brief_seen.json. A visit counts when the
page is opened or `!brief` is asked for (not when the page refreshes itself);
visits less than two hours apart are one sitting, so reopening the page does
not wipe out what was new. The brief itself is kept for five minutes."""
import asyncio
import inspect
import json
import math
import os
import re
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import httpx
from fastapi import APIRouter, Body
from fastapi.responses import FileResponse, JSONResponse

from . import newsmap, t3, toolkit
from .sphere_kit import write_json

ROOT = Path(__file__).resolve().parent.parent
KEEP_SECONDS = 300
SECTION_TIMEOUT = 45
SITTING_SECONDS = 2 * 3600       # visits closer than this are the same sitting
FIRST_LOOK_HOURS = 18            # "since" when there has never been a brief
MAX_LOOKBACK_HOURS = 72
AWAY_KM = 60                     # IP location this far from home: show the weather there
BAD = {"failed", "interrupted", "cancelled", "rolled_back"}
QUIET = {"idle"} | t3.FINISHED
_cache = {"brief": None}
_building = None
_gists = {}                      # (thread id, updatedAt) -> one line of what the agent did
_place = {}                      # cached locations


class Skip(Exception):
    """This part has nothing to show and is left out, with a reason."""


# ---------------------------------------------------------------- helpers ----
def _data(name):
    return toolkit.ctx.data_dir / name


def _disabled(name: str) -> bool:
    return name in {str(d).lower().removesuffix(".py") for d in toolkit.ctx.cfg.get("disabled_tools", [])}


def _plugin_globals(tool: str) -> dict:
    entry = toolkit.registry.get(tool)
    if not entry:
        raise Skip(f"{tool} is switched off")
    return entry.handler.__globals__


async def _tool(name: str, args: dict) -> str:
    entry = toolkit.registry.get(name)
    if not entry:
        raise Skip(f"{name} is switched off")
    if inspect.iscoroutinefunction(entry.handler):
        return str(await entry.handler(args, toolkit.ctx))
    return str(await asyncio.to_thread(entry.handler, args, toolkit.ctx))


def _when(iso) -> float:
    try:
        return datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _ago(stamp: float) -> str:
    minutes = (time.time() - stamp) / 60
    if minutes < 60:
        return f"{max(1, round(minutes))}m ago"
    return f"{round(minutes / 60)}h ago" if minutes < 48 * 60 else f"{round(minutes / 1440)}d ago"


def _clock(stamp: float) -> str:
    moment = datetime.fromtimestamp(stamp)
    day = "" if moment.date() == date.today() else (
        "yesterday " if moment.date() == date.today() - timedelta(days=1) else moment.strftime("%a "))
    return day + moment.strftime("%I:%M %p").lstrip("0")


def _plain(text: str) -> str:
    """Markdown down to one plain line."""
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"[*_`#>]+", "", text)
    return " ".join(text.split())


def _gist(text: str, limit: int = 170) -> str:
    text = _plain(text)
    for lead in ("Done.", "Done!", "Yes.", "Okay.", "OK.", "All set.", "Finished."):
        if text.startswith(lead) and len(text) > len(lead) + 20:
            text = text[len(lead):].strip()
    first = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0]
    text = first if 40 <= len(first) <= limit else text
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "…"


# ---------------------------------------------------------- since when ----
def _since(view: bool) -> float:
    """The start of 'since your last brief'. A view starts a new sitting when
    the last one was long enough ago."""
    now = time.time()
    try:
        seen = json.loads(_data("brief_seen.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        seen = {}
    previous, current = seen.get("previous"), seen.get("current")
    if view:
        if not current or now - current > SITTING_SECONDS:
            previous = current
        current = now
        write_json(_data("brief_seen.json"), {"previous": previous, "current": current})
    since = previous or now - FIRST_LOOK_HOURS * 3600
    return max(since, now - MAX_LOOKBACK_HOURS * 3600)


# --------------------------------------------------------------- agents ----
def _title(title) -> str:
    """Thread titles made from a spoken request carry its framing; keep the request."""
    title = str(title or "").strip() or "(untitled)"
    title = re.sub(r"^.{0,40}?\(voice input[^)]*\):?\s*", "", title)
    title = title.strip(' "“”')
    return (title[:1].upper() + title[1:]) if title else "(untitled)"


async def _agent_gist(thread: dict) -> str:
    key = (thread["threadId"], thread.get("updatedAt"))
    if key in _gists:
        return _gists[key]
    try:
        detail = await t3.thread_detail(thread["threadId"], messages=3)
        said = next((m.get("text") for m in reversed(detail.get("messages") or [])
                     if m.get("role") == "assistant" and str(m.get("text") or "").strip()), "")
    except Exception:
        said = ""
    if len(_gists) >= 500:   # one entry per thread and change: drop the oldest half, never grow for good
        for old in list(_gists)[:250]:
            del _gists[old]
    _gists[key] = _gist(said) if said else ""
    return _gists[key]


async def agents(since: float):
    threads, problems = await t3.all_threads()
    try:
        seen = json.loads(_data("agent_watch.json").read_text(encoding="utf-8")).get("seen", {})
    except (OSError, ValueError, AttributeError):
        seen = {}
    fresh = [t for t in threads if _when(t.get("updatedAt")) >= since]
    working = [t for t in threads if (t.get("status") or "") not in QUIET]
    waiting = [t for t in working if (seen.get(t["threadId"]) or {}).get("asked")]
    failed = [t for t in fresh if t.get("status") in BAD]
    finished = [t for t in fresh if t.get("status") == "completed"]
    started = [t for t in threads if _when(t.get("createdAt")) >= since]
    order = lambda t: t.get("updatedAt") or ""
    failed.sort(key=order, reverse=True)
    finished.sort(key=order, reverse=True)
    earlier = []
    if not (failed or finished or working):
        earlier = sorted((t for t in threads if t.get("status") == "completed"), key=order, reverse=True)[:4]
    show_done, show_failed = finished[:9], failed[:5]
    gists = await asyncio.gather(*(_agent_gist(t) for t in show_done + show_failed + earlier))
    gist_of = {t["threadId"]: g for t, g in zip(show_done + show_failed + earlier, gists)}

    def card(t, why=""):
        return {"title": _title(t.get("title")), "project": t.get("project") or "", "link": t.get("link") or "",
                "ago": _ago(_when(t.get("updatedAt"))), "why": why, "gist": gist_of.get(t["threadId"], "")}

    projects = sorted({t.get("project") for t in fresh if t.get("project")})
    return {
        "counts": {"finished": len(finished), "failed": len(failed), "waiting": len(waiting),
                   "working": len(working), "started": len(started)},
        "projects": projects[:8],
        "needs": [card(t, "waiting on you") for t in waiting] + [card(t, t.get("status")) for t in show_failed],
        "done": [card(t) for t in show_done],
        "more_done": max(0, len(finished) - len(show_done)),
        "working": [card(t, "working") for t in working if t not in waiting][:6],
        "earlier": [card(t) for t in earlier],
        "problems": len(problems),
    }


# ---------------------------------------------------------------- today ----
HOLIDAY_ICONS = (("thanksgiving", "🦃"), ("christmas", "🎄"), ("new year", "🎆"), ("halloween", "🎃"),
                 ("independence", "🎆"), ("valentine", "💝"), ("easter", "🐣"), ("patrick", "☘️"),
                 ("mother", "💐"), ("father", "👔"), ("memorial", "🇺🇸"), ("veterans", "🇺🇸"), ("labor", "🛠️"),
                 ("black friday", "🛍️"), ("hanukkah", "🕎"), ("birthday", "🎂"))


IMPORTANT = re.compile(r"\b(interview|appointment|doctor|dentist|meeting|flight|deadline|exam|court|call with)\b", re.I)


def _all_reminders() -> list[dict]:
    """Every pending reminder, from both places they are kept: Nova's own
    (data/reminders.json, set by talking to her) and the Discord bridge's
    (!remind, in %LOCALAPPDATA%\\waifu\\discord-bridge\\reminders.json, due in
    milliseconds). Each as {"due": seconds, "text", "via"}; Nova's own also carry
    their "id", which is what cancelling one takes."""
    found = []
    try:
        for item in json.loads(_data("reminders.json").read_text(encoding="utf-8")):
            if isinstance(item, dict) and isinstance(item.get("due"), (int, float)):
                found.append({"due": float(item["due"]), "text": str(item.get("text") or ""), "via": "Nova", "repeat": item.get("repeat") or "",
                              "id": item.get("id")})
    except (OSError, ValueError, TypeError):
        pass
    bridge = Path(toolkit.ctx.cfg.get("discord_reminders_file") or
                  Path(os.environ.get("LOCALAPPDATA", Path.home())) / "waifu" / "discord-bridge" / "reminders.json")
    try:
        for item in json.loads(bridge.read_text(encoding="utf-8")):
            if isinstance(item, dict) and isinstance(item.get("due"), (int, float)):
                found.append({"due": float(item["due"]) / 1000, "text": str(item.get("text") or ""), "via": "Discord"})
    except (OSError, ValueError, TypeError):
        pass
    return sorted(found, key=lambda r: r["due"])


def _start_of(span: str) -> float:
    """When an event in today's calendar starts, for ordering it among the
    reminders. All-day events sort first."""
    try:
        clock = datetime.strptime(span.split(" to ")[0].strip(), "%I:%M %p").time()
    except ValueError:
        return 0.0
    return datetime.combine(date.today(), clock).timestamp()


def _calendar_lines(text: str):
    """check_calendar's lines as (day, span, title, place, calendar, is holiday)."""
    for line in text.splitlines():
        if not line.startswith("- "):
            continue
        item = line[2:].strip()
        day = item[:3] if re.match(r"^\w{3} \w{3} \d{2}, ", item) else ""
        item = re.sub(r"^\w{3} \w{3} \d{2}, ", "", item)
        calendar = ""
        found = re.search(r"\s*\[([^\]]+)\]$", item)
        if found:
            calendar, item = found.group(1), item[:found.start()]
        span, _, title = item.partition(": ")
        place = ""
        at = re.search(r"\s*\(at ([^)]+)\)$", title)
        if at:
            place, title = at.group(1), title[:at.start()]
        holiday = "holiday" in calendar.lower() or ("all day" in span and "birthday" in title.lower())
        yield day, span, title, place, calendar, holiday


async def today(since: float):
    out = {"holidays": [], "events": [], "reminders": [], "anime": [], "upcoming": [], "notes": []}
    try:
        text = await _tool("check_calendar", {"days": 1})
        for _day, span, title, place, calendar, holiday in _calendar_lines(text):
            if holiday:
                icon = next((i for word, i in HOLIDAY_ICONS if word in title.lower()), "🎉")
                out["holidays"].append({"name": title, "icon": icon})
            else:
                out["events"].append({"time": span, "title": title, "place": place, "calendar": calendar,
                                      "at": _start_of(span)})
        ahead = await _tool("check_calendar", {"days": 3, "start": (date.today() + timedelta(days=1)).isoformat()})
        for day, span, title, place, calendar, holiday in _calendar_lines(ahead):
            icon = next((i for word, i in HOLIDAY_ICONS if word in title.lower()), "🎉") if holiday else ""
            ahead_day = next((date.today() + timedelta(days=n) for n in range(1, 5)
                              if (date.today() + timedelta(days=n)).strftime("%a") == day), date.today())
            starts = _start_of(span)
            at = (datetime.combine(ahead_day, datetime.fromtimestamp(starts).time()) if starts
                  else datetime.combine(ahead_day, datetime.min.time())).timestamp()
            out["upcoming"].append({"day": day, "time": "" if "all day" in span else span.split(" to ")[0],
                                    "title": title, "icon": icon, "at": at})
        out["upcoming"] = out["upcoming"][:8]
    except Skip:
        pass
    except Exception as e:
        out["notes"].append(f"Calendar unavailable: {str(e)[:100]}")
    end = datetime.combine(date.today() + timedelta(days=1), datetime.min.time()).timestamp()
    horizon = end + 3 * 86400
    for item in _all_reminders():
        flag = bool(IMPORTANT.search(item["text"]))
        if item["due"] < end:
            out["reminders"].append({"time": _clock(item["due"]), "text": item["text"], "at": item["due"],
                                     "late": item["due"] < time.time(), "important": flag, "via": item["via"]})
        elif item["due"] < horizon:
            moment = datetime.fromtimestamp(item["due"])
            out["upcoming"].append({"day": moment.strftime("%a"), "time": moment.strftime("%I:%M %p").lstrip("0"),
                                    "title": item["text"], "icon": "", "at": item["due"], "important": flag})
    out["upcoming"].sort(key=lambda u: u.get("at") or 0)
    if not _disabled("newsmap_anime_list"):
        try:
            lists = await newsmap._anime_lists(toolkit.ctx.cfg)
            midnight = datetime.combine(date.today() + timedelta(days=1), datetime.min.time()).timestamp()
            start = datetime.combine(date.today(), datetime.min.time()).timestamp()
            for entry in (e for l in lists for e in l.get("entries") or [] if e.get("media")):
                upcoming = entry["media"].get("nextAiringEpisode") or {}
                if entry.get("status") in ("CURRENT", "REPEATING") and start <= upcoming.get("airingAt", 0) < midnight:
                    titles = entry["media"]["title"]
                    out["anime"].append({"title": titles.get("english") or titles.get("romaji") or "?",
                                         "episode": upcoming.get("episode"), "time": _clock(upcoming["airingAt"])})
            out["anime"].sort(key=lambda a: a["time"])
        except Exception as e:
            out["notes"].append(f"Anime list unavailable: {str(e)[:100]}")
    return out


# -------------------------------------------------------------- weather ----
GEOCODE = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST = "https://api.open-meteo.com/v1/forecast"
SKY_ICONS = {0: "☀️", 1: "🌤️", 2: "⛅", 3: "☁️", 45: "🌫️", 48: "🌫️"}


def _icon(code) -> str:
    code = int(code or 0)
    if code in SKY_ICONS:
        return SKY_ICONS[code]
    if code >= 95:
        return "⛈️"
    if code in (71, 73, 75, 77, 85, 86):
        return "🌨️"
    return "🌧️" if code >= 51 else "☁️"


def _km(a, b) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 6371 * 2 * math.asin(math.sqrt(h))


async def _home(http, city: str):
    if _place.get("home", (None,))[0] == city:
        return _place["home"][1]
    name, _, region = (p.strip() for p in city.partition(","))
    found = (await http.get(GEOCODE, params={"name": name, "count": 10, "language": "en"})).json().get("results") or []
    pick = next((p for p in found if region and region.lower() in " ".join(
        str(p.get(k) or "") for k in ("admin1", "country", "country_code")).lower()), found[0] if found else None)
    if not pick:
        raise RuntimeError(f'"{city}" was not found; check brief_city in config.json')
    place = {"name": pick["name"], "region": pick.get("admin1") or pick.get("country") or "",
             "lat": pick["latitude"], "lon": pick["longitude"], "source": "home"}
    _place["home"] = (city, place)
    return place


async def _ip_place(http):
    if _place.get("ip") and time.time() - _place["ip"][0] < 3600:
        return _place["ip"][1]
    found = (await http.get("https://ipwho.is/", params={"fields": "success,city,region,latitude,longitude"})).json()
    place = None
    if found.get("success", True) and found.get("latitude") is not None:
        place = {"name": found.get("city") or "here", "region": found.get("region") or "",
                 "lat": found["latitude"], "lon": found["longitude"], "source": "ip"}
    _place["ip"] = (time.time(), place)
    return place


async def weather(since: float):
    cfg = toolkit.ctx.cfg
    mode = str(cfg.get("brief_location") or "auto").lower()
    city = str(cfg.get("brief_city") or "").strip()
    async with httpx.AsyncClient(timeout=12) as http:
        home = await _home(http, city) if city else None
        place = home
        if mode in ("auto", "ip") and not _disabled("network_info"):
            try:
                here = await _ip_place(http)
            except (httpx.HTTPError, ValueError):
                here = None
            if here and (mode == "ip" or not home or _km((home["lat"], home["lon"]), (here["lat"], here["lon"])) > AWAY_KM):
                place = here
        if not place:
            raise Skip('Set "brief_city" in config.json for the weather')
        data = (await http.get(FORECAST, params={
            "latitude": place["lat"], "longitude": place["lon"],
            "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m,relative_humidity_2m,is_day",
            "hourly": "temperature_2m,precipitation_probability,weather_code,is_day",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max,sunrise,sunset",
            "temperature_unit": "fahrenheit", "wind_speed_unit": "mph", "timezone": "auto", "forecast_days": 4,
        })).json()
    sky = _plugin_globals("get_weather").get("CONDITIONS", {}) if "get_weather" in toolkit.registry else {}
    now, hourly, daily = data["current"], data["hourly"], data["daily"]
    current_hour = now["time"][:13]
    start = next((i for i, t in enumerate(hourly["time"]) if t[:13] >= current_hour), 0)
    hours = [{"time": datetime.fromisoformat(hourly["time"][i]).strftime("%I %p").lstrip("0"),
              "temp": round(hourly["temperature_2m"][i]), "rain": hourly["precipitation_probability"][i],
              "icon": _icon(hourly["weather_code"][i]), "code": hourly["weather_code"][i],
              "day": bool(hourly["is_day"][i])}
             for i in range(start + 1, min(start + 25, len(hourly["time"])), 3)]
    days = [{"name": "Today" if i == 0 else datetime.fromisoformat(d).strftime("%a"),
             "hi": round(daily["temperature_2m_max"][i]), "lo": round(daily["temperature_2m_min"][i]),
             "rain": daily["precipitation_probability_max"][i], "icon": _icon(daily["weather_code"][i]),
             "code": daily["weather_code"][i],
             "sky": sky.get(daily["weather_code"][i], "")} for i, d in enumerate(daily["time"])]
    clock = lambda iso: datetime.fromisoformat(iso).strftime("%I:%M %p").lstrip("0")
    return {
        "place": f"{place['name']}, {place['region']}".strip(", "), "source": place["source"],
        "now": {"temp": round(now["temperature_2m"]), "feels": round(now["apparent_temperature"]),
                "sky": sky.get(now["weather_code"], ""), "icon": _icon(now["weather_code"]),
                "code": now["weather_code"], "day": bool(now.get("is_day", 1)),
                "wind": round(now["wind_speed_10m"]), "humidity": round(now["relative_humidity_2m"])},
        "sun": {"rise": clock(daily["sunrise"][0]), "set": clock(daily["sunset"][0])},
        "hours": hours, "days": days,
    }


# ---------------------------------------------------------------- inbox ----
URGENT = re.compile(r"\b(security|sign[- ]?in|password|verify|verification|oauth|suspicious|login|2fa|"
                    r"invoice|payment|receipt|refund|order|shipped|delivered|renew|expir\w*|due|overdue|"
                    r"interview|offer|appointment|confirm\w*)\b", re.I)
MARKETING = re.compile(r"(newsletter|marketing|promo|deals|offers|digest|jobs|alerts?@|lensa|indeed|arcamax)", re.I)
BULK = re.compile(r"(no-?reply|noreply|newsletter|digest|notifications?@|news@|marketing|promo|mailer)", re.I)


async def inbox(since: float):
    if "check_email" not in toolkit.registry:
        raise Skip("check_email is switched off")
    open_db = _plugin_globals("check_email")["_open"]

    def read():
        start = min(max(since, time.time() - 48 * 3600), time.time() - 12 * 3600)
        db = open_db(toolkit.ctx)
        try:
            inbox_ids = "SELECT id FROM Label WHERE role = 'inbox' UNION SELECT id FROM Folder WHERE role = 'inbox'"
            important = {r[0] for r in db.execute(
                "SELECT tc.id FROM ThreadCategory tc JOIN Label l ON l.id = tc.value "
                "WHERE l.role IN ('important', 'starred') AND tc.lastMessageReceivedTimestamp >= ?", (start,))}
            accounts = {aid: email for aid, email in db.execute("SELECT accountId, email_address FROM Account")}
            rows = db.execute(
                "SELECT t.id, t.subject, t.snippet, t.unread, tc.lastMessageReceivedTimestamp, t.gThrId, t.accountId FROM ThreadCategory tc "
                f"JOIN Thread t ON t.id = tc.id WHERE tc.value IN ({inbox_ids}) AND tc.lastMessageReceivedTimestamp >= ? "
                "GROUP BY t.id ORDER BY tc.lastMessageReceivedTimestamp DESC LIMIT 400", (start,)).fetchall()
            mail = []
            for tid, subject, snippet, unread, stamp, gthr, account in rows:
                row = db.execute("SELECT data FROM Message WHERE threadId = ? AND draft = 0 ORDER BY date DESC LIMIT 1",
                                 (tid,)).fetchone()
                try:
                    who = (json.loads(row[0]).get("from") or [{}])[0]
                except (TypeError, ValueError, IndexError):
                    who = {}
                mail.append({"id": tid, "subject": (subject or "(no subject)").strip(),
                             "snippet": " ".join((snippet or "").split())[:140], "unread": bool(unread), "at": stamp,
                             "name": (who.get("name") or who.get("email") or "unknown").strip(),
                             "email": (who.get("email") or "").lower(), "gthr": gthr or "",
                             "account": accounts.get(account, "")})
        finally:
            db.close()
        return start, important, mail

    start, important, mail = await asyncio.to_thread(read)
    seen = _seen_mail()
    flagged, rest = [], []
    for m in mail:
        urgent = bool(URGENT.search(m["subject"]))
        if not m["unread"] or m["id"] in seen:
            rest.append(m)   # already read (or dismissed here): not worth a look any more
        elif m["id"] in important or (urgent and not MARKETING.search(m["email"] + " " + m["name"])):
            m["why"] = "important" if m["id"] in important else "account"
            flagged.append(m)
        else:
            rest.append(m)
    senders = {}
    for m in rest:   # newest first, so the first one seen is the latest
        entry = senders.setdefault(m["name"], {"name": m["name"], "count": 0, "subject": m["subject"], "when": _clock(m["at"])})
        entry["count"] += 1
    top = sorted(senders.values(), key=lambda e: -e["count"])
    return {
        "since": _clock(start), "total": len(mail), "unread": sum(m["unread"] for m in mail),
        "flagged": [{"id": m["id"], "from": m["name"], "subject": m["subject"], "snippet": m["snippet"],
                     "when": _clock(m["at"]), "why": m["why"], "unread": m["unread"]} for m in flagged[:7]],
        "more_flagged": max(0, len(flagged) - 7),
        "senders": top[:24],
        "other_senders": max(0, len(top) - 24),
        "bulk": sum(1 for m in rest if BULK.search(m["email"])),
    }


# ----------------------------------------------------------------- news ----
async def news(since: float):
    if _disabled("newsmap_news"):
        raise Skip("newsmap_news is switched off")
    reply = await newsmap._get(toolkit.ctx.cfg, "/api/digest", {})
    digest = (reply or {}).get("digest") or {}
    text = str(digest.get("text") or "").strip()
    if text:
        lead, bullets = [], []
        for line in text.splitlines():
            line = line.strip()
            if line.startswith(("- ", "* ", "• ")):
                bullets.append(line[2:].strip())
            elif line:
                lead.append(line)
        written = _when(digest.get("at"))
        latest = []
        try:
            events = (await newsmap._get(toolkit.ctx.cfg, "/api/events", {"hours": 24}))["events"]
            fresh = [e for e in events if _when(e.get("lastUpdate")) > written and (e.get("severity") or 0) >= 3]
            fresh.sort(key=lambda e: (e.get("severity") or 0, e.get("lastUpdate") or ""), reverse=True)
            latest = [{"headline": e.get("headline") or "", "place": e.get("country") or e.get("place") or "",
                       "severity": e.get("severity"), "ago": _ago(_when(e.get("lastUpdate")))} for e in fresh[:12]]
        except Exception:
            pass
        return {"kind": "digest", "lead": " ".join(lead), "bullets": bullets[:8],
                "written": _clock(written), "events": digest.get("events"), "latest": latest}
    # No digest written yet: the most severe headlines instead.
    events = (await newsmap._get(toolkit.ctx.cfg, "/api/events", {"hours": 12}))["events"]
    events.sort(key=lambda e: (e.get("severity") or 0, e.get("lastUpdate") or ""), reverse=True)
    return {"kind": "headlines", "lead": "", "written": "",
            "bullets": [f"**{e.get('country') or e.get('place') or 'World'}**: {e.get('headline')}" for e in events[:7]]}


# -------------------------------------------------------------- markets ----
async def markets(since: float):
    if "market_wall" not in toolkit.registry:
        raise Skip("market_wall is switched off")
    get = _plugin_globals("market_wall")["_get"]
    try:
        extras = await get(toolkit.ctx, "/api/extras")
        board = await get(toolkit.ctx, "/api/board")
    except (httpx.HTTPError, ValueError):
        raise Skip("The Market Wall is not running")
    num = lambda v: v if isinstance(v, (int, float)) else None
    strip = [{"label": e.get("label") or e.get("symbol"), "price": num(e.get("price")), "change": num(e.get("change"))}
             for e in extras.get("strip") or []]
    watch = [{"label": t.get("symbol"), "price": num(t.get("price")), "change": num(t.get("change"))}
             for t in board.get("tiles") or [] if "price" in t]
    movers = extras.get("movers") or {}
    pick = lambda k: [{"label": e.get("symbol"), "change": num(e.get("change"))} for e in (movers.get(k) or [])[:3]]
    breadth = extras.get("breadth") or {}
    return {"strip": strip, "watch": watch[:8], "gainers": pick("gainers"), "losers": pick("losers"),
            "breadth": {"up": breadth.get("up"), "of": breadth.get("of")} if breadth else None}


# -------------------------------------------------------------- flights ----
async def flights(since: float):
    """The best confirmed fares from Flights (plugins/flights.py) and whether
    each moved since yesterday."""
    if "flights" not in toolkit.registry:
        raise Skip("flights is switched off")
    plugin = _plugin_globals("flights")
    try:
        summary = await plugin["_get"](toolkit.ctx, "/api/summary")
        history = await plugin["_get"](toolkit.ctx, "/api/history")
    except (httpx.HTTPError, ValueError, plugin["SetupError"]):
        raise Skip("Flights is not running")
    if not isinstance(summary, dict):
        raise Skip("Flights is not running")
    fares = plugin["_fares"](summary, history, time.time())
    if not fares:
        raise Skip("Flights has no confirmed fare yet")
    watch = summary.get("watch") if isinstance(summary.get("watch"), dict) else {}
    return {"route": f"{watch.get('origin', '?')} to {watch.get('dest', '?')}",
            "fares": [dict(f, text=plugin["fare_line"](f)) for f in fares]}


SECTIONS = (
    ("agents", "Coding agents", agents),
    ("today", "Today", today),
    ("weather", "Weather", weather),
    ("inbox", "Inbox", inbox),
    ("news", "World news", news),
    ("markets", "Markets", markets),
    ("flights", "Flights", flights),
)


async def _run(key, title, fn, since):
    try:
        return key, {"title": title, **(await asyncio.wait_for(fn(since), SECTION_TIMEOUT))}
    except Skip as e:
        return key, {"title": title, "skipped": str(e)}
    except TimeoutError:
        return key, {"title": title, "error": "Took too long to answer."}
    except Exception as e:
        return key, {"title": title, "error": str(e)[:200] or type(e).__name__}


def _greeting() -> str:
    hour = datetime.now().hour
    if hour < 4:
        return "Up late"
    return "Good morning" if hour < 12 else "Good afternoon" if hour < 18 else "Good evening"


async def build(fresh: bool = False, view: bool = False) -> dict:
    """The brief, from the cache when it is recent enough. view: the user is
    looking at it now (page opened, !brief), which moves 'since last brief'."""
    global _building
    since = _since(view)
    cached = _cache["brief"]
    if cached is None:
        try:
            cached = _cache["brief"] = json.loads(_data("brief.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            cached = None
    if (not fresh and cached and cached.get("since") == since
            and time.time() - cached.get("generated", 0) < KEEP_SECONDS):
        return cached
    if _building is None or _building.done():   # two asks at once share one build
        _building = asyncio.ensure_future(asyncio.gather(*(_run(*s, since) for s in SECTIONS)))
    sections = dict(await asyncio.shield(_building))
    now = datetime.now()
    brief = {
        "generated": time.time(), "since": since, "since_label": _clock(since),
        "greeting": _greeting(), "date": f"{now:%A, %B} {now.day}",
        "name": toolkit.ctx.cfg.get("name", "Nova"), "sections": sections,
    }
    _cache["brief"] = brief
    write_json(_data("brief.json"), brief)
    return brief


# ------------------------------------------------------------ as text ----
def as_text(brief: dict, markdown: bool = False) -> str:
    """The brief as text: plain for her to talk about, or Discord markdown."""
    b = (lambda s: f"**{s}**") if markdown else (lambda s: s)
    s = brief["sections"]
    out = [b(f"{brief['greeting']}. {brief['date']}.") + f" Since your last brief ({brief['since_label']}):"]

    def head(key, extra=""):
        sec = s.get(key) or {}
        if sec.get("skipped"):
            return None
        out.append("")
        out.append(b(sec.get("title", key)) + (f" — {extra}" if extra else ""))
        if sec.get("error"):
            out.append(f"(unavailable: {sec['error']})")
            return None
        return sec

    a = head("agents")
    if a:
        c = a["counts"]
        out[-1] += " — " + (", ".join(f"{n} {k}" for k, n in (("waiting on you", c["waiting"]), ("failed", c["failed"]),
                            ("finished", c["finished"]), ("working", c["working"])) if n) or "quiet")
        for item in a["needs"]:
            out.append(f"⚠ {item['title']} [{item['project']}] — {item['why']}" + (f": {item['gist']}" if item["gist"] else ""))
        for item in a["done"]:
            out.append(f"✓ {item['title']} [{item['project']}]" + (f" — {item['gist']}" if item["gist"] else ""))
        if a["more_done"]:
            out.append(f"…and {a['more_done']} more finished")
        for item in a["working"]:
            out.append(f"⋯ {item['title']} [{item['project']}] working")
    t = head("today")
    if t:
        out += [f"{h['icon']} {h['name']}" for h in t["holidays"]]
        out += [f"• {e['time']}: {e['title']}" + (f" ({e['place']})" if e["place"] else "") for e in t["events"]]
        out += [f"• {r['time']}: {r['text']}" for r in t["reminders"]]
        out += [f"📺 {x['title']} ep {x['episode']} at {x['time']}" for x in t["anime"]]
        if not (t["holidays"] or t["events"] or t["reminders"] or t["anime"]):
            out.append("Nothing scheduled.")
    w = head("weather")
    if w:
        n, d = w["now"], w["days"][0]
        out.append(f"{w['place']}: {n['icon']} {n['temp']}°F, {n['sky']}, feels {n['feels']}°. "
                   f"Today {d['hi']}°/{d['lo']}°, {d['rain']}% rain.")
    i = head("inbox")
    if i:
        out[-1] += f" — {i['total']} new since {i['since']}"
        out += [f"✉ {m['from']}: {m['subject']}" for m in i["flagged"]]
        if i["senders"]:
            out.append("Also: " + ", ".join(f"{x['name']} ({x['count']})" for x in i["senders"][:6]))
    n = head("news")
    if n:
        if n.get("lead"):
            out.append(n["lead"] if markdown else _plain(n["lead"]))
        out += [f"• {x if markdown else _plain(x)}" for x in n["bullets"]]
    m = head("markets")
    if m:
        pct = lambda v: f"{v:+.2f}%" if isinstance(v, (int, float)) else "n/a"
        out.append(", ".join(f"{x['label']} {pct(x['change'])}" for x in m["strip"][:6]))
    f = head("flights")
    if f:
        out.append(f"{f['route']}: " + ", ".join(x["text"] for x in f["fares"]))
    return "\n".join(out)


# ------------------------------------------------------------ mail popup ----
def _seen_mail() -> set:
    try:
        return set(json.loads(_data("brief_mail_seen.json").read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return set()


def _shown_mail() -> set:
    """Thread ids the current brief lists as worth a look: the only mail the
    popup will open, so the endpoint is not a way to read the whole mailbox."""
    brief = _cache.get("brief") or {}
    return {m.get("id") for m in ((brief.get("sections") or {}).get("inbox") or {}).get("flagged", [])}


SCRIPTY = re.compile(r"<(script|iframe|object|embed|form|link|meta|base)\b[^>]*>.*?</\1\s*>|<(script|iframe|object|embed|form|link|meta|base)\b[^>]*/?>", re.I | re.S)
HANDLERS = re.compile(r"\s(on\w+|formaction)\s*=\s*(\"[^\"]*\"|'[^']*'|[^\s>]+)", re.I)
JS_URLS = re.compile(r"(href|src)\s*=\s*([\"']?)\s*javascript:[^\"'>\s]*\2", re.I)


def _clean_html(html: str) -> str:
    """Belt and braces: the page shows this in a sandboxed frame with no
    scripts and no network, and it is stripped of active content here too."""
    html = SCRIPTY.sub("", html)
    html = HANDLERS.sub("", html)
    return JS_URLS.sub(r'\1="#"', html)


def read_mail(thread_id: str) -> dict:
    if thread_id not in _shown_mail():
        raise KeyError("That message is not on the brief.")
    open_db = _plugin_globals("check_email")["_open"]
    db = open_db(toolkit.ctx)
    try:
        row = db.execute("SELECT id, data, gThrId, accountId FROM Message WHERE threadId = ? AND draft = 0 "
                         "ORDER BY date DESC LIMIT 1", (thread_id,)).fetchone()
        if not row:
            raise KeyError("Mailspring has no message in that thread.")
        message_id, data, gthr, account = row
        if not gthr:   # Mailspring keeps Gmail's thread id on the thread, not always on each message
            gthr = (db.execute("SELECT gThrId FROM Thread WHERE id = ?", (thread_id,)).fetchone() or [""])[0]
        body =db.execute("SELECT value FROM MessageBody WHERE id = ?", (message_id,)).fetchone()
        email = (db.execute("SELECT email_address FROM Account WHERE accountId = ?", (account,)).fetchone() or [""])[0]
    finally:
        db.close()
    meta = json.loads(data)
    people = lambda key: ", ".join(
        (p.get("name") or p.get("email") or "") + (f" <{p['email']}>" if p.get("name") and p.get("email") else "")
        for p in meta.get(key) or [])
    html = (body[0] if body else "") or ""
    gmail = ""
    if gthr and str(gthr).isdigit():
        gmail = f"https://mail.google.com/mail/?authuser={email}#all/{int(gthr):x}"
    return {
        "subject": meta.get("subject") or "(no subject)", "from": people("from"), "to": people("to"),
        "cc": people("cc"), "when": _clock(float(meta.get("date") or 0)),
        "html": _clean_html(html) if "<" in html[:2000] else "",
        "text": "" if "<" in html[:2000] else html, "snippet": meta.get("snippet") or "",
        "gmail": gmail, "attachments": [f.get("filename") for f in meta.get("files") or [] if f.get("filename")],
    }


async def schedule(start: date, days: int = 42):
    """Read the brief's sources without building a brief or marking it viewed."""
    end = start + timedelta(days=days)
    floor = datetime.combine(start, datetime.min.time()).timestamp()
    ceiling = datetime.combine(end, datetime.min.time()).timestamp()
    events, notes = [], []
    try:
        # Daily reads avoid the calendar tool's per-call display cap hiding later days.
        for offset in range(days):
            day = start + timedelta(days=offset)
            text = await _tool("check_calendar", {"days": 1, "start": day.isoformat()})
            if text.startswith("Error:"):
                notes.append(text)
                break
            if "... and " in text:
                notes.append(f"{day.isoformat()}: the calendar has more events than can be shown.")
            for _day, span, title, place, calendar, holiday in _calendar_lines(text):
                all_day = span.startswith("all day")
                moment = datetime.combine(day, datetime.min.time())
                if not all_day:
                    try:
                        clock = datetime.strptime(span.split(" to ")[0], "%I:%M %p").time()
                        moment = datetime.combine(day, clock)
                    except ValueError:
                        notes.append(f"Could not read the time for {title}.")
                        continue
                events.append({"title": title, "at": moment.timestamp(), "date": day.isoformat(),
                               "time": span, "allDay": all_day, "place": place,
                               "source": calendar or "Calendar", "kind": "holiday" if holiday else "event"})
    except Skip as e:
        notes.append(str(e))
    except Exception:
        notes.append("Calendar unavailable. Reminders are still shown.")
    repeats = {"hourly": timedelta(hours=1), "daily": timedelta(days=1), "weekly": timedelta(weeks=1)}
    for item in _all_reminders():
        due = item["due"]
        def row(at, projected=False):
            moment = datetime.fromtimestamp(at)
            return {"title": item["text"], "at": at, "date": moment.date().isoformat(),
                    "time": _clock(at), "allDay": False, "source": item["via"], "kind": "reminder",
                    "repeat": item.get("repeat", ""), "projected": projected, "late": at < time.time(),
                    "id": item.get("id")}
        if due < ceiling:
            events.append(row(due))
        step = repeats.get(item.get("repeat"))
        if step:
            moment = datetime.fromtimestamp(due)
            # A reminder can be held while the user is away. Project its future cadence.
            if moment.timestamp() < floor:
                moment += step * max(0, int((datetime.fromtimestamp(floor) - moment) / step) - 1)
            for _ in range(1100):
                moment += step
                at = moment.timestamp()
                if at >= ceiling:
                    break
                if at >= floor and at > due:
                    events.append(row(at, True))
    # writes: what a page showing this may change. The calendar itself is read-only (check_calendar reads
    # Mailspring's database and has no way to add an event); Nova's own reminders can be set and cancelled.
    return {"events": sorted(events, key=lambda e: e["at"]), "notes": notes,
            "generated": time.time(), "start": start.isoformat(), "days": days,
            "writes": {"calendar": False, "reminders": "set_reminder" in toolkit.registry}}


def make_router():
    router = APIRouter()

    @router.get("/api/schedule")
    async def schedule_data(start: str = "", days: int = 42):
        try:
            first = date.fromisoformat(start) if start else date.today()
            return await schedule(first, max(1, min(42, days)))
        except ValueError:
            return JSONResponse({"error": "Invalid start date"}, status_code=400)

    @router.post("/api/schedule/reminders")
    async def add_reminder(body: dict = Body(...)):
        """A reminder set from a schedule page (NewsMap's, after the owner confirmed it there). It goes
        through set_reminder itself, so its rules and its lock on the list are the same as when she sets one."""
        args = {"text": " ".join(str(body.get("text") or "").split())[:300], "at": str(body.get("at") or "").strip()[:16],
                "repeat": str(body.get("repeat") or "").strip()[:10]}
        try:
            said = await _tool("set_reminder", args)
        except Skip as e:
            return JSONResponse({"error": str(e)}, status_code=503)
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        if said.startswith("Error:"):
            return JSONResponse({"error": said[6:].strip()}, status_code=400)
        return {"ok": True, "message": said}

    @router.delete("/api/schedule/reminders/{reminder_id}")
    async def remove_reminder(reminder_id: int):
        """Cancel one of Nova's own reminders by its id (the "id" on a schedule row)."""
        try:
            said = await _tool("cancel_reminder", {"reminder_id": reminder_id})
        except Skip as e:
            return JSONResponse({"error": str(e)}, status_code=503)
        if said != "Cancelled.":
            return JSONResponse({"error": said}, status_code=404)
        return {"ok": True}

    @router.get("/api/brief/mail/{thread_id}")
    async def mail(thread_id: str):
        try:
            return await asyncio.to_thread(read_mail, thread_id)
        except KeyError as e:
            return JSONResponse({"error": str(e).strip("'\"")}, status_code=404)

    @router.post("/api/brief/mail/{thread_id}/seen")
    async def mail_seen(thread_id: str):
        """Hide one message from the brief's "worth a look" (the mailbox is not changed)."""
        thread_id = thread_id[:200]
        try:   # oldest first, so the newest 500 are the ones kept
            order = json.loads(_data("brief_mail_seen.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            order = []
        order = [str(i) for i in order if str(i) != thread_id] if isinstance(order, list) else []
        order.append(thread_id)
        write_json(_data("brief_mail_seen.json"), order[-500:])
        brief = _cache.get("brief")
        if brief and (brief.get("sections") or {}).get("inbox", {}).get("flagged"):
            box = brief["sections"]["inbox"]
            box["flagged"] = [m for m in box["flagged"] if m.get("id") != thread_id]
        return {"ok": True}

    @router.get("/brief")
    async def page():
        return FileResponse(ROOT / "web" / "brief.html", headers={"Cache-Control": "no-store"})

    @router.get("/api/brief")
    async def data(refresh: int = 0, view: int = 0):
        return await build(fresh=bool(refresh), view=bool(view))

    @router.get("/api/brief/text")
    async def text(refresh: int = 1, view: int = 1, markdown: int = 1):
        brief = await build(fresh=bool(refresh), view=bool(view))
        return {"text": as_text(brief, markdown=bool(markdown)), "generated": brief["generated"]}

    return router
