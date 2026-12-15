"""FireCrawl's scrape and search for Nova (the crawl, map and batch jobs are in
app/site_reader.py, which this builds on).

scrape: one page in the formats asked for (markdown, html, raw_html, links,
images, screenshot, change_tracking), with FireCrawl's options: onlyMainContent,
includeTags/excludeTags, waitFor (at most 60 s), timeout (60 s, 1 s to 300 s),
mobile, and actions run in the headless browser before it is read (wait, click,
write, press, scroll, screenshot, scrape, execute_javascript). Each scrape is
saved like a one-page crawl, so the other formats are read back in parts with
crawl_site action=read ... format=.

change_tracking compares the page's Markdown with the last scrape of the same
address (and tag) kept under data/web_snapshots, and says new, same, changed or
removed, with a git-style diff (FireCrawl's git-diff mode).

search: web search with FireCrawl's limit (10 by default, at most 100), its time
filter (tbs: past day, week, month or year) and, when asked, the results read
in as a batch.
"""
import asyncio
import difflib
import hashlib
import io
import json
import re
import time
from pathlib import Path

from . import site_reader, toolkit, web

FORMATS = ("markdown", "html", "raw_html", "links", "images", "screenshot", "change_tracking")
SEARCH_LIMIT, SEARCH_LIMIT_MAX, QUERY_CHARS = 10, 100, 500   # FireCrawl's search
TIME_FILTERS = {"d": "d", "day": "d", "qdr:d": "d", "w": "w", "week": "w", "qdr:w": "w",
                "m": "m", "month": "m", "qdr:m": "m", "y": "y", "year": "y", "qdr:y": "y"}
DIFF_SHOWN = 1200


def formats(value) -> list:
    if not value:
        return ["markdown"]
    found = []
    for name in site_reader.text_list(value) if str(value).strip().startswith("[") else re.split(r"[\s,]+", str(value)):
        key = site_reader.FORMAT_NAMES.get(re.sub(r"[^a-z]", "", name.lower()))
        if name.strip() and key not in FORMATS:
            raise web.WebError(f"'{name[:40]}' is not a format; they are {', '.join(FORMATS)}.")
        if key and key not in found:
            found.append(key)
    return found or ["markdown"]


# ------------------------------------------------------------ change tracking ----
def _snapshot_path(data_dir, url: str, tag: str) -> Path:
    digest = hashlib.sha256(f"{url}\n{tag}".encode("utf-8")).hexdigest()[:32]
    return Path(data_dir) / "web_snapshots" / f"{digest}.json"


def track(data_dir, url: str, tag: str, text) -> dict:
    """Compare text (None: the page is gone) with the last one kept for url and
    tag, keep the new one, and say {status, previous_at, diff}."""
    path = _snapshot_path(data_dir, url, tag)
    try:
        before = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        before = None
    now = time.time()
    if text is None:
        result = dict(status="removed" if before else "new", previous_at=before and before["at"], diff="")
    elif before is None:
        result = dict(status="new", previous_at=None, diff="")
    elif before["text"] == text:
        result = dict(status="same", previous_at=before["at"], diff="")
    else:
        lines = difflib.unified_diff(before["text"].splitlines(), text.splitlines(), "before", "now", lineterm="", n=2)
        result = dict(status="changed", previous_at=before["at"], diff="\n".join(lines))
    if text is not None:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_suffix(".tmp")
        temp.write_text(json.dumps(dict(url=url, tag=tag, at=now, text=text[:site_reader.PDF_CHARS]),
                                   ensure_ascii=False), encoding="utf-8")
        temp.replace(path)
    return result


def _when(stamp) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(stamp)) if stamp else "never"


