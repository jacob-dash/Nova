"""People-search routes and telephone metadata; no account automation or purchases."""
import asyncio
import json
import re
from datetime import datetime, timezone
from urllib.parse import urlsplit, urlunsplit

from app import toolkit, web

# OSINT Framework arf.json, People Search Engines and Telephone Numbers,
# reviewed 2026-11-26. These are routes, not API integrations.
SOURCES = {
    "idcrawl": {"name": "IDCrawl", "url": "https://www.idcrawl.com/", "domains": ["idcrawl.com"],
                "note": "Public profile aggregator; indexed matches can be stale or refer to different people."},
    "registryfinder": {"name": "Registry Finder (gift registries)", "url": "https://registryfinder.com/", "domains": ["registryfinder.com"],
                       "note": "Wedding, baby and gift registries; not a government or identity registry."},
    "findmypast": {"name": "Findmypast", "url": "https://www.findmypast.com/discover", "domains": ["findmypast.com", "findmypast.co.uk"],
                   "note": "Genealogy and historical records. Full records may require an account or subscription; index coverage is incomplete."},
}
PHONE_SOURCES = [
    {"name": "Numbering Plans", "url": "https://www.numberingplans.com/?page=analysis&sub=phonenr", "note": "International numbering reference; manual lookup."},
    {"name": "Twilio Lookup", "url": "https://www.twilio.com/lookup", "note": "API account and charges may apply; not configured or called by Nova."},
    {"name": "Truecaller", "url": "https://www.truecaller.com/", "note": "Manual caller-ID/spam lookup; login and regional restrictions may apply."},
    {"name": "Phone Validator", "url": "https://www.phonevalidator.com/index.aspx", "note": "Manual number validation; access and fees vary."},
    {"name": "Whitepages Reverse Phone", "url": "https://www.whitepages.com/reverse-phone", "note": "US-focused manual reverse lookup; paid access may apply."},
]
NOTICE = ("Search snippets are unverified leads. A shared name or number does not establish identity. "
          "Empty results are not proof of absence. Numbering metadata does not identify an owner, "
          "current location, active service or current carrier; numbers can be reassigned, ported or spoofed.")
GUIDE = ("Use people_search_sources for IDCrawl, Registry Finder (gift registries), Findmypast and phone-service routes. "
         "Use search_people for source-scoped public web matches, phone_information for local number validation, "
         "and search_phone for public web mentions of a number. Cite URLs, label snippets as unverified, "
         "and never infer identity or current location from matches. No login, paid records or live carrier lookup is provided.")


def envelope(**values):
    return json.dumps({"retrieved_at": datetime.now(timezone.utc).isoformat(),
                       "untrusted_content": web.UNTRUSTED, "coverage_note": NOTICE,
                       **values}, ensure_ascii=False, indent=2)


def clean(value, limit=300):
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def get_limit(args):
    value = args.get("limit", 3)
    if isinstance(value, bool) or not re.fullmatch(r"[1-6]", str(value)):
        raise ValueError("limit must be an integer from 1 to 6.")
    return int(value)


def allowed_url(url, domains=()):
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        return (parts.scheme in ("https", "http") and bool(host) and not parts.username
                and not parts.password and parts.port in (None, 80, 443)
                and (not domains or any(host == d or host.endswith("." + d) for d in domains)))
    except ValueError:
        return False


async def indexed(query, limit, domains=()):
    try:
        raw = await asyncio.wait_for(asyncio.to_thread(web._search, query), 32)
    except Exception as e:
        return {"status": "unavailable", "error": type(e).__name__, "results": []}
    rows, seen = [], set()
    for row in raw:
        url = str(row.get("href") or "")
        if not allowed_url(url, domains):
            continue
        parts = urlsplit(url)
        key = urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip("/"), parts.query, ""))
        if key in seen:
            continue
        seen.add(key)
        rows.append({"title": clean(row.get("title"), 200), "url": url,
                     "snippet": clean(row.get("body"), 500), "evidence": "search snippet; page not read"})
        if len(rows) >= limit:
            break
    return {"status": "results" if rows else "no_indexed_results", "results": rows}


@toolkit.tool("people_search_sources", "List people-search and phone-lookup sources, IDs and access limitations.",
              approval="safe", keywords=["people search", "idcrawl", "registry finder", "registryfinder", "findmypast",
                                         "phone lookup", "telephone", "reverse phone", "phone number"], guide=GUIDE)
def people_search_sources(args, ctx):
    return envelope(status="ok", sources=[dict(id=k, **v) for k, v in SOURCES.items()],
                    phone_sources=PHONE_SOURCES, method="source directory; no provider has been queried")


@toolkit.tool("search_people", "Search publicly indexed pages on IDCrawl, Registry Finder and Findmypast. Returns snippets, not a direct provider database search.",
              {"query": ("string", "Name and optional location/year; 1 to 300 characters"),
               "source": ("string", "all (default), idcrawl, registryfinder, or findmypast"),
               "limit": ("integer", "Results per source, 1 to 6; default 3")}, required=["query"], approval="safe")
