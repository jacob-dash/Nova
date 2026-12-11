"""Publish local sites on subdomains of your own domain through Cloudflare Tunnel.

One remote-managed tunnel ("sphere") runs on this PC as cloudflared. Each
published subdomain is two things in Cloudflare: an ingress rule on that tunnel
(hostname -> local service) and a proxied CNAME to <tunnel id>.cfargotunnel.com.
Visitors reach Cloudflare over HTTPS; the PC opens no port and its IP stays hidden.

config.json: cloudflare_key_file (a file holding the API token; her file tools
never read it), cloudflare_account_id, cloudflare_zone_id, cloudflare_tunnel_id,
cloudflare_domain. Each may instead come from the same name in upper case in the
environment (the token from CLOUDFLARE_API_TOKEN). The token never reaches the model.

The zone tools (list_zone_settings, set_zone_setting, list_dns_records) need only the
token and cloudflare_zone_id. The token is read when a tool runs, never stored, and
needs these permissions: Zone > Zone Settings > Edit and Zone > Zone > Read for the
settings, Zone > DNS > Edit and Account > Cloudflare Tunnel > Edit for publishing.
"""
import asyncio
import ipaddress
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from app import toolkit

API = "https://api.cloudflare.com/client/v4"
SECONDS = 20
LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
LOCAL_NAMES = {"localhost"}
# Local ports that trust whoever reaches them. Publishing one would hand the
# internet her tools, a debugger or the browser; refused even when asked.
NEVER_PUBLISH = {
    8777: "it is Nova's own unguarded port (her page through the tunnel is 8778, which signs people in)",
    9222: "it is a browser's remote-debugging port",
    9229: "it is Node's debugger",
    # Ports on this PC that take whoever reaches them from this PC as the owner, or have no sign-in at
    # all. Their sites go out through the sphere-auth gateway (8700), which signs people in first.
    3000: "NewsMap takes this PC as its admin; its site is published through the gateway",
    3001: "NewsMap's own port takes this PC as its admin",
    5432: "it is PostgreSQL",
    6432: "it is PostgreSQL's pooler",
    8765: "it is the vault engine",
    8875: "the thread tracker has no sign-in",
    8890: "the metrics service has no sign-in",
    20128: "it is the model gateway, which holds the provider keys",
}


def _loopback(host):
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False
CATCH_ALL = {"service": "http_status:404"}
SETTINGS = ("cloudflare_account_id", "cloudflare_zone_id", "cloudflare_tunnel_id", "cloudflare_domain")


class SetupError(Exception):
    pass


def _settings(ctx, need=SETTINGS):
    cfg = ctx.cfg or {}
    found = {k: str(os.environ.get(k.upper()) or cfg.get(k) or "").strip() for k in SETTINGS}
    token = os.environ.get("CLOUDFLARE_API_TOKEN", "").strip()
    key_file = cfg.get("cloudflare_key_file")
    if not token and key_file:
        path = Path(os.path.expandvars(os.path.expanduser(str(key_file))))
        if path.is_file():
            token = path.read_text(encoding="utf-8-sig").strip()
    missing = [k for k in need if not found[k]] + ([] if token else ["cloudflare_key_file (API token)"])
    if missing:
        raise SetupError("Cloudflare is not set up: missing " + ", ".join(missing) + " in config.json.")
    found["domain"] = found["cloudflare_domain"].lower().strip(".")
    found["target"] = f"{found['cloudflare_tunnel_id']}.cfargotunnel.com"
    return found, token


def _hostname(value, domain):
    """'app', 'app.example.com' -> 'app.example.com'. One label under the domain only:
    Cloudflare's free certificate covers *.domain, not deeper names."""
    name = str(value or "").strip().lower().rstrip(".")
    if name.endswith("." + domain):
        name = name[: -len(domain) - 1]
    if not LABEL.fullmatch(name):
        raise ValueError(f"'{value}' is not a valid single subdomain label (letters, digits, hyphens), "
                         f"for example 'app' for app.{domain}.")
    return f"{name}.{domain}"


