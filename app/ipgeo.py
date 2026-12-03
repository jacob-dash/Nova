"""!ipgeolocation ADDRESS: where on the network one public IP address is.

The answer is plain text for the Discord DM and for her page, with no model
call. It is the same lookup the ip_information tool makes
(plugins/network_info.py calls fetch() below): ipwho.is, read through
app/web.py. An address that is not public (private, loopback, link-local and
so on) is recognised here and never sent anywhere.

What comes back is where the network says the address is, which is not where a
person is: every answer says so."""
import asyncio
import ipaddress
import json
import re
import unicodedata

import httpx

from . import web

SERVICE = "https://ipwho.is/"
SECONDS = 25          # for the whole lookup, redirects included
LIMIT = 1900          # a Discord message holds 2000 characters
FIELD = 100           # of any one value the service sends
USAGE = "Use `!ipgeolocation ADDRESS` with one literal IPv4 or IPv6 address, like `!ipgeolocation 8.8.8.8`."
CAVEAT = ("Approximate network location, not a person's location or identity. "
          "VPNs and proxies can change it.")
LITERAL = re.compile(r"[0-9A-Fa-f:.]{2,45}")
SHARED = ipaddress.ip_network("100.64.0.0/10")


def public_address(value):
    """The address written, when it is a literal public one. Otherwise
    ValueError with the line to answer with. Nothing here uses the network."""
    value = str(value).strip()
    if not LITERAL.fullmatch(value):   # also no zone (fe80::1%eth0), no brackets, no port
        raise ValueError("That is not a literal IPv4 or IPv6 address. " + USAGE)
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        raise ValueError("That is not a literal IPv4 or IPv6 address. " + USAGE) from None
    address = getattr(address, "ipv4_mapped", None) or address
    if address.is_loopback:
        kind = "a loopback address (the machine itself)"
    elif address.is_unspecified:
        kind = "the unspecified address"
    elif address.is_link_local:
        kind = "a link-local address (one network segment only)"
    elif address.is_multicast:
        kind = "a multicast address (a group, not one machine)"
    elif address.version == 4 and address in SHARED:
        kind = "a carrier-grade NAT address (shared inside a provider's network)"
    elif address.is_reserved:
        kind = "a reserved address"
    elif address.is_private:
        kind = "a private address (a local network, or a range set aside from the internet)"
    elif not address.is_global:
        kind = "not a public internet address"
    else:
        return address
    raise ValueError(f"{address} is {kind}, so it has no geolocation. Nothing was looked up or sent anywhere.")


async def fetch(value=""):
    """(final URL, ipwho.is's record) for one address already known to be
    public, or for this connection when value is empty. ValueError when the
    service answers but has nothing; web and timeout errors pass through."""
    async with asyncio.timeout(SECONDS):
        status, _, body, final = await web._get(SERVICE + value, "application/json")
    if status >= 400:
        raise ValueError(f"Lookup service returned HTTP {status}.")
    data = json.loads(body)
    if not isinstance(data, dict) or data.get("success") is not True:
        raise ValueError("The IP service could not locate this address.")
    return final, data


def clean(value):
    """One value from the service as a short piece of plain text: no control
    characters, no emoji or other pictographs, one line."""
    if value is None or isinstance(value, (dict, list, bool)):
        return ""
    text = "".join(" " if ch.isspace() else ch for ch in str(value)
                   if ch.isspace() or not (unicodedata.category(ch)[0] == "C"
                                           or unicodedata.category(ch) in ("So", "Sk")
                                           or "︀" <= ch <= "️"))
    text = " ".join(text.split())
    return text if len(text) <= FIELD else text[:FIELD - 3].rstrip() + "..."


def degrees(value):
    return f"{value:.4f}" if isinstance(value, (int, float)) and not isinstance(value, bool) else ""


def render(address, data):
    """The answer for one located address, as lines of plain text."""
    part = lambda key: data.get(key) if isinstance(data.get(key), dict) else {}   # noqa: E731
    network, zone = part("connection"), part("timezone")
    country, code = clean(data.get("country")), clean(data.get("country_code"))
    latitude, longitude = degrees(data.get("latitude")), degrees(data.get("longitude"))
    asn = clean(network.get("asn")).upper().removeprefix("AS")
    where, utc = clean(zone.get("id")), clean(zone.get("utc"))
    rows = [
        ("Country", f"{country} ({code})" if country and code else country or code),
        ("Region", clean(data.get("region"))),
        ("City", clean(data.get("city"))),
        ("Latitude, longitude", f"{latitude}, {longitude}" if latitude and longitude else ""),
        ("Postal code", clean(data.get("postal"))),
        ("ISP", clean(network.get("isp"))),
        ("Organization", clean(network.get("org"))),
        ("ASN", f"AS{asn}" if asn else ""),
        ("Timezone", f"{where} (UTC {utc})" if where and utc else where or (f"UTC {utc}" if utc else "")),
    ]
    lines = [f"IP geolocation for {address} (IPv{address.version})"]
    lines += [f"{label}: {value or 'unknown'}" for label, value in rows]
    lines += [CAVEAT, "Source: ipwho.is"]
    return "\n".join(lines)[:LIMIT]


async def report(args):
    """What !ipgeolocation answers, given the words written after it. Always
    one piece of plain text under 2000 characters, whatever goes wrong."""
    if len(args) != 1:
        return USAGE
    try:
        address = public_address(args[0])
    except ValueError as e:
        return str(e)
    try:
        _, data = await fetch(str(address))
    except TimeoutError:
        return f"The IP lookup for {address} timed out after {SECONDS} seconds. Try again in a moment."
    except (ValueError, web.WebError, httpx.HTTPError, OSError) as e:
        why = clean(e).rstrip(".") or type(e).__name__
        return f"The IP lookup for {address} failed: {why}. Try again in a moment."
    return render(address, data)
