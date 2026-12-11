"""Flights, the user's fare collector on this PC (Desktop/Flights, its own
project): the cheapest way from one airport to another in a set window,
including trips split over several separate tickets.

It keeps looking by itself and serves what it has found from a local web
server, so these tools ask that server:

    GET  /api/summary   the watch, the best confirmed round trip and one way with
                        their flights and booking links, the cheapest single ticket
    GET  /api/history   the best confirmed price over time
    POST /api/watch     change what is watched (route, window, nights)

The flights tool only reads. flights_watch is the one write, and Flights wants
its admin token for it: the token is read from "flights_key_file" when the tool
runs, sent only to the local server and never shown to the model. That tool is
refused for a page opened over the internet.

config.json: "flights_url" (http://127.0.0.1:8840; it has to be on this PC),
"flights_key_file" (the file holding the admin token, data\\admin-token.txt in
the Flights folder; blank leaves flights_watch off) and "flights_page" (the
address to give the user for the page, if it is published)."""
import os
import re
import time
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from app import toolkit

DEFAULT_URL = "http://127.0.0.1:8840"
NOT_RUNNING = "Flights is not running, so there are no fares to read."
MODES = (("rt", "roundTrip", "round trip"), ("ow", "oneWay", "one way"))
HOME = ("back", "oneWayHome", "one way home")   # destination back to origin; only in the tool's answer
SELF_TRANSFER = ("This is a self-transfer on {n} separate tickets: bags are collected and checked in "
                 "again at each change, and a delay on one ticket is not covered by the next.")
IATA = re.compile(r"[A-Z]{3}")
MAX_WINDOW_DAYS = 93
STALE_SECONDS = 3600
DAY = 86400


class SetupError(Exception):
    pass


def _base(ctx) -> str:
    """The Flights server's address. Loopback only: the admin token is sent to it."""
    raw = str((ctx.cfg or {}).get("flights_url") or DEFAULT_URL).strip().rstrip("/")
    parts = urlsplit(raw)
    if (parts.scheme not in ("http", "https") or parts.hostname not in ("127.0.0.1", "localhost", "::1")
            or parts.username or parts.password or parts.path or parts.query or parts.fragment):
        raise SetupError("flights_url in config.json has to be a local address such as http://127.0.0.1:8840.")
    return raw


def _read_headers(ctx) -> dict:
    """The admin token on reads too, when flights_key_file is set: since Flights moved into the k3s cluster
    (2026-12-09) a loopback request is no longer "this PC" there, so reads need it as well. Loopback only (_base)."""
    try:
        return {"x-admin-token": _token(ctx)}
    except SetupError:
        return {}


async def _get(ctx, path):
    async with httpx.AsyncClient(timeout=15) as client:
        reply = await client.get(_base(ctx) + path, headers=_read_headers(ctx))
        reply.raise_for_status()
        return reply.json()


def _token(ctx) -> str:
    key_file = str((ctx.cfg or {}).get("flights_key_file") or "").strip()
    if not key_file:
        raise SetupError('Changing the watch is not set up: "flights_key_file" in config.json should name '
                         "the file that holds the Flights admin token.")
    try:
        token = Path(os.path.expandvars(os.path.expanduser(key_file))).read_text(encoding="utf-8-sig").strip()
    except OSError:
        token = ""
    if not token:
        raise SetupError("The Flights admin token file named by flights_key_file could not be read.")
    return token


# ---- wording ----
def _money(value) -> str:
    return f"${value:,.0f}" if isinstance(value, (int, float)) and not isinstance(value, bool) else "n/a"


def _moment(text) -> str:
    """'2027-02-02T14:38' -> 'Tue 2 Feb 2027 14:38' (the airport's local time)."""
    try:
        at = datetime.fromisoformat(str(text))
    except ValueError:
        return str(text or "?")[:20]
    return f"{at:%a} {at.day} {at:%b %Y %H:%M}"


