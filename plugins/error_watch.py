"""Unhandled errors in the sphere apps (logic in app/error_watch.py).

In the background, every "check_seconds" (60), it reads each app's error table and DMs the owner on Discord (the
same outbox and quiet hours as phone alerts) about a problem never seen before, or one that came back after being
resolved. The app_errors tool lists, shows and resolves them. "error_watch": false in config.json turns the watcher
off; a dict there overrides app/error_watch.DEFAULTS."""
import asyncio
import copy
import threading
import time
from datetime import datetime

from app import db, discord_outbox, error_watch as errors, monitor_client, phone_alerts, toolkit
from app.sphere_kit import read_json, write_json

_lock = threading.Lock()


def _phone(ctx) -> dict:
    conf = ctx.cfg.get("phone_alerts")
    return conf if isinstance(conf, dict) else {}


def _quiet(ctx) -> bool:
    now = datetime.now()
    return phone_alerts.in_window(phone_alerts.quiet_window(_phone(ctx).get("quiet_hours", "")), now.hour * 60 + now.minute)


def look(ctx, conf, now=None, apps=None, url=None):
    """One round; returns the message sent, if any."""
    now = now or time.time()
    found, failed = errors.read(apps or errors.APPS, url or db.read_url())
    file = ctx.data_dir / "error_watch.json"
    with _lock:
        state = read_json(file, None)
        state = state if isinstance(state, dict) else {}
        before = copy.deepcopy(state)
        errors.notice(state, found)
        errors.blind(state, failed, now)
        noticed = copy.deepcopy(state)
        text = errors.due(state, conf, now, _quiet(ctx))
        if state != before:
            write_json(file, state)   # before the post, so a crash between the two never repeats it every minute
        if text and _phone(ctx).get("enabled") is not False:
            if discord_outbox.post(text, kind="alert", data_dir=ctx.data_dir) is None:
                write_json(file, noticed)   # it could not be queued: still to be told
                return None
    return text


@toolkit.background
async def watch_errors(ctx):
    if ctx.cfg.get("error_watch") is False:
        return
    if monitor_client.on(ctx.cfg):
        return   # nova-monitor runs this one (app/monitor_job.py)
    await asyncio.sleep(90)   # let everything settle after a start
    conf = errors.settings(ctx.cfg)
    while True:
        try:
            await asyncio.to_thread(look, ctx, conf)
        except Exception as e:
            print(f"[error_watch] look failed: {type(e).__name__}: {e}")
        await asyncio.sleep(max(15, float(conf["check_seconds"])))


def answer(args, now=None, apps=None, url=None):
    now, apps, url = now or time.time(), apps or errors.APPS, url or db.read_url()
    action = str(args.get("action") or "list").strip().lower()
    app = str(args.get("app") or "").strip().lower().removesuffix(".spherein.space")
    if app and app not in apps:
        return f"No error records for {app}. Apps with them: {', '.join(sorted(apps))}."
    chosen = {app: apps[app]} if app else apps
    found, failed = errors.read(chosen, url, resolved=action == "show")
    if action == "list":
        return errors.list_text(found, failed, now)
    if action not in ("show", "resolve"):
        return "Unknown action. Use list, show or resolve."
    away = f" Could not read: {', '.join(failed)}." if failed else ""
    if action == "resolve" and app and str(args.get("id") or "").strip().lower() == "all":
        rows = [(app, r) for r in found.get(app, [])]
    else:
        rows = errors.pick(found, args.get("id"))
        if len(rows) > 1:
            return "That id fits more than one: " + ", ".join(f"{a} {r['fingerprint'][:12]}" for a, r in rows)
    if not rows:
        return "No such error. Give the id from the list" + (", or app and id all." if action == "resolve" else ".") + away
    if action == "show":
        return errors.show_text(*rows[0], now)
    done = errors.resolve(apps, url, rows[0][0], [r["fingerprint"] for _, r in rows], now)
    return f"Resolved {done} in {rows[0][0]}. If it happens again, a new alert goes out."


@toolkit.tool(
    "app_errors",
    "Unhandled errors and 500s the sphere apps recorded, one entry per distinct problem: list open ones, show one, "
    "or mark as resolved.",
    {"action": ("string", "list (default), show or resolve"),
     "app": ("string", "Optional: one app, e.g. west"),
     "id": ("string", "For show and resolve: the id from the list; resolve also takes all, with app")},
    approval="safe",
    keywords=["app errors", "new errors", "error id", "500s", "crashes", "resolve the error"],
    guide="app_errors answers what is failing inside an app. Resolve only when the user says it is fixed or asks.",
    taint=(True, ("action", {"resolve"})),   # an error marked resolved is out of sight: held after outside text
    group="Sphere sites and Cloudflare",
)
async def app_errors(args, ctx):
    return await asyncio.to_thread(answer, args)
