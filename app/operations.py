"""Operations workbench services shared by Nova, Discord and the dashboard."""
import asyncio
import base64
import difflib
import hashlib
import ipaddress
import json
import os
import re
from datetime import date, datetime, timezone
from urllib.parse import quote, unquote, urlencode, urlsplit

import httpx
from defusedxml import ElementTree

from . import web
from .research import store


def text(value, maximum=16000, required=True):
    value = str(value or "").strip()
    if (required and not value) or len(value) > maximum:
        raise ValueError(f"Provide {'1' if required else '0'}–{maximum} characters.")
    return value


def public_url(value):
    value = text(value, 4096)
    parts = urlsplit(value)
    if parts.scheme not in ("https", "http") or not parts.hostname or parts.username or parts.password:
        raise ValueError("Provide an HTTP(S) URL without embedded credentials.")
    host = parts.hostname.lower().rstrip(".")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if "." not in host or host.endswith((".local", ".localhost", ".internal", ".test", ".invalid")):
            raise ValueError("Use a public hostname.")
    else:
        if not address.is_global:
            raise ValueError("Private and local network addresses are not supported.")
    _ = parts.port
    return value


def setting(ctx, name):
    return str(os.environ.get(name.upper()) or ctx.cfg.get(name) or "").strip()


def readiness(ctx):
    from . import tor
    return {"proxy": {"ready": bool(setting(ctx, "url_expansion_proxy") or tor.find_tor(ctx.cfg)),
                      "setup": "Uses Nova's own Tor (from Tor Browser on the Desktop), or URL_EXPANSION_PROXY to override."},
            "canary": {"ready": bool(setting(ctx, "canary_console") and setting(ctx, "canary_api_key")),
                       "setup": "CANARY_CONSOLE and CANARY_API_KEY for a Thinkst Canary console. Free tokens can be registered manually."}}


def app_bookmark(args, ctx):
    db, action = store(ctx), args.get("action", "list")
    if action == "list": return {"apps": db.list("app_bookmark")}
    if action == "add":
        url = text(args.get("url"), 2048)
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
            raise ValueError("Use an HTTP(S) app URL without embedded credentials.")
        return db.put("app_bookmark", {"title": text(args.get("title"), 100), "url": url,
            "excerpt": text(args.get("notes"), 300, False)})
    if action == "archive":
        db.get(args.get("item_id"), "app_bookmark")
        return db.update(args["item_id"], archived=True)
    raise ValueError("Choose list, add or archive.")


TOR_CHECK = "https://check.torproject.org/api/ip"


async def expansion_proxy(ctx):
    """(proxy URL, via) for URL expansion: a configured proxy, else Nova's own Tor."""
    proxy = setting(ctx, "url_expansion_proxy")
    if not proxy:
        from . import tor
        return await tor.ensure(ctx.cfg), "tor"
    p = urlsplit(proxy)
    if p.scheme not in ("http", "https", "socks5", "socks5h") or not p.hostname:
        raise ValueError("The configured proxy must use HTTP, HTTPS or SOCKS5.")
    # socks5 would resolve the target locally; socks5h hands DNS to the proxy.
    return ("socks5h" + proxy[6:] if p.scheme == "socks5" else proxy), "proxy"


