"""Public domain research and HTTP redirect inspection; no API keys needed."""
import asyncio
import ipaddress
import json
import re
import uuid
from urllib.parse import quote, urlsplit

import httpx

from app import toolkit, web

SECONDS = 30
MAX_HOPS = 10
MAX_NAMES = 200
RECORD_CHARS = 12000
REDIRECTS = {301, 302, 303, 307, 308}
SOURCE_SECONDS = 15


def _domain(value):
    """Accept a domain or extract its exact hostname from a web URL."""
    value = str(value or "").strip()
    if "://" in value:
        parts = urlsplit(value)
        if parts.scheme not in ("http", "https") or parts.username or parts.password:
            raise ValueError("Give a domain name or an HTTP(S) URL without a login.")
        value = parts.hostname or ""
    value = value.rstrip(".").encode("idna").decode("ascii").lower()
    try:
        ipaddress.ip_address(value)
    except ValueError:
        pass
    else:
        raise ValueError("Give a domain name, not an IP address.")
    labels = value.split(".")
    if (len(value) > 253 or len(labels) < 2 or
            any(not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                for label in labels) or labels[-1].isdigit()):
        raise ValueError("Give a valid domain name, such as example.com.")
    return value


async def _json(url):
    status, _, body, final = await web._get(url, "application/json")
    if status == 404:
        raise web.WebError(f"No public record was found at {final} (HTTP 404).")
    if status >= 400:
        raise web.WebError(f"The lookup service returned HTTP {status}; try again later.")
    try:
        return json.loads(body), final
    except ValueError:
        raise web.WebError("The lookup service returned invalid or oversized JSON; no complete result is available.")


def _error(exc):
    if isinstance(exc, (ValueError, web.WebError)):
        return f"Lookup failed: {exc}"
    if isinstance(exc, TimeoutError):
        return f"The lookup took longer than {SECONDS} seconds, so I stopped waiting."
    return f"Could not reach the lookup service ({type(exc).__name__})."


def _strict(status, final):
    if status == 404:
        raise web.WebError(f"No public record was found at {final} (HTTP 404).")
    if status in (429, 503):
        raise web.WebError("rate-limited or busy")
    if status != 200:
        raise web.WebError(f"HTTP {status}")


async def _crtsh(domain):
    records, final = await _json(f"https://crt.sh/?q={quote('%.' + domain, safe='')}&output=json")
    if not isinstance(records, list):
        raise web.WebError("unexpected response")
    return [n for r in records if isinstance(r, dict) for n in str(r.get("name_value") or "").splitlines()], final


async def _certspotter(domain):
    records, final = await _json("https://api.certspotter.com/v1/issuances?domain=" + quote(domain, safe="") +
                                 "&include_subdomains=true&expand=dns_names")
    if not isinstance(records, list):
        raise web.WebError("unexpected response")
    return [str(n) for r in records if isinstance(r, dict) for n in (r.get("dns_names") or [])], final


async def _hackertarget(domain):
    status, _, body, final = await web._get(
        f"https://api.hackertarget.com/hostsearch/?q={quote(domain, safe='')}", "text/plain")
    _strict(status, final)
    names = []
    for line in body.splitlines():
        if not line.strip() or ("truncated" in line.lower() and names):
            continue
        name, comma, address = line.partition(",")
        if not comma:
            raise web.WebError("error or rate limit")
        # Reject service error text rather than misreporting zero names.
        ipaddress.ip_address(address.strip())
        names.append(name.strip())
    if not names:
        raise web.WebError("error or rate limit")
    return names, final


async def _rapiddns(domain):
    status, _, body, final = await web._get(f"https://rapiddns.io/subdomain/{quote(domain, safe='')}?full=1")
    _strict(status, final)
    if "rapiddns" not in body[:5000].lower():
        raise web.WebError("unexpected page (blocked or changed)")
    return re.findall(r"[A-Za-z0-9*._-]+\." + re.escape(domain) + r"(?![A-Za-z0-9-]|\.[A-Za-z0-9])", body), final


async def _urlscan(domain):
    data, final = await _json("https://urlscan.io/api/v1/search/?size=1000&q=" +
                              quote(f"page.apexDomain:{domain}", safe=""))
    if not isinstance(data, dict) or not isinstance(data.get("results"), list):
        raise web.WebError("unexpected response")
    rows = [r for r in data["results"] if isinstance(r, dict)]
    return [str((r.get(k) or {}).get("domain") or "") for r in rows for k in ("page", "task")], final


