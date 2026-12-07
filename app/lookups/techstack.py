"""!techstack DOMAIN|URL: fingerprint one public website with a single normal
visit to its home page, the way any browser would: the TLS certificate, the
HTTP security headers, server and CDN hints, cookie names and flags (never
values), technology hints from the page, robots.txt and the sitemap count.
Only public addresses are reached (app/web.py), every redirect is checked
again, and at most 1 MB of the page is read."""
import asyncio
import html
import ipaddress
import re
import socket
import ssl
import time
from urllib.parse import urlsplit

import httpx

from .. import web
from ..osint import _domain
from .common import LookupError_, clean, failure, lines_text, one_word

USAGE = "Use `!techstack DOMAIN|URL` with one public website, like `!techstack example.com`."
PAGE_BYTES = 1_000_000
SMALL_BYTES = 300_000
MAX_REDIRECTS = 5
TLS_SECONDS = 8
SECONDS = 45
SECURITY = ("Strict-Transport-Security", "Content-Security-Policy", "X-Frame-Options",
            "X-Content-Type-Options", "Referrer-Policy", "Permissions-Policy")
CDN = (("cf-ray", "Cloudflare"), ("x-amz-cf-id", "Amazon CloudFront"), ("x-vercel-id", "Vercel"),
       ("x-nf-request-id", "Netlify"), ("x-akamai-transformed", "Akamai"), ("akamai-grn", "Akamai"),
       ("x-azure-ref", "Azure Front Door"), ("x-goog-generation", "Google Cloud Storage"),
       ("fly-request-id", "Fly.io"), ("x-github-request-id", "GitHub"), ("x-fastly-request-id", "Fastly"))
# (name, where: 'h' headers or 'b' body, pattern; group 1 is a version or id when there is one)
TECH = (
    ("WordPress", "b", r"/wp-(?:content|includes)/"),
    ("Drupal", "b", r"Drupal\.settings|/sites/default/files/|data-drupal-"),
    ("Drupal", "h", r"x-drupal-cache|x-generator: drupal"),
    ("Joomla", "b", r"/media/jui/|/components/com_|Joomla!"),
    ("Shopify", "b", r"cdn\.shopify\.com|Shopify\.theme"),
    ("Wix", "b", r"static\.wixstatic\.com|wix-warmup-data"),
    ("Squarespace", "b", r"static1\.squarespace\.com|Static\.SQUARESPACE_CONTEXT"),
    ("Ghost", "b", r"ghost-(?:portal|sdk)|content=\"Ghost"),
    ("Next.js", "b", r"__NEXT_DATA__|/_next/static/"),
    ("Next.js", "h", r"x-powered-by: next\.js"),
    ("Nuxt", "b", r"__NUXT__|/_nuxt/"),
    ("Gatsby", "b", r"___gatsby"),
    ("React", "b", r"data-reactroot|react-dom(?:\.production)?(?:\.min)?\.js"),
    ("Vue", "b", r"data-v-[0-9a-f]{8}|vue(?:\.runtime)?(?:\.global)?(?:\.prod)?(?:\.min)?\.js"),
    ("Angular", "b", r"ng-version=\"([\d.]+)\""),
    ("Svelte", "b", r"class=\"[^\"]*svelte-[a-z0-9]{5,}"),
    ("jQuery", "b", r"jquery[.-]?(\d+\.\d+(?:\.\d+)?)?(?:\.min)?\.js"),
    ("Bootstrap", "b", r"bootstrap(?:\.bundle)?(?:\.min)?\.(?:css|js)"),
    ("Tailwind CSS", "b", r"tailwindcss|tailwind\.min\.css"),
    ("Google Analytics", "b", r"gtag/js\?id=(G-[A-Z0-9]{4,12}|UA-\d+-\d+)"),
    ("Google Analytics", "b", r"google-analytics\.com/(?:analytics|ga)\.js"),
    ("Google Tag Manager", "b", r"(GTM-[A-Z0-9]{4,9})"),
    ("Cloudflare", "b", r"/cdn-cgi/"),
    ("Cloudflare Turnstile", "b", r"challenges\.cloudflare\.com/turnstile"),
    ("Google reCAPTCHA", "b", r"google\.com/recaptcha|recaptcha/api\.js"),
    ("hCaptcha", "b", r"hcaptcha\.com/1/api\.js"),
    ("PHP", "h", r"x-powered-by: php/?([\d.]*)|set-cookie: phpsessid"),
    ("ASP.NET", "h", r"x-aspnet-version|x-powered-by: asp\.net|set-cookie: asp\.net_sessionid"),
    ("Express", "h", r"x-powered-by: express"),
    ("HubSpot", "b", r"js\.hs-scripts\.com|js\.hsforms\.net"),
    ("Font Awesome", "b", r"font-?awesome"),
    ("Google Fonts", "b", r"fonts\.googleapis\.com"),
)
GENERATOR = re.compile(r"<meta[^>]+name=[\"']generator[\"'][^>]*content=[\"']([^\"']{1,80})", re.I)
GENERATOR2 = re.compile(r"<meta[^>]+content=[\"']([^\"']{1,80})[\"'][^>]*name=[\"']generator", re.I)
TITLE = re.compile(r"<title[^>]*>([^<]{1,200})", re.I)


