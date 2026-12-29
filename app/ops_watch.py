"""The ops watcher: checks on the sphere setup that no service check covers.

    backups        the nightly pg_dump folders (sphere-server k8s platform/backup.yaml): newest folder
                   too old, a leftover .tmp (a dump that failed), a database missing or shrunk by half
    base backups   the database cluster's own backups (the operator's Backup objects): the last one failed, or
                   the newest good one is too old
    other copies   the reports of the off-site copy and of the jobs that back up Gitea, the secrets and files:
                   failed, not finished lately, or gone
    restore test   the monthly restore test's result file (platform/restore-check.yaml, which restores
                   the newest dumps into a scratch server inside its own pod): failed, too old, or a
                   database whose table count fell since the last test
    drift          code committed but not running: each k3s workload's image tag carries the commit it
                   was built from (scripts/build.sh), compared with its repo's HEAD; Windows apps whose
                   /healthz reports a build commit are compared the same way
    memory         apps whose RAM keeps climbing (sphere-metrics history, private MB): a leak shows as a
                   steady rise over days with no restart in between
    signins        the gateway's sign-in log (read-only, from its store), summarised for the owner

Everything here is plain functions over data the plugin (plugins/ops_watch.py) fetches, so the
tests can feed them fixtures. Nothing here names a port, path or secret in what it returns."""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from . import throwaway_pg

ROOT = Path(__file__).resolve().parent.parent
INFRA = ROOT.parent
BACKUP_DIR = INFRA / "data" / "sphere-k8s" / "backups"
GATEWAY_ENV = INFRA / "data" / "sphere-k8s" / "secrets" / "gateway.env"
METRICS_URL = "http://127.0.0.1:8890"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

DEFAULTS = {
    "check_minutes": 30,          # how often the watcher looks
    "backup_max_age_hours": 26,   # nightly job: a day plus slack
    # The base backup and the off-site copy wait for an idle PC, from 01:00 to 08:10, so two good ones can lie 31 hours apart.
    "base_backup_max_age_hours": 34,
    "offsite_max_age_hours": 34,
    # Both may be this old while a game is why they wait: the nightly starter has said so in the last game_hold_hours.
    "game_max_age_hours": 72,
    "game_hold_hours": 4,         # after the game a base backup and then the off-site copy need up to that long
    "base_backup_run_hours": 3,   # one still running is given this long before the age counts
    "restore_max_age_days": 35,   # monthly job plus slack
    "shrink_ratio": 0.5,          # a dump under half of the previous night's (and that one >= shrink_min_bytes)
    "shrink_min_bytes": 65536,
    "memory_days": 10,            # history looked at
    "memory_min_days": 4,         # a rise must last this long since the last restart
    "memory_min_pct": 30,
    "memory_min_mb": 64,
    "memory_clear_hours": 24,     # a growth alert is called over only after this long without it
    "digest_hour": 10,            # local hour for the daily deploy-drift digest
    "digest_repeat_days": 7,      # the same drift list is sent again only after this long
}

# k3s workload in namespace "sphere" -> (repo folder under Infrastructure, path inside it that the
# image is built from, or ""). From sphere-server/k8s/scripts/apply-*.sh.
CLUSTER_REPOS = {
    "anime": ("AnimeViewer", ""),
    "donut": ("donut.spherein.space", "hub-go"),
    "flights": ("Flights", ""),
    "gateway": ("auth-spherein-space", ""),
    "homepage": ("spherein-space", ""),
    "manga": ("manga-spherein-space", ""),
    "music": ("music-spherein-space", ""),
    "newsmap": ("NewsMap", ""),
    "partychat": ("Zenith", "partychat"),
    "relays": ("relays-spherein-space", ""),
    "west": ("west-spherein-space", ""),
}
# Windows apps whose /healthz carries "build": {"commit", ...}: id -> (health URL, repo folder, path).
# Apps answering without a build field are reported as "no build info", not as drift.
WINDOWS_REPOS = {
    "crm": ("http://127.0.0.1:8886/healthz", "crm.spherein.space", ""),
    "noo": ("http://127.0.0.1:8080/healthz", "Zenith", ""),
    "newsmap (Windows)": ("http://127.0.0.1:3000/healthz", "NewsMap", ""),
    "vpn": ("http://127.0.0.1:8850/healthz", "vpn-spherein-space", ""),
    "orbi": ("http://127.0.0.1:8881/healthz", "Hytale-V/meridian", "orbi"),
    "thread tracker": ("http://127.0.0.1:8875/healthz", "4chan-thread-tracker", ""),
    "nova": ("http://127.0.0.1:8777/healthz", "waifu", ""),
}
# sphere-metrics series that are not one app: the whole PC and the cluster totals.
MEMORY_SKIP = {"_pc", "k3s", "k8s", "metrics"}
DATE_DIR = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TAG_COMMIT = re.compile(r":\d{8}-\d{6}-([0-9a-f]{7,40})(-dirty)?(?:@sha256:[0-9a-f]{64})?$")


