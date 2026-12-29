"""The ops watcher (logic in app/ops_watch.py): backups, the monthly restore test, deploy drift, memory
growth and the gateway's sign-in log.

In the background, every "check_minutes" (30), it looks at the backups, the restore test's result and
each app's memory history, and DMs the owner on Discord (app/discord_outbox.py) when a problem appears
and again when it is over. Once a day at "digest_hour" (10, local) it sends the list of committed work
not running yet, when that list changed or a week has passed. Held during the phone alerts' quiet
hours and sent when they end. "ops_watch": false in config.json turns it off; a dict there overrides
the settings in app/ops_watch.DEFAULTS.

The ops_watch tool answers on demand and can start a restore test now."""
import asyncio
import json
import threading
import time
from datetime import datetime
from pathlib import Path

import httpx

from app import cluster, discord_outbox, monitor_client, ops_watch as ops, phone_alerts, toolkit
from app.sphere_kit import read_json, write_json

_lock = threading.Lock()
NAMESPACE = "sphere"
DB_NAMESPACE = "sphere-data"


def _path(ctx):
    return ctx.data_dir / "ops_watch.json"


def _load(ctx):
    state = read_json(_path(ctx), None)
    return state if isinstance(state, dict) else {}


def _save(ctx, state):
    write_json(_path(ctx), state)


def _backup_dir(conf):
    return Path(conf.get("backup_dir") or ops.BACKUP_DIR)


def _metrics_url(ctx):
    return str(ctx.cfg.get("metrics_url") or ops.METRICS_URL).rstrip("/")


# ---- fetching ----------------------------------------------------------------------------------------

async def _cluster_ready():
    return await cluster.task_state("SphereCluster") == "Running"


async def _kubectl(*args, timeout=30):
    """kubectl in the sphere distro; (code, stdout text, stderr text). Never boots WSL: callers check
    _cluster_ready first."""
    code, out, err = await cluster._cmd(["wsl.exe", "-d", cluster.DISTRO, "-u", "root", "-e", "k3s", "kubectl",
                                         *args, "--request-timeout=20s"], timeout)
    clean = lambda b: b.decode("utf-8", "replace").replace("\x00", "").strip()
    return code, clean(out), clean(err)


async def base_backup_doc():
    """The Backup objects of the database cluster, or None when the cluster gave no clean answer."""
    try:
        if not await _cluster_ready():
            return None
        code, out, _ = await _kubectl("get", "backups.postgresql.cnpg.io", "-n", DB_NAMESPACE, "-o", "json")
        return json.loads(out) if code == 0 else None
    except (OSError, TimeoutError, ValueError):
        return None


async def _health_build(client, url):
    try:
        r = await client.get(url)
        build = r.json().get("build") if r.status_code == 200 else None
    except (httpx.HTTPError, ValueError, AttributeError):
        return None, "not answering"
    if not isinstance(build, dict) or not build.get("commit"):
        return None, "no build info in its health answer"
    return build, ""


async def drift_rows(ctx, conf):
    rows = []
    cluster_repos = conf.get("cluster_repos") or ops.CLUSTER_REPOS
    if await _cluster_ready():
        try:
            code, out, err = await _kubectl("get", "deploy,sts", "-n", NAMESPACE, "-o", "json")
            images = ops.workloads(json.loads(out)) if code == 0 else {}
        except (OSError, TimeoutError, ValueError):
            images = {}
        for app, image in sorted(images.items()):
            repo = cluster_repos.get(app)
            if not repo:
                continue
            parsed = ops.image_commit(image)
            rows.append(await asyncio.to_thread(
                ops.drift_row, app, parsed[0] if parsed else None, bool(parsed and parsed[1]),
                ops.INFRA / repo[0], repo[1]))
    async with httpx.AsyncClient(timeout=4) as client:
        for app, (url, folder, sub) in sorted((conf.get("windows_apps") or ops.WINDOWS_REPOS).items()):
            build, why = await _health_build(client, url)
            if not build:
                rows.append({"app": app, "behind": None, "subjects": [], "dirty_build": False, "note": why})
                continue
            rows.append(await asyncio.to_thread(ops.drift_row, app, build["commit"], bool(build.get("dirty")),
                                                ops.INFRA / folder, sub))
    return rows


async def memory_doc(ctx, conf):
    url = f"{_metrics_url(ctx)}/api/history?since={int(conf['memory_days'])}d&step=6h"
    async with httpx.AsyncClient(timeout=10) as client:
        r = await client.get(url)
        r.raise_for_status()
        return r.json()


# ---- the watcher -------------------------------------------------------------------------------------

def _baseline(state, result):
    """Table counts of the restore test before the one in `result` (None for the first test)."""
    at = ops._iso((result or {}).get("finished") or (result or {}).get("at"))
    if at is not None and at == state.get("restore_at"):
        return state.get("restore_prev_tables")
    return state.get("restore_seen_tables")


