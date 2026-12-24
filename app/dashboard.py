"""Read-only telemetry for NewsMap, MarketWall, Nova, StreamWall, the game link and any
service listed under "services" in config.json. Every sample also goes to the repairer
(app/repair.py), which sends a T3 Code repair job for a service that stays broken."""
import asyncio
import copy
import json
import math
import os
import re
import ssl
import time
from collections import Counter
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter
from fastapi.responses import FileResponse, JSONResponse

from . import cluster, monitor_client, pcs, registry
from .sphere_kit import write_json
from .bridge_watch import BridgeWatch
from .phone_alerts import Alerter
from .repair import CHECK_SECONDS, Repairer
from .trends import pick_health

# Seconds between looks at every service. 15 since 2026-12-08 (was 5): phone alerts wait 60 s of
# trouble anyway (now four looks), and the repairer's check counts are set for this pace (app/repair.py).
INTERVAL = CHECK_SECONDS
# How old the loop's last sample may be before a page asks for a new one itself (see snapshot). A slow
# sample (process scan ~17 s) plus the next gap keeps it under ~35 s while the loop runs.
STALE_OK = 90
_TLS = ssl.create_default_context()   # one for every client made here: building one costs ~18 ms of processor
BUCKET = 300          # 5-minute buckets
WINDOW = 24 * 3600    # kept and shown: 24 hours
ROOT = Path(__file__).resolve().parent.parent
SERVICE_ID = re.compile(r"[a-z][a-z0-9_-]{0,30}")
SERVICE_KEYS = ("name", "url", "health_path", "port", "project", "process", "logs", "repair", "repair_on",
                "repair_after_minutes", "notes", "headers", "alert", "task")
# What a site in the gateway's sphere.config.json gives the service with its id (app/registry.py).
SITE_KEYS = ("name", "url", "health_path", "task")
HEADER_NAME = re.compile(r"[A-Za-z0-9-]{1,40}")
# The cluster's parts (id, name, "<namespace>/<pod name prefix>", ...), see _build_services.
PODS = (("postgres", "PostgreSQL", ("sphere-data/pg-",)), ("valkey", "Valkey", ("sphere-data/valkey-",)),
        ("tunnel", "Tunnel", ("sphere-system/cloudflared-",)), ("registry", "Registry", ("sphere-system/registry-",)),
        ("anubis", "Bot check", ("sphere/anubis-",)))
POD_SCRAPES = {"tunnel": "cloudflared", "postgres": "cnpg"}
RECONNECT_GIVE_UP = 30 * 60   # a proxy still reconnecting after this long is a fault again
_RECONNECT_AT = re.compile(r"^(\d\d):(\d\d):(\d\d)\.\d+ .*AutoReconnect")
monitor = None   # the running Monitor (or monitor_client.Remote, which asks nova-monitor), for her tools
# Figures that are read less often than the health check, in seconds. NewsMap's count of the day's
# events comes from /api/events?hours=24, which is every event in full: 4.3 MB, fetched and parsed
# every 5 s (74 GB a day over loopback, 50 ms of processor and 30 MB of scratch memory a time,
# measured 2026-12-07) for two numbers that move a few times an hour. Health is still read every tick.
SLOW_STATS = {"newsmap": 60}
# Response times are what the status page shows, so they must be the app's and not this process's. Two things
# inflated them (measured 2026-12-09): every check was started at once, so each timer also ran while the loop
# parsed the other answers (8-12 ms shown for apps that answer in 0.1-0.3 ms; one at a time, 0.6-1 ms), and a
# stall of Nova herself (GIL, a long tool call) landed in every app's figure at once (peaks of 3-31 s, past
# the 2.5 s timeout, in all twelve services in the same minute). So the looks now go one after another, a
# heartbeat on the loop notes how late it ran during each, and a look it ran late for is taken again; if that
# one is late too, the look keeps its status but gives no time. asyncio's timers on Windows run ~5-6 ms late
# on their own, so only lateness above STALL counts.
BEAT = 0.01
STALL = 0.02
# A look that ran out of time while this process itself stood still for STARVED seconds says that the PC is short of
# CPU, not that the app is down (2026-12-23: Jobs shown down during Rust builds while it answered). It repeats the
# app's last answer, for at most KEEP_LAST seconds. A refused connection or a bad answer always counts.
STARVED = 1.0
KEEP_LAST = 300


def _mtime(path):
    """A file's modification time (ns), or None when it is not there: what cached readings are keyed on."""
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return None


async def _get(client, url, headers=None):
    """GET on the shared client. A kept connection that the app closed just as it was reused fails
    before anything is answered; that one is tried once more, on a new connection, so it is never
    counted as the app being down."""
    try:
        return await client.get(url, headers=headers)
    except (httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError):
        return await client.get(url, headers=headers)


def number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


