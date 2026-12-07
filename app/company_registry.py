"""Structured company records from GLEIF, SEC EDGAR and OpenCorporates (paid key)."""
import asyncio
import re
from urllib.parse import quote, urlencode

import httpx

from . import osint
from .osint import source_result
from .public_fetch import source_link

GLEIF = "https://api.gleif.org/api/v1/lei-records"
OPEN = "https://api.opencorporates.com/v0.4"
OPEN_WEB = "https://opencorporates.com"
EDGAR_SEARCH = "https://efts.sec.gov/LATEST/search-index"
EDGAR_SUBMISSIONS = "https://data.sec.gov/submissions/CIK{:010d}.json"
EDGAR_WEB = "https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={:010d}"
EDGAR_MAX = 8_000_000   # the largest filers' submission records run to several MB


def _field(value, limit=240):
    return " ".join(str(value or "").split())[:limit]


def _opencorporates_card(row):
    jurisdiction = _field(row.get("jurisdiction_code"), 24)
    number = _field(row.get("company_number"), 80)
    return {"name": _field(row.get("name")), "jurisdiction": jurisdiction,
            "registration_number": number, "company_status": _field(row.get("current_status")),
            "incorporation_date": _field(row.get("incorporation_date")),
            "company_type": _field(row.get("company_type")), "registry_url": source_link(row.get("registry_url")),
            "url": OPEN_WEB + "/companies/" + quote(jurisdiction, safe="") + "/" + quote(number, safe="")}


def _gleif_card(row):
    attrs = row["attributes"]
    entity = attrs["entity"]
    lei = attrs["lei"]
    if not re.fullmatch(r"[A-Z0-9]{20}", lei):
        raise ValueError("Invalid LEI in the response.")
    return {"name": _field(entity["legalName"]["name"]), "lei": lei,
            "jurisdiction": _field(entity.get("jurisdiction")),
            "registration_authority_id": _field((entity.get("registeredAt") or {}).get("id")),
            "registration_number": _field(entity.get("registeredAs")),
            "entity_status": _field(entity.get("status")),
            "lei_registration_status": _field(attrs["registration"].get("status")),
            "url": GLEIF + "/" + lei}


def _edgar_card(cik, data):
    """One SEC filer from its submissions record: identity, addresses and the latest filings."""
    address = (data.get("addresses") or {}).get("business") or {}
    recent = (data.get("filings") or {}).get("recent") or {}
    filings = []
    for i, form in enumerate((recent.get("form") or [])[:5]):
        accession = str((recent.get("accessionNumber") or [""] * 5)[i] or "")
        document = str((recent.get("primaryDocument") or [""] * 5)[i] or "")
        link = (f"https://www.sec.gov/Archives/edgar/data/{cik}/{accession.replace('-', '')}/{quote(document)}"
                if re.fullmatch(r"\d{10}-\d{2}-\d{6}", accession) and document else "")
        filings.append({"form": _field(form, 20), "date": _field((recent.get("filingDate") or [""] * 5)[i], 12), "url": link})
    return {"name": _field(data.get("name")), "cik": f"{cik:010d}",
            "tickers": [_field(t, 12) for t in (data.get("tickers") or [])[:6]],
            "exchanges": [_field(e, 20) for e in (data.get("exchanges") or [])[:6]],
            "entity_type": _field(data.get("entityType"), 40), "industry": _field(data.get("sicDescription"), 120),
            "state_of_incorporation": _field(data.get("stateOfIncorporation"), 10),
            "business_address": ", ".join(_field(address.get(k), 80) for k in ("city", "stateOrCountryDescription") if address.get(k)),
            "former_names": [_field(n.get("name")) for n in (data.get("formerNames") or [])[:4] if isinstance(n, dict)],
            "recent_filings": filings, "url": EDGAR_WEB.format(cik)}


async def _edgar(query, limit):
    """US SEC filers by CIK (digits) or by name or ticker. Free, no key."""
    if re.fullmatch(r"\d{1,10}", query):
        ciks = [int(query)]
    else:
        found = await osint.request_json(EDGAR_SEARCH, params={"keysTyped": query})
        hits = (((found or {}).get("hits") or {}).get("hits")) or []
        ciks = [int(h["_id"]) for h in hits if str(h.get("_id", "")).isdigit()][:limit]
    records = await asyncio.gather(*(osint.request_json(EDGAR_SUBMISSIONS.format(c), max_bytes=EDGAR_MAX) for c in ciks))
    return [_edgar_card(c, r) for c, r in zip(ciks, records) if isinstance(r, dict)]