# ------------------------------------------------------------------ scrape ----
async def scrape(url, data_dir, *, formats_wanted=None, only_main_content=True, include_tags=None,
                 exclude_tags=None, wait_for=None, timeout=None, mobile=False, actions=None, full_page=False,
                 quality=None, viewport=None, tag="", start=0):
    """One page, saved in each format asked for. Gives the answer text, or
    toolkit.Pictures when there are screenshots."""
    url = site_reader.clean_url(url)
    await web._check_public(url)
    wanted = formats(formats_wanted)
    include, exclude = site_reader.text_list(include_tags), site_reader.text_list(exclude_tags)
    seconds = site_reader.clamp(timeout, site_reader.TIMEOUT_MS, site_reader.TIMEOUT_MIN_MS,
                                site_reader.TIMEOUT_MAX_MS) / 1000
    wait_ms = site_reader.clamp(wait_for, 0, 0, site_reader.WAIT_FOR_MAX_MS)
    steps = site_reader.parse_actions(actions)
    shot = (site_reader.shot_options(dict(full_page=full_page is True, quality=quality, viewport=viewport))
            if "screenshot" in wanted else None)
    main = only_main_content is not False
    try:
        async with asyncio.timeout(seconds):
            got = await _fetch(url, seconds, wait_ms, steps, mobile is True, shot, main, include, exclude)
    except TimeoutError:
        raise web.WebError(f"The page took longer than {seconds:g} seconds, so I stopped (timeout can be up to "
                           f"{site_reader.TIMEOUT_MAX_MS // 1000} s).") from None
    if got.get("gone"):
        if "change_tracking" in wanted:
            change = await asyncio.to_thread(track, data_dir, url, str(tag or ""), None)
            return (f"{url} answered with error {got['gone']}. Change tracking: {change['status']}"
                    + (f" (last seen {_when(change['previous_at'])})." if change["previous_at"] else "."))
        raise web.WebError(f"The site answered with error {got['gone']}, so there is nothing to read at {url}.")

    files = {"markdown": got["markdown"]}
    if got.get("html") is not None:
        if "html" in wanted:
            files["html"] = await asyncio.to_thread(site_reader.clean_html, got["html"], main_only=main,
                                                    include=include, exclude=exclude)
        if "raw_html" in wanted:
            files["raw_html"] = got["html"]
        if "links" in wanted or "images" in wanted:
            soup = await asyncio.to_thread(site_reader._soup, got["html"])
            if "links" in wanted:
                files["links"] = "\n".join(site_reader.page_links(soup, got["final"]))
            if "images" in wanted:
                files["images"] = "\n".join(site_reader.page_images(soup, got["final"]))
    lines_out = []
    for n, (html, where) in enumerate(got.get("scrapes", []), 1):
        _, text, _ = await asyncio.to_thread(site_reader.to_markdown, html, where, main_only=main,
                                             include=include, exclude=exclude)
        lines_out.append(f"--- scrape action {n} ({where}) ---\n{text}")
    for n, result in enumerate(got.get("results", []), 1):
        lines_out.append(f"--- script {n} returned ---\n{result}")
    if lines_out:
        files["actions"] = "\n\n".join(lines_out)
    change = None
    if "change_tracking" in wanted:
        change = await asyncio.to_thread(track, data_dir, got["final"], str(tag or ""), got["markdown"])
        if change["diff"]:
            files["change_tracking"] = change["diff"]

    job = site_reader.Job(data_dir, "scrape", got["final"], dict(formats=wanted, actions=len(steps), mobile=mobile is True))
    shots = got.get("shots", [])
    job.add(got["final"], got["title"], files, shots)
    job.finish("completed")

    head = [f"[Scraped {got['final']}" + (f" ({got['how']})" if got["how"] != "fetched" else "") + "]"]
    if got["title"]:
        head.append(f"[Title: {got['title']}]")
    others = [f for f in files if f != "markdown"] + (["screenshot"] if shots else [])
    head.append(f"[Saved as {job.id}." + (f" Also saved: {', '.join(others)}; read one with crawl_site action=read "
                                          f"crawl={job.id} page=1 format=NAME." if others else "") + "]")
    if steps:
        head.append(f"[{len(steps)} action(s) ran." + (f" Script results: {'; '.join(got['results'])[:400]}"
                                                       if got.get("results") else "") + "]")
    if change:
        head.append(f"[Change tracking: {change['status']}" + (f" since {_when(change['previous_at'])}"
                                                               if change["previous_at"] else "") + ".]")
    tail = ""
    if change and change["diff"]:
        diff = change["diff"]
        tail = "\n\n[Diff]\n" + diff[:DIFF_SHOWN] + ("\n[... the full diff: format=change_tracking]" if len(diff) > DIFF_SHOWN else "")
    room = site_reader.REPLY_CHARS - sum(len(h) + 1 for h in head) - len(tail) - len(web.UNTRUSTED) - 120
    piece, where = site_reader._slice(got["markdown"], start, f"crawl_site action=read crawl={job.id} page=1", room)
    text = "\n".join(head + [where, web.UNTRUSTED]) + "\n\n" + piece + tail
    if not shots:
        return text
    from PIL import Image

    pictures = []
    for data, _, label in shots:
        with Image.open(io.BytesIO(data)) as image:
            pictures.append((image.copy(), f"Screenshot of {got['final']} ({label}), untrusted page"))
    return toolkit.Pictures(text, pictures)