def local_base(value):
    parts = urlsplit(str(value))
    if (parts.scheme not in ("http", "https") or parts.hostname not in ("127.0.0.1", "localhost", "::1")
            or parts.username or parts.password or parts.path not in ("", "/") or parts.query or parts.fragment):
        raise ValueError("Monitoring endpoints must be local origins.")
    _ = parts.port
    return str(value).rstrip("/")


def own_health():
    """Nova's own "db" and "build", read in process (the same figures as her /healthz), so her
    check needs no second request. Empty "db" when her memory store is not set up (tests)."""
    from . import toolkit
    from .sphere_kit import build_info
    body = {"build": build_info(ROOT)}
    store = getattr(toolkit.ctx, "memory", None)
    with suppress(Exception):
        db = store.status() if store is not None else None
        if isinstance(db, dict):
            body["db"] = {k: db.get(k) for k in ("state", "ready", "spooled")}
    with suppress(Exception):   # the human-check queue's counts (never on her open /healthz)
        from . import captcha
        if captcha._desk is not None and captcha._desk._db is not None:
            body["captcha"] = captcha._desk.summary()
    return body


def game_client_running():
    """Whether the Hytale game client (HytaleClient) runs. Without it and without a session the
    proxy is only idle: the player closed the game, which is nothing to repair."""
    try:
        import psutil
        return any((p.info.get("name") or "").lower().startswith("hytaleclient") for p in psutil.process_iter(["name"]))
    except Exception:
        return True   # cannot tell: keep treating it as a fault


def reconnecting(log, now=None):
    """Seconds since the game server dropped the proxy, while the proxy's AutoReconnect is still
    working on it (meridian/proxy/rust/src/reconnect.rs logs every step), else None. The proxy
    stamps its log lines with the UTC time of day and no date."""
    try:
        with open(log, "rb") as f:
            f.seek(0, os.SEEK_END)
            f.seek(max(0, f.tell() - 65536))
            lines = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return None
    began = None
    for line in lines:
        hit = _RECONNECT_AT.match(line)
        if not hit:
            continue
        if "joining again in" in line or ("attempt" in line and "failed" in line):
            if began is None:
                began = int(hit[1]) * 3600 + int(hit[2]) * 60 + int(hit[3])
        else:   # back in the world, nothing to do, switched off, stands down: the run is over
            began = None
    if began is None:
        return None
    return ((now if now is not None else time.time()) % 86400 - began) % 86400


