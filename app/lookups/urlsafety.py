"""!urlsafety URL: is one URL on public malware or phishing blocklists. The URL
itself is never visited: only the lists are read. The OpenPhish community
feed (keyless, kept for an hour under data_dir/lookups so repeated checks do
not download it again), URLhaus when an abuse.ch Auth-Key is set (since
21 October 2026 abuse.ch answers 410 to keyless list downloads), and Google
Safe Browsing when a key is set. Not being listed is not proof a link is
safe."""
import asyncio
import tempfile
import time
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from .. import web
from .common import AGENT, LookupError_, clean, failure, get_json, key, lines_text, one_word

URLHAUS_API = "https://urlhaus-api.abuse.ch/v1/url/"
# openphish.com/feed.txt redirects here; asked directly so no redirect is followed
OPENPHISH = "https://raw.githubusercontent.com/openphish/public_feed/refs/heads/main/feed.txt"
SAFEBROWSING = "https://safebrowsing.googleapis.com/v4/threatMatches:find"
USAGE = "Use `!urlsafety URL` with one http or https link, like `!urlsafety https://example.com/page`. It is never visited."
CACHE_SECONDS = 3600
LIST_BYTES = 20_000_000
SECONDS = 40


def normalize_input(text):
    value = one_word(text, USAGE)
    if len(value) > 2048:
        raise LookupError_("That URL is too long. " + USAGE)
    try:
        parts = urlsplit(value)
        host = parts.hostname
    except ValueError:
        raise LookupError_("That is not a valid URL. " + USAGE) from None
    if parts.scheme.lower() not in ("http", "https") or not host:
        raise LookupError_("That is not an http or https URL. " + USAGE)
    return value


def norm(url):
    """Lowercase scheme and host, no fragment, no trailing slash; '' when not a URL."""
    url = url.strip()
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower().rstrip(".")
        port = parts.port
    except ValueError:
        return ""
    if parts.scheme.lower() not in ("http", "https") or not host:
        return ""
    netloc = host if not port or (parts.scheme.lower(), port) in (("http", 80), ("https", 443)) else f"{host}:{port}"
    rest = parts.path.rstrip("/") + (f"?{parts.query}" if parts.query else "")
    return f"{parts.scheme.lower()}://{netloc}{rest}"