async def expand_url_remote(args, ctx):
    url, chain, seen = public_url(args.get("url")), [], set()
    try:
        proxy, via = await expansion_proxy(ctx)
    except RuntimeError as exc:
        return {"status": "needs_setup", "detail": f"{exc} No target DNS or HTTP requests were made; no direct fallback."}
    exit_ip = None
    try:
        async with asyncio.timeout(60 if via == "tor" else 35):
            async with httpx.AsyncClient(proxy=proxy, trust_env=False, timeout=15 if via == "tor" else 8, follow_redirects=False) as client:
                if via == "tor":
                    check = (await client.get(TOR_CHECK)).json()
                    if not check.get("IsTor"):
                        return {"status": "error", "detail": "Tor exit check failed, so the link was not opened. No direct fallback."}
                    exit_ip = check.get("IP")
                for _ in range(11):
                    if url in seen:
                        return {"status": "incomplete", "detail": "Redirect loop", "chain": chain, "via": via, "exit_ip": exit_ip}
                    seen.add(url)
                    # Hostnames are resolved by the proxy, never by a local target-DNS preflight.
                    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; rv:128.0) Gecko/20100101 Firefox/128.0"}
                    try:
                        async with client.stream("HEAD", url, headers=headers) as r:
                            status, location, base = r.status_code, r.headers.get("location"), r.url
                        if status in (400, 403, 405, 501):
                            # Some shorteners reject HEAD; read headers only, never the body.
                            async with client.stream("GET", url, headers=headers) as r:
                                status, location, base = r.status_code, r.headers.get("location"), r.url
                    except httpx.HTTPError as exc:
                        if not chain:
                            raise
                        # The redirect chain is known even if the last host misbehaves.
                        reason = ("TLS certificate is invalid or expired" if "CERTIFICATE" in str(exc).upper()
                                  else "timed out" if isinstance(exc, httpx.TimeoutException) else "could not be reached")
                        chain.append({"url": url, "error": reason})
                        return {"status": "observed", "chain": chain, "final": url, "via": via, "exit_ip": exit_ip,
                                "detail": f"Redirects resolved; final host: {reason}. Treat it with suspicion."}
                    chain.append({"url": url, "status": status})
                    if status not in (301, 302, 303, 307, 308):
                        return {"status": "observed" if status < 400 else "incomplete", "chain": chain, "final": url,
                                "via": via, "exit_ip": exit_ip,
                                "detail": ("Fetched through Tor; the target saw the Tor exit, not your IP. " if via == "tor" else
                                           "The proxy sees your IP and URLs; target traffic uses its egress. ")
                                + "Headers only, no page bodies or JavaScript."}
                    if not location:
                        return {"status": "incomplete", "chain": chain, "detail": "Redirect lacks Location.", "via": via, "exit_ip": exit_ip}
                    url = public_url(str(base.join(location)))
        return {"status": "incomplete", "chain": chain, "detail": "Redirect limit reached.", "via": via, "exit_ip": exit_ip}
    except (httpx.HTTPError, TimeoutError, ValueError) as exc:
        if isinstance(exc, ValueError) and not isinstance(exc, json.JSONDecodeError):  # unsafe redirect target
            raise
        return {"status": "error", "chain": chain, "via": via, "detail": "Proxy request failed. No direct fallback was attempted."}


def security_workbench(args, ctx):
    action, value = args.get("action"), str(args.get("text") or "")
    if len(value) > 24000: raise ValueError("Input exceeds 24000 characters.")
    if action == "base64_encode": result = base64.b64encode(value.encode()).decode()
    elif action == "base64_decode":
        try: result = base64.b64decode(value, validate=True).decode("utf-8")
        except (ValueError, UnicodeError): raise ValueError("Input must be valid Base64 containing UTF-8 text.")
    elif action == "url_encode": result = quote(value, safe="")
    elif action == "url_decode": result = unquote(value)
    elif action == "sha256": result = hashlib.sha256(value.encode()).hexdigest()
    elif action == "compare":
        other = str(args.get("other") or "")
        if len(other) > 24000: raise ValueError("Second input exceeds 24000 characters.")
        result = "\n".join(difflib.unified_diff(value.splitlines(), other.splitlines(), fromfile="before", tofile="after", lineterm="")) or "No line differences."
    elif action == "headers":
        headers = {}
        for line in value.splitlines():
            key, sep, val = line.partition(":")
            if sep: headers[key.strip().lower()] = val.strip()
        checks = {"content-security-policy": "Content Security Policy", "strict-transport-security": "HTTPS transport policy",
                  "x-content-type-options": "MIME sniffing protection", "referrer-policy": "Referrer policy",
                  "permissions-policy": "Browser permissions policy"}
        return {"headers": headers, "checks": [{"header": k, "label": v, "present": k in headers} for k, v in checks.items()],
                "detail": "Offline review of pasted headers. Presence does not prove correct policy or overall security; HSTS applies to HTTPS responses only."}
    else: raise ValueError("Choose base64_encode, base64_decode, url_encode, url_decode, sha256, compare or headers.")
    return {"action": action, "result": result[:32000], "detail": "Local processing; no network requests."}


