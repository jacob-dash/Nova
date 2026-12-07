"""Bounded, report-only OSINT adapters. No URL submissions or file uploads."""
import asyncio
import base64
import ipaddress
import json
import re
import subprocess
import sys
from datetime import datetime, UTC
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx

from . import web

PROVIDERS = ("virustotal", "urlscan", "internetdb", "shodan", "intelx", "xposedornot", "hibp", "spiderfoot")
# Providers that take an email address. XposedOrNot is the free breach check; HIBP stays
# available for when an API key is set.
EMAIL_PROVIDERS = ("xposedornot", "hibp")
PASSIVE_MODULES = ("sfp_crt", "sfp_whois", "sfp_shodan", "sfp_virustotal")
MAX_BYTES = 2_000_000
# Intelligence X serves each account from its own API host; only these are allowed so the key never leaves intelx.io.
INTELX_HOSTS = ("free.intelx.io", "2.intelx.io", "public.intelx.io")
INTELX_SELECTORS = ("email", "domain", "ip", "url")


def key(ctx, name):
    """Same order as lookups.common.key: NAME_API_KEY, name_api_key, the file
    named by name_key_file, then %LOCALAPPDATA%\\waifu\\name.key."""
    from .lookups.common import key as common_key
    return common_key(ctx.cfg, name)


def spiderfoot_paths(cfg):
    """sf.py and the Python to run it with: config first, else the copy
    setup.ps1 installs in %LOCALAPPDATA%\\waifu (spiderfoot + spiderfoot-venv)."""
    from .lookups import common
    cfg = cfg if isinstance(cfg, dict) else {}
    script = Path(cfg.get("spiderfoot_script") or common.HOME / "spiderfoot" / "sf.py").expanduser()
    venv = common.HOME / "spiderfoot-venv" / "Scripts" / "python.exe"
    return script, Path(cfg.get("spiderfoot_python") or (venv if venv.is_file() else sys.executable))


def services(ctx):
    required_keys = ("virustotal", "shodan", "intelx", "hibp", "opencorporates", "tineye", "saucenao")
    return {p: {"ready": bool(key(ctx, p)) if p in required_keys else
                spiderfoot_paths(ctx.cfg)[0].is_file() if p == "spiderfoot" else True,
                "setup": (p.upper() + "_API_KEY or " + p + "_key_file") if p in required_keys else
                "setup.ps1 installs it, or set spiderfoot_script and spiderfoot_python" if p == "spiderfoot" else
                "Optional URLSCAN_API_KEY for authenticated quotas" if p == "urlscan" else "No key required"}
            for p in (*PROVIDERS, "wayback", "webpage", "gleif", "edgar", "opencorporates", "tineye", "saucenao")}


def _domain(value):
    # Keep validation independent from decorated plugin modules: importing one
    # again after toolkit.load would attempt to register all its tools twice.
    value = str(value).rstrip(".").encode("idna").decode("ascii").lower()
    labels = value.split(".")
    if (len(value) > 253 or len(labels) < 2 or labels[-1].isdigit() or
            any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels)):
        raise ValueError("Provide a valid domain name.")
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return value
    raise ValueError("Provide a domain name, not an IP address.")


