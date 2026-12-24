"""nova-monitor (monitor/, Rust) decides as the Python classes do: the same timelines through both, look by look.

Needs the program: %LOCALAPPDATA%/waifu/monitor/nova-monitor.exe or NOVA_MONITOR_EXE (monitor/build.bat makes it). Skipped
without it. NOVA_PARITY_RUNS sets how many random timelines (default 40), NOVA_PARITY_SEED the first one's seed."""
import asyncio
import copy
import json
import os
import random
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app import bridge_watch, monitor_job, repair, statuspage
from app.phone_alerts import Alerter
from app.repair import Repairer

EXE = Path(os.environ.get("NOVA_MONITOR_EXE") or Path(os.environ.get("LOCALAPPDATA", "")) / "waifu" / "monitor" / "nova-monitor.exe")
T0 = 1_766_600_000.0
FAULTS = [None, None, None, "idle", "recovering", "unconfigured", "disconnected"]
CLAIMS = [("completed", "REPAIR RESULT: fixed - it was the port"), ("completed", "REPAIR RESULT: not fixed - no idea"),
          ("completed", "REPAIR RESULT: needs user - sign in"), ("failed", ""), ("running", ""), ("idle", "done, I think"),
          ("waiting", "")]


def plain(value):
    """Numbers as floats to a tenth of a millisecond: 5 and 5.0 are the same answer, and so are two readings of one time."""
    if isinstance(value, dict):
        return {str(k): plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    return round(float(value), 4) if isinstance(value, (int, float)) and not isinstance(value, bool) else value


def timeline(rng):
    """(settings, looks). Services change state now and then; everything around them does too."""
    ids = rng.sample(["auth", "nova", "newsmap", "music", "manga", "west", "cluster", "sphere-metrics", "vpn"], rng.randint(2, 8))
    cfg = {"phone_alerts": {"after_seconds": rng.choice([0, 30, 60, 300]), "startup_grace_seconds": rng.choice([0, 90]),
                            "quiet_hours": rng.choice(["", "00:30-08:00", "23:00-07:00", "nonsense"]),
                            "max_per_hour": rng.choice([2, 6]), "skip": rng.choice([[], [ids[0]]]),
                            "heartbeat_url": rng.choice(["", "https://example.com/x"]), "trend_minutes": rng.choice([2, 10])},
           "service_repair": {"enabled": rng.random() < .8, "checks": rng.choice([2, 4]), "unhealthy_checks": 5,
                              "startup_grace_seconds": rng.choice([0, 180]), "cooldown_minutes": rng.choice([0, 5, 60]),
                              "max_jobs": rng.choice([1, 2]), "max_per_day": rng.choice([1, 3]),
                              "job_timeout_minutes": rng.choice([10, 120]), "verify_minutes": 3}}
    if rng.random() < .15:
        cfg["phone_alerts"] = rng.choice([False, True, {"enabled": False}])
    services = []
    for i in ids:
        s = {"id": i, "name": i.title()}
        if rng.random() < .3: s["repair_on"] = rng.sample(["down", "disconnected", "unhealthy"], 2)
        if rng.random() < .15: s["repair"] = False
        if rng.random() < .15: s["alert"] = False
        if rng.random() < .3: s["repair_after_minutes"] = rng.choice([1, 3, "x"])
        if rng.random() < .4: s["process"] = [i + ".exe"]
        if rng.random() < .4: s["port"] = 9000 + len(i)
        services.append(s)
    state = {i: dict(status="up", fault=None) for i in ids}
    figures = {i: dict(pending=0, dropped=0, up=True) for i in ids}
    now, minute, looks = T0, rng.randrange(1440), []
    mood = rng.choice([.02, .06, .2])
    for _ in range(rng.randint(60, 260)):
        gap = 15 if rng.random() < .97 else rng.choice([40, 400, 4000])
        now = round(now + gap + rng.random(), 3)
        minute = (minute + (gap // 60 if gap > 60 else rng.random() < .25)) % 1440
        apps = []
        crash = rng.random() < mood / 6
        for s in services:
            i = s["id"]
            if crash or rng.random() < mood:
                state[i] = dict(status=rng.choice(["up", "up", "up", "down", "down", "degraded", "unknown"]), fault=rng.choice(FAULTS))
                if state[i]["status"] == "up": state[i]["fault"] = None
            f = figures[i]
            if rng.random() < .1: f["pending"] = rng.choice([0, 0, 60, 6000])
            elif f["pending"]: f["pending"] += rng.randint(0, 9)
            if rng.random() < .01: f["dropped"] += 3
            if rng.random() < .03: f["up"] = not f["up"]
            app = dict(id=i, name=s["name"], status=state[i]["status"], latency_ms=1.5, metrics={}, detail="No response", data={})
            if state[i]["fault"]: app["fault"] = state[i]["fault"]
            if app["status"] == "up" and i != "vpn":
                app["health"] = {"db": dict(f)}
                if i == "sphere-metrics":
                    app["health"]["flapping"] = [{"id": "west", "restarts_10m": 3, "last_code": 1, "by": "exit"}] if int(now / 900) % 3 == 0 else []
            apps.append(app)
        look = {"now": now, "minute": int(minute), "apps": apps, "services": services, "send_ok": rng.random() > .05,
                "bridge": rng.choice(["fallback", "none", "unknown"]) if int(now / 1200) % 4 == 1 else "full",
                "scan": {"listeners": {str(s.get("port", 1)): [40 + n] for n, s in enumerate(services) if rng.random() < .5},
                         "procs": {str(40 + n): [s["id"] + ".exe", s["id"] + ".exe --token abcdef123456 GET /x", now - 500]
                                   for n, s in enumerate(services) if rng.random() < .7}},
                "start_ok": rng.random() < .85}
        status, said = rng.choice(CLAIMS)
        look["said"] = said
        claim, summary = repair.read_result(said)
        look["threads"] = {"*": {"status": status, "pending": status == "waiting", "claim": claim, "summary": summary}}
        if rng.random() < .02:
            look["pause"] = {"service": rng.choice([None, ids[0]]), "minutes": rng.choice([None, 5]), "on": rng.random() < .5}
        looks.append(look)
    return cfg, looks


async def in_python(cfg, looks, folder):
    at = {"now": T0, "look": None}
    clock = lambda: at["now"]
    messages, briefs, ids = [], [], iter(range(1, 10**9))

    def send(text, kind):
        if at["look"]["send_ok"]:
            messages.append([text, kind])
        return at["look"]["send_ok"]

    async def start(project, message, cfg, title="", provider="", model=""):
        briefs.append([title, message])
        if not at["look"]["start_ok"]:
            raise RuntimeError("no")
        return {"threadId": "t-" + title.rsplit("(", 1)[1][:-1]}

    async def detail(thread, messages=3):
        seen = at["look"]["threads"]["*"]
        return {"thread": {"status": seen["status"], "pendingRequestCount": int(seen["pending"])},
                "messages": [{"role": "assistant", "text": at["look"]["said"]}]}

    def scan():
        s = at["look"]["scan"]
        return {"listeners": {int(k): set(v) for k, v in s["listeners"].items()}, "procs": {int(k): tuple(v) for k, v in s["procs"].items()}}

    out = []
    async def in_place(fn, *args):   # two jobs sent in one look otherwise finish in either order
        await asyncio.sleep(0)       # as live: a poll of the same look does not see the new job yet
        return fn(*args)
    with mock.patch.object(repair.secrets, "token_hex", lambda n: f"id{next(ids)}"), mock.patch.object(repair.asyncio, "to_thread", in_place):
        watch = bridge_watch.BridgeWatch(Path(folder), kind=lambda: at["look"]["bridge"])
        alerts = Alerter(cfg, Path(folder) / "a.json", send=send, clock=clock, local_minute=lambda: at["look"]["minute"], bridge=watch)
        repairs = Repairer(cfg, Path(folder) / "r.json", start_job=start, thread_detail=detail, resolve=lambda spec: "p", scan=scan, clock=clock)
        repairs.on_event = alerts.repair_event
        for look in looks:
            at.update(now=look["now"], look=look)
            repairs._scanned = (0.0, None)
            if look.get("pause"):
                p = look["pause"]
                repairs.pause(p["service"], p["minutes"], on=p["on"])
            services = {s["id"]: s for s in look["services"]}
            await repairs.observe(look["now"], look["apps"], services)
            while repairs.tasks:
                await asyncio.gather(*list(repairs.tasks), return_exceptions=True)
            lines = alerts.observe(look["now"], look["apps"], services)
            alerts.tick()
            alerts.save()   # her file as of this look; she writes it only when something was told
            before = alerts.pinged
            loop = asyncio.get_running_loop()
            with mock.patch("app.phone_alerts.asyncio.create_task", lambda c, **k: (c.close(), loop.create_future())[1]):
                alerts.start_heartbeat(look["now"], set())
            told = json.loads((Path(folder) / "a.json").read_text("utf-8")) if (Path(folder) / "a.json").exists() else None
            out.append(copy.deepcopy(plain({"lines": lines or [], "messages": messages, "alerts": told, "repairs": repairs.state,
                                            "snap": [repairs.snapshot(a["id"]) for a in look["apps"]], "briefs": briefs,
                                            "beat": alerts.pinged != before})))
            messages.clear(); briefs.clear()
    return out


def in_rust(what, lines):
    done = subprocess.run([str(EXE), what], input="\n".join(json.dumps(x) for x in lines) + "\n", capture_output=True, encoding="utf-8", timeout=120)
    if done.returncode:
        raise AssertionError(done.stderr[-800:])
    return [json.loads(line) for line in done.stdout.splitlines()]


def as_told(cfg, payload):
    """The title and prompt the helper (app/monitor_job.py) makes of what Rust hands it."""
    got = []

    async def start(project, message, cfg, title="", provider="", model=""):
        got.append([title, message])
        return {"threadId": "t"}
    asyncio.run(monitor_job.dispatch(cfg, payload, start=start, resolve=lambda spec: "p"))
    return got[0]


@unittest.skipUnless(EXE.exists(), "nova-monitor is not built (monitor/build.bat)")
class ParityTest(unittest.TestCase):
    maxDiff = 4000

    def test_the_same_timelines_give_the_same_decisions(self):
        first, seen = int(os.environ.get("NOVA_PARITY_SEED") or 1), dict(messages=0, briefs=0, jobs=0)
        for seed in range(first, first + int(os.environ.get("NOVA_PARITY_RUNS") or 40)):
            cfg, looks = timeline(random.Random(seed))
            with tempfile.TemporaryDirectory() as folder:
                theirs = asyncio.run(in_python(cfg, looks, folder))
            mine = in_rust("replay", [{"cfg": cfg, "boot": T0}, *looks])
            self.assertEqual(len(mine), len(looks))
            last = None
            for n, (a, b) in enumerate(zip(theirs, mine)):
                b["briefs"] = [as_told(cfg, p) for p in b["briefs"]]
                b = plain(b)
                last = a["alerts"] = a["alerts"] or last   # her file is written at the first change only
                for key in a:
                    if key == "alerts" and last is None:
                        continue
                    self.assertEqual(a[key], b[key], f"seed {seed}, look {n}, {key}")
                seen["messages"] += len(a["messages"]); seen["briefs"] += len(a["briefs"])
            seen["jobs"] += len(theirs[-1]["repairs"]["jobs"])
        self.assertTrue(all(seen.values()), seen)   # the timelines did reach alerts and repairs

    def test_the_public_page_gets_the_same_picture(self):
        for seed in range(30):
            rng = random.Random(seed)
            cfg, looks = timeline(rng)
            lay = statuspage.layout({"sphere_config": str(Path(__file__).parent / "fixtures" / "sphere.config.json"),
                                     "services": [{"id": "auth", "public": True, "status_name": "Sign-in"}]})
            ids = sorted(lay.public)
            apps = copy.deepcopy(looks[-1]["apps"])
            for n, a in enumerate(apps):
                a["id"] = ids[n] if n < len(ids) and rng.random() < .8 else a["id"]
                a.update(url="http://127.0.0.1:1", error="C:\\x", checked="GET http://127.0.0.1:1", ports=[1], pids=[{"pid": 1}],
                         detail=rng.choice(["Responding", "HTTP 502", "Disk C: 91%", "GET http://127.0.0.1:9/x failed", "x" * 90, ""]),
                         metrics={"http": 200, "calls_today": 5, "secret": "s", "events_24h": rng.choice([None, 7, 2.5])},
                         data={"build": {"commit": "abc1234567", "dirty": rng.random() < .5}, "private": 1})
                a["repair"] = {"fault": "down", "hold": "paused", "job": {"id": "r-1", "status": "working", "thread": "t"}, "last": None}
            series = {a["id"]: [[int(T0) // 300 * 300 + 300 * k, rng.randint(0, 20), rng.randint(0, 2), 0, round(rng.random() * 90, 1), 91.5] for k in range(4)]
                      for a in apps}
            snap = {"time": T0, "apps": apps, "series": series, "interval": 15, "bucket_seconds": 300, "window_seconds": 86400}
            theirs = statuspage.clean(copy.deepcopy(snap), lay.public, lay)
            icons = {i["id"]: i["icon"] for i in theirs.get("apps", []) if i.get("icon")}
            ask = {"snapshot": snap, "pcs_public": False, "icons": icons,
                   "layout": {"public": ids, "names": lay.names, "groups": lay.groups, "colors": statuspage.GROUP_COLORS, "pcs_name": "Other PCs"}}
            self.assertEqual(plain(theirs), plain(in_rust("clean", [ask])[0]), f"seed {seed}")


if __name__ == "__main__":
    unittest.main()