def import_burp_report(args, ctx):
    xml = text(args.get("xml"), 25000)
    root = ElementTree.fromstring(xml)
    if root.tag != "issues":
        raise ValueError("Provide a Burp issues XML export with an <issues> root.")
    db = store(ctx)
    case = text(args.get("investigation"), 100, False)
    if case: db.get(case, "investigation")
    items = []
    for issue in root.findall("issue")[:100]:
        finding = {"title": (issue.findtext("name") or "Burp finding")[:300],
                   "severity": (issue.findtext("severity") or "Information")[:30],
                   "confidence": (issue.findtext("confidence") or "Unknown")[:30],
                   "host": (issue.findtext("host") or "")[:2048],
                   "path": (issue.findtext("path") or "")[:2048],
                   "excerpt": (issue.findtext("issueDetail") or "")[:6000],
                   "source": "User-imported Burp XML", "status": "open"}
        # Requests/responses and exported credentials are deliberately excluded.
        digest = hashlib.sha256(json.dumps(finding, sort_keys=True).encode()).hexdigest()[:32]
        items.append(db.put("burp_finding", finding, case, "burp_" + hashlib.sha256((case + digest).encode()).hexdigest()[:24]))
    return {"imported": len(items), "findings": items, "detail": "Deduplicated findings saved. Request/response bodies were not imported. No active scan or interception performed."}


def risk_register(args, ctx):
    db, action = store(ctx), args.get("action", "summary")
    kinds = {"asset": "risk_asset", "control": "risk_control", "finding": "risk_finding"}
    if action in kinds:
        due = text(args.get("due"), 10, False)
        if due: date.fromisoformat(due)
        likelihood, impact = int(args.get("likelihood", 1)), int(args.get("impact", 1))
        if not 1 <= likelihood <= 5 or not 1 <= impact <= 5: raise ValueError("Likelihood and impact must be 1–5.")
        return db.put(kinds[action], {"title": text(args.get("title"), 300), "owner": text(args.get("owner"), 200, False),
            "excerpt": text(args.get("notes"), 6000, False), "source_url": text(args.get("source_url"), 2048, False),
            "due": due, "status": "open", "likelihood": likelihood, "impact": impact, "score": likelihood * impact,
            "framework": text(args.get("framework"), 120, False)})
    if action == "update":
        item = db.get(args.get("item_id"))
        if item["kind"] not in kinds.values(): raise ValueError("Choose a risk register item.")
        status = args.get("status")
        if status not in ("open", "in_progress", "resolved", "accepted"): raise ValueError("Unknown risk status.")
        return db.update(item["id"], status=status)
    if action != "summary": raise ValueError("Choose summary, asset, control, finding or update.")
    items = [r for kind in kinds.values() for r in db.list(kind, limit=1000)]
    active = [r for r in items if r["status"] not in ("resolved", "accepted")]
    return {"items": items, "open": len(active), "overdue": sum(bool(r.get("due")) and r["due"] < date.today().isoformat() for r in active),
            "high_risk": sum(r["kind"] == "risk_finding" and r.get("score", 0) >= 15 for r in active),
            "detail": "User-assessed likelihood × impact. Framework labels and control records are not compliance certification."}


async def risk_advisories(args, ctx):
    query = text(args.get("query"), 150).lower()
    async with httpx.AsyncClient(timeout=20, trust_env=False, follow_redirects=False) as client:
        async with client.stream("GET", "https://www.cisa.gov/sites/default/files/feeds/known_exploited_vulnerabilities.json") as response:
            response.raise_for_status()
            body = bytearray()
            async for chunk in response.aiter_bytes():
                body.extend(chunk)
                if len(body) > 12_000_000: raise ValueError("Advisory feed is too large.")
    data = json.loads(body)
    rows = [r for r in data.get("vulnerabilities", []) if query in json.dumps(r).lower()]
    return {"source": "https://www.cisa.gov/known-exploited-vulnerabilities-catalog", "catalog_version": data.get("catalogVersion"),
            "matches": rows[:30], "total_matches": len(rows), "detail": "Known exploited vulnerability references; a product match does not establish that your version is affected. Federal due dates are not universal obligations."}


