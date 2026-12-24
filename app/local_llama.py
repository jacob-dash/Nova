"""Local models served by llama.cpp's llama-server, started when she needs one
and stopped after some idle minutes, so nothing holds GPU memory or RAM while
the model is not in use. Only one runs at a time, as they share one GPU, except one
set to run beside the others ("<prefix>_beside").

Each provider in models.py with "managed": "<prefix>" has its settings in
config.json under that prefix (qwen_..., qwen4_...):

    "<prefix>_server": path to llama-server.exe (qwen4 falls back to qwen_server)
    "<prefix>_model": path to the .gguf file
    "<prefix>_mmproj": vision projector .gguf, for a model that sees (optional)
    "<prefix>_draft": MTP drafter .gguf for faster generation (optional)
    "<prefix>_ctx": context length in tokens (20480: her instructions alone are ~6,000)
    "<prefix>_idle_seconds": how long it stays loaded after the last request (600); 0 keeps
        it loaded for good, and it is then loaded as soon as Nova starts
    "<prefix>_thinking": false to skip the model's thinking (3-5x faster replies; on the
        abliterated Qwen4 it also got facts wrong and dodged more), true or absent to keep it
    "<prefix>_parallel": request slots (1); 2 gives the vault's page reads and her summaries
        their own slot, so they no longer wipe the conversation's cached prompt
    "<prefix>_mtp": true to draft with the model's own multi-token-prediction head
        ("<prefix>_mtp_n" tokens at a time, 3)
    "<prefix>_reasoning_budget": most thinking tokens per reply (unset: no limit)
    "<prefix>_fit_target": GPU memory in MiB to leave free (llama.cpp's default is 1024);
        4608 leaves room for the vault's own small model beside the big one
    "<prefix>_mmap": true to memory-map the model (the default for a large one:
        its pages are file cache Windows can take back, and a reload after an
        idle stop is fast); false reads it in (less RAM for a small one)
    "<prefix>_gpu_layers": a layer count for the GPU (99: all of it) for a small model; no
        fit margin is set for it. llama.cpp's fitting still moves weights to RAM when the GPU
        is short (measured: with the desktop holding 6 of 8 GB, the 4B ran mostly in RAM)
    "<prefix>_beside": true to run beside the other local models instead of taking turns
        with them (the small vision model next to the big one, eyes.py). Kept loaded
        (idle_seconds 0), it is loaded before the others, whose fitting then fills only
        the GPU memory it leaves

Each start takes a free port on 127.0.0.1. On Windows the server is put in a
job object that kills it when Nova ends, however she ends, so a hard restart
never leaves a copy holding the GPU.

Leases: another program may use a model's server directly for a while (mcp.spherein.space, for the owner's other
PCs). lease() starts the model if that stops no other one, and it is not unloaded for being idle until the lease is
given back or LEASE_SECONDS are over. Her own conversation goes first: ensure() pays no attention to leases.
"""
import contextlib
import os
import secrets
import socket
import subprocess
import threading
import time
from pathlib import Path

import httpx

NO_WINDOW = 0x08000000 if os.name == "nt" else 0
DEFAULT_CTX = 20480
DEFAULT_IDLE = 600
LEASE_SECONDS = 660   # a lease ends by itself after this; longer than one request may take (600)
START_SECONDS = 300   # a 35 GB model read from disk the first time


class NotReady(RuntimeError):
    """The server could not be started; the message says why, without paths."""