def _quiet(ctx) -> bool:
    conf = ctx.cfg.get("phone_alerts") if isinstance(ctx.cfg.get("phone_alerts"), dict) else {}
    window = phone_alerts.quiet_window(conf.get("quiet_hours", ""))
    now = datetime.now()
    return phone_alerts.in_window(window, now.hour * 60 + now.minute)


def _send(ctx, state, text):
    """Post now, or hold it for the end of quiet hours."""
    if _quiet(ctx):
        state.setdefault("held", []).append(text)
        state["held"] = state["held"][-20:]
        return
    if discord_outbox.post(text, kind="ops", data_dir=ctx.data_dir) is None:
        state["held"] = [*state.get("held", []), text][-20:]   # could not be queued: sent with the next look


async def look(ctx, conf, now=None):
    """One round of checks; returns the problems found (key, text)."""
    now = now or time.time()
    with _lock:
        state = _load(ctx)
    folder = _backup_dir(conf)
    problems = []
    backup = await asyncio.to_thread(ops.backup_status, folder, conf, now)
    problems += backup["problems"]
    jobs = await asyncio.to_thread(ops.job_reports, folder)
    problems += ops.job_problems(jobs, state.get("jobs_seen"), conf, now, ops.held_for_game(folder))
    problems += await asyncio.to_thread(ops.idle_sign_problems, folder)
    base = ops.base_backup_status(await base_backup_doc(), conf, now, ops.ended_for_game(folder), ops.held_for_game(folder))
    result = await asyncio.to_thread(ops.read_restore, folder)
    restore = ops.restore_status(result, conf, _baseline(state, result), now)
    problems += restore["problems"]
    try:
        grown = ops.memory_growth(await memory_doc(ctx, conf), conf, now)
        problems += [(f"memory:{g['id']}", f"{g['id']} memory keeps climbing: {g['from_mb']} MB to {g['to_mb']} MB "
                                           f"over {g['days']} days without a restart (possible leak).") for g in grown]
        memory_ok = True
    except (httpx.HTTPError, ValueError, OSError):
        memory_ok = False
    with _lock:
        state = _load(ctx)
        open_before = dict(state.get("open", {}))
        if not memory_ok:   # metrics away: keep memory alerts as they were rather than calling them over
            problems += [(k, v["text"]) for k, v in open_before.items() if k.startswith("memory:")]
        if base is not None:
            problems += base["problems"] + [(k, text) for k, text in base["waiting"] if k in open_before]
            state.pop("base_unread", None)
        else:   # the same for the base backups while the cluster can't be reached
            problems += [(k, v["text"]) for k, v in open_before.items() if k.startswith("basebackup:")]
            problems += ops.base_backup_unread(state, conf, now)
        new, cleared = ops.reconcile(state, problems, now, {"memory:": conf["memory_clear_hours"] * 3600})
        state["jobs_seen"] = sorted({*(state.get("jobs_seen") or []), *jobs})
        if restore.get("at") and restore["at"] != state.get("restore_at"):
            state["restore_prev_tables"] = state.get("restore_seen_tables")
            state["restore_seen_tables"] = restore["tables"]
            state["restore_at"] = restore["at"]
        if state.get("held") and not _quiet(ctx):
            if discord_outbox.post("**Ops watch** (held over quiet hours)\n" + "\n".join(f"- {t}" for t in state["held"]),
                                   kind="ops", data_dir=ctx.data_dir) is not None:
                state["held"] = []
        if new:
            _send(ctx, state, "**Ops watch**\n" + "\n".join(f"- {t}" for t in new))
        if cleared:
            _send(ctx, state, "**Ops watch, back to normal**\n" + "\n".join(f"- {ops.without_advice(t)}" for t in cleared))
        state["last_look"] = now
        _save(ctx, state)
    return problems


async def maybe_digest(ctx, conf, now=None):
    now = now or time.time()
    today = datetime.fromtimestamp(now)
    if today.hour < int(conf["digest_hour"]):
        return None
    with _lock:
        state = _load(ctx)
    if state.get("digest_day") == today.strftime("%Y-%m-%d"):
        return None
    text = ops.drift_digest(await drift_rows(ctx, conf))
    with _lock:
        state = _load(ctx)
        state["digest_day"] = today.strftime("%Y-%m-%d")
        repeat = now - float(state.get("digest_sent_at") or 0) >= conf["digest_repeat_days"] * 86400
        if text and (text != state.get("digest_text") or repeat):
            _send(ctx, state, text)
            state["digest_text"], state["digest_sent_at"] = text, now
        elif not text:
            state["digest_text"] = ""
        _save(ctx, state)
    return text


