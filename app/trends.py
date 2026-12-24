"""Trend alerts: early warnings for slow build-ups the down/up alerts cannot see.

A service can answer its health check every time while something behind it goes wrong:
the game panels' PostgreSQL write queue (sphere_pg) keeps growing while the database is
away, or starts dropping writes at its cap; Nova spools her writes to disk while hers is
down. Their /healthz says so in a "db" object, and the App Monitor (app/dashboard.py)
already has that answer: it keeps the few fields read here as app["health"], so this costs
no extra request. Nova's own figures are read in process.

Kept in memory only: a short history per service of

    backlog   db.pending (sphere_pg queue) or db.spooled (Nova's spool file), whichever is given
    dropped   db.dropped, a counter of writes given up (sphere_pg at its cap)
    db_up     db.up (true/false), or db.state ("up" true, "down" false; "off"/"starting" unknown)

A service gets one "trend" message when any of these holds, and one "back to normal" when
none has held for clear_seconds:

    backlog grew      over the last trend_minutes it never fell to 0 and rose by at least
                      trend_min_growth
    backlog high      it reached trend_backlog_max
    writes dropped    dropped went up at all (a lower figure is a restart: the new baseline)
    database away     db_up false for every look of the last trend_minutes

Settings, all optional, under "phone_alerts" in config.json (app/phone_alerts.py):

    trends               false switches these off (on by default)
    trend_minutes        the window, in minutes (10)
    trend_min_growth     how much the backlog must grow across the window (50)
    trend_backlog_max    a backlog this big is told at once (5000)
    trend_clear_seconds  how long nothing may hold before "back to normal" (120)

Restarts: sphere-metrics' /healthz lists the apps sphere-run restarted trend-many times (3+ exits in
10 minutes) under "flapping": [{"id", "restarts_10m", "last_code", "by"}]. Each such app gets one
"keeps restarting" message per episode and one "stable again" once it has been off that list for
clear_seconds. While no service reports the list (sphere-metrics down), episodes are left as they are.

The "skip" list and a service's "alert": false silence these too. Like the other alerts,
nothing here names a port, path or process: service names and figures only."""
import re
from collections import deque

DEFAULTS = {"trends": True, "trend_minutes": 10, "trend_min_growth": 50, "trend_backlog_max": 5000,
            "trend_clear_seconds": 120}
WHY = {"grew": "write backlog growing", "high": "write backlog high", "dropped": "writes dropped",
       "away": "database unreachable"}