def settings(cfg) -> dict:
    conf = cfg.get("ops_watch") if isinstance(cfg, dict) else None
    out = dict(DEFAULTS)
    if isinstance(conf, dict):
        out.update({k: v for k, v in conf.items()
                    if k in DEFAULTS or k in ("enabled", "backup_dir", "windows_apps", "cluster_repos")})
    return out


def _age_text(seconds) -> str:
    seconds = max(0, int(seconds))
    if seconds < 5400:
        return f"{seconds // 60} min"
    if seconds < 2 * 86400:
        return f"{seconds / 3600:.0f} h"
    return f"{seconds / 86400:.0f} days"


def _mb(n) -> str:
    return f"{n / 1048576:.1f} MB" if n >= 1048576 else f"{n / 1024:.0f} KB"


# ---- backups --------------------------------------------------------------------------------------

def _dumps(folder: Path) -> dict:
    out = {}
    for f in folder.glob("*.dump"):
        try:
            out[f.stem] = f.stat().st_size
        except OSError:
            continue
    return out


def read_backup_job(folder: Path):
    """The pg-backup job's backup-status.json ({"ok", "folder", "failed", "databases": {db: {"ok", ...}}}), or None."""
    try:
        data = json.loads((Path(folder) / "backup-status.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def backup_status(folder: Path, conf: dict, now: float | None = None) -> dict:
    """{"folder", "age", "dumps", "problems": [(key, text)]} for the newest backup folder."""
    now = now or time.time()
    try:
        days = sorted(p for p in Path(folder).iterdir() if p.is_dir() and DATE_DIR.match(p.name))
    except OSError:
        days = []
    if not days:
        return {"folder": None, "dumps": {}, "problems": [("backup:none", "No database backups found at all.")]}
    newest = days[-1]
    dumps = _dumps(newest)
    problems = []
    times = []
    for f in newest.glob("*.dump"):
        try:
            times.append(f.stat().st_mtime)
        except OSError:
            pass
    last = max(times) if times else newest.stat().st_mtime
    age = now - last
    if age > conf["backup_max_age_hours"] * 3600:
        problems.append(("backup:stale", f"The newest database backup is {_age_text(age)} old (folder "
                                         f"{newest.name}): the nightly backup job has not finished since."))
    leftovers = sorted(f.name.split(".")[0] for f in newest.glob("*.tmp"))
    # The job's own report (platform/backup.yaml writes it after each run): it also names databases that were never
    # dumped at all (no credentials), which leave no .tmp behind.
    job = read_backup_job(folder)
    if job and job.get("folder") == newest.name and job.get("ok") is False:
        dbs = job.get("databases") if isinstance(job.get("databases"), dict) else {}
        bad = sorted(name for name, d in dbs.items() if not (isinstance(d, dict) and d.get("ok")))
        bad = bad or sorted(set(str(job.get("failed") or "").split()))
        # Names only: alerts carry no log lines (the reasons stay in the file and the job's log).
        problems.append(("backup:failed", f"Last night's backup job failed for: {', '.join(bad) or 'unknown'}."))
        leftovers = sorted(set(leftovers) | set(bad))
    elif leftovers:
        problems.append(("backup:failed", f"Last night's backup did not finish for: {', '.join(leftovers)}."))
    if len(days) >= 2:
        before = _dumps(days[-2])
        missing = sorted(set(before) - set(dumps) - set(leftovers))
        if missing:
            problems.append(("backup:missing", f"Missing from the newest backup ({newest.name}) but in the one "
                                               f"before: {', '.join(missing)}."))
        for app, size in sorted(dumps.items()):
            old = before.get(app, 0)
            if old >= conf["shrink_min_bytes"] and size < old * conf["shrink_ratio"]:
                problems.append((f"backup:shrunk:{app}", f"The {app} database backup shrank from {_mb(old)} to "
                                                          f"{_mb(size)} in one night: data may have been lost."))
    return {"folder": newest.name, "age": age, "dumps": dumps, "problems": problems}


JOB_NAMES = {"offsite": "off-site copy", "gitea": "Gitea backup", "secrets": "secrets backup", "files": "files backup"}


def job_reports(folder: Path) -> dict:
    """{job: its report, or None when the file is there but unreadable}: offsite-check.json and jobs/<name>.json."""
    folder, out = Path(folder), {}
    for name, file in [("offsite", folder / "offsite-check.json")] + [(f.stem, f) for f in sorted((folder / "jobs").glob("*.json"))]:
        if re.fullmatch(r"[a-z0-9_-]{1,40}", name) and file.exists():
            try:
                data = json.loads(file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = None
            out[name] = data if isinstance(data, dict) else None
    return out


def held_for_game(folder: Path) -> dict:
    """{"base" | "copy": when sphere-server's k8s scripts/night-backups.py last said that this one waits because of a
    game, or got no more tries because games had ended them}. Unreadable: neither."""
    try:
        doc = json.loads((Path(folder) / "held-for-game.json").read_text(encoding="utf-8"))
        return {k: float(doc[k]) for k in ("base", "copy") if k in doc}
    except (OSError, ValueError, TypeError):
        return {}


def _max_age_hours(key: str, held_at, conf: dict, now: float) -> float:
    """The limit of `key`, or the longer one while a game is why it waits."""
    if held_at is not None and abs(now - held_at) <= conf["game_hold_hours"] * 3600:
        return max(conf[key], conf["game_max_age_hours"])
    return conf[key]


def job_problems(reports: dict, seen, conf: dict, now: float | None = None, held: dict | None = None) -> list:
    """[(key, text)]. seen: jobs that have reported before; one of those (and always the off-site copy) that has no
    report any more is a problem, one that never reported is not. held: see held_for_game."""
    now, problems = now or time.time(), []
    for name in sorted(set(reports) | set(seen or ()) | {"offsite"}):
        label, report = JOB_NAMES.get(name, f"{name} backup"), reports.get(name)
        at = _iso(report.get("finished")) if report else None
        limit = _max_age_hours("offsite_max_age_hours", (held or {}).get("copy"), conf, now) if name == "offsite" \
            else conf["backup_max_age_hours"]
        if report is None:
            text = f"The {label} has no readable report, so whether it works is not known."
        elif report.get("ok") is not True:
            text = f"The last {label} failed."
        elif at is None or now - at > limit * 3600:
            text = f"The {label} has not finished" + (f" for {_age_text(now - at)}." if at else " at a known time.")
        else:
            continue
        problems.append((f"backup:job:{name}", text))
    return problems


def idle_sign_problems(folder: Path) -> list:
    """[(key, text)] when the nightly backups have started twice in a row without knowing whether the PC is idle
    (sphere-server k8s scripts/night-backups.py counts those nights)."""
    try:
        nights = int(json.loads((Path(folder) / "idle-sign.json").read_text(encoding="utf-8"))["missing_nights"])
    except (OSError, ValueError, KeyError, TypeError):
        return []
    if nights < 2:
        return []
    return [("backup:idle-sign", f"For {nights} nights nothing has told the nightly backups whether the PC is idle, so they "
             "start at 01:00 without waiting, also while it is in use. What to do: check that the scheduled task "
             "SphereIdleSign runs, or sign in if nobody has.")]


def jobs_text(reports: dict, problems: list, now: float | None = None) -> str:
    now, bad = now or time.time(), dict(problems)
    lines = [f"Problem: {text}" for text in bad.values()]
    for name, report in reports.items():
        if f"backup:job:{name}" not in bad:
            lines.append(f"{JOB_NAMES.get(name, name + ' backup').capitalize()}: fine, finished {_age_text(now - _iso(report['finished']))} ago.")
    return "\n".join(lines)


def backup_text(status: dict) -> str:
    if not status.get("folder"):
        return "No database backups found."
    total = sum(status["dumps"].values())
    lines = [f"Newest backup: {status['folder']}, {_age_text(status['age'])} old, {len(status['dumps'])} "
             f"databases, {_mb(total)} in all. Kept 14 days on this PC."]
    lines += [f"Problem: {text}" for _, text in status["problems"]]
    return "\n".join(lines)


# ---- the database cluster's own (base) backups -------------------------------------------------------

DB_CLUSTER = "pg"
WHAT_TO_DO = " What to do:"   # the rest of a text after this is left out once the problem is over


def without_advice(text: str) -> str:
    return text.split(WHAT_TO_DO)[0]


def ended_for_game(folder: Path) -> set[str]:
    """Names of the base backups that sphere-server's k8s scripts/night-backups.py ended itself, because a game was
    running. Unreadable: none, so that such a one counts as failed."""
    try:
        doc = json.loads((Path(folder) / "base-backup-stopped.json").read_text(encoding="utf-8"))
        return {e["backup"] for e in doc["ended"]}
    except (OSError, ValueError, KeyError, TypeError):
        return set()


def base_backup_status(doc, conf: dict, now: float | None = None, for_game=(), held: dict | None = None) -> dict | None:
    """{"age", "problems": [(key, text)], "waiting": [(key, text)]} from the operator's Backup objects (kubectl's JSON
    list), or None when `doc` is no such list: then nothing is known, which is neither fine nor a problem. "waiting"
    is no problem yet because a backup is running (a PC that was off starts the missed one at boot), but it keeps an
    alert open that was told.

    `for_game`: names of those ended because a game was running. They are no failure; one before or after them counts
    as ever. `held` (see held_for_game): while a game is why the next one waits, the newest good one may be older.

    The objects and not the cluster's status fields: those stay empty for backups made through a plugin."""
    now = now or time.time()
    items = doc.get("items") if isinstance(doc, dict) else None
    if not isinstance(items, list):
        return None
    good, ended, running = None, None, False   # ended: (created, phase) of the newest finished one, a game's aside
    finished = []                              # (created, was it ended for a game)
    for b in items:
        if ((b.get("spec") or {}).get("cluster") or {}).get("name") != DB_CLUSTER:
            continue
        status = b.get("status") or {}
        phase, created = status.get("phase"), _iso((b.get("metadata") or {}).get("creationTimestamp")) or 0
        if phase == "completed":
            good = max(good or 0, _iso(status.get("stoppedAt")) or created)
        game = phase == "failed" and (b.get("metadata") or {}).get("name") in for_game
        if phase in ("completed", "failed"):
            finished.append((created, game))
            ended = ended if game else max(ended or (0, ""), (created, phase))
        elif now - created < conf["base_backup_run_hours"] * 3600:
            running = True
    problems = []
    if ended and ended[1] == "failed":
        left = (f"The newest good one is {_age_text(now - good)} old." if good else "There is no good one.")
        problems.append(("basebackup:failed", f"The last base backup of the PostgreSQL cluster failed (started "
                         f"{_utc(ended[0])}). {left}{WHAT_TO_DO} start one by hand at a quiet time, or wait for the next "
                         "nightly one. Delete no older backup until one has succeeded."))
    in_a_row = 0
    for _, game in sorted(finished, reverse=True):
        if not game:
            break
        in_a_row += 1
    if in_a_row >= 3:
        problems.append(("basebackup:ended", f"The last {in_a_row} base backups of the PostgreSQL cluster were ended "
                         "because a game was running." + (f" The newest good one is {_age_text(now - good)} old." if good else "")))
    limit = _max_age_hours("base_backup_max_age_hours", (held or {}).get("base"), conf, now)
    late = waiting = []
    if good is None:
        late = [("basebackup:none", f"The PostgreSQL cluster has no good base backup.{WHAT_TO_DO} start one by hand and "
                 "check that the nightly schedule is on.")]
    elif now - good > limit * 3600:
        late = [("basebackup:stale", f"The newest good base backup of the PostgreSQL cluster is "
                         f"{_age_text(now - good)} old; it is made every night.{WHAT_TO_DO} check that the nightly "
                         "schedule is on and the backup store answers, then start one by hand at a quiet time.")]
    if running:
        late, waiting = [], late
    return {"age": now - good if good is not None else None, "problems": problems + late, "waiting": waiting}


def _utc(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def base_backup_unread(state: dict, conf: dict, now: float) -> list[tuple[str, str]]:
    """The problem to tell when the backups could not be read for as long as a good one may be old, look after look.
    A gap between two looks (the PC was off) starts the count again: nobody was looking."""
    seen = state.get("base_unread") or {}
    if not seen or now - seen["last"] > 3 * 3600:
        seen = {"since": now}
    state["base_unread"] = {"since": seen["since"], "last": now}
    if now - seen["since"] <= conf["base_backup_max_age_hours"] * 3600:
        return []
    return [("basebackup:unread", "The base backups of the PostgreSQL cluster could not be looked at for "
             f"{_age_text(now - seen['since'])}, so it is unknown whether they still work.{WHAT_TO_DO} check that the "
             "cluster runs and answers.")]


def base_backup_text(status: dict | None) -> str:
    if status is None:
        return "The cluster did not answer, so the state of its base backups is unknown."
    lines = [f"Newest good base backup of the PostgreSQL cluster: {_age_text(status['age'])} old."
             if status["age"] is not None else "No good base backup of the PostgreSQL cluster."]
    lines += [f"Problem: {text}" for _, text in status["problems"]]
    return "\n".join(lines)


# ---- restore test ----------------------------------------------------------------------------------

def read_restore(folder: Path):
    try:
        return json.loads((Path(folder) / "restore-check.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _iso(text):
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
    except (TypeError, ValueError):
        return None


def restore_status(result, conf: dict, previous_tables: dict | None = None, now: float | None = None) -> dict:
    """{"problems": [(key, text)], "tables": {db: n}} from the restore test's result file."""
    now = now or time.time()
    if not result:
        return {"problems": [("restore:none", "The monthly backup restore test has never run (no result file).")],
                "tables": {}}
    problems = []
    at = _iso(result.get("finished") or result.get("at"))
    if at is None or now - at > conf["restore_max_age_days"] * 86400:
        when = f"{_age_text(now - at)} ago" if at else "at an unknown time"
        problems.append(("restore:stale", f"The last backup restore test ran {when}: the monthly job is not running."))
    dbs = result.get("databases") or {}
    if result.get("error"):
        problems.append(("restore:failed", f"The backup restore test failed: {str(result['error'])[:160]}."))
    failed = sorted(name for name, d in dbs.items() if not d.get("ok"))
    if failed:
        problems.append(("restore:failed", "The backup restore test could not restore: " + ", ".join(failed) + "."))
    tables = {name: int(d.get("tables") or 0) for name, d in dbs.items()}
    for name, n in sorted(tables.items()):
        was = (previous_tables or {}).get(name)
        if was and n < was:
            problems.append((f"restore:tables:{name}", f"The restored {name} database has {n} tables, down from "
                                                        f"{was} at the test before."))
    return {"problems": problems, "tables": tables, "at": at, "folder": result.get("folder")}


def restore_text(result, status: dict, now: float | None = None) -> str:
    now = now or time.time()
    if not result:
        return "The backup restore test has not run yet."
    dbs = result.get("databases") or {}
    rows = sum(int(d.get("rows") or 0) for d in dbs.values())
    ok = sum(1 for d in dbs.values() if d.get("ok"))
    at = status.get("at")
    head = (f"Last restore test: {_age_text(now - at)} ago, backup {result.get('folder')}: {ok} of {len(dbs)} "
            f"databases restored into a scratch server, about {rows:,} rows.") if at else "Last restore test: time unknown."
    return "\n".join([head] + [f"Problem: {text}" for _, text in status["problems"]])


# ---- deploy drift ----------------------------------------------------------------------------------

def image_commit(image: str):
    """(short commit, dirty) from a registry.sphere:5000/<app>:<stamp>-<commit>[-dirty][@sha256:<digest>] image, else None."""
    m = TAG_COMMIT.search(image or "")
    return (m.group(1), bool(m.group(2))) if m else None


def workloads(doc: dict) -> dict:
    """{name: image} for each Deployment/StatefulSet in `kubectl get deploy,sts -o json` that has an
    image tag carrying a commit (the first such container)."""
    out = {}
    for item in doc.get("items", []):
        name = (item.get("metadata") or {}).get("name")
        containers = (((item.get("spec") or {}).get("template") or {}).get("spec") or {}).get("containers") or []
        for c in containers:
            image = c.get("image") or ""
            if "registry.sphere:5000/" in image:
                out[name] = image
                break
    return out


def git(repo: Path, *args, timeout=20) -> str | None:
    env = dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0")
    try:
        done = subprocess.run(["git", "-c", "core.autocrlf=true", "-c", "core.filemode=false", "-C", str(repo), *args],
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                              env=env, creationflags=NO_WINDOW, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def drift_row(app: str, deployed: str | None, dirty_build: bool, repo: Path, sub: str, git_fn=git) -> dict:
    """How far the running build is behind its repo's HEAD (commits touching `sub` only)."""
    row = {"app": app, "deployed": (deployed or "")[:10], "dirty_build": dirty_build, "behind": None,
           "subjects": [], "note": ""}
    if not deployed:
        row["note"] = "no build commit (built outside git)"
        return row
    head = git_fn(repo, "rev-parse", "HEAD")
    if not head:
        row["note"] = "repo not readable"
        return row
    row["head"] = head[:10]
    if git_fn(repo, "cat-file", "-e", f"{deployed}^{{commit}}") is None:   # "" = found, None = not
        row["note"] = "running commit is not in the repo (built from another clone or a rewritten history)"
        return row
    span = f"{deployed}..HEAD"
    paths = ["--", sub] if sub else []
    count = git_fn(repo, "rev-list", "--count", span, *paths)
    row["behind"] = int(count) if count and count.isdigit() else None
    if row["behind"]:
        log = git_fn(repo, "log", "--format=%s", "-n", "5", span, *paths) or ""
        row["subjects"] = [s[:90] for s in log.splitlines() if s.strip()]
    if row["behind"] is None:
        row["note"] = "could not compare"
    return row


def drift_text(rows: list[dict]) -> str:
    behind = [r for r in rows if r.get("behind")]
    lines = []
    if behind:
        lines.append("Committed but not running:")
        for r in sorted(behind, key=lambda r: -r["behind"]):
            subj = "; ".join(r["subjects"][:3])
            more = f" (+{r['behind'] - 3} more)" if r["behind"] > 3 else ""
            lines.append(f"- {r['app']}: {r['behind']} commit{'s' if r['behind'] != 1 else ''} behind: {subj}{more}")
    else:
        lines.append("Every app with build info runs its repo's newest commit.")
    dirty = [r["app"] for r in rows if r.get("dirty_build")]
    if dirty:
        lines.append("Built from uncommitted changes: " + ", ".join(sorted(dirty)) + ".")
    unknown = [f"{r['app']} ({r['note']})" for r in rows if r.get("note")]
    if unknown:
        lines.append("Unknown: " + "; ".join(sorted(unknown)) + ".")
    return "\n".join(lines)


def drift_digest(rows: list[dict]) -> str:
    """The daily DM: only the apps behind, one line each."""
    behind = sorted((r for r in rows if r.get("behind")), key=lambda r: -r["behind"])
    if not behind:
        return ""
    lines = ["**Deploy drift**: committed work not running yet"]
    for r in behind:
        first = r["subjects"][0] if r["subjects"] else ""
        lines.append(f"- {r['app']}: {r['behind']} behind ({first})")
    return "\n".join(lines)


# ---- memory growth ---------------------------------------------------------------------------------

def memory_growth(doc: dict, conf: dict, now: float | None = None) -> list[dict]:
    """Apps whose private memory has risen steadily since their last restart. `doc` is sphere-metrics'
    /api/history answer (rows [time, cpu, cpu max, private MB, working set MB])."""
    now = now or doc.get("time") or time.time()
    found = []
    for sid, rows in (doc.get("series") or {}).items():
        if sid in MEMORY_SKIP or len(rows) < 3:
            continue
        rows = [r for r in rows if len(r) >= 4 and r[3] is not None]
        if not rows or now - rows[-1][0] > 86400:
            continue               # gone (moved or retired)
        start = 0
        for i in range(1, len(rows)):
            if rows[i][3] < rows[i - 1][3] * 0.75:
                start = i          # a drop of over a quarter: a restart or a big free; count from there
        run = rows[start:]
        if len(run) < 4 or run[-1][0] - run[0][0] < conf["memory_min_days"] * 86400:
            continue
        first, last = run[0][3], run[-1][3]
        if first <= 0:
            continue
        grew = last - first
        steps = [b[3] - a[3] for a, b in zip(run, run[1:])]
        rising = sum(1 for s in steps if s >= -max(1.0, a_tol(run))) / len(steps)
        if grew >= conf["memory_min_mb"] and grew / first * 100 >= conf["memory_min_pct"] and rising >= 0.7:
            found.append({"id": sid, "from_mb": round(first), "to_mb": round(last),
                          "days": round((run[-1][0] - run[0][0]) / 86400, 1),
                          "pct": round(grew / first * 100)})
    return sorted(found, key=lambda f: -(f["to_mb"] - f["from_mb"]))


def a_tol(run) -> float:
    """Noise allowed in one step: 2% of the run's median."""
    values = sorted(r[3] for r in run)
    return values[len(values) // 2] * 0.02


def memory_text(found: list[dict]) -> str:
    if not found:
        return "No app's memory is climbing steadily."
    return "Memory climbing since the last restart:\n" + "\n".join(
        f"- {f['id']}: {f['from_mb']} MB to {f['to_mb']} MB over {f['days']} days (+{f['pct']}%)" for f in found)


# ---- sign-ins --------------------------------------------------------------------------------------

def read_url(path: Path = GATEWAY_ENV) -> str | None:
    if path == GATEWAY_ENV and throwaway_pg.testing():
        return None      # the gateway's live records are not for a test to read
    try:
        for line in Path(path).read_text(encoding="utf-8-sig").splitlines():
            if line.startswith("DATABASE_URL="):
                return line.split("=", 1)[1].strip()
    except OSError:
        pass
    return None


def read_signins(url: str, since_ms: int) -> list[dict]:
    """The gateway's sign-in records since a time, newest first. Read-only: a READ ONLY transaction,
    one SELECT, nothing else (the gateway owns this table)."""
    import psycopg
    kw = {"connect_timeout": 5, "application_name": "nova-ops-watch",
          "options": "-c statement_timeout=10000 -c default_transaction_read_only=on"}
    if urlsplit(url).hostname == "localhost" and "hostaddr=" not in url:
        kw["hostaddr"] = "127.0.0.1"
    with psycopg.connect(url, **kw) as conn:
        conn.read_only = True
        rows = conn.execute("SELECT value FROM sphere_state WHERE kind = 'signins' AND (value->>'at')::bigint >= %s",
                            (int(since_ms),)).fetchall()
    out = [r[0] if isinstance(r[0], dict) else json.loads(r[0]) for r in rows]
    return sorted(out, key=lambda e: -int(e.get("at") or 0))


def _clean(value, limit=60) -> str:
    text = re.sub(r"[\x00-\x1f\x7f]", " ", str(value or "")).strip()
    return text[:limit]


def signin_summary(events: list[dict], days: int, older: list[dict] | None = None) -> dict:
    """Counts and the notable entries. `older` = records from before the window (to tell new addresses)."""
    by_outcome, fail_ips, countries = {}, {}, {}
    for e in events:
        by_outcome[e.get("outcome") or "?"] = by_outcome.get(e.get("outcome") or "?", 0) + 1
        if e.get("outcome") in ("failure", "blocked"):
            ip = _clean(e.get("ip"), 45)
            fail_ips[ip] = fail_ips.get(ip, 0) + 1
            c = _clean(e.get("country"), 4) or "?"
            countries[c] = countries.get(c, 0) + 1
    seen = {e.get("ip") for e in older or []}
    new_ips = []
    for e in sorted(events, key=lambda e: int(e.get("at") or 0)):
        if e.get("outcome") == "success" and e.get("ip") not in seen:
            seen.add(e.get("ip"))
            new_ips.append(e)
    failures = [e for e in events if e.get("outcome") in ("failure", "blocked")][:8]
    return {"days": days, "total": len(events), "by_outcome": by_outcome,
            "fail_ips": sorted(fail_ips.items(), key=lambda kv: -kv[1])[:5],
            "fail_countries": sorted(countries.items(), key=lambda kv: -kv[1])[:5],
            "new_addresses": [_row(e) for e in new_ips[-5:]] if older is not None else [],
            "recent_failures": [_row(e) for e in failures]}


def _row(e: dict) -> str:
    at = datetime.fromtimestamp(int(e.get("at") or 0) / 1000).strftime("%m-%d %H:%M")
    parts = [at, _clean(e.get("outcome"), 10), _clean(e.get("method"), 20), _clean(e.get("reason"), 40),
             "user " + _clean(e.get("user"), 40) if e.get("user") else "", _clean(e.get("ip"), 45),
             _clean(e.get("country"), 4), _clean(e.get("device"), 40), _clean(e.get("site"), 40)]
    flags = e.get("flags")
    if flags:
        parts.append("flags " + _clean(",".join(map(str, flags)) if isinstance(flags, list) else flags, 40))
    return " | ".join(p for p in parts if p)


def signin_text(s: dict) -> str:
    counts = ", ".join(f"{n} {k}" for k, n in sorted(s["by_outcome"].items())) or "none"
    lines = [f"Gateway sign-in attempts, last {s['days']} days: {s['total']} ({counts})."]
    if s["fail_ips"]:
        lines.append("Failed or blocked by address: " + ", ".join(f"{ip} x{n}" for ip, n in s["fail_ips"]) + ".")
    if s["fail_countries"]:
        lines.append("Failed by country: " + ", ".join(f"{c} x{n}" for c, n in s["fail_countries"]) + ".")
    if s["new_addresses"]:
        lines.append("Successful sign-ins from addresses not seen before in the log:")
        lines += [f"- {r}" for r in s["new_addresses"]]
    if s["recent_failures"]:
        lines.append("Newest failures:")
        lines += [f"- {r}" for r in s["recent_failures"]]
    lines.append("The gateway already DMs each lockout, new address and repeated failure as it happens; full "
                 "log under Sign-in activity in the auth portal.")
    return "\n".join(lines)


# ---- alert bookkeeping -----------------------------------------------------------------------------

def reconcile(state: dict, problems: list[tuple[str, str]], now: float, clear_after: dict | None = None):
    """Which problems are new (to tell) and which are over (to tell as cleared).
    state["open"] = {key: {"text", "since", "last_seen"}}. A key whose prefix is in clear_after is called
    over only after that many seconds without being seen (memory growth flickers near its threshold)."""
    open_ = state.setdefault("open", {})
    seen = {}
    for key, text in problems:
        seen[key] = text
    new = []
    for key, text in seen.items():
        if key in open_:
            open_[key].update(text=text, last_seen=now)
        else:
            open_[key] = {"text": text, "since": now, "last_seen": now}
            new.append(text)
    cleared = []
    for key in list(open_):
        if key in seen:
            continue
        wait = next((secs for prefix, secs in (clear_after or {}).items() if key.startswith(prefix)), 0)
        if now - open_[key]["last_seen"] >= wait:
            cleared.append(open_.pop(key)["text"])
    return new, cleared
