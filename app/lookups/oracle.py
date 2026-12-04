"""!oracle TEXT: guided research. Pull every identifier out of free text,
run the public-source lookups that fit each one at the same time, and give
one brief with a section per lookup and the next steps worth taking.

No model call: the choice of lookups is fixed per kind of identifier, so the
same text always runs the same lookups (Nova herself is the "AI layer" when
she calls oracle_research and reads the brief). Slow or account-touching
checks (holehe, Sherlock, Maigret) are suggested, not run, unless the text
says --deep, which adds holehe for emails.

'save to INVESTIGATION_ID' in the text keeps the brief as one evidence card
in that investigation (app/research.py)."""
import asyncio
import ipaddress
import re
from datetime import datetime, timezone

from .common import LONG_LIMIT, LookupError_, clean, failure, lines_text

USAGE = ("Use `!oracle TEXT` with notes that contain identifiers: emails, domains, URLs, IPs, phone numbers "
         "(with + and country code), crypto wallets, VINs, Discord or Steam IDs, or @usernames. "
         "Add `save to INVESTIGATION_ID` to keep the brief, `--deep` to also run holehe on emails.")
MAX_IDENTIFIERS = 10
MAX_LOOKUPS = 18
AT_ONCE = 6
EACH_SECONDS = 70
SECTION = 1400        # characters of one lookup's answer shown in the brief

EMAIL = re.compile(r"(?<![\w.+-])[A-Za-z0-9._%+-]{1,64}@(?:[A-Za-z0-9-]{1,63}\.)+[A-Za-z]{2,24}(?![\w-])")
URL = re.compile(r"https?://[^\s<>\"'`]{3,2000}", re.I)
IPV4 = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
IPV6 = re.compile(r"(?<![0-9A-Fa-f:])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?![0-9A-Fa-f:])")
DOMAIN = re.compile(r"(?<![\w@./-])(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,24}(?![\w-]|\.\w)")
BTC = re.compile(r"(?<!\w)(?:bc1[ac-hj-np-z02-9]{11,71}|[13][1-9A-HJ-NP-Za-km-z]{25,34})(?!\w)")
ETH = re.compile(r"(?<!\w)0x[0-9a-fA-F]{40}(?!\w)")
VIN = re.compile(r"(?<!\w)[A-HJ-NPR-Z0-9]{17}(?!\w)")
SNOWFLAKE = re.compile(r"(?<![\d])\d{17,20}(?!\d)")
STEAM64 = re.compile(r"(?<!\d)7656119\d{10}(?!\d)")
STEAM_URL = re.compile(r"https?://steamcommunity\.com/(?:id|profiles)/[^\s/]+", re.I)
HANDLE = re.compile(r"(?<![\w@])@([A-Za-z0-9_](?:[A-Za-z0-9_.]{0,30}[A-Za-z0-9_]))(?![\w@])")
USER_WORD = re.compile(r"\b(?:username|user|handle)\s*[:=]\s*([A-Za-z0-9_](?:[A-Za-z0-9_.-]{0,30}[A-Za-z0-9_]))", re.I)
PHONE = re.compile(r"(?<![\w+])\+\d[\d\s().-]{6,18}\d")
SAVE = re.compile(r"\bsave(?:\s+it)?\s+(?:to|in)\s+([a-f0-9]{16})\b", re.I)
# Words that look like domains in notes but are not targets.
NOT_DOMAINS = {"e.g", "i.e", "etc.etc"}
FILE_ENDINGS = {"txt", "png", "jpg", "jpeg", "gif", "pdf", "doc", "docx", "zip", "exe", "py", "js", "json", "csv", "md", "html"}


