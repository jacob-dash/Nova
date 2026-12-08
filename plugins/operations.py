"""Operations tools; business logic lives in app.operations for shared callers."""
import inspect
import json
import asyncio
from app import operations, toolkit, web

SPECS = {
    "app_bookmark": ("Save application launcher links locally. Links are opened only by the user; adding one does not probe it.", {"action": ("string", "list, add or archive"), "title": ("string", "App name"), "url": ("string", "HTTP(S) app URL"), "notes": ("string", "Optional description"), "item_id": ("string", "Bookmark id to archive")}, ["action"], "safe"),
    "expand_url_remote": ("Expand a shortened link by following its redirects through Tor (or a configured proxy override), so the target never sees the user's IP. Never falls back to direct traffic.", {"url": ("string", "Public HTTP(S) URL")}, ["url"], "ask"),
    "security_workbench": ("Burp-style offline decoder, encoder, SHA-256, text comparison and pasted security-header checks.", {"action": ("string", "base64_encode, base64_decode, url_encode, url_decode, sha256, compare, headers"), "text": ("string", "Input text or pasted headers"), "other": ("string", "Second text for compare")}, ["action", "text"], "safe"),
    "import_burp_report": ("Import a pasted Burp issues XML report into saved findings. Does not scan, intercept or import request bodies.", {"xml": ("string", "Burp issues XML export, up to 25000 characters"), "investigation": ("string", "Optional investigation id")}, ["xml"], "ask"),
    "risk_register": ("Maintain an asset, control and risk register with owners, due dates and user-assessed risk scores.", {"action": ("string", "summary, asset, control, finding, update"), "title": ("string", "Item title"), "owner": ("string", "Responsible owner"), "notes": ("string", "Assessment or evidence notes"), "source_url": ("string", "Evidence reference"), "framework": ("string", "Optional framework/control label"), "due": ("string", "YYYY-MM-DD review date"), "likelihood": ("integer", "1–5"), "impact": ("integer", "1–5"), "item_id": ("string", "Item to update"), "status": ("string", "open, in_progress, resolved, accepted")}, ["action"], "safe"),
    "risk_advisories": ("Search CISA's known exploited vulnerability catalog by vendor, product or CVE. Not a scan or proof your software is vulnerable.", {"query": ("string", "Vendor, product or CVE")}, ["query"], "safe"),
    "canary_manage": ("Register Canarytokens locally, record alerts, create HTTP/DNS tokens or sync triggered counts using a configured Thinkst Canary console. Never visits token URLs.", {"action": ("string", "list, register, event, create, sync"), "title": ("string", "Token placement memo"), "url": ("string", "Existing token URL for register"), "token_type": ("string", "http or dns"), "item_id": ("string", "Registered token id for event"), "notes": ("string", "Received alert details")}, ["action"], "ask"),
    "dork_queries": ("Generate domain-scoped Google searches for public documents and documentation; no requests are made.", {"domain": ("string", "Domain to scope searches to"), "query": ("string", "Optional text phrase")}, ["domain"], "safe"),
    "osint_catalog": ("Search the live awesome-osint tool catalog without installing or executing entries.", {"query": ("string", "Topic or tool name")}, ["query"], "safe"),
    "discord_public_search": ("Search publicly indexed web references to a Discord ID or display name. No Discord login, private scraping or identity verification.", {"query": ("string", "User ID or display name")}, ["query"], "safe"),
    "discord_archive": ("Import a user-provided Discord message JSON archive or search local imports by ID, name or text. No live scraping.", {"action": ("string", "import or search"), "data": ("string", "JSON array or messages export, up to 25000 characters"), "query": ("string", "Exact numeric user ID, display name or message text")}, ["action"], "ask"),
    "signal_observations": ("Record public radio observations, list saved observations or fetch NOAA space-weather alerts. No communications interception.", {"action": ("string", "list, record, space_weather"), "title": ("string", "Observation label"), "frequency_mhz": ("number", "Observed frequency in MHz"), "mode": ("string", "AM, FM, SSB or other observed mode"), "notes": ("string", "Observation notes"), "source_url": ("string", "Public source/receiver reference")}, ["action"], "safe"),
}


def register(name, spec):
    description, params, required, approval = spec
    async def handler(args, ctx):
        try:
            fn = operations.HANDLERS[name]
            result = await fn(args, ctx) if inspect.iscoroutinefunction(fn) else await asyncio.to_thread(fn, args, ctx)
        except Exception as exc:
            # Network error strings may contain proxy or API credentials. Only return their class.
            result = {"status": "error", "detail": str(exc) if isinstance(exc, ValueError) else f"Operation failed ({type(exc).__name__})."}
        return web.UNTRUSTED + "\n" + json.dumps(result, ensure_ascii=False, indent=2)
    handler.__name__ = name
    toolkit.tool(name, description, params, required=required, approval=approval,
                 keywords=(name.replace("_", " "),))(handler)   # the description says it all: no guide repeating it


for _name, _spec in SPECS.items():
    register(_name, _spec)
