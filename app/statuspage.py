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

Only public services are listed: the ones a visitor can reach ("public" in the
service registry, see layout), shown under the name and icon of their own site and
gathered into groups, so one
row says "Media: Manga down" instead of four rows of near-identical lines.
Local-only apps (the walls, the game link, the thread tracker) and private
plumbing (VPN, vault) are left out, together with their health history. A
service in config.json's "services" can be added or removed with "public":
true / false; one in no group gets a row of its own. Nova's token and call
counts and everything about automatic repair stay off this page; the signed-in
dashboards (her own ports) still show all of it. Every visitor, signed in or not,
sees every public service (the owner's call, 2026-12-19; until then a signed-out
visitor saw only the sites anyone can open).

The Resources panel (CPU and memory per group over 24 h) comes from the sphere-metrics
sampler on this PC (Infrastructure/sphere-metrics, metrics_url): its 5-minute rows are
summed per group here, so only group totals go out, and to the owner only (signed in at
the gateway, or her own ports) the whole PC's CPU and memory. No process names, ids or private services (vpn, vault, tunnel, bridge, ...).
A site's icon (/status/icons/<id>) is likewise sent only to someone shown that site.

Since 2026-12-21 the page also has an Infrastructure row (the cluster and its parts: PostgreSQL, Valkey,
the tunnel connectors, the image registry, the bot check, the hostlink tunnel; STATUS_DEFAULTS) and the
Other PCs: the machines that run part of the stack report their load here (app/pcs.py). Their row and
their panel (/status/api/pcs: per PC CPU, memory, GPU, drives and the totals) are shown to everyone (the
owner's call). The one route on this port that takes anything in is theirs: POST REPORT, a few hundred
bytes of numbers and a label, only with a sphere API key the gateway accepts (pcs.Board.handle).

config.json: status_hostname (blank: all of this is off), status_port (8779),
metrics_url (http://127.0.0.1:8890), pc_reports (app/pcs.py).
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
from typing import NamedTuple

from starlette.responses import FileResponse, Response

from . import dashboard, pcs, registry

# The public page is its own (web/status/); Nova's signed-in dashboard keeps dashboard.*.
PAGE = "status/index.html"
PAGES = {
    "/": (PAGE, "text/html; charset=utf-8"),
    "/dashboard": (PAGE, "text/html; charset=utf-8"),
    "/status/sphere-ui.css": ("status/sphere-ui.css", "text/css; charset=utf-8"),
    "/status/status.css": ("status/status.css", "text/css; charset=utf-8"),
    "/status/status.js": ("status/status.js", "text/javascript; charset=utf-8"),
    # TV browsers: big text and remote-control navigation, shared with Nova's pages.
    "/tv.js": ("tv.js", "text/javascript; charset=utf-8"),
    "/status/logo.svg": ("status/logo.svg", "image/svg+xml"),
    "/status/pc.svg": ("status/pc.svg", "image/svg+xml"),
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
# An icon's file name is its service id, so it is sent only to someone who is shown that service
# (see answer): /status/icons/<id>.svg must not say which private sites exist.
ICON_IDS = {"/" + path: ident for ident, path in ICONS.items()}
API = "/api/dashboard"
LOCAL_API = "/status/api"   # what the page asks for; API stays for pages loaded before it
RESOURCES = "/status/api/resources"
PCS = "/status/api/pcs"        # the other PCs' panel (app/pcs.py Board.view)
RESOURCES_TTL = 60          # the sampler writes a 1-minute row; asking more often gains nothing
# What may go out, field by field (see clean). Keep in step with web/dashboard.js.
TOP_KEYS = ("time", "interval", "bucket_seconds", "window_seconds")
APP_KEYS = ("id", "status", "latency_ms")
METRIC_KEYS = ("events", "events_24h", "queued", "http")
# Which services are shown, under what name and in which row, comes from the service registry
# (app/registry.py): the gateway's sphere.config.json for the sites ("public": true, "statusGroup",
# "statusOrder", "statusName"; the site's "mode" says who can open it), config.json's "services" for
# the rest (the sign-in gateway itself: public, status_group, status_order, status_name, mode) and to
# override a site. Public: the sites with a public https address of their own, plus what they stand
# on (the sign-in gateway in front of all of them, the party chat relay the game clients use).
# A signed-out visitor of status.spherein.space is shown every public service too (the owner, 2026-12-19:
# the page lists everything regardless of sign-in). Until then it showed only the sites anyone can open
# (audit 2026-12-09, finding 24). What stays the owner's (see owner()) is the whole PC's load.
# The rows, in page order, and their titles. A group named by a service but not here comes after,
# titled with its id. A group is as well as its worst member.
GROUP_NAMES = (("home", "spherein.space"), ("newsmap", "NewsMap"), ("nova", "Nova"), ("flights", "Flights"),
               ("media", "Media"), ("games", "Games"), ("relays", "Relays"), ("tools", "Tools"),
               ("infra", "Infrastructure"), ("pcs", "Other PCs"))
# Each row's colour in the charts. Sent with the groups a visitor is shown, not listed in status.js,
# so the page's files name no group.
GROUP_COLORS = {"home": "#c26b3d", "newsmap": "#3987e5", "nova": "#199e70", "flights": "#2aa7d6",
                "media": "#d9518f", "games": "#a66bd6", "relays": "#7280e0", "tools": "#c9a227",
                "infra": "#8f8a80", "pcs": "#4fb39a"}
# Status fields for services that are not web sites of their own (the cluster's parts, app/dashboard.py PODS)
# or whose site entry has none. config.json's services (or the site's own entry) win over any of these.
STATUS_DEFAULTS = {
    "cluster": {"public": True, "status_group": "infra", "status_order": 1, "status_name": "k3s"},
    "postgres": {"public": True, "status_group": "infra", "status_order": 2, "status_name": "PostgreSQL"},
    "valkey": {"public": True, "status_group": "infra", "status_order": 3, "status_name": "Valkey"},
    "tunnel": {"public": True, "status_group": "infra", "status_order": 4, "status_name": "Tunnel"},
    "hostlink": {"public": True, "status_group": "infra", "status_order": 5, "status_name": "Hostlink"},
    "registry": {"public": True, "status_group": "infra", "status_order": 6, "status_name": "Registry"},
    "anubis": {"public": True, "status_group": "infra", "status_order": 7, "status_name": "Bot check"},
    "decepticon": {"public": True, "status_group": "tools", "status_name": "Decepticon"},
}


class Layout(NamedTuple):
    public: frozenset      # ids shown to the owner and on her own ports
    signed_out: frozenset  # ids shown to everyone
    names: dict            # id -> what the page calls it (the site's own name, not the registry's)
    groups: tuple          # ((id, name, (members in order)), ...)


def layout(cfg):
    """The page's services, names and rows, from the registry (sphere.config.json + config.json's services)."""
    entries = [e for e in registry.merged(cfg if isinstance(cfg, dict) else {}) if isinstance(e.get("id"), str)]
    named = {e["id"] for e in entries}
    entries = [{**STATUS_DEFAULTS.get(e["id"], {}), **e} for e in entries]
    entries += [{"id": i, **d} for i, d in STATUS_DEFAULTS.items() if i not in named]
    public = frozenset(e["id"] for e in entries if e.get("public") is True)
    signed_out = public
    names = {e["id"]: str(e["status_name"])[:40] for e in entries if e.get("status_name")}
    titles, members = dict(GROUP_NAMES), {}
    for n, e in enumerate(entries):
        group = e.get("status_group")
        if isinstance(group, str) and group:
            rank = e.get("status_order")
            rank = rank if isinstance(rank, (int, float)) and not isinstance(rank, bool) else math.inf
            members.setdefault(group, []).append((rank, n, e["id"]))
    known = [g for g, _ in GROUP_NAMES]
    order = sorted(members, key=lambda g: known.index(g) if g in known else len(known))
    return Layout(public, signed_out, names,
                  tuple((g, titles.get(g, g), tuple(m[2] for m in sorted(members[g]))) for g in order))


_live = [None, None]   # [what it was made from, Layout]


def live_layout():
    """layout() of Nova's own config.json, made again when it or sphere.config.json changes."""
    path = dashboard.ROOT / "config.json"
    stamp = (dashboard._mtime(path), registry.mtime())
    if _live[0] != stamp or _live[1] is None:
        try:
            cfg = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            cfg = {}
        _live[:] = [stamp, layout(cfg)]
    return _live[1]


STATUSES = ("up", "degraded", "down", "unknown")
# The checks' own wording (app/dashboard.py); anything else becomes PROBLEM.
DETAILS = ("Healthy", "Responding", "No response", "Port open", "Reports it is not ok", "Connected",
           "Not running", "Not set up (game_link)", "Running, not on a server", "Joining", "Idle, game closed",
           "Tunnel task running", "All pods ready", "A pod is starting", "Some pods not ready", "No pod ready",   # app/cluster.py
           "Connector without edge connections", "Connections near the limit", "WAL archiving failing",
           "Reporting", "Not reporting", "Low disk space")                                   # app/pcs.py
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
    return (text if text in DETAILS or re.fullmatch(r"HTTP \d{3}|Reconnecting \(\d{1,3} min\)|All \d{1,4} pods ready"
                                                r"|\d{1,4} of \d{1,4} pods ready, the rest starting", text)
            else PROBLEM if text else None)


def _series(series, public):
    """Each public service's 5-minute buckets: rows of numbers, nothing else."""
    out = {}
    for ident, rows in (series.items() if isinstance(series, dict) else ()):
        if isinstance(ident, str) and ident in public and isinstance(rows, list):
            out[ident] = [[_value(x) if isinstance(x, (int, float)) else None for x in row[:6]]
                          for row in rows if isinstance(row, list)]
    return out


def groups(ids, lay=None):
    """The layout's groups cut down to the services listed, then one group per service in none: [{id, name, members}]."""
    out, placed = [], set()
    for ident, name, members in (lay or live_layout()).groups:
        here = [m for m in members if m in ids]
        placed.update(here)
        if here:
            out.append({"id": ident, "name": name, "members": here})
    machines = [m for m in ids if pcs.is_pc(m) and m not in placed]
    if machines:
        placed.update(machines)
        out.append({"id": "pcs", "name": dict(GROUP_NAMES)["pcs"], "members": machines})
    out += [{"id": m, "name": None, "members": [m]} for m in ids if m not in placed]
    return out


def clean(snapshot, public=None, lay=None):
    """What the public page draws, rebuilt from an allowlist; the original is left alone.
    public: the ids to show (default: every public one of the layout)."""
    lay = lay or live_layout()
    public = lay.public if public is None else public
    if pcs.board().public:   # the other PCs come and go with their reports (app/pcs.py), not from the registry
        public = public | {str(a.get("id")) for a in snapshot.get("apps") or [] if isinstance(a, dict) and pcs.is_pc(a.get("id"))}
    out = _pick(snapshot, TOP_KEYS)
    apps = []
    for app in snapshot.get("apps") or []:
        if not isinstance(app, dict):
            continue
        ident = str(app.get("id") or "")
        if ident not in public:
            continue
        row = _pick(app, APP_KEYS)
        row["name"] = lay.names.get(ident) or _value(str(app.get("name") or ident))
        if ident in ICONS:
            row["icon"] = ICONS[ident]
        elif pcs.is_pc(ident):
            row["icon"] = "status/pc.svg"
        if row.get("status") not in STATUSES:
            row["status"] = "unknown"
        row["detail"] = _detail(app.get("detail"))
        row["metrics"] = _pick(app.get("metrics"), METRIC_KEYS)
        apps.append(row)
    out["apps"] = apps
    out["groups"] = [dict(g, name=g["name"] or next(a["name"] for a in apps if a["id"] == g["id"]),
                          **({"color": GROUP_COLORS[g["id"]]} if g["id"] in GROUP_COLORS else {}))
                     for g in groups([a["id"] for a in apps], lay)]
    out["series"] = _series(snapshot.get("series"), public)
    return out


def _numbers(row, n):
    return isinstance(row, list) and len(row) >= n and all(
        isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in row[:n])


# A service served from k3s has no Windows process any more: the sampler records it as
# "k8s:sphere/<pod base name>" (a StatefulSet's pods as "<name>-0", "<name>-1", ...). Pod names that
# are not the service id; every other service's pods carry its id.
POD_NAMES = {"auth": "gateway"}
# The cluster's own parts (Infrastructure row): which of the sampler's series are theirs.
POD_SERIES = {"cluster": r"k3s", "postgres": r"k8s:sphere-data/pg-(\d+|pooler-rw)", "valkey": r"k8s:sphere-data/valkey",
              "tunnel": r"k8s:sphere-system/cloudflared-[a-z]", "registry": r"k8s:sphere-system/registry",
              "hostlink": r"k8s:sphere-system/hostlink", "anubis": r"k8s:sphere/anubis"}


def _member_rows(series, ident):
    """All rows of one service: its Windows process tree plus its pods in the cluster."""
    pod = re.compile(POD_SERIES.get(ident) or r"k8s:sphere/" + re.escape(POD_NAMES.get(ident, ident)) + r"(-\d+)?")
    keys = [ident] + sorted(k for k in series if isinstance(k, str) and pod.fullmatch(k))
    return [row for k in keys for row in (series.get(k) or []) if isinstance(series.get(k), list)]


def clean_resources(data, public=None, lay=None, full=True):
    """The sampler's /api/history cut down to what the Resources panel draws: per public group,
    [time, CPU % of the PC, private MB] summed over its members; the whole PC as [time, CPU %, used MB].
    full: the owner's view. Only that one carries the whole PC ("pc"): how busy this PC is and how
    much memory it has is not for a signed-out visitor."""
    lay = lay or live_layout()
    public = lay.public if public is None else public
    data = data if isinstance(data, dict) else {}
    series = data.get("series") if isinstance(data.get("series"), dict) else {}
    out = []
    for g in groups(sorted(i for i in public if _member_rows(series, i)), lay):
        bins = {}
        for member in g["members"]:
            for row in _member_rows(series, member):
                if _numbers(row, 4):
                    b = bins.setdefault(int(row[0]), [0.0, 0.0])
                    b[0] += row[1]
                    b[1] += row[3]
        out.append({"id": g["id"], "name": g["name"] or lay.names.get(g["id"], g["id"]),
                    "rows": [[t, round(c, 3), round(m, 1)] for t, (c, m) in sorted(bins.items())]})
    answer = {"time": _value(data.get("time")), "step": _value(data.get("step")), "window_seconds": 86400,
              "groups": out}
    if full:
        pc = [row for row in series.get("_pc") or [] if _numbers(row, 5)]
        answer["pc"] = {"rows": [[int(r[0]), round(r[1], 2), round(r[3])] for r in pc],
                        "total_mb": round(pc[-1][4]) if pc else None}
    return answer


def public_ids(cfg):
    """The public services of the registry made from this config (see layout)."""
    return layout(cfg).public


class StatusPort:
    def __init__(self, cfg, snapshot=None):
        self.hostname = str(cfg.get("status_hostname") or "").strip().lower().strip(".")
        try:
            self.port = int(cfg.get("status_port") or 8779)
        except (TypeError, ValueError):
            self.port = 8779
        self.snapshot = snapshot or dashboard.snapshot
        pcs.board(cfg)           # made from this config before anything asks for it
        self.layout = layout(cfg)
        self.public = self.layout.public
        self.signed_out = self.layout.signed_out
        ids = cfg.get("github_user_ids") or []
        self.owners = {int(i) for i in (ids if isinstance(ids, list) else [ids]) if str(i).strip().isdigit()}
        self.listening = False   # set once the port is really open (see server.main)
        self._body = {}          # per view ("full", "open"): [sample time, JSON text, its gzip or None]
        self.metrics_url = str(cfg.get("metrics_url") or "http://127.0.0.1:8890").rstrip("/")
        self._resources = {}     # per view: [monotonic time, JSON bytes or None, gzip or None]
        self._resources_lock = asyncio.Lock()
        self._history = None     # [monotonic time, the sampler's answer or None], shared by both views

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

    def wrap(self, app, local_ok=None):
        """The app as served: requests on the status port never reach it. local_ok(scope) says
        whether a /status request on her other ports passes their Host check (server._status_host_ok);
        one that does not is left to the app, which refuses it as it refuses any foreign Host."""
        async def asgi(scope, receive, send):
            if scope["type"] in ("http", "websocket") and self.remote(scope):
                return await self.answer(scope, receive, send)
            if (scope["type"] == "http" and self.local(scope.get("path") or "")
                    and (local_ok is None or local_ok(scope))):
                return await self.answer(scope, receive, send, local=True)
            return await app(scope, receive, send)
        return asgi

    def owner(self, scope):
        """Whether the gateway vouches for the owner on the status host: a v2 assertion naming
        status_hostname (not the Host header), no guest, sub in github_user_ids. Visitors cannot
        send one of their own: the gateway strips it. While the gateway serves this host in
        "public" mode it adds none, and nobody gets the whole PC's load."""
        token = dict(scope.get("headers") or []).get(b"x-sphere-auth", b"").decode("latin-1")
        if not token.startswith("v2.") or not self.hostname or not self.owners:
            return False
        try:
            from . import sphere_auth
            who = sphere_auth.identity(token, None, guests=False, expect_host=self.hostname)
        except Exception:
            return False
        sub = str(who.get("sub") or "") if who else ""
        return sub.isdigit() and int(sub) in self.owners

    @staticmethod
    def local(path):
        """The same public page on her other ports, at /status (for the Stream Wall's tile, which
        frames it; the status port itself refuses to be framed)."""
        return path in ("/status", LOCAL_API, RESOURCES, PCS, pcs.REPORT) or (path.startswith("/status/") and path in PAGES)

    def _fetch_resources(self):
        with urllib.request.urlopen(f"{self.metrics_url}/api/history?since=24h&step=5m", timeout=4) as r:
            return json.loads(r.read())

    async def resources(self, full=True):
        """(JSON bytes, gzip bytes or None), or (None, None) when the sampler cannot be reached.
        One fetch per RESOURCES_TTL however many pages are open; a failure is also kept for that long.
        full: every public group (the owner, her own ports); else the signed-out groups only."""
        view, ids = ("full", self.public) if full else ("open", self.signed_out)
        async with self._resources_lock:
            kept = self._resources.get(view)
            if kept is None or time.monotonic() - kept[0] >= RESOURCES_TTL:
                history = self._history
                if history is None or time.monotonic() - history[0] >= RESOURCES_TTL:
                    try:
                        data = await asyncio.to_thread(self._fetch_resources)
                    except Exception:
                        data = None
                    history = self._history = [time.monotonic(), data]
                try:
                    if history[1] is None:
                        raise ValueError("no history")
                    raw = json.dumps(clean_resources(history[1], ids, self.layout, full=full),
                                     separators=(",", ":")).encode("utf-8")
                    kept = [history[0], raw, gzip.compress(raw, 5) if len(raw) > 1024 else None]
                except Exception:
                    kept = [history[0], None, None]
                self._resources[view] = kept
            return kept[1], kept[2]

    async def report(self, scope, receive, headers):
        """POST REPORT: one of the other PCs' reporters (app/pcs.py). The body is read up to its limit only."""
        if scope.get("method") != "POST":
            return Response("Not found", status_code=404, headers=headers)
        asked = {k.decode("latin-1").lower(): v.decode("latin-1") for k, v in scope.get("headers") or []}
        body, more = b"", True
        while more and len(body) <= pcs.MAX_BODY:
            message = await receive()
            if message["type"] != "http.request":
                break
            body += message.get("body", b"")
            more = message.get("more_body", False)
        status, answer = await pcs.board().handle(asked, body)
        return Response(json.dumps(answer), status_code=status, media_type="application/json",
                        headers={**headers, "Cache-Control": "no-store"})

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
        elif path == pcs.REPORT:
            response = await self.report(scope, receive, headers)
        elif scope.get("method") not in ("GET", "HEAD"):
            response = Response("Read-only", status_code=405, headers={**headers, "Allow": "GET, HEAD"})
        elif path in PAGES and PAGES[path][0] == PAGE:
            response = Response(page(), media_type=PAGES[path][1], headers=headers)
        elif path in ICON_IDS and ICON_IDS[path] not in (
                self.public if local or self.owner(scope) else self.signed_out):
            # The icon of a service this visitor is not shown: as if there were no such file.
            response = Response("Not found", status_code=404, headers=headers)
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
        elif path == PCS:
            board = pcs.board()
            if not board.public:
                response = Response("Not found", status_code=404, headers=headers)
            else:
                body = json.dumps(board.view(), separators=(",", ":")).encode("utf-8")
                response = Response(body, media_type="application/json", headers={**headers, "Cache-Control": "no-store"})
        elif path == RESOURCES:
            body, packed = await self.resources(full=local or self.owner(scope))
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
            # Signed out on status.spherein.space: every public site too (layout.signed_out). The owner signed
            # in there, and her own ports on this PC, get every public service.
            view, ids = ("full", self.public) if local or self.owner(scope) else ("open", self.signed_out)
            try:
                snap = await self.snapshot()
                extra = {"Cache-Control": "no-store", "Vary": "Accept-Encoding"}
                # Every open page asks for this every 5 s, and it is a day of 5-minute rows per
                # service: 88 KB as it is, 20 KB packed (2 ms of work), measured 2026-12-07. The
                # monitor takes a new sample only every 15 s, so the text (and its packed form) is
                # kept per sample and reused by every ask until the next one.
                stamp = snap.get("time")
                kept = self._body.get(view)
                kept = kept if stamp is not None and kept and kept[0] == stamp else None
                if kept is None:
                    raw = json.dumps(clean(snap, ids, self.layout), separators=(",", ":")).encode("utf-8")
                    kept = self._body[view] = [snap.get("time"), raw, None]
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