def extract(text):
    """{kind: [values]} in the order written, without duplicates. Values that
    belong to a bigger match (the domain inside an email or URL) are not
    counted again on their own."""
    found = {}

    def add(kind, value):
        bucket = found.setdefault(kind, [])
        if value not in bucket:
            bucket.append(value)

    rest = text
    for m in STEAM_URL.finditer(rest):
        add("steam", m.group(0))
    rest = STEAM_URL.sub(" ", rest)
    for m in URL.finditer(rest):
        add("url", m.group(0).rstrip(".,;:!?)]}'\""))
    rest = URL.sub(" ", rest)
    for m in EMAIL.finditer(rest):
        add("email", m.group(0).lower())
    rest = EMAIL.sub(" ", rest)
    for m in ETH.finditer(rest):
        add("wallet", m.group(0))
    rest = ETH.sub(" ", rest)
    for m in PHONE.finditer(rest):
        add("phone", re.sub(r"[^\d+]", "", m.group(0)))
    rest = PHONE.sub(" ", rest)
    for m in IPV4.finditer(rest):
        try:
            add("ip", str(ipaddress.ip_address(m.group(0))))
        except ValueError:
            pass
    rest = IPV4.sub(" ", rest)
    for m in IPV6.finditer(rest):
        try:
            if m.group(0).count(":") >= 2:
                add("ip", str(ipaddress.ip_address(m.group(0))))
        except ValueError:
            pass
    for m in STEAM64.finditer(rest):
        add("steam", m.group(0))
    rest = STEAM64.sub(" ", rest)
    for m in SNOWFLAKE.finditer(rest):
        add("discord", m.group(0))
    rest = SNOWFLAKE.sub(" ", rest)
    for m in VIN.finditer(rest):
        value = m.group(0)
        if re.search(r"\d", value) and re.search(r"[A-Z]", value):
            add("vin", value)
    for m in BTC.finditer(rest):
        value = m.group(0)
        if re.search(r"\d", value) and re.search(r"[a-zA-Z]", value) and not value.isupper():
            add("wallet", value)
    rest = BTC.sub(" ", rest)
    for m in HANDLE.finditer(rest):
        add("username", m.group(1))
    rest = HANDLE.sub(" ", rest)
    for m in USER_WORD.finditer(rest):
        add("username", m.group(1))
    rest = USER_WORD.sub(" ", rest)
    for m in DOMAIN.finditer(rest):
        value = m.group(0).lower().rstrip(".")
        if value in NOT_DOMAINS or value.rsplit(".", 1)[-1] in FILE_ENDINGS:
            continue
        add("domain", value)
    return found


def host_of(url):
    from urllib.parse import urlsplit
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return ""
    return host[4:] if host.startswith("www.") else host


def registered(domain):
    """A rough registered domain: the last two labels, or three for common
    two-part endings like co.uk."""
    labels = domain.split(".")
    if len(labels) > 2 and labels[-2] in ("co", "com", "net", "org", "gov", "ac", "edu") and len(labels[-1]) == 2:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def plan(found, deep=False):
    """[(lookup name, argument text, label)] for what was found, in a fixed
    order, at most MAX_LOOKUPS. 'whois' and 'ipgeo' are the existing
    !whois and !ipgeolocation answers."""
    steps = []

    def step(name, arg, label=None):
        item = (name, arg, label or f"{name} {arg}")
        if item not in steps:
            steps.append(item)

    domains = list(found.get("domain", []))
    for email in found.get("email", []):
        step("gravatar", email)
        step("infostealer", email)
        if deep:
            step("accounts", email)
        domain = email.rsplit("@", 1)[1]
        if domain not in FREE_MAIL and domain not in domains:
            domains.append(domain)
    for url in found.get("url", []):
        step("urlsafety", url)
        host = host_of(url)
        if host and registered(host) not in domains:
            domains.append(registered(host))
    for domain in domains:
        step("whois", registered(domain), f"whois {registered(domain)}")
        step("techstack", domain)
        step("mstenant", registered(domain))
        step("infostealer", registered(domain))
    for ip in found.get("ip", []):
        step("ipgeo", ip, f"ipgeolocation {ip}")
        step("ipreputation", ip)
    for phone in found.get("phone", []):
        step("phone", phone, f"phone {phone}")
    for wallet in found.get("wallet", []):
        step("wallet", wallet)
    for vin in found.get("vin", []):
        step("vin", vin)
    for user in found.get("discord", []):
        step("discorduser", user)
    for steam in found.get("steam", []):
        step("steam", steam)
    for user in found.get("username", []):
        step("infostealer", f"username {user}", f"infostealer username {user}")
    return steps[:MAX_LOOKUPS]


FREE_MAIL = {"gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "yahoo.com", "icloud.com",
             "me.com", "proton.me", "protonmail.com", "aol.com", "gmx.com", "gmx.de", "mail.com", "yandex.ru",
             "msn.com", "zoho.com", "tutanota.com", "pm.me", "qq.com", "163.com"}