def host_of(url):
    try:
        return (urlsplit(url.strip()).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def cache_dir(ctx):
    base = getattr(ctx, "data_dir", None)
    folder = Path(base) / "lookups" if base else Path(tempfile.gettempdir()) / "nova-lookups"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


async def download(url):
    """The text of one public list, up to LIST_BYTES."""
    async with asyncio.timeout(SECONDS):
        await web._check_public(url)
        async with web.public_client(timeout=httpx.Timeout(30, connect=8), follow_redirects=False) as client:
            async with client.stream("GET", url, headers={"User-Agent": AGENT, "Accept": "text/plain"}) as r:
                if r.status_code == 429:
                    raise LookupError_("rate limited")
                if r.status_code != 200:
                    raise LookupError_(f"HTTP {r.status_code}")
                body = bytearray()
                async for chunk in web.iter_limited(r, LIST_BYTES):
                    body += chunk
    if len(body) > LIST_BYTES:
        raise LookupError_("the list was larger than expected")
    return bytes(body).decode("utf-8", "replace")


async def blocklist(name, url, ctx):
    """(set of normalized URLs, Counter of hosts, note) for one list, from
    the hour-old cache when there is one. A failed download falls back to an
    older cached copy."""
    path = cache_dir(ctx) / f"{name}.txt"
    note = ""
    try:
        fresh = path.exists() and time.time() - path.stat().st_mtime < CACHE_SECONDS
    except OSError:
        fresh = False
    if fresh:
        text = path.read_text(encoding="utf-8", errors="replace")
    else:
        try:
            text = await download(url)
            tmp = path.with_suffix(".part")
            tmp.write_text(text, encoding="utf-8")
            tmp.replace(path)
        except Exception:
            if not path.exists():
                raise
            text = path.read_text(encoding="utf-8", errors="replace")
            note = " (from an older saved copy; the list could not be refreshed)"
    urls, hosts = set(), Counter()
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        n = norm(line)
        if n:
            urls.add(n)
            hosts[host_of(line)] += 1
    return urls, hosts, note


def list_line(name, found, url):
    urls, hosts, note = found
    if norm(url) in urls:
        return f"{name}: listed{note}.", True
    count = hosts.get(host_of(url), 0)
    if count:
        return (f"{name}: this exact URL is not listed, but {count} other URL(s) on the same host are{note}.",
                False)
    return f"{name}: not listed{note}.", False


async def urlhaus_api(url, secret):
    data = await get_json(URLHAUS_API, method="POST", data={"url": url}, headers={"Auth-Key": secret})
    data = data or {}
    status = data.get("query_status")
    if status == "no_results":
        return "URLhaus: not listed.", False
    if status != "ok":
        raise LookupError_(f"answered {clean(status, 40) or 'something unexpected'}")
    tags = ", ".join(clean(t, 30) for t in (data.get("tags") or [])[:6])
    bits = [f"threat {clean(data.get('threat'), 40)}" if data.get("threat") else "",
            f"status {clean(data.get('url_status'), 20)}" if data.get("url_status") else "",
            f"added {clean(data.get('date_added'), 30)}" if data.get("date_added") else "",
            f"tags {tags}" if tags else ""]
    return "URLhaus: listed (" + ", ".join(b for b in bits if b) + ").", True


async def safebrowsing(url, secret):
    body = {"client": {"clientId": "nova-lookup", "clientVersion": "1.0"},
            "threatInfo": {"threatTypes": ["MALWARE", "SOCIAL_ENGINEERING", "UNWANTED_SOFTWARE",
                                           "POTENTIALLY_HARMFUL_APPLICATION"],
                           "platformTypes": ["ANY_PLATFORM"], "threatEntryTypes": ["URL"],
                           "threatEntries": [{"url": url}]}}
    data = await get_json(SAFEBROWSING, method="POST", params={"key": secret}, json_body=body)
    matches = (data or {}).get("matches") or []
    if not matches:
        return "Google Safe Browsing: not listed.", False
    kinds = sorted({clean(m.get("threatType"), 40).replace("_", " ").lower() for m in matches if isinstance(m, dict)})
    return "Google Safe Browsing: listed (" + ", ".join(k for k in kinds if k) + ").", True


def reason(error, secrets=()):
    if isinstance(error, TimeoutError):
        text = "timed out"
    else:
        text = clean(error, 120).rstrip(".") or type(error).__name__
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return text


async def report(text, ctx=None):
    try:
        url = normalize_input(text)
        cfg = getattr(ctx, "cfg", None) or {}
        haus_key, sb_key = key(cfg, "urlhaus"), key(cfg, "safebrowsing")
        names = ["URLhaus", "OpenPhish", "Google Safe Browsing"]
        unset = {"URLhaus": "urlhaus.key, a free abuse.ch Auth-Key", "Google Safe Browsing": "safebrowsing.key"}
        jobs = [urlhaus_api(url, haus_key) if haus_key else asyncio.sleep(0, None),
                blocklist("openphish", OPENPHISH, ctx),
                safebrowsing(url, sb_key) if sb_key else asyncio.sleep(0, None)]
        results = await asyncio.gather(*jobs, return_exceptions=True)
        lines = [f"Blocklist check for {clean(url, 300)} (not visited)"]
        listed_by, answered = [], 0
        for name, result in zip(names, results):
            if result is None:
                lines.append(f"{name}: not configured ({unset.get(name, name)}).")
                continue
            if isinstance(result, BaseException):
                lines.append(f"{name}: unavailable ({reason(result, (haus_key, sb_key))}).")
                continue
            line, hit = list_line(name, result, url) if isinstance(result[0], set) else result
            answered += 1
            lines.append(line)
            if hit:
                listed_by.append(name)
        if listed_by:
            lines.append("Verdict: Listed as malicious by: " + ", ".join(listed_by) + ". Do not open it.")
        elif answered:
            lines.append("Verdict: Not on these lists. That is not proof it is safe.")
        else:
            lines.append("Verdict: none, no list could be checked.")
        lines.append("Source: OpenPhish community feed; abuse.ch URLhaus and Google Safe Browsing when their keys are set.")
        return lines_text(lines)
    except Exception as e:
        return failure("The URL safety check", e)
