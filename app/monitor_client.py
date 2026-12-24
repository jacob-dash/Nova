"""Nova's side of nova-monitor (docs/monitor.md): what her tools and pages ask it, and the watch on it.

With "monitor_service": {"enabled": true} in config.json the App Monitor is a process of its own. app/dashboard.py then
makes a Remote instead of its Monitor: the same questions, answered over loopback. She sends no service alerts herself,
except the one the monitor cannot send: that it is silent."""
import asyncio
import http.client
import json
import time
from pathlib import Path

from . import discord_outbox, local_token, pcs
from .sphere_kit import read_json, write_json

PORT = 8784
WAIT = 5.0             # seconds for an answer; it answers from memory
CHECK_SECONDS = 30
LOOK_AGE = 180         # a last look older than this is none
SILENT_AFTER = 180     # the keeper restarts it well within this
TELL_AGAIN = 1800      # one that comes and goes is told once in this time


class Silent(RuntimeError):
    """The monitor did not answer; the words can be shown."""


def settings(cfg) -> dict:
    conf = (cfg or {}).get("monitor_service")
    return conf if isinstance(conf, dict) else {}


def on(cfg) -> bool:
    return settings(cfg).get("enabled") is True


def port(cfg) -> int:
    try:
        return int(settings(cfg).get("port") or PORT)
    except (TypeError, ValueError):
        return PORT


def fetch(where, method, path, body=None, headers=None, key=True):
    """One request: (status, headers with lower-case names, body). OSError or HTTPException when it is not there."""
    link = http.client.HTTPConnection("127.0.0.1", where, timeout=WAIT)
    try:
        head = dict(headers or {})
        if key:
            try:
                head[local_token.HEADER] = local_token.TOKEN_FILE.read_text(encoding="utf-8-sig").strip()
            except OSError:
                pass   # answered 403
        link.request(method, path, body=body, headers=head)
        r = link.getresponse()
        return r.status, {k.lower(): v for k, v in r.getheaders()}, r.read()
    finally:
        link.close()


class Repairs:
    """The monitor's repairer as plugins/service_repair.py uses one. What it reads comes from the last refresh()."""
    remote = True

    def __init__(self, owner):
        self.owner = owner
        self.opt = {"enabled": True}   # until the monitor has said otherwise
        self.kept = {}

    def refresh(self):
        self._take(self.owner.ask("GET", "/api/repair"))

    def _take(self, report):
        self.kept = report
        self.opt["enabled"] = bool(self.summary().get("enabled"))

    def summary(self) -> dict:
        return self.kept.get("summary") or {}

    def untold(self) -> list:
        return self.kept.get("events") or []

    def told(self, ids):
        self._take(self.owner.ask("POST", "/api/repair/told", {"ids": sorted(ids)}))

    def pause(self, service=None, minutes=None, on=True):
        self._take(self.owner.ask("POST", "/api/repair/pause", {"service": service, "minutes": minutes, "on": bool(on)}))

    def paused(self, service, now) -> bool:
        until = (self.kept.get("paused_services") or {}).get(service)
        return bool(self.summary().get("paused")) or until == -1 or (isinstance(until, (int, float)) and until > now)

    def snapshot(self, ident) -> dict:
        app = next((a for a in self.owner.apps if a["id"] == ident), {})
        return {"fault": None, "streak": 0, "hold": None, "job": None, "last": None, **(app.get("repair") or {})}