def normalize(provider, target, target_type=""):
    value = str(target or "").strip()
    if not value or len(value) > 2048:
        raise ValueError("Provide a target of 1 to 2048 characters.")
    kind = target_type.lower().strip()
    if provider in EMAIL_PROVIDERS or (provider == "intelx" and (kind == "email" or (not kind and "@" in value and "://" not in value))):
        if not re.fullmatch(r"[^\s@]{1,64}@[^\s@]+", value):
            raise ValueError("Provide an email address.")
        return value.rsplit("@", 1)[0] + "@" + _domain(value.rsplit("@", 1)[1]), "email"
    if provider == "internetdb" or kind == "ip":
        address = ipaddress.ip_address(value)
        if not address.is_global or address.is_multicast:
            raise ValueError("Provide a public IP address.")
        return str(address), "ip"
    if kind == "hash" or (provider == "virustotal" and re.fullmatch(r"(?:[a-fA-F0-9]{32}|[a-fA-F0-9]{40}|[a-fA-F0-9]{64})", value)):
        if not re.fullmatch(r"(?:[a-fA-F0-9]{32}|[a-fA-F0-9]{40}|[a-fA-F0-9]{64})", value):
            raise ValueError("Provide an MD5, SHA-1 or SHA-256 file hash.")
        return value.lower(), "hash"
    if kind == "url" or "://" in value:
        parts = urlsplit(value)
        if parts.scheme not in ("http", "https") or not parts.hostname or parts.username or parts.password:
            raise ValueError("Provide an HTTP(S) URL without credentials.")
        try:
            address = ipaddress.ip_address(parts.hostname)
        except ValueError:
            _domain(parts.hostname)
        else:
            if not address.is_global:
                raise ValueError("Local network URLs are not supported.")
        return value, "url"
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return _domain(value), "domain"
    if not address.is_global:
        raise ValueError("Provide a public IP address.")
    return str(address), "ip"


async def request_json(url, headers=None, params=None, method="GET", body=None, max_bytes=MAX_BYTES):
    # URLs are constructed from fixed service endpoints, never taken from results.
    async with asyncio.timeout(35):
        async with httpx.AsyncClient(timeout=20, follow_redirects=False) as client:
            async with client.stream(method, url, headers={"User-Agent": "NovaResearch/1.0", **(headers or {})},
                                     params=params, json=body) as r:
                if r.status_code == 404:
                    return None
                if r.status_code == 429:
                    raise RuntimeError("Provider rate limit reached; try later. No conclusion was drawn.")
                if r.status_code in (401, 403):
                    raise RuntimeError("Provider rejected access; check the API key and subscription permissions.")
                if r.status_code != 200:
                    raise RuntimeError(f"Provider returned HTTP {r.status_code}.")
                body = bytearray()
                async for chunk in r.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > max_bytes:
                        raise RuntimeError(f"Provider response exceeded the {max_bytes // 1_000_000} MB limit.")
                return json.loads(body)


def parse_spiderfoot(raw):
    """SpiderFoot 4.0's CLI prints one event per line ending in a comma, with no
    opening bracket and a stray "[]" or "]" after the last event, so it is not
    one JSON document. Accept that, a proper array, or plain JSON lines."""
    text = bytes(raw).decode("utf-8", "replace").strip()
    try:
        return json.loads(text) if text else []
    except ValueError:
        pass
    events = []
    for line in text.splitlines():
        line = line.strip()
        while line.endswith(("[]", "]")) and line not in ("]",):
            line = line[:-2] if line.endswith("[]") else line[:-1]
        line = line.lstrip("[").rstrip(",").strip()
        if line in ("", "[", "]"):
            continue
        events.append(json.loads(line))
    return events


