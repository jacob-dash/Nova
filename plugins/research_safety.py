"""Target-free URL inspection, resolver DNSSEC observations, public search links."""
import asyncio
import ipaddress
import json
import re
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
from app import toolkit


def _domain(value):
    value = str(value or "").strip().rstrip(".").encode("idna").decode("ascii").lower()
    labels = value.split(".")
    if (len(value) > 253 or len(labels) < 2 or labels[-1].isdigit() or
            any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", x) for x in labels)):
        raise ValueError("Give a domain name")
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return value
    raise ValueError("Give a domain name, not an IP")


@toolkit.tool(
    name="inspect_url_private",
    description="Inspect a URL locally and unwrap embedded destination parameters without DNS or HTTP requests. Never visits the target; cannot resolve opaque short links.",
    params={"url": ("string", "HTTP(S) URL to inspect locally")}, required=("url",),
    approval="safe", keywords=("private url", "url expander", "without revealing my ip"),
    guide="For URL checks without revealing the user's IP, use inspect_url_private. Never silently fall back to expand_url: it contacts the target. Opaque links require a separately configured remote fetcher; local inspection cannot discover their redirects.",
)
async def inspect_url_private(args, ctx):
    current = str(args.get("url", "")).strip()
    if len(current) > 16000:
        return "URL too long (maximum 16000 characters)."
    chain, seen = [], set()
    for _ in range(8):
        try:
            parts = urlsplit(current)
            if parts.scheme not in ("https", "http") or not parts.hostname or parts.username or parts.password:
                raise ValueError()
            _ = parts.port
        except ValueError:
            return "Give a valid HTTP(S) URL without embedded credentials. No requests were made."
        if current in seen:
            break
        seen.add(current)
        chain.append(current)
        params = parse_qs(parts.query)
        candidate = next((v[0] for k, v in params.items()
                          if k.lower() in ("url", "u", "target", "redirect", "redirect_url", "dest", "destination", "q")
                          and v and v[0].startswith(("http://", "https://"))), None)
        if not candidate:
            break
        current = candidate
    return ("Local inspection only: no DNS, HTTP, or third-party requests were made.\n"
            + "\n".join(f"{i+1}. {url}" for i, url in enumerate(chain))
            + "\nEmbedded destinations are unverified text, not an observed redirect chain or safety verdict. "
              "Opaque short links cannot be expanded in this mode. Use expand_url_remote to follow the redirects through Tor; it fails closed if Tor is unavailable.")


async def _dns(client, domain, kind):
    response = await client.get("https://dns.google/resolve", params={"name": domain, "type": kind, "do": "1", "cd": "0"})
    response.raise_for_status()
    data = response.json()
    if not isinstance(data, dict) or "Status" not in data:
        raise ValueError("Invalid resolver response")
    return {"type": kind, "status": data["Status"], "authenticated": data.get("AD") is True,
            "answers": data.get("Answer", [])[:12]}


@toolkit.tool(
    name="dnssec_observe",
    description="Query Google's validating DNS resolver for A, DS and DNSKEY records and its AD flag. Public DNS observations, not independent cryptographic validation.",
    params={"domain": ("string", "Public domain name")}, required=("domain",),
    approval="safe", keywords=("dnssec",),
    guide="Use dnssec_observe for DNSSEC OSINT. AD false alone does not prove broken DNSSEC; distinguish unsigned, failed and inconclusive results. Google sees the query and caller IP.",
)
async def dnssec_observe(args, ctx):
    try:
        domain = _domain(args.get("domain"))
        async with asyncio.timeout(15):
            async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
                records = await asyncio.gather(*(_dns(client, domain, kind) for kind in ("A", "DS", "DNSKEY")))
        return (f"DNSSEC observations for {domain}\nSource: https://dns.google/resolve\n"
                "Google receives your query and public IP. AD=true means this resolver reports authenticated data; "
                "AD=false is inconclusive alone. Status 2 is SERVFAIL, with several possible causes. "
                "DS absence on a subdomain is normal when it is not a delegation. No zone walking or host scan.\n"
                + json.dumps(records, ensure_ascii=False, indent=2))
    except (ValueError, httpx.HTTPError, TimeoutError) as exc:
        return f"DNSSEC observation failed ({type(exc).__name__}); no security conclusion available."


@toolkit.tool(
    name="public_discord_search_links",
    description="Build public web search links for a Discord ID or display name. Makes no requests, accesses no Discord messages, and does not identify a person.",
    params={"query": ("string", "Discord user ID or display name")}, required=("query",),
    approval="safe", keywords=("discord search", "google dorks"),
)
async def public_discord_search_links(args, ctx):
    query = str(args.get("query", "")).strip()
    if not query or len(query) > 150 or any(c in query for c in '\r\n"'):
        return "Give a display name or numeric user ID (1–150 characters; no quotes/newlines)."
    searches = [f'"{query}" "discord"', f'site:discord.com "{query}"', f'site:discord.gg "{query}"']
    return ("Public indexed web pages only. Display names are nonunique; search matches are not identity proof. "
            "Discord messages and private servers are not searched. No requests made; opening a link sends the query to Google.\n"
            + "\n".join("https://www.google.com/search?" + urlencode({"q": q}) for q in searches))
