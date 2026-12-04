"""!whois DOMAIN: the public registration record of one registered domain.

The answer is plain text for the Discord DM and for her page, with no model
call, and starts with when the domain expires. It is the same RDAP lookup the
whois_lookup tool makes (plugins/domain_tools.py calls fetch() below):
rdap.org, which hands the question to the registry of the domain's ending,
read through app/web.py.

What a registry publishes varies. Contacts are mostly withheld, some registries
give no expiry date, and some have no RDAP at all, so a missing record is said
to be missing and never taken to mean the domain is free."""
import asyncio
import ipaddress
import json
import re
from datetime import datetime, timezone
from urllib.parse import quote, urlsplit

import httpx

from . import web
from .ipgeo import clean

SERVICE = "https://rdap.org/domain/"
SECONDS = 25          # for the whole answer, redirects and parent lookups included
LIMIT = 1900          # a Discord message holds 2000 characters
SHOWN = 8             # nameservers, and statuses, listed
USAGE = "Use `!whois DOMAIN` with one registered domain, like `!whois example.com`."
NOT_AVAILABLE = "That is not proof the domain is unregistered or available to buy"
LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
WITHHELD = re.compile(r"redacted|withheld|not disclosed|data protected", re.I)
CONTACTS = ("registrant", "administrative", "technical", "billing", "reseller")


class NoRecord(web.WebError):
    """The lookup answered, with nothing for this name. no_service: nobody
    offers RDAP for the domain's ending, so nothing was really asked."""
    no_service = False


def registered_name(value):
    """The domain written, in lower-case ASCII: without a scheme, a path, a
    port or a leading www. Otherwise ValueError with the line to answer with.
    Nothing here uses the network, so whether the name is a subdomain is not
    known yet (see report())."""
    value = str(value).strip().removeprefix("<").removesuffix(">")   # Discord's <link>
    wrong = ValueError("That is not a domain name. " + USAGE)
    if not value or len(value) > 300 or any(ch.isspace() or not ch.isprintable() for ch in value):
        raise wrong
    scheme, found, rest = value.partition("://")
    if found and scheme.lower() not in ("http", "https"):
        raise wrong
    try:
        parts = urlsplit("//" + (rest if found else value))
        host, _ = parts.hostname or "", parts.port     # .port raises on a bad one
    except ValueError:
        raise wrong from None
    if parts.username is not None or parts.password is not None:
        raise wrong
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise ValueError("That is an IP address, not a domain name. " + USAGE)
    try:
        host = host.rstrip(".").encode("idna").decode("ascii").lower()
    except UnicodeError:
        raise wrong from None
    labels = host.split(".")
    if len(labels) > 2 and labels[0] == "www":
        labels = labels[1:]
    if len(labels) < 2:
        raise ValueError("A registered domain has an ending, like example.com. " + USAGE)
    if len(host) > 253 or not all(LABEL.fullmatch(label) for label in labels) or labels[-1].isdigit():
        raise wrong
    return ".".join(labels)


async def fetch(domain):
    """(RDAP record, final URL) for one domain name already checked. NoRecord
    when there is none; another WebError when the service fails."""
    status, _, body, final = await web._get(SERVICE + quote(domain, safe=""), "application/json")
    if status == 404:
        missing = NoRecord(f"No public record was found at {final} (HTTP 404).")
        missing.no_service = (urlsplit(final).hostname or "").endswith("rdap.org")   # never handed on
        raise missing
    if status == 429:
        raise web.WebError("The lookup service is rate limiting requests; try again in a few minutes.")
    if status >= 400:
        raise web.WebError(f"The lookup service returned HTTP {status}; try again later.")
    try:
        record = json.loads(body)
    except ValueError:
        raise web.WebError("The lookup service returned invalid or oversized JSON; no complete result is available.") from None
    if not isinstance(record, dict) or not record.get("ldhName"):
        raise web.WebError("The registration service did not return a domain record.")
    return record, final


