"""Whole sites, single pages in any format, search, and named values out of pages
(app/site_reader.py, app/scrape.py). FireCrawl's endpoints and limits, run here.

    crawl_site         map a site, crawl it or read a batch of addresses as a
                       background job into data/web_crawls (kept 24 hours), then
                       check, stop, read or search what was saved; and web search
                       with up to 100 results, a time filter, and the results
                       read in as a batch
    scrape_page        one page as markdown, html, raw html, links, images,
                       screenshots and a diff against the last scrape, after
                       optional browser actions (click, type, scroll, scripts)
    extract_web_data   pull named values (or a JSON Schema) out of up to five
                       pages as JSON, with the chat model doing the reading

All only reach the public internet and what comes back is marked as text
written by strangers. They are in taint.SOURCES and taint.OUTBOUND: in a turn
that has read outside text they only go to addresses already written there,
and a scrape whose actions click, type, press keys or run a script counts as
changing something (taint.interacting), so it is held back in such a turn.
"""
from app import scrape, site_reader, toolkit, web

ACTIONS = ("map", "crawl", "batch", "status", "cancel", "read", "search", "list", "web_search")


def _yes(value) -> bool:
    return value is True or str(value).strip().lower() == "true"


def _wait(args, default=60):
    return site_reader.clamp(args.get("wait"), default, 0, 600)