class Taken(RuntimeError):
    """Starting this model would stop another one."""


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _job_for_children():
    """A Windows job object that kills everything in it when this process ends."""
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class BASIC(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class IO(ctypes.Structure):
        _fields_ = [(n, ctypes.c_uint64) for n in ("r", "w", "o", "rb", "wb", "ob")]

    class EXTENDED(ctypes.Structure):
        _fields_ = [("Basic", BASIC), ("Io", IO), ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]

    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.OpenProcess.restype = wintypes.HANDLE
    job = k32.CreateJobObjectW(None, None)
    info = EXTENDED()
    info.Basic.LimitFlags = 0x2000      # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    k32.SetInformationJobObject(wintypes.HANDLE(job), 9, ctypes.byref(info), ctypes.sizeof(info))
    return k32, job


def _get(cfg, prefix, key, default=None):
    value = cfg.get(f"{prefix}_{key}")
    if value in (None, "") and key == "server" and prefix != "qwen":
        value = cfg.get("qwen_server")
    return default if value in (None, "") else value


def command(cfg, port, prefix="qwen") -> list:
    """The llama-server command line for these settings."""
    cmd = [
        str(_get(cfg, prefix, "server", "")), "-m", str(_get(cfg, prefix, "model", "")),
        "--host", "127.0.0.1", "--port", str(port),
        "-c", str(int(_get(cfg, prefix, "ctx", DEFAULT_CTX))), "-np", str(int(_get(cfg, prefix, "parallel", 1))),
        "-fa", "on", "-ctk", "q8_0", "-ctv", "q8_0",   # half the KV cache memory
        "--jinja",                         # the model's own chat template, and its tool calls parsed
        "--no-webui", "--log-disable",
        "-cram", "0",                      # no host-RAM prompt cache (8 GB by default)
    ]
    if int(_get(cfg, prefix, "parallel", 1)) > 1:
        cmd += ["-kvu"]   # one shared pool: any slot may use the whole context
    if _get(cfg, prefix, "gpu_layers") not in (None, ""):
        # A small model meant to be wholly on the GPU. The fitting (on by default) still moves
        # weights to RAM if the GPU is short, rather than into shared GPU memory.
        cmd += ["-ngl", str(int(_get(cfg, prefix, "gpu_layers")))]
        return _rest(cfg, prefix, cmd)
    # As much on the GPU as fits, the rest (MoE experts first) in RAM. Never with -ngl: a layer
    # count turns the fitting off, and on Windows what does not fit then spills silently into
    # shared GPU memory (a 35B ran at 2.5 tokens/s with 23 GB of private RAM that way).
    cmd += ["--fit", "on"]
    if _get(cfg, prefix, "fit_target"):
        # GPU memory (MiB) the fitting leaves free, for another program's model (the vault's
        # page reader) that loads after this one; without it both crawl in shared memory.
        cmd += ["--fit-target", str(int(_get(cfg, prefix, "fit_target")))]
    return _rest(cfg, prefix, cmd)


def _rest(cfg, prefix, cmd) -> list:
    if _get(cfg, prefix, "mmproj"):
        cmd += ["--mmproj", str(_get(cfg, prefix, "mmproj"))]
    if _get(cfg, prefix, "reasoning_budget") not in (None, ""):
        # Thinking is cut off after this many tokens and the reply follows (one background
        # job thought past 3,000 tokens, minutes at ~22 tokens/s).
        cmd += ["--reasoning-budget", str(int(_get(cfg, prefix, "reasoning_budget")))]
    if _get(cfg, prefix, "mtp") and not _get(cfg, prefix, "draft"):
        # The model's own multi-token-prediction head drafts a few tokens that the full model
        # checks in one pass (the Qwen4 file has one: nextn_predict_layers = 1).
        cmd += ["--spec-type", "draft-mtp", "--spec-draft-n-max", str(int(_get(cfg, prefix, "mtp_n", 3)))]
    if _get(cfg, prefix, "draft"):
        cmd += ["--spec-type", "draft-mtp", "-md", str(_get(cfg, prefix, "draft")), "-ngld", "99",
                "--spec-draft-n-max", "3"]
    if not _get(cfg, prefix, "mmap", prefix != "qwen"):
        cmd += ["-lm", "none"]             # read the model in rather than memory-map it
    return cmd


def beside(cfg, prefix) -> bool:
    return bool(_get(cfg, prefix, "beside", False))


def _kept_beside(cfg, prefix) -> bool:
    return beside(cfg, prefix) and bool(_get(cfg, prefix, "model")) and \
        float(_get(cfg, prefix, "idle_seconds", DEFAULT_IDLE)) <= 0


def kept(cfg) -> list:
    """The prefixes to load when Nova starts (idle_seconds 0), those beside the others first."""
    from . import models
    found = [models.managed(models.spec(cfg, role)) for role in ("chat", "tools")]
    vision = str(cfg.get("vision_model") or "")
    if vision:
        found.append(vision)
    out = []
    for p in found:
        if p and p not in out and float(_get(cfg, p, "idle_seconds", DEFAULT_IDLE)) <= 0:
            out.append(p)
    return sorted(out, key=lambda p: not beside(cfg, p))


# Held while a gentle load looks whether another model runs and takes its own server's lock: one step, or two such loads
# each see an idle GPU and both start.
_CHOOSING = threading.Lock()


class Server:
    def __init__(self, prefix="qwen"):
        self.prefix = prefix
        self.lock = threading.Lock()
        self.proc = None
        self.url = None
        self.last_used = 0.0
        self.job = None
        self.watcher = None
        self.leases = {}       # id -> (when it ends, monotonic; whether it is another program's)
        self.loading = None    # the thread a lease started the model with

    def running(self) -> bool:
        proc = self.proc
        return bool(proc and proc.poll() is None)

    def leased(self) -> list:
        """The live leases' ids, other programs' only counted by lease()."""
        now = time.monotonic()
        for ident, (ends, _) in list(self.leases.items()):
            if ends <= now:
                self.leases.pop(ident, None)
        return list(self.leases)

    def hold(self, ident=None) -> str:
        """ident: another program's lease, by the id it chose. None: a request she lends out herself."""
        others, ident = ident is not None, ident or secrets.token_hex(8)
        self.leases[ident] = (time.monotonic() + LEASE_SECONDS, others)
        return ident

    def give_back(self, ident) -> bool:
        if self.leases.pop(ident, None) is None:
            return False
        self.touch()
        return True

    def _free(self, cfg):
        for other in list(SERVERS.values()):
            if other is not self and not beside(cfg, self.prefix) and not beside(cfg, other.prefix) \
                    and (other.running() or other.lock.locked()):
                raise Taken("Another local model is in use, and only one fits at a time.")

    @contextlib.contextmanager
    def _mine(self, cfg, gentle):
        """This server's lock; for a gentle load only when no other model runs or loads."""
        if gentle:
            with _CHOOSING:
                if not self.running():
                    self._free(cfg)
                self.lock.acquire()
        else:
            self.lock.acquire()
        try:
            yield
        finally:
            self.lock.release()

    def ensure(self, cfg, gentle=False) -> str:
        """The server's base URL (http://127.0.0.1:port), started if it is not running. gentle: Taken
        instead of stopping another model for it. Blocking: call it from a thread."""
        if not (self.proc and self.proc.poll() is None):
            for other in list(SERVERS.values()):
                if other is not self and not beside(cfg, self.prefix) and not beside(cfg, other.prefix):
                    if gentle:
                        self._free(cfg)
                    else:
                        other.stop()   # one GPU: never two models loaded at once (outside our lock: no deadlock)
            if not beside(cfg, self.prefix):
                # A kept model beside this one loads first: this one's fitting then takes only
                # the GPU memory left, instead of all of it (the small one would spill and crawl).
                for p in sorted({p for p in SERVERS} | {str(cfg.get("vision_model") or "")}):
                    if p and p != self.prefix and _kept_beside(cfg, p):
                        try:
                            server(p).ensure(cfg)
                        except NotReady as e:
                            print(f"[{p}] {e}", flush=True)
        with self._mine(cfg, gentle):
            self.last_used = time.monotonic()
            if self.proc and self.proc.poll() is None:
                return self.url
            p = self.prefix
            exe, model = Path(_get(cfg, p, "server", "")), Path(_get(cfg, p, "model", ""))
            if not _get(cfg, p, "server") or not exe.is_file():
                raise NotReady(f"The local model is not set up: {p}_server in config.json does not name llama-server.")
            if not _get(cfg, p, "model") or not model.is_file():
                raise NotReady(f"The local model is not set up: {p}_model in config.json does not name a model file.")
            port = _free_port()
            self.proc = subprocess.Popen(
                command(cfg, port, p), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, creationflags=NO_WINDOW, cwd=str(exe.parent),
            )
            self._tie(self.proc)
            self.url = f"http://127.0.0.1:{port}"
            print(f"[{p}] starting the local model (pid {self.proc.pid})", flush=True)
            deadline = time.monotonic() + START_SECONDS
            while time.monotonic() < deadline:
                if self.proc.poll() is not None:
                    self.proc = None
                    raise NotReady("The local model stopped while loading (not enough GPU memory or RAM?).")
                try:
                    if httpx.get(self.url + "/health", timeout=2).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.5)
            else:
                self._stop()
                raise NotReady(f"The local model did not load within {START_SECONDS} seconds.")
            self.last_used = time.monotonic()
            if not self.watcher or not self.watcher.is_alive():
                idle = float(_get(cfg, p, "idle_seconds", DEFAULT_IDLE))
                self.watcher = threading.Thread(target=self._watch, args=(idle,), daemon=True, name=f"{p}-idle")
                self.watcher.start()
            return self.url

    def touch(self):
        self.last_used = time.monotonic()

    def _tie(self, proc):
        if os.name != "nt":
            return
        try:
            if not self.job:
                self.job = _job_for_children()
            k32, job = self.job
            from ctypes import wintypes
            h = k32.OpenProcess(0x1F0FFF, False, proc.pid)
            k32.AssignProcessToJobObject(wintypes.HANDLE(job), wintypes.HANDLE(h))
            k32.CloseHandle(wintypes.HANDLE(h))
        except Exception as e:  # still stopped when idle and at shutdown
            print(f"[{self.prefix}] could not tie the server to Nova: {e}", flush=True)

    def _watch(self, idle):
        while True:
            time.sleep(min(30.0, idle) if idle > 0 else 30.0)
            if idle <= 0:   # 0: kept loaded for good (a reload costs a full prompt read)
                continue
            with self.lock:
                if not self.proc:
                    return
                if self.proc.poll() is not None:
                    self.proc = None
                    return
                if not self.leased() and time.monotonic() - self.last_used > idle:
                    print(f"[{self.prefix}] unloading the local model after idle time", flush=True)
                    self._stop()
                    return

    def _stop(self):
        proc, self.proc = self.proc, None
        if proc and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()

    def stop(self):
        with self.lock:
            self._stop()