class Remote:
    """nova-monitor, with the parts of dashboard.Monitor that her tools use."""

    def __init__(self, cfg, listing, state=None, post=None, clock=time.time):
        self.cfg = cfg
        self.port = port(cfg)
        self.listing = listing         # a dashboard.Monitor that only reads the service list
        self.repair = Repairs(self)
        self.apps = []
        self.path = Path(state) if state else Path(__file__).resolve().parent.parent / "data" / "monitor-silent.json"
        self.post = post or (lambda text: discord_outbox.post(text, kind="alert"))
        self.clock = clock
        self.since = None              # silent since

    def services(self) -> list:
        return self.listing.services()

    def ask(self, method, path, body=None):
        try:
            status, _, raw = fetch(self.port, method, path, json.dumps(body) if body is not None else None,
                                   {"Content-Type": "application/json"} if body is not None else None)
            answer = json.loads(raw)
        except (OSError, http.client.HTTPException, ValueError):
            raise Silent("The App Monitor is not answering, so the state of the services is not known.") from None
        if status != 200:
            raise Silent("The App Monitor is running but gave no answer to that.")
        return answer

    async def collect(self) -> dict:
        """The last look, without the day's history."""
        latest = await asyncio.to_thread(self.ask, "GET", "/api/apps")
        self.apps = latest["apps"]
        return latest

    async def dashboard(self) -> dict:
        return await asyncio.to_thread(self.ask, "GET", "/api/dashboard")

    # ---- the watch on it

    def watching(self) -> bool:
        """Whether it is there, live and getting its looks done. One that waits for the status port watches nothing."""
        try:
            status, _, raw = fetch(self.port, "GET", "/healthz", key=False)
            said = json.loads(raw)
            return status == 200 and said.get("role") == "live" and abs(self.clock() - (said.get("last_look") or 0)) < LOOK_AGE
        except (OSError, http.client.HTTPException, ValueError, AttributeError, TypeError):
            return False

    def tick(self, watching=None):
        """One check; sends at most one message."""
        ok, now = self.watching() if watching is None else watching, self.clock()
        kept = read_json(self.path, None)
        kept = kept if isinstance(kept, dict) else {}
        if ok:
            self.since = None
            if kept.get("open") and self.post("**The App Monitor is watching again.** Alerts and the status page are back.") is not None:
                write_json(self.path, {"told": kept.get("told")})
            return
        self.since = self.since if self.since is not None else now
        last = kept.get("told") if isinstance(kept.get("told"), (int, float)) else 0
        if now - self.since < SILENT_AFTER or kept.get("open") or 0 <= now - last < TELL_AGAIN:
            return
        if self.post("**The App Monitor is silent.** Until it is back nothing watches the services, so no alert does "
                     "not mean that all is well.") is not None:
            write_json(self.path, {"told": now, "open": True})

    async def run(self):
        while True:
            await asyncio.sleep(CHECK_SECONDS)
            try:
                await asyncio.to_thread(self.tick)
            except Exception as e:
                print(f"[monitor client] {type(e).__name__}: {e}", flush=True)


def hold(door):
    """A second handle on her listening status port, kept until her process ends. The port is the lock between her
    monitor and nova-monitor, and uvicorn closes its own handle before her monitor's last look has been saved."""
    global _held
    _held = door.dup() if door is not None else None
    return _held


_held = None


def front(cfg, app, status, local_ok):
    """Her server with the status page in front: status.wrap (app/statuspage.py) while she monitors; with
    "monitor_service" on, her own ports pass /status on to nova-monitor, which holds the status port."""
    if not on(cfg):
        return status.wrap(app, local_ok=local_ok)

    async def asgi(scope, receive, send):
        if scope["type"] == "http" and status.local(scope.get("path") or "") and local_ok(scope):
            return await relay(cfg, scope, receive, send, pcs.MAX_BODY)
        return await app(scope, receive, send)
    return asgi


async def relay(cfg, scope, receive, send, limit):
    """A /status request on her own ports, answered by the monitor."""
    body, more = b"", True
    while more and len(body) <= limit:
        message = await receive()
        if message["type"] != "http.request":
            break
        body += message.get("body", b"")
        more = message.get("more_body", False)
    given = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope.get("headers") or []
             if k in (b"accept-encoding", b"if-none-match", b"content-type", b"authorization")}
    query = scope.get("query_string") or b""
    path = (scope.get("raw_path") or scope["path"].encode()).split(b"?")[0].decode("latin-1") + ("?" + query.decode("latin-1") if query else "")
    try:
        status, headers, raw = await asyncio.to_thread(fetch, port(cfg), scope["method"], path, body or None, given, False)
    except (OSError, http.client.HTTPException, ValueError):
        status, headers, raw = 503, {"content-type": "text/plain; charset=utf-8"}, b"The App Monitor is not answering."
    drop = ("connection", "transfer-encoding", "keep-alive", "date", "server")
    if scope["method"] != "HEAD":
        headers["content-length"] = str(len(raw))
    await send({"type": "http.response.start", "status": status,
                "headers": [(k.encode("latin-1"), v.encode("latin-1")) for k, v in headers.items() if k not in drop]})
    await send({"type": "http.response.body", "body": raw})
