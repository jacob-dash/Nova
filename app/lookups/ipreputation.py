"""!ipreputation ADDRESS: what public reputation sources say about one public
IP address. SANS ISC DShield (threat feeds and blocklists that list it, Tor
exits, known research scanners, sensor reports; free, no key), Shodan
InternetDB (open ports, tags, known CVEs) and AbuseIPDB (abuse reports, only
with a key). Each source is asked on its own and can fail without the others.
A private or local address is refused before anything is sent."""
import asyncio
import datetime as dt

from ..ipgeo import public_address
from .common import LookupError_, clean, failure, get_json, key, lines_text, one_word, rows

DSHIELD = "https://isc.sans.edu/api/ip/{}?json"
DSHIELD_PAGE = "https://isc.sans.edu/ipinfo/{}"
INTERNETDB = "https://internetdb.shodan.io/{}"
ABUSEIPDB = "https://api.abuseipdb.com/api/v2/check"
USAGE = "Use `!ipreputation ADDRESS` with one public IPv4 or IPv6 address, like `!ipreputation 8.8.8.8`."
NOT_SEEN = {"_missing": True}

# ISC threat feed names, by what a listing means. Matched by prefix, since
# some feeds come per port (blocklistde22, blocklistde443, ...).
ABUSE_FEEDS = ("blocklistde", "ciarmy", "openbl", "talos", "emergincompromised", "emergingcompromised",
               "webiron", "threatview", "threatfox", "feodo", "sslbl", "dshield", "spamhaus", "firehol",
               "bruteforceblocker", "greensnow", "binarydefense", "cinsscore", "forumspam", "bambenek",
               "botscout", "stopforumspam", "abuse")
TOR_FEEDS = ("torexit",)
SCANNER_FEEDS = {"shodan": "Shodan", "censys": "Censys", "binaryedge": "BinaryEdge", "shadowserver": "Shadowserver",
                 "rapid7": "Rapid7 Sonar", "sonar": "Rapid7 Sonar", "stretchoid": "Stretchoid", "onyphe": "Onyphe",
                 "internetcensus": "Internet Census", "leakix": "LeakIX", "criminalip": "Criminal IP",
                 "alphastrike": "Alpha Strike Labs", "intrinsec": "Intrinsec", "netsystems": "Net Systems Research",
                 "recyber": "ReCyber", "ipip": "IPIP.net", "quadmetrics": "QuadMetrics", "securitytrails": "SecurityTrails"}
SKIP_FEEDS = ("alltor",)  # the same news as torexit, older
RECENT_DAYS = 365


def normalize(text):
    value = one_word(text, USAGE)
    try:
        return str(public_address(value))
    except ValueError as e:
        message = str(e).replace("!ipgeolocation", "!ipreputation").replace("so it has no geolocation", "so it has no public reputation")
        raise LookupError_(message) from None


def reason(error):
    if isinstance(error, LookupError_):
        return str(error).rstrip(".")
    if isinstance(error, TimeoutError):
        return "timed out"
    return clean(error, 100).rstrip(".") or type(error).__name__


async def dshield(ip, cfg):
    data = await get_json(DSHIELD.format(ip), missing=NOT_SEEN)
    if data is NOT_SEEN:
        return NOT_SEEN
    if not isinstance(data, dict):
        raise LookupError_("The service sent an answer in an unexpected shape.")
    if data.get("error"):
        raise LookupError_(f"The service said: {clean(data.get('error'), 80)}.")
    info = data.get("ip")
    return info if isinstance(info, dict) else NOT_SEEN


async def internetdb(ip, cfg):
    return await get_json(INTERNETDB.format(ip), missing=NOT_SEEN)


async def abuseipdb(ip, cfg):
    secret = key(cfg, "abuseipdb")
    if not secret:
        return None
    data = await get_json(ABUSEIPDB, headers={"Key": secret},
                          params={"ipAddress": ip, "maxAgeInDays": "90"}, missing=NOT_SEEN)
    return (data or {}).get("data") if data is not NOT_SEEN else NOT_SEEN


def _recent(seen, today=None):
    try:
        day = dt.date.fromisoformat(str(seen)[:10])
    except ValueError:
        return False
    return ((today or dt.date.today()) - day).days <= RECENT_DAYS


def _number(value):
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def sort_feeds(data, today=None):
    """The ISC threat feeds that list an address, sorted by meaning:
    {"abuse": [...], "old_abuse": [...], "tor": last seen or "", "scanner": name or "", "other": [...]}."""
    out = {"abuse": [], "old_abuse": [], "tor": "", "scanner": "", "other": []}
    feeds = data.get("threatfeeds") if isinstance(data, dict) else None
    for name, seen in sorted((feeds or {}).items()) if isinstance(feeds, dict) else ():
        low = str(name).lower()
        last = (seen or {}).get("lastseen") if isinstance(seen, dict) else None
        scanner = next((label for prefix, label in SCANNER_FEEDS.items() if low.startswith(prefix)), "")
        if scanner:
            out["scanner"] = out["scanner"] or scanner
        elif low.startswith(TOR_FEEDS):
            out["tor"] = str(last or "yes")
        elif low.startswith(ABUSE_FEEDS):
            group = low.rstrip("0123456789")  # blocklistde22 and blocklistde443 are one list
            bucket = out["abuse"] if _recent(last, today) else out["old_abuse"]
            if group not in out["abuse"] and group not in bucket:
                bucket.append(group)
        elif not low.startswith(SKIP_FEEDS):
            out["other"].append(clean(name, 30))
    out["old_abuse"] = [g for g in out["old_abuse"] if g not in out["abuse"]]
    comment = str(data.get("comment") or "").lower() if isinstance(data, dict) else ""
    if not out["scanner"] and "scan" in comment:
        out["scanner"] = clean(data.get("comment"), 80)
    return out


