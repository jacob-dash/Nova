"""subdomainfinder.spherein.space, the user's own subdomain finder (its own project, runs in k3s).

subdomain_scan starts a scan there, waits for it and gives back the counts, the names and the scan's
permanent page, so the user gets a link that keeps the whole result. find_subdomains (domain_tools.py)
stays the quick look without a page.

It asks the Sphere API gateway on this PC (/v1/subdomains/scans) with a sphere API key that has the
scopes "subdomains" and "write". The user makes that key in the portal; its file is
"subdomainfinder_key_file" in config.json. "subdomainfinder_api_url" and "subdomainfinder_api_host"
override where the gateway is."""
import asyncio
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from app import toolkit, web

DEFAULT_URL = "http://127.0.0.1:8700"
DEFAULT_HOST = "api.spherein.space"
SITE = "https://subdomainfinder.spherein.space/"
DOMAIN = re.compile(r"(?=.{3,253}$)(?:[^\s./:@?#\\%]{1,63}\.)+[^\s./:@?#\\%\d][^\s./:@?#\\%]{0,62}")   # the site checks the rest
KEY = re.compile(r"[A-Za-z0-9_\-.]{16,200}")
WAIT = 170           # seconds a call waits before saying the scan is still running
EVERY = 4
MAX_NAMES = 150


class FinderError(Exception):
    pass


def _domain(value):
    value = str(value or "").strip().rstrip(".").lower()
    if not DOMAIN.fullmatch(value):
        raise FinderError("Give a registrable domain, such as example.com: no address, link or path.")
    return value


def _where(ctx):
    cfg = ctx.cfg or {}
    base = str(cfg.get("subdomainfinder_api_url") or DEFAULT_URL).strip().rstrip("/")
    parts = urlsplit(base)
    if (parts.scheme != "http" or parts.hostname not in ("127.0.0.1", "localhost")
            or parts.username or parts.password or parts.path or parts.query):
        raise FinderError("subdomainfinder_api_url in config.json has to be a local address such as http://127.0.0.1:8700.")
    return base, str(cfg.get("subdomainfinder_api_host") or DEFAULT_HOST)


def _key(ctx):
    path = str((ctx.cfg or {}).get("subdomainfinder_key_file") or "").strip()
    if not path:
        raise FinderError("There is no key for the Subdomain Finder yet. The user makes one in the portal (API keys, "
                          "scopes subdomains and write) and names its file in config.json as subdomainfinder_key_file.")
    try:
        key = Path(os.path.expandvars(os.path.expanduser(path))).read_text(encoding="utf-8-sig").strip()
    except OSError:
        key = ""
    if not KEY.fullmatch(key):
        raise FinderError("The Subdomain Finder key file could not be read, or does not hold one API key.")
    return key


async def _call(ctx, method, path, body=None):
    base, host = _where(ctx)
    try:
        async with httpx.AsyncClient(timeout=30, trust_env=False) as client:
            reply = await client.request(method, base + path, json=body,
                                         headers={"authorization": "Bearer " + _key(ctx), "host": host})
    except httpx.TransportError:
        raise FinderError("The Sphere API gateway on this PC did not answer.") from None
    try:
        data = reply.json()
    except ValueError:
        data = None
    if reply.status_code >= 400 or not isinstance(data, dict):
        err = data.get("error") if isinstance(data, dict) else None
        said = err.get("message") if isinstance(err, dict) else ""
        raise FinderError(f"The Subdomain Finder refused (HTTP {reply.status_code}). {said or ''}".strip())
    return data


def _link(scan):
    url = str(scan.get("url") or "")
    if not re.fullmatch(re.escape(SITE) + r"[0-9TZ-]{20}/[a-z0-9.-]{3,253}", url):
        raise FinderError("The Subdomain Finder gave no usable address for the scan.")
    return url