def _service(value):
    """Only something on this PC or the home network may be published."""
    raw = str(value or "").strip()
    if re.fullmatch(r"\d{1,5}", raw):
        raw = f"http://localhost:{raw}"
    parts = urlsplit(raw)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError(f"'{value}' should be a local web address such as http://localhost:3000, or just a port number.")
    host = parts.hostname.lower()
    if host not in LOCAL_NAMES:
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            raise ValueError(f"'{host}' is not on this PC or the home network; use localhost or a private IP.") from None
        if not (ip.is_loopback or ip.is_private) or ip.is_unspecified:
            raise ValueError(f"'{host}' is not on this PC or the home network; use localhost or a private IP.")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise ValueError("Give the service as scheme://host:port only, without a path.")
    try:
        port = parts.port
    except ValueError:
        raise ValueError(f"'{value}' has an invalid port.") from None
    if port in NEVER_PUBLISH and (host in LOCAL_NAMES or _loopback(host)):
        raise ValueError(f"Port {port} on this PC is never put on the internet: {NEVER_PUBLISH[port]}.")
    return f"{parts.scheme}://{host if ':' not in host else '[' + host + ']'}" + (f":{port}" if port else "")


class Cloudflare:
    def __init__(self, s, token):
        self.s = s
        self.http = httpx.AsyncClient(base_url=API, timeout=SECONDS,
                                      headers={"Authorization": f"Bearer {token}"})

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        await self.http.aclose()

    async def call(self, method, path, **kw):
        r = await self.http.request(method, path, **kw)
        try:
            body = r.json()
        except ValueError:
            raise RuntimeError(f"Cloudflare answered {r.status_code} without JSON") from None
        if not body.get("success"):
            errors = "; ".join(f"{e.get('code')}: {e.get('message')}" for e in body.get("errors") or []) or str(r.status_code)
            raise RuntimeError(f"Cloudflare refused {method} {path.split('?')[0]}: {errors}")
        return body.get("result")

    @property
    def config_path(self):
        return f"/accounts/{self.s['cloudflare_account_id']}/cfd_tunnel/{self.s['cloudflare_tunnel_id']}/configurations"

    async def ingress(self):
        result = await self.call("GET", self.config_path) or {}
        self.config = dict(result.get("config") or {})
        rules = list(self.config.get("ingress") or [])
        return [r for r in rules if r.get("hostname")]

    async def save_ingress(self, rules):
        """PUT replaces the tunnel's whole config, so everything besides the rules
        (warp-routing, originRequest defaults) is sent back as it was read."""
        if not hasattr(self, "config"):
            await self.ingress()
        await self.call("PUT", self.config_path, json={"config": {**self.config, "ingress": [*rules, CATCH_ALL]}})

    async def records(self, hostname):
        return await self.call("GET", f"/zones/{self.s['cloudflare_zone_id']}/dns_records",
                               params={"name": hostname}) or []

    async def tunnel_status(self):
        t = await self.call("GET", f"/accounts/{self.s['cloudflare_account_id']}/cfd_tunnel/{self.s['cloudflare_tunnel_id']}")
        return t.get("status", "unknown"), len(t.get("connections") or [])


async def _check(hostname):
    """Fetch the new address a few times while DNS and the tunnel catch up."""
    last = "no answer"
    async with httpx.AsyncClient(timeout=10, follow_redirects=False) as http:
        for attempt in range(5):
            try:
                r = await http.get(f"https://{hostname}/")
                last = str(r.status_code)
                if r.status_code < 500:
                    return f"https://{hostname} answers with HTTP {r.status_code}."
            except httpx.HTTPError as e:
                last = type(e).__name__
            await asyncio.sleep(4 + attempt * 2)
    hint = (" HTTP 502 means the tunnel works but nothing answered at the local address; start the site there."
            if last == "502" else
            " HTTP 530/1033 means cloudflared is not connected on the PC." if last == "530" else "")
    return f"https://{hostname} did not answer normally yet (last: {last}).{hint}"


def _publish_risk(args, ctx):
    return "this makes a service on the PC reachable by anyone on the internet"


def _remove_risk(args, ctx):
    name = " ".join(str(args.get("name") or "").split())[:80]
    return f"take {name or 'a site'} off the internet (its tunnel rule and DNS record are deleted)"


