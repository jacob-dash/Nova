"""The k3s cluster's health, for the App Monitor (services "cluster" and "hostlink").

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
import subprocess
import time

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
DISTRO = "sphere"
PODS_EVERY = 60        # seconds between pod lists
TASKS_EVERY = 30       # seconds between task looks
_cache = {}            # key -> (when, value)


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


async def task_state(name):
    """'Running', 'Ready', 'Disabled', ... or 'missing'."""
    async def look():
        try:
            code, out, _ = await _cmd(["schtasks", "/Query", "/TN", name, "/FO", "CSV", "/NH"], 10)
        except (OSError, TimeoutError):
            return "unknown"
        if code != 0:
            return "missing"
        rows = list(csv.reader(io.StringIO(out.decode("utf-8", "replace"))))
        states = [r[2] for r in rows if len(r) >= 3]
        return "Running" if "Running" in states else (states[0] if states else "unknown")
    return await _cached(("task", name), TASKS_EVERY, look)


def summarize_pods(doc):
    """{pods, ready, restarts, bad: [ns/name: why]} from `kubectl get pods -A -o json`."""
    pods = ready = restarts = 0
    bad = []
    for pod in doc.get("items", []):
        meta, status = pod.get("metadata", {}), pod.get("status", {})
        phase = status.get("phase")
        if phase == "Succeeded":
            continue                       # finished jobs (helm-install, backups)
        pods += 1
        name = f"{meta.get('namespace')}/{meta.get('name')}"
        containers = status.get("containerStatuses") or []
        restarts += sum(int(c.get("restartCount") or 0) for c in containers)
        is_ready = any(c.get("type") == "Ready" and c.get("status") == "True" for c in status.get("conditions") or [])
        if phase == "Running" and is_ready:
            ready += 1
            continue
        why = phase or "unknown"
        for c in containers:
            waiting = (c.get("state") or {}).get("waiting") or {}
            if waiting.get("reason"):
                why = waiting["reason"]
                break
        bad.append(f"{name}: {why}")
    return {"pods": pods, "ready": ready, "restarts": restarts, "bad": bad}


async def pods():
    async def look():
        try:
            code, out, err = await _cmd(["wsl.exe", "-d", DISTRO, "-u", "root", "-e", "k3s", "kubectl", "get", "pods",
                                         "-A", "-o", "json", "--request-timeout=15s"], 25)
        except (OSError, TimeoutError) as e:
            return {"error": f"{type(e).__name__}: {e}"[:160]}
        if code != 0:
            text = (err or out).decode("utf-8", "replace").replace("\x00", "").strip()
            return {"error": (text.splitlines() or ["kubectl failed"])[-1][:160]}
        try:
            return summarize_pods(json.loads(out))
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
    result["data"] = {"not_ready": look["bad"][:10]}
    db = _db_state()
    if look["bad"]:
        result.update(status="degraded", detail=f"{len(look['bad'])} of {look['pods']} pods not ready: "
                                                + "; ".join(look["bad"][:4]))
    elif db and db.get("state") == "down":
        result.update(status="degraded", detail=f"All {look['pods']} pods ready, but PostgreSQL can't be reached "
                                                "from Windows (hostlink port 5432); Nova is spooling her writes")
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
