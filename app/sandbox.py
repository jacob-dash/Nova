"""Runs a program she wrote in the cluster's sandbox, never on this PC.

One run is one pod in the Kubernetes namespace `sandbox`: it starts, runs the program on
gVisor's own kernel (not the node's), and is deleted. It has no network device unless the run
asks for the internet, and then only the public internet: not this PC, not the other apps,
not the home network. The rules live in the cluster (sphere-server/k8s/apps/sandbox), so they
hold whatever this file sends; this file only asks for a run and reads what came back.

The cluster's address, the token and the image are in a JSON file the cluster kit writes
(scripts/apply-sandbox.sh); config.json names it: "sandbox": {"config": "<path>"}.
"""
import asyncio
import base64
import calendar
import io
import json
import secrets
import ssl
import tarfile
import time
from pathlib import Path, PurePosixPath

import httpx

LANGUAGES = {"python": "python", "py": "python", "python3": "python", "bash": "bash", "sh": "bash", "shell": "bash"}
MAX_TIMEOUT = 900          # the cluster refuses a pod that asks for more than 960 s
MAX_MEMORY_MB = 2048
MAX_INPUT = 700_000        # code + input files; a ConfigMap holds 1 MiB, base64 takes a third of it
OUTPUT_LIMIT = 1 << 20     # what the program may print before the rest is dropped
FILES_LIMIT = 4 << 20      # what it may hand back from ./out
START_PATIENCE = 120       # image pull and scheduling, before the program's own time starts
STALE = 20 * 60            # a pod this old was left by a run that never came back for it


class SandboxError(RuntimeError):
    """The run could not be made, as opposed to a program that ran and failed."""