def _ago(ms, now) -> str:
    if not isinstance(ms, (int, float)):
        return "never"
    minutes = max(0, (now - ms / 1000) / 60)
    if minutes < 90:
        return "under a minute ago" if minutes < 1 else "1 minute ago" if round(minutes) == 1 else f"{round(minutes)} minutes ago"
    return f"{round(minutes / 60)} hours ago" if minutes < 48 * 60 else f"{round(minutes / 1440)} days ago"


def _watch(watch) -> str:
    w = watch if isinstance(watch, dict) else {}
    return (f"{w.get('origin', '?')} to {w.get('dest', '?')}, leaving {w.get('start', '?')} to {w.get('end', '?')}, "
            f"round trips of {w.get('stayMin', '?')} to {w.get('stayMax', '?')} nights")


def _legs(booking) -> list:
    """A booking's flights as [out, back]. Flights sends "flights": [[out...], [back...]];
    its first version sent them as "out" and "back"."""
    flights = booking.get("flights")
    if isinstance(flights, list):
        return [f for f in flights if isinstance(f, list)][:2]
    return [booking.get("out"), booking.get("back")]


def _links(booking) -> list:
    links = booking.get("links") if isinstance(booking.get("links"), list) else [booking.get("link")]
    return [link for link in links if isinstance(link, str)]


def _trip(label, part, now) -> list[str]:
    """One mode (round trip or one way) of /api/summary as lines."""
    part = part if isinstance(part, dict) else {}
    best, single = part.get("best"), part.get("singleTicket")
    if not isinstance(best, dict):
        return [f"Best {label}: nothing confirmed yet."
                + (f" The cheapest single ticket on the calendar is {_money(single)}, not yet checked against real flights."
                   if isinstance(single, (int, float)) else "")]
    tickets = best.get("tickets") if isinstance(best.get("tickets"), int) else 1
    head = (f"Best {label}: {_money(best.get('price'))}, {best.get('route', '?')}, "
            f"{'1 ticket' if tickets == 1 else f'{tickets} separate tickets'}. "
            f"Leave {_moment(best.get('leave'))}, arrive {_moment(best.get('arrive'))}")
    if best.get("comeBack"):
        head += f"; come back {_moment(best['comeBack'])}, home {_moment(best.get('home'))}; {best.get('stay', '?')} nights"
    lines = [head + f". Confirmed against real flights {_ago(best.get('verifiedAt'), now)}."]
    if tickets > 1:
        lines.append(SELF_TRANSFER.format(n=tickets))
    if best.get("separateJourneys"):
        lines.append("The way out and the way back are separate journeys, each booked by itself.")
    for number, booking in enumerate((b for b in best.get("bookings") or [] if isinstance(b, dict)), 1):
        kind = "round trip" if booking.get("kind") == "rt" else "one way"
        lines.append(f"  Ticket {number}: {booking.get('from', '?')} to {booking.get('to', '?')}, "
                     f"{_money(booking.get('price'))} {kind}.")
        for way, flights in zip(("Out", "Back"), _legs(booking)):
            if isinstance(flights, list) and flights:
                lines.append(f"    {way}: " + "; ".join(str(f)[:60] for f in flights[:8]))
        for link in _links(booking)[:2]:
            if str(link).startswith("https://"):
                lines.append(f"    Book: {str(link)[:400]}")
    if isinstance(single, (int, float)) and isinstance(best.get("price"), (int, float)):
        if tickets > 1 and single > best["price"]:
            lines.append(f"Cheapest single ticket for comparison: {_money(single)}, so the split trip saves "
                         f"{_money(single - best['price'])}.")
        elif tickets > 1:
            lines.append(f"Cheapest single ticket for comparison: {_money(single)}.")
        else:
            lines.append(f"That is the cheapest single ticket too ({_money(single)}); no split trip beats it.")
    return lines


def _ends(route) -> tuple[str, str]:
    stops = [s.strip() for s in str(route or "").split(">")]
    return (stops[0], stops[-1]) if stops and stops[0] else ("", "")