SERVERS = {}


def server(prefix) -> Server:
    if prefix not in SERVERS:
        SERVERS[prefix] = Server(prefix)
    return SERVERS[prefix]


_chatting = 0          # her own requests in flight
LEND_WAIT_SECONDS = 180


class chatting:
    """Held while she answers the user: lent requests (the vault's page reads) wait meanwhile,
    so a batch never halves the speed of a conversation."""

    def __enter__(self):
        global _chatting
        _chatting += 1
        return self

    def __exit__(self, *exc):
        global _chatting
        _chatting -= 1
        return False


def _has_picture(body) -> bool:
    for m in body.get("messages") or ():
        content = m.get("content") if isinstance(m, dict) else None
        if isinstance(content, list) and any(isinstance(p, dict) and p.get("type") == "image_url" for p in content):
            return True
    return False


async def lend(cfg, prefix, body, http) -> tuple:
    """One chat completion from her local model for another program on this PC (the vault's page
    reader), so it never loads a second model onto the same GPU. Started if needed, without the
    model's thinking (those callers ask for short, exact replies), never streamed.
    Returns (status, JSON bytes)."""
    import asyncio
    import json
    from . import models
    if prefix not in {p.get("managed") for p in models.PROVIDERS.values()}:
        return 404, b'{"error": "no such local model"}'
    vision = str(cfg.get("vision_model") or "")
    if vision and vision != prefix and beside(cfg, vision) and _has_picture(body):
        # A page read goes to the small vision model kept beside the big one (seconds instead of
        # most of a minute); text-only requests (the vault's translations) stay on the big one.
        prefix = vision
    waited = 0.0
    while _chatting > 0 and waited < LEND_WAIT_SECONDS and not beside(cfg, prefix):   # her conversation goes first
        await asyncio.sleep(0.25)
        waited += 0.25
    try:
        base = await asyncio.to_thread(server(prefix).ensure, cfg)
    except NotReady as e:
        return 503, json.dumps({"error": str(e)}).encode()
    held = server(prefix).hold()   # a request may take as long as the idle time: not unloaded under it
    body = {**body, "stream": False}
    body.setdefault("chat_template_kwargs", {"enable_thinking": False})
    try:
        r = await http.post(base + "/v1/chat/completions", json=body, timeout=600)
    except httpx.HTTPError as e:
        return 502, json.dumps({"error": f"the local model did not answer ({type(e).__name__})"}).encode()
    finally:
        server(prefix).give_back(held)
    return r.status_code, r.content


