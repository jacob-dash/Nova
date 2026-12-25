"""The k3s cluster's health, for the App Monitor (services "cluster" and "hostlink", and the parts of it
shown on the status page: "postgres", "valkey", "tunnel", "registry", "anubis", see pods_check).

Since 2026-12-09 the gateway, the tunnel connectors and PostgreSQL run in a single-node k3s inside
the WSL2 distro "sphere". Three things keep it serving:
    SphereCluster   the task that holds a WSL session open (WSL stops a distro about 15 s after its
                    last session ends, killing every pod)
    SphereHostlink  the task with the ssh reverse tunnel pods use to reach apps still on Windows
    the pods        every pod Running and Ready (Completed jobs aside)

Everything here runs in child processes (schtasks.exe, wsl.exe), never in a thread, and the pod
list is read at most once a minute: each look starts wsl.exe. When SphereCluster is not running,
wsl.exe is not started at all (it would boot the distro for 15 s and let it die again)."""
import asyncio
import csv
import io
import json
import re
import subprocess
import time

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
DISTRO = "sphere"
PODS_EVERY = 60        # seconds between pod lists
TASKS_EVERY = 30       # seconds between task looks
SETTLE = 120           # seconds a pod may be not ready (a rollout, one slow probe) before it counts
KEEP_LAST = 300        # seconds a look that ran out of time may answer with the last good one
_cache = {}            # key -> (when, value); ("good", key) -> the last look that got an answer


async def _cmd(args, timeout):
    proc = await asyncio.create_subprocess_exec(
        *args, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE, creationflags=NO_WINDOW)
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except (TimeoutError, asyncio.TimeoutError):
        proc.kill()
        await proc.wait()
        raise TimeoutError(f"{args[0]} took over {timeout} s")
    return proc.returncode, out, err


async def _cached(key, every, make):
    hit = _cache.get(key)
    if hit and time.monotonic() - hit[0] < every:
        return hit[1]
    value = await make()
    _cache[key] = (time.monotonic(), value)
    return value


def _good(key, value):
    _cache["good", key] = (time.monotonic(), value)
    return value


def _last_good(key, otherwise):
    """For a look that ran out of time. A PC at 100 % CPU takes over 10 s to start schtasks.exe, which says
    nothing about the cluster (2026-12-23: six parts shown down during Rust builds, every pod ready). An answer
    that did come, good or bad, always counts; only silence is bridged, and only for KEEP_LAST."""
    hit = _cache.get(("good", key))
    return hit[1] if hit and time.monotonic() - hit[0] < KEEP_LAST else otherwise


async def task_state(name):
    """'Running', 'Ready', 'Disabled', ... or 'missing'."""
    key = ("task", name)

    async def look():
        try:
            code, out, _ = await _cmd(["schtasks", "/Query", "/TN", name, "/FO", "CSV", "/NH"], 10)
        except TimeoutError:
            return _last_good(key, "unknown")
        except OSError:
            return "unknown"
        if code != 0:
            return _good(key, "missing")
        rows = list(csv.reader(io.StringIO(out.decode("utf-8", "replace"))))
        states = [r[2] for r in rows if len(r) >= 3]
        return _good(key, "Running" if "Running" in states else (states[0] if states else "unknown"))
    return await _cached(key, TASKS_EVERY, look)


# A pod that failed and whose owner makes a new one in its place (a Deployment's ReplicaSet, a Job): after the
# node restarts, the old ones stay listed as Failed ("Error") beside their replacements until the garbage
# collector's threshold, which on a single node is never reached. They are history, not a pod that is down
# (until 2026-12-21 eleven of them kept the cluster "degraded" for good). A StatefulSet's or a bare pod is
# replaced under its own name, so a Failed one of those is still the pod itself.
REPLACED_BY = ("ReplicaSet", "Job")


def _leftover(meta, phase):
    return phase == "Failed" and any(o.get("kind") in REPLACED_BY for o in meta.get("ownerReferences") or []
                                     if isinstance(o, dict))


# One-off runs of foreign or model-written code (Nova's run_code, cve proofs). They start, exit with whatever code
# the program gave and are deleted by their caller: none of it says anything about the cluster. On 2026-12-24 one
# proof that exited 2 and was not deleted kept it "degraded" for 9 hours.
RUNS = ("sandbox",)
# What a pod waits for while it is merely starting; any other reason (CrashLoopBackOff, ImagePullBackOff) counts at once.
STARTING = ("ContainerCreating", "PodInitializing")