def normalize(text):
    """https://host/ for what was written; LookupError_ when it is not a
    public-looking website."""
    value = one_word(text, USAGE).strip()
    if "://" not in value:
        value = "https://" + value
    try:
        parts = urlsplit(value)
        host = (parts.hostname or "").rstrip(".").lower()
        _ = parts.port     # a port that is not a number raises here
    except ValueError:
        raise LookupError_("That is not a valid domain or URL. " + USAGE) from None
    if parts.scheme.lower() not in ("http", "https") or not host:
        raise LookupError_("That is not a domain or an http(s) URL. " + USAGE)
    if parts.username or parts.password:
        raise LookupError_("Leave any login out of the address. " + USAGE)
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        ip = None
    if ip is not None:
        if web._public_ip(ip) is None:
            raise LookupError_(f"{ip} is not a public address, so nothing was visited.")
        return f"https://{'[' + str(ip) + ']' if ip.version == 6 else ip}/", str(ip)
    try:
        host = _domain(host)
    except (ValueError, UnicodeError):
        raise LookupError_("That is not a valid domain name. " + USAGE) from None
    return f"https://{host}/", host


async def fetch(url, limit=PAGE_BYTES):
    """{'status', 'headers', 'cookies', 'body', 'url', 'hops'} for one GET,
    following up to MAX_REDIRECTS redirects, each checked again."""
    cookies = []
    async with web.public_client(headers=web.HEADERS, follow_redirects=False,
                                 timeout=httpx.Timeout(12, connect=8)) as client:
        for hop in range(MAX_REDIRECTS + 1):
            await web._check_public(url)
            async with client.stream("GET", url) as r:
                cookies += r.headers.get_list("set-cookie")
                if r.status_code in (301, 302, 303, 307, 308) and r.headers.get("location"):
                    url = str(r.url.join(r.headers["location"]))
                    continue
                kind = r.headers.get("content-type", "").lower()
                body = b""
                if not kind or kind.startswith(web.TEXT_TYPES):
                    body = await web.read_limited(r, limit)
                return {"status": r.status_code, "headers": r.headers, "cookies": cookies,
                        "body": body.decode(r.charset_encoding or "utf-8", "replace"),
                        "url": str(r.url), "hops": hop}
    raise LookupError_("The site redirected too many times.")


async def certificate(host):
    """What the TLS handshake with host:443 shows, connecting to an address
    checked to be public."""
    loop = asyncio.get_running_loop()
    async with asyncio.timeout(TLS_SECONDS):
        try:
            found = await loop.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        except OSError:
            raise LookupError_(f"could not resolve {host}") from None
        ips = []
        for info in found:
            ip = web._public_ip(ipaddress.ip_address(info[4][0].split("%")[0]))
            if ip is None:
                raise LookupError_(f"{host} resolves to a non-public address")
            ips.append(str(ip))
        context = ssl.create_default_context()
        server_name = None if _is_ip(host) else host
        if server_name is None:
            context.check_hostname = False
        reader, writer = await asyncio.open_connection(ips[0], 443, ssl=context, server_hostname=server_name)
    try:
        sslobj = writer.get_extra_info("ssl_object")
        return {"cert": writer.get_extra_info("peercert") or {}, "version": sslobj.version() if sslobj else "",
                "cipher": (writer.get_extra_info("cipher") or ("",))[0]}
    finally:
        writer.close()
        try:
            await asyncio.wait_for(writer.wait_closed(), 2)
        except Exception:
            pass


