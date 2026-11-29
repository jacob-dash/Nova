"""Structured company records from GLEIF and OpenCorporates."""
import re
from urllib.parse import quote, urlencode

import httpx

from . import osint
from .osint import source_result
from .public_fetch import source_link

GLEIF = "https://api.gleif.org/api/v1/lei-records"
OPEN = "https://api.opencorporates.com/v0.4"
OPEN_WEB = "https://opencorporates.com"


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


async def lookup(ctx, args):
    query = _field(args.get("query"), 201)
    number = _field(args.get("registration_number"), 81)
    lei = _field(args.get("lei"), 21).upper()
    jurisdiction = _field(args.get("jurisdiction"), 25).lower()
    provider = _field(args.get("provider"), 30).lower()
    opencorporates_key = osint.key(ctx, "opencorporates") if number or provider == "opencorporates" else ""
    provider = provider or ("opencorporates" if number and opencorporates_key else "gleif")
    if provider not in ("gleif", "opencorporates"):
        raise ValueError("Choose GLEIF or OpenCorporates.")
    if sum(bool(v) for v in (query, number, lei)) != 1 or len(query) > 200 or len(number) > 80:
        raise ValueError("Give one company name, registration number, or LEI.")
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
