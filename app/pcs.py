"""Other PCs: the machines the owner remotes into that run part of the Sphere stack.

Each one runs the small reporter in pc-report/ (a scheduled PowerShell script). Once a minute it posts
its whole-machine figures to status.spherein.space at REPORT, signed with a sphere API key the owner made
in the portal. Nothing is opened on those PCs and nothing here reaches out to them.

What a report may hold is an allowlist (parse): a short label the owner chose, CPU %, memory used and
total, per GPU its load and video memory, per fixed drive its letter, free and total space, uptime.
No process names, user names, host names or addresses are taken: the label is the only text, and the
whole thing is public on the status page (the owner's call, 2026-12-21).

The board keeps the last report per PC and 5-minute averages for 24 h (data/pcs.json, written at most
once a minute). Every PC it has heard from in the last forget_days is a service of the App Monitor
("pc-<label>", kind "pc", see check): down when it has not reported for stale_seconds, degraded when a
drive is under low_disk_percent free. Phone alerts (app/phone_alerts.py) then DM the owner about those
like any other service; high CPU or memory alone is normal on these PCs and is never a fault.

config.json "pc_reports": enabled, stale_seconds, low_disk_percent, forget_days, public (false: the
status page leaves them out), key_check_url / key_check_host (where a key is checked: the gateway's own
API, /v1/me, as sphere MCP does).
"""
import asyncio
import hashlib
import json
import math
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

from .sphere_kit import write_json

ROOT = Path(__file__).resolve().parent.parent
REPORT = "/status/api/pcs/report"   # where the reporters post (status port, see statuspage.py)
PREFIX = "pc-"                      # their service ids
DEFAULTS = {"enabled": True, "stale_seconds": 180, "low_disk_percent": 10, "forget_days": 7, "public": True,
            "key_check_url": "http://127.0.0.1:8700", "key_check_host": "api.spherein.space"}
BUCKET = 300
WINDOW = 24 * 3600
MAX_BODY = 8192          # a report is a few hundred bytes
MAX_PCS = 16             # a new label past this many is refused
MAX_GPUS = 4
MAX_DISKS = 12
PER_MINUTE = 6           # reports a key may send a minute (the reporter sends one)
KEY_OK_TTL = 300         # a key the gateway accepted is believed this long; a refused one 30 s
KEY_NO_TTL = 30
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,23}")
DRIVE = re.compile(r"[A-Z]")
KEY = re.compile(r"[A-Za-z0-9_\-.]{16,200}")
ID = re.compile(PREFIX + r"[a-z0-9][a-z0-9-]{0,23}")


def is_pc(ident):
    return isinstance(ident, str) and bool(ID.fullmatch(ident))


def ident_of(label):
    return PREFIX + (re.sub(r"[^a-z0-9]+", "-", label.lower()).strip("-")[:24] or "pc")


def _num(v, low=0.0, high=math.inf):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not low <= v <= high:
        raise ValueError("a figure is missing or out of range")
    return float(v)


def _opt(v, low=0.0, high=math.inf):
    return None if v is None else _num(v, low, high)


