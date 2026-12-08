"""The App Monitor on the internet (https://<status_hostname>), read-only and public.

Her ordinary port trusts whatever reaches it, so it is never given to the tunnel.
Instead the server listens on a third loopback port (status_port) and the
Cloudflare Tunnel points status_hostname at that one. Everything arriving there is
answered here, before the app sees it: the dashboard page, its two files and a
cleaned copy of /api/dashboard. Anything else, websockets included, is a 404.
No route, tool or sign-in of hers can be reached through this port.

Which port a request came in on is a fact about the socket, not a header, so
nothing a visitor sends can make a request on another port look like this one.

The snapshot is rebuilt from an allowlist (clean): only what the tiles, the health
strips and the response-time chart draw goes out. Everything else stays on this PC:
local URLs and ports, process ids, error text, T3 Code thread ids, the repair
agent's summaries, and the payloads the page does not draw (what is on the Stream
Wall, the watchlist, news categories). A field added to the snapshot later is
private until it is named here. Free text from the apps themselves (a degraded
NewsMap's problems) is replaced by a fixed phrase, since it may quote paths.

Only public services are listed: the ones with a public site of their own
(PUBLIC below). Local-only apps (the walls, the game link, the thread tracker)
and the plumbing (sign-in gateway, party chat, VPN, vault, Orbi) are left out,
together with their health history. A service in config.json's "services" can
be added or removed with "public": true / false. Nova's token and call counts
and everything about automatic repair stay off this page; the signed-in
dashboards (her own ports) still show all of it.

config.json: status_hostname (blank: all of this is off), status_port (8779).
"""
import gzip
import hashlib
import json
import math
import re
import socket

from starlette.responses import FileResponse, Response

from . import dashboard

PAGES = {
    "/": ("dashboard.html", "text/html; charset=utf-8"),
    "/dashboard": ("dashboard.html", "text/html; charset=utf-8"),
    "/dashboard.css": ("dashboard.css", "text/css; charset=utf-8"),
    "/dashboard.js": ("dashboard.js", "text/javascript; charset=utf-8"),
    # TV browsers: big text and remote-control navigation, shared with Nova's pages.
    "/tv.js": ("tv.js", "text/javascript; charset=utf-8"),
    "/status/logo.svg": ("status/logo.svg", "image/svg+xml"),
    "/status/favicon-32.png": ("status/favicon-32.png", "image/png"),
    "/status/apple-touch-icon.png": ("status/apple-touch-icon.png", "image/png"),
    "/status/icon-192.png": ("status/icon-192.png", "image/png"),
    "/status/icon-512.png": ("status/icon-512.png", "image/png"),
    "/status/site.webmanifest": ("status/site.webmanifest", "application/manifest+json"),
    # Browsers and crawlers ask for these without being told to.
    "/favicon.ico": ("status/favicon-32.png", "image/png"),
    "/apple-touch-icon.png": ("status/apple-touch-icon.png", "image/png"),
}
API = "/api/dashboard"
# What may go out, field by field (see clean). Keep in step with web/dashboard.js.
TOP_KEYS = ("time", "interval", "bucket_seconds", "window_seconds")
APP_KEYS = ("id", "name", "status", "latency_ms")
METRIC_KEYS = ("events", "events_24h", "queued", "http")
# Services with a public https site of their own (news, nova, flights, anime, noo,
# music, manga, west, the homepage). Anything else is private unless config.json
# marks it "public": true.
PUBLIC = frozenset({"newsmap", "nova", "flights", "anime", "zenith", "music", "manga", "west", "homepage"})
STATUSES = ("up", "degraded", "down", "unknown")
# The checks' own wording (app/dashboard.py); anything else becomes PROBLEM.
DETAILS = ("Healthy", "Responding", "No response", "Port open", "Reports it is not ok", "Connected",
           "Not running", "Not set up (game_link)", "Running, not on a server", "Joining", "Idle, game closed")
PROBLEM = "Reports a problem"
HEADERS = {
    # "private" keeps Cloudflare from turning this into max-age=14400 for the browser
    # (it did, for .css and .js); CDN-Cache-Control keeps it out of the edge cache.
    "Cache-Control": "private, no-cache",
    "CDN-Cache-Control": "no-store",
    "Strict-Transport-Security": "max-age=31536000",
    "X-Robots-Tag": "noindex, nofollow",
    # The page uses only its own files and one fetch to its own origin.
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; "
                               "connect-src 'self'; img-src 'self' data:; manifest-src 'self'; base-uri 'none'; "
                               "form-action 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
}


def page():
    """The dashboard page, its files linked by content version. Cloudflare keeps
    .css and .js for hours whatever this server says, so a phone that saw the page
    before an edit would pair the new page with the old styles; a new address per
    version leaves nothing stale to pair with."""
    web = dashboard.ROOT / "web"
    html = (web / "dashboard.html").read_text(encoding="utf-8")
    for path, (name, _) in PAGES.items():
        if name == "dashboard.html" or path.lstrip("/") != name:
            continue
        version = hashlib.sha256((web / name).read_bytes()).hexdigest()[:10]
        for attr in ("href", "src"):
            html = html.replace(f'{attr}="{name}"', f'{attr}="{name}?v={version}"')
    return html


def _value(v, length=40):
    """A number, a boolean, None or a short string; anything else is dropped (None)."""
    if isinstance(v, bool) or v is None:
        return v
    if isinstance(v, (int, float)):
        return v if math.isfinite(v) else None
    if isinstance(v, str):
        return v[:length]
    return None


def _pick(source, keys, length=40):
    source = source if isinstance(source, dict) else {}
    return {k: _value(source[k], length) for k in keys if k in source}