@toolkit.tool(
    "publish_subdomain",
    "Publish a website running on this PC (or the home network) on a public HTTPS subdomain of the user's "
    "own domain, through the Cloudflare Tunnel. No port is opened and the home IP stays hidden. "
    "If the subdomain already points at the tunnel, its target is changed.",
    {
        "name": ("string", "Subdomain label, such as 'blog' for blog.<domain>"),
        "service": ("string", "Local address to serve, such as http://localhost:3000, or just a port number"),
    },
    required=["name", "service"], approval="always", risk=_publish_risk,
    keywords=["publish", "subdomain", "cloudflare", "tunnel", "host it", "put it online", "go live"],
    guide="Use publish_subdomain when the user wants a local site reachable on the internet under their domain. "
    "Say which local port it exposes and remind them that anyone can open it, so the site needs its own login "
    "if it is private. Use list_subdomains to see what is published, remove_subdomain to take one down. "
    "Never claim it is live unless the result says it answers.",
)
async def publish_subdomain(args, ctx):
    try:
        s, token = _settings(ctx)
        hostname, service = _hostname(args.get("name"), s["domain"]), _service(args.get("service"))
        async with Cloudflare(s, token) as cf:
            for rec in await cf.records(hostname):
                if not (rec.get("type") == "CNAME" and rec.get("content", "").lower() == s["target"]):
                    return (f"{hostname} already has a {rec.get('type')} record pointing at {rec.get('content')}, "
                            "not at the tunnel. Left untouched; pick another name or ask the user to remove it.")
            exists = bool(await cf.records(hostname))
            rules = await cf.ingress()
            before = next((r.get("service") for r in rules if r.get("hostname") == hostname), None)
            rules = [r for r in rules if r.get("hostname") != hostname] + [{"hostname": hostname, "service": service}]
            await cf.save_ingress(rules)
            if not exists:
                await cf.call("POST", f"/zones/{s['cloudflare_zone_id']}/dns_records", json={
                    "type": "CNAME", "name": hostname, "content": s["target"], "proxied": True,
                    "comment": "Nova: Cloudflare Tunnel"})
            status, links = await cf.tunnel_status()
        what = (f"Changed {hostname} from {before} to {service}." if before and before != service
                else f"{hostname} already pointed at {service}." if before
                else f"Published {hostname} -> {service}.")
        tunnel = "" if status == "healthy" else f" Warning: the tunnel is {status} ({links} connections); cloudflared may not be running."
        return f"{what}{tunnel} {await _check(hostname)}"
    except (SetupError, ValueError, RuntimeError, httpx.HTTPError, OSError) as e:
        return f"Could not publish: {e}"


@toolkit.tool(
    "remove_subdomain",
    "Take a subdomain published through the Cloudflare Tunnel offline: removes its tunnel rule and its DNS "
    "record. Only touches records that point at the tunnel.",
    {"name": ("string", "Subdomain label or full hostname, such as 'blog'")},
    required=["name"], approval="ask", risk=_remove_risk,
    keywords=["unpublish", "take down", "remove subdomain"],
)
async def remove_subdomain(args, ctx):
    try:
        s, token = _settings(ctx)
        hostname = _hostname(args.get("name"), s["domain"])
        own = {str((ctx.cfg or {}).get(k) or "").strip().lower().strip(".") for k in ("web_hostname", "status_hostname")}
        if hostname in own - {""}:
            # Her own pages: taking them down is done by hand in config.json,
            # never by a tool call that something she read could have prompted.
            return (f"Not removed: {hostname} is Nova's own page. To take it offline, the user "
                    "clears it in config.json and removes it in Cloudflare.")
        async with Cloudflare(s, token) as cf:
            rules = await cf.ingress()
            kept = [r for r in rules if r.get("hostname") != hostname]
            removed_rule = len(kept) != len(rules)
            if removed_rule:
                await cf.save_ingress(kept)
            removed_dns, skipped = 0, []
            for rec in await cf.records(hostname):
                if rec.get("type") == "CNAME" and rec.get("content", "").lower() == s["target"]:
                    await cf.call("DELETE", f"/zones/{s['cloudflare_zone_id']}/dns_records/{rec['id']}")
                    removed_dns += 1
                else:
                    skipped.append(f"{rec.get('type')} -> {rec.get('content')}")
        if not removed_rule and not removed_dns:
            return f"{hostname} was not published through the tunnel; nothing changed." + (
                f" Other records exist and were left alone: {', '.join(skipped)}." if skipped else "")
        return (f"Took {hostname} offline (tunnel rule {'removed' if removed_rule else 'was already gone'}, "
                f"{removed_dns} DNS record removed)." + (f" Left other records alone: {', '.join(skipped)}." if skipped else ""))
    except (SetupError, ValueError, RuntimeError, httpx.HTTPError, OSError) as e:
        return f"Could not remove: {e}"


@toolkit.tool(
    "list_subdomains",
    "List the subdomains published through the Cloudflare Tunnel, the local service each serves, "
    "and whether the tunnel is connected.",
    approval="safe",
    keywords=["subdomains", "published sites"],
)
async def list_subdomains(args, ctx):
    try:
        s, token = _settings(ctx)
        async with Cloudflare(s, token) as cf:
            rules = await cf.ingress()
            status, links = await cf.tunnel_status()
        head = f"Tunnel: {status} ({links} connections). Domain: {s['domain']}."
        if not rules:
            return head + " Nothing is published."
        return head + "\n" + "\n".join(f"https://{r['hostname']} -> {r.get('service')}" for r in rules)
    except (SetupError, RuntimeError, httpx.HTTPError, OSError) as e:
        return f"Could not list: {e}"


