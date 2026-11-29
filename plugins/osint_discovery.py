"""Bounded public-source discovery and an optional theHarvester adapter."""
import asyncio
import json
import ipaddress
import os
from pathlib import Path
import re
import shutil
import subprocess
import uuid
from urllib.parse import quote, urlsplit

import httpx

from app import toolkit, web

# Do not import other decorated plugins: the loader imports each with its own
# module name, and importing them again would register their tools twice.
EMAIL = re.compile(r"(?<![\w.+-])[A-Z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Z0-9](?:[A-Z0-9.-]*[A-Z0-9])?\.[A-Z]{2,63}(?![\w-])", re.I)


def _domain(value):
    value = str(value or "").strip().rstrip(".")
    try:
        value = value.encode("idna").decode("ascii").lower()
    except UnicodeError:
        raise ValueError("Give a domain name such as example.com.") from None
    labels = value.split(".")
    if (len(value) > 253 or len(labels) < 2 or labels[-1].isdigit() or
            any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels)):
        raise ValueError("Give a domain name such as example.com, without a URL or command options.")
    try:
        ipaddress.ip_address(value)
    except ValueError:
        return value
    raise ValueError("Give a domain, not an IP address.")


async def _api(path):
    async with asyncio.timeout(25):
        status, _, body, _ = await web._get("https://api.github.com/" + path, "application/vnd.github+json")
    if status != 200:
        raise ValueError(f"GitHub HTTP {status}")
    return json.loads(body)


def result(data):
    return web.UNTRUSTED + "\n" + json.dumps(data, ensure_ascii=False)


@toolkit.tool(
    "domain_email_search", "Find published email candidates for a domain in public search snippets, with evidence URLs.",
    {"domain": ("string", "Domain such as example.com")}, required=["domain"], approval="safe",
    keywords=["email discovery", "domain emails", "email addresses", "infoga"],
    guide="Use domain_email_search for public email discovery by domain. Snippets are incomplete and can be stale; matches do not verify ownership or deliverability.",
)
async def domain_email_search(args, ctx):
    try:
        domain = _domain(args.get("domain"))
        rows = await asyncio.wait_for(asyncio.to_thread(web._search, f'"@{domain}"'), 30)
    except (ValueError, ImportError, TimeoutError, OSError) as exc:
        return result({"status": "unavailable", "error": str(exc)[:200]})
    except Exception:
        return result({"status": "unavailable", "error": "Search provider failed; no conclusion can be drawn."})
    found = {}
    for row in rows[:6]:
        source = str(row.get("href") or "")
        if urlsplit(source).scheme not in ("http", "https"):
            continue
        text = str(row.get("title") or "")[:500] + " " + str(row.get("body") or "")[:5000]
        for email in EMAIL.findall(text):
            if email.rsplit("@", 1)[-1].lower() != domain:
                continue
            evidence = found.setdefault(email.lower(), [])
            if source not in evidence:
                evidence.append(source)
    return result({"domain": domain, "status": "candidates" if found else "no_indexed_matches",
                   "emails": [{"email": email, "sources": sources} for email, sources in sorted(found.items())][:50],
                   "notes": ["Search snippets only, up to six results; no mailbox probes or email sent.",
                             "Candidates may be stale or misattributed. Empty results do not prove absence."]})


async def dns_record(client, name, kind):
    response = await client.get("https://cloudflare-dns.com/dns-query", params={"name": name, "type": kind},
                                headers={"accept": "application/dns-json"})
    response.raise_for_status()
    data = response.json()
    status = data.get("Status")
    return {"status": status, "answers": [r.get("data", "") for r in data.get("Answer", [])
                                         if r.get("type") == {"MX": 15, "TXT": 16}[kind]][:30]}