def _detail(text):
    text = str(text or "")
    return text if text in DETAILS or re.fullmatch(r"HTTP \d{3}|Reconnecting \(\d{1,3} min\)", text) else PROBLEM if text else None


def _series(series, public=PUBLIC):
    """Each public service's 5-minute buckets: rows of numbers, nothing else."""
    out = {}
    for ident, rows in (series.items() if isinstance(series, dict) else ()):
        if isinstance(ident, str) and ident in public and isinstance(rows, list):
            out[ident] = [[_value(x) if isinstance(x, (int, float)) else None for x in row[:6]]
                          for row in rows if isinstance(row, list)]
    return out


def clean(snapshot, public=PUBLIC):
    """What the public page draws, rebuilt from an allowlist; the original is left alone."""
    out = _pick(snapshot, TOP_KEYS)
    apps = []
    for app in snapshot.get("apps") or []:
        if not isinstance(app, dict):
            continue
        ident = str(app.get("id") or "")
        if ident not in public:
            continue
        row = _pick(app, APP_KEYS)
        if row.get("status") not in STATUSES:
            row["status"] = "unknown"
        row["detail"] = _detail(app.get("detail"))
        row["metrics"] = _pick(app.get("metrics"), METRIC_KEYS)
        apps.append(row)
    out["apps"] = apps
    out["series"] = _series(snapshot.get("series"), public)
    return out


def public_ids(cfg):
    """PUBLIC, adjusted by "public": true / false on entries of config.json's services."""
    ids = set(PUBLIC)
    services = cfg.get("services")
    for entry in services if isinstance(services, list) else []:
        if isinstance(entry, dict) and isinstance(entry.get("public"), bool):
            (ids.add if entry["public"] else ids.discard)(str(entry.get("id") or ""))
    return frozenset(ids)


class StatusPort:
    def __init__(self, cfg, snapshot=None):
        self.hostname = str(cfg.get("status_hostname") or "").strip().lower().strip(".")
        try:
            self.port = int(cfg.get("status_port") or 8779)
        except (TypeError, ValueError):
            self.port = 8779
        self.snapshot = snapshot or dashboard.snapshot
        self.public = public_ids(cfg)
        self.listening = False   # set once the port is really open (see server.main)

    @property
    def enabled(self):
        return bool(self.hostname) and self.port > 0

    @property
    def origin(self):
        return f"https://{self.hostname}"

    def remote(self, scope):
        """Whether a request or socket came in on the status port."""
        server = scope.get("server")
        return self.enabled and bool(server) and server[1] == self.port

    def bind(self):
        """The listening socket for uvicorn, or None when the port cannot be had."""
        if not self.enabled:
            return None
        door = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            door.bind(("127.0.0.1", self.port))
        except OSError as e:
            door.close()
            print(f"[status] port {self.port} could not be opened ({e}); the status page is off.")
            return None
        door.set_inheritable(True)
        self.listening = True
        print(f"App Monitor on the internet: {self.origin} (port {self.port}, read-only, public)")
        return door

    def wrap(self, app):
        """The app as served: requests on the status port never reach it."""
        async def asgi(scope, receive, send):
            if scope["type"] in ("http", "websocket") and self.remote(scope):
                return await self.answer(scope, receive, send)
            return await app(scope, receive, send)
        return asgi

    async def answer(self, scope, receive, send):
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        host = dict(scope.get("headers") or []).get(b"host", b"").decode("latin-1").lower()
        path = scope.get("path") or "/"
        if host != self.hostname:
            response = Response("Unknown host", status_code=421, headers=HEADERS)
        elif scope.get("method") not in ("GET", "HEAD"):
            response = Response("Read-only", status_code=405, headers={**HEADERS, "Allow": "GET, HEAD"})
        elif path in PAGES and PAGES[path][0] == "dashboard.html":
            response = Response(page(), media_type=PAGES[path][1], headers=HEADERS)
        elif path in PAGES:
            name, kind = PAGES[path]
            response = FileResponse(dashboard.ROOT / "web" / name, media_type=kind, headers=HEADERS)
            # A browser that already has this very file is told so instead of being sent it again
            # ("no-cache" makes it ask on every load). The tag is worked out as FileResponse does.
            asked = dict(scope.get("headers") or []).get(b"if-none-match", b"").decode("latin-1")
            try:
                about = (dashboard.ROOT / "web" / name).stat() if asked else None
            except OSError:
                about = None
            if about is not None:
                tag = '"' + hashlib.md5(f"{about.st_mtime}-{about.st_size}".encode(), usedforsecurity=False).hexdigest() + '"'
                if tag in [part.strip().removeprefix("W/") for part in asked.split(",")]:
                    response = Response(status_code=304, headers={**HEADERS, "ETag": tag})
        elif path == API:
            try:
                body = json.dumps(clean(await self.snapshot(), self.public), separators=(",", ":")).encode("utf-8")
                extra = {"Cache-Control": "no-store", "Vary": "Accept-Encoding"}
                # Every open page asks for this every 5 s, and it is a day of 5-minute rows per
                # service: 88 KB as it is, 20 KB packed (2 ms of work), measured 2026-12-07.
                accepts = dict(scope.get("headers") or []).get(b"accept-encoding", b"").decode("latin-1").lower()
                if "gzip" in [part.split(";")[0].strip() for part in accepts.split(",")] and len(body) > 1024:
                    body = gzip.compress(body, 5)
                    extra["Content-Encoding"] = "gzip"
                response = Response(body, media_type="application/json", headers={**HEADERS, **extra})
            except Exception:
                response = Response('{"error":"unavailable"}', status_code=503,
                                    media_type="application/json", headers=HEADERS)
        else:
            response = Response("Not found", status_code=404, headers=HEADERS)
        await response(scope, receive, send)