def phone_report(number):
    """Numbering-plan facts for one phone number, from the phonenumbers
    library alone (no network): valid or not, region, type, carrier of the
    original allocation, time zones."""
    try:
        import phonenumbers as pn
        from phonenumbers import carrier, geocoder, timezone as zones
    except ImportError:
        return "Phone details need the phonenumbers package (run setup.ps1)."
    try:
        parsed = pn.parse(number, None)
    except pn.NumberParseException:
        return f"{number} could not be read as an international phone number."
    kinds = {v: k.replace("_", " ").lower() for k, v in vars(pn.PhoneNumberType).items() if k.isupper()}
    lines = [f"Phone {pn.format_number(parsed, pn.PhoneNumberFormat.INTERNATIONAL)}",
             f"Valid: {'yes' if pn.is_valid_number(parsed) else 'no'}",
             f"Region: {geocoder.description_for_number(parsed, 'en') or pn.region_code_for_number(parsed) or 'unknown'}",
             f"Type: {kinds.get(pn.number_type(parsed), 'unknown')}",
             f"Carrier (original allocation): {carrier.name_for_number(parsed, 'en') or 'unknown'}",
             f"Time zones: {', '.join(zones.time_zones_for_number(parsed)) or 'unknown'}",
             "Numbers can be ported, reassigned or spoofed; this is numbering-plan data, not a live check."]
    return "\n".join(lines)


async def run_step(name, arg, ctx):
    from . import run
    if name == "whois":
        from .. import whois
        return await whois.report([arg])
    if name == "ipgeo":
        from .. import ipgeo
        return await ipgeo.report([arg])
    if name == "phone":
        return phone_report(arg)
    return await run(name, arg, ctx)


async def gather(steps, ctx):
    gate = asyncio.Semaphore(AT_ONCE)

    async def one(name, arg):
        async with gate:
            try:
                return await asyncio.wait_for(run_step(name, arg, ctx), EACH_SECONDS)
            except Exception as e:
                return failure(f"The {name} lookup", e)

    return await asyncio.gather(*(one(name, arg) for name, arg, _ in steps))


def next_steps(found, deep):
    hints = []
    for user in found.get("username", [])[:3]:
        hints.append(f"`!sherlock {user}` or `!maigret {user}` for profiles with that username (slow, queued)")
    if found.get("email") and not deep:
        hints.append("`!oracle ... --deep` or `!accounts EMAIL` to check which sites have an account for the email")
    for email in found.get("email", [])[:2]:
        hints.append(f"`!breaches {email}` for known breaches (HIBP key needed)")
    for domain in found.get("domain", [])[:2]:
        hints.append(f"`!subdomains {domain}` and `!hosts {domain}` for the wider infrastructure")
    if found.get("phone"):
        hints.append("`!phone NUMBER` for public people-search routes for the number")
    return hints


def brief(text, found, steps, answers, deep):
    counts = ", ".join(f"{len(v)} {k}" for k, v in found.items())
    lines = [f"Oracle brief ({datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')})",
             f"Identifiers found: {counts}"]
    for kind, values in found.items():
        lines.append(f"- {kind}: " + ", ".join(clean(v, 80) for v in values[:MAX_IDENTIFIERS]))
    budget = max(400, min(SECTION, (LONG_LIMIT - 1200) // max(1, len(steps))))
    for (name, arg, label), answer in zip(steps, answers):
        lines.append("")
        lines.append(f"== {clean(label, 120)} ==")
        answer = str(answer).strip()
        lines.append(answer if len(answer) <= budget else answer[:budget].rsplit("\n", 1)[0] + "\n(cut short; run it alone for all of it)")
    hints = next_steps(found, deep)
    if hints:
        lines += ["", "Next steps:"] + [f"- {h}" for h in hints]
    lines += ["", "Public sources only. Matches are leads to verify, not conclusions about a person."]
    return lines_text(lines, LONG_LIMIT)


def save(ctx, investigation, text, body):
    from ..research import store
    if ctx is None or getattr(ctx, "data_dir", None) is None:
        return "Not saved: no data folder here."
    try:
        item = store(ctx).put("evidence", {
            "title": "Oracle brief", "source_url": "", "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "confidence": "candidate", "status": "ok", "provider": "oracle", "target": clean(text, 200),
            "excerpt": body[:8000]}, investigation)
    except ValueError as e:
        return f"Not saved: {e}"
    return f"Saved to investigation {investigation} as evidence {item['id']}."


async def report(text, ctx=None):
    try:
        if not text:
            raise LookupError_(USAGE)
        target = SAVE.search(text)
        deep = bool(re.search(r"(?<!\w)--deep\b", text))
        notes = re.sub(r"(?<!\w)--deep\b", " ", SAVE.sub(" ", text))
        found = extract(notes)
        found = {k: v[:MAX_IDENTIFIERS] for k, v in found.items() if v}
        steps = plan(found, deep)
        if not steps:
            raise LookupError_("I found no identifiers to look up. " + USAGE)
        answers = await gather(steps, ctx)
        body = brief(notes, found, steps, answers, deep)
        if target:
            body = lines_text([body, "", save(ctx, target.group(1), notes, body)], LONG_LIMIT + 200)
        return body
    except Exception as e:
        return failure("The oracle lookup", e)
