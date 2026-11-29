"""Bounded downloads from public HTTP(S) sites, without ambient proxies or cookies."""
import asyncio
import ipaddress
import socket
from urllib.parse import urlsplit

import httpx

from . import web

REDIRECTS = {301, 302, 303, 307, 308}


def public_url(value):
    raw = str(value or "").strip().removeprefix("<").removesuffix(">")
    if len(raw) > 2048 or any(c.isspace() or ord(c) < 32 or c in '\\<>"' for c in raw):
        raise ValueError("Give one HTTP(S) URL of up to 2048 characters.")
    try:
        url = httpx.URL(raw)
        authority = urlsplit(raw).netloc
    except (ValueError, httpx.InvalidURL):
        raise ValueError("Give a valid public HTTP(S) URL.") from None
    host = url.host.rstrip(".").lower()
    if (url.scheme not in ("http", "https") or "." not in host and ":" not in host
            or url.userinfo or "@" in authority or "%" in host
            or host.endswith((".localhost", ".local", ".internal", ".home.arpa"))):
        raise ValueError("Give a public HTTP(S) URL without credentials.")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        _public_ip(ip)
    return url.copy_with(fragment=None)


def source_link(value):
    """Keep only well-formed HTTP(S) citations in provider results."""
    try:
        return str(public_url(value))
    except ValueError:
        return ""


def _public_ip(ip):
    address = getattr(ip, "ipv4_mapped", None) or ip
    if not address.is_global or address.is_multicast or address.is_reserved or getattr(address, "is_site_local", False):
        raise ValueError("The destination must resolve exclusively to public addresses.")
    return address


async def addresses(url):
    try:
        resolved = await asyncio.get_running_loop().getaddrinfo(
            url.raw_host.decode("ascii"), url.port or (443 if url.scheme == "https" else 80),
            type=socket.SOCK_STREAM)
    except OSError:
        raise ValueError("The destination could not be resolved.") from None
    ips = [_public_ip(ipaddress.ip_address(item[4][0])) for item in resolved]
    if not ips:
        raise ValueError("The destination could not be resolved.")
    # Try IPv4 first on hosts that advertise IPv6 without working IPv6 routing.
    return sorted(set(ips), key=lambda ip: (ip.version, int(ip)))[:8]


async def read_body(response, limit):
    declared = response.headers.get("content-length", "")
    if declared.isascii() and declared.isdecimal() and int(declared) > limit:
        raise ValueError("Response exceeded the download size limit.")
    body = bytearray()
    async for chunk in response.aiter_bytes(chunk_size=65536):
        if len(body) + len(chunk) > limit:
            raise ValueError("Response exceeded the download size limit.")
        body.extend(chunk)
    return bytes(body)


async def _fetch_hop(url, limit, accept_type):
    ips = await addresses(url)
    headers = {**web.HEADERS, "Host": url.netloc.decode("ascii"), "Accept-Encoding": "identity"}
    # Dial the checked address while retaining the hostname for HTTP routing
    # and TLS certificate verification. The DNS check and connection cannot diverge.
    async with httpx.AsyncClient(trust_env=False, follow_redirects=False,
                                 timeout=httpx.Timeout(8, connect=3), headers=headers) as client:
        for ip in ips:
            endpoint = url.copy_with(host=str(ip))
            try:
                async with client.stream("GET", endpoint, extensions={"sni_hostname": url.raw_host.decode("ascii")}) as response:
                    if response.status_code in REDIRECTS:
                        location = response.headers.get("location")
                        if not location:
                            raise ValueError("The page returned a redirect without a destination.")
                        try:
                            return url.join(location), None
                        except httpx.InvalidURL:
                            raise ValueError("The page returned an invalid redirect destination.") from None
                    if response.status_code != 200:
                        raise ValueError(f"The page returned HTTP {response.status_code}.")
                    kind = response.headers.get("content-type", "").split(";")[0].strip().lower()
                    if not accept_type(kind):
                        raise ValueError("The source returned an unsupported content type.")
                    body = await read_body(response, limit)
                    return None, (str(url), kind, body, response.charset_encoding)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                continue
    raise ValueError("The public destination could not be reached.")


async def fetch(value, limit, accept_type, *, allow_redirect=None):
    url = public_url(value)
    async with asyncio.timeout(web.TOTAL_SECONDS):
        for _ in range(web.MAX_REDIRECTS + 1):
            redirect, result = await _fetch_hop(url, limit, accept_type)
            if redirect is None:
                return result
            url = public_url(redirect)
            if allow_redirect is not None and not allow_redirect(url):
                raise ValueError("The redirect does not point to the requested archive capture.")
    raise ValueError("The address redirected too many times.")
