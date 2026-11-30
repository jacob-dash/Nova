"""Bounded, report-only OSINT adapters. No URL submissions or file uploads."""
import asyncio
import base64
import ipaddress
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlsplit

import httpx

from . import web

PROVIDERS = ("virustotal", "urlscan", "internetdb", "hibp", "spiderfoot")
PASSIVE_MODULES = ("sfp_crt", "sfp_whois", "sfp_shodan", "sfp_virustotal")
MAX_BYTES = 2_000_000


def key(ctx, name):
    value = os.environ.get(name.upper() + "_API_KEY") or ctx.cfg.get(name + "_api_key")
    if not value and ctx.cfg.get(name + "_key_file"):
        try:
            value = Path(ctx.cfg[name + "_key_file"]).expanduser().read_text(encoding="utf-8-sig").strip()
        except OSError:
            pass
    return str(value or "").strip()


def services(ctx):
    required_keys = ("virustotal", "hibp", "opencorporates", "tineye")
    return {p: {"ready": bool(key(ctx, p)) if p in required_keys else
                Path(ctx.cfg.get("spiderfoot_script") or "__not_configured__").is_file() if p == "spiderfoot" else True,
                "setup": (p.upper() + "_API_KEY or " + p + "_key_file") if p in required_keys else
                "spiderfoot_script and optional spiderfoot_python" if p == "spiderfoot" else
                "Optional URLSCAN_API_KEY for authenticated quotas" if p == "urlscan" else "No key required"}
            for p in (*PROVIDERS, "wayback", "webpage", "gleif", "opencorporates", "tineye")}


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
    if provider == "hibp":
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


async def request_json(url, headers=None, params=None):
    # URLs are constructed from fixed service endpoints, never taken from results.
    async with asyncio.timeout(35):
        async with httpx.AsyncClient(timeout=20, follow_redirects=False) as client:
            async with client.stream("GET", url, headers={"User-Agent": "NovaResearch/1.0", **(headers or {})}, params=params) as r:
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
                    if len(body) > MAX_BYTES:
                        raise RuntimeError("Provider response exceeded the 2 MB limit.")
                return json.loads(body)


async def spiderfoot(ctx, target):
    script = Path(ctx.cfg.get("spiderfoot_script") or "__not_configured__").expanduser()
    if not script.is_file():
        return {"status": "needs_setup", "detail": "Set spiderfoot_script to an installed SpiderFoot sf.py; optionally set spiderfoot_python."}
    modules = ctx.cfg.get("spiderfoot_modules") or ["sfp_crt", "sfp_whois"]
    if not isinstance(modules, list) or not modules or any(m not in PASSIVE_MODULES for m in modules):
        raise ValueError("spiderfoot_modules must be a nonempty subset of: " + ", ".join(PASSIVE_MODULES))
    process = await asyncio.create_subprocess_exec(
        str(ctx.cfg.get("spiderfoot_python") or sys.executable), str(script.resolve()),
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
    try:
        data = json.loads(raw)
    except ValueError:
        # Some versions emit one JSON event per line instead of one document.
        data = [json.loads(line) for line in raw.splitlines() if line.strip()]
    return {"status": "ok", "data": data[:200] if isinstance(data, list) else data,
            "detail": "Passive module observations; candidate relationships require verification."}


async def lookup(ctx, provider, target, target_type=""):
    provider = str(provider).lower()
    if provider not in PROVIDERS:
        raise ValueError("Unknown OSINT provider.")
    target, kind = normalize(provider, target, target_type)
    out = {"provider": provider, "target": target, "target_type": kind,
           "retrieved_at": datetime.now(timezone.utc).isoformat(), "status": "ok",
           "confidence": "observation", "untrusted_content": web.UNTRUSTED}
    try:
        if provider in ("virustotal", "hibp") and not key(ctx, provider):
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
            "retrieved_at": datetime.now(timezone.utc).isoformat(), "confidence": "observation",
            "detail": detail, "data": data}