async def _wayback(domain):
    status, _, body, final = await web._get(
        "https://web.archive.org/cdx/search/cdx?url=" + quote("*." + domain, safe="*") +
        "&fl=original&collapse=urlkey&limit=5000", "text/plain")
    _strict(status, final)
    if "<html" in body[:500].lower():
        raise web.WebError("archive temporarily offline")
    names = []
    for line in body.splitlines():
        line = line.strip()
        try:
            names.append(urlsplit(line if "://" in line else "http://" + line).hostname or "")
        except ValueError:
            continue
    return names, final


async def _subdomain_center(domain):
    names, final = await _json(f"https://api.subdomain.center/?domain={quote(domain, safe='')}")
    if not isinstance(names, list):
        raise web.WebError("rate-limited or busy")
    return [str(n) for n in names], final


# Free, keyless, passive datasets. None of them touch the target itself.
SUBDOMAIN_SOURCES = {
    "crt.sh": _crtsh,
    "CertSpotter": _certspotter,
    "HackerTarget": _hackertarget,
    "RapidDNS": _rapiddns,
    "urlscan": _urlscan,
    "Wayback Machine": _wayback,
    "subdomain.center": _subdomain_center,
}


def _short(exc):
    if isinstance(exc, TimeoutError):
        return f"no answer within {SOURCE_SECONDS} s"
    text = str(exc).strip() if isinstance(exc, (ValueError, web.WebError)) else ""
    return (text or type(exc).__name__)[:80]


async def collect_subdomains(domain):
    """({name: set of sources}, [(source, count or error text)], first source URL).
    Raises WebError only when every source failed."""
    async def one(fetch):
        async with asyncio.timeout(SOURCE_SECONDS):
            return await fetch(domain)
    results = await asyncio.gather(*(one(f) for f in SUBDOMAIN_SOURCES.values()), return_exceptions=True)
    found, report, first = {}, [], None
    for source, outcome in zip(SUBDOMAIN_SOURCES, results):
        if isinstance(outcome, BaseException):
            if not isinstance(outcome, Exception):
                raise outcome
            report.append((source, "unavailable (" + _short(outcome) + ")"))
            continue
        raw, final = outcome
        first = first or final
        mine = set()
        for name in raw:
            name = str(name).strip().lower()
            wildcard = name.startswith("*.")
            try:
                name = _domain(name[2:] if wildcard else name)
            except (ValueError, UnicodeError):
                continue
            if name.endswith("." + domain) or (wildcard and name == domain):
                mine.add(("*." if wildcard else "") + name)
        for name in mine:
            found.setdefault(name, set()).add(source)
        report.append((source, len(mine)))
    if first is None:
        raise web.WebError(
            f"All {len(SUBDOMAIN_SOURCES)} subdomain sources are unavailable or rate-limited right now. "
            "Try again later; this is not evidence that no subdomains exist.")
    return found, report, first


@toolkit.tool(
    "find_subdomains",
    "Find known subdomains by querying several free passive datasets at once and merging them: "
    "Certificate Transparency (crt.sh, CertSpotter), passive DNS (HackerTarget, RapidDNS), urlscan.io scans, "
    "Wayback Machine URLs and subdomain.center. Passive discovery, not a scan or a complete list; "
    "names may be historical or no longer resolve.",
    {"domain": ("string", "Domain to search under, such as example.com")},
    required=["domain"], approval="safe",
    keywords=["subdomain", "subdomains", "certificate transparency"],
    guide="Use find_subdomains for subdomain discovery. Explain that the sources are "
    "incomplete and historical; do not claim the names are live or that an empty result proves none exist. "
    "Use map_domain_hosts when the user wants to know which names resolve, their IPs, or dangling records.",
)
async def find_subdomains(args, ctx):
    try:
        domain = _domain(args.get("domain"))
        async with asyncio.timeout(SECONDS):
            found, report, final = await collect_subdomains(domain)
        names = sorted(found)
        shown = names[:MAX_NAMES]
        sources = "; ".join(f"{s}: {c if isinstance(c, str) else str(c) + ' names'}" for s, c in report)
        several = sum(1 for n in names if len(found[n]) > 1)
        return (f"{web.UNTRUSTED}\nSource: {final}\n"
                f"Sources checked: {sources}.\n"
                f"Known names under {domain}: {len(names)} unique ({several} seen by more than one source); "
                f"showing {len(shown)}.\n"
                "Historical, incomplete public records; not checked for current DNS or availability. "
                "Wildcard entries describe a pattern, not a discovered host.\n" +
                ("\n".join(shown) if shown else "No matching names returned; this does not prove there are no subdomains."))
    except (ValueError, web.WebError, httpx.HTTPError, httpx.InvalidURL, OSError, TimeoutError) as exc:
        return _error(exc)


