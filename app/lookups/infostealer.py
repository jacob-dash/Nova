"""!infostealer EMAIL|DOMAIN|username NAME: is it in infostealer logs, from
Hudson Rock's free Cavalier OSINT API (no key). Only counts, dates and
machine hints are shown. The API sends masked password and login samples;
those are dropped here and never printed."""
import re

from .common import LookupError_, clean, failure, get_json, lines_text, rows

BASE = "https://cavalier.hudsonrock.com/api/json/v2/osint-tools/"
USAGE = ("Use `!infostealer EMAIL`, `!infostealer DOMAIN` or `!infostealer username NAME`, "
         "like `!infostealer example.com`.")
EMAIL = re.compile(r"[^@\s<>]+@[^@\s<>]+\.[A-Za-z0-9-]{2,}")
DOMAIN = re.compile(r"(?=.{4,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]{1,62}")
USERNAME = re.compile(r"[^\s<>]{1,64}")
SECRET = re.compile(r"pass|pwd|login|cookie|token|secret|credential|^ip$", re.I)
SOURCE = "Source: Hudson Rock Cavalier free OSINT API (infostealer infections; credentials are never shown)."
SHOWN_MACHINES = 5
SHOWN_FAMILIES = 5


def parse(text):
    """(kind, value) for an email, a domain or 'username NAME'."""
    words = str(text or "").split()
    if len(words) == 2 and words[0].lower() == "username":
        name = words[1]
        if not USERNAME.fullmatch(name):
            raise LookupError_(USAGE)
        return "username", name
    if len(words) != 1:
        raise LookupError_(USAGE)
    value = re.sub(r"^<([^<>]+)>$", r"\1", words[0]).strip()
    if "@" in value:
        value = value.removeprefix("mailto:").lower()
        if not EMAIL.fullmatch(value):
            raise LookupError_("That is not an email address. " + USAGE)
        return "email", value
    domain = re.sub(r"^https?://", "", value.lower()).split("/")[0].removeprefix("www.").rstrip(".")
    if not DOMAIN.fullmatch(domain):
        raise LookupError_("That is not an email, a domain or `username NAME`. " + USAGE)
    return "domain", domain


def date(value):
    return clean(value)[:10]


def number(value):
    try:
        return f"{int(value):,}"
    except (TypeError, ValueError):
        return ""


def machine(item):
    """One line for one infected machine, with any secret-looking field dropped."""
    item = {k: v for k, v in item.items() if not SECRET.search(str(k))}
    parts = [date(item.get("date_compromised")) or "date unknown"]
    for label, field in (("computer", "computer_name"), ("OS", "operating_system"), ("malware", "stealer_family")):
        value = clean(item.get(field), 80)
        if value and value.lower() not in ("not found", "unknown"):
            parts.append(f"{label} {value}")
    path = clean(item.get("malware_path"), 300)
    if path and path.lower() != "not found":
        parts.append("file " + clean(re.split(r"[\\/]", path)[-1], 60))
    raw = item.get("antiviruses")
    raw = [raw] if isinstance(raw, str) else raw if isinstance(raw, list) else []
    av = [clean(a, 40) for a in raw if isinstance(a, str) and clean(a, 40).lower() not in ("", "none", "not found")]
    if av:
        parts.append("antivirus " + ", ".join(av[:3]))
    services = [f"{number(item.get(f))} {label}" for f, label in
                (("total_corporate_services", "corporate"), ("total_user_services", "personal"))
                if number(item.get(f))]
    if services:
        parts.append("saved sign-ins: " + " / ".join(services))
    return "- " + "; ".join(parts)


def person_report(kind, value, data):
    stealers = [s for s in data.get("stealers") or [] if isinstance(s, dict)]
    if not stealers:
        return lines_text([f"No infostealer record found for that {kind}.", SOURCE])
    dates = sorted(d for d in (date(s.get("date_compromised")) for s in stealers) if d)
    lines = [f"Infostealer record found: that {kind} appears on {len(stealers)} infected "
             f"machine{'s' if len(stealers) != 1 else ''}."]
    if dates:
        lines.append(f"Compromised: {dates[0]}" + (f" to {dates[-1]}" if dates[-1] != dates[0] else ""))
    lines.append("Machines:")
    lines += [machine(s) for s in stealers[:SHOWN_MACHINES]]
    if len(stealers) > SHOWN_MACHINES:
        lines.append(f"(and {len(stealers) - SHOWN_MACHINES} more)")
    lines.append("Saved passwords on those machines should be treated as exposed: change them and turn on 2FA.")
    lines.append(SOURCE)
    return lines_text(lines)


def domain_report(domain, data):
    total = int(data.get("total") or 0)
    if not total:
        return lines_text([f"No infostealer record found for {domain}.", SOURCE])
    lines = [f"Infostealer record found for {domain}: {number(total)} compromised machines with sign-ins for it."]
    lines += rows([("Employees", number(data.get("employees"))), ("Users", number(data.get("users"))),
                   ("Third parties", number(data.get("third_parties"))),
                   ("Last employee compromised", date(data.get("last_employee_compromised"))),
                   ("Last user compromised", date(data.get("last_user_compromised"))),
                   ("Leaked URLs for the domain", number(data.get("totalUrls")))])
    av = data.get("antiviruses")
    if isinstance(av, dict):
        listed = sorted((a for a in av.get("list") or [] if isinstance(a, dict) and clean(a.get("name"), 40)),
                        key=lambda a: -(a.get("count") if isinstance(a.get("count"), int) else 0))
        names = [f"{clean(a.get('name'), 40)} ({number(a.get('count'))})" for a in listed]
        if names:
            lines.append("Antivirus seen: " + ", ".join(names[:4]))
    families = data.get("stealerFamilies")
    if isinstance(families, dict):
        top = sorted(((k, v) for k, v in families.items() if k != "total" and isinstance(v, int)),
                     key=lambda kv: -kv[1])[:SHOWN_FAMILIES]
        if top:
            lines.append("Malware families: " + ", ".join(f"{clean(k, 40)} {number(v)}" for k, v in top))
    lines.append(SOURCE)
    return lines_text(lines)


async def report(text, ctx=None):
    try:
        kind, value = parse(text)
        data = await get_json(f"{BASE}search-by-{kind}", params={kind: value}, missing={})
        if not isinstance(data, dict):
            raise LookupError_("Hudson Rock sent an answer this lookup does not understand.")
        if kind == "domain":
            return domain_report(value, data)
        return person_report(kind, value, data)
    except LookupError_ as e:
        if "HTTP 400" in str(e):
            return "Hudson Rock would not search that (reserved or invalid name)."
        return failure("The infostealer lookup", e)
    except Exception as e:
        return failure("The infostealer lookup", e)