def parse(body):
    """A report from its JSON text, every field checked; ValueError for anything else."""
    try:
        raw = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        raise ValueError("not JSON")
    if not isinstance(raw, dict):
        raise ValueError("not an object")
    label = raw.get("label")
    if not isinstance(label, str) or not LABEL.fullmatch(label.strip()):
        raise ValueError("label: 1-24 letters, digits, space, dot, dash or underscore")
    mem_total = _num(raw.get("mem_total_mb"), 1, 1 << 24)
    out = {"label": label.strip(), "cpu_percent": _num(raw.get("cpu_percent"), 0, 100),
           "mem_used_mb": min(_num(raw.get("mem_used_mb"), 0, 1 << 24), mem_total), "mem_total_mb": mem_total,
           "cores": _opt(raw.get("cores"), 1, 1024), "uptime_seconds": _opt(raw.get("uptime_seconds"), 0, 1e9)}
    gpus = raw.get("gpus") or []
    disks = raw.get("disks") or []
    if not isinstance(gpus, list) or not isinstance(disks, list) or len(gpus) > MAX_GPUS or len(disks) > MAX_DISKS:
        raise ValueError("gpus / disks: short lists")
    out["gpus"] = []
    for g in gpus:
        if not isinstance(g, dict):
            raise ValueError("a gpu is not an object")
        total = _opt(g.get("vram_total_mb"), 0, 1 << 20)
        used = _opt(g.get("vram_used_mb"), 0, 1 << 20)
        out["gpus"].append({"util_percent": _opt(g.get("util_percent"), 0, 100),
                            "vram_used_mb": min(used, total) if used is not None and total else used,
                            "vram_total_mb": total})
    out["disks"] = []
    for d in disks:
        if not isinstance(d, dict) or not isinstance(d.get("drive"), str) or not DRIVE.fullmatch(d["drive"]):
            raise ValueError("a disk needs its drive letter")
        total = _num(d.get("total_mb"), 1, 1 << 32)
        out["disks"].append({"drive": d["drive"], "free_mb": min(_num(d.get("free_mb"), 0, 1 << 32), total),
                             "total_mb": total})
    return out


