"""The App Monitor's rare work, one short run at a time (docs/monitor.md).

nova-monitor (monitor/, Rust) is always in memory and small. What it needs only now and then, or what talks to T3 Code,
the databases and git, is here, done with the modules Nova already has:

    python -m app.monitor_job <what> --data <folder>     JSON on stdin; the last line printed is JSON

    services   the service list, the status page's layout and the files both were made from
    dispatch   start a repair job in T3 Code: {"job", "service", "app", "track", "history"} -> {"thread", "project"}
    poll       how repair threads are doing: {"threads": [id]} -> {"threads": {id: {"status", "pending", "claim", "summary"}}}
    errors     one round of the error watcher (plugins/error_watch.py)
    ops        one round of the ops watcher and its daily digest (plugins/ops_watch.py)

--data is where the watchers keep their state and where their messages are queued: a shadow monitor passes a folder of
its own, so nothing it finds is sent."""
import argparse
import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent


def config(path=None) -> dict:
    cfg = json.loads(Path(path or ROOT / "config.json").read_text(encoding="utf-8-sig"))
    if not isinstance(cfg, dict):
        raise ValueError("config.json is not an object")
    return cfg


def services(cfg, asked) -> dict:
    from . import dashboard, pcs, registry, statuspage

    known = tuple((str(i), str(label)) for i, label in asked.get("pcs") or [])
    # The other PCs are kept by the monitor, not by this process: a board that only knows their names.
    pcs._board = SimpleNamespace(known=lambda: known, public=True)
    watched = dashboard.Monitor(cfg, list_only=True)
    lay = statuspage.layout(cfg)
    news = Path(cfg.get("newsmap_dir") or ROOT.parent / "NewsMap")
    files = [registry.path(cfg), news / ".env", watched._discord_env()]
    return {"services": watched.services(), "watch": [str(f) for f in files],
            "layout": {"public": sorted(lay.public), "names": lay.names, "groups": lay.groups,
                       "colors": statuspage.GROUP_COLORS, "pcs_name": dict(statuspage.GROUP_NAMES)["pcs"]}}


async def dispatch(cfg, asked, start=None, resolve=None) -> dict:
    from . import repair

    keeper = repair.Repairer({**cfg, "service_repair": {**(cfg.get("service_repair") or {}), "enabled": False}}, ROOT / "data" / "unused")
    job, service, track = asked["job"], asked["service"], asked["track"]
    for proc in track.get("procs") or []:   # raw from the process list: masked before anything else sees it
        proc["command"] = repair.defang(repair.redact(proc.get("command") or ""))[:300]
    logs = repair.tail_logs(service.get("logs"), int(keeper.num("log_lines", 5)))
    project = (resolve or keeper.resolve_project)(service.get("project"))
    message = repair.build_prompt(job, service, asked["app"], track, logs, keeper.opt, asked.get("history") or [])
    if start is None:
        from . import t3
        start = t3.start_job
    thread = await start(project, message, cfg, title=f"{repair.TITLE}{job['name']} {job['fault']} ({job['id']})",
                         provider=str(keeper.opt.get("t3_provider") or ""), model=str(keeper.opt.get("t3_model") or ""))
    return {"thread": thread["threadId"], "project": project}


async def poll(asked, detail=None) -> dict:
    from . import repair

    if detail is None:
        from . import t3
        detail = t3.thread_detail
    out = {}
    for ident in asked.get("threads") or []:
        try:
            seen = await detail(ident, 3)
        except Exception:
            continue   # T3 Code closed: asked again next time
        info = seen.get("thread") or {}
        said = next((m.get("text") for m in reversed(seen.get("messages") or [])
                     if m.get("role") == "assistant" and str(m.get("text") or "").strip()), "")
        claim, summary = repair.read_result(said)
        out[ident] = {"status": str(info.get("status") or ""), "pending": bool(info.get("pendingRequestCount")),
                      "claim": claim, "summary": summary}
    return {"threads": out}


def errors(cfg, data) -> dict:
    from plugins import error_watch as watch

    text = watch.look(SimpleNamespace(cfg=cfg, data_dir=data), watch.errors.settings(cfg))
    return {"sent": bool(text)}


async def ops(cfg, data) -> dict:
    from plugins import ops_watch as watch

    conf = watch.ops.settings(cfg)
    if conf.get("enabled") is False:
        return {"off": True}
    ctx = SimpleNamespace(cfg=cfg, data_dir=data)
    done = await asyncio.gather(watch.look(ctx, conf), return_exceptions=True)
    done += await asyncio.gather(watch.maybe_digest(ctx, conf), return_exceptions=True)   # also when the look failed
    for failed in (d for d in done if isinstance(d, BaseException)):
        raise failed
    return {"problems": len(done[0]), "digest": bool(done[1])}


def run(what, data, asked, cfg=None) -> dict:
    cfg = config() if cfg is None else cfg
    if what == "services":
        return services(cfg, asked)
    if what == "dispatch":
        from .repair import redact
        try:
            return asyncio.run(dispatch(cfg, asked))
        except Exception as e:   # said in the alert, so masked
            return {"error": redact(f"{type(e).__name__}: {e}")[:200]}
    if what == "poll":
        return asyncio.run(poll(asked))
    if what == "errors":
        return errors(cfg, data)
    return asyncio.run(ops(cfg, data))


def main():
    ask = argparse.ArgumentParser(prog="app.monitor_job")
    ask.add_argument("what", choices=("services", "dispatch", "poll", "errors", "ops"))
    ask.add_argument("--data", required=True, type=Path)
    ask.add_argument("--config", type=Path)
    given = ask.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    text = sys.stdin.buffer.read().decode("utf-8")
    print(json.dumps(run(given.what, given.data, json.loads(text) if text.strip() else {}, config(given.config)), ensure_ascii=False, default=str), flush=True)


if __name__ == "__main__":
    main()