# ---- Zone settings: HTTPS enforcement and friends ----

ZONE_ONLY = ("cloudflare_zone_id",)
ON_OFF = ("on", "off")
ZONE_SETTINGS = {   # what she may change, and to what
    "always_use_https": ON_OFF,
    "automatic_https_rewrites": ON_OFF,
    "opportunistic_encryption": ON_OFF,
    "tls_1_3": ON_OFF,
    "min_tls_version": ("1.0", "1.1", "1.2", "1.3"),
    "ssl": ("off", "flexible", "full", "strict"),
    "hsts": ON_OFF,   # lives inside Cloudflare's security_header setting
}
WORDS = {"true": "on", "yes": "on", "enable": "on", "enabled": "on",
         "false": "off", "no": "off", "disable": "off", "disabled": "off"}
HSTS_DEFAULT_DAYS, HSTS_MAX_DAYS = 30, 365
PERMISSION_CODES = ("9103", "9106", "9109", "10000")
PERMISSIONS = {
    "settings": "Zone > Zone Settings > Edit (Read is enough for listing) and Zone > Zone > Read",
    "dns": "Zone > DNS > Read (Edit for publishing) and Zone > Zone > Read",
}


def _wanted(args):
    """The setting and value asked for, checked against what is allowed."""
    setting = str(args.get("setting") or "").strip().lower().replace("-", "_").replace(" ", "_")
    if setting in ("strict_transport_security", "security_header"):
        setting = "hsts"
    if setting not in ZONE_SETTINGS:
        raise ValueError(f"'{args.get('setting')}' is not a setting I can change. Choose from: "
                         + ", ".join(ZONE_SETTINGS) + ".")
    value = str(args.get("value") or "").strip().lower()
    value = WORDS.get(value, value)
    if setting == "min_tls_version":
        value = value.removeprefix("tls").strip()
    if value not in ZONE_SETTINGS[setting]:
        raise ValueError(f"{setting} takes one of: {', '.join(ZONE_SETTINGS[setting])}.")
    return setting, value


def _setting_risk(args, ctx):
    try:
        setting, value = _wanted(args)
    except ValueError:
        return None   # the tool refuses it anyway
    if setting == "hsts" and value == "on":
        return ("HSTS makes browsers refuse plain HTTP for the domain for the whole max-age, "
                "and it cannot be recalled from a browser that has already seen it")
    if setting == "ssl":
        return "changing the SSL mode can break every site on the domain, or weaken encryption to the origin"
    if (setting, value) in (("always_use_https", "off"), ("min_tls_version", "1.0"), ("min_tls_version", "1.1")):
        return "this weakens HTTPS for every site on the domain"
    if (setting, value) == ("min_tls_version", "1.3"):
        return "visitors whose software only speaks TLS 1.2 would be locked out"
    return None


def _hsts(value):
    return (value or {}).get("strict_transport_security") or {}


def _show(setting, value):
    if setting != "hsts":
        return str(value)
    h = _hsts(value)
    if not h.get("enabled"):
        return "off"
    return (f"on (max-age {int(h.get('max_age') or 0) // 86400} days, "
            f"subdomains {'included' if h.get('include_subdomains') else 'not included'}, "
            f"preload {'on' if h.get('preload') else 'off'})")


def _explain(error, kind):
    """Say which permission the token lacks when Cloudflare's refusal is about access."""
    text = str(error)
    if isinstance(error, RuntimeError) and any(f" {code}:" in text for code in PERMISSION_CODES):
        return (f"{text}. The API token lacks a permission for this; it needs {PERMISSIONS[kind]} "
                "on the zone. Add it under My Profile > API Tokens in the Cloudflare dashboard.")
    return text


@toolkit.tool(
    "list_zone_settings",
    "Show the Cloudflare HTTPS settings of the user's domain: Always Use HTTPS, minimum TLS version, "
    "Automatic HTTPS Rewrites, SSL mode, TLS 1.3, opportunistic encryption and HSTS. Read-only.",
    approval="safe",
    keywords=["always use https", "zone settings", "hsts", "tls version", "enforce https"],
)
async def list_zone_settings(args, ctx):
    try:
        s, token = _settings(ctx, ZONE_ONLY)
        async with Cloudflare(s, token) as cf:
            found = {i.get("id"): i.get("value")
                     for i in await cf.call("GET", f"/zones/{s['cloudflare_zone_id']}/settings") or []}
        lines = []
        for setting in ZONE_SETTINGS:
            key = "security_header" if setting == "hsts" else setting
            lines.append(f"{setting}: {_show(setting, found[key]) if key in found else 'not reported'}")
        return f"Cloudflare settings for {s['cloudflare_domain'] or 'the zone'}:\n" + "\n".join(lines)
    except (SetupError, RuntimeError, httpx.HTTPError, OSError) as e:
        return f"Could not list the settings: {_explain(e, 'settings')}"