@toolkit.tool(
    "crawl_site",
    "Read more of a website than one page, with FireCrawl's limits. action=map lists a site's addresses "
    "(sitemaps and first-page links; 5,000 by default, up to 100,000). action=crawl reads pages from an "
    "address as a background job (up to 10,000 by default), staying under the folder it started in "
    "unless told otherwise, obeying robots.txt. action=batch reads a list of addresses the same way. "
    "Both wait up to 'wait' seconds and then give an id: action=status checks it, action=cancel stops "
    "it. action=search finds text across saved pages, action=read reads one (format= for other saved "
    "formats), action=list shows saved results or the pages of one. Results are kept 24 hours. "
    "action=web_search searches the web (10 results, up to 100; tbs for recent ones; scrape=true reads "
    "them in as a batch).",
    {"action": ("string", "map, crawl, batch, status, cancel, read, search or list"),
     "url": ("string", "For map and crawl: where to start, such as https://docs.example.com/guide/"),
     "urls": ("string", "For batch: the addresses, separated by spaces or commas, or a JSON list"),
     "ignore_invalid_urls": ("boolean", "For batch: skip addresses that are not valid instead of refusing the batch"),
     "limit": ("integer", "For crawl: most pages to read (default 10,000). For map: most addresses (default 5,000, "
                          "at most 100,000). For web_search: results (10, at most 100). Keep it as small as the "
                          "question needs"),
     "match": ("string", "Optional. For map: only addresses containing these words (FireCrawl's search). "
                         "For crawl: read addresses containing these words first"),
     "crawl_entire_domain": ("boolean", "For crawl: leave the starting folder and roam the whole site"),
     "allow_subdomains": ("boolean", "For crawl: follow links to subdomains too. For map: include subdomains "
                                     "(true by default)"),
     "allow_external_links": ("boolean", "For crawl: also read pages on other sites it links to (one hop)"),
     "include_paths": ("string", "For crawl: JSON list of regular expressions; only paths matching one are read"),
     "exclude_paths": ("string", "For crawl: JSON list of regular expressions; matching paths are skipped"),
     "max_discovery_depth": ("integer", "For crawl: how many links deep to go from the start (0 = start and sitemap)"),
     "sitemap": ("string", "For map and crawl: include (default), skip or only"),
     "ignore_query_parameters": ("boolean", "For map (default true) and crawl (default false): treat addresses "
                                            "that differ only after ? as one"),
     "delay": ("number", "For crawl: seconds between pages; reads one page at a time"),
     "max_concurrency": ("integer", "For crawl and batch: pages at once, 1 to 5 (default 5)"),
     "wait": ("integer", "For crawl and batch: seconds to wait for it to finish before answering (default 60; "
                         "0 = answer at once with the id)"),
     "crawl": ("string", "For status, cancel, read, search and list: the id from an earlier result, or 'latest'"),
     "page": ("integer", "For read: the page number"),
     "format": ("string", "For read: markdown (default), html, raw_html, links, images, change_tracking, "
                          "actions or screenshot"),
     "start": ("integer", "For read: character to read on from. For list: entry to list from"),
     "query": ("string", "For search: the words to find in saved pages. For web_search: what to search for"),
     "tbs": ("string", "For web_search: only results from the past day, week, month or year"),
     "scrape": ("boolean", "For web_search: true to read the result pages in as a saved batch")},
    required=["action"],
    approval="ask",
    keywords=["crawl", "sitemap", "whole site", "entire site", "all pages", "every page", "the docs",
              "documentation site", "batch", "search and read", "more results"],
    guide="To answer from a whole website or its documentation rather than one page, use crawl_site: "
    "action=map when you only need to find the right address, action=crawl with the docs folder's address "
    "and a limit that fits the question, then action=search to find the part that answers it and "
    "action=read for the full page. A big crawl keeps running after the answer: check it with "
    "action=status. One page is still read_web_page (or scrape_page for more than its text). web_search "
    "gives a few results; crawl_site action=web_search gives up to 100, recent ones only, or every "
    "result page read in (scrape=true, then action=search on its id).",
)
async def crawl_site(args, ctx):
    action = str(args.get("action") or "").strip().lower()
    if action not in ACTIONS:
        return f"Error: action must be one of {', '.join(ACTIONS)}."
    try:
        if action == "list":
            return site_reader.list_crawls(ctx.data_dir, args.get("crawl"), args.get("start"))
        if action == "status":
            return site_reader.status(ctx.data_dir, args.get("crawl") or "latest")
        if action == "cancel":
            return site_reader.cancel(ctx.data_dir, args.get("crawl") or "latest")
        if action == "read":
            fmt = str(args.get("format") or "markdown")
            if fmt.strip().lower() == "screenshot":
                shots = site_reader.screenshots(ctx.data_dir, args.get("crawl"), args.get("page"))
                if not shots:
                    return "That page has no screenshots saved."
                return toolkit.Pictures(f"{len(shots)} saved screenshot(s), untrusted page.", shots)
            return site_reader.read_crawled(ctx.data_dir, args.get("crawl"), args.get("page"), args.get("start"), fmt)
        if action == "search":
            return site_reader.search_crawled(ctx.data_dir, args.get("crawl"), args.get("query"))
        if action == "web_search":
            return await scrape.search(args.get("query"), ctx.data_dir, args.get("limit"), args.get("tbs") or "",
                                       _yes(args.get("scrape")), _wait(args))
        if action == "batch":
            if not str(args.get("urls") or "").strip():
                return "Error: give the addresses with urls."
            return await site_reader.batch(args["urls"], ctx.data_dir, _wait(args),
                                           ignore_invalid_urls=_yes(args.get("ignore_invalid_urls")),
                                           max_concurrency=args.get("max_concurrency"))
        if not str(args.get("url") or "").strip():
            return "Error: say where to start with url."
        if action == "map":
            subdomains = args.get("allow_subdomains")
            ignore = args.get("ignore_query_parameters")
            return await site_reader.site_map(
                args["url"], ctx.data_dir, args.get("limit"), args.get("match") or "",
                sitemap=str(args.get("sitemap") or "include").lower(),
                include_subdomains=True if subdomains is None else _yes(subdomains),
                ignore_query_parameters=True if ignore is None else _yes(ignore))
        return await site_reader.crawl(
            args["url"], ctx.data_dir, args.get("limit"), args.get("match") or "",
            _yes(args.get("crawl_entire_domain")) or _yes(args.get("whole_site")), _wait(args),
            allow_subdomains=_yes(args.get("allow_subdomains")),
            allow_external_links=_yes(args.get("allow_external_links")),
            include_paths=args.get("include_paths"), exclude_paths=args.get("exclude_paths"),
            regex_on_full_url=_yes(args.get("regex_on_full_url")),
            max_discovery_depth=args.get("max_discovery_depth"),
            sitemap=str(args.get("sitemap") or "include").lower(),
            ignore_query_parameters=_yes(args.get("ignore_query_parameters")),
            delay=args.get("delay"), max_concurrency=args.get("max_concurrency"))
    except web.WebError as e:
        return str(e)
    except ValueError as e:
        return f"Error: {e}"


def scrape_risk(args, ctx):
    try:
        steps = site_reader.parse_actions(args.get("actions"))
    except web.WebError:
        return None   # nothing runs: the call is answered with the reason
    if site_reader.interacts(steps):
        return "click, type, press keys or run a script on a website, exactly as the actions shown"
    return None


