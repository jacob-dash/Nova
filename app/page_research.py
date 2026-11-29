"""Read public pages and Wayback captures as comparable text."""
import asyncio
import difflib
import re
from datetime import datetime
from urllib.parse import quote

import httpx

from . import osint, public_fetch, web
from .osint import source_result

ARCHIVE = "https://web.archive.org"
CDX = ARCHIVE + "/cdx/search/cdx"
AVAILABLE = "https://archive.org/wayback/available"
MAX_TEXT = 80_000
EXCERPT_CHARS = 4500


def _parts(body, kind, charset, selector):
    text = web._decode(body, charset)
    html = kind in ("text/html", "application/xhtml+xml") or (
        not kind and text.lstrip().startswith("<"))
    if selector:
        if not html:
            raise ValueError("A CSS selector requires an HTML page.")
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(text, "html.parser")
        for element in soup.select("body script, body style, body template, [hidden], [aria-hidden=true]"):
            element.decompose()
        matches = soup.select(selector, limit=2)
        if len(matches) != 1:
            raise ValueError("The CSS selector must match exactly one section on the page.")
        title, text = web.html_to_text(matches[0].decode_contents())
    elif html:
        title, text = web.html_to_text(text)
    else:
        title, text = "", web._tidy(text)
    if not text:
        raise ValueError("There was no readable page text.")
    if len(text) > MAX_TEXT:
        raise ValueError("The page text is too long for a complete comparison. Choose a section with a CSS selector.")
    return {"title": title, "text": text}


def selector_value(value):
    value = str(value or "").strip()
    if len(value) > 200:
        raise ValueError("A CSS selector can be up to 200 characters.")
    if value:
        try:
            import soupsieve
        except ImportError:
            raise ValueError("Run setup.ps1 to install CSS selector support.") from None
        try:
            soupsieve.compile(value)
        except soupsieve.SelectorSyntaxError:
            raise ValueError("The CSS selector is invalid.") from None
    return value


def _text_type(kind):
    return not kind or kind in ("text/html", "application/xhtml+xml", "text/plain")


async def _page(url, selector, **kwargs):
    final, kind, body, charset = await public_fetch.fetch(url, web.MAX_BYTES, _text_type, **kwargs)
    page = await asyncio.to_thread(_parts, body, kind, charset, selector)
    return {**page, "url": final, "selector": selector}


async def live_page(url, selector=""):
    target = str(public_fetch.public_url(url))
    selector = selector_value(selector)
    try:
        page = await _page(target, selector)
    except (ValueError, TimeoutError, httpx.HTTPError) as exc:
        return source_result("webpage", target, target, _failure(exc), status="error")
    return source_result("webpage", target, page["url"], "Readable public page text.", page)


def with_excerpt(page, limit=EXCERPT_CHARS):
    text = page["text"]
    return {**{key: value for key, value in page.items() if key != "text"},
            "text_truncated": len(text) > limit, "text": text[:limit]}


def comparison_text(page):
    return "\n\n".join(value for value in (page["title"], page["text"]) if value)


def text_diff(before, after, limit=4500):
    if before == after:
        return {"changed": False, "unified_diff": "", "truncated": False}
    pieces = []
    size = 0
    for line in difflib.unified_diff(before.splitlines(), after.splitlines(),
                                     fromfile="before", tofile="after", lineterm="", n=2):
        available = limit - size
        if len(line) + 1 > available:
            if available:
                pieces.append(line[:available])
            return {"changed": True, "unified_diff": "\n".join(pieces), "truncated": True}
        pieces.append(line)
        size += len(line) + 1
    return {"changed": True, "unified_diff": "\n".join(pieces), "truncated": False}


def _date(value):
    value = str(value or "").strip()
    try:
        if re.fullmatch(r"\d{4}-\d\d-\d\d", value):
            return datetime.strptime(value, "%Y-%m-%d").strftime("%Y%m%d"), False
        if re.fullmatch(r"\d{14}", value):
            datetime.strptime(value, "%Y%m%d%H%M%S")
            return value, True
    except ValueError:
        pass
    raise ValueError("Use a date (YYYY-MM-DD) or a 14-digit Wayback capture timestamp.")


def _replay_path(timestamp, original, mode=""):
    return "/web/" + timestamp + mode + "/" + quote(original, safe=":/?&=%+#@!$'()*+,;[]")


def _capture(timestamp, original):
    if not _date(timestamp)[1]:
        raise ValueError("Wayback returned an invalid capture timestamp.")
    original = str(public_fetch.public_url(original))
    return {"timestamp": timestamp, "original_url": original,
            "url": ARCHIVE + _replay_path(timestamp, original)}