def _fares(summary, history, now) -> list[dict]:
    """The best confirmed price per mode and what it was a day ago, for the
    morning brief: [{"label", "price", "tickets", "route", "was"}]. "was" is the
    price logged for the same route's endpoints 24 hours back, None when Flights
    had nothing confirmed for it then."""
    watch = summary.get("watch") if isinstance(summary.get("watch"), dict) else {}
    ends = (watch.get("origin"), watch.get("dest"))
    rows = [r for r in (history if isinstance(history, list) else [])
            if isinstance(r, dict) and isinstance(r.get("t"), (int, float))
            and isinstance(r.get("price"), (int, float)) and _ends(r.get("route")) == ends]
    out = []
    for mode, key, label in MODES:
        best = (summary.get(key) or {}).get("best")
        if not isinstance(best, dict) or not isinstance(best.get("price"), (int, float)):
            continue
        earlier = [r for r in rows if r.get("mode") == mode and r["t"] / 1000 <= now - DAY]
        was = max(earlier, key=lambda r: r["t"])["price"] if earlier else None
        out.append({"label": label, "price": best["price"], "route": str(best.get("route") or "")[:60],
                    "tickets": best.get("tickets") if isinstance(best.get("tickets"), int) else 1, "was": was})
    return out


def fare_line(fare) -> str:
    """One fare from _fares as words: 'round trip $890 (unchanged since yesterday)'."""
    was, price = fare.get("was"), fare["price"]
    change = ("new since yesterday" if was is None else "unchanged since yesterday" if was == price
              else f"{'down' if price < was else 'up'} {_money(abs(price - was))} since yesterday")
    split = f" on {fare['tickets']} separate tickets" if fare.get("tickets", 1) > 1 else ""
    return f"{fare['label']} {_money(price)}{split} ({change})"


@toolkit.tool(
    "flights",
    "Read Flights, the user's fare collector on this PC: the cheapest confirmed way to fly the route it is "
    "watching (which airports, which dates), as a round trip, a one way there and a one way home, including trips split over "
    "separate tickets, with the dates, the flights, the number of tickets, booking links and the cheapest "
    "single ticket for comparison. Read-only.",
    approval="safe",
    keywords=["flight", "flights", "fly", "flying", "airfare", "fare", "fares", "plane ticket", "plane tickets",
              "airline", "tbilisi", "cheapest way to get to"],
    guide="When the user asks for the cheapest flight on the route Flights is watching, or what flights cost "
    "right now, read flights instead of searching the web. Give the price, the dates and the route in a "
    "sentence or two, round trip first unless they asked for one way. Whenever the trip you quote is on more "
    "than one ticket, say that it is a self-transfer on separate tickets and what the cheapest single ticket "
    "costs. Prices are Google Flights base fares for one adult in economy, in US dollars; bags may cost extra. "
    "Give the booking links only in writing, never read them aloud. For another route or month, "
    "flights_watch changes what is watched; new prices then take a couple of hours to come in.",
)
async def flights(args, ctx):
    try:
        summary = await _get(ctx, "/api/summary")
    except SetupError as e:
        return f"Error: {e}"
    except (httpx.HTTPError, ValueError):
        return NOT_RUNNING
    if not isinstance(summary, dict):
        return NOT_RUNNING
    now = time.time()
    lines = [f"Flights is watching {_watch(summary.get('watch'))}. Prices are Google Flights base fares for one "
             "adult in economy, in US dollars; times are local to each airport."]
    for _mode, key, label in (*MODES, HOME):
        if key in summary or key != HOME[1]:
            lines += _trip(label, summary.get(key), now)
    collector = summary.get("collector") if isinstance(summary.get("collector"), dict) else {}
    last = collector.get("lastOk")
    state = (f"Collector: {str(collector.get('phase') or 'unknown')[:30]}, {collector.get('queued', 0)} lookups queued, "
             f"fare source last answered {_ago(last, now)}.")
    if not isinstance(last, (int, float)) or now - last / 1000 > STALE_SECONDS:
        state += " The source has been quiet for over an hour, so these prices may be out of date."
    lines.append(state)
    page = str((ctx.cfg or {}).get("flights_page") or "").strip()
    if page:
        lines.append(f"The page with every option: {page}")
    return "\n".join(lines)