async def spiderfoot(ctx, target):
    script, python = spiderfoot_paths(ctx.cfg)
    if not script.is_file():
        return {"status": "needs_setup", "detail": "SpiderFoot is not installed: run setup.ps1, or set spiderfoot_script (and spiderfoot_python) in config."}
    modules = ctx.cfg.get("spiderfoot_modules") or ["sfp_crt", "sfp_whois"]
    if not isinstance(modules, list) or not modules or any(m not in PASSIVE_MODULES for m in modules):
        raise ValueError("spiderfoot_modules must be a nonempty subset of: " + ", ".join(PASSIVE_MODULES))
    process = await asyncio.create_subprocess_exec(
        str(python), str(script.resolve()),
        "-s", target, "-m", ",".join(modules), "-o", "json", "-q", "-max-threads", "2",
        cwd=str(script.resolve().parent), stdout=asyncio.subprocess.PIPE,
        stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    raw = bytearray()
    async def drain():
        while chunk := await process.stdout.read(8192):
            raw.extend(chunk)
            if len(raw) > MAX_BYTES:
                raise RuntimeError("SpiderFoot output exceeded the 2 MB limit.")
        await process.wait()
    try:
        await asyncio.wait_for(drain(), 180)
    except TimeoutError:
        raise RuntimeError("SpiderFoot did not finish within 3 minutes (crt.sh is often slow); try again later.") from None
    finally:
        if process.returncode is None:
            if sys.platform == "win32":
                killer = await asyncio.create_subprocess_exec("taskkill", "/PID", str(process.pid), "/T", "/F",
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                await killer.wait()
            else:
                process.kill()
            await process.wait()
    if process.returncode:
        raise RuntimeError("SpiderFoot failed; verify its installation and module configuration.")
    data = parse_spiderfoot(raw)
    return {"status": "ok", "data": data[:200] if isinstance(data, list) else data,
            "detail": "Passive module observations; candidate relationships require verification."}


def intelx_base(ctx):
    value = str(ctx.cfg.get("intelx_api_url") or "https://free.intelx.io").strip().rstrip("/")
    parts = urlsplit(value)
    if parts.scheme != "https" or parts.hostname not in INTELX_HOSTS or parts.path or parts.query or parts.port:
        raise RuntimeError("intelx_api_url must be one of: " + ", ".join("https://" + h for h in INTELX_HOSTS) + ".")
    return "https://" + parts.hostname


def _shodan_service(item):
    http = item.get("http") if isinstance(item.get("http"), dict) else {}
    ssl = item.get("ssl") if isinstance(item.get("ssl"), dict) else {}
    cert = ssl.get("cert") if isinstance(ssl.get("cert"), dict) else {}
    meta = item.get("_shodan") if isinstance(item.get("_shodan"), dict) else {}
    service = {"port": item.get("port"), "transport": item.get("transport"), "product": item.get("product"),
               "version": item.get("version"), "module": meta.get("module"), "seen": item.get("timestamp"),
               "http_title": http.get("title"), "http_server": http.get("server"),
               "tls_subject": cert.get("subject"), "tls_expires": cert.get("expires"),
               "vulns": sorted(item["vulns"])[:20] if isinstance(item.get("vulns"), dict) else None}
    return {k: v for k, v in service.items() if v not in (None, "", [], {})}


async def shodan(ctx, target, kind, out):
    api_key = key(ctx, "shodan")
    if kind == "ip":
        out["source_url"] = "https://www.shodan.io/host/" + target
        data = await request_json("https://api.shodan.io/shodan/host/" + target, params={"key": api_key})
        if data is None:
            return dict(out, status="not_found", detail="Shodan has no record of this IP; this does not establish absence of exposure.")
        if not isinstance(data, dict) or not data.get("ip_str") or not isinstance(data.get("data", []), list):
            raise RuntimeError("Provider returned an unexpected host schema; no conclusion was drawn.")
        out["data"] = {k: data.get(k) for k in ("ip_str", "org", "isp", "asn", "os", "country_name", "city",
                       "hostnames", "domains", "ports", "tags", "last_update")}
        out["data"]["vulns"] = sorted(data.get("vulns") or [])[:100]
        out["data"]["services"] = [_shodan_service(i) for i in data.get("data", [])[:40] if isinstance(i, dict)]
        out["detail"] = ("Shodan's stored observations from its own scanning; Nova did not contact the host. "
                         "Vulnerability entries are version-based guesses that require verification.")
    elif kind == "domain":
        out["source_url"] = "https://www.shodan.io/domain/" + target
        data = await request_json("https://api.shodan.io/dns/domain/" + quote(target, safe=""), params={"key": api_key})
        if data is None:
            return dict(out, status="not_found", detail="Shodan has no DNS records for this domain; coverage is incomplete.")
        if not isinstance(data, dict) or not isinstance(data.get("data", []), list):
            raise RuntimeError("Provider returned an unexpected DNS schema; no conclusion was drawn.")
        out["data"] = {"domain": data.get("domain") or target, "tags": data.get("tags") or [],
                       "subdomains": sorted(data.get("subdomains") or [])[:300],
                       "records": [{k: r.get(k) for k in ("subdomain", "type", "value", "last_seen")}
                                   for r in data.get("data", [])[:300] if isinstance(r, dict)],
                       "more": bool(data.get("more"))}
        out["detail"] = "Shodan's passive DNS records (uses one query credit). Old records may no longer resolve."
    else:
        raise ValueError("Shodan lookups accept a public IP or a domain.")
    return out


async def intelx(ctx, target, kind, out):
    if kind not in INTELX_SELECTORS:
        raise ValueError("Intelligence X searches accept an email address, domain, public IP or URL.")
    base, headers = intelx_base(ctx), {"x-key": key(ctx, "intelx")}
    out["source_url"] = "https://intelx.io/?s=" + quote(target, safe="")
    started = await request_json(base + "/intelligent/search", headers, method="POST", body={
        "term": target, "buckets": [], "lookuplevel": 0, "maxresults": 25, "timeout": 5,
        "datefrom": "", "dateto": "", "sort": 2, "media": 0, "terminate": []})
    if not isinstance(started, dict) or not started.get("id") or started.get("status") not in (0, None):
        raise RuntimeError("Intelligence X did not accept the search; check the selector and API plan. No conclusion was drawn.")
    records, finished = [], False
    try:
        for _ in range(8):
            page = await request_json(base + "/intelligent/search/result", headers, {"id": started["id"], "limit": 25})
            if not isinstance(page, dict) or not isinstance(page.get("records") or [], list):
                raise RuntimeError("Provider returned an unexpected search schema; no conclusion was drawn.")
            records += [r for r in page.get("records") or [] if isinstance(r, dict)]
            if page.get("status") == 2:
                raise RuntimeError("Intelligence X lost the search; try again. No conclusion was drawn.")
            if page.get("status") == 1 or len(records) >= 25:
                finished = page.get("status") == 1
                break
            await asyncio.sleep(1.5)
    finally:
        try:
            await request_json(base + "/intelligent/search/terminate", headers, {"id": started["id"]})
        except Exception:
            pass  # the search expires on its own; never let cleanup hide results
    # Metadata only: Nova never downloads or previews leaked files, so no credentials or contents reach the chat.
    out["data"] = [{"name": r.get("name"), "date": r.get("date"), "added": r.get("added"),
                    "bucket": r.get("bucketh") or r.get("bucket"), "media": r.get("mediah") or r.get("media"),
                    "size": r.get("size"), "xscore": r.get("xscore"),
                    "report": "https://intelx.io/?did=" + quote(str(r["systemid"]), safe="") if r.get("systemid") else None}
                   for r in records[:25]]
    if not records:
        out["status"] = "not_found" if finished else "ok"
        out["detail"] = ("No Intelligence X records for this selector; coverage is incomplete." if finished else
                         "No records returned within the time limit; this proves nothing. Try again or open the search link.")
    else:
        out["detail"] = ("Index entries (leaks, pastes, darknet and public web) that mention the selector. A mention is a candidate, "
                         "not proof of compromise or identity. File contents were not retrieved; open a report link to review.")
    return out


async def xposedornot(target, out):
    """Free, keyless breach check (XposedOrNot breach-analytics). Breach names,
    dates and exposed data types only; never passwords or breach contents."""
    out["source_url"] = "https://xposedornot.com/"
    data = await request_json("https://api.xposedornot.com/v1/breach-analytics", params={"email": target})
    if data is not None and not isinstance(data, dict):
        raise RuntimeError("Provider returned an unexpected breach schema; no conclusion was drawn.")
    exposed = (data or {}).get("ExposedBreaches") or {}
    rows = exposed.get("breaches_details") if isinstance(exposed, dict) else None
    if rows is None:
        rows = []
    if not isinstance(rows, list) or any(not isinstance(r, dict) or not r.get("breach") for r in rows):
        raise RuntimeError("Provider returned an unexpected breach schema; no conclusion was drawn.")
    out["data"] = [{"Name": str(r["breach"])[:120], "Domain": str(r.get("domain") or "")[:120],
                    "BreachDate": str(r.get("xposed_date") or "")[:30], "AddedDate": str(r.get("added") or "")[:30],
                    "DataClasses": [c.strip() for c in str(r.get("xposed_data") or "").split(";") if c.strip()][:20],
                    "IsVerified": r.get("verified") == "Yes", "PasswordRisk": str(r.get("password_risk") or "")[:30],
                    "Records": r.get("xposed_records") if isinstance(r.get("xposed_records"), int) else None}
                   for r in rows[:100]]
    if not rows:
        return dict(out, status="not_found", detail="XposedOrNot lists no breaches for this address; coverage is incomplete.")
    more = f" Showing 100 of {len(rows)}." if len(rows) > 100 else ""
    out["detail"] = ("Breaches XposedOrNot lists for this address (names, dates, exposed data types); no passwords or "
                     "breach contents retrieved. A listing means the address appeared in that data, not who used it." + more)
    return out


async def lookup(ctx, provider, target, target_type=""):
    provider = str(provider).lower()
    if provider not in PROVIDERS:
        raise ValueError("Unknown OSINT provider.")
    target, kind = normalize(provider, target, target_type)
    out = {"provider": provider, "target": target, "target_type": kind,
           "retrieved_at": datetime.now(UTC).isoformat(), "status": "ok",
           "confidence": "observation", "untrusted_content": web.UNTRUSTED}
    try:
        if provider in ("virustotal", "shodan", "intelx", "hibp") and not key(ctx, provider):
            return dict(out, status="needs_setup", detail=services(ctx)[provider]["setup"])
        if provider == "virustotal":
            resource = {"ip": "ip_addresses", "domain": "domains", "hash": "files", "url": "urls"}.get(kind)
            if not resource:
                raise ValueError("VirusTotal accepts domains, public IPs, URLs or file hashes.")
            identifier = base64.urlsafe_b64encode(target.encode()).decode().rstrip("=") if kind == "url" else target
            out["source_url"] = f"https://www.virustotal.com/gui/{ {'ip': 'ip-address', 'hash': 'file'}.get(kind, kind) }/{quote(identifier, safe='')}"
            data = await request_json(f"https://www.virustotal.com/api/v3/{resource}/{quote(identifier, safe='')}",
                                      {"x-apikey": key(ctx, provider)})
            if data is None:
                return dict(out, status="not_found", detail="No existing report; nothing was submitted.")
            if not isinstance(data, dict) or not isinstance(data.get("data"), dict) or not isinstance(data["data"].get("attributes"), dict):
                raise RuntimeError("Provider returned an unexpected report schema; no conclusion was drawn.")
            attrs = data["data"]["attributes"]
            out["data"] = {k: attrs[k] for k in ("last_analysis_stats", "last_analysis_date", "reputation", "categories",
                "creation_date", "registrar", "type_description", "meaningful_name", "sha256", "total_votes") if k in attrs}
            out["detail"] = "Existing report only. Detections are signals, not a definitive safety verdict."
        elif provider == "urlscan":
            if kind not in ("domain", "url", "ip"):
                raise ValueError("urlscan accepts a domain, URL or public IP.")
            query = ("page.url:" + json.dumps(target)) if kind == "url" else ("ip:" if kind == "ip" else "domain:") + target
            headers = {"api-key": key(ctx, provider)} if key(ctx, provider) else {}
            data = await request_json("https://urlscan.io/api/v1/search/", headers, {"q": query, "size": 10})
            if not isinstance(data, dict) or not isinstance(data.get("results"), list) or any(not isinstance(r, dict) for r in data["results"]):
                raise RuntimeError("Provider returned an unexpected search schema; no conclusion was drawn.")
            out["source_url"] = "https://urlscan.io/search/#" + quote(query, safe="")
            out["data"] = [{"id": r.get("_id"), "time": r.get("task", {}).get("time"),
                "page": {k: r.get("page", {}).get(k) for k in ("url", "domain", "ip", "title", "status")},
                "report": "https://urlscan.io/result/" + str(r.get("_id", "")) + "/",
                "screenshot": r.get("screenshot")} for r in (data or {}).get("results", [])[:10]]
            out["detail"] = "Existing scans only; no URL submitted. Open a report for requests, redirects and screenshot."
        elif provider == "internetdb":
            out["source_url"] = "https://internetdb.shodan.io/" + target
            data = await request_json(out["source_url"])
            if data is None:
                return dict(out, status="not_found", detail="No observation found; this does not establish absence of exposure.")
            if not isinstance(data, dict) or not isinstance(data.get("ports"), list) or not data.get("ip"):
                raise RuntimeError("Provider returned an unexpected IP schema; no conclusion was drawn.")
            out["data"] = {k: data.get(k) for k in ("ip", "ports", "hostnames", "cpes", "tags", "vulns")}
            out["detail"] = "Previously observed exposure; freshness and vulnerability applicability require verification. No host was scanned by Nova."
        elif provider == "shodan":
            return await shodan(ctx, target, kind, out)
        elif provider == "intelx":
            return await intelx(ctx, target, kind, out)
        elif provider == "xposedornot":
            return await xposedornot(target, out)
        elif provider == "hibp":
            out["source_url"] = "https://haveibeenpwned.com/"
            data = await request_json("https://haveibeenpwned.com/api/v3/breachedAccount/" + quote(target, safe=""),
                                      {"hibp-api-key": key(ctx, provider)}, {"truncateResponse": "false", "includeUnverified": "false"})
            if data is not None and (not isinstance(data, list) or any(not isinstance(r, dict) or not r.get("Name") for r in data)):
                raise RuntimeError("Provider returned an unexpected breach schema; no conclusion was drawn.")
            out["data"] = [{k: r.get(k) for k in ("Name", "Title", "Domain", "BreachDate", "AddedDate", "DataClasses", "IsVerified")}
                           for r in (data or [])[:100]]
            out["detail"] = "No listed verified breaches found; coverage is incomplete." if data is None else "Listed verified breaches; no passwords or breach contents retrieved."
        else:
            if kind not in ("domain", "ip"):
                raise ValueError("SpiderFoot is restricted to domains and public IPs.")
            out.update(await spiderfoot(ctx, target))
            out["source_url"] = "https://github.com/smicallef/spiderfoot"
        return out
    except (ValueError, RuntimeError, OSError, httpx.HTTPError, TimeoutError) as exc:
        # Never print request objects, headers, API keys or provider error bodies.
        return dict(out, status="error", detail=str(exc) if isinstance(exc, RuntimeError) else
                    "Lookup failed or timed out. Check provider availability, quota, credentials and target format; no conclusion was drawn.")


def evidence_body(result):
    """An adapter result becomes one auditable evidence card, retaining raw fields."""
    data = result.get("data")
    return {"title": result["provider"] + ": " + result["target"],
            "source_url": result.get("source_url", ""), "retrieved_at": result["retrieved_at"],
            "confidence": result.get("confidence", "candidate"), "status": result["status"],
            "excerpt": result.get("detail", "") + "\n" + json.dumps(data, ensure_ascii=False)[:4000],
            "provider": result["provider"], "target": result["target"], "result": result}


def source_result(provider, target, source_url, detail, data=None, status="ok"):
    return {"provider": provider, "target": target, "status": status, "source_url": source_url,
            "retrieved_at": datetime.now(UTC).isoformat(), "confidence": "observation",
            "detail": detail, "data": data}