def report(scan):
    """A scan as the text she reads: the page first, then what is missing, then the names."""
    head = f"{web.UNTRUSTED}\nPage: {_link(scan)}\nDomain: {scan.get('domain')} (scan {scan.get('id')})\n"
    if scan.get("status") == "failed":
        return head + f"The scan failed: {scan.get('error') or 'no reason given'}"
    if scan.get("status") != "done":
        p = scan.get("progress") or {}
        return head + (f"Still running ({p.get('step') or 'waiting'}, {p.get('names') or 0} names so far). The page shows "
                       f"it live; read it again with scan_id {scan.get('id')}.")
    c = scan.get("counts") or {}
    lines = [f"Found {c.get('found', 0)} names: {c.get('resolving', 0)} have an address on {c.get('unique_ips', 0)} IPs; "
             f"Cloudflare on for {c.get('cloudflare_on', 0)}, off for {c.get('cloudflare_off', 0)}."]
    for state, words in (("failed", "No answer from"), ("limited", "Limited, not asked fully"), ("partial", "Only part of the answer from")):
        some = [f"{s.get('name')} ({s.get('note')})" if s.get("note") else str(s.get("name"))
                for s in scan.get("sources") or [] if s.get("state") == state]
        if some:
            lines.append(f"{words}: {'; '.join(some)}. Names only known there are missing.")
    if scan.get("wildcard_certificates"):
        lines.append("A wildcard certificate covers names under " + ", ".join(scan["wildcard_certificates"][:5])
                     + ": names there need not show up in certificate logs.")
    if scan.get("wildcard_dns"):
        lines.append("Any name gets a DNS answer under " + ", ".join(scan["wildcard_dns"][:5])
                     + ": names marked wildcard may not really exist.")
    lines += [str(n) for n in scan.get("notes") or []]
    names = scan.get("subdomains") or []
    total = scan.get("total") or len(names)
    lines.append(f"Names{f' (first {len(names)} of {total}; the page has all)' if total > len(names) else ''}:")
    for n in names:
        cf = {True: "Cloudflare", False: "not Cloudflare"}.get(n.get("cloudflare"), "")
        what = ", ".join(n.get("ips") or []) or {"failed": "DNS did not answer", "unchecked": "not looked up"}.get(n.get("state"), "no address")
        lines.append(" | ".join(x for x in (str(n.get("name")), what, cf, "wildcard" if n.get("wildcard") else "") if x))
    return head + "\n".join(lines)


@toolkit.tool(
    "subdomain_scan",
    "Run a scan on the user's own Subdomain Finder (subdomainfinder.spherein.space) and get its permanent page: "
    "names from passive public sources, each checked in DNS, with IP addresses and Cloudflare on or off. "
    "Give domain to start one, or scan_id to read one again.",
    {"domain": ("string", "Registrable domain, such as example.com (no subdomain)"),
     "scan_id": ("integer", "Read this earlier scan instead of starting one"),
     "common_names": ("boolean", "Also try about 280 common names in DNS; off by default"),
     "private": ("boolean", "Not listed on the site, deleted after a day"),
     "fresh": ("boolean", "Scan again even if one finished in the last 10 minutes")},
    approval="safe",
    keywords=["subdomain finder", "subdomain scan", "subdomainfinder"],
    guide="Use subdomain_scan when the user wants a subdomain scan, its addresses or a link to keep; give them the Page "
    "link. Say which sources gave no answer, and never call the list complete.",
)
async def subdomain_scan(args, ctx):
    try:
        number = args.get("scan_id")
        if number:
            if isinstance(number, bool) or not str(number).isdigit():
                raise FinderError("scan_id is the number of a scan.")
            scan = {"id": int(number)}
        else:
            for n in ("common_names", "private", "fresh"):
                if not isinstance(args.get(n) or False, bool):
                    raise FinderError(f"{n} is true or false.")
            scan = await _call(ctx, "POST", "/v1/subdomains/scans", {
                "domain": _domain(args.get("domain")), "wordlist": args.get("common_names") is True,
                "private": args.get("private") is True, "fresh": args.get("fresh") is True})
        path = f"/v1/subdomains/scans/{int(scan['id'])}?limit={MAX_NAMES}"
        for _ in range(int(WAIT / EVERY)):
            scan = await _call(ctx, "GET", path)
            if number or scan.get("status") in ("done", "failed"):
                break
            await asyncio.sleep(EVERY)
        return report(scan)
    except (FinderError, ValueError) as exc:
        return f"No scan result: {exc}"