async def lookup(ctx, args):
    query = _field(args.get("query"), 201)
    number = _field(args.get("registration_number"), 81)
    lei = _field(args.get("lei"), 21).upper()
    jurisdiction = _field(args.get("jurisdiction"), 25).lower()
    provider = _field(args.get("provider"), 30).lower()
    opencorporates_key = osint.key(ctx, "opencorporates") if number or provider == "opencorporates" else ""
    provider = provider or ("opencorporates" if number and opencorporates_key else "gleif")
    if provider not in ("gleif", "edgar", "opencorporates"):
        raise ValueError("Choose GLEIF, EDGAR or OpenCorporates.")
    if sum(bool(v) for v in (query, number, lei)) != 1 or len(query) > 200 or len(number) > 80:
        raise ValueError("Give one company name, registration number, or LEI.")
    if provider == "edgar" and (not query or jurisdiction):
        raise ValueError("EDGAR takes one US SEC filer's name, ticker or CIK number, without a jurisdiction.")
    if lei and (provider != "gleif" or not re.fullmatch(r"[A-Z0-9]{20}", lei) or jurisdiction):
        raise ValueError("Give a 20-character LEI by itself for an exact GLEIF lookup.")
    if number and (not jurisdiction or number in (".", "..") or not re.fullmatch(r"[\w. /-]+", number)):
        raise ValueError("An exact registration lookup requires a company number and jurisdiction code.")
    if number:
        jurisdiction = jurisdiction.replace("-", "_")
    pattern = r"[a-z]{2}(-[a-z0-9]{1,8})?" if provider == "gleif" and not number else r"[a-z]{2}(_[a-z0-9]{1,8})?"
    if jurisdiction and not re.fullmatch(pattern, jurisdiction):
        raise ValueError("Use a jurisdiction code such as US-CA for GLEIF or us_ca for OpenCorporates.")
    limit = args.get("limit", 5)
    if type(limit) is not int or not 1 <= limit <= 10:
        raise ValueError("The result limit must be between 1 and 10.")

    target = f"{jurisdiction}/{number}" if number else query or lei
    try:
        if provider == "gleif":
            params = {} if lei else {"page[size]": limit}
            if number:
                params["filter[ocid]"] = target
            elif query:
                params["filter[entity.legalName]"] = query
            if query and jurisdiction:
                params["filter[entity.jurisdiction]"] = jurisdiction.upper()
            endpoint = GLEIF + "/" + lei if lei else GLEIF
            source = endpoint + ("?" + urlencode(params) if params else "")
            payload = await osint.request_json(endpoint, params=params)
            rows = [] if payload is None else [payload["data"]] if lei else payload["data"]
            if number:
                rows = [row for row in rows if row["attributes"].get("ocid") == target]
            cards = [_gleif_card(row) for row in rows[:limit]]
            note = "GLEIF covers entities with an LEI. Entity status and LEI registration status are separate fields."
            if number:
                note += " Exact company-number lookup uses GLEIF's OpenCorporates cross-reference."
        elif provider == "edgar":
            source = "https://www.sec.gov/edgar/search/#/entityName=" + quote(query, safe="")
            cards = await _edgar(query, limit)
            note = ("SEC EDGAR covers companies and people that file with the US SEC (public companies, funds, "
                    "some private offerings), not every registered business. Check a state registry for others.")
        else:
            path = "/companies/" + jurisdiction + "/" + quote(number, safe="") if number else "/companies/search"
            params = {} if number else {"q": query, "per_page": limit}
            if jurisdiction and not number:
                params["jurisdiction_code"] = jurisdiction
            source = OPEN_WEB + path + ("?" + urlencode(params) if params else "")
            if not opencorporates_key:
                return source_result(provider, target, source, "Set OPENCORPORATES_API_KEY or opencorporates_key_file for automatic lookup. Open the registry link for manual lookup.",
                              status="needs_setup")
            payload = await osint.request_json(OPEN + path, params={**params, "api_token": opencorporates_key})
            rows = [] if payload is None else [payload["results"]] if number else payload["results"]["companies"]
            cards = [_opencorporates_card(row["company"]) for row in rows[:limit]]
            note = "OpenCorporates aggregates registry data. Verify legal status against the official registry where available."
    except (TimeoutError, httpx.HTTPError, ValueError, RuntimeError, KeyError, TypeError, AttributeError):
        return source_result(provider, target, source, "Company records could not be retrieved. Check provider availability and API access.",
                      status="error")
    if query:
        note += " Name matches are candidates; use jurisdiction and registration number to confirm."
    return {**source_result(provider, target, source, note, cards, "ok" if cards else "not_found"),
            "confidence": "candidate" if query else "observation"}
