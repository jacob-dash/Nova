"""Quick lookups for the Discord bridge's ! commands (see bridge.mjs).

The bridge runs this once per command, with Nova's own Python, and posts what
it prints in the owner's DM. Nothing goes through the language model: each
lookup reads the same source Nova's tools read, with the same code, so the
answer is the plain numbers, at once, and costs nothing.

    lookup.py market [SYMBOL] [RANGE]   the Market Wall (plugins/market_wall.py)
    lookup.py calendar [DAYS] [START]   the calendar (plugins/mailspring.py)
    lookup.py news [words...]           NewsMap's events (app/newsmap.py)
    lookup.py anime [words...]          next episodes from the AniList account
                                        connected in NewsMap (app/newsmap.py)
    lookup.py animeadd "TITLE [STATUS]"  put a show on that AniList list
    lookup.py animedel "TITLE" | "#ID"   find, then remove, one entry on it
    lookup.py subdomains DOMAIN         public certificate names
    lookup.py hosts DOMAIN              resolve known subdomains, group by IP
    lookup.py whois DOMAIN              domain registration (RDAP), expiry first
    lookup.py expand URL                HTTP redirect chain
    lookup.py sherlock USER [SITE,...]   public username profiles
    lookup.py maigret USER [SITE,...]    the same with maigret (top 1500 of ~3000 sites)
    lookup.py ip [ADDRESS]               IP geolocation / network
    lookup.py ipgeolocation ADDRESS      one public IP's location, plain text
    lookup.py claudeusage                Claude subscription limits used and left
    lookup.py keys [check]               API key health from NetGuard (check: try every key again now)
    lookup.py wifi [nearby]              local Windows Wi-Fi details
    lookup.py webcam                     camera inventory, no recording
    lookup.py metadata PATH              local file properties
    lookup.py github URL [--no-commits]  public email candidates + sources
    lookup.py records "QUERY [OPTIONS]" public records, formatted for Discord
    lookup.py courts "[STATE] [OPTIONS]" official record source directory
    lookup.py recordread "URL [--start N]" read one result page
    lookup.py oracle|vin|wallet|... "TEXT" the lookups in app/lookups (registry there)

Everything here is read-only except animeadd and animedel, which change the
owner's AniList list the same way Nova's newsmap_anime_add and
newsmap_anime_remove tools do. Whatever goes wrong is printed as one plain line
for the DM, never a traceback."""
import asyncio
import importlib.util
import json
import re
import shlex
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import newsmap, toolkit  # noqa: E402

NEWS_SHOWN = 8
WATCHING = ("CURRENT", "REPEATING")


