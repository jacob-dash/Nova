"""Whole sites, and named values out of pages (app/site_reader.py).

    crawl_site         list a site's addresses, read a bounded part of a site
                       into data/web_crawls, then read or search what was saved
    extract_web_data   pull named values out of up to five pages as JSON, with
                       the chat model doing the reading

Both only reach the public internet and what comes back is marked as text
written by strangers. Both are in taint.SOURCES and taint.OUTBOUND: in a turn
that has read outside text they only go to addresses already written there.
"""
from app import site_reader, toolkit, web

ACTIONS = ("map", "crawl", "read", "search", "list")


@toolkit.tool(
    "crawl_site",
    "Read more of a website than one page. action=map lists the addresses a site has (its sitemap "
    "and the links on its first page). action=crawl reads up to 60 pages starting from an address, "
    "staying on that site and under the folder it started in, and saves them as Markdown. "
    "action=search finds text across a saved crawl, action=read reads one saved page, action=list "
    "shows saved crawls or the pages of one. It obeys robots.txt and reads a few pages at a time.",
    {"action": ("string", "map, crawl, read, search or list"),
     "url": ("string", "For map and crawl: where to start, such as https://docs.example.com/guide/"),
     "limit": ("integer", "For crawl: pages to read, 20 by default, at most 60. For map: addresses to list, "
                          "100 by default"),
     "match": ("string", "Optional. For map: only addresses containing these words. For crawl: read "
                         "addresses containing these words first"),
     "whole_site": ("boolean", "For crawl: true to leave the starting folder and roam the whole site"),
     "crawl": ("string", "For read, search and list: the crawl's id from an earlier result, or 'latest'"),
     "page": ("integer", "For read: the page number in the crawl"),
     "start": ("integer", "For read: character to read on from. For list: page number to list from"),
     "query": ("string", "For search: the words to find")},
    required=["action"],
    approval="ask",
    keywords=["crawl", "sitemap", "whole site", "entire site", "all pages", "every page", "the docs",
              "documentation site"],
    guide="To answer from a whole website or its documentation rather than one page, use crawl_site: "
    "action=map when you only need to find the right address, action=crawl with the docs folder's address "
    "to read it in, then action=search to find the part that answers the question and action=read for "
    "the full page. Keep the limit as small as the question needs; one page is still read_web_page.",
)
async def crawl_site(args, ctx):
    action = str(args.get("action") or "").strip().lower()
    if action not in ACTIONS:
        return f"Error: action must be one of {', '.join(ACTIONS)}."
    try:
        if action == "list":
            return site_reader.list_crawls(ctx.data_dir, args.get("crawl"), args.get("start"))
        if action == "read":
            return site_reader.read_crawled(ctx.data_dir, args.get("crawl"), args.get("page"), args.get("start"))
        if action == "search":
            return site_reader.search_crawled(ctx.data_dir, args.get("crawl"), args.get("query"))
        if not str(args.get("url") or "").strip():
            return "Error: say where to start with url."
        if action == "map":
            return await site_reader.site_map(args["url"], args.get("limit") or 100, args.get("match") or "")
        return await site_reader.crawl(args["url"], ctx.data_dir, args.get("limit") or 20,
                                       args.get("match") or "", args.get("whole_site") is True)
    except web.WebError as e:
        return str(e)


@toolkit.tool(
    "extract_web_data",
    "Pull named values out of one to five web pages and get them back as JSON: prices, dates, names, "
    "specifications, table rows. Each page is fetched and read by the chat model, which fills in the "
    "values you name and leaves null where the page does not say.",
    {"urls": ("string", "The page addresses, separated by spaces or commas, at most five"),
     "fields": ("string", 'What to pull out: names separated by commas ("price, release date, publisher"), or '
                          'a JSON object of name: description ({"price": "current price with currency"})'),
     "instructions": ("string", "Optional. Anything that narrows it, such as which product on the page")},
    required=["urls", "fields"],
    approval="ask",
    keywords=["extract", "scrape", "pull out", "structured data"],
    guide="When the user wants the same facts from several pages (prices, specs, dates) or one page's "
    "data as a table or JSON, use extract_web_data rather than reading each page yourself. Its values "
    "are what a model read off the page: check anything that matters against the page.",
)
async def extract_web_data(args, ctx):
    try:
        return await site_reader.extract(ctx.cfg, args.get("urls"), args.get("fields"),
                                         str(args.get("instructions") or ""))
    except web.WebError as e:
        return f"Error: {e}"