def dshield_lines(data, ip=""):
    if data is NOT_SEEN or not isinstance(data, dict):
        return ["SANS ISC DShield: no record for this address."]
    feeds = sort_feeds(data)
    attacks, reports = _number(data.get("attacks")), _number(data.get("count"))
    if not (data.get("threatfeeds") or attacks or reports or data.get("comment")):
        lines = ["SANS ISC DShield: on no threat feeds and no sensor reports."]
    else:
        lines = ["SANS ISC DShield:"]
    network = " ".join(x for x in (clean(data.get("asname"), 60),
                                   f"(AS{data.get('as')})" if _number(data.get("as")) else "",
                                   clean(data.get("ascountry"), 4)) if x)
    sensors = (f"{reports} reports of {attacks} targets, {clean(data.get('mindate'), 12)} to {clean(data.get('maxdate'), 12)}"
               if attacks or reports else "")
    lines += rows([("  Known as", data.get("comment")), ("  Network", network),
                   ("  Blocklists", ", ".join(feeds["abuse"][:10])),
                   ("  Older blocklists (over a year)", ", ".join(feeds["old_abuse"][:6])),
                   ("  Tor exit", f"yes, last seen {feeds['tor']}" if feeds["tor"] else ""),
                   ("  Research scanner", feeds["scanner"]), ("  Other feeds", ", ".join(feeds["other"][:8])),
                   ("  Sensor reports", sensors)])
    if len(lines) > 1 and ip:
        lines.append(f"  Details: {DSHIELD_PAGE.format(ip)}")
    return lines


def internetdb_lines(data):
    if data is NOT_SEEN or not isinstance(data, dict):
        return ["Shodan InternetDB: no data for this address."]
    ports = [str(p) for p in data.get("ports") or []][:20]
    tags = [clean(t, 40) for t in data.get("tags") or []][:10]
    names = [clean(h, 80) for h in data.get("hostnames") or []][:5]
    vulns = data.get("vulns") or []
    lines = ["Shodan InternetDB:"]
    lines += rows([("  Open ports", ", ".join(ports) or "none listed"), ("  Tags", ", ".join(tags) or "none"),
                   ("  Known CVEs", str(len(vulns))), ("  Hostnames", ", ".join(names))])
    return lines


def abuse_lines(data):
    if data is None:
        return ["AbuseIPDB: not configured (abuseipdb.key)."]
    if data is NOT_SEEN or not isinstance(data, dict):
        return ["AbuseIPDB: no record for this address."]
    lines = [f"AbuseIPDB: confidence of abuse {clean(data.get('abuseConfidenceScore'), 5) or '0'}%, "
             f"{clean(data.get('totalReports'), 10) or '0'} reports in 90 days"]
    lines += rows([("  Last reported", data.get("lastReportedAt")), ("  Usage", data.get("usageType")),
                   ("  ISP", data.get("isp")), ("  Domain", data.get("domain")), ("  Tor exit", data.get("isTor"))])
    return lines


def verdict(isc, idb, abuse):
    def ok(x):
        return isinstance(x, dict) and x is not NOT_SEEN
    score = _number(abuse.get("abuseConfidenceScore")) if ok(abuse) else 0
    reports = _number(abuse.get("totalReports")) if ok(abuse) else 0
    tags = {str(t).lower() for t in (idb.get("tags") or [])} if ok(idb) else set()
    feeds = sort_feeds(isc) if ok(isc) else sort_feeds({})
    tor = bool(feeds["tor"]) or (ok(abuse) and abuse.get("isTor") is True)
    if feeds["scanner"]:
        return f"Verdict: a known research scanner ({feeds['scanner']}), seen scanning the internet."
    if tor:  # exits land on most blocklists, so say what it is first
        also = ", also on abuse blocklists" if feeds["abuse"] or score >= 50 else ""
        return f"Verdict: a Tor exit node{also}; traffic from it could come from anyone using Tor."
    if score >= 50 or feeds["abuse"]:
        return "Verdict: reported as malicious by at least one source."
    if ok(isc) and isc.get("comment") and _number(isc.get("maxrisk")) == 0 and not feeds["abuse"]:
        return "Verdict: known benign service."
    if "scanner" in tags or (ok(isc) and _number(isc.get("attacks"))):
        return "Verdict: seen scanning the internet."
    if reports or feeds["old_abuse"]:
        return "Verdict: has some old or low-confidence abuse reports."
    if all(isinstance(x, BaseException) or x is None for x in (isc, idb, abuse)):
        return "Verdict: none, the sources could not be reached."
    return "Verdict: no reports found in these sources (not proof it is clean)."


async def report(text, ctx=None):
    try:
        ip = normalize(text)
        cfg = getattr(ctx, "cfg", None) or {}
        isc, idb, abuse = await asyncio.gather(dshield(ip, cfg), internetdb(ip, cfg), abuseipdb(ip, cfg),
                                               return_exceptions=True)
        lines = [f"Reputation of {ip}"]
        for name, result, render in (("SANS ISC DShield", isc, lambda d: dshield_lines(d, ip)),
                                     ("Shodan InternetDB", idb, internetdb_lines),
                                     ("AbuseIPDB", abuse, abuse_lines)):
            if isinstance(result, BaseException):
                lines.append(f"{name}: unavailable ({reason(result)}).")
            else:
                lines += render(result)
        lines.append(verdict(isc, idb, abuse))
        lines.append("Source: SANS ISC DShield, Shodan InternetDB, AbuseIPDB (with a key). "
                     "Reputation describes the address, not who uses it.")
        return lines_text(lines)
    except Exception as e:
        return failure("The IP reputation lookup", e)