@toolkit.tool(
    "email_domain_info", "Inspect a domain's MX, SPF and DMARC DNS records; accepts an email but queries only its domain.",
    {"target": ("string", "An email address or domain")}, required=["target"], approval="safe",
    keywords=["email domain", "emailinfo", "mx records", "spf", "dmarc"],
)
async def email_domain_info(args, ctx):
    try:
        target = str(args.get("target") or "").strip()
        if "@" in target and (target.count("@") != 1 or not target.split("@")[0]):
            raise ValueError("Give an email address or domain.")
        domain = _domain(target.rsplit("@", 1)[-1])
    except ValueError as exc:
        return result({"status": "invalid_input", "error": str(exc)})
    async with httpx.AsyncClient(timeout=10, follow_redirects=False) as client:
        queries = await asyncio.gather(dns_record(client, domain, "MX"), dns_record(client, domain, "TXT"),
                                       dns_record(client, "_dmarc." + domain, "TXT"), return_exceptions=True)
    records, errors = {}, []
    for label, value in zip(("mx", "spf", "dmarc"), queries):
        if isinstance(value, Exception):
            errors.append(label + ": DNS provider unavailable")
            continue
        records[label] = value
        if label != "mx":
            prefix = "v=spf1" if label == "spf" else "v=dmarc1"
            value["answers"] = [v for v in value["answers"] if v.replace('"', '').lower().startswith(prefix)]
        if value["status"] not in (0, 3):
            errors.append(label + ": DNS query failed (status " + str(value["status"]) + ")")
    return result({"domain": domain, "source": "https://cloudflare-dns.com/dns-query", "records": records,
                   "errors": errors, "status": "partial" if errors else "complete",
                   "notes": ["DNS configuration only; does not verify a mailbox, person, or deliverability.",
                             "MX 0 . is Null MX (domain does not accept mail); missing MX alone is inconclusive."]})


@toolkit.tool(
    "github_identity_links", "Read a GitHub user's public linked accounts and public GPG key identities as review candidates.",
    {"username": ("string", "One GitHub username")}, required=["username"], approval="safe",
    keywords=["identity links", "identity discovery", "pgp", "gpg", "sylva"],
    guide="Use github_identity_links for Sylva-style public profile and key pivots. Never infer shared identity from matching names or keys; present candidates with their source. Does not recursively follow identities.",
)
async def github_identity_links(args, ctx):
    user = str(args.get("username") or "")
    if not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?", user):
        return "Give one GitHub username (1-39 letters, digits or hyphens)."
    paths = [f"users/{quote(user)}/social_accounts?per_page=30", f"users/{quote(user)}/gpg_keys?per_page=30"]
    values = await asyncio.gather(*(_api(path) for path in paths), return_exceptions=True)
    links, keys, errors = [], [], []
    for path, data in zip(paths, values):
        source = "https://api.github.com/" + path
        if isinstance(data, Exception) or not isinstance(data, list):
            errors.append(source + ": unavailable")
            continue
        for row in data[:30]:
            if not isinstance(row, dict):
                continue
            if "/social_accounts" in path:
                links.append({"provider": row.get("provider"), "url": row.get("url"), "source": source})
            else:
                keys.append({"key_id": row.get("key_id"), "created_at": row.get("created_at"),
                             "expires_at": row.get("expires_at"), "emails": (row.get("emails") or [])[:20], "source": source})
    return result({"username": user, "linked_accounts": links, "public_gpg_keys": keys, "errors": errors,
                   "status": "partial" if errors else "complete",
                   "notes": ["Public account assertions and key metadata, not verified real-world identity.",
                             "Up to 30 links/keys; no recursive search. No findings does not establish absence."]})


@toolkit.tool(
    "osint_industries_lookup", "Query the official OSINT Industries API using a locally configured key. Uses paid credits.",
    {"type": ("string", "email, phone, username, name or wallet"), "query": ("string", "One selector to look up")},
    required=["type", "query"], approval="ask", keywords=["osint industries", "osint.industries"],
    guide="OSINT Industries lookups use paid credits and send the selector to that provider. Premium modules are disabled. Report provenance, warnings and uncertainty from the response.",
)
async def osint_industries_lookup(args, ctx):
    kind, query = args.get("type"), args.get("query")
    if kind not in ("email", "phone", "username", "name", "wallet") or not isinstance(query, str) or not 1 <= len(query.strip()) <= 200 or any(ord(c) < 32 for c in query):
        return "Give type email|phone|username|name|wallet and one query of 1-200 characters."
    key = os.environ.get("OSINT_INDUSTRIES_API_KEY", "").strip()
    if not key:
        keyfile = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "waifu" / "osint-industries.key"
        try:
            key = keyfile.read_text(encoding="utf-8").strip()
        except OSError:
            pass
    if not key:
        return "OSINT Industries is not configured. Set OSINT_INDUSTRIES_API_KEY or %LOCALAPPDATA%\\waifu\\osint-industries.key on the PC. Requires API access and credits. Never send the key in Discord."
    try:
        async with httpx.AsyncClient(timeout=75, follow_redirects=False) as client:
            async with client.stream("POST", "https://api.osint.industries/v2/request", headers={"api-key": key},
                                     json={"type": kind, "query": query.strip(), "timeout": 60, "exact_match": True, "premium": False}) as response:
                if response.status_code != 200:
                    reasons = {401: "API key rejected", 402: "insufficient credits", 429: "rate limited"}
                    return f"OSINT Industries: {reasons.get(response.status_code, 'request failed')} (HTTP {response.status_code})."
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > 1_000_000:
                        return "OSINT Industries response exceeded 1 MB; not displayed. Credits may have been used."
                data = json.loads(body)
        # Retain the provider response, including confidence, source and warning fields.
        serialized = json.dumps(data, ensure_ascii=False).replace(key, "[REDACTED]")
        if len(serialized) > 10000:
            return "OSINT Industries response exceeded the 10,000-character display limit; not displayed to avoid dropping provenance. Credits may have been used."
        return web.UNTRUSTED + "\nOSINT Industries provider results; candidate associations are not verified identity.\n" + serialized
    except (httpx.HTTPError, ValueError):
        return "OSINT Industries request failed or returned invalid JSON. Credits may have been used; check the provider before retrying."