def _count(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0 else None


def signals(health):
    """The figures this module watches, from the fields the monitor kept of a /healthz body:
    {"backlog", "dropped", "db_up"}, each None when the service does not report it."""
    db = (health or {}).get("db") if isinstance(health, dict) else None
    if not isinstance(db, dict):
        return {"backlog": None, "dropped": None, "db_up": None}
    backlog = _count(db.get("pending"))
    if backlog is None:
        backlog = _count(db.get("spooled"))
    if isinstance(db.get("up"), bool):
        up = db["up"]
    else:
        up = {"up": True, "down": False}.get(db.get("state"))
    return {"backlog": backlog, "dropped": _count(db.get("dropped")), "db_up": up}


def _flap(item):
    """One clean sphere-metrics "flapping" entry, or None."""
    if not isinstance(item, dict):
        return None
    ident, count, code = item.get("id"), item.get("restarts_10m"), item.get("last_code")
    if not isinstance(ident, str) or not re.fullmatch(r"[a-z0-9_-]{1,40}", ident) or _count(count) is None:
        return None
    return {"id": ident, "restarts_10m": int(count),
            "last_code": code if isinstance(code, int) and not isinstance(code, bool) else None,
            "by": item.get("by") if item.get("by") in ("exit", "health") else None}


def pick_health(body):
    """What the monitor keeps of a /healthz JSON body for this module and its page: the "db"
    figures and the build. Small, and never the whole body."""
    if not isinstance(body, dict):
        return {}
    kept = {}
    db = body.get("db")
    if isinstance(db, dict):
        kept["db"] = {k: db[k] for k in ("up", "state", "pending", "spooled", "dropped") if k in db
                      and (db[k] is None or isinstance(db[k], (bool, int, float, str)))}
    elif isinstance(db, bool):
        kept["db"] = {"up": db}
    flapping = body.get("flapping")
    if isinstance(flapping, list):
        kept["flapping"] = [f for f in (_flap(item) for item in flapping[:30]) if f]
    build = body.get("build")
    if isinstance(build, dict):
        commit = build.get("commit")
        kept["build"] = {"commit": commit[:10] if isinstance(commit, str) else None,
                         "dirty": build.get("dirty") if isinstance(build.get("dirty"), bool) else None}
    return kept


class Trends:
    def __init__(self, opt):
        self.opt = {**DEFAULTS, **{k: v for k, v in (opt or {}).items() if k in DEFAULTS}}
        self.history = {}   # service id -> deque of (time, backlog, db_up)
        self.dropped = {}   # service id -> last dropped figure
        self.episodes = {}  # service id -> {"name", "since", "reasons", "clear_since", "told"}
        self.flaps = {}     # app id (sphere-metrics target) -> {"since", "clear_since"}

    def num(self, key, low=0.0):
        try:
            return max(low, float(self.opt.get(key)))
        except (TypeError, ValueError):
            return max(low, float(DEFAULTS[key]))

    @property
    def on(self):
        return self.opt.get("trends") is not False

    def reasons(self, ident, now, sig):
        """Which signs hold for this service now, after adding this look to its history."""
        window = self.num("trend_minutes", 1) * 60
        rows = self.history.setdefault(ident, deque())
        rows.append((now, sig["backlog"], sig["db_up"]))
        while len(rows) > 1 and now - rows[1][0] >= window:
            rows.popleft()   # keeps one row at least a window old, when there is one
        found = []
        full = now - rows[0][0] >= window
        backlog = [b for _, b, _ in rows]
        if full and None not in backlog and min(backlog) > 0 and backlog[-1] - backlog[0] >= self.num("trend_min_growth", 1):
            found.append("grew")
        if sig["backlog"] is not None and sig["backlog"] >= self.num("trend_backlog_max", 1):
            found.append("high")
        if full and all(up is False for _, _, up in rows):
            found.append("away")
        last, dropped = self.dropped.get(ident), sig["dropped"]
        if dropped is not None:
            self.dropped[ident] = dropped
            if last is not None and dropped > last:
                found.append("dropped")
        return found

    def observe(self, now, apps, skipped=lambda app: False):
        """One look at every service. Returns the lines to send (the caller delivers them)."""
        if not self.on:
            return []
        lines, seen = [], set()
        flapping, reported = {}, False
        for app in apps:
            ident = app.get("id")
            if not ident:
                continue
            seen.add(ident)
            if skipped(app):
                self.forget(ident)
                continue
            listed = (app.get("health") or {}).get("flapping") if isinstance(app.get("health"), dict) else None
            if isinstance(listed, list):
                reported = True
                for item in listed:
                    if isinstance(item, dict) and item.get("id"):
                        flapping[item["id"]] = item
            sig = signals(app.get("health"))
            if sig == {"backlog": None, "dropped": None, "db_up": None}:
                # nothing reported (down, or not a service with these fields): no history, no verdict
                self.history.pop(ident, None)
                continue
            name = str(app.get("name") or ident)
            found = self.reasons(ident, now, sig)
            episode = self.episodes.get(ident)
            if found:
                if not episode:
                    episode = self.episodes[ident] = {"name": name, "since": now, "reasons": [], "told": False}
                episode["clear_since"] = None
                new = [r for r in found if r not in episode["reasons"]]
                episode["reasons"] += new
                if not episode["told"] or "dropped" in new:   # lost writes are news of their own
                    episode["told"] = True
                    lines.append(self.alert_line(name, found, sig))
            elif episode:
                episode["clear_since"] = episode.get("clear_since") or now
                if now - episode["clear_since"] >= self.num("trend_clear_seconds"):
                    del self.episodes[ident]
                    lines.append(f"**{name} is back to normal** (database writes)")
        for gone in [i for i in self.history if i not in seen]:
            self.forget(gone)
        if reported:
            lines += self.restarts(now, flapping, skipped)
        return lines

    def restarts(self, now, flapping, skipped):
        """Keeps-restarting / stable-again lines from the current "flapping" list."""
        lines = []
        for ident, item in flapping.items():
            if skipped({"id": ident}):
                self.flaps.pop(ident, None)
                continue
            episode = self.flaps.get(ident)
            if episode:
                episode["clear_since"] = None
                continue
            self.flaps[ident] = {"since": now, "clear_since": None}
            if item.get("by") == "health":
                why = "killed after failed health checks"
            elif item.get("last_code") is not None:
                why = f"last exit code {item['last_code']}"
            else:
                why = ""
            lines.append(f"**{ident} keeps restarting:** {int(item.get('restarts_10m') or 0)} restarts in 10 minutes"
                         + (f" ({why})" if why else ""))
        for ident in [i for i in self.flaps if i not in flapping]:
            episode = self.flaps[ident]
            episode["clear_since"] = episode.get("clear_since") or now
            if now - episode["clear_since"] >= self.num("trend_clear_seconds"):
                del self.flaps[ident]
                lines.append(f"**{ident} is stable again** (no more restarts)")
        return lines

    def forget(self, ident):
        self.history.pop(ident, None)
        self.dropped.pop(ident, None)
        self.episodes.pop(ident, None)

    def alert_line(self, name, found, sig):
        what = ", ".join(WHY[r] for r in found)
        figures = []
        if sig["backlog"] is not None:
            figures.append(f"backlog {int(sig['backlog'])}")
        if sig["dropped"] is not None and "dropped" in found:
            figures.append(f"dropped {int(sig['dropped'])} so far")
        if sig["db_up"] is False:
            figures.append(f"database away for at least {int(self.num('trend_minutes', 1))}m" if "away" in found
                           else "database away")
        return f"**{name} is degraded:** {what}" + (f" ({', '.join(figures)})" if figures else "")