def _items(value):
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _when(record, action):
    """The date of one event: (datetime in UTC or None, the text as published)."""
    for event in _items(record.get("events")):
        if str(event.get("eventAction")).strip().lower() == action:
            raw = clean(event.get("eventDate"))
            try:
                moment = datetime.fromisoformat(raw.replace("Z", "+00:00").replace("z", "+00:00"))
            except ValueError:
                return None, raw
            return (moment.replace(tzinfo=timezone.utc) if moment.tzinfo is None else moment.astimezone(timezone.utc)), raw
    return None, ""


def _date(record, action):
    moment, raw = _when(record, action)
    return f"{moment:%Y-%m-%d}" if moment else raw


def _expiry(domain, record, now):
    """The first line: when it expires and how long that is from now."""
    moment, raw = _when(record, "expiration")
    note = ""
    if not moment and not raw:
        moment, raw = _when(record, "registrar expiration")
        note = " That is the registrar's date; the registry gives none."
    if not moment:
        return (f"{domain}: the expiry date is published as {raw}, which I cannot read as a date." if raw
                else f"{domain}: this registry does not publish an expiry date.")
    day, days = f"{moment:%Y-%m-%d}", (moment.date() - now.date()).days
    if moment <= now:
        ago = "earlier today" if days == 0 else f"{-days} day{'' if days == -1 else 's'} ago"
        return (f"{domain} expired on {day} ({ago}), by the registry's record. It still has a record, "
                "so it may be in a renewal grace or redemption period." + note)
    if days == 0:
        return f"{domain} expires today, {day}." + note
    return f"{domain} expires on {day} ({days} day{'' if days == 1 else 's'} left)." + note


def _card(entity, kinds=("fn", "org", "email", "tel", "adr")):
    """What one entity publishes about itself: (list of details, whether the
    registry says it withheld some)."""
    hidden = any(WITHHELD.search(str(remark.get("title")) + str(remark.get("type")))
                 for remark in _items(entity.get("remarks")))
    card = entity.get("vcardArray")
    rows = card[1] if isinstance(card, list) and len(card) > 1 and isinstance(card[1], list) else []
    found = {}
    for row in rows:
        if not (isinstance(row, list) and len(row) >= 4 and isinstance(row[0], str)):
            continue
        kind, extra, value = row[0].lower(), row[1] if isinstance(row[1], dict) else {}, row[3]
        if kind == "adr":
            parts = value if isinstance(value, list) else []
            place = [clean(p) for p in parts[3:5]] + [clean(extra.get("cc")) or clean(parts[6] if len(parts) > 6 else "")]
            value = ", ".join(p for p in place if p and not WITHHELD.search(p))
        elif kind == "tel" and "fax" in str(extra.get("type")).lower():
            continue
        else:
            value = clean(" ".join(map(str, value)) if isinstance(value, list) else value).removeprefix("tel:")
        if value and WITHHELD.search(value):
            hidden = True
        elif value and kind in ("fn", "org", "email", "tel", "adr"):
            found.setdefault(kind, value)
    if found.get("org") == found.get("fn"):
        found.pop("org", None)
    return [found[kind] for kind in kinds if kind in found], hidden


def _roles(entity):
    roles = entity.get("roles")
    return [str(role).lower() for role in roles] if isinstance(roles, list) else []


def _registrar(record):
    """(the "Registrar: ..." text, its abuse contact or "")."""
    for entity in _items(record.get("entities")):
        if "registrar" not in _roles(entity):
            continue
        details, _ = _card(entity)
        name = details[0] if details else clean(entity.get("handle"))
        iana = next((clean(ident.get("identifier")) for ident in _items(entity.get("publicIds"))
                     if "iana" in str(ident.get("type")).lower()), "")
        abuse = next((", ".join(_card(inner, ("fn", "email", "tel"))[0])[:160] for inner in _items(entity.get("entities"))
                      if "abuse" in _roles(inner)), "")
        return (name or "not named") + (f" (IANA ID {iana})" if iana else ""), abuse
    return "not published", ""