def plugin(name):
    """One of Nova's plugins, loaded alone (the rest are never imported)."""
    spec = importlib.util.spec_from_file_location(f"nova_plugin_{name}", ROOT / "plugins" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def market(args):
    symbol = args[0].upper().lstrip("$") if args else ""
    span = args[1].upper() if len(args) > 1 else "1D"
    text = await plugin("market_wall").market_wall({"symbol": symbol, "range": span}, toolkit.ctx)
    # Written for Nova, who can go and search; in the DM there is nobody to.
    return text.replace(" Look the symbol up on the web instead.", "")


async def calendar(args):
    asked = {"days": int(args[0]) if args else 1}
    if len(args) > 1:
        asked["start"] = args[1]
    text = await asyncio.to_thread(plugin("mailspring").check_calendar, asked, toolkit.ctx)
    lines = text.splitlines()
    if lines and lines[0].startswith("[Read from"):   # a note for the model, not for the owner
        lines = lines[1:]
    return "\n".join(lines)


async def news(args):
    query = " ".join(args)
    lines = (await newsmap.news(toolkit.ctx.cfg, query)).splitlines()
    events = [line for line in lines if line.startswith("- ")]
    if not events:
        return "\n".join(lines)
    out = [lines[0], *events[:NEWS_SHOWN]]
    if len(events) > NEWS_SHOWN:
        out.append(f"(Showing the top {NEWS_SHOWN}. `!news <words>` narrows it down.)")
    return "\n".join(out)


async def anime(args):
    terms = [a.lower() for a in args]
    lists = await newsmap._anime_lists(toolkit.ctx.cfg)
    entries = [e for l in lists for e in l.get("entries") or [] if e.get("media")]
    if terms:   # a title: anything on the list, whatever its status
        def title_text(e):
            return " ".join(str(v or "") for v in e["media"]["title"].values()).lower()
        entries = [e for e in entries if all(t in title_text(e) for t in terms)]
        if not entries:
            return f"Nothing on the anime list matches '{' '.join(args)}'."
    else:
        entries = [e for e in entries if e.get("status") in WATCHING]
        if not entries:
            return "Nothing on the anime list is marked as watching."
    seen = set()
    entries = [e for e in entries if not (id(e["media"]) in seen or seen.add(id(e["media"])))]

    def name(e):
        title = e["media"]["title"]
        return title.get("english") or title.get("romaji") or title.get("native") or "?"

    airing = sorted((e for e in entries if e["media"].get("nextAiringEpisode")),
                    key=lambda e: e["media"]["nextAiringEpisode"]["airingAt"])
    rest = [e for e in entries if not e["media"].get("nextAiringEpisode")]
    out = []
    if airing:
        out.append("**Next episodes**" + ("" if terms else " for what you're watching") + ", soonest first:")
        for e in airing:
            upcoming = e["media"]["nextAiringEpisode"]
            at, seen_to = int(upcoming["airingAt"]), e.get("progress") or 0
            # Discord shows <t:...> in the reader's own time zone.
            line = f"- **{name(e)}**: episode {upcoming['episode']} <t:{at}:F> (<t:{at}:R>)"
            behind = upcoming["episode"] - 1 - seen_to
            if behind > 0:
                line += f". You're on {seen_to}, {behind} behind"
            out.append(line)
    if rest and airing and not terms:   # the question was what is coming, so only count the rest
        out.append(f"{len(rest)} more on your watching list have no episode scheduled. `!anime <title>` looks one up.")
    elif rest:
        quiet = []
        for e in rest[:15]:
            state = {"FINISHED": "finished airing", "NOT_YET_RELEASED": "not out yet"}.get(e["media"].get("status"), "no date announced")
            quiet.append(f"{name(e)} ({state}, you're on {e.get('progress') or 0} of {e['media'].get('episodes') or '?'})")
        more = f", and {len(rest) - 15} more" if len(rest) > 15 else ""
        out.append(("No episode scheduled: " if airing else "Nothing here has an episode scheduled: ") + "; ".join(quiet) + more + ".")
    return "\n".join(out)


# The status words !animeadd takes at the end, after the title.
ANIME_STATUS_WORDS = {"planning", "plan", "planned", "watching", "current", "completed", "finished",
                      "paused", "hold", "dropped", "rewatching", "repeating"}
ANIME_ID = re.compile(r"^(?:#|id:)(\d{1,9})$", re.IGNORECASE)


def anime_words(args):
    """(title, AniList id or None, status word) from what was typed. A number
    on its own is a title (there is an anime called 86); an id is written #ID."""
    words = " ".join(args).split()
    status = ""
    if len(words) > 1 and words[-1].lower().strip(".,") in ANIME_STATUS_WORDS:
        status = words.pop().lower().strip(".,")
        if len(words) > 1 and words[-1].lower() in ("as", "to", "under"):
            words.pop()
    found = ANIME_ID.match(words[0]) if len(words) == 1 else None
    return ("", int(found.group(1)), status) if found else (" ".join(words), None, status)


async def animeadd(args):
    title, media_id, status = anime_words(args)
    if not title and not media_id:
        return ANIMEADD_USAGE
    return await newsmap.anime_add(toolkit.ctx.cfg, title, status, media_id, voice="discord")


async def animedel(args):
    words = " ".join(args).split()
    if not words:
        return ANIMEDEL_USAGE
    found = ANIME_ID.match(words[0]) if len(words) == 1 else None
    if found:
        return await newsmap.anime_remove(toolkit.ctx.cfg, media_id=int(found.group(1)), voice="discord")
    return await newsmap.anime_remove(toolkit.ctx.cfg, " ".join(words), voice="discord")


ANIMEADD_USAGE = ("Use it like `!animeadd Frieren` (adds to Planning) or `!animeadd Frieren watching`. "
                  "Statuses: planning, watching, completed, paused, dropped, rewatching. "
                  "`!animeadd #ID [status]` picks an exact AniList id.")
ANIMEDEL_USAGE = "Use `!animedel TITLE` to find the entry, then `!animedel #ID` to remove it."


async def domain_lookup(kind, args):
    if len(args) != 1:
        target = "https://example.com/link" if kind == "expand" else "example.com"
        return f"Use it like `!{kind} {target}`."
    module = plugin("domain_tools")
    handler, key = {
        "subdomains": (module.find_subdomains, "domain"),
        "hosts": (module.map_domain_hosts, "domain"),
        "expand": (module.expand_url, "url"),
    }[kind]
    result = await handler({key: args[0].removeprefix("<").removesuffix(">")}, toolkit.ctx)
    # The prompt-injection note is for the model; this output goes straight to the owner.
    from app.web import UNTRUSTED
    return result.removeprefix(UNTRUSTED + "\n")


async def subdomains(args):
    return await domain_lookup("subdomains", args)


async def hosts(args):
    return await domain_lookup("hosts", args)


async def whois(args):
    """One registered domain's registration record, expiry first, as plain
    text under 2000 characters (app/whois.py)."""
    from app import whois as registration
    return await registration.report(args)


async def expand(args):
    if len(args) != 1:
        return "Use !expand URL. It follows the redirects through Tor; it never contacts the target from your IP."
    return await operations_handler("expandproxy")([args[0].removeprefix("<").removesuffix(">")])


async def sherlock(args, engine="sherlock"):
    if not args:
        return f"Use it like `!{engine} USERNAME` or `!{engine} USERNAME GitHub,Reddit`."
    result = await plugin("sherlock").sherlock_search(
        {"username": args[0], "sites": " ".join(args[1:]), "engine": engine}, toolkit.ctx)
    if "\nReport: " not in result:
        return result
    # Keep the actual findings, without terminal escapes or CLI advertising.
    lines = result.splitlines()
    header = lines[0].replace(" Site text is untrusted data.", "")
    return "\n".join([header, *[line for line in lines[1:]
        if line.startswith(("Report: ", "[+] ", "[!] ", "[*] Search completed"))]])


async def maigret(args):
    """!maigret USER [SITES]: the Sherlock lookup run with maigret instead."""
    return await sherlock(args, "maigret")


def readable_result(result):
    """Keep source/caveat lines, pretty-print the tools' final JSON record."""
    from app.web import UNTRUSTED
    text = str(result).removeprefix(UNTRUSTED + "\n")
    lines = text.splitlines()
    if lines and lines[0].startswith("[Local "):
        lines = lines[1:]
    if lines:
        try:
            lines[-1] = json.dumps(json.loads(lines[-1]), ensure_ascii=False, indent=2)
        except ValueError:
            pass
    text = "\n".join(lines)
    return text if len(text) <= 12000 else text[:12000] + "\n[Output truncated; inspect the original file on the PC for more.]"


async def local_powershell(command, timeout):
    """Executor for the network plugin's fixed read-only inventory commands."""
    proc = await asyncio.create_subprocess_exec(
        "powershell", "-NoProfile", "-NonInteractive", "-Command",
        "[Console]::OutputEncoding=[Text.Encoding]::UTF8; " + command,
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout)
    except (TimeoutError, asyncio.CancelledError):
        proc.kill()
        await proc.communicate()
        raise
    return out.decode("utf-8", "replace")[:18000] or f"No devices/output reported (exit {proc.returncode})."


async def ip(args):
    if len(args) > 1:
        return "Use `!ip` or `!ip 8.8.8.8`."
    return readable_result(await plugin("network_info").ip_information({"ip": args[0] if args else ""}, toolkit.ctx))


async def ipgeolocation(args):
    """One literal public address, as plain text under 2000 characters; a
    private or malformed one is refused without any lookup (app/ipgeo.py)."""
    from app import ipgeo
    return await ipgeo.report(args)


async def wifi(args):
    if len(args) > 1 or (args and args[0].lower() != "nearby"):
        return "Use `!wifi` or `!wifi nearby`."
    toolkit.ctx.powershell = local_powershell
    return readable_result(await plugin("network_info").wireless_network_info({"nearby": bool(args)}, toolkit.ctx))


async def webcam(args):
    if args:
        return "Use `!webcam` (no arguments)."
    toolkit.ctx.powershell = local_powershell
    return readable_result(await plugin("network_info").webcam_information({}, toolkit.ctx))


async def metadata(args):
    if len(args) != 1:
        return "Use `!metadata URL`, attach an image with `!metadata`, or give a local file path."
    target = args[0].removeprefix("<").removesuffix(">")
    inspector = plugin("file_metadata").inspect_file_metadata
    if target.lower().startswith(("http://", "https://")):
        from plugins._metadata_url import inspect_url
        result = await inspect_url(target, inspector, toolkit.ctx)
    else:
        result = await asyncio.to_thread(inspector, {"path": target}, toolkit.ctx)
    return readable_result(result)


async def github(args):
    if not args or len(args) > 2 or (len(args) == 2 and args[1] != "--no-commits"):
        return "Use `!github https://github.com/OWNER/REPO [--no-commits]`."
    result = await plugin("github_contacts").github_contact_emails(
        {"url": args[0].removeprefix("<").removesuffix(">"), "include_commits": len(args) == 1}, toolkit.ctx)
    try:
        data = json.loads(result.splitlines()[-1])
    except (ValueError, IndexError):
        return readable_result(result)
    emails = data.get("emails", [])
    lines = [f"**GitHub email candidates: {len(emails)}** (showing up to 20)",
             "Ownership/deliverability unverified. Commit addresses may be stale or forged."]
    for row in emails[:20]:
        lines.append(f"- {row['email']}")
        for evidence in row.get("evidence", [])[:3]:
            lines.append(f"  {evidence['kind']}: <{evidence['source']}>")
    if not emails:
        lines.append("No matches in the checked sources; this is not proof that no email exists.")
    lines.append(f"Excluded {data.get('excluded_noreply_addresses', 0)} GitHub no-reply addresses.")
    lines.extend(data.get("notes", []))
    return "\n".join(lines)


RECORD_HELP = """**Public records** — direct lookups, no language model
`!records Brown v Board of Education 1954`
`!records CASE NUMBER --source recap`
`!records Microsoft --source sec`
`!records parcel search --category property --state PA --county "Allegheny"`
`!courts` — nationwide sources and available state codes
`!courts New York` — official court routes for one state
`!recordsources --category business --state PA`
`!recordread URL` — read a result page
`!recordread URL --start 6000` — continue a long page
Filters: `--category court|business|property|campaign|government`, `--state CODE`, `--county "NAME"`, `--source ID`, `--limit 1..6` (per source).
Use double quotes for multiword flag values. Omit state for nationwide. County requires state.
Searches cover indexed pages/archives; some portals require manual search or login. PDFs need manual viewing. Empty results never prove that no records exist."""


def record_options(kind, args):
    """Parse the raw Discord text without a shell, preserving names like O'Connor."""
    raw = " ".join(args).strip()
    if raw in ("--help", "-h", "help") or (not raw and kind != "courts"):
        return None
    if len(raw) > 2000:
        raise ValueError("Keep the command under 2,000 characters.")
    lexer = shlex.shlex(raw, posix=True)
    lexer.whitespace_split = True
    lexer.commenters = ""
    lexer.quotes = '"'  # Apostrophes in names (O'Connor) are ordinary text.
    lexer.escape = ""   # Arguments are data, not shell escape sequences.
    tokens = list(lexer)
    allowed = {"start"} if kind == "recordread" else {"category", "state", "county", "source"}
    if kind == "records":
        allowed.add("limit")
    options, words, literal = {}, [], False
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token == "--" and not literal:
            literal = True
        elif token.startswith("--") and not literal:
            key, equal, value = token[2:].partition("=")
            if key not in allowed:
                raise ValueError(f"Unknown option --{key}. Use `!records --help` for syntax.")
            if key in options:
                raise ValueError(f"Give --{key} only once.")
            if not equal:
                index += 1
                if index >= len(tokens) or tokens[index].startswith("--"):
                    raise ValueError(f"Give a value after --{key}.")
                value = tokens[index]
            if not value.strip():
                raise ValueError(f"Give a value after --{key}.")
            options[key] = value
        else:
            words.append(token)
        index += 1
    if kind == "recordread":
        if len(words) != 1:
            raise ValueError("Use `!recordread URL [--start NUMBER]`.")
        url = words[0].removeprefix("<").removesuffix(">")
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
            raise ValueError("Use a public http/https URL without embedded login details.")
        start = options.get("start", "0")
        if not re.fullmatch(r"\d{1,9}", start):
            raise ValueError("--start must be a nonnegative character offset.")
        return {"url": url, "start": int(start)}
    from plugins._record_sources import SOURCES, normalize_state, select_sources
    if kind == "courts" and words:
        if "state" in options:
            raise ValueError("Give the state once, either after !courts or with --state.")
        options["state"] = " ".join(words)
    if "limit" in options:
        if not re.fullmatch(r"[1-6]", options["limit"]):
            raise ValueError("--limit must be 1 to 6 results per source.")
        options["limit"] = int(options["limit"])
    if options.get("source"):
        options["source"] = options["source"].lower()
        found = next((s for s in SOURCES if s["id"] == options["source"]), None)
        if found and "category" not in options:
            options["category"] = found["category"]
    options["category"] = options.get("category", "court").lower()
    options["state"] = normalize_state(options.get("state"))
    if options.get("county") and not options["state"]:
        raise ValueError("Give --state with --county to select the correct jurisdiction.")
    select_sources(options["category"], options["state"], options.get("county", ""), options.get("source", ""))
    if kind == "records":
        query = " ".join(words).strip()
        if not query or len(query) > 300:
            raise ValueError("Give a search query of 1 to 300 characters. Use `!records --help` for examples.")
        options["query"] = query
    return options


def record_text(value, limit=400):
    """Render source text as text, without giving it control of Discord formatting."""
    text = re.sub(r"\s+", " ", str(value or "")).strip()[:limit]
    return re.sub(r"([\\`*_~|\[\]<>])", r"\\\1", text)


def record_link(url):
    # Angle brackets suppress previews; escape characters that could end them.
    return "<" + str(url).replace("<", "%3C").replace(">", "%3E").replace("\n", "").replace("\r", "") + ">"


def format_record_search(data):
    if data.get("error"):
        return "Public-record search: " + record_text(data["error"])
    rows = data.get("results", [])
    total = data.get("result_count", len(rows))
    location = data.get("state", "nationwide")
    if data.get("county"):
        location = str(data["county"]) + ", " + location
    labels = {"partial_results": "partial coverage", "incomplete_search": "incomplete search",
              "unavailable": "search unavailable", "no_results": "no indexed matches", "results": "results"}
    lines = [f"**Public records: {total} result{'s' if total != 1 else ''}** — {labels.get(data.get('status'), 'search')}",
             f"Query: {record_text(data.get('query'))} | {record_text(location)} | {record_text(data.get('category'))}"]
    for n, row in enumerate(rows[:10], 1):
        lines.extend([f"\n**{n}. {record_text(row.get('title') or 'Untitled record', 200)}**", record_link(row["url"])])
        facts = [row.get("court"), "Case " + str(row["case_number"]) if row.get("case_number") else "",
                 "Filed " + str(row["filed"]) if row.get("filed") else ""]
        if any(facts):
            lines.append(" | ".join(record_text(f) for f in facts if f))
        if row.get("snippet"):
            lines.append(record_text(row["snippet"], 300))
        lines.append("Sources: " + ", ".join(record_text(s) for s in row.get("source_ids", [])) + "; original record not yet read.")
    if total > 10:
        lines.append(f"\nShowing 10 of {total}; narrow the query or choose --source ID.")
    lines.append("\n**Source coverage**")
    statuses = {"results": "matches", "no_indexed_results": "no indexed matches", "no_archive_results": "no archive matches",
                "unavailable": "unavailable; retry or open portal", "manual_search_required": "manual search required"}
    for source in data.get("sources", []):
        note = statuses.get(source.get("status"), str(source.get("status", "unknown")))
        if source.get("api_status") == "unavailable":
            note += "; API unavailable, used web index"
        lines.append(f"- {record_text(source.get('source_name'))}: {note}")
        if source.get("status") != "results" and source.get("portal_url"):
            lines.append("  " + record_link(source["portal_url"]))
        if source.get("more_available"):
            lines.append("  More archive results: " + record_link(source["portal_url"]))
    lines.extend(["\nSearch snippets are leads, not verified findings. Empty results never prove no records exist; a name match does not establish identity or guilt.",
                  "Read a result: `!recordread URL`. Filters: `!records --help`.",
                  "Retrieved: " + record_text(data.get("retrieved_at", "unknown"))])
    return "\n".join(lines)


def format_record_sources(data):
    if data.get("error"):
        return "Record sources: " + record_text(data["error"])
    sources = data.get("sources", [])
    state_routes = [s for s in sources if s.get("state") and s.get("id", "").startswith("courts-")]
    collapse = len(state_routes) > 1
    lines = ["**Public-record sources** — " + record_text(data.get("state", "nationwide"))]
    for source in sources:
        if collapse and source in state_routes:
            continue
        lines.extend([f"\n**{record_text(source['name'])}** (`{source['id']}`)", record_link(source["url"]),
                      record_text(source["access"]), record_text(source["note"], 350)])
    if collapse:
        codes = ", ".join(s["state"] for s in state_routes)
        lines.extend([f"\n**Official court routes: all 50 states + DC**\n{codes}",
                      "Use `!courts PA` or `!courts New York` for a state's links."])
    lines.extend(["\nThese are source routes, not complete database coverage. Manual portals may require login or fees.",
                  "Search: `!records QUERY --source ID` or `!records --help`."])
    return "\n".join(lines)


async def record_lookup(kind, args):
    try:
        options = record_options(kind, args)
    except ValueError as e:
        return record_text(e, 600) + "\nUse `!records --help` for examples."
    if options is None:
        return RECORD_HELP
    module = plugin("public_records")
    if kind == "courts":
        data = json.loads(await asyncio.to_thread(module.public_record_sources, options, toolkit.ctx))
        return format_record_sources(data)
    if kind == "records":
        data = json.loads(await module.search_public_records(options, toolkit.ctx))
        return format_record_search(data)
    data = json.loads(await module.read_public_record(options, toolkit.ctx))
    if data.get("status") != "page_read":
        return "**Record could not be read**\n" + record_text(data.get("error") or data.get("text"), 1200) + "\nOpen the original portal manually: " + record_link(options["url"])
    from app.web import UNTRUSTED
    text = str(data.get("text", "")).replace(UNTRUSTED + "\n", "")
    continuation = re.search(r"To read on, call read_web_page again with start=(\d+)\.", text)
    if continuation:
        text = text.replace(continuation[0], "Use the continuation command below.")
    # Preserve page line breaks but escape its formatting, then add our own navigation.
    text = "\n".join(record_text(line, 6000) for line in text.splitlines())
    lines = ["**Public record page**", "Retrieved: " + record_text(data.get("retrieved_at", "unknown")),
             "Source text; verify identity, dates and disposition before drawing conclusions.", text]
    if continuation:
        lines.append(f"\nContinue: `!recordread {options['url']} --start {continuation[1]}`")
    return "\n".join(lines)


async def records(args):
    return await record_lookup("records", args)


async def courts(args):
    return await record_lookup("courts", args)


async def recordread(args):
    return await record_lookup("recordread", args)


async def discovery_lookup(kind, args):
    module = plugin("osint_discovery")
    usage = {
        "emails": "!emails example.com", "emailinfo": "!emailinfo user@example.com",
        "identity": "!identity GITHUB_USERNAME", "harvest": "!harvest example.com [crtsh,certspotter]",
    }
    if (not args or (kind in ("emails", "emailinfo", "identity") and len(args) != 1)
            or (kind == "harvest" and len(args) > 2)):
        return "Use `" + usage[kind] + "`."
    if kind == "harvest":
        handler, options = module.harvest_domain, {"domain": args[0], "sources": args[1] if len(args) == 2 else ""}
    else:
        handler, field = {"emails": (module.domain_email_search, "domain"),
                          "emailinfo": (module.email_domain_info, "target"),
                          "identity": (module.github_identity_links, "username")}[kind]
        options = {field: args[0]}
    output = await handler(options, toolkit.ctx)
    return readable_result(output)


async def emails(args):
    return await discovery_lookup("emails", args)


async def emailinfo(args):
    return await discovery_lookup("emailinfo", args)


async def identity(args):
    return await discovery_lookup("identity", args)


async def harvest(args):
    return await discovery_lookup("harvest", args)


PEOPLE_HELP = """**People and telephone search**
`!people NAME [--source idcrawl|registryfinder|findmypast|all] [--limit 1..6]`
`!idcrawl NAME`, `!registryfinder NAME`, `!findmypast NAME`
`!peoplesources` - source directory and phone-service links
`!phone +442079460018` - local validation and public web mentions
`!phone (202) 555-0123 --region US` - national number with explicit country
`!phoneinfo +442079460018` - local numbering metadata only
Phone searches accept `--limit 1..6`. Registry Finder means gift registries, as listed in OSINT Framework.
Indexed snippets are unverified leads, not direct provider database results. Accounts/subscriptions may be needed on the original sites. Phone metadata does not identify an owner or current location."""


def people_options(kind, args):
    raw = " ".join(args).strip()
    if raw in ("help", "-h", "--help") or (not raw and kind != "peoplesources"):
        return None
    if len(raw) > 2000:
        raise ValueError("Keep the command under 2,000 characters.")
    lexer = shlex.shlex(raw, posix=True)
    lexer.whitespace_split, lexer.commenters, lexer.quotes, lexer.escape = True, "", '"', ""
    tokens = iter(lexer)
    options, words, literal = {}, [], False
    allowed = ({"region", "limit"} if kind == "phone" else {"region"} if kind == "phoneinfo"
               else set() if kind == "peoplesources" else {"source", "limit"} if kind == "people" else {"limit"})
    for token in tokens:
        if token == "--" and not literal:
            literal = True
        elif token.startswith("--") and not literal:
            key, equal, value = token[2:].partition("=")
            if key not in allowed or key in options:
                raise ValueError(f"Unknown or repeated option --{key}.")
            if not equal:
                value = next(tokens, "")
            if not value.strip() or value.startswith("--"):
                raise ValueError(f"Give a value after --{key}.")
            options[key] = value
        else:
            words.append(token)
    if "limit" in options:
        if not re.fullmatch(r"[1-6]", options["limit"]):
            raise ValueError("--limit must be from 1 to 6.")
        options["limit"] = int(options["limit"])
    if kind == "peoplesources":
        if words:
            raise ValueError("Use !peoplesources without arguments.")
    else:
        value = " ".join(words).strip()
        if not value:
            raise ValueError("Supply a name or phone number.")
        options["number" if kind in ("phone", "phoneinfo") else "query"] = value
        if kind in ("idcrawl", "registryfinder", "findmypast"):
            options["source"] = kind
    return options


def format_people_result(data):
    if data.get("error"):
        return "Search: " + record_text(data["error"], 600)
    lines = ["**People / telephone lookup** - " + record_text(data.get("status"))]
    if data.get("query"):
        lines.append("Query: " + record_text(data["query"]))
    number = data.get("number")
    if number:
        for key in ("e164", "international", "possible", "valid", "region", "number_type", "numbering_area", "original_carrier", "numbering_time_zones"):
            lines.append(record_text(key.replace("_", " ")) + ": " + record_text(number.get(key)))
        lines.append(record_text(number.get("method")))
    if "results" in data:
        lines.append(f"\nPublic web matches: {data.get('result_count', 0)}")
        for row in data["results"]:
            lines.extend(["\n**" + record_text(row.get("title") or "Untitled", 200) + "**",
                          record_link(row["url"]), record_text(row.get("snippet"), 500),
                          record_text(row.get("source_id") or row.get("evidence"))])
    for source in [*data.get("sources", []), *data.get("phone_sources", [])]:
        lines.extend(["\n**" + record_text(source["name"]) + "**" + (" (`" + source["id"] + "`)" if source.get("id") else ""),
                      record_link(source["url"]), record_text(source.get("note"), 500)])
        if source.get("status"):
            lines.append("Index: " + record_text(source["status"]))
    lines.extend(["\n" + record_text(data.get("coverage_note"), 700), "Retrieved: " + record_text(data.get("retrieved_at"))])
    return "\n".join(lines)


async def people_lookup(kind, args):
    try:
        options = people_options(kind, args)
    except ValueError as e:
        return record_text(e, 600) + "\n" + PEOPLE_HELP
    if options is None:
        return PEOPLE_HELP
    module = plugin("people_search")
    if kind == "peoplesources":
        result = module.people_search_sources(options, toolkit.ctx)
    elif kind == "phoneinfo":
        result = module.phone_information(options, toolkit.ctx)
    elif kind == "phone":
        result = await module.search_phone(options, toolkit.ctx)
    else:
        result = await module.search_people(options, toolkit.ctx)
    return format_people_result(json.loads(result))


def people_handler(kind):
    async def handler(args):
        return await people_lookup(kind, args)
    return handler


async def research_command(kind, args):
    from app import osint
    from app.research import store
    disabled = {str(v).lower().removesuffix(".py") for v in toolkit.ctx.cfg.get("disabled_tools", [])}
    if "research" in disabled:
        return "Research tools are disabled."
    provider = {"vt": "virustotal", "urlscan": "urlscan", "exposure": "internetdb", "breaches": "xposedornot"}.get(kind)
    if provider:
        if "osint_lookup" in disabled:
            return "OSINT lookups are disabled."
        if len(args) != 1:
            return "Provide exactly one target."
        data = await osint.lookup(toolkit.ctx, provider, args[0])
        return "\n".join([record_text(provider + ": " + data["target"]),
            "Status: " + record_text(data["status"]), record_text(data.get("detail"), 1500),
            record_link(data["source_url"]) if data.get("source_url") else "",
            record_text(json.dumps(data.get("data"), ensure_ascii=False, indent=2), 16000),
            "Retrieved: " + record_text(data["retrieved_at"])])
    db = store(toolkit.ctx)
    if kind == "investigations":
        data = db.list("investigation")
    elif kind == "research":
        data = db.search(" ".join(args))
    elif kind == "researchjob":
        data = [db.get(args[0], "job")] if args else db.list("job", limit=20)
    else:
        if "daily_briefing" in disabled:
            return "Briefing tool is disabled."
        # Only load the existing public sources needed by this read-only command.
        for module in ("market_wall", "reminders"):
            if module not in disabled:
                plugin(module)
        data = await plugin("research").briefing_data(toolkit.ctx)
    return record_text(json.dumps(data, ensure_ascii=False, indent=2), 22000)


def research_handler(kind):
    async def handler(args):
        return await research_command(kind, args)
    return handler


SOURCE_HELP = {
    "wayback": "Use `!wayback [list] URL [FROM [TO]]`, `!wayback read URL DATE`, or `!wayback compare URL FROM TO`. Dates are YYYY-MM-DD or exact 14-digit timestamps. Optional `--case ID`, and `--selector CSS` for read/compare.",
    "pagecapture": "Use `!pagecapture URL [--selector CSS] [--case ID]`.",
    "pagewatch": "Use `!pagewatch create CASE_ID URL [--hours 24] [--selector CSS]`, `!pagewatch list`, or `!pagewatch show|changes|pause|resume|check WATCH_ID`.",
    "company": "Use `!company NAME [--provider gleif|edgar] [--jurisdiction CODE]` (edgar: US SEC filers by name, ticker or CIK), `!company --lei LEI`, or `!company --number NUMBER --jurisdiction CODE`. Optional `--case ID`.",
    "reverse": "Use `!reverse` for manual links. Use `!reverse --submit IMAGE_URL [--provider saucenao|tineye] [--case ID]`, or attach one image to `!reverse --submit`. Submits a metadata-free copy to TinEye when its paid key is set, otherwise to SauceNAO (anime, manga and art; 100 free searches a day).",
}
SOURCE_TOOLS = {"wayback": "web_archive", "pagecapture": "capture_public_page",
                "company": "lookup_company_registry", "reverse": "reverse_image_search",
                "pagewatch": "research_watch"}


def source_options(kind, raw, attachment=""):
    fields = {
        "wayback": {"--selector": "selector", "--case": "investigation"},
        "pagecapture": {"--selector": "selector", "--case": "investigation"},
        "pagewatch": {"--selector": "selector", "--hours": "interval_hours"},
        "company": {"--provider": "provider", "--jurisdiction": "jurisdiction", "--number": "registration_number",
                    "--lei": "lei", "--case": "investigation"},
        "reverse": {"--case": "investigation", "--provider": "provider"},
    }[kind]
    options, words = {}, []
    tokens = iter(shlex.split(raw))
    for word in tokens:
        if word.startswith("--"):
            field = fields.get(word)
            value = next(tokens, None) if field else None
            if not value or value.startswith("--") or field in options:
                raise ValueError(SOURCE_HELP[kind])
            options[field] = value
        else:
            words.append(word)
    if kind == "wayback":
        action = words.pop(0).lower() if words and words[0].lower() in ("list", "read", "compare") else "list"
        expected = {"list": (1, 3), "read": (2, 2), "compare": (3, 3)}[action]
        if not expected[0] <= len(words) <= expected[1] or (action == "list" and "selector" in options):
            raise ValueError(SOURCE_HELP[kind])
        return dict(options, action=action, **dict(zip(("url", "from_date", "to_date"), words)))
    if kind == "pagecapture" and len(words) == 1:
        return dict(options, url=words[0])
    if kind == "pagewatch":
        action = words.pop(0).lower() if words else "list"
        if action == "list" and not words and not options:
            return {"action": action}
        if action == "create" and len(words) == 2:
            if "interval_hours" in options:
                options["interval_hours"] = float(options["interval_hours"])
            return dict(options, action=action, investigation=words[0], target=words[1], provider="webpage", target_type="url")
        if action in ("show", "changes", "pause", "resume", "check") and len(words) == 1 and not options:
            return {"action": action, "watch_id": words[0]}
    if kind == "company" and (words or "lei" in options or "registration_number" in options):
        return dict(options, **({"query": " ".join(words)} if words else {}))
    if kind == "reverse" and bool(attachment) != bool(words) and len(words) <= 1:
        return dict(options, **({"path": attachment} if attachment else {"image_url": words[0]}))
    raise ValueError(SOURCE_HELP[kind])


def _page_diff_lines(change):
    if not change["changed"]:
        return ["The readable text is unchanged."]
    lines = [record_text(line, 500) for line in change["unified_diff"].splitlines()]
    return lines + (["Diff shortened."] if change["truncated"] else [])


def _watch_lines(watch):
    selector = " · " + record_text(watch["selector"]) if watch.get("selector") else ""
    return [record_text(watch["status"]) + " · " + record_text(watch["last_status"]) +
            f" · every {watch['interval_hours']:g}h" + selector,
            record_link(watch["target"]), f"Watch ID: `{watch['id']}`",
            record_text(watch.get("last_error"), 300)]


def format_source_result(kind, result, action=""):
    if kind == "pagewatch":
        if action == "list":
            return "\n\n".join("\n".join(filter(None, _watch_lines(w))) for w in result if w["provider"] == "webpage") or "No webpage watches."
        if action == "changes":
            lines = []
            for alert in result:
                lines.extend([record_text(alert["retrieved_at"]), record_link(alert["source_url"]),
                              *_page_diff_lines(alert["diff"]),
                              "Evidence " + " → ".join(f"`{alert[key]}`" for key in ("before_evidence_id", "evidence_id") if alert.get(key)),
                              ""])
            return "\n".join(lines) or "No webpage changes recorded."
        return "\n".join(filter(None, _watch_lines(result)))
    rows = result["data"]
    lines = [record_text(result["detail"], 500)]
    if result.get("source_url") and kind != "reverse":
        lines.append(record_link(result["source_url"]))
    if kind == "wayback" and (action == "list" or result["status"] == "same_capture"):
        lines += [record_text(row["timestamp"]) + " UTC " + record_link(row["url"]) for row in rows or []]
    elif kind == "wayback" and action == "compare" and rows:
        for side in ("before", "after"):
            lines.append(record_text(side.capitalize() + " · " + rows[side]["timestamp"]) + " UTC " + record_link(rows[side]["url"]))
        lines.extend(_page_diff_lines(rows["diff"]))
    elif kind in ("wayback", "pagecapture") and rows:
        if rows.get("timestamp"):
            lines.append(record_text(rows["timestamp"]) + " UTC")
        lines.append(record_text(rows["title"]))
        lines.extend(record_text(line, 700) for line in rows["text"].splitlines())
        if rows["text_truncated"]:
            lines.append("Excerpt shortened.")
    elif kind == "company":
        for row in rows or []:
            lines.extend(["", "**" + record_text(row.get("name")) + "**",
                          " · ".join(record_text(row.get(field)) for field in ("jurisdiction", "registration_number", "lei") if row.get(field)),
                          " · ".join(label + " " + record_text(row[field]) for field, label in
                                     (("entity_status", "Entity status"), ("lei_registration_status", "LEI status"),
                                      ("company_status", "Company status"), ("incorporation_date", "Incorporated")) if row.get(field)),
                          record_link(row["url"])])
            if row.get("registry_url"):
                lines.append("Official registry " + record_link(row["registry_url"]))
            if row.get("cik"):   # SEC EDGAR
                lines.insert(len(lines) - 1, " · ".join(filter(None, (
                    "CIK " + record_text(row["cik"]),
                    "Tickers " + record_text(", ".join(row.get("tickers") or [])) if row.get("tickers") else "",
                    record_text(row.get("industry")), "Incorporated in " + record_text(row["state_of_incorporation"]) if row.get("state_of_incorporation") else "",
                    record_text(row.get("business_address"))))))
                if row.get("former_names"):
                    lines.append("Formerly " + record_text("; ".join(row["former_names"])))
                lines.extend(record_text(f["form"]) + " filed " + record_text(f["date"]) + (" " + record_link(f["url"]) if f.get("url") else "")
                             for f in row.get("recent_filings") or [])
    elif kind == "reverse":
        if result["status"] in ("manual", "needs_setup"):
            lines.extend(row["name"] + " " + record_link(row["url"]) for row in rows)
        else:
            for row in rows or []:
                if "domain" not in row:   # SauceNAO: similarity percent, title and creator
                    lines.extend(["", " · ".join(filter(None, (record_text(row.get("title")) or "Untitled", record_text(row.get("creator")),
                                                               record_text(row.get("index")), f"{row['score']:.0f}% similar"))),
                                  *(record_link(page["url"]) for page in row.get("pages") or [])])
                    continue
                score = str(row["score"]) if row["score"] is not None else "unavailable"
                lines.extend(["", record_text(row["domain"]) + " · match score " + record_text(score),
                              *(record_link(page["url"]) + " · crawled " + record_text(page["crawl_date"] or "date unknown")
                                for page in row["pages"])])
                if row["image_url"]:
                    lines.append("Matched image " + record_link(row["image_url"]))
    if result["status"] == "not_found":
        lines.append("No matches returned by this source.")
    if result.get("evidence_ids"):
        lines.append("Saved evidence " + ", ".join(f"`{id_}`" for id_ in result["evidence_ids"]))
    return "\n".join(lines)


async def source_command(kind, args):
    raw = args[0].strip() if args else ""
    disabled = {str(v).lower().removesuffix(".py").removeprefix("plugins/")
                for v in toolkit.ctx.cfg.get("disabled_tools", [])}
    name = SOURCE_TOOLS[kind]
    module = "research" if kind == "pagewatch" else "source_research"
    if module in disabled or name in disabled:
        return "This research tool is disabled."
    if raw in ("--help", "help") or len(args) > (2 if kind == "reverse" else 1):
        return SOURCE_HELP[kind]
    if kind == "reverse":
        if not raw:
            options = {"manual": True}
        elif not re.match(r"^--submit(?:\s|$)", raw):
            return SOURCE_HELP[kind]
        else:
            options = source_options(kind, raw[len("--submit"):], args[1] if len(args) == 2 else "")
    else:
        options = source_options(kind, raw)
    action = options.get("action", "")
    if kind == "pagewatch":
        from app.research import store
        if options.get("watch_id") and store(toolkit.ctx).get(options["watch_id"], "watch")["provider"] != "webpage":
            return "That ID does not belong to a webpage watch."
        if action in ("create", "check", "resume"):
            if "source_research" in disabled or "capture_public_page" in disabled:
                return "Webpage capture is disabled."
            if "capture_public_page" not in toolkit.registry:
                plugin("source_research")
    if name not in toolkit.registry:
        plugin(module)
    result = json.loads((await toolkit.registry[name].handler(options, toolkit.ctx)).split("\n", 1)[1])
    return format_source_result(kind, result, action)


def source_handler(kind):
    async def handler(args):
        try:
            return await source_command(kind, args)
        except (ValueError, TypeError) as exc:
            return record_text(exc, 500)
    return handler


def operations_handler(kind):
    async def handler(words):
        import inspect
        from app import operations
        raw = " ".join(words).strip()
        disabled = {str(v).lower().removesuffix(".py").removeprefix("plugins/") for v in toolkit.ctx.cfg.get("disabled_tools", [])}
        if kind == "ops":
            if not raw:
                return "Operations tools: " + ", ".join(operations.HANDLERS) + '. Use !ops TOOL {"action":"..."}. Full forms: /dashboard.'
            name, _, payload = raw.partition(" ")
            if name not in operations.HANDLERS:
                return "Unknown operations tool. Use !ops for the list."
            options = json.loads(payload or "{}")
        elif kind in ("privateurl", "dnssec"):
            name = {"privateurl": "inspect_url_private", "dnssec": "dnssec_observe"}[kind]
            if "research_safety" in disabled or name in disabled: return "This research tool is disabled."
            module = plugin("research_safety")
            return await getattr(module, name)({"url" if kind == "privateurl" else "domain": raw.strip("<>")}, toolkit.ctx)
        else:
            name = {"expandproxy": "expand_url_remote", "dorks": "dork_queries", "discordsearch": "discord_public_search",
                "discordarchive": "discord_archive", "risks": "risk_register", "kev": "risk_advisories",
                "signals": "signal_observations", "canaries": "canary_manage", "workbench": "security_workbench"}[kind]
            if kind == "dorks":
                domain, _, query = raw.partition(" ")
                options = {"domain": domain, "query": query}
            elif kind == "workbench":
                mode, _, content = raw.partition(" ")
                options = {"action": mode, "text": content}
            elif kind == "expandproxy": options = {"url": raw.strip("<>")}
            elif kind == "signals":
                if raw not in ("", "weather"): return "Use !signals or !signals weather."
                options = {"action": "space_weather" if raw else "list"}
            elif kind in ("risks", "canaries"):
                if raw: return f"Use !{kind} without arguments."
                options = {"action": "summary" if kind == "risks" else "list"}
            else: options = {"query": raw, **({"action": "search"} if kind == "discordarchive" else {})}
        if "operations" in disabled or name in disabled: return "This operations tool is disabled."
        if not isinstance(options, dict): return "Operations arguments must be a JSON object."
        fn = operations.HANDLERS[name]
        try:
            result = await fn(options, toolkit.ctx) if inspect.iscoroutinefunction(fn) else await asyncio.to_thread(fn, options, toolkit.ctx)
        except operations.httpx.HTTPError:
            return "The operations service could not be reached. Check its connection settings; no direct fallback was attempted."
        return record_text(json.dumps(result, ensure_ascii=False, indent=2), 24000)
    return handler


def _nova_key():
    """Her local key for /api (app/local_token.py), rewritten at each of her starts."""
    from app import local_token
    token = local_token.read()
    return {"X-Nova-Token": token} if token else {}


async def brief(args):
    """The morning brief, gathered fresh by the running Nova (app/brief.py),
    counted as a visit so the next one starts from here."""
    import httpx
    port = toolkit.ctx.cfg.get("port", 8777)
    try:
        async with httpx.AsyncClient(timeout=120) as http:
            reply = await http.get(f"http://127.0.0.1:{port}/api/brief/text", params={"refresh": 1, "view": 1, "markdown": 1},
                                    headers=_nova_key())
            reply.raise_for_status()
    except httpx.HTTPError:
        return "Nova isn't running, so there's no brief to gather. Start her and try again."
    return reply.json()["text"] + f"\n\nFull page: http://127.0.0.1:{port}/brief"


async def claudeusage(args):
    """!claude-usage: how much of the Claude subscription's 5-hour, weekly and
    per-model weekly (Fable on Max) limits is used and left, and when each
    resets; a limit Anthropic's answer leaves out is named as such. The same source and words
    as Nova's plan_usage tool (app/plan_usage.py), asked fresh."""
    from app import plan_usage
    return plan_usage.describe(await plan_usage.claude(fresh=True))[:1900]


async def weblogin(args):
    """The address of her page on the internet (signed in at the spherein.space
    portal, app/weblogin.py), or with "off" every page open there closed, from the
    running Nova."""
    import httpx
    port = toolkit.ctx.cfg.get("port", 8777)
    off = args[:1] == ["off"]
    try:
        async with httpx.AsyncClient(timeout=15) as http:
            reply = await http.post(f"http://127.0.0.1:{port}/api/weblogin", json={"action": "off" if off else "new"},
                                     headers=_nova_key())
    except httpx.HTTPError:
        return "Nova isn't running, so there is no page to sign in to. Start her and try again."
    if reply.status_code == 409:
        return "My web page is not switched on: web_hostname in config.json is empty, or its port could not be opened."
    if reply.status_code != 200:
        return "This Nova does not have the web page yet; restart her to pick it up."
    data = reply.json()
    if off:
        count = data.get("closed", 0)
        return (f"Closed {count} open page{'' if count == 1 else 's'}. A browser still signed in at "
                "spherein.space can open it again: sign out there to stop that.")
    if not data.get("ready"):
        return f"Nobody can open <{data['url']}> yet: github_user_ids in config.json is empty."
    return (f"Open <{data['url']}> and sign in at spherein.space. `!weblogin off` closes every open page; "
            "signing out is done at spherein.space.")


async def keys(args):
    """!keys: which API keys in Jacob's apps still work, as NetGuard (the firewall program) last found
    them. It tries each key against its own provider's free account endpoint; nothing here spends model
    tokens or provider credit. "check" asks NetGuard to try every key again first."""
    import asyncio
    from datetime import datetime

    import httpx
    base = str(toolkit.ctx.cfg.get("netguard_url") or "http://127.0.0.1:7878").rstrip("/")
    if not base.startswith("http://127.0.0.1:"):
        return "netguard_url in config.json must be an http://127.0.0.1:<port> address."
    try:
        async with httpx.AsyncClient(timeout=15) as http:
            if args[:1] == ["check"]:
                r = await http.post(f"{base}/api/keys-refresh", json={}, headers={"X-Netguard": "1"})
                if r.status_code != 200:
                    return "NetGuard would not start a new check: " + (r.json().get("error") if r.headers.get("content-type", "").startswith("application/json") else f"HTTP {r.status_code}")
                await asyncio.sleep(20)
            r = await http.get(f"{base}/api/keys")
            r.raise_for_status()
            data = r.json()
    except (httpx.HTTPError, ValueError):
        return "NetGuard isn't answering, so there are no key checks to show. NewsMap starts it; check the Firewall panel."
    if not data.get("enabled"):
        return "Key checks are switched off in NetGuard's settings ([keys] enabled)."

    def when(t):
        return datetime.fromtimestamp(t).strftime("%b %d %H:%M").replace(" 0", " ") if t else ""

    def where(k):
        return f"{k['provider']} ({', '.join(k['used_by'][:3])})" if k.get("used_by") else k["provider"]

    groups = {}
    for k in data.get("keys", []):
        groups.setdefault(k.get("status"), []).append(k)
    lines = [f"**API keys** (NetGuard tries each one every {data.get('refresh_hours', 12)} hours and when it changes)"]
    bad = groups.get("dead", []) + groups.get("no_credit", [])
    if bad:
        lines.append("Not working:")
        for k in bad:
            why = "out of credit" if k["status"] == "no_credit" else "refused by the provider"
            detail = f" ({k['detail']})" if k.get("detail") else ""
            since = f", since {when(k.get('since'))}" if k.get("since") else ""
            lines.append(f"- {where(k)}: {why}{detail}{since}")
    if groups.get("unknown"):
        lines.append("No clear answer yet (tried again within the hour):")
        lines += [f"- {where(k)}: {k.get('detail') or 'no answer'}" for k in groups["unknown"]]
    if groups.get("waiting"):
        lines.append("Not tried yet: " + ", ".join(where(k) for k in groups["waiting"]))
    ok = groups.get("ok", [])
    if ok:
        lines.append(f"Working ({len(ok)}): " + ", ".join(sorted({k['provider'] for k in ok})))
    if not data.get("keys"):
        lines.append("No keys were found in the places NetGuard looks.")
    if data.get("unchecked"):
        lines.append("No check known for: " + ", ".join(data["unchecked"]))
    if bad:
        lines.append("Replace a key where it is listed and NetGuard checks it again within a minute.")
    return "\n".join(lines)[:1900]


LOOKUPS = {"brief": brief, "claudeusage": claudeusage, "keys": keys, "weblogin": weblogin, "market": market, "calendar": calendar, "news": news, "anime": anime,
           "animeadd": animeadd, "animedel": animedel,
           "subdomains": subdomains, "hosts": hosts, "whois": whois, "expand": expand, "sherlock": sherlock, "maigret": maigret,
           "ip": ip, "ipgeolocation": ipgeolocation, "wifi": wifi, "webcam": webcam, "metadata": metadata, "github": github,
           "records": records, "courts": courts, "recordread": recordread,
           "emails": emails, "emailinfo": emailinfo, "identity": identity, "harvest": harvest}
LOOKUPS.update({kind: research_handler(kind) for kind in
                ("vt", "urlscan", "exposure", "breaches", "investigations", "research", "researchjob", "briefing")})
LOOKUPS.update({kind: source_handler(kind) for kind in SOURCE_TOOLS})

LOOKUPS.update({kind: operations_handler(kind) for kind in ("privateurl", "expandproxy", "dnssec", "dorks", "discordsearch", "discordarchive", "risks", "kev", "signals", "canaries", "workbench", "ops")})


LOOKUPS.update({kind: people_handler(kind) for kind in
                ("people", "idcrawl", "registryfinder", "findmypast", "peoplesources", "phone", "phoneinfo")})


def registry_handler(kind):
    """One of app/lookups (oracle, vin, wallet, ...): everything written after
    the command arrives as one argument and the module checks it."""
    async def handler(args):
        from app import lookups
        return await lookups.run(kind, " ".join(args), toolkit.ctx)
    return handler


def _registry_names():
    from app import lookups
    return [item.name for item in lookups.LOOKUPS]


LOOKUPS.update({kind: registry_handler(kind) for kind in _registry_names()})


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    words = sys.argv[1:]
    if words == ["--stdin"]:
        # nova-bridge sends the lookup's name and words as a JSON list on stdin,
        # not as arguments: a command line can be read by every program on the
        # PC, and what is looked up (a name, an address, a key) is private.
        try:
            given = json.loads(sys.stdin.buffer.read().decode("utf-8-sig"))
        except ValueError:
            given = None
        words = [str(word) for word in given] if isinstance(given, list) else []
    what, args = (words[0] if words else ""), words[1:]
    if what not in LOOKUPS:
        print(f"Unknown lookup '{what}'.")
        return
    try:
        toolkit.ctx.cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        toolkit.ctx.cfg = {}
    toolkit.ctx.data_dir = ROOT / "data"
    try:
        started = time.time()
        print(asyncio.run(LOOKUPS[what](args)) or "(nothing)")
        print(f"{what}: {time.time() - started:.1f}s", file=sys.stderr)
    except Exception as e:   # one plain line in the DM, whatever broke
        if isinstance(e, RuntimeError):
            print(str(e))
        else:
            # What went wrong can name a whole address, key and all: the channel
            # gets the kind of error only, and the detail stays on the PC.
            print(f"That lookup failed ({type(e).__name__}).")
            print(f"{what} failed: {type(e).__name__}: {e}", file=sys.stderr)


if __name__ == "__main__":
    main()
