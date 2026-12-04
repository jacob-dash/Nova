"""!mstenant DOMAIN: is the domain a Microsoft 365 / Entra ID tenant. Reads
two public sign-in discovery endpoints Microsoft answers for anyone: the
OpenID configuration (tenant ID, region, cloud) and getuserrealm (managed or
federated sign-in, and the federation host). Nobody signs in; the made-up
login name 'nobody@DOMAIN' is only used to ask which sign-in page applies."""
import asyncio
import json
import re
from urllib.parse import quote, urlsplit

import httpx

from .. import web
from ..osint import _domain
from .common import AGENT, LookupError_, clean, failure, lines_text, one_word, rows

OPENID = "https://login.microsoftonline.com/{}/v2.0/.well-known/openid-configuration"
REALM = "https://login.microsoftonline.com/getuserrealm.srf"
USAGE = "Use `!mstenant DOMAIN` with one domain name, like `!mstenant contoso.com`."
GUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)
SECONDS = 25
MAX_BYTES = 200_000


def normalize(text):
    value = one_word(text, USAGE).lower()
    value = re.sub(r"^[a-z]+://", "", value).split("/")[0]
    value = value.rsplit("@", 1)[-1]          # an email address: its domain
    try:
        return _domain(value)
    except (ValueError, UnicodeError):
        raise LookupError_("That is not a domain name. " + USAGE) from None


async def fetch(url, params=None):
    """(status, JSON or None) from one Microsoft endpoint; error answers are
    read too, since a 400 says 'no such tenant'."""
    async with asyncio.timeout(SECONDS):
        await web._check_public(url)
        async with web.public_client(timeout=httpx.Timeout(15, connect=8), follow_redirects=False) as client:
            async with client.stream("GET", url, params=params,
                                     headers={"User-Agent": AGENT, "Accept": "application/json"}) as r:
                if r.status_code == 429:
                    raise LookupError_("Microsoft is rate limiting lookups right now; try again later.")
                body = await web.read_limited(r, MAX_BYTES)
                status = r.status_code
    try:
        data = json.loads(body.decode("utf-8", "replace"))
    except ValueError:
        data = None
    return status, data if isinstance(data, dict) else None


async def tenant(domain):
    """{'id', 'region', 'subregion', 'cloud'} or None when not a tenant."""
    status, data = await fetch(OPENID.format(quote(domain)))
    data = data or {}
    if status == 200 and data.get("issuer"):
        found = GUID.search(str(data.get("issuer"))) or GUID.search(str(data.get("token_endpoint", "")))
        return {"id": found.group(0).lower() if found else "",
                "region": data.get("tenant_region_scope"),
                "subregion": data.get("tenant_region_sub_scope"),
                "cloud": data.get("cloud_instance_name")}
    text = f"{data.get('error_description', '')} {data.get('error_codes', '')}"
    if status in (400, 404) and ("90002" in text or "AADSTS90002" in text or data.get("error") == "invalid_tenant"):
        return None
    raise LookupError_(f"Microsoft's tenant discovery answered HTTP {status}.")


async def realm(domain):
    status, data = await fetch(REALM, {"login": f"nobody@{domain}", "json": "1"})
    if status != 200 or not data:
        raise LookupError_(f"getuserrealm answered HTTP {status}.")
    return data


def host_of(url):
    try:
        return (urlsplit(str(url or "")).hostname or "").lower()
    except ValueError:
        return ""


def render(domain, found, info, realm_error=None):
    info = info or {}
    kind = str(info.get("NameSpaceType") or "")
    if found:
        head = f"{domain} is a Microsoft 365 / Entra ID tenant."
    elif kind in ("Managed", "Federated"):
        head = f"{domain} is known to Microsoft sign-in ({kind}) but tenant discovery found no tenant for it."
    else:
        head = f"{domain} is not a Microsoft 365 / Entra ID tenant (Microsoft does not know this domain)."
    lines = [head]
    if found:
        region = " / ".join(clean(v) for v in (found.get("region"), found.get("subregion")) if v)
        lines += rows([("Tenant ID", found.get("id")), ("Region", region), ("Cloud", found.get("cloud"))])
    if realm_error:
        lines.append(f"Sign-in type: not checked ({clean(realm_error, 120)})")
    elif kind:
        meaning = {"Managed": "Managed (passwords checked by Microsoft Entra ID)",
                   "Federated": "Federated (sign-in handed to another identity provider)",
                   "Unknown": "Unknown (no Microsoft sign-in for this domain)"}.get(kind, kind)
        lines += rows([("Sign-in type", meaning), ("Organization name", info.get("FederationBrandName")),
                       ("Federation sign-in host", host_of(info.get("AuthURL")))])
    lines.append("Source: Microsoft login.microsoftonline.com OpenID discovery and getuserrealm (public, no sign-in).")
    return lines_text(lines)


async def report(text, ctx=None):
    try:
        domain = normalize(text)
        found, info = await asyncio.gather(tenant(domain), realm(domain), return_exceptions=True)
        if isinstance(found, BaseException):
            raise found
        realm_error = None
        if isinstance(info, BaseException):
            realm_error = str(info) if isinstance(info, LookupError_) else (type(info).__name__ if not str(info) else str(info))
            info = None
        return render(domain, found, info, realm_error)
    except Exception as e:
        return failure("The Microsoft tenant lookup", e)