def _contacts(record):
    """One line for each kind of contact, the kinds that say the same together."""
    whole = bool(record.get("redacted"))     # the registry lists what it removed
    said = {}
    for entity in _items(record.get("entities")):
        details, hidden = _card(entity)
        if details:
            text = ", ".join(details)[:160] + (" (other details redacted)" if hidden or whole else "")
        else:
            text = "redacted" if hidden or whole else "nothing published"
        for role in _roles(entity):
            if role in CONTACTS:
                said.setdefault(text, []).append(role)
    if not said:
        return ["Contacts: none published in this record" + (" (redacted by the registry)." if whole else ".")]
    order = sorted(said.items(), key=lambda item: min(CONTACTS.index(role) for role in item[1]))
    return [f"{', '.join(dict.fromkeys(roles)).capitalize()} contact: {text}" for text, roles in order]


def _listed(values, none):
    values = list(dict.fromkeys(v for v in values if v))
    more = f" and {len(values) - SHOWN} more" if len(values) > SHOWN else ""
    return ", ".join(values[:SHOWN]) + more if values else none


def render(domain, record, final, now=None):
    """The answer for one record, as lines of plain text, expiry first."""
    now = now or datetime.now(timezone.utc)
    registrar, abuse = _registrar(record)
    statuses = record.get("status") if isinstance(record.get("status"), list) else []
    lines = [
        _expiry(domain, record, now),
        f"Registrar: {registrar}",
        f"Registered: {_date(record, 'registration') or 'not published'}",
        f"Last changed: {_date(record, 'last changed') or 'not published'}",
        f"Status: {_listed([clean(s) for s in statuses], 'not published')}",
        "Nameservers: " + _listed([clean(n.get('ldhName')).lower().rstrip('.') for n in _items(record.get('nameservers'))],
                                  "none listed"),
        *_contacts(record),
    ]
    if abuse:
        lines.append(f"Registrar abuse contact: {abuse}")
    lines.append(f"Source: RDAP, {clean(urlsplit(final).hostname) or 'rdap.org'}")
    text = "\n".join(lines)
    if len(text) > LIMIT:
        text = text[:text.rfind("\n", 0, LIMIT - 30)] + "\n(Shortened to fit one message.)"
    return text


def _parents(domain):
    """The names above a name of three or more labels, nearest first, down to
    two labels. One of them is the registered domain when the name is not."""
    labels = domain.split(".")
    return [".".join(labels[i:]) for i in range(1, len(labels) - 1)][:3]


async def report(args, now=None):
    """What !whois answers, given the words written after it. Always one piece
    of plain text under 2000 characters, whatever goes wrong."""
    if len(args) != 1:
        return USAGE
    try:
        domain = registered_name(args[0])
    except ValueError as e:
        return str(e)
    try:
        async with asyncio.timeout(SECONDS):
            try:
                record, final = await fetch(domain)
            except NoRecord as missing:
                if missing.no_service:
                    return (f"No RDAP service covers .{domain.rsplit('.', 1)[1]} domains, so there is no registration "
                            f"record to show for {domain}. That says nothing about whether it is registered.")
                for parent in _parents(domain):     # a subdomain has no record of its own
                    try:
                        await fetch(parent)
                    except NoRecord:
                        continue
                    return (f"{domain} is a subdomain: the registered domain is {parent}. "
                            f"Use `!whois {parent}` for its registration record.")
                return (f"No registration record was found for {domain}. {NOT_AVAILABLE}: "
                        "the name may be reserved or withheld, or the registry may not publish it.")
    except TimeoutError:
        return f"The registration lookup for {domain} timed out after {SECONDS} seconds. Try again in a moment."
    except (ValueError, web.WebError, httpx.HTTPError, OSError) as e:
        why = clean(e).rstrip(".") or type(e).__name__
        return f"The registration lookup for {domain} failed: {why}. {NOT_AVAILABLE}."
    named = clean(record.get("ldhName")).lower().rstrip(".")
    if named != domain and domain.endswith("." + named):     # the registry answered for the domain above
        return (f"{domain} is a subdomain: the registered domain is {named}. "
                f"Use `!whois {named}` for its registration record.")
    return render(domain, record, final, now)
