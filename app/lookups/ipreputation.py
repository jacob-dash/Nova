"""!ipreputation ADDRESS: what public reputation sources say about one public
IP address. GreyNoise community (is it scanning the internet, or a known
benign service), Shodan InternetDB (open ports, tags, known CVEs) and
AbuseIPDB (abuse reports, only with a key). Each source is asked on its own
and can fail without the others. A private or local address is refused
before anything is sent."""
import asyncio

from ..ipgeo import public_address
from .common import LookupError_, clean, failure, get_json, key, lines_text, one_word, rows

GREYNOISE = "https://api.greynoise.io/v3/community/{}"
INTERNETDB = "https://internetdb.shodan.io/{}"
ABUSEIPDB = "https://api.abuseipdb.com/api/v2/check"
USAGE = "Use `!ipreputation ADDRESS` with one public IPv4 or IPv6 address, like `!ipreputation 8.8.8.8`."
NOT_SEEN = {"_missing": True}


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


async def greynoise(ip, cfg):
    secret = key(cfg, "greynoise")
    return await get_json(GREYNOISE.format(ip), headers={"key": secret} if secret else None, missing=NOT_SEEN)


async def internetdb(ip, cfg):
    return await get_json(INTERNETDB.format(ip), missing=NOT_SEEN)


async def abuseipdb(ip, cfg):
    secret = key(cfg, "abuseipdb")
    if not secret:
        return None
    data = await get_json(ABUSEIPDB, headers={"Key": secret},
                          params={"ipAddress": ip, "maxAgeInDays": "90"}, missing=NOT_SEEN)
    return (data or {}).get("data") if data is not NOT_SEEN else NOT_SEEN


def greynoise_lines(data):
    if data is NOT_SEEN or not isinstance(data, dict) or (not data.get("noise") and not data.get("riot")
                                                          and not data.get("classification")):
        return ["GreyNoise: not seen scanning the internet in the last 90 days."]
    what = []
    if data.get("noise"):
        what.append("seen scanning the internet")
    if data.get("riot"):
        what.append("a known common business service")
    line = "GreyNoise: " + (", ".join(what) or "observed")
    lines = [line]
    lines += rows([("  Classification", data.get("classification")), ("  Name", data.get("name")),
                   ("  Last seen", data.get("last_seen")), ("  Details", data.get("link"))])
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


def verdict(grey, idb, abuse):
    def ok(x):
        return isinstance(x, dict) and x is not NOT_SEEN
    score = int(abuse.get("abuseConfidenceScore") or 0) if ok(abuse) else 0
    reports = int(abuse.get("totalReports") or 0) if ok(abuse) else 0
    tags = {str(t).lower() for t in (idb.get("tags") or [])} if ok(idb) else set()
    if (ok(grey) and grey.get("classification") == "malicious") or score >= 50:
        return "Verdict: reported as malicious by at least one source."
    if ok(grey) and grey.get("riot"):
        return "Verdict: known benign service."
    if ok(grey) and grey.get("noise") or "scanner" in tags:
        return "Verdict: seen scanning the internet."
    if reports:
        return "Verdict: has some abuse reports, with low confidence."
    if all(isinstance(x, BaseException) or x is None for x in (grey, idb, abuse)):
        return "Verdict: none, the sources could not be reached."
    return "Verdict: no reports found in these sources (not proof it is clean)."


async def report(text, ctx=None):
    try:
        ip = normalize(text)
        cfg = getattr(ctx, "cfg", None) or {}
        grey, idb, abuse = await asyncio.gather(greynoise(ip, cfg), internetdb(ip, cfg), abuseipdb(ip, cfg),
                                                return_exceptions=True)
        lines = [f"Reputation of {ip}"]
        for name, result, render in (("GreyNoise", grey, greynoise_lines), ("Shodan InternetDB", idb, internetdb_lines),
                                     ("AbuseIPDB", abuse, abuse_lines)):
            if isinstance(result, BaseException):
                lines.append(f"{name}: unavailable ({reason(result)}).")
            else:
                lines += render(result)
        lines.append(verdict(grey, idb, abuse))
        lines.append("Source: GreyNoise community API, Shodan InternetDB, AbuseIPDB (with a key). "
                     "Reputation describes the address, not who uses it.")
        return lines_text(lines)
    except Exception as e:
        return failure("The IP reputation lookup", e)