class Monitor:
    def __init__(self, cfg, list_only=False):
        """list_only: just services(), for nova-monitor and for Nova beside it (docs/monitor.md): no alerts, no repairs."""
        self.cfg = cfg
        self.buckets = {}  # bucket start -> {app id: [up, degraded, down, latency sum, latency n, latency max]}
        self.latest = None
        self.lock = asyncio.Lock()
        self.path = Path(cfg.get("dashboard_history") or ROOT / "data" / "dashboard-history.json")
        if not list_only:
            self.repair = Repairer(cfg, cfg.get("service_repair_state") or ROOT / "data" / "service-repair.json")
            self.alerts = Alerter(cfg, cfg.get("phone_alerts_state") or ROOT / "data" / "phone-alerts.json",
                                  bridge=BridgeWatch(ROOT / "data"))
            self.repair.on_event = self.alerts.repair_event
        self.pings = set()
        self.slow_stats = {}   # app id -> (when read, its SLOW_STATS figures), see probe()
        self._client = None    # one HTTP client for every look, so connections and TLS setup are reused
        self._listed = None    # (what it was built from, the service list), see services()
        self._game = None      # (what it was read from, the game folder), see game_folder()
        self.answered = {}     # app id -> (monotonic time, its last result that was no timeout), see measured()
        self.late = 0.0        # how late the heartbeat ran during the current look, in seconds (see STALL)
        self.beat_at = 0.0     # when the heartbeat last ran (monotonic)

    def client(self):
        """The shared HTTP client. Connections are kept between looks (longer than the gap between
        two), so a look is a request on an open socket, not a new connection and a new client."""
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=2.5, trust_env=False, follow_redirects=False, verify=_TLS,
                limits=httpx.Limits(max_connections=64, max_keepalive_connections=48,
                                    keepalive_expiry=INTERVAL * 2 + 5),
            )
        return self._client

    async def close(self):
        if self._client is not None:
            with suppress(Exception):
                await self._client.aclose()
            self._client = None

    def record(self, now, apps):
        start = int(now // BUCKET * BUCKET)
        bucket = self.buckets.setdefault(start, {})
        for a in apps:
            row = bucket.setdefault(a["id"], [0, 0, 0, 0.0, 0, 0.0])
            row[{"up": 0, "degraded": 1}.get(a["status"], 2)] += 1
            if a["latency_ms"] is not None:
                row[3] += a["latency_ms"]; row[4] += 1; row[5] = max(row[5], a["latency_ms"])
        for old in [k for k in self.buckets if k <= now - WINDOW - BUCKET]:
            del self.buckets[old]

    def series(self):
        out = {}
        for start in sorted(self.buckets):
            for ident, (up, deg, down, total, n, peak) in self.buckets[start].items():
                out.setdefault(ident, []).append([start, up, deg, down, round(total / n, 1) if n else None, round(peak, 1) if n else None])
        return out

    def load(self):
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8"))
            cutoff = time.time() - WINDOW - BUCKET
            self.buckets = {int(k): {i: [float(x) for x in r][:6] for i, r in v.items() if isinstance(r, list) and len(r) == 6}
                            for k, v in saved.get("buckets", {}).items() if int(k) > cutoff}
        except (OSError, ValueError, TypeError, AttributeError):
            self.buckets = {}

    def save(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            write_json(self.path, {"buckets": self.buckets})
        except OSError:
            pass

    def services(self):
        """The registry: every monitored service, in page order. A service is a dict:

            id, name        how it is keyed and shown
            url             its local origin; health_path is what is fetched from it
            port            for a service with no HTTP: the local port that must accept a connection
            project         the T3 Code project (a name or a folder) repair jobs go to
            process         words that pick its process out by name or command line
            logs            log files (wildcards allowed; the newest match is read)
            notes           anything a repair agent should know (how it is restarted, ...)
            repair          false to never send a repair job for it
            repair_on       which fault states get a job: down, disconnected, unhealthy
            repair_after_minutes  how long a fault must last before a job (on top of the checks)
            headers         request headers for its health check, e.g. {"Host": "auth.example.com"}
                            for an app that routes by host name

        The ones built in below have their own readers (the cluster's parts share the cluster's pod list,
        the other PCs are read from their reports, app/pcs.py). The web sites come from the gateway's
        sphere.config.json (app/registry.py: url, health_path, task), and "services" in
        config.json adds more (checked over HTTP or by port) and can set any key above on a
        site or a built-in one by using its id. Nothing else has to change for a new service
        to be monitored, shown and repaired.

        Built again only when something it is made from changes (NewsMap's .env, the Discord
        bridge's settings, or these config keys), not on every look: a copy of the kept list
        is handed out."""
        news = Path(self.cfg.get("newsmap_dir") or ROOT.parent / "NewsMap")
        try:
            given = json.dumps([self.cfg.get(k) for k in ("services", "port", "market_wall_url", "stream_wall_url")],
                               sort_keys=True, default=str)
        except (TypeError, ValueError):
            given = None   # cannot fingerprint it: build every time
        made_from = (str(news), _mtime(news / ".env"), self._game_key(), given, registry.mtime(self.cfg),
                     pcs.board(self.cfg).known())
        if given is None or self._listed is None or self._listed[0] != made_from:
            self._listed = (made_from, self._build_services(news))
        return [{k: (dict(v) if isinstance(v, dict) else list(v) if isinstance(v, list) else v) for k, v in s.items()}
                for s in self._listed[1]]

    def _build_services(self, news):
        from .newsmap import _env
        env = _env(news)
        port = int(env.get("PORT") or 3000)
        public = env.get("PUBLIC_URL") or f"http://localhost:{port}"
        game = self.game_folder()
        listed = [
            dict(id="newsmap", name="NewsMap", url=f"http://127.0.0.1:{port}", headers={"Host": urlsplit(public).netloc},
                 project=str(news), logs=[str(news / "data" / "logs" / "20*.log")]),
            dict(id="marketwall", name="MarketWall", url=self.cfg.get("market_wall_url") or "http://127.0.0.1:8792"),
            dict(id="nova", name="Nova", url=f"http://127.0.0.1:{int(self.cfg.get('port') or 8777)}", project=str(ROOT),
                 logs=[str(news / "data" / "logs" / "nova-*.log")],
                 notes="The monitor that sent this runs inside Nova, so she was alive enough to send it. The user "
                       "may be talking to her: restart her only if the fix needs it."),
            dict(id="streamwall", name="StreamWall", url=self.cfg.get("stream_wall_url") or "http://127.0.0.1:8791"),
            dict(id="hytale", name="Hytale", kind="game", process=["meridian-proxy"],
                 logs=[str(game.parent / "meridian-proxy.log"), str(game.parent / "logs" / "launcher.log")] if game else [],
                 notes="This is the game companion (the Meridian proxy) and its link to a game server, read "
                       "through its control port. Never put the server's address in anything you write."),
            # Since 2026-12-09: the k3s cluster in the WSL2 distro "sphere" (gateway, tunnel, PostgreSQL).
            dict(id="cluster", name="Cluster", kind="cluster", project=str(ROOT.parent / "sphere-server" / "k8s"),
                 repair_after_minutes=5,
                 # Pods not ready (a rollout, an app another agent is deploying) only show and alert: a repair job
                 # goes out when the cluster itself is gone (SphereCluster stopped, kubectl not answering).
                 repair_on=["down", "disconnected"],
                 notes="Single-node k3s in the WSL2 distro 'sphere' (kit and README: Infrastructure\\sphere-server\\k8s). "
                       "It runs the sphere-auth gateway (StatefulSet sphere/gateway), the Cloudflare tunnel "
                       "connectors and PostgreSQL (CloudNativePG cluster sphere-data/pg). Look with `sk get pods -A` "
                       "and `sk -n <ns> logs <pod>` from Git Bash. WSL stops the distro about 15 s after its last "
                       "session, so the task SphereCluster must stay running (Start-ScheduledTask SphereCluster). "
                       "Never run wsl --shutdown or wsl --terminate sphere: every pod goes down. Never start the "
                       "old Windows gateway (task SphereAuth, disabled on purpose)."),
            dict(id="hostlink", name="Hostlink", kind="hostlink", project=str(ROOT.parent / "sphere-server" / "k8s"),
                 repair_after_minutes=3,
                 notes="The task SphereHostlink runs a Windows ssh reverse tunnel into the distro's sshd "
                       "(127.0.0.1:2222) so pods reach apps still on Windows at 10.77.0.1:<port>; its port list is "
                       "Infrastructure\\sphere-server\\k8s\\scripts\\hostlink.ps1. Restart it with "
                       "Stop-ScheduledTask SphereHostlink; Start-ScheduledTask SphereHostlink."),
        ]
        # Since 2026-12-21: the cluster's parts on the status page's Infrastructure row, each judged by its own
        # pods in the cluster check's pod list (one kubectl a minute for all of them, app/cluster.py pods_check).
        # Never repaired on their own: the "cluster" service's repair covers the cluster.
        # The tunnel and PostgreSQL also read their own metrics (Review 16, app/cluster.py SCRAPES).
        for ident, name, pods in PODS:
            listed.append(dict(id=ident, name=name, kind="pods", pods=list(pods), repair=False,
                               scrape=POD_SCRAPES.get(ident),
                               project=str(ROOT.parent / "sphere-server" / "k8s")))
        # The other PCs that report here (app/pcs.py): down when one stops reporting, degraded on low disk.
        for ident, label in pcs.board(self.cfg).known():
            listed.append(dict(id=ident, name=label, kind="pc", repair=False,
                               notes="Another PC that runs part of the Sphere stack; it reports through "
                                     "pc-report. Nothing on it can be reached or repaired from here."))
        if monitor_client.on(self.cfg):
            # The monitor outlives her then: her keeper gets time to start her again before an agent is sent.
            next(s for s in listed if s["id"] == "nova").update(
                repair_after_minutes=5,
                notes="NewsMap's keeper starts Nova again by itself within a minute, so this one did not come back: "
                      "look for why she stops or cannot start. If she answers again by now, change nothing.")
        sites = {s["id"]: s for s in registry.sites(self.cfg) if SERVICE_ID.fullmatch(s["id"])}
        for service in listed:
            service.setdefault("kind", service["id"])
            if sites.get(service["id"], {}).get("task"):
                service["task"] = sites[service["id"]]["task"]   # its own reader and address; only how it restarts
        given = self.cfg.get("services")
        extra = [e for e in given if isinstance(e, dict)] if isinstance(given, list) else []
        named = {str(e.get("id")) for e in extra}
        # a site with no entry in config.json is monitored all the same, after the ones that have one
        extra += [{"id": i} for i in sites if i not in named and not any(s["id"] == i for s in listed)]
        for entry in extra:
            if not SERVICE_ID.fullmatch(str(entry.get("id") or "")):
                continue
            site = sites.get(entry["id"]) if not any(s["id"] == entry["id"] for s in listed) else None
            given = {k: site[k] for k in SITE_KEYS if site and k in site}
            given.update({k: entry[k] for k in SERVICE_KEYS if k in entry})
            if site and site.get("cluster"):
                # in k3s: checked through the gateway with its Host, never repaired as a Windows process
                # (app/registry.py); a Windows url/port/task left in config.json must not win
                for key in ("port", "task"):
                    given.pop(key, None)
                given.update(url=site["url"], repair=False,
                             headers={**(given.get("headers") or {}), **site["headers"]})
            for key in ("process", "logs"):
                if key in given:
                    given[key] = [str(v) for v in (given[key] if isinstance(given[key], list) else [given[key]])]
            if "headers" in given:
                raw = given["headers"] if isinstance(given["headers"], dict) else {}
                given["headers"] = {str(k): str(v)[:200] for k, v in raw.items()
                                    if HEADER_NAME.fullmatch(str(k)) and str(v).isprintable()}
            known = next((s for s in listed if s["id"] == entry["id"]), None)
            if entry.get("retired") is True:
                # a built-in that something else replaced (Hytale: the Desktop proxy, now Orbi's
                # instances, checked as the service "orbi")
                if known:
                    listed.remove(known)
                continue
            if known:
                known.update(given)
            else:
                listed.append({"id": entry["id"], "kind": "http" if given.get("url") else "tcp", **given,
                               "name": str(given.get("name") or entry["id"])[:40]})
        return listed

    async def beat(self):
        """Runs while the looks are taken: notes the worst lateness of the loop in self.late."""
        while True:
            self.beat_at = time.monotonic()
            await asyncio.sleep(BEAT)
            self.late = max(self.late, time.monotonic() - self.beat_at - BEAT)

    async def measured(self, client, service):
        """One look whose time is the app's: taken again when this process stalled during it (see STALL)."""
        for attempt in range(2):
            if attempt:
                await asyncio.sleep(BEAT * 2)   # lets the heartbeat run again after the stall
            self.late = 0.0
            result = await self.check(client, service)
            # A stall that lasted until the look ended has not been seen by the heartbeat yet.
            late = max(self.late, time.monotonic() - self.beat_at - BEAT)
            if "Timeout" in str(result.get("error") or "").split(":")[0]:
                when, last = self.answered.get(service["id"], (0, None))
                if last is not None and late >= STARVED and time.monotonic() - when < KEEP_LAST:
                    return {**copy.deepcopy(last), "latency_ms": None}
                return result
            self.answered[service["id"]] = (time.monotonic(), copy.deepcopy(result))
            if result.get("latency_ms") is None or late < STALL:
                return result
        result["latency_ms"] = None
        return result

    async def check(self, client, service):
        kind = service["kind"]
        if kind == "game":
            return await self.game()
        if kind in ("http", "tcp"):
            return await self.simple(client, service)
        if kind == "cluster":
            return await cluster.cluster_check(service)
        if kind == "hostlink":
            return await cluster.hostlink_check(service)
        if kind == "pods":
            return await cluster.pods_check(service)
        if kind == "pc":
            return pcs.board(self.cfg).check(service)
        return await self.probe(client, service)

    async def simple(self, client, service):
        """A service from the config: up when its health path answers with success
        (degraded when that answer is JSON saying ok: false, or an error status),
        or, with no url, when its port accepts a connection."""
        result = dict(id=service["id"], name=service["name"], status="down", latency_ms=None, metrics={}, detail="No response", data={})
        start = time.monotonic()
        try:
            if service["kind"] == "tcp":
                port = int(service.get("port") or 0)
                result["checked"] = f"a TCP connection to 127.0.0.1:{port}"
                _, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), 2)
                writer.close()
                result.update(status="up", detail="Port open")
            else:
                base = local_base(service["url"])
                path = str(service.get("health_path") or "/")
                path = path if path.startswith("/") else "/" + path
                result.update(url=base, checked=f"GET {base}{path}")
                response = await _get(client, base + path, service.get("headers") or None)
                result["metrics"] = {"http": response.status_code}
                said_no = False
                with suppress(ValueError):
                    body = response.json() if len(response.content) < 200_000 else None
                    said_no = isinstance(body, dict) and body.get("ok") is False
                    # the few figures phone alerts watch for build-ups (app/trends.py) and the build it runs
                    result["health"] = pick_health(body)
                    if "build" in result["health"]:
                        result["data"]["build"] = result["health"]["build"]
                if response.is_success and not said_no:
                    result.update(status="up", detail="Responding")
                else:
                    result.update(status="degraded", detail="Reports it is not ok" if response.is_success else f"HTTP {response.status_code}")
            result["latency_ms"] = round((time.monotonic() - start) * 1000, 1)
        except (TimeoutError, httpx.HTTPError, OSError, ValueError, TypeError) as e:
            result["error"] = f"{type(e).__name__}: {e}"[:160]
        return result

    async def read(self, client, base, path, headers, health=False):
        start = time.monotonic()
        response = await _get(client, base + path, headers)
        latency = round((time.monotonic() - start) * 1000, 1)
        if not (response.is_success or health and response.status_code == 503):
            raise ValueError(f"HTTP {response.status_code}")
        if len(response.content) > 6_000_000:
            raise ValueError("Telemetry response too large")
        data = response.json()
        if not isinstance(data, dict): raise ValueError("Unexpected telemetry format")
        return data, latency

    async def probe(self, client, source):
        if isinstance(source, dict):
            source = (source["id"], source["name"], source["url"], source.get("headers") or {})
        ident, name, base, headers = source
        if ident == "nova":   # her /api/usage wants her local key, new at each start (local_token.py)
            from . import local_token
            token = local_token.read()
            headers = {**headers, "X-Nova-Token": token} if token else headers
        result = dict(id=ident, name=name, status="down", latency_ms=None, metrics={}, detail="No response", data={})
        try:
            base = local_base(base)
            result["url"] = base
            path = {"newsmap": "/api/health", "marketwall": "/api/board", "nova": "/api/status", "streamwall": "/api/state"}[ident]
            result["checked"] = f"GET {base}{path}, which must answer with this app's usual data"
            data, latency = await self.read(client, base, path, headers, health=ident == "newsmap")
            if ident == "newsmap":
                if not isinstance(data.get("ok"), bool) or number(data.get("events")) is None: raise ValueError("Unexpected health data")
                result.update(status="up" if data["ok"] else "degraded", detail="Healthy" if data["ok"] else "; ".join(str(s)[:120] for s in (data.get("problems") or ["App reports degraded health"])[:3]))
                result["metrics"] = {"events": number(data.get("events")), "queued": number(data.get("queued")), "uptime_seconds": number(data.get("uptimeSec"))}
                result["data"] = {"triage": str(data.get("triage") or "Unknown")[:40], "last_poll": data.get("lastPollAt"), "last_triage": data.get("lastTriageAt")}
            elif ident == "marketwall":
                if not isinstance(data.get("tiles"), list): raise ValueError("Unexpected market data")
                tiles = [t for t in data["tiles"] if isinstance(t, dict)]
                priced = [t for t in tiles if number(t.get("price")) is not None]
                changes = [t["change"] for t in priced if number(t.get("change")) is not None]
                result["metrics"] = {"tracked": len(tiles), "priced": len(priced), "open": sum(t.get("open") is True for t in tiles), "average_change": round(sum(changes) / len(changes), 3) if changes else None}
                result["data"] = {"watchlist": [{"symbol": str(t.get("symbol", "?"))[:20], "price": number(t.get("price")), "change": number(t.get("change")), "updated": number(t.get("at")), "open": t.get("open") is True} for t in tiles[:30]], "range": str(data.get("range", ""))[:20]}
                result.update(status="up", detail="Responding")
            elif ident == "nova":
                if not data.get("boot") or not data.get("name"): raise ValueError("Unexpected Nova status")
                result["metrics"] = {"uptime_seconds": max(0, time.time() - float(data["boot"]))}
                result["data"] = {"tts": bool(data.get("tts")), "stt": bool(data.get("stt"))}
                result.update(status="up", detail="Responding")
            else:
                if not isinstance(data.get("slots"), list): raise ValueError("Unexpected stream state")
                slots = [s for s in data["slots"] if isinstance(s, dict)]
                has_live = any(isinstance(s.get("live"), bool) for s in slots)
                result["metrics"] = {"filled": len(slots), "capacity": len(data["slots"]), "live": sum(s.get("live") is True for s in slots) if has_live else None, "topics": len(data.get("topics") or [])}
                result["data"] = {"auto": bool(data.get("auto")), "ai": bool(data.get("ai")), "choosing": bool(data.get("choosing")), "layout": str(data.get("layout", "grid"))[:30],
                    "slots": [{"index": i, "title": str(s.get("title") or "Untitled stream")[:120], "channel": str(s.get("channel") or s.get("place") or "")[:60], "live": s.get("live") if isinstance(s.get("live"), bool) else None, "audio": data.get("audio") == i} if isinstance(s, dict) else None for i, s in enumerate(data["slots"][:36])]}
                result.update(status="up", detail="Responding")
            result["latency_ms"] = latency
        except (httpx.HTTPError, ValueError, TypeError, KeyError) as e:
            result["error"] = f"{type(e).__name__}: {e}"[:160]
            return result

        # Optional statistics failing must not invent zero values or hide primary health.
        extra = {"newsmap": "/api/events?hours=24", "marketwall": "/api/extras", "nova": "/api/usage"}.get(ident)
        kept = self.slow_stats.get(ident) if ident in SLOW_STATS else None
        if kept and 0 <= time.monotonic() - kept[0] < SLOW_STATS[ident]:
            result["data"]["categories"], result["metrics"]["events_24h"] = kept[1]
        elif extra:
            try:
                more, _ = await self.read(client, base, extra, headers)
                if ident == "newsmap":
                    events = more.get("events")
                    if not isinstance(events, list): raise ValueError("Missing events")
                    categories = Counter(str(e.get("category") or "Other")[:40] for e in events if isinstance(e, dict))
                    result["data"]["categories"] = [{"label": k, "value": v} for k, v in categories.most_common(8)]
                    result["metrics"]["events_24h"] = len(events)
                    self.slow_stats[ident] = (time.monotonic(), (result["data"]["categories"], len(events)))
                elif ident == "marketwall":
                    breadth = more.get("breadth") or {}
                    result["metrics"].update(advancing=number(breadth.get("up")), declining=number(breadth.get("down")), breadth_total=number(breadth.get("of")))
                    result["data"]["sectors"] = [{"label": str(s.get("name", ""))[:50], "value": number(s.get("change"))} for s in (more.get("sectors") or []) if isinstance(s, dict)][:15]
                else:
                    today = more.get("today")
                    if not isinstance(today, dict): raise ValueError("Missing usage")
                    inp, out = number(today.get("input")), number(today.get("output"))
                    result["metrics"].update(calls_today=number(today.get("calls")), input_tokens_today=inp, output_tokens_today=out,
                        tokens_today=inp + out if inp is not None and out is not None else None)
            except (httpx.HTTPError, ValueError, TypeError, KeyError):
                result["data"]["stats_unavailable"] = True
        return result

    def _discord_env(self):
        return Path(self.cfg.get("discord_env") or Path(os.environ.get("LOCALAPPDATA", "")) / "waifu" / "discord.env")

    def _game_key(self):
        link = str(self.cfg.get("game_link") or "").strip()
        return (link, None) if link else ("", str(self._discord_env()), _mtime(self._discord_env()))

    def game_folder(self):
        """The game companion's control folder: game_link in the config, else DISCORD_GAME_LINK
        from the Discord bridge's settings. None when neither is set. The settings file is read
        again only when it changes."""
        key = self._game_key()
        if self._game is None or self._game[0] != key:
            self._game = (key, self._read_game_folder())
        return self._game[1]

    def _read_game_folder(self):
        folder = str(self.cfg.get("game_link") or "").strip()
        if not folder:
            env = self._discord_env()
            try:
                for line in env.read_text(encoding="utf-8-sig", errors="replace").splitlines():
                    key, _, value = line.partition("=")
                    if key.strip() == "DISCORD_GAME_LINK":
                        folder = value.strip().strip("\"'")
            except OSError:
                pass
        return Path(folder) if folder else None

    async def ask_game(self, port, token, commands):
        """Each command's answer (its JSON object) from one game companion instance, over the
        loopback address; None when it does not answer as expected."""
        reader, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), 2)
        try:
            async def line():
                raw = await asyncio.wait_for(reader.readline(), 2.5)
                if not raw:
                    raise ValueError("closed")
                return json.loads(raw)
            writer.write(f"HELLO {token}\n".encode())
            await writer.drain()
            if (await line()).get("hello") != "ok":
                return None
            answers = []
            for command in commands:
                writer.write(f"{command}\n".encode())
                await writer.drain()
                while True:
                    answer = await line()
                    if answer.get("end") is True:
                        answers.append(answer)
                        break
            return answers
        finally:
            writer.close()
            with suppress(Exception):
                await writer.wait_closed()

    async def game(self):
        """The game link: whether the companion runs and how its connection is. Never which
        server it is on."""
        result = dict(id="hytale", name="Hytale", status="down", latency_ms=None, metrics={}, detail="Not running", data={})
        folder = self.game_folder()
        if folder is None:
            result.update(detail="Not set up (game_link)", fault="unconfigured")   # nothing to repair
            return result
        result["checked"] = ("the game companion's control port (named in its control folder) must answer "
                             "and report a session that is playing on a server")
        found = []
        try:
            for entry in folder.glob("*.json"):
                with suppress(OSError, ValueError, TypeError, KeyError):
                    about = json.loads(entry.read_text(encoding="utf-8"))
                    found.append((int(about.get("started") or 0), int(about["port"]), str(about["token"])))
                    if isinstance(about.get("pid"), int):   # checked against the live process list before use
                        result.setdefault("pids", []).append({"pid": about["pid"], "started": int(about.get("started") or 0)})
        except OSError:
            return result
        result["ports"] = [port for _, port, _ in found]
        for _, port, token in sorted(found, reverse=True):
            start = time.monotonic()
            try:
                answers = await self.ask_game(port, token, ["sessions", "bridge online"])
            except (TimeoutError, OSError, ValueError):
                continue
            if not answers:
                continue
            latency = round((time.monotonic() - start) * 1000, 1)
            sessions = [s for s in (answers[0].get("sessions") or []) if isinstance(s, dict)]
            best = next((s for s in sessions if s.get("phase") == "PLAYING"), sessions[0] if sessions else None)
            online = None
            lines = answers[1].get("lines") or []
            if lines and isinstance(lines[0], str):
                head = lines[0].split(" ", 1)[0]
                online = int(head) if head.isdigit() else 0 if lines[0].startswith("Nobody") else None
            health = best.get("health") if best else None
            result.update(latency_ms=latency, data={"sessions": len(sessions)})
            result["metrics"] = {
                "mode": {"game": "in game", "kept": "kept", "headless": "headless"}.get(best.get("mode"), "-") if best else "-",
                "tps": number(best.get("tps")) if best else None,
                "online": online,
                "connected_seconds": number(best.get("seconds")) if best else None,
                "health_pct": round(health[0] / health[1] * 100) if isinstance(health, list) and len(health) == 2 and number(health[1]) else None,
            }
            if best and best.get("phase") == "PLAYING":
                result.update(status="up", detail="Connected")
            else:
                result.update(status="degraded", detail="Running, not on a server" if not sessions else "Joining", fault="disconnected")
                # The server dropped us (most often its own restart) and AutoReconnect is on it:
                # that heals by itself, so it is no fault unless it drags on.
                age = None if sessions else await asyncio.to_thread(reconnecting, folder.parent / "meridian-proxy.log")
                if age is not None and age < RECONNECT_GIVE_UP:
                    result.update(detail=f"Reconnecting ({round(age / 60)} min)", fault="recovering")
                elif not sessions and not await asyncio.to_thread(game_client_running):
                    # Proxy up, no session, game closed: the player stopped playing on purpose.
                    result.update(detail="Idle, game closed", fault="idle")
            return result
        # No companion answers and the game is closed: the player stopped both on purpose (a
        # meridian-proxy left alive may be an Orbi bot instance, which is not this service).
        if not await asyncio.to_thread(game_client_running):
            result.update(detail="Stopped, game closed", fault="idle")
        return result

    async def collect(self):
        async with self.lock:
            if self.latest and time.time() - self.latest["time"] < INTERVAL:
                return self.latest
            client = self.client()
            services = self.services()
            self.beat_at = time.monotonic()
            beat = asyncio.create_task(self.beat())
            try:
                apps = [await self.measured(client, s) for s in services]
            finally:
                beat.cancel()
            for app in apps:
                if app["id"] == "nova" and app["status"] == "up":
                    # her own figures, read in process after the timed looks (the first read runs git)
                    with suppress(Exception):
                        body = await asyncio.to_thread(own_health)
                        app["health"] = pick_health(body)
                        if "build" in app["health"]:
                            app["data"]["build"] = app["health"]["build"]
                        if isinstance(body.get("captcha"), dict):
                            app["data"]["captcha"] = body["captcha"]
            now = time.time()
            self.record(now, apps)
            if self.repair.opt["enabled"]:
                try:
                    await self.repair.observe(now, apps, {s["id"]: s for s in services})
                except Exception as e:   # the repairer must never cost a sample
                    print(f"[service repair] {type(e).__name__}: {e}")
                for app in apps:
                    app["repair"] = self.repair.snapshot(app["id"])
            try:   # phone alerts must never cost a sample either
                self.alerts.observe(now, apps, {s["id"]: s for s in services})
                self.alerts.tick()
                self.alerts.start_heartbeat(now, self.pings)
            except Exception as e:
                print(f"[phone alerts] {type(e).__name__}: {e}")
            self.latest = {"time": now, "apps": apps, "repair": self.repair.summary()}
            return self.latest

    async def run(self):
        self.load()
        saved, failed = time.monotonic(), None
        try:
            while True:
                start = time.monotonic()
                try:
                    await self.collect()
                    failed = None
                except Exception as e:   # A failed tick is a gap, never fabricated telemetry.
                    if failed != type(e):   # said once, not every 15 s; no ping goes out meanwhile (start_heartbeat)
                        print(f"[monitor] look failed: {type(e).__name__}: {e}", flush=True)
                    failed = type(e)
                if start - saved >= 60:
                    await asyncio.to_thread(self.save); saved = start
                await asyncio.sleep(max(.5, INTERVAL - (time.monotonic() - start)))
        finally:
            self.save()
            await self.close()