def summarize_pods(doc):
    """{pods, ready, restarts, bad: [ns/name: why], starting: {ns/name: why}, each: [(ns/name, ready)]} from
    `kubectl get pods -A -o json`. starting: not ready, with nothing yet that says it failed (see _settled)."""
    pods = ready = restarts = 0
    bad, starting, each = [], {}, []
    for pod in doc.get("items", []):
        meta, status = pod.get("metadata", {}), pod.get("status", {})
        phase = status.get("phase")
        if phase == "Succeeded" or _leftover(meta, phase) or meta.get("namespace") in RUNS:
            continue                       # finished jobs (helm-install, backups), replaced pods, sandbox runs
        pods += 1
        name = f"{meta.get('namespace')}/{meta.get('name')}"
        containers = status.get("containerStatuses") or []
        restarts += sum(int(c.get("restartCount") or 0) for c in containers)
        is_ready = any(c.get("type") == "Ready" and c.get("status") == "True" for c in status.get("conditions") or [])
        each.append((name, phase == "Running" and is_ready))
        if phase == "Running" and is_ready:
            ready += 1
            continue
        waits = [w for w in (((c.get("state") or {}).get("waiting") or {}).get("reason") for c in containers) if w]
        failing = [w for w in waits if w not in STARTING]
        why = (failing or waits or [phase or "unknown"])[0]
        if failing or phase == "Failed":
            bad.append(f"{name}: {why}")
        else:
            starting[name] = why
    return {"pods": pods, "ready": ready, "restarts": restarts, "bad": bad, "starting": starting, "each": each}


def _settled(look):
    """Moves the pods that have been "starting" for SETTLE seconds of looks into bad."""
    now, before = time.monotonic(), _cache.get("starting", {})
    since = _cache["starting"] = {name: before.get(name, now) for name in look["starting"]}
    for name, when in since.items():
        if now - when >= SETTLE:
            look["bad"].append(f"{name}: {look['starting'].pop(name)}")
    return look


async def pods():
    async def look():
        try:
            code, out, err = await _cmd(["wsl.exe", "-d", DISTRO, "-u", "root", "-e", "k3s", "kubectl", "get", "pods",
                                         "-A", "-o", "json", "--request-timeout=15s"], 25)
        except TimeoutError as e:
            return _last_good("pods", {"error": f"{type(e).__name__}: {e}"[:160]})
        except OSError as e:
            return {"error": f"{type(e).__name__}: {e}"[:160]}
        if code != 0:
            text = (err or out).decode("utf-8", "replace").replace("\x00", "").strip()
            return _good("pods", {"error": (text.splitlines() or ["kubectl failed"])[-1][:160]})
        try:
            return _good("pods", _settled(summarize_pods(json.loads(out))))
        except ValueError as e:
            return {"error": f"unreadable pod list: {e}"[:160]}
    return await _cached("pods", PODS_EVERY, look)


def _db_state():
    try:
        from .db import database
        return database().status()
    except Exception:
        return None


async def cluster_check(service):
    result = dict(id=service["id"], name=service["name"], status="down", latency_ms=None, metrics={},
                  detail="No response", data={}, checked="SphereCluster task, then k3s pods (kubectl in WSL)")
    holder = await task_state("SphereCluster")
    if holder != "Running":
        result["detail"] = (f"The SphereCluster task is {holder.lower()}: WSL stops the distro without it, "
                            "so every pod is down")
        return result
    look = await pods()
    if "error" in look:
        result["detail"] = f"kubectl did not answer: {look['error']}"
        return result
    result["metrics"] = {"pods": look["pods"], "ready": look["ready"], "restarts": look["restarts"]}
    result["data"] = {"not_ready": look["bad"][:10], "starting": list(look["starting"])[:10]}
    db = _db_state()
    if look["bad"]:
        result.update(status="degraded", detail=f"{len(look['bad'])} of {look['pods']} pods not ready: "
                                                + "; ".join(look["bad"][:4]))
    elif db and db.get("state") == "down":
        result.update(status="degraded", detail=f"All {look['pods']} pods ready, but PostgreSQL can't be reached "
                                                "from Windows (hostlink port 5432); Nova is spooling her writes")
    elif look["starting"]:
        result.update(status="up", detail=f"{look['ready']} of {look['pods']} pods ready, the rest starting")
    else:
        result.update(status="up", detail=f"All {look['pods']} pods ready")
    if db:
        result["data"]["nova_db"] = {k: db.get(k) for k in ("state", "ready", "spooled")}
    return result


