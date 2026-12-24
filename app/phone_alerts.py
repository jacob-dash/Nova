"""Phone alerts: the App Monitor's bad news, sent to the owner's Discord DM.

Every sample the App Monitor (app/dashboard.py) takes is handed to
Alerter.observe. A service that stays broken for "after_seconds" gets one
message, and one more if it then gets worse (unhealthy, later down); when it
passes its checks again it gets a last one, with how long it was out. What a
flap mute holds back is told when the mute ends, if it is still true, and a
message that could not be queued is sent later: silence has to mean that
everything is fine (tests/test_silence.py). Repair jobs (app/repair.py) are told the same way: sent, fixed, failed.
The messages go through app/discord_outbox.py, so they reach the phone even
when nobody is at the desk, which is the point: Nova's spoken news waits for
the user, these do not.

Settings, all optional, under "phone_alerts" in config.json:

    enabled            false switches it off (on by default)
    after_seconds      how long a service must stay broken before a message (60)
    skip               service ids never alerted on, e.g. desktop apps the user
                       closes on purpose; a service can also say "alert": false
    critical           ids that still alert during quiet hours (default: auth,
                       nova, newsmap: the gateway every site goes through, and
                       the two things that carry everything else)
    quiet_hours        "HH:MM-HH:MM" in local time, e.g. "00:30-08:00". Other
                       news is held and sent as one digest when it ends
    max_per_hour       messages about one service per hour before it is called
                       flapping and muted for the rest of that hour (6)
    repairs            false leaves repair jobs out (on by default)
    heartbeat_url      an https URL pinged every "heartbeat_seconds" (60), for an
                       outside watcher such as healthchecks.io that alerts when
                       the pings stop: the one thing this PC cannot report is
                       itself being off. Held while alerts cannot reach the
                       owner (app/bridge_watch.py)
    trends, trend_*    early warnings from the figures services report in their
                       /healthz (database write backlog, dropped writes, database
                       away): see app/trends.py

Nothing here names a port, path, process or log line: service names and states only."""
import asyncio
import json
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from . import discord_outbox
from .sphere_kit import write_json
from .trends import DEFAULTS as TREND_DEFAULTS, Trends

DEFAULTS = {
    "enabled": True, "after_seconds": 60, "skip": [], "critical": ["auth", "nova", "newsmap"],
    "quiet_hours": "", "max_per_hour": 6, "repairs": True, "heartbeat_url": "", "heartbeat_seconds": 60,
    "startup_grace_seconds": 90, **TREND_DEFAULTS,
}
OK_FAULTS = ("unconfigured", "recovering", "idle")   # the monitor's own "nothing wrong" notes
RANK = {"": 0, "unhealthy": 1, "down": 2}   # a fault is news when it is worse than what was told
GROUP = 3            # this many going down in one look is one outage, told as one


def _clock(text):
    try:
        hour, minute = (int(x) for x in str(text).strip().split(":"))
        if 0 <= hour < 24 and 0 <= minute < 60:
            return hour * 60 + minute
    except ValueError:
        pass
    return None


def quiet_window(spec):
    """(start minute, end minute) of the day, or None when unset or unreadable."""
    if not isinstance(spec, str) or "-" not in spec:
        return None
    start, end = (_clock(part) for part in spec.split("-", 1))
    return (start, end) if start is not None and end is not None and start != end else None


def in_window(window, minute) -> bool:
    if not window:
        return False
    start, end = window
    return start <= minute < end if start < end else minute >= start or minute < end


def fault_of(app):
    """"down", "unhealthy" or None (fine, or nothing to say about it)."""
    status = app.get("status")
    if status in ("up", "unknown") or app.get("fault") in OK_FAULTS:
        return None
    return "unhealthy" if status == "degraded" else "down"


def span(seconds) -> str:
    seconds = max(0, int(seconds))
    if seconds < 90:
        return f"{seconds}s"
    minutes = round(seconds / 60)
    if minutes < 90:
        return f"{minutes}m"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes}m" if minutes else f"{hours}h"