async def _fetch(url, seconds, wait_ms, steps, mobile, shot, main, include, exclude) -> dict:
    """{title, markdown, final, how, html (None for a document), shots, scrapes, results}, or {gone: status}."""
    browser = bool(steps or shot or wait_ms or mobile)
    if not browser:
        status, kind, body, charset, final = await web.get_bytes(url, web.MAX_BYTES, text_only=True)
        if status in (404, 410):
            return {"gone": status}
        if web.browser_check(status, body):
            browser, url = True, final   # a JS check page: the browser runs it like any browser would
        elif status >= 400:
            raise web.WebError(f"The site answered with error {status}, so there is nothing to read at {final}.")
    if not browser:
        doc = site_reader.document_kind(kind, final)
        if doc:
            title, text, final = await site_reader.read_document(final, doc)
            return dict(title=title, markdown=text, final=final, how=f"a {doc.upper()} file", html=None)
        if kind and not kind.startswith(web.TEXT_TYPES):
            raise web.WebError(f"{final} is a file of type {kind}, not a page of text, so I cannot read it.")
        html = web._decode(body, charset)
        if "html" not in kind and not re.match(r"\s*<(!doctype|html)", html[:200], re.I):
            return dict(title="", markdown=web._tidy(html), final=final, how="plain text", html=None)
        title, text, _ = await asyncio.to_thread(site_reader.to_markdown, html, final, main_only=main,
                                                 include=include, exclude=exclude)
        if len(text) >= 80 or ((include or exclude) and
                               len((await asyncio.to_thread(site_reader.to_markdown, html, final))[1]) >= 80):
            return dict(title=title, markdown=text, final=final, how="fetched", html=html)   # short by choice
        url = final   # almost nothing without scripts: render it
    out = await site_reader.browse(url, seconds, wait_ms=wait_ms, actions=steps, mobile=mobile, shot=shot)
    title, text, _ = await asyncio.to_thread(site_reader.to_markdown, out["html"], out["final"], main_only=main,
                                             include=include, exclude=exclude)
    return dict(title=title, markdown=text, final=out["final"], how="rendered in a browser", html=out["html"],
                shots=out["shots"], scrapes=out["scrapes"], results=out["results"])


# ------------------------------------------------------------------ search ----
def _search(query: str, limit: int, timelimit):
    from ddgs import DDGS  # only loaded once she searches

    for attempt in (1, 2, 3):
        try:
            results = DDGS(timeout=8).text(query, max_results=limit, timelimit=timelimit)
        except Exception as e:
            if attempt == 3 and "no results" not in str(e).lower():
                raise
            results = []
        if results:
            return results
        time.sleep(1)
    return []


async def search(query, data_dir, limit=None, tbs="", scrape_results=False, wait=60) -> str:
    """FireCrawl's search: up to limit results, optionally read in as a batch."""
    query = " ".join(str(query or "").split())
    if not query:
        return "Say what to search for with query."
    if len(query) > QUERY_CHARS:
        return f"The query may be at most {QUERY_CHARS} characters."
    limit = site_reader.clamp(limit, SEARCH_LIMIT, 1, SEARCH_LIMIT_MAX)
    key = str(tbs or "").strip().lower()
    if key and key not in TIME_FILTERS:
        return "tbs is the time filter: day, week, month or year (qdr:d, qdr:w, qdr:m, qdr:y); hours are not offered."
    try:
        results = await asyncio.wait_for(asyncio.to_thread(_search, query, limit, TIME_FILTERS.get(key)), 60)
    except ImportError:
        return "Web search is not installed (the 'ddgs' package from requirements.txt)."
    except TimeoutError:
        return "The search took longer than 60 seconds, so I stopped waiting."
    except Exception as e:
        return f"The search did not work ({type(e).__name__}: {str(e)[:200]})."
    found = [r for r in results[:limit] if str(r.get("href") or "").startswith(("http://", "https://"))]
    if not found:
        return (f"The search for \"{query}\" came back empty. Either nothing matches or the search engine is not "
                "answering right now, so do not take it as proof.")
    head = [f"[Web search for \"{query}\": {len(found)} results" + (f", past {key}" if key else "") + ".]"]
    if scrape_results:
        try:
            job = await site_reader.start_batch([r["href"] for r in found], data_dir, ignore_invalid_urls=True,
                                                label=f"search: {query[:80]}", kind="search")
        except web.WebError as e:
            head.append(f"[The results could not be read: {e}]")
        else:
            await site_reader._wait_for(job, wait)
            state = site_reader._index(job.folder)
            head.append(f"[Results read into {job.id} ({state['status']}, {state.get('count', 0)} pages so far): "
                        f"crawl_site action=search crawl={job.id} query=... or action=read page=N.]")
    lines = [f"{n}. {web._tidy(str(r.get('title') or ''))[:150]}\n   {r['href']}\n"
             f"   {web._tidy(str(r.get('body') or '')).replace(chr(10), ' ')[:300]}" for n, r in enumerate(found, 1)]
    return site_reader._fit(head + [web.UNTRUSTED, ""], lines, "[{shown} of {total} shown.]")