async def canary_manage(args, ctx):
    db, action = store(ctx), args.get("action", "list")
    if action == "list": return {"tokens": db.list("canary_token"), "events": db.list("canary_event", limit=50), "connection": readiness(ctx)["canary"]}
    if action == "register":
        return db.put("canary_token", {"title": text(args.get("title"), 200), "token_type": args.get("token_type") or "http",
            "token_url": public_url(args.get("url")), "source": "User registered", "triggered_count": 0})
    if action == "event":
        token = db.get(args.get("item_id"), "canary_token")
        event = db.put("canary_event", {"title": token["title"], "token_id": token["id"], "excerpt": text(args.get("notes"), 4000),
            "observed_at": datetime.now(timezone.utc).isoformat(), "source": "User-imported alert; not independently verified"})
        db.update(token["id"], triggered_count=token.get("triggered_count", 0) + 1)
        return event
    if action not in ("create", "sync"): raise ValueError("Choose list, register, event, create or sync.")
    base, key = setting(ctx, "canary_console"), setting(ctx, "canary_api_key")
    if not base or not key:
        return {"status": "needs_setup", "detail": readiness(ctx)["canary"]["setup"]}
    parts = urlsplit(base)
    if parts.scheme != "https" or not re.fullmatch(r"[a-zA-Z0-9-]+\.canary\.tools", parts.hostname or "") or parts.username or parts.password or parts.path not in ("", "/") or parts.query or parts.fragment or parts.port not in (None, 443):
        raise ValueError("CANARY_CONSOLE must be your https://NAME.canary.tools origin.")
    async with httpx.AsyncClient(timeout=20, trust_env=False, follow_redirects=False) as client:
        if action == "create":
            kind = args.get("token_type") or "http"
            if kind not in ("http", "dns"): raise ValueError("Creation supports http or dns tokens.")
            title = text(args.get("title"), 200)
            response = await client.post(base.rstrip("/") + "/api/v1/canarytoken/create", data={"auth_token": key, "kind": kind, "memo": title, "browser_scanner_enabled": "false"})
        else:
            response = await client.get(base.rstrip("/") + "/api/v1/canarytokens/fetch", params={"auth_token": key})
        # Never let HTTP exceptions print request URLs containing authentication.
        if response.status_code != 200: raise ValueError(f"Canary console returned HTTP {response.status_code}; check setup.")
        payload = response.json()
    if payload.get("result") != "success": raise ValueError("Canary console did not report success.")
    tokens = [payload.get("canarytoken", {})] if action == "create" else payload.get("tokens", [])
    saved = []
    for token in tokens[:2500]:
        if not isinstance(token, dict) or not token.get("canarytoken"): continue
        ident = "canary_" + hashlib.sha256(str(token["canarytoken"]).encode()).hexdigest()[:24]
        saved.append(db.put("canary_token", {"title": str(token.get("memo", "Canarytoken"))[:200], "token_type": token.get("kind"),
            "token_url": token.get("url", ""), "hostname": token.get("hostname", ""), "triggered_count": token.get("triggered_count", 0),
            "source": "Thinkst Canary console", "enabled": token.get("enabled")}, item_id=ident))
    return {"saved": len(saved), "tokens": saved, "detail": "Token URLs were stored without visiting them. Sync reads the console's triggered counts; free canarytokens.org has a separate manual registration workflow."}


def dork_queries(args, ctx):
    from .osint import _domain
    domain = _domain(text(args.get("domain"), 253))
    term = text(args.get("query"), 150, False).replace('"', '')
    queries = [f'site:{domain} "{term}"' if term else f"site:{domain}",
               f'site:{domain} (filetype:pdf OR filetype:docx OR filetype:xlsx)',
               f'site:{domain} (inurl:docs OR inurl:help OR inurl:status)']
    return {"queries": [{"query": q, "url": "https://www.google.com/search?" + urlencode({"q": q})} for q in queries],
            "detail": "Generated locally. Opening links discloses the query to Google. Indexed pages may be stale."}