# CNAME suffixes of hosted services where a removed site leaves a name another
# customer may be able to claim. A match alone proves nothing; a record is only
# flagged when its CNAME target no longer resolves.
TAKEOVER_SERVICES = {
    "amazonaws.com": "AWS (S3/Elastic Beanstalk)", "cloudfront.net": "AWS CloudFront",
    "azurewebsites.net": "Azure App Service", "cloudapp.net": "Azure", "cloudapp.azure.com": "Azure",
    "trafficmanager.net": "Azure Traffic Manager", "blob.core.windows.net": "Azure Blob Storage",
    "azureedge.net": "Azure CDN", "azurefd.net": "Azure Front Door", "azurestaticapps.net": "Azure Static Web Apps",
    "herokuapp.com": "Heroku", "herokudns.com": "Heroku", "github.io": "GitHub Pages",
    "gitlab.io": "GitLab Pages", "bitbucket.io": "Bitbucket", "netlify.app": "Netlify", "netlify.com": "Netlify",
    "vercel.app": "Vercel", "vercel-dns.com": "Vercel", "fly.dev": "Fly.io", "surge.sh": "Surge",
    "myshopify.com": "Shopify", "ghost.io": "Ghost", "wordpress.com": "WordPress.com",
    "pantheonsite.io": "Pantheon", "zendesk.com": "Zendesk", "readme.io": "ReadMe", "helpscoutdocs.com": "Help Scout",
    "unbouncepages.com": "Unbounce", "webflow.io": "Webflow", "wpengine.com": "WP Engine",
    "fastly.net": "Fastly", "firebaseapp.com": "Firebase", "web.app": "Firebase", "appspot.com": "Google App Engine",
    "ngrok.io": "ngrok", "agilecrm.com": "Agile CRM", "tumblr.com": "Tumblr", "strikinglydns.com": "Strikingly",
    "squarespace.com": "Squarespace", "cargocollective.com": "Cargo", "uservoice.com": "UserVoice",
    "freshdesk.com": "Freshdesk", "launchrock.com": "LaunchRock", "kinsta.cloud": "Kinsta",
}
MAX_RESOLVE = 150
MAX_INTERNETDB = 40
DNS_SECONDS = 45
EXPOSURE_SECONDS = 20


def _service(target):
    target = target.rstrip(".").lower()
    return next((label for suffix, label in TAKEOVER_SERVICES.items()
                 if target == suffix or target.endswith("." + suffix)), None)


def _is_global(address):
    try:
        return ipaddress.ip_address(address).is_global
    except ValueError:
        return False


async def _resolve(client, name):
    """{status, cnames, addresses} for name, through Cloudflare DNS over HTTPS."""
    out = {"status": None, "cnames": [], "addresses": []}
    for kind, code in (("A", 1), ("AAAA", 28)):
        response = await client.get("https://cloudflare-dns.com/dns-query", params={"name": name, "type": kind},
                                    headers={"accept": "application/dns-json"})
        response.raise_for_status()
        data = response.json()
        if kind == "A":
            out["status"] = data.get("Status")
        for answer in data.get("Answer") or []:
            value = str(answer.get("data") or "").rstrip(".").lower()
            if answer.get("type") == 5 and value not in out["cnames"]:
                out["cnames"].append(value)
            elif answer.get("type") == code and value not in out["addresses"]:
                out["addresses"].append(value)
        if out["status"] != 0:
            break           # NXDOMAIN or a failure for A; AAAA would say the same
    return out