# Fixed passive sources only. Source keys, if required, remain in the tool's own configuration.
HARVEST_SOURCES = {"crtsh", "certspotter", "commoncrawl", "duckduckgo", "baidu", "bing", "hunter", "github-code",
                   "hackertarget", "otx", "rapiddns", "subdomaincenter", "threatminer", "urlscan",
                   "waybackarchive", "yahoo"}


async def run_harvester(command, cwd):
    """Drain bounded output without allowing a noisy child to consume unlimited memory."""
    proc = await asyncio.create_subprocess_exec(*command, cwd=str(cwd), stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    output = bytearray()
    async def drain():
        while chunk := await proc.stdout.read(8192):
            output.extend(chunk[:max(0, 12000 - len(output))])
        await proc.wait()
    try:
        await asyncio.wait_for(drain(), 150)
    except (TimeoutError, asyncio.CancelledError) as exc:
        if proc.returncode is None:
            if os.name == "nt":
                # uv can launch a Python child; terminate the whole process tree.
                killer = await asyncio.create_subprocess_exec("taskkill", "/PID", str(proc.pid), "/T", "/F",
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                await killer.wait()
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
        await proc.wait()
        if isinstance(exc, asyncio.CancelledError):
            raise
        return "timeout", output.decode("utf-8", "replace")
    return proc.returncode, output.decode("utf-8", "replace")


@toolkit.tool(
    "harvest_domain", "Run an optional local theHarvester installation for bounded passive domain/email discovery.",
    {"domain": ("string", "Target domain"), "sources": ("string", "Optional comma-separated passive sources; default crtsh,certspotter")},
    required=["domain"], approval="ask", keywords=["theharvester", "harvester", "harvest domain"],
)
async def harvest_domain(args, ctx):
    try:
        domain = _domain(args.get("domain"))
        sources = str(args.get("sources") or "crtsh,certspotter").lower().split(",")
        sources = list(dict.fromkeys(s.strip() for s in sources))
        if not sources or len(sources) > 8 or any(s not in HARVEST_SOURCES for s in sources):
            raise ValueError("Choose up to eight sources: " + ", ".join(sorted(HARVEST_SOURCES)))
    except ValueError as exc:
        return str(exc)
    # Trusted local config is an argv array, never parsed by a shell. Allows uv --directory ... run theHarvester.
    command = ctx.cfg.get("theharvester_command") or [shutil.which("theHarvester") or "theHarvester"]
    if not isinstance(command, list) or not command or any(not isinstance(v, str) or not v for v in command):
        return "theharvester_command must be a nonempty argv array in config.json. See docs/osint-discovery.md."
    directory = Path(ctx.data_dir) / "theharvester" / uuid.uuid4().hex
    directory.mkdir(parents=True, exist_ok=True)
    argv = [*command, "-d", domain, "-b", ",".join(sources), "-l", "100", "-f", str(directory / "report")]
    try:
        code, text = await run_harvester(argv, directory)
    except OSError:
        return "theHarvester could not start. Install it separately and configure theharvester_command; see docs/osint-discovery.md."
    text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)
    return result({"domain": domain, "sources": sources, "status": "completed" if code == 0 else "incomplete",
                   "exit": code, "report_directory": str(directory), "output": text,
                   "notes": ["Passive sources only; provider configuration/quotas affect coverage.",
                             "Output capped at 12 KB; full reports remain on the PC. No findings do not prove absence."]})