def _wanted(args) -> dict:
    """The part of the watch being changed, checked. Flights checks it again
    against the rest of the watch (window length, nights fitting inside it)."""
    body = {}
    for arg, key in (("origin", "origin"), ("destination", "dest")):
        value = str(args.get(arg) or "").strip().upper()
        if value:
            if not IATA.fullmatch(value):
                raise ValueError(f"{arg} should be a three-letter airport code such as MYR, not '{args.get(arg)}'.")
            body[key] = value
    for arg in ("start", "end"):
        value = str(args.get(arg) or "").strip()
        if value:
            try:
                body[arg] = date.fromisoformat(value).isoformat()
            except ValueError:
                raise ValueError(f"{arg} should be a date as YYYY-MM-DD, not '{value}'.") from None
    if "start" in body and "end" in body:
        span = (date.fromisoformat(body["end"]) - date.fromisoformat(body["start"])).days
        if not 0 < span < MAX_WINDOW_DAYS:
            raise ValueError(f"The window should end after it starts and cover at most {MAX_WINDOW_DAYS} days.")
    for arg, key in (("min_nights", "stayMin"), ("max_nights", "stayMax")):
        value = args.get(arg)
        if value is not None and value != "":
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{arg} should be a whole number of nights, 1 or more.")
            body[key] = value
    if "stayMin" in body and "stayMax" in body and body["stayMin"] > body["stayMax"]:
        raise ValueError("min_nights cannot be more than max_nights.")
    if not body:
        raise ValueError("Say what to change: origin, destination, start, end, min_nights or max_nights.")
    return body


@toolkit.tool(
    "flights_watch",
    "Change what Flights, the user's fare collector, is watching: the airports, the window of departure "
    "dates (at most 93 days) and how many nights a round trip lasts. Give only what changes. The collector "
    "starts over on the new watch, and a full sweep of prices takes a couple of hours.",
    {
        "origin": ("string", "Optional. Three-letter code of the airport to leave from, such as MYR"),
        "destination": ("string", "Optional. Three-letter code of the airport to fly to, such as TBS"),
        "start": ("string", "Optional. First departure date, YYYY-MM-DD"),
        "end": ("string", "Optional. Last date of the window, YYYY-MM-DD"),
        "min_nights": ("integer", "Optional. Shortest round trip, in nights"),
        "max_nights": ("integer", "Optional. Longest round trip, in nights"),
    },
    approval="ask",
    keywords=["watch flights", "flight watch", "track flights", "different month", "another route"],
    guide="Use flights_watch only when the user asks to watch another route, month or trip length. It "
    "replaces the current watch (there is one), so say what it was watching before. Never use it just to "
    "answer a price question about another route: tell them Flights watches one route at a time and ask.",
)
async def flights_watch(args, ctx):
    if getattr(ctx, "web", False):
        # A hard refusal, whatever the approval settings say: nothing arriving over
        # the internet changes another app on this PC with a token.
        return ("Not changed: the Flights watch can only be changed from the PC or the owner's Discord, "
                "not from the page over the internet.")
    try:
        body = _wanted(args)
        base, token = _base(ctx), _token(ctx)
        async with httpx.AsyncClient(timeout=15) as client:
            reply = await client.post(base + "/api/watch", json=body, headers={"x-admin-token": token})
        try:
            answer = reply.json()
        except ValueError:
            answer = {}
        answer = answer if isinstance(answer, dict) else {}
        if reply.status_code == 401:
            return "Could not change the watch: Flights did not accept the admin token in flights_key_file."
        if not reply.is_success or not answer.get("ok"):
            return f"Could not change the watch: {str(answer.get('error') or f'HTTP {reply.status_code}')[:200]}."
        return (f"Flights is now watching {_watch(answer.get('watch'))}. It has started over on this watch; "
                "the first prices arrive within minutes and a full sweep takes a couple of hours.")
    except (SetupError, ValueError) as e:
        return f"Could not change the watch: {e}"
    except httpx.HTTPError:
        return "Could not change the watch: " + NOT_RUNNING