async def osint_catalog(args, ctx):
    query = text(args.get("query"), 100).lower()
    status, _, body, _ = await web._get("https://raw.githubusercontent.com/jivoi/awesome-osint/master/README.md")
    if status != 200: raise ValueError("Could not retrieve the OSINT catalog.")
    matches = []
    for line in body.splitlines():
        match = re.match(r"\s*[-*]\s+\[([^\]]+)\]\((https?://[^)]+)\)(.*)", line)
        if match and query in line.lower():
            matches.append({"name": match[1][:200], "url": match[2][:2048], "description": match[3].strip(" -")[:500]})
    return {"matches": matches[:25], "total_matches": len(matches), "source": "https://github.com/jivoi/awesome-osint",
            "detail": "Third-party catalog entries, not endorsements or installed tools. No entries were executed."}


async def discord_public_search(args, ctx):
    query = text(args.get("query"), 150)
    if any(c in query for c in '\r\n"'): raise ValueError("Use a name or numeric ID without quotes/newlines.")
    return {"query": query, "results": await web.search(f'"{query}" "discord"'),
            "detail": "Search provider receives the query. Public indexed references only; results do not identify a person or establish account ownership."}


def discord_archive(args, ctx):
    db, action = store(ctx), args.get("action", "search")
    if action == "import":
        payload = json.loads(text(args.get("data"), 25000))
        rows = payload.get("messages", []) if isinstance(payload, dict) else payload
        if not isinstance(rows, list): raise ValueError("Use a JSON array or an export with a messages array.")
        if len(rows) > 500: raise ValueError("Import up to 500 messages per batch.")
        saved = 0
        for row in rows:
            if not isinstance(row, dict): continue
            author = row.get("author") or {}
            if not isinstance(author, dict): continue
            user = str(author.get("id", ""))[:30]
            content = str(row.get("content", ""))[:4000]
            ident = hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()[:24]
            db.put("discord_message", {"title": str(author.get("nickname") or author.get("name") or user)[:200],
                "user_id": user, "excerpt": content, "timestamp": str(row.get("timestamp", ""))[:100],
                "source": "User-provided Discord archive", "message_id": str(row.get("id", ""))[:30]}, item_id="dc_" + ident)
            saved += 1
        return {"imported": saved, "detail": "Stored locally with deduplication. No Discord login or server scraping."}
    if action != "search": raise ValueError("Choose import or search.")
    query = text(args.get("query"), 150)
    messages = [r for r in db.search(query, limit=100) if r["kind"] == "discord_message"]
    if query.isdigit(): messages = [m for m in messages if m["user_id"] == query]
    return {"matches": messages[:50], "detail": "Searches only imported messages. Names are nonunique; numeric IDs are matched exactly."}


async def signal_observations(args, ctx):
    db, action = store(ctx), args.get("action", "list")
    if action == "list": return {"observations": db.list("signal_observation", limit=100)}
    if action == "record":
        frequency = float(args.get("frequency_mhz", 0))
        if not 0 < frequency <= 100000: raise ValueError("Provide a frequency in MHz greater than 0 and at most 100000.")
        return db.put("signal_observation", {"title": text(args.get("title"), 200), "frequency_mhz": frequency,
            "mode": text(args.get("mode"), 50, False), "excerpt": text(args.get("notes"), 4000, False),
            "source_url": public_url(args.get("source_url")), "observed_at": datetime.now(timezone.utc).isoformat(),
            "source": "User-recorded public signal observation"})
    if action == "space_weather":
        async with httpx.AsyncClient(timeout=15, trust_env=False) as client:
            response = await client.get("https://services.swpc.noaa.gov/products/alerts.json")
            response.raise_for_status()
            if len(response.content) > 2_000_000: raise ValueError("NOAA feed too large.")
            data = response.json()
        return {"alerts": data[:8], "source": "https://services.swpc.noaa.gov/products/alerts.json", "detail": "Public NOAA space-weather bulletins for radio propagation context. No receiver control, communications interception or transmitter location."}
    raise ValueError("Choose list, record or space_weather.")


HANDLERS = {fn.__name__: fn for fn in (app_bookmark, expand_url_remote, security_workbench, import_burp_report, risk_register,
    risk_advisories, canary_manage, dork_queries, osint_catalog, discord_public_search, discord_archive, signal_observations)}