def make_router(cfg=None):
    global monitor
    cfg = cfg or {}
    remote = monitor_client.on(cfg)
    monitor = watched = monitor_client.Remote(cfg, Monitor(cfg, list_only=True)) if remote else Monitor(cfg)

    @asynccontextmanager
    async def lifespan(app):
        task = asyncio.create_task(watched.run())
        try: yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError): await task

    router = APIRouter(lifespan=lifespan)

    @router.get("/dashboard")
    async def page():
        return FileResponse(ROOT / "web/dashboard.html")

    @router.get("/research")
    async def research_page():
        return FileResponse(ROOT / "web/research.html")

    @router.get("/api/dashboard")
    async def api_snapshot():
        try:
            return await snapshot()
        except monitor_client.Silent as e:
            return JSONResponse({"error": str(e)}, status_code=503)

    @router.get("/api/monitor/own")
    async def own():
        """Her figures for nova-monitor (behind her local key like the rest of /api): the ones the monitor read in process."""
        return await asyncio.to_thread(own_health)

    return router


async def snapshot():
    """What /api/dashboard answers; also served, cleaned, on the status port (app/statuspage.py).
    The loop's last sample, without waiting: a sample under way holds the lock for as long as it takes
    (with a service down, the repairer's process scan made that 15-17 s, and status.spherein.space
    hung that long on load). Only when no sample is recent (STALE_OK) does the page take one itself."""
    if isinstance(monitor, monitor_client.Remote):
        return await monitor.dashboard()
    latest = monitor.latest
    if latest is None or time.time() - latest["time"] >= STALE_OK:
        latest = await monitor.collect()
    return {**latest, "series": monitor.series(), "interval": INTERVAL, "bucket_seconds": BUCKET, "window_seconds": WINDOW}