async def _internetdb(client, address):
    response = await client.get("https://internetdb.shodan.io/" + address)
    if response.status_code == 404:
        return None
    response.raise_for_status()
    data = response.json()
    return data if isinstance(data, dict) else None


def _hosts_from(value, domain):
    names, rejected = [], []
    for word in re.split(r"[\s,]+", str(value or "")):
        if not word:
            continue
        try:
            name = _domain(word)
        except (ValueError, UnicodeError):
            rejected.append(word[:60])
            continue
        if name == domain or name.endswith("." + domain):
            names.append(name)
        else:
            rejected.append(word[:60])
    return list(dict.fromkeys(names)), rejected


def _exposure_note(seen, hosts):
    if seen == "unavailable":
        return " [InternetDB unavailable]"
    if not seen:
        return " [InternetDB: no observations]"
    bits = []
    if seen.get("ports"):
        bits.append("ports " + ",".join(str(p) for p in seen["ports"][:20]))
    if seen.get("tags"):
        bits.append("tags " + ",".join(map(str, seen["tags"][:6])))
    if seen.get("vulns"):
        bits.append(f"{len(seen['vulns'])} CVEs listed (unverified)")
    other = [h for h in seen.get("hostnames") or [] if h not in hosts][:4]
    if other:
        bits.append("also named " + ", ".join(other))
    return " [" + "; ".join(bits) + "]" if bits else ""