def settings(cfg) -> dict | None:
    """The sandbox to use, or None when there is none. Never raises."""
    conf = (cfg or {}).get("sandbox") or {}
    if conf.get("enabled") is False or not conf.get("config"):
        return None
    try:
        found = json.loads(Path(conf["config"]).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not all(found.get(key) for key in ("api", "token", "ca", "image", "namespace")):
        return None
    runtime = found.get("runtime") or {}
    found["runtime"] = {"offline": runtime.get("offline") or "gvisor-offline", "internet": runtime.get("internet") or "gvisor"}
    found["timeout"] = int(conf.get("timeout") or 60)
    found["memory_mb"] = int(conf.get("memory_mb") or 768)
    return found


def language(name) -> str:
    key = str(name or "python").strip().lower()
    if key not in LANGUAGES:
        raise SandboxError("language must be python or bash")
    return LANGUAGES[key]


def manifest(conf, name, network, timeout, memory_mb) -> dict:
    """The pod of one run. Everything here is also required by the cluster's own rules."""
    return {
        "apiVersion": "v1", "kind": "Pod",
        "metadata": {"name": name, "labels": {"app": "sandbox-run", "sandbox.sphere/net": "public" if network else "none"}},
        "spec": {
            "runtimeClassName": conf["runtime"]["internet" if network else "offline"],
            "automountServiceAccountToken": False, "enableServiceLinks": False, "restartPolicy": "Never",
            "activeDeadlineSeconds": timeout + 30, "terminationGracePeriodSeconds": 1,
            # Public resolvers: a run cannot ask the cluster's DNS what else lives here.
            "dnsPolicy": "None", "dnsConfig": {"nameservers": ["1.1.1.1", "9.9.9.9"]},
            "securityContext": {"runAsNonRoot": True, "runAsUser": 10001, "runAsGroup": 10001, "fsGroup": 10001,
                                "seccompProfile": {"type": "RuntimeDefault"}},
            "containers": [{
                "name": "run", "image": conf["image"],
                "resources": {"limits": {"memory": f"{memory_mb}Mi", "cpu": "2", "ephemeral-storage": "64Mi"},
                              "requests": {"memory": "64Mi", "cpu": "50m", "ephemeral-storage": "16Mi"}},
                "securityContext": {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True,
                                    "capabilities": {"drop": ["ALL"]}},
                "volumeMounts": [{"name": "in", "mountPath": "/in", "readOnly": True},
                                 {"name": "work", "mountPath": "/work"}, {"name": "tmp", "mountPath": "/tmp"}],
            }],
            # Scratch space is memory: what the program writes counts against its memory limit, which
            # is a hard stop. A disk-backed emptyDir's limit is only checked by the kubelet now and
            # then (measured: 3 GB written to a 512 MB volume in a minute, and nothing stopped it).
            "volumes": [{"name": "in", "configMap": {"name": name}},
                        {"name": "work", "emptyDir": {"medium": "Memory", "sizeLimit": f"{memory_mb}Mi"}},
                        {"name": "tmp", "emptyDir": {"medium": "Memory", "sizeLimit": f"{memory_mb}Mi"}}],
        },
    }


def payload(conf, name, lang, code, files, network, timeout, marker) -> dict:
    """The ConfigMap the pod reads: the program, its input files, and how to run it."""
    keys, data = {}, {"code": base64.b64encode(code.encode("utf-8")).decode()}
    for index, (filename, content) in enumerate(files):
        keys[f"f{index}"] = filename
        data[f"f{index}"] = base64.b64encode(content).decode()
    spec = {"lang": lang, "timeout": timeout, "marker": marker, "files": keys,
            "output_limit": OUTPUT_LIMIT, "files_limit": FILES_LIMIT}
    if network and conf.get("canary"):
        spec["canary"] = conf["canary"]   # the program starts once this private address refuses it
    data["spec.json"] = base64.b64encode(json.dumps(spec).encode()).decode()
    return {"apiVersion": "v1", "kind": "ConfigMap", "metadata": {"name": name, "labels": {"app": "sandbox-run"}},
            "binaryData": data}


def unpacked(blob: bytes) -> list[tuple[str, bytes]]:
    """Files out of the run's tar. Names are made safe here: the tar was written inside the sandbox."""
    found = []
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tar:
        for member in tar:
            if not member.isfile() or member.size > FILES_LIMIT:
                continue
            parts = [p for p in PurePosixPath(member.name).parts if p not in ("", ".", "..", "/")]
            name = "_".join(parts)[-120:].lstrip(".") or "file"
            name = "".join(c if c.isalnum() or c in "._- ()" else "_" for c in name)
            found.append((name, tar.extractfile(member).read()))
            if len(found) >= 64:
                break
    return found


def parsed(log: str, marker: str) -> dict:
    """Splits a pod's log into what the program printed and what the runner said after it."""
    head, found, tail = log.partition(f"\n{marker} result ")
    if not found and log.startswith(f"{marker} result "):
        head, found, tail = "", True, log[len(marker) + 8:]
    if not found:
        return {"output": log, "files": []}
    line, _, rest = tail.partition("\n")
    try:
        result = json.loads(line)
    except ValueError:
        result = {}
    files = []
    if rest.startswith(f"{marker} files\n"):
        body = rest[len(marker) + 7:].partition(f"\n{marker} end")[0]
        try:
            files = unpacked(base64.b64decode(body))
        except (ValueError, tarfile.TarError, EOFError):
            result["files_error"] = "the files it left could not be read back"
    return dict(result, output=head, files=files)


class Sandbox:
    def __init__(self, conf: dict, transport=None):
        self.conf = conf
        self.base = f"{conf['api'].rstrip('/')}/api/v1/namespaces/{conf['namespace']}"
        self._transport = transport

    def client(self) -> httpx.AsyncClient:
        verify = ssl.create_default_context(cadata=self.conf["ca"]) if self._transport is None else True
        return httpx.AsyncClient(verify=verify, transport=self._transport, timeout=httpx.Timeout(20, connect=5),
                                 headers={"Authorization": f"Bearer {self.conf['token']}"})

    async def _send(self, http, method, path, **more):
        try:
            answer = await http.request(method, self.base + path, **more)
        except httpx.HTTPError as error:
            raise SandboxError(f"the cluster did not answer ({type(error).__name__}); is it running?") from None
        if answer.status_code == 404 and method in ("DELETE", "GET"):
            return None
        if answer.status_code >= 400:
            try:
                why = answer.json().get("message") or answer.text
            except ValueError:
                why = answer.text
            if "exceeded quota" in why:
                raise SandboxError("too many runs at once; wait for one to finish")
            raise SandboxError(f"the cluster refused ({answer.status_code}): {why[:300]}")
        return answer

    async def _sweep(self, http):
        """Removes what earlier runs left behind when Nova stopped mid-run."""
        for kind in ("pods", "configmaps"):
            try:
                listing = await self._send(http, "GET", f"/{kind}", params={"labelSelector": "app=sandbox-run"})
            except SandboxError:
                return
            for item in (listing.json().get("items") if listing else None) or []:
                made = item["metadata"].get("creationTimestamp", "")
                try:
                    age = time.time() - calendar.timegm(time.strptime(made, "%Y-%m-%dT%H:%M:%SZ"))
                except ValueError:
                    continue
                if age > STALE:
                    await self._remove(http, kind, item["metadata"]["name"])

    async def _remove(self, http, kind, name):
        try:
            await self._send(http, "DELETE", f"/{kind}/{name}", params={"gracePeriodSeconds": 0})
        except SandboxError:
            pass

    async def run(self, code: str, lang="python", files=(), network=False, timeout=None, memory_mb=None) -> dict:
        """Runs the program and returns {output, exit, seconds, timed_out, files: [(name, bytes)], ...}.

        files: (name, bytes) pairs put beside the program. Raises SandboxError when no run happened."""
        lang = language(lang)
        timeout = max(5, min(int(timeout or self.conf["timeout"]), MAX_TIMEOUT))
        memory_mb = max(64, min(int(memory_mb or self.conf["memory_mb"]), MAX_MEMORY_MB))
        files = [(Path(name).name, bytes(content)) for name, content in files]
        if len(code.encode("utf-8")) + sum(len(content) for _name, content in files) > MAX_INPUT:
            raise SandboxError(f"the program and its files are over {MAX_INPUT // 1000} KB together")
        name, marker = f"run-{secrets.token_hex(6)}", secrets.token_hex(12)
        started = time.monotonic()
        async with self.client() as http:
            await self._sweep(http)
            await self._send(http, "POST", "/configmaps", json=payload(self.conf, name, lang, code, files, network, timeout, marker))
            try:
                await self._send(http, "POST", "/pods", json=manifest(self.conf, name, network, timeout, memory_mb))
                state = await self._finished(http, name, timeout)
                log = await self._send(http, "GET", f"/pods/{name}/log", params={"limitBytes": 16 << 20})
                result = parsed(log.text if log else "", marker)
            finally:
                # shield: a cancelled turn still takes its pod down
                await asyncio.shield(asyncio.gather(self._remove(http, "pods", name), self._remove(http, "configmaps", name)))
        result.setdefault("exit", state.get("exit"))
        result["seconds"] = round(time.monotonic() - started, 1)
        result["lang"], result["network"] = lang, bool(network)
        if state.get("reason") == "OOMKilled":
            result["error"] = f"it used more than its {memory_mb} MB of memory and was stopped"
        elif state.get("reason") == "DeadlineExceeded" and not result.get("timed_out"):
            result["timed_out"] = True
        elif state.get("reason") in ("Evicted",):
            result["error"] = "it filled its disk space and was stopped"
        elif state.get("problem"):
            result["error"] = state["problem"]
        return result

    async def _finished(self, http, name, timeout) -> dict:
        """Waits for the pod to end. {exit, reason} of its container, or {problem} when it never ran."""
        give_up = time.monotonic() + START_PATIENCE + timeout + 45
        waiting_since, pause = time.monotonic(), 0.25
        while time.monotonic() < give_up:
            answer = await self._send(http, "GET", f"/pods/{name}")
            if answer is None:
                return {"problem": "the run disappeared before it finished"}
            status = answer.json().get("status") or {}
            phase = status.get("phase")
            states = [c.get("state") or {} for c in status.get("containerStatuses") or []]
            ended = next((s["terminated"] for s in states if s.get("terminated")), None)
            if phase in ("Succeeded", "Failed"):
                if ended:
                    return {"exit": ended.get("exitCode"), "reason": ended.get("reason")}
                return {"reason": status.get("reason"), "problem": None if status.get("reason") == "DeadlineExceeded"
                        else (status.get("message") or "the run failed before the program started")}
            stuck = next((s["waiting"] for s in states if s.get("waiting")), None)
            if stuck and stuck.get("reason") in ("ErrImagePull", "ImagePullBackOff", "InvalidImageName",
                                                 "CreateContainerConfigError", "CreateContainerError", "RunContainerError"):
                return {"problem": f"the run could not start ({stuck['reason']}): {str(stuck.get('message') or '')[:200]}"}
            if phase == "Pending" and time.monotonic() - waiting_since > START_PATIENCE:
                return {"problem": "the run did not start within two minutes"}
            await asyncio.sleep(pause)
            pause = min(pause * 1.3, 1.5)
        return {"problem": "the run did not finish in time"}


def clipped(text: str, room=3000) -> str:
    """The start and the end of long output: errors are at the end, context at the start."""
    text = text.strip("\n")
    if len(text) <= room:
        return text
    head, tail = text[: room // 3], text[-(room - room // 3):]
    return f"{head}\n[... {len(text) - len(head) - len(tail):,} characters left out; the whole output is in the run's folder ...]\n{tail}"