# ---- leases for other programs (GET/POST/DELETE /api/local-models...) ----

def available(cfg) -> list:
    """The managed models whose files are there."""
    from . import models
    out = []
    for p in sorted({v.get("managed") for v in models.PROVIDERS.values() if v.get("managed")}):
        model = _get(cfg, p, "model")
        if model and Path(model).is_file() and Path(_get(cfg, p, "server", "")).is_file():
            out.append({"name": p, "id": Path(model).stem, "running": server(p).running(), "ctx": int(_get(cfg, p, "ctx", DEFAULT_CTX))})
    return out


GIVEN_BACK = {}   # lease id -> when: one given back before it was granted is never granted afterwards


def _given_back(ident) -> bool:
    for old, at in list(GIVEN_BACK.items()):
        if time.monotonic() - at > 120:
            GIVEN_BACK.pop(old, None)
    return ident in GIVEN_BACK


async def lease(cfg, prefix, ident, wait=0.0) -> tuple:
    """ident is the asking program's own id for this lease, so it can give it back even when this answer was lost; asked
    for again it is the same lease. (status, answer): 200 {"port"}; 202 {"state": "loading" | "chatting"}, ask again; 404 no such model;
    410 this id was given back; 409 it would stop another model; 429 every slot for others is taken; 503 it cannot be loaded."""
    import asyncio
    if prefix not in {m["name"] for m in available(cfg)}:
        return 404, {"error": "no such local model"}
    s, until, failed = server(prefix), time.monotonic() + min(60.0, max(0.0, wait)), []
    while True:
        if _given_back(ident):
            return 410, {"error": "That lease was given back."}
        s.leased()
        if ident not in s.leases and sum(others for _, others in list(s.leases.values())) >= max(1, int(_get(cfg, prefix, "parallel", 1)) - 1):
            return 429, {"error": "The model is busy with other requests."}
        state = "chatting" if _chatting > 0 and not beside(cfg, prefix) else "loading"
        if state == "loading":
            if s.running() and not (s.loading and s.loading.is_alive()) and not s.lock.locked():
                s.hold(ident)
                return 200, {"port": int(s.url.rsplit(":", 1)[1])}
            if failed:
                return (409 if isinstance(failed[0], Taken) else 503), {"error": str(failed[0])}
            if not (s.loading and s.loading.is_alive()):
                def load():
                    try:
                        s.ensure(cfg, gentle=True)
                    except (NotReady, Taken) as e:
                        failed.append(e)
                s.loading = threading.Thread(target=load, daemon=True, name=f"{prefix}-lease")
                s.loading.start()
                await asyncio.sleep(0.05)   # what fails at once is said now, not on the next ask
                continue
        if time.monotonic() >= until:
            return 202, {"state": state}
        await asyncio.sleep(0.25)


def end_lease(ident) -> bool:
    GIVEN_BACK[ident] = time.monotonic()
    return any(s.give_back(ident) for s in list(SERVERS.values()))


def stop_all():
    for s in list(SERVERS.values()):
        s.stop()