@toolkit.tool(
    "map_domain_hosts",
    "Resolve a domain's known subdomains (or a given list of its hostnames) through public DNS over HTTPS, "
    "group them by IP address, add Shodan InternetDB's previously observed open ports, tags and CVE counts per IP, "
    "and flag dangling CNAMEs that no longer resolve (possible subdomain takeover). "
    "Does not connect to the hosts or scan anything; the domain's nameservers see the lookups, from Cloudflare.",
    {"domain": ("string", "Domain the hosts belong to, such as example.com"),
     "hosts": ("string", "Optional hostnames under the domain, comma or space separated. "
                         "Omit to discover them first with the same sources as find_subdomains"),
     "exposure": ("boolean", "Optional, true by default. Look up each public IP in Shodan InternetDB")},
    required=["domain"], approval="safe",
    keywords=["resolve subdomains", "host map", "subdomain takeover", "dangling cname", "domain ips", "attack surface"],
    guide="Use map_domain_hosts when asked which subdomains are live, what IPs or hosting a domain uses, its "
    "attack surface, or about subdomain takeover. A dangling CNAME is a lead to verify, not a confirmed "
    "takeover; InternetDB data is past observation, not a current scan.",
)
async def map_domain_hosts(args, ctx):
    try:
        domain = _domain(args.get("domain"))
        rejected = []
        if str(args.get("hosts") or "").strip():
            names, rejected = _hosts_from(args.get("hosts"), domain)
            if not names:
                return f"None of the given hosts are under {domain}."
            coverage = f"{len(names)} given names"
        else:
            async with asyncio.timeout(SECONDS):
                found, report, _ = await collect_subdomains(domain)
            # Names more sources agree on go first, so the resolve cap keeps the likeliest hosts.
            names = [domain] + sorted((n for n in found if not n.startswith("*.") and n != domain),
                                      key=lambda n: (-len(found[n]), n))
            ok = sum(1 for _, c in report if not isinstance(c, str))
            coverage = f"{len(names)} names from {ok} of {len(report)} passive sources"
        total = len(names)
        names = names[:MAX_RESOLVE]
        # A random label tells real names apart from a wildcard record's answers.
        probe = f"nova-{uuid.uuid4().hex[:12]}.{domain}"
        names.append(probe)
        exposure = str(args.get("exposure", True)).lower() not in ("false", "0", "no")
    except (ValueError, web.WebError, httpx.HTTPError, OSError, TimeoutError) as exc:
        return _error(exc)

    gate = asyncio.Semaphore(12)
    async with httpx.AsyncClient(headers=web.HEADERS, timeout=httpx.Timeout(10, connect=8),
                                 follow_redirects=False) as client:
        async def resolve(name):
            async with gate:
                try:
                    return name, await _resolve(client, name)
                except (httpx.HTTPError, ValueError, OSError) as exc:
                    return name, exc
        try:
            async with asyncio.timeout(DNS_SECONDS):
                resolved = await asyncio.gather(*(resolve(n) for n in names))
        except TimeoutError:
            return f"DNS lookups for {domain} took longer than {DNS_SECONDS} seconds, so I stopped waiting."

        by_ip, groups, dead, dangling, failed = {}, {}, [], [], []
        for name, info in resolved:
            if name == probe:
                continue
            if isinstance(info, Exception) or info["status"] not in (0, 3):
                failed.append(name)
            elif info["addresses"]:
                for address in info["addresses"]:
                    by_ip.setdefault(address, []).append(name)
                groups.setdefault(tuple(sorted(info["addresses"])), []).append(name)
            elif info["cnames"]:
                target = info["cnames"][-1]
                service = _service(target)
                dangling.append(f"{name} -> {target}" + (f" ({service})" if service else "") +
                                (": target does not exist (NXDOMAIN)" if info["status"] == 3 else ": target has no address"))
            else:
                dead.append(name)
        wildcard = dict(resolved).get(probe)
        wildcard = tuple(sorted(wildcard["addresses"])) if isinstance(wildcard, dict) and wildcard["addresses"] else ()

        public = [a for a in by_ip if _is_global(a)]
        observed = {}
        if exposure and public:
            async def look(address):
                async with gate:
                    try:
                        return address, await _internetdb(client, address)
                    except (httpx.HTTPError, ValueError, OSError):
                        return address, "unavailable"
            try:
                async with asyncio.timeout(EXPOSURE_SECONDS):
                    observed = dict(await asyncio.gather(*(look(a) for a in public[:MAX_INTERNETDB])))
            except TimeoutError:
                observed = {}

    live = sum(len(hosts) for hosts in groups.values())
    lines = [web.UNTRUSTED,
             f"Host map for {domain}: {coverage}; checked {len(names) - 1}" +
             (f" (the {MAX_RESOLVE} seen by the most sources, of {total})" if total > len(names) - 1 else "") +
             f". {live} resolve now, {len(dead)} do not, {len(dangling)} dangling CNAMEs" +
             (f", {len(failed)} lookups failed" if failed else "") + ".",
             "DNS via Cloudflare DNS over HTTPS" + ("; exposure from Shodan InternetDB (past observations)" if exposure else "") +
             ". The target's hosts were not contacted; its nameservers see these lookups arrive from Cloudflare."]
    if wildcard:
        lines.append(f"Wildcard DNS: a random name under {domain} resolves to {', '.join(wildcard[:4])}, so names "
                     "pointing there may not really exist.")
    if rejected:
        lines.append(f"Ignored (not under {domain}): " + ", ".join(rejected[:10]))
    if dangling:
        lines += ["", "Dangling CNAMEs (possible subdomain takeover; confirm the service lets the name be claimed "
                      "before reporting it):"] + ["  " + d for d in dangling]
    if groups:
        lines += ["", f"Live hosts by address ({len(by_ip)} IPs in {len(groups)} group{'s' if len(groups) != 1 else ''}, largest first):"]
        for addresses, hosts in sorted(groups.items(), key=lambda kv: (-len(kv[1]), kv[0])):
            lines.append("  " + ", ".join(sorted(hosts)[:25]) + (f" and {len(hosts) - 25} more" if len(hosts) > 25 else "") +
                         (" [wildcard answer]" if wildcard and addresses == wildcard else ""))
            for address in addresses[:8]:
                if not _is_global(address):
                    note = " [private/reserved address published in public DNS]"
                elif address in observed:
                    note = _exposure_note(observed[address], hosts)
                else:
                    note = ""
                lines.append(f"    {address}{note}")
            if len(addresses) > 8:
                lines.append(f"    and {len(addresses) - 8} more addresses")
    if dead:
        lines += ["", f"Do not resolve now ({len(dead)}): " + ", ".join(dead[:60]) +
                  (f" and {len(dead) - 60} more" if len(dead) > 60 else "")]
    if failed:
        lines += ["", "DNS lookup failed (unknown, not dead): " + ", ".join(failed[:30])]
    if exposure and len(public) > MAX_INTERNETDB:
        lines += ["", f"InternetDB was checked for the first {MAX_INTERNETDB} of {len(public)} public IPs only."]
    return "\n".join(lines)