@toolkit.tool(
    "scrape_page",
    "Scrape one web page the way FireCrawl does: as markdown (main content only by default), html, "
    "raw_html, links, images, a screenshot, and change_tracking (what changed since the last scrape of "
    "it). It can wait, and run browser actions first: click, write, press, scroll, wait, screenshot, "
    "scrape, execute_javascript. Everything is saved; the answer gives the markdown and how to read the "
    "rest. Screenshots come back as pictures.",
    {"url": ("string", "The page's address"),
     "formats": ("string", "Comma-separated: markdown (default), html, raw_html, links, images, screenshot, "
                           "change_tracking"),
     "only_main_content": ("boolean", "false to keep menus, headers and footers (default true)"),
     "include_tags": ("string", "CSS selectors (a JSON list) whose parts alone are kept, such as [\"article\"]"),
     "exclude_tags": ("string", "CSS selectors (a JSON list) to remove, such as [\".ads\", \"#comments\"]"),
     "wait_for": ("integer", "Milliseconds to wait after loading, at most 60,000"),
     "timeout": ("integer", "Milliseconds for the whole scrape: 60,000 by default, 1,000 to 300,000"),
     "mobile": ("boolean", "Load it as a phone would"),
     "actions": ("string", 'JSON list run in order before reading, e.g. [{"type": "click", "selector": "#more"}, '
                           '{"type": "wait", "milliseconds": 1000}, {"type": "scroll", "direction": "down"}]. '
                           "Types: wait (milliseconds or selector), click (selector, all), write (text; click the "
                           "field first), press (key), scroll (direction, selector), screenshot (fullPage, quality, "
                           "viewport), scrape, execute_javascript (script)"),
     "full_page": ("boolean", "For the screenshot format: the whole page, not just the window"),
     "quality": ("integer", "For screenshots: 1-100 for a JPEG instead of a PNG"),
     "viewport": ("string", 'For screenshots: {"width": 1280, "height": 800}'),
     "tag": ("string", "For change_tracking: a name to keep separate histories of the same page"),
     "start": ("integer", "Character of the markdown to start from")},
    required=["url"],
    approval="ask",
    risk=scrape_risk,
    keywords=["scrape", "screenshot of the page", "html of", "page changed", "what changed on", "click through"],
    guide="Use scrape_page when read_web_page is not enough: a page that needs clicks, scrolling or waiting "
    "before it shows what is wanted, a screenshot of a web page, its html, links or images, or whether a "
    "page changed since you last looked (formats=change_tracking). Actions that click, type or run "
    "scripts act on the site, so only use them for what the user asked.",
)
async def scrape_page(args, ctx):
    if not str(args.get("url") or "").strip():
        return "Error: give the page's address with url."
    try:
        return await scrape.scrape(
            args["url"], ctx.data_dir, formats_wanted=args.get("formats"),
            only_main_content=not (args.get("only_main_content") is False
                                   or str(args.get("only_main_content")).lower() == "false"),
            include_tags=args.get("include_tags"), exclude_tags=args.get("exclude_tags"),
            wait_for=args.get("wait_for"), timeout=args.get("timeout"), mobile=_yes(args.get("mobile")),
            actions=args.get("actions"), full_page=_yes(args.get("full_page")), quality=args.get("quality"),
            viewport=args.get("viewport"), tag=args.get("tag") or "", start=args.get("start"))
    except web.WebError as e:
        return str(e)


@toolkit.tool(
    "extract_web_data",
    "Pull named values out of one to five web pages and get them back as JSON: prices, dates, names, "
    "specifications, table rows. Each page is fetched and read by the chat model, which fills in the "
    "values you name (or a JSON Schema's properties, checked against it) and leaves null where the "
    "page does not say.",
    {"urls": ("string", "The page addresses, separated by spaces or commas, at most five"),
     "fields": ("string", 'What to pull out: names separated by commas ("price, release date, publisher"), or '
                          'a JSON object of name: description ({"price": "current price with currency"})'),
     "schema": ("string", 'Instead of fields: a JSON Schema object, e.g. {"type": "object", "properties": '
                          '{"price": {"type": "number"}, "sizes": {"type": "array", "items": {"type": "string"}}}}'),
     "instructions": ("string", "Optional. Anything that narrows it, such as which product on the page")},
    required=["urls"],
    approval="ask",
    keywords=["extract", "scrape", "pull out", "structured data", "json schema"],
    guide="When the user wants the same facts from several pages (prices, specs, dates) or one page's "
    "data as a table or JSON, use extract_web_data rather than reading each page yourself; give a schema "
    "when the shape matters (nested objects, lists, numbers). Its values are what a model read off the "
    "page: check anything that matters against the page.",
)
async def extract_web_data(args, ctx):
    if not args.get("fields") and not args.get("schema"):
        return "Error: say what to pull out with fields or schema."
    try:
        return await site_reader.extract(ctx.cfg, args.get("urls"), args.get("fields"),
                                         str(args.get("instructions") or ""), schema=args.get("schema"))
    except web.WebError as e:
        return f"Error: {e}"