async def hostlink_check(service):
    result = dict(id=service["id"], name=service["name"], status="down", latency_ms=None, metrics={},
                  detail="No response", data={}, checked="SphereHostlink task")
    state = await task_state("SphereHostlink")
    if state == "Running":
        result.update(status="up", detail="Tunnel task running")
    else:
        result["detail"] = (f"The SphereHostlink task is {state.lower()}: pods (the gateway) can't reach the "
                            "apps on Windows, so those sites answer 502")
    return result


# Board card "Review 16": the parts' own metrics, read alongside the pod list (there is no Prometheus here).
# The tunnel connectors serve theirs on the node's loopback (hostNetwork), which WSL forwards to Windows' loopback:
# a plain HTTP read, no wsl.exe. CNPG's exporter (pg-1:9187) is reached through the API server's pod proxy: one
# wsl.exe at most every 5 minutes. A failed read never changes the pod verdict; only a bad reading does.
CONNECTOR_PORTS = {"a": 20251, "b": 20252}     # platform/cloudflared.yaml METRICS_PORT per connector
CNPG_METRICS = "/api/v1/namespaces/sphere-data/pods/pg-1:9187/proxy/metrics"
SCRAPE_EVERY = {"cloudflared": 60, "cnpg": 300}
NEAR_LIMIT = 0.85                               # share of max_connections that counts as "near the limit"
_METRIC = re.compile(r'^([A-Za-z_:][A-Za-z0-9_:]*)(?:\{(.*)\})?\s+(\S+)')
_LABEL = re.compile(r'([A-Za-z_][A-Za-z0-9_]*)="((?:[^"\\]|\\.)*)"')


def parse_metrics(text):
    """Prometheus text format -> [(name, {label: value}, float)]; comments and unreadable lines skipped."""
    rows = []
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        m = _METRIC.match(line)
        if not m:
            continue
        try:
            value = float(m.group(3))
        except ValueError:
            continue
        rows.append((m.group(1), dict(_LABEL.findall(m.group(2) or "")), value))
    return rows


def _total(rows, metric, **labels):
    """Sum of a metric's finite values whose labels include `labels`; None when it is not there at all."""
    hits = [v for n, lab, v in rows if n == metric and all(lab.get(k) == w for k, w in labels.items())]
    hits = [v for v in hits if v == v and v not in (float("inf"), float("-inf"))]
    return sum(hits) if hits else None


async def _get_local(port, path):
    """GET http://127.0.0.1:<port><path> -> body bytes. Plain asyncio (no thread, no wsl.exe)."""
    reader, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), 3)
    try:
        writer.write(f"GET {path} HTTP/1.0\r\nHost: 127.0.0.1\r\n\r\n".encode())
        await writer.drain()
        # To the end (HTTP/1.0: the server closes): read(n) returns the first piece that arrived, and a page cut
        # short has no ha_connections, which made the Tunnel row flap between up and degraded.
        raw = await asyncio.wait_for(reader.read(), 5)
    finally:
        writer.close()
    head, _, body = raw.partition(b"\r\n\r\n")
    if not head.startswith(b"HTTP/1.") or head.split(b" ", 2)[1:2] != [b"200"]:
        raise OSError(f"metrics answered {head[:40]!r}")
    return body


async def _cloudflared():
    async def look():
        connectors, errors = {}, 0
        for name, port in CONNECTOR_PORTS.items():
            try:
                rows = parse_metrics((await _get_local(port, "/metrics")).decode("utf-8", "replace"))
            except (OSError, TimeoutError, asyncio.TimeoutError):
                connectors[name] = None
                continue
            connectors[name] = int(_total(rows, "cloudflared_tunnel_ha_connections") or 0)
            errors += int(_total(rows, "cloudflared_tunnel_request_errors") or 0)
        live = [n for n in connectors.values() if n is not None]
        metrics = {"edge_connections": sum(live), "request_errors": errors}
        problem = "Connector without edge connections" if any(not n for n in connectors.values()) else None
        return {"metrics": metrics, "data": {"connectors": connectors}, "problem": problem}
    return await _cached("scrape:cloudflared", SCRAPE_EVERY["cloudflared"], look)