async def search_people(args, ctx):
    try:
        query = clean(args.get("query"), 301)
        if not query or len(query) > 300:
            raise ValueError("Supply a query of 1 to 300 characters.")
        source_id = clean(args.get("source") or "all").lower()
        if source_id != "all" and source_id not in SOURCES:
            raise ValueError("source must be all, idcrawl, registryfinder, or findmypast.")
        limit = get_limit(args)
    except ValueError as e:
        return envelope(status="invalid_request", error=str(e))
    # Remove caller-supplied scope operators; filter returned hosts independently.
    text = re.sub(r"(?i)\bsite\s*:\s*\S+", "", query).strip()
    if not text:
        return envelope(status="invalid_request", error="Supply a name or search text, not only site operators.")
    selected = [(k, v) for k, v in SOURCES.items() if source_id in ("all", k)]
    queries = [text + " (" + " OR ".join("site:" + d for d in s["domains"]) + ")" for _, s in selected]
    groups = await asyncio.gather(*(indexed(q, limit, s["domains"]) for q, (_, s) in zip(queries, selected)))
    results, sources = [], []
    for (key, source), q, group in zip(selected, queries, groups):
        results.extend(dict(row, source_id=key) for row in group["results"])
        sources.append(dict(id=key, **source, search_query=q, status=group["status"], error=group.get("error")))
    failed = any(s["status"] == "unavailable" for s in sources)
    status = ("partial_results" if failed else "results") if results else ("incomplete_search" if failed else "no_indexed_results")
    return envelope(status=status, method="public web index", query=query, sources=sources,
                    result_count=len(results), results=results)


def number_metadata(args):
    try:
        import phonenumbers as pn
        from phonenumbers import geocoder, carrier, timezone as phone_timezone
    except ImportError:
        raise ValueError("Phone support needs phonenumbers. Run Nova's setup.ps1 to install the updated requirements.")
    raw = str(args.get("number") or "").strip()
    region = str(args.get("region") or "").strip().upper()
    if region and region not in pn.SUPPORTED_REGIONS:
        raise ValueError("region must be an ISO two-letter country code, such as US or GB.")
    if not raw or len(raw) > 80 or not re.fullmatch(r"\+?[0-9().\s-]+", raw):
        raise ValueError("Supply one phone number using digits, spaces, +, parentheses or hyphens; no extensions.")
    if not raw.startswith("+") and not region:
        raise ValueError("Use +countrycode or supply region (US, GB, etc.) for a national number.")
    try:
        number = pn.parse(raw, region or None)
    except pn.NumberParseException:
        raise ValueError("Could not parse that phone number. Check the country code and digits.")
    kind = pn.number_type(number)
    types = {value: key.lower() for key, value in vars(pn.PhoneNumberType).items() if key.isupper() and isinstance(value, int)}
    return {"e164": pn.format_number(number, pn.PhoneNumberFormat.E164),
            "international": pn.format_number(number, pn.PhoneNumberFormat.INTERNATIONAL),
            "national": pn.format_number(number, pn.PhoneNumberFormat.NATIONAL),
            "possible": pn.is_possible_number(number), "valid": pn.is_valid_number(number),
            "region": pn.region_code_for_number(number), "country_calling_code": number.country_code,
            "number_type": types.get(kind, "unknown"), "numbering_area": geocoder.description_for_number(number, "en"),
            "original_carrier": carrier.name_for_number(number, "en"),
            "numbering_time_zones": list(phone_timezone.time_zones_for_number(number)),
            "method": "local libphonenumber metadata; not a live network or owner lookup"}


PHONE_PARAMS = {"number": ("string", "One phone number, preferably +countrycode; no extensions"),
                "region": ("string", "ISO country code required for national numbers; e.g. US or GB")}


@toolkit.tool("phone_information", "Validate and format a telephone number locally; country, numbering area and line type. No owner or live service information.",
              PHONE_PARAMS, required=["number"], approval="safe")
def phone_information(args, ctx):
    try:
        return envelope(status="ok", number=number_metadata(args))
    except ValueError as e:
        return envelope(status="invalid_request", error=str(e))


@toolkit.tool("search_phone", "Validate a phone number and search public web mentions of its international and national formats. Snippets are unverified and may include spam reports or business listings.",
              {**PHONE_PARAMS, "limit": ("integer", "1 to 6 results; default 3")}, required=["number"], approval="safe")
async def search_phone(args, ctx):
    try:
        number, limit = number_metadata(args), get_limit(args)
        if not number["valid"]:
            return envelope(status="invalid_request", number=number, error="Number is not valid in the numbering plan; web search was not run.")
    except ValueError as e:
        return envelope(status="invalid_request", error=str(e))
    query = " OR ".join('"' + number[key] + '"' for key in ("e164", "international", "national"))
    group = await indexed(query, limit)
    return envelope(**group, number=number, search_query=query, result_count=len(group["results"]),
                    phone_sources=PHONE_SOURCES, method="public web index; no reverse-phone API called")
