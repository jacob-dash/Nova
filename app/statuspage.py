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

Only public services are listed: the ones a visitor can reach (PUBLIC below),
shown under the name and icon of their own site and gathered into GROUPS, so one
row says "Media: Manga down" instead of four rows of near-identical lines.
Local-only apps (the walls, the game link, the thread tracker) and private
plumbing (VPN, vault) are left out, together with their health history. A
service in config.json's "services" can be added or removed with "public":
true / false; one in no group gets a row of its own. Nova's token and call
counts and everything about automatic repair stay off this page; the signed-in
dashboards (her own ports) still show all of it.

The Resources panel (CPU and memory per group over 24 h) comes from the sphere-metrics
sampler on this PC (Infrastructure/sphere-metrics, metrics_url): its 5-minute rows are
summed per group here, so only group totals and the whole PC's CPU and memory go out.
No process names, ids or private services (vpn, vault, tunnel, bridge, ...).

config.json: status_hostname (blank: all of this is off), status_port (8779),
metrics_url (http://127.0.0.1:8890).
"""
import asyncio
import gzip
import hashlib
import json
import math
import re
import socket
import time
import urllib.request

from starlette.responses import FileResponse, Response

from . import dashboard

# The public page is its own (web/status/); Nova's signed-in dashboard keeps dashboard.*.
PAGE = "status/index.html"
PAGES = {
    "/": (PAGE, "text/html; charset=utf-8"),
    "/dashboard": (PAGE, "text/html; charset=utf-8"),
    "/status/status.css": ("status/status.css", "text/css; charset=utf-8"),
    "/status/status.js": ("status/status.js", "text/javascript; charset=utf-8"),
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
# Each site's own icon, copied from its project (web/status/icons/<id>.svg|png).
ICON_TYPES = {".svg": "image/svg+xml", ".png": "image/png"}
for _icon in sorted((dashboard.ROOT / "web" / "status" / "icons").glob("*")):
    if _icon.suffix in ICON_TYPES and re.fullmatch(r"[a-z][a-z0-9_-]*", _icon.stem):
        PAGES[f"/status/icons/{_icon.name}"] = (f"status/icons/{_icon.name}", ICON_TYPES[_icon.suffix])
ICONS = {path.rsplit("/", 1)[1].rsplit(".", 1)[0]: path.lstrip("/") for path in PAGES if path.startswith("/status/icons/")}
API = "/api/dashboard"
LOCAL_API = "/status/api"   # what the page asks for; API stays for pages loaded before it
RESOURCES = "/status/api/resources"
RESOURCES_TTL = 60          # the sampler writes a 1-minute row; asking more often gains nothing
# What may go out, field by field (see clean). Keep in step with web/dashboard.js.
TOP_KEYS = ("time", "interval", "bucket_seconds", "window_seconds")
APP_KEYS = ("id", "status", "latency_ms")
METRIC_KEYS = ("events", "events_24h", "queued", "http")
# Services a visitor reaches: the sites with a public https address of their own, plus
# what they stand on (the sign-in gateway in front of all of them, the party chat relay
# the game clients use). Anything else is private unless config.json marks it "public": true.
PUBLIC = frozenset({"newsmap", "nova", "flights", "anime", "zenith", "music", "manga", "west", "homepage",
                    "auth", "orbi", "partychat"})
# What the page calls them: the site's own name, not the registry's.
NAMES = {"homepage": "Homepage", "auth": "Sign-in", "newsmap": "NewsMap", "nova": "Nova", "flights": "Flights",
         "west": "West", "anime": "Anime", "manga": "Manga", "music": "Music", "zenith": "Noosphere",
         "orbi": "Orbi", "partychat": "Party chat"}
# One row each; a group is as well as its worst member. (id, name, members in order)
GROUPS = (
    ("home", "spherein.space", ("homepage", "auth")),
    ("newsmap", "NewsMap", ("newsmap",)),
    ("nova", "Nova", ("nova",)),
    ("flights", "Flights", ("flights",)),
    ("media", "Media", ("west", "anime", "manga", "music")),
    ("games", "Games", ("zenith", "orbi", "partychat")),
)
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
# On her own (loopback) ports the page may be framed by local pages such as the Stream Wall.
LOCAL_HEADERS = {**HEADERS, "Content-Security-Policy": HEADERS["Content-Security-Policy"].replace(
    "frame-ancestors 'none'", "frame-ancestors http://127.0.0.1:* http://localhost:*")}


def page():
    """The dashboard page, its files linked by content version. Cloudflare keeps
    .css and .js for hours whatever this server says, so a phone that saw the page
    before an edit would pair the new page with the old styles; a new address per
    version leaves nothing stale to pair with."""
    web = dashboard.ROOT / "web"
    html = (web / PAGE).read_text(encoding="utf-8")
    for path, (name, _) in PAGES.items():
        if name == PAGE or path.lstrip("/") != name:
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


def groups(ids):
    """GROUPS cut down to the services listed, then one group per service in none: [{id, name, members}]."""
    out, placed = [], set()
    for ident, name, members in GROUPS:
        here = [m for m in members if m in ids]
        placed.update(here)
        if here:
            out.append({"id": ident, "name": name, "members": here})
    out += [{"id": m, "name": None, "members": [m]} for m in ids if m not in placed]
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
        row["name"] = NAMES.get(ident) or _value(str(app.get("name") or ident))
        if ident in ICONS:
            row["icon"] = ICONS[ident]
        if row.get("status") not in STATUSES:
            row["status"] = "unknown"
        row["detail"] = _detail(app.get("detail"))
        row["metrics"] = _pick(app.get("metrics"), METRIC_KEYS)
        apps.append(row)
    out["apps"] = apps
    out["groups"] = [dict(g, name=g["name"] or next(a["name"] for a in apps if a["id"] == g["id"]))
                     for g in groups([a["id"] for a in apps])]
    out["series"] = _series(snapshot.get("series"), public)
    return out


def _numbers(row, n):
    return isinstance(row, list) and len(row) >= n and all(
        isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in row[:n])


def clean_resources(data, public=PUBLIC):
    """The sampler's /api/history cut down to what the Resources panel draws: per public group,
    [time, CPU % of the PC, private MB] summed over its members; the whole PC as [time, CPU %, used MB]."""
    data = data if isinstance(data, dict) else {}
    series = data.get("series") if isinstance(data.get("series"), dict) else {}
    out = []
    for g in groups(sorted(i for i in public if i in series)):
        bins = {}
        for member in g["members"]:
            for row in series.get(member) or []:
                if _numbers(row, 4):
                    b = bins.setdefault(int(row[0]), [0.0, 0.0])
                    b[0] += row[1]
                    b[1] += row[3]
        out.append({"id": g["id"], "name": g["name"] or NAMES.get(g["id"], g["id"]),
                    "rows": [[t, round(c, 3), round(m, 1)] for t, (c, m) in sorted(bins.items())]})
    pc = [row for row in series.get("_pc") or [] if _numbers(row, 5)]
    return {"time": _value(data.get("time")), "step": _value(data.get("step")), "window_seconds": 86400,
            "groups": out, "pc": {"rows": [[int(r[0]), round(r[1], 2), round(r[3])] for r in pc],
                                  "total_mb": round(pc[-1][4]) if pc else None}}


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
        self._body = None        # [sample time, JSON text, its gzip or None], see answer()
        self.metrics_url = str(cfg.get("metrics_url") or "http://127.0.0.1:8890").rstrip("/")
        self._resources = None   # [monotonic time, JSON bytes or None, gzip or None]
        self._resources_lock = asyncio.Lock()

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
            if scope["type"] == "http" and self.local(scope.get("path") or ""):
                return await self.answer(scope, receive, send, local=True)
            return await app(scope, receive, send)
        return asgi

    @staticmethod
    def local(path):
        """The same public page on her other ports, at /status (for the Stream Wall's tile, which
        frames it; the status port itself refuses to be framed)."""
        return path in ("/status", LOCAL_API, RESOURCES) or (path.startswith("/status/") and path in PAGES)

    def _fetch_resources(self):
        with urllib.request.urlopen(f"{self.metrics_url}/api/history?since=24h&step=5m", timeout=4) as r:
            return json.loads(r.read())

    async def resources(self):
        """(JSON bytes, gzip bytes or None), or (None, None) when the sampler cannot be reached.
        One fetch per RESOURCES_TTL however many pages are open; a failure is also kept for that long."""
        async with self._resources_lock:
            kept = self._resources
            if kept is None or time.monotonic() - kept[0] >= RESOURCES_TTL:
                try:
                    data = await asyncio.to_thread(self._fetch_resources)
                    raw = json.dumps(clean_resources(data, self.public), separators=(",", ":")).encode("utf-8")
                    kept = [time.monotonic(), raw, gzip.compress(raw, 5) if len(raw) > 1024 else None]
                except Exception:
                    kept = [time.monotonic(), None, None]
                self._resources = kept
            return kept[1], kept[2]

    async def answer(self, scope, receive, send, local=False):
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
            return
        host = dict(scope.get("headers") or []).get(b"host", b"").decode("latin-1").lower()
        path = scope.get("path") or "/"
        if local and path == "/status":
            path = "/"
        headers = LOCAL_HEADERS if local else HEADERS
        if not local and host != self.hostname:
            response = Response("Unknown host", status_code=421, headers=headers)
        elif scope.get("method") not in ("GET", "HEAD"):
            response = Response("Read-only", status_code=405, headers={**headers, "Allow": "GET, HEAD"})
        elif path in PAGES and PAGES[path][0] == PAGE:
            response = Response(page(), media_type=PAGES[path][1], headers=headers)
        elif path in PAGES:
            name, kind = PAGES[path]
            response = FileResponse(dashboard.ROOT / "web" / name, media_type=kind, headers=headers)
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
                    response = Response(status_code=304, headers={**headers, "ETag": tag})
        elif path == RESOURCES:
            body, packed = await self.resources()
            if body is None:
                response = Response('{"error":"unavailable"}', status_code=503, media_type="application/json", headers=headers)
            else:
                extra = {"Cache-Control": "no-store", "Vary": "Accept-Encoding"}
                accepts = dict(scope.get("headers") or []).get(b"accept-encoding", b"").decode("latin-1").lower()
                if packed is not None and "gzip" in [part.split(";")[0].strip() for part in accepts.split(",")]:
                    body = packed
                    extra["Content-Encoding"] = "gzip"
                response = Response(body, media_type="application/json", headers={**headers, **extra})
        elif path in (API, LOCAL_API):
            try:
                snap = await self.snapshot()
                extra = {"Cache-Control": "no-store", "Vary": "Accept-Encoding"}
                # Every open page asks for this every 5 s, and it is a day of 5-minute rows per
                # service: 88 KB as it is, 20 KB packed (2 ms of work), measured 2026-12-07. The
                # monitor takes a new sample only every 15 s, so the text (and its packed form) is
                # kept per sample and reused by every ask until the next one.
                stamp = snap.get("time")
                kept = self._body if stamp is not None and self._body and self._body[0] == stamp else None
                if kept is None:
                    raw = json.dumps(clean(snap, self.public), separators=(",", ":")).encode("utf-8")
                    kept = self._body = [snap.get("time"), raw, None]
                body = kept[1]
                accepts = dict(scope.get("headers") or []).get(b"accept-encoding", b"").decode("latin-1").lower()
                if "gzip" in [part.split(";")[0].strip() for part in accepts.split(",")] and len(body) > 1024:
                    if kept[2] is None:
                        kept[2] = gzip.compress(body, 5)
                    body = kept[2]
                    extra["Content-Encoding"] = "gzip"
                response = Response(body, media_type="application/json", headers={**headers, **extra})
            except Exception:
                response = Response('{"error":"unavailable"}', status_code=503,
                                    media_type="application/json", headers=headers)
        else:
            response = Response("Not found", status_code=404, headers=headers)
        await response(scope, receive, send)