@toolkit.background
async def watch_ops(ctx):
    if ctx.cfg.get("ops_watch") is False:
        return
    if monitor_client.on(ctx.cfg):
        return   # nova-monitor runs this one (app/monitor_job.py)
    await asyncio.sleep(120)   # let the monitor and the cluster settle after a start
    while True:
        conf = ops.settings(ctx.cfg)
        if conf.get("enabled") is False:
            return
        try:
            await look(ctx, conf)
        except Exception as e:
            print(f"[ops_watch] look failed: {type(e).__name__}: {e}")
        try:
            await maybe_digest(ctx, conf)
        except Exception as e:
            print(f"[ops_watch] drift digest failed: {type(e).__name__}: {e}")
        await asyncio.sleep(max(5, float(conf["check_minutes"])) * 60)


# ---- the tool ----------------------------------------------------------------------------------------

async def _signins(days):
    url = ops.read_url()
    if not url:
        return "The gateway's database settings are not readable from here."
    now_ms = int(time.time() * 1000)
    since = now_ms - days * 86400_000
    try:
        events = await asyncio.to_thread(ops.read_signins, url, since - 90 * 86400_000)
    except Exception as e:
        return f"Could not read the sign-in log ({type(e).__name__})."
    recent = [e for e in events if int(e.get("at") or 0) >= since]
    older = [e for e in events if int(e.get("at") or 0) < since]
    return ops.signin_text(ops.signin_summary(recent, days, older))


async def _restore_now():
    if not await _cluster_ready():
        return "The cluster is not running, so no restore test can start."
    name = f"pg-restore-check-{datetime.now().strftime('%m%d%H%M%S')}"
    code, out, err = await _kubectl("-n", "sphere-system", "create", "job", "--from=cronjob/pg-restore-check", name)
    if code != 0:
        return f"The restore test did not start: {(err or out).splitlines()[-1][:160] if (err or out) else 'kubectl failed'}"
    return ("Started a restore test. It restores the newest backup into a scratch server inside its own pod "
            "(the live database is not touched) and takes under a minute; ask for action restore to see it.")


@toolkit.tool(
    "ops_watch",
    "Checks on the sphere setup itself: database backups (nightly) and the monthly restore test, code "
    "committed but not deployed or restarted (drift), apps whose memory keeps climbing, and the sign-in "
    "gateway's log of sign-in attempts. Can start a restore test now.",
    {"action": ("string", "summary (default), backups, restore, run_restore_test, drift, memory or signins"),
     "days": ("integer", "Optional, for signins: how many days back (default 7, at most 90)")},
    approval="safe",
    keywords=["backups", "backup", "restore test", "drift", "not deployed", "memory leak", "sign-in attempts",
              "sign in log", "signins", "ops watch"],
    guide="ops_watch answers about backups, restore tests, undeployed commits, memory growth and gateway "
          "sign-in attempts. It also DMs the owner by itself when one of them goes wrong.",
)
async def ops_watch_tool(args, ctx):
    action = str(args.get("action") or "summary").strip().lower()
    conf = ops.settings(ctx.cfg)
    now = time.time()
    folder = _backup_dir(conf)
    if action == "signins":
        days = max(1, min(90, int(args.get("days") or 7)))
        return await _signins(days)
    if action == "run_restore_test":
        return await _restore_now()
    parts = []
    if action in ("summary", "backups"):
        parts.append(ops.backup_text(await asyncio.to_thread(ops.backup_status, folder, conf, now)))
        jobs = await asyncio.to_thread(ops.job_reports, folder)
        with _lock:
            seen = _load(ctx).get("jobs_seen")
        parts.append(ops.base_backup_text(ops.base_backup_status(await base_backup_doc(), conf, now, ops.ended_for_game(folder), ops.held_for_game(folder))))
        parts.append(ops.jobs_text(jobs, ops.job_problems(jobs, seen, conf, now, ops.held_for_game(folder)), now))
    if action in ("summary", "restore"):
        result = await asyncio.to_thread(ops.read_restore, folder)
        with _lock:
            prev = _baseline(_load(ctx), result)
        parts.append(ops.restore_text(result, ops.restore_status(result, conf, prev, now), now))
    if action in ("summary", "drift"):
        parts.append(ops.drift_text(await drift_rows(ctx, conf)))
    if action in ("summary", "memory"):
        try:
            parts.append(ops.memory_text(ops.memory_growth(await memory_doc(ctx, conf), conf, now)))
        except (httpx.HTTPError, ValueError, OSError):
            parts.append("The metrics service did not answer, so memory growth is unknown.")
    if not parts:
        return "Unknown action. Use summary, backups, restore, run_restore_test, drift, memory or signins."
    if action == "summary":
        with _lock:
            open_ = _load(ctx).get("open", {})
        if open_:
            parts.append("Open alerts: " + " ".join(v["text"] for v in open_.values()))
    return "\n\n".join(parts)