class Alerter:
    def __init__(self, cfg, path, *, send=None, clock=time.time, local_minute=None, bridge=None):
        raw = cfg.get("phone_alerts")
        self.opt = {**DEFAULTS, **(raw if isinstance(raw, dict) else {} if raw is None else {"enabled": bool(raw)})}
        self.opt["enabled"] = self.opt["enabled"] is not False
        self.path, self.clock = Path(path), clock
        # False when the message could not be queued; it is then kept and tried again (tick).
        self._send = send or (lambda text, kind: discord_outbox.post(text, kind) is not None)
        self._minute = local_minute or (lambda: (lambda t: t.hour * 60 + t.minute)(datetime.now()))
        self.boot = clock()
        # service id -> {"fault", "since", "fault_since" (this fault), "told" (the worst fault told, "" for none), "name"}
        self.track = {}
        self.sent = {}        # service id -> times of recent messages, for the flap limit
        self.muted = {}       # service id -> muted until
        self.settled = {}     # service id -> {"name", "since"}: up again during its mute, not told yet
        self.held = []        # lines kept back during quiet hours
        self.unsent = []      # messages that could not be queued: [text, kind]
        self.pinged = 0.0
        self.bridge = bridge  # a bridge_watch.BridgeWatch, or None
        self.trends = Trends(self.opt)   # in memory only: a restart starts its windows again
        self.load()

    # ---------------------------------------------------------------- state ----
    def num(self, key, low=0.0) -> float:
        try:
            return max(low, float(self.opt.get(key)))
        except (TypeError, ValueError):
            return max(low, float(DEFAULTS[key]))

    def load(self):
        """Only services already alerted on are kept across a restart, so the
        recovery message still comes, and the mutes with what they hold back."""
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8"))
            for ident, track in (saved.get("told") or {}).items():
                if isinstance(track, dict) and track.get("told"):
                    fault, since = str(track.get("fault") or "down"), float(track.get("since") or 0)
                    told = track["told"] if track["told"] in RANK else fault   # true in files from before 2026-12-24
                    self.track[ident] = {"fault": fault, "since": since, "told": told, "name": str(track.get("name") or ident),
                                         "fault_since": float(track.get("fault_since") or since)}
            self.held = [str(x) for x in saved.get("held") or []][-50:]
            self.unsent = [[str(text), str(kind)] for text, kind in saved.get("unsent") or []][-50:]
            self.muted = {str(i): float(t) for i, t in (saved.get("muted") or {}).items()}
            self.settled = {str(i): {"name": str(s["name"]), "since": float(s["since"])}
                            for i, s in (saved.get("settled") or {}).items()}
            if self.bridge:
                self.bridge.told = saved.get("backup_bridge") is True
        except (OSError, ValueError, TypeError, AttributeError, KeyError):
            pass

    def save(self):
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            told = {i: t for i, t in self.track.items() if t.get("told")}
            write_json(self.path, {"told": told, "held": self.held[-50:], "unsent": self.unsent[-50:],
                                   "muted": self.muted, "settled": self.settled,
                                   "backup_bridge": bool(self.bridge and self.bridge.told)})
        except OSError:
            pass

    # ------------------------------------------------------------- deciding ----
    def skipped(self, app, service) -> bool:
        return app["id"] in (self.opt.get("skip") or []) or (service or {}).get("alert") is False

    def quiet(self) -> bool:
        return in_window(quiet_window(self.opt.get("quiet_hours")), self._minute())

    def allowed(self, ident, now) -> bool:
        """The flap limit: False (and one muting message) once a service has had its share this hour."""
        if self.muted.get(ident, 0) > now:
            return False
        recent = [t for t in self.sent.get(ident, []) if now - t < 3600]
        self.sent[ident] = recent
        return len(recent) < self.num("max_per_hour", 1)

    def observe(self, now, apps, services=None):
        """One look at every service. Returns the lines sent (or held), for tests."""
        if not self.opt["enabled"]:
            return []
        services = services or {}
        down, up = [], []
        changed = False
        late = now - self.boot < self.num("startup_grace_seconds")
        for ident in [i for i, until in self.muted.items() if until <= now]:   # the mute is over
            del self.muted[ident]
            self.sent.pop(ident, None)
            changed = True
        for app in apps:
            ident = app["id"]
            if self.skipped(app, services.get(ident)):
                self.settled.pop(ident, None)
                if self.track.pop(ident, None):
                    changed = True
                continue
            fault, track = fault_of(app), self.track.get(ident)
            name = str(app.get("name") or ident)
            if fault:
                if not track:
                    track = self.track[ident] = {"fault": fault, "since": now, "fault_since": now, "told": "", "name": name}
                if track["fault"] != fault:
                    track.update(fault=fault, fault_since=now)
                # A first message waits for the trouble to last, a second one for the worse state to last.
                since = track["fault_since"] if track["told"] else track["since"]
                if (RANK[fault] > RANK[track["told"]] and not late and now - since >= self.num("after_seconds")
                        and self.allowed(ident, now)):   # held back by the flap limit: not told, so told later
                    down.append((ident, name, ("now " if track["told"] else "") + fault, now - since))
                    track["told"], changed = fault, True
                    self.settled.pop(ident, None)
            elif track:
                del self.track[ident]
                changed = True
                if self.muted.get(ident, 0) > now or (ident in self.settled and not track["told"]):
                    self.settled[ident] = {"name": name, "since": now}
                elif track["told"]:
                    up.append((ident, name, now - track["since"]))
            elif (ident in self.settled and ident not in self.muted
                    and now - self.settled[ident]["since"] >= self.num("after_seconds")):
                settled, changed = self.settled.pop(ident), True
                up.append((ident, name, settled["since"] - now))   # negative: up for that long already
        lines = self.compose(now, down, up)
        if changed and not lines:   # with lines, deliver has saved them together with what is told by now
            self.save()
        trend = self.trends.observe(now, apps, lambda app: self.skipped(app, services.get(app["id"])))
        self.deliver(trend, kind="trend")
        route = self.bridge.observe(now) if self.bridge else []
        self.deliver(route, kind="bridge")
        return lines + trend + route

    def compose(self, now, down, up):
        lines, critical = [], set(self.opt.get("critical") or [])
        urgent = False
        if len(down) >= GROUP:
            names = ", ".join(name for _, name, _, _ in down)
            lines.append(f"**{len(down)} services down at once:** {names}. "
                         "Likely the PC, its network, the tunnel or the auth gateway rather than each app.")
            urgent = True
            for ident, *_ in down:
                self.sent.setdefault(ident, []).append(now)
        else:
            for ident, name, fault, lasted in down:
                self.sent.setdefault(ident, []).append(now)
                lines.append(f"**{name} is {fault}** (for {span(lasted)})")
                urgent = urgent or ident in critical
                self._flap_check(ident, name, now, lines)
        for ident, name, lasted in up:
            lines.append(f"**{name} is back up** after {span(lasted)}" if lasted >= 0
                         else f"**{name} has settled:** up for {span(-lasted)} without a break")
        self.deliver(lines, urgent=urgent, kind="alert")
        return lines

    def _flap_check(self, ident, name, now, lines):
        if len(self.sent.get(ident, [])) >= self.num("max_per_hour", 1):
            self.muted[ident] = now + 3600
            lines.append(f"**{name} keeps going up and down.** No more messages about it for an hour, "
                         "then how it stands.")

    def deliver(self, lines, *, urgent=False, kind="alert"):
        if not lines:
            return
        stamp = discord_outbox.when(self.clock())
        if self.quiet() and not urgent:
            self.held += [f"{stamp} {line}" for line in lines]
            self.save()
            return
        text = "\n".join(lines)
        if self.held and not self.quiet():
            text = self.flush_text() + "\n\n" + text
        self.post(text, kind)

    def post(self, text, kind):
        """Queue one message. It is saved first, in one write with the state that calls it told, and taken out once
        queued: dying in between repeats it at worst, and never loses it. One that could not be queued (disk full,
        folder locked) waits for tick."""
        entry = [text, kind]
        self.unsent.append(entry)
        self.save()
        if self._send(text, kind) is not False:
            self.unsent = [e for e in self.unsent if e is not entry]
            self.save()

    def flush_text(self) -> str:
        held, self.held = self.held, []   # saved by post, together with the message they are now in
        return "**While quiet hours were on:**\n" + "\n".join(held[-25:]) + (
            f"\n(and {len(held) - 25} earlier)" if len(held) > 25 else "")

    def tick(self):
        """Called every sample: what could not be queued before, and the quiet-hours digest once they are over."""
        if not self.opt["enabled"]:
            return
        waiting = self.unsent
        if waiting:
            self.unsent = [[text, kind] for text, kind in waiting if self._send(text, kind) is False]
            self.save()
        if self.held and not self.quiet():
            self.post(self.flush_text(), "digest")

    # -------------------------------------------------------------- repairs ----
    def repair_event(self, kind, job, text, summary=""):
        if not self.opt["enabled"] or self.opt.get("repairs") is False:
            return
        name = str(job.get("name") or job.get("service") or "a service")
        if kind == "dispatched":
            line = f"**Repair started: {name}.** A repair agent was sent to T3 Code (job {job.get('id')})."
        elif kind == "fixed":
            line = f"**Repaired: {name}** (job {job.get('id')})."
        else:
            line = f"**Repair failed: {name}** (job {job.get('id')}). {text}"
        if summary and kind != "dispatched":
            words = " ".join(str(summary).split())
            line += f"\n> {words[:600]}{'...' if len(words) > 600 else ''}"
        self.deliver([line], urgent=job.get("service") in set(self.opt.get("critical") or []), kind="repair")

    # ------------------------------------------------------------ heartbeat ----
    def heartbeat_due(self, now) -> str | None:
        url = str(self.opt.get("heartbeat_url") or "").strip()
        if not self.opt["enabled"] or not url or now - self.pinged < self.num("heartbeat_seconds", 15):
            return None
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname:
            return None
        if self.bridge and self.bridge.blocked(now):
            return None   # nothing here can reach the owner: let the outside watcher do it
        self.pinged = now
        return url

    def start_heartbeat(self, now, tasks: set):
        """Ping the outside watcher when due. Fire and forget, so a slow ping never delays a sample."""
        url = self.heartbeat_due(now)
        if not url:
            return

        async def ping():
            import httpx
            try:
                async with httpx.AsyncClient(follow_redirects=True, timeout=10) as client:
                    await client.get(url)
            except Exception as e:   # the internet is down: exactly what the outside watcher is for
                print(f"[phone alerts] heartbeat failed: {type(e).__name__}")
        task = asyncio.create_task(ping())
        tasks.add(task)
        task.add_done_callback(tasks.discard)