class Board:
    def __init__(self, cfg, path=None, clock=time.time):
        given = cfg.get("pc_reports") if isinstance(cfg, dict) else None
        self.opt = {**DEFAULTS, **(given if isinstance(given, dict) else {})}
        # NOVA_PCS_FILE (the tests set it empty: kept in memory only, never in Nova's data folder)
        given = path or (cfg or {}).get("pc_reports_state") or os.environ.get("NOVA_PCS_FILE")
        self.path = None if given == "" else Path(given or ROOT / "data" / "pcs.json")
        self.clock = clock
        self.latest = {}    # id -> {"at": time, **report}
        self.buckets = {}   # bucket start -> {id: [n, cpu sum, mem used sum, mem total, gpu sum, gpu n]}
        self.keys = {}      # sha256 of a key -> (ok, until)
        self.calls = {}     # sha256 of a key -> [times of its last reports]
        self.saved = 0.0
        self.dirty = False
        self.load()

    def num(self, key, low=0.0):
        try:
            v = float(self.opt.get(key))
            return v if math.isfinite(v) and v >= low else float(DEFAULTS[key])
        except (TypeError, ValueError):
            return float(DEFAULTS[key])

    @property
    def enabled(self):
        return self.opt.get("enabled") is not False

    @property
    def public(self):
        return self.enabled and self.opt.get("public") is not False

    # ---- state ----
    def load(self):
        if self.path is None:
            return
        try:
            saved = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        try:
            cutoff = self.clock() - WINDOW - BUCKET
            for ident, row in (saved.get("latest") or {}).items():
                if is_pc(ident) and isinstance(row, dict) and isinstance(row.get("at"), (int, float)):
                    report = parse(json.dumps({k: v for k, v in row.items() if k != "at"}))
                    self.latest[ident] = {"at": float(row["at"]), **report}
            for start, rows in (saved.get("buckets") or {}).items():
                if int(start) > cutoff and isinstance(rows, dict):
                    self.buckets[int(start)] = {i: [float(x) for x in r][:6] for i, r in rows.items()
                                                if is_pc(i) and isinstance(r, list) and len(r) == 6}
        except (ValueError, TypeError, AttributeError):
            self.latest, self.buckets = {}, {}

    def save(self, force=False):
        now = self.clock()
        if self.path is None or not self.dirty or (not force and now - self.saved < 60):
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            write_json(self.path, {"latest": self.latest, "buckets": self.buckets})
            self.saved, self.dirty = now, False
        except OSError:
            pass

    # ---- reports ----
    def accept(self, report, now=None):
        """Keeps one parsed report; returns its PC's id, or None when the board is full."""
        now = self.clock() if now is None else now
        self.forget(now)
        ident = ident_of(report["label"])
        if ident not in self.latest and len(self.latest) >= MAX_PCS:
            return None
        self.latest[ident] = {"at": now, **report}
        row = self.buckets.setdefault(int(now // BUCKET * BUCKET), {}).setdefault(ident, [0, 0.0, 0.0, 0.0, 0.0, 0])
        row[0] += 1
        row[1] += report["cpu_percent"]
        row[2] += report["mem_used_mb"]
        row[3] = report["mem_total_mb"]
        loads = [g["util_percent"] for g in report["gpus"] if g["util_percent"] is not None]
        if loads:
            row[4] += sum(loads) / len(loads)
            row[5] += 1
        for old in [k for k in self.buckets if k <= now - WINDOW - BUCKET]:
            del self.buckets[old]
        self.dirty = True
        self.save()
        return ident

    def forget(self, now):
        gone = [i for i, r in self.latest.items() if now - r["at"] > self.num("forget_days") * 86400]
        for ident in gone:
            del self.latest[ident]
            self.dirty = True

    def known(self):
        """((id, label), ...) of every PC still remembered, in label order."""
        self.forget(self.clock())
        return tuple(sorted(((i, r["label"]) for i, r in self.latest.items()), key=lambda x: x[1].lower()))

    # ---- the App Monitor ----
    def check(self, service):
        """The service "pc-..." as the App Monitor shows it. Details are fixed phrases (statuspage DETAILS)."""
        ident = service["id"]
        result = dict(id=ident, name=service.get("name") or ident, status="down", latency_ms=None, metrics={},
                      detail="Not reporting", data={}, checked="its reporter's last post (pc-report)")
        row = self.latest.get(ident)
        if row is None:
            return result
        age = self.clock() - row["at"]
        result["metrics"] = {"report_age_seconds": round(age), "cpu_percent": row["cpu_percent"],
                             "mem_used_mb": row["mem_used_mb"], "mem_total_mb": row["mem_total_mb"]}
        if age > self.num("stale_seconds", 30):
            return result
        low = [d["drive"] for d in row["disks"] if d["free_mb"] / d["total_mb"] * 100 < self.num("low_disk_percent")]
        result["data"] = {"low_disks": low}
        if low:
            result.update(status="degraded", detail="Low disk space")
        else:
            result.update(status="up", detail="Reporting")
        return result

    # ---- the status page ----
    def view(self):
        """What the status page's Other PCs panel draws: per PC its latest figures and its 24 h of
        5-minute rows [time, CPU %, memory used MB, GPU %], plus the totals of the PCs reporting now."""
        now = self.clock()
        stale = self.num("stale_seconds", 30)
        pcs, total = [], {"cpu_cores_busy": 0.0, "cores": 0.0, "mem_used_mb": 0.0, "mem_total_mb": 0.0,
                          "vram_used_mb": 0.0, "vram_total_mb": 0.0, "disk_free_mb": 0.0, "disk_total_mb": 0.0,
                          "reporting": 0}
        for ident, label in self.known():
            r = self.latest[ident]
            fresh = now - r["at"] <= stale
            rows = []
            for start in sorted(self.buckets):
                b = self.buckets[start].get(ident)
                if b and b[0]:
                    rows.append([start, round(b[1] / b[0], 2), round(b[2] / b[0], 1),
                                 round(b[4] / b[5], 1) if b[5] else None])
            gpus = [g for g in r["gpus"]]
            pcs.append({"id": ident, "name": label, "fresh": fresh, "age_seconds": round(now - r["at"]),
                        "cpu_percent": r["cpu_percent"], "cores": r["cores"], "mem_used_mb": r["mem_used_mb"],
                        "mem_total_mb": r["mem_total_mb"], "gpus": gpus, "disks": r["disks"],
                        "uptime_seconds": r["uptime_seconds"], "rows": rows})
            if fresh:
                total["reporting"] += 1
                if r["cores"]:
                    total["cores"] += r["cores"]
                    total["cpu_cores_busy"] += r["cpu_percent"] / 100 * r["cores"]
                total["mem_used_mb"] += r["mem_used_mb"]
                total["mem_total_mb"] += r["mem_total_mb"]
                for g in gpus:
                    total["vram_used_mb"] += g["vram_used_mb"] or 0
                    total["vram_total_mb"] += g["vram_total_mb"] or 0
                for d in r["disks"]:
                    total["disk_free_mb"] += d["free_mb"]
                    total["disk_total_mb"] += d["total_mb"]
        total = {k: round(v, 2) if isinstance(v, float) else v for k, v in total.items()}
        return {"time": now, "step": BUCKET, "window_seconds": WINDOW, "stale_seconds": stale,
                "pcs": pcs, "total": total}

    # ---- the post ----
    def allowed(self, digest, now):
        recent = [t for t in self.calls.get(digest, []) if now - t < 60]
        if len(recent) >= PER_MINUTE:
            self.calls[digest] = recent
            return False
        recent.append(now)
        self.calls[digest] = recent
        if len(self.calls) > 200:
            self.calls = {k: v for k, v in self.calls.items() if v and now - v[-1] < 60}
        return True

    def _ask_gateway(self, key):
        """The gateway's answer to /v1/me with this key: True (200), False (401/403), None (no answer)."""
        request = urllib.request.Request(
            str(self.opt.get("key_check_url") or DEFAULTS["key_check_url"]).rstrip("/") + "/v1/me",
            headers={"Host": str(self.opt.get("key_check_host") or DEFAULTS["key_check_host"]),
                     "Authorization": "Bearer " + key, "Accept": "application/json", "User-Agent": "nova-pcs"})
        try:
            with urllib.request.urlopen(request, timeout=8) as r:
                return r.status == 200
        except urllib.error.HTTPError as e:
            return None if e.code >= 500 else False
        except OSError:
            return None

    async def key_ok(self, key, digest, now):
        hit = self.keys.get(digest)
        if hit and hit[1] > now:
            return hit[0]
        ok = await asyncio.to_thread(self._ask_gateway, key)
        if ok is None:
            return None            # the gateway did not answer: refuse now, remember nothing
        if len(self.keys) > 200:
            self.keys.clear()
        self.keys[digest] = (ok, now + (KEY_OK_TTL if ok else KEY_NO_TTL))
        return ok

    async def handle(self, headers, body):
        """(status, JSON answer) for one post. headers: {lower-case name: value}."""
        if not self.enabled:
            return 404, {"error": "not found"}
        now = self.clock()
        auth = headers.get("authorization", "")
        m = re.fullmatch(r"\s*Bearer\s+(\S+)\s*", auth, re.I)
        key = m.group(1) if m else ""
        if not KEY.fullmatch(key):
            return 401, {"error": "a sphere API key is required (Authorization: Bearer ...)"}
        digest = hashlib.sha256(key.encode()).hexdigest()
        if not self.allowed(digest, now):
            return 429, {"error": "too many reports"}
        ok = await self.key_ok(key, digest, now)
        if ok is None:
            return 503, {"error": "the key could not be checked, try again"}
        if not ok:
            return 401, {"error": "the key was refused"}
        if len(body) > MAX_BODY:
            return 413, {"error": "too large"}
        try:
            report = parse(body)
        except ValueError as e:
            return 400, {"error": str(e)}
        ident = self.accept(report, now)
        if ident is None:
            return 409, {"error": "too many PCs"}
        return 200, {"ok": True, "id": ident}


_board = None


def board(cfg=None):
    """The one board of this process (made from the first config it is asked with)."""
    global _board
    if _board is None:
        _board = Board(cfg or {})
    return _board