async def _captures(target, date_from, date_to, limit):
    params = {"url": target, "output": "json", "fl": "timestamp,original",
              "filter": "statuscode:200", "limit": -limit}
    if date_from:
        params["from"] = date_from
    if date_to:
        params["to"] = date_to
    rows = await osint.request_json(CDX, params=params)
    if not isinstance(rows, list) or (rows and rows[0] != ["timestamp", "original"]):
        raise ValueError("Wayback returned an unexpected capture list.")
    return [_capture(*row) for row in reversed(rows[1:][-limit:])]


async def _nearest(target, date):
    date, exact = _date(date)
    if exact:
        captures = await _captures(target, date, date, 1)
        return captures[0] if captures else None
    data = await osint.request_json(AVAILABLE, params={"url": target, "timestamp": date})
    snapshots = data.get("archived_snapshots") if isinstance(data, dict) else None
    if not isinstance(snapshots, dict):
        raise ValueError("Wayback returned an unexpected availability response.")
    closest = snapshots.get("closest")
    if not closest:
        return None
    if closest.get("available") is not True or str(closest.get("status")) != "200":
        raise ValueError("Wayback did not provide a readable capture.")
    timestamp = closest.get("timestamp")
    replay = public_fetch.public_url(closest.get("url"))
    prefix = "/web/" + str(timestamp) + "/"
    if replay.host != "web.archive.org" or not replay.raw_path.startswith(prefix.encode("ascii")):
        raise ValueError("Wayback returned an unexpected capture link.")
    return _capture(timestamp, replay.raw_path.decode("ascii")[len(prefix):])


async def _replay(capture, selector):
    replay = public_fetch.public_url(ARCHIVE + _replay_path(capture["timestamp"], capture["original_url"], "id_"))
    # An archived redirect is not the requested capture. Request the raw replay
    # and allow only an HTTPS redirect back to that exact timestamp and original.
    page = await _page(replay, selector, allow_redirect=lambda url: url == replay)
    return {**page, **capture}


def _failure(exc):
    if isinstance(exc, TimeoutError):
        return "The source took too long to respond."
    if isinstance(exc, (ValueError, RuntimeError)) and not isinstance(exc, UnicodeError):
        return str(exc)[:300]
    return "The source could not be reached or returned an unreadable response."


async def archive(url, action, date_from="", date_to="", selector="", limit=10):
    target = str(public_fetch.public_url(url))
    history = ARCHIVE + "/web/*/" + quote(target, safe=":/?&=%+")
    selector = selector_value(selector)
    if action not in ("list", "read", "compare"):
        raise ValueError("Choose list, read or compare.")
    if action == "list":
        after = _date(date_from)[0] if date_from else ""
        before = _date(date_to)[0] if date_to else ""
        if after and before and after.ljust(14, "0") > before.ljust(14, "9"):
            raise ValueError("The from date must be on or before the to date.")
        if type(limit) is not int or not 1 <= limit <= 20:
            raise ValueError("The capture limit must be between 1 and 20.")
    else:
        _date(date_from)
        if action == "compare":
            _date(date_to)
    try:
        if action == "list":
            captures = await _captures(target, after, before, limit)
            return source_result("wayback", target, history, "Recent successful captures in the requested range.",
                          captures, "ok" if captures else "not_found")
        dates = [date_from, date_to] if action == "compare" else [date_from]
        captures = await asyncio.gather(*(_nearest(target, date) for date in dates), return_exceptions=True)
        for date, capture in zip(dates, captures):
            if isinstance(capture, Exception):
                raise capture
            if capture is None:
                return source_result("wayback", target, history, f"No capture was found for {date}.", status="not_found")
        if len(captures) == 2 and captures[0] == captures[1]:
            return source_result("wayback", target, history, "Both dates resolve to the same capture. Pick two different timestamps.",
                          captures[:1], "same_capture")
        pages = await asyncio.gather(*(_replay(capture, selector) for capture in captures), return_exceptions=True)
        for page in pages:
            if isinstance(page, Exception):
                raise page
        if action == "read":
            return source_result("wayback", target, pages[0]["url"], "Readable text from a Wayback capture.", pages[0])
        change = text_diff(*(comparison_text(page) for page in pages), limit=2600)
        return source_result("wayback", target, history, "Text changes from the first capture to the second.",
                      {"before": pages[0], "after": pages[1], "diff": change})
    except (ValueError, RuntimeError, TypeError, AttributeError, TimeoutError, httpx.HTTPError) as exc:
        return source_result("wayback", target, history, _failure(exc), status="error")