async def _cnpg():
    async def look():
        try:
            code, out, err = await _cmd(["wsl.exe", "-d", DISTRO, "-u", "root", "-e", "k3s", "kubectl", "get", "--raw",
                                         CNPG_METRICS, "--request-timeout=15s"], 25)
        except (OSError, TimeoutError) as e:
            return {"error": f"{type(e).__name__}: {e}"[:160]}
        if code != 0:
            text = (err or out).decode("utf-8", "replace").replace("\x00", "").strip()
            return {"error": (text.splitlines() or ["kubectl failed"])[-1][:160]}
        rows = parse_metrics(out.decode("utf-8", "replace"))
        conns = _total(rows, "cnpg_backends_total")
        limit = _total(rows, "cnpg_pg_settings_setting", name="max_connections")
        failed_at = _total(rows, "cnpg_pg_stat_archiver_last_failed_time") or 0
        archived_at = _total(rows, "cnpg_pg_stat_archiver_last_archived_time") or 0
        metrics = {k: int(v) for k, v in (
            ("connections", conns), ("max_connections", limit),
            ("wal_files", _total(rows, "cnpg_collector_pg_wal", value="count")),
            ("wal_bytes", _total(rows, "cnpg_collector_pg_wal", value="size")),
            ("db_bytes", _total(rows, "cnpg_pg_database_size_bytes"))) if v is not None}
        problem = None
        if conns is not None and limit and conns >= NEAR_LIMIT * limit:
            problem = "Connections near the limit"
        elif failed_at > archived_at:
            problem = "WAL archiving failing"
        elif _total(rows, "cnpg_collector_up") == 0:
            problem = "Reports a problem"
        return {"metrics": metrics, "data": {}, "problem": problem}
    return await _cached("scrape:cnpg", SCRAPE_EVERY["cnpg"], look)


SCRAPES = {"cloudflared": _cloudflared, "cnpg": _cnpg}


async def pods_check(service):
    """One part of the cluster (PostgreSQL, Valkey, the tunnel connectors, ...), from the same pod list as
    cluster_check: service["pods"] lists "<namespace>/<name prefix>" of its pods. Up when every one of them
    is ready (or one is only starting, see SETTLE), degraded when only some are, down when none is (or the cluster is not running). The details
    are fixed phrases: the status page shows them as they are (app/statuspage.py DETAILS)."""
    result = dict(id=service["id"], name=service["name"], status="down", latency_ms=None, metrics={},
                  detail="Not running", data={}, checked="k3s pods (kubectl in WSL), shared with the cluster check")
    if await task_state("SphereCluster") != "Running":
        return result
    look = await pods()
    if "error" in look:
        result["detail"] = "No response"
        return result
    prefixes = tuple(str(p) for p in service.get("pods") or ())
    mine = [(name, ok) for name, ok in look.get("each") or [] if prefixes and name.startswith(prefixes)]
    ready = sum(ok for _, ok in mine)
    result["metrics"] = {"pods": len(mine), "ready": ready}
    result["data"] = {"not_ready": [name for name, ok in mine if not ok][:10]}
    if not ready:
        result["detail"] = "No pod ready"
    elif ready < len(mine) and all(ok or name in look["starting"] for name, ok in mine):
        result.update(status="up", detail="A pod is starting")
    elif ready < len(mine):
        result.update(status="degraded", detail="Some pods not ready")
    else:
        result.update(status="up", detail="All pods ready")
    scrape = SCRAPES.get(service.get("scrape"))
    if scrape and ready:
        got = await scrape()
        if "error" in got:
            result["data"]["metrics_error"] = got["error"]
        else:
            result["metrics"].update(got["metrics"])
            result["data"].update(got["data"])
            if got["problem"] and result["status"] == "up":
                result.update(status="degraded", detail=got["problem"])
    return result