def _is_ip(host):
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def _name(parts, field):
    for rdn in parts or ():
        for k, v in rdn:
            if k == field:
                return v
    return ""


def cert_lines(info):
    cert = info["cert"]
    lines = ["TLS certificate:"]
    subject = _name(cert.get("subject"), "commonName")
    issuer = " / ".join(x for x in (_name(cert.get("issuer"), "organizationName"),
                                    _name(cert.get("issuer"), "commonName")) if x)
    lines.append(f"  Subject: {clean(subject) or '(none)'}; issuer: {clean(issuer) or 'unknown'}")
    if cert.get("notAfter"):
        try:
            left = int((ssl.cert_time_to_seconds(cert["notAfter"]) - time.time()) // 86400)
            when = f"{clean(cert.get('notBefore'))} to {clean(cert['notAfter'])}"
            lines.append(f"  Valid {when} ({left} days left)" if left >= 0 else f"  Valid {when} (EXPIRED)")
        except ValueError:
            pass
    names = [v for k, v in cert.get("subjectAltName") or () if k == "DNS"]
    if names:
        shown = ", ".join(clean(n, 60) for n in names[:5])
        lines.append(f"  Names ({len(names)}): {shown}{', ...' if len(names) > 5 else ''}")
    lines.append(f"  {clean(info['version']) or 'TLS'} with {clean(info['cipher'], 60) or 'unknown cipher'}")
    return lines


def header_lines(headers):
    present = [h for h in SECURITY if h.lower() in headers]
    missing = [h for h in SECURITY if h.lower() not in headers]
    lines = [f"Security headers present: {', '.join(present) or 'none'}",
             f"Security headers missing: {', '.join(missing) or 'none'}"]
    for name in ("Server", "X-Powered-By", "Via"):
        if headers.get(name):
            lines.append(f"{name}: {clean(headers.get(name), 100)}")
    cdns = [label for h, label in CDN if h in headers]
    served = headers.get("x-served-by", "").lower()
    if "cache-" in served or "fastly" in served:
        cdns.append("Fastly")
    if "cloudflare" in headers.get("server", "").lower():
        cdns.append("Cloudflare")
    if "akamai" in " ".join(f"{k} {v}" for k, v in headers.items()).lower():
        cdns.append("Akamai")
    if cdns:
        lines.append("CDN / hosting hints: " + ", ".join(dict.fromkeys(cdns)))
    return lines


def cookie_lines(raw):
    out = []
    for line in raw[:12]:
        name, _, rest = line.partition("=")
        attrs = [a.strip().lower() for a in rest.split(";")[1:]]
        flags = [f for f in ("Secure", "HttpOnly") if f.lower() in attrs]
        same = next((a.split("=", 1)[1] for a in attrs if a.startswith("samesite=")), "")
        if same:
            flags.append(f"SameSite={same.capitalize()}")
        out.append(f"{clean(name.strip(), 40)} ({', '.join(flags) or 'no flags'})")
    if not out:
        return []
    more = f" and {len(raw) - 12} more" if len(raw) > 12 else ""
    return [f"Cookies set ({len(raw)}): " + "; ".join(out) + more]


def technologies(headers, body):
    head_text = "\n".join(f"{k}: {v}" for k, v in headers.multi_items()).lower()
    found = {}
    for name, where, pattern in TECH:
        m = re.search(pattern, head_text if where == "h" else body, re.I)
        if not m:
            continue
        extra = next((g for g in m.groups() if g), "") if m.groups() else ""
        if name not in found or (extra and extra not in found[name]):
            found[name] = (found.get(name) or []) + ([extra] if extra else [])
    shown = []
    for name, extras in found.items():
        extras = list(dict.fromkeys(clean(e, 20) for e in extras))[:3]
        shown.append(f"{name} {' '.join(extras)}".strip())
    generator = GENERATOR.search(body) or GENERATOR2.search(body)
    if generator:
        shown.append(f"generator: {clean(generator.group(1), 80)}")
    return shown


async def robots(origin):
    page = await fetch(origin + "robots.txt", SMALL_BYTES)
    if page["status"] != 200 or "<html" in page["body"][:500].lower():
        return None
    disallow, sitemaps = [], []
    for line in page["body"].splitlines():
        field, _, value = line.partition(":")
        field, value = field.strip().lower(), value.split("#")[0].strip()
        if field == "disallow" and value and value not in disallow:
            disallow.append(value)
        elif field == "sitemap" and value:
            sitemaps.append(value)
    return disallow, sitemaps


async def sitemap(origin):
    page = await fetch(origin + "sitemap.xml", PAGE_BYTES)
    if page["status"] != 200 or "<loc" not in page["body"].lower():
        return None
    count = len(re.findall(r"<loc[\s>]", page["body"], re.I))
    return count, "<sitemapindex" in page["body"][:2000].lower()


async def optional(job):
    try:
        return await job
    except Exception:
        return None


async def inspect(url, host):
    page_job = asyncio.create_task(fetch(url))
    cert_job = asyncio.create_task(certificate(host))
    try:
        page = await page_job
    except BaseException:
        cert_job.cancel()
        raise
    final = urlsplit(page["url"])
    origin = f"{final.scheme}://{final.netloc}/"
    found_robots, found_sitemap = await asyncio.gather(optional(robots(origin)), optional(sitemap(origin)))
    try:
        cert = await cert_job
    except Exception as e:
        cert = e
    return page, cert, found_robots, found_sitemap


def render(host, page, cert, found_robots, found_sitemap):
    title = TITLE.search(page["body"])
    title_text = clean(html.unescape(title.group(1)), 100) if title else ""
    lines = [f"Site fingerprint of {host}",
             f"Final URL: {clean(page['url'], 200)} (HTTP {page['status']}, "
             f"{page['hops']} redirect{'s' if page['hops'] != 1 else ''})"]
    if title_text:
        lines.append(f"Title: {title_text}")
    if isinstance(cert, BaseException):
        why = str(cert) if isinstance(cert, LookupError_) else (
            "timed out" if isinstance(cert, TimeoutError) else clean(cert, 120) or type(cert).__name__)
        lines.append(f"TLS certificate: could not be read ({clean(why, 140)})")
    else:
        lines += cert_lines(cert)
    lines += header_lines(page["headers"])
    lines += cookie_lines(page["cookies"])
    tech = technologies(page["headers"], page["body"])
    lines.append("Technology hints: " + (", ".join(tech) if tech else "none recognised"))
    if found_robots is None:
        lines.append("robots.txt: none found")
    else:
        disallow, sitemaps = found_robots
        shown = ", ".join(clean(d, 60) for d in disallow[:15])
        more = f" and {len(disallow) - 15} more" if len(disallow) > 15 else ""
        lines.append(f"robots.txt Disallow ({len(disallow)}): {shown or 'none'}{more}")
        if sitemaps:
            lines.append("robots.txt Sitemap: " + ", ".join(clean(s, 100) for s in sitemaps[:3])
                         + (f" and {len(sitemaps) - 3} more" if len(sitemaps) > 3 else ""))
    if found_sitemap is None:
        lines.append("sitemap.xml: none found")
    else:
        count, index = found_sitemap
        lines.append(f"sitemap.xml: {count} {'sitemaps (an index)' if index else 'URLs'}")
    lines.append("Source: one normal visit to the site (home page, robots.txt, sitemap.xml) and its TLS handshake. "
                 "Hints come from patterns and can be wrong.")
    text = lines_text(lines)
    if text.endswith("(cut short)"):
        text = lines_text(lines[:-1], 1900 - len(lines[-1]) - 1) + "\n" + lines[-1]
    return text


async def report(text, ctx=None):
    try:
        url, host = normalize(text)
        async with asyncio.timeout(SECONDS):
            await web._check_public(url)
            page, cert, found_robots, found_sitemap = await inspect(url, host)
        return render(host, page, cert, found_robots, found_sitemap)
    except web.WebError as e:
        return clean(str(e), 300)
    except Exception as e:
        return failure("The site fingerprint", e)