@toolkit.tool(
    "set_zone_setting",
    "Change one Cloudflare HTTPS setting for the user's whole domain (every subdomain on it): "
    "always_use_https, automatic_https_rewrites, opportunistic_encryption, tls_1_3 (on/off), "
    "min_tls_version (1.0, 1.1, 1.2, 1.3), ssl (off, flexible, full, strict) or hsts (on/off). "
    "Reports the value before and after.",
    {
        "setting": ("string", "One of: " + ", ".join(ZONE_SETTINGS)),
        "value": ("string", "The new value, such as on, off or 1.2"),
        "max_age_days": ("integer", f"Optional, hsts only. How long browsers remember it; {HSTS_DEFAULT_DAYS} "
                                    f"by default, {HSTS_MAX_DAYS} at most"),
        "include_subdomains": ("boolean", "Optional, hsts only. Also cover every subdomain; off by default"),
    },
    required=["setting", "value"], approval="ask", risk=_setting_risk,
    guide="Use set_zone_setting to enforce HTTPS on the user's domain (always_use_https on, min_tls_version 1.2) "
    "and list_zone_settings to see the current values first. Settings apply to the whole domain. Turn hsts on "
    "only when the user has asked for HSTS by name, and tell them it cannot be undone quickly. "
    "list_dns_records shows the domain's DNS records.",
)
async def set_zone_setting(args, ctx):
    try:
        setting, value = _wanted(args)
        s, token = _settings(ctx, ZONE_ONLY)
        key = "security_header" if setting == "hsts" else setting
        path = f"/zones/{s['cloudflare_zone_id']}/settings/{key}"
        async with Cloudflare(s, token) as cf:
            before = (await cf.call("GET", path) or {}).get("value")
            new = value
            if setting == "hsts":
                days = int(args.get("max_age_days") or HSTS_DEFAULT_DAYS)
                if value == "on" and not 1 <= days <= HSTS_MAX_DAYS:
                    raise ValueError(f"max_age_days should be between 1 and {HSTS_MAX_DAYS}.")
                # Preload is never set here: getting off the browsers' preload list takes months.
                new = {"strict_transport_security": {
                    **_hsts(before), "enabled": value == "on", "preload": False,
                    "max_age": days * 86400 if value == "on" else 0,
                    "include_subdomains": value == "on" and bool(args.get("include_subdomains"))}}
            elif before == value:
                return f"{setting} was already {value}; nothing changed."
            after = (await cf.call("PATCH", path, json={"value": new}) or {}).get("value")
        return f"{setting}: {_show(setting, before)} -> {_show(setting, after)}."
    except (SetupError, ValueError, RuntimeError, httpx.HTTPError, OSError) as e:
        return f"Could not change the setting: {_explain(e, 'settings')}"


@toolkit.tool(
    "list_dns_records",
    "List the DNS records of the user's domain at Cloudflare: type, name, where it points and whether it is "
    "proxied. Read-only. Optionally only one hostname.",
    {"name": ("string", "Optional. A subdomain label or full hostname to look up, such as 'news'")},
    approval="safe",
    keywords=["dns records"],
)
async def list_dns_records(args, ctx):
    try:
        s, token = _settings(ctx, ZONE_ONLY)
        params = {"per_page": 100}
        name = str(args.get("name") or "").strip().lower().rstrip(".")
        if name:
            domain = s["domain"]
            params["name"] = name if not domain or name == domain or name.endswith("." + domain) else f"{name}.{domain}"
        async with Cloudflare(s, token) as cf:
            records = await cf.call("GET", f"/zones/{s['cloudflare_zone_id']}/dns_records", params=params) or []
        if not records:
            return "No DNS records" + (f" for {params['name']}." if name else " in the zone.")
        lines = [f"{r.get('type')} {r.get('name')} -> {r.get('content')}"
                 f"{' (proxied)' if r.get('proxied') else ''}" for r in records]
        more = " (first 100 shown)" if len(records) == 100 else ""
        return f"{len(records)} DNS records{more}:\n" + "\n".join(lines)
    except (SetupError, RuntimeError, httpx.HTTPError, OSError) as e:
        return f"Could not list the records: {_explain(e, 'dns')}"