@toolkit.tool(
    "whois_lookup",
    "Look up a domain's public WHOIS-style registration record using RDAP: registrar, "
    "registration and expiry dates, status, nameservers and any published contacts. No API key needed.",
    {"domain": ("string", "Exact registered domain, such as example.com (not www.example.com)")},
    required=["domain"], approval="safe",
    keywords=["whois", "rdap", "registrar", "domain registration", "domain owner"],
    guide="Use whois_lookup for domain registration/WHOIS questions. Supply the registered domain, "
    "not a subdomain. RDAP is the modern registration service; contacts may be redacted and "
    "a missing record is not proof that a domain is available to buy.",
)
async def whois_lookup(args, ctx):
    try:
        domain = _domain(args.get("domain"))
        async with asyncio.timeout(SECONDS):
            record, final = await _json(f"https://rdap.org/domain/{quote(domain, safe='')}")
        if not isinstance(record, dict) or not record.get("ldhName"):
            raise web.WebError("The registration service did not return a domain record.")
        # Keep the registry's field names, dates, contacts and redaction notices.
        fields = ("ldhName", "unicodeName", "handle", "status", "events", "nameservers",
                  "entities", "secureDNS", "notices", "remarks", "redacted", "links")
        text = json.dumps({k: record[k] for k in fields if k in record}, ensure_ascii=False, indent=2)
        if len(text) > RECORD_CHARS:
            text = text[:RECORD_CHARS] + "\n[Record truncated; consult the source for the full record.]"
        return (f"{web.UNTRUSTED}\nRDAP registration record for {domain}\nSource: {final}\n"
                "Public contacts may be withheld or redacted. Missing data does not imply domain availability.\n" + text)
    except (ValueError, web.WebError, httpx.HTTPError, httpx.InvalidURL, OSError, TimeoutError) as exc:
        return _error(exc)


@toolkit.tool(
    "expand_url",
    "Expand a shortened URL by following HTTP redirects and return every hop and the final "
    "address. Only public HTTP(S) addresses; does not run JavaScript or download the page body.",
    {"url": ("string", "Full http:// or https:// link to expand")},
    required=["url"], approval="safe",
    keywords=["expand", "unshorten", "shortened", "redirect", "redirects", "short link"],
    guide="Prefer inspect_url_private or expand_url_remote when inspecting shortened links, especially when the user wants IP privacy. Use expand_url only when direct target contact is explicitly requested. It contacts the "
    "link, which may count as a visit. Report incomplete chains as incomplete; an expanded "
    "address is not a guarantee of safety. JavaScript and HTML refresh redirects are not followed.",
)
async def expand_url(args, ctx):
    chain = []
    try:
        url = str(args.get("url") or "").strip()
        seen = set()
        async with asyncio.timeout(SECONDS):
            async with web.public_client(headers=web.HEADERS, follow_redirects=False,
                                         timeout=httpx.Timeout(10, connect=8)) as client:
                for hop in range(MAX_HOPS + 1):
                    # Same public-address guard as Nova's page reader, at every hop.
                    await web._check_public(url)
                    canonical = str(httpx.URL(url).copy_with(fragment=None))
                    if canonical in seen:
                        raise web.WebError("Redirect loop detected; expansion is incomplete.")
                    seen.add(canonical)
                    async with client.stream("GET", canonical) as response:
                        chain.append(f"{response.status_code} {response.url}")
                        location = response.headers.get("location")
                        if response.status_code in REDIRECTS:
                            if not location:
                                raise web.WebError("Redirect has no Location header; expansion is incomplete.")
                            if hop == MAX_HOPS:
                                raise web.WebError(f"Stopped after {MAX_HOPS} redirects; expansion is incomplete.")
                            url = str(response.url.join(location))
                            continue
                        return (f"{web.UNTRUSTED}\nHTTP redirect chain:\n" + "\n".join(chain) +
                                f"\nFinal URL: {response.url}\nHTTP status: {response.status_code}. "
                                "Only HTTP redirects were followed; no JavaScript or HTML refresh. "
                                "The destination has not been assessed for safety.")
    except (ValueError, web.WebError, httpx.HTTPError, httpx.InvalidURL, OSError, TimeoutError) as exc:
        return f"{web.UNTRUSTED}\n" + ("Observed hops:\n" + "\n".join(chain) + "\n" if chain else "") + _error(exc)
