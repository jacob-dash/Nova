"""EVE (donut), through livewire: write a Python 2.7 module and load it into a running
headless client without a restart, like the Hytale and Minecraft hotwires.

Everything goes through donut's own `python -m reader.livewire ... --json`, which checks
the module before any of it reaches a client (py2 compile, a deny list for sockets, the
proxy and identity code, the environment and the ways around a static check, loops that
never sleep, export collisions, size) and logs every check, load, call and unload. This
side adds the owner's OK: loading, calling and unloading always ask (approval "always"),
reading the guide, checking a source and listing do not.

In config.json, both optional:
    donut_repo     the donut checkout holding reader/livewire.py
                   (default Desktop\\Infrastructure\\donut.spherein.space)
    donut_python   the Python 3 that runs it (default: Nova's own)
"""
import asyncio
import json
import os
import re
import sys
from pathlib import Path

from app import toolkit

NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,31}")
MAX_SOURCE = 128 * 1024
RUN_SECONDS = 150
MAX_ANSWER = 3600


def _repo(ctx):
    folder = str(ctx.cfg.get("donut_repo") or os.environ.get("DONUT_REPO") or "").strip()
    return Path(folder) if folder else Path.home() / "Desktop" / "Infrastructure" / "donut.spherein.space"


async def _run(ctx, args, source=None):
    """Runs reader.livewire with --json; (answer dict, or None and the reason)."""
    repo = _repo(ctx)
    if not (repo / "reader" / "livewire.py").is_file():
        return None, (f"The donut checkout at {repo} has no reader/livewire.py yet (it may not be merged). "
                      "Set donut_repo in config.json to a checkout that has it.")
    python = str(ctx.cfg.get("donut_python") or sys.executable)
    env = dict(os.environ, LIVEWIRE_BY="nova", PYTHONIOENCODING="utf-8")
    proc = await asyncio.create_subprocess_exec(
        python, "-m", "reader.livewire", *args, "--json", cwd=str(repo), env=env,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    try:
        out, err = await asyncio.wait_for(proc.communicate((source or "").encode("utf-8")), RUN_SECONDS)
    except (asyncio.TimeoutError, asyncio.CancelledError) as stopped:
        proc.kill()
        if isinstance(stopped, asyncio.CancelledError):
            raise
        return None, f"livewire did not finish within {RUN_SECONDS} seconds."
    text = out.decode("utf-8", "replace").strip()
    try:
        return json.loads(text.splitlines()[-1]), None
    except (ValueError, IndexError):
        return None, "livewire failed: " + (err.decode("utf-8", "replace").strip() or text)[-1500:]


def _say(answer):
    """The answer as a few plain lines for her."""
    if answer.get("problems"):
        return "Refused before anything was sent:\n" + "\n".join("- " + p for p in answer["problems"][:25])
    lines = []
    if "ok" in answer:
        lines.append("ok" if answer["ok"] else "not ok" + (f" (stage {answer['stage']})" if answer.get("stage") else ""))
    if answer.get("error"):
        lines.append("error: " + str(answer["error"])[-1800:])
    shown = {k: v for k, v in answer.items() if k not in ("ok", "error", "problems", "stage")}
    if shown:
        lines.append(json.dumps(shown, sort_keys=True, default=str))
    return "\n".join(lines)[:MAX_ANSWER]


def _source_problem(name, source):
    if not NAME.fullmatch(name):
        return "The name is 1-32 letters, digits and _, starting with a letter."
    if not source.strip():
        return "The source is empty."
    if len(source) > MAX_SOURCE:
        return f"The source is too long: a module is at most {MAX_SOURCE} characters."
    return None


@toolkit.tool(
    "donut_livewire_guide",
    "How to write a livewire module for an EVE client (donut): the module's shape, what it "
    "can call, and what the checks refuse. Read this before donut_livewire.",
    approval="safe",
    keywords=["eve", "donut", "livewire", "hotwire", "module"],
)
async def donut_livewire_guide(args, ctx):
    repo = _repo(ctx)
    if not (repo / "reader" / "livewire.py").is_file():
        return f"The donut checkout at {repo} has no reader/livewire.py yet. Set donut_repo in config.json."
    python = str(ctx.cfg.get("donut_python") or sys.executable)
    proc = await asyncio.create_subprocess_exec(python, "-m", "reader.livewire", "guide", cwd=str(repo),
                                                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT)
    out, _ = await asyncio.wait_for(proc.communicate(), 60)
    return out.decode("utf-8", "replace")[:MAX_ANSWER]


@toolkit.tool(
    "donut_livewire_check",
    "Livewire modules in an EVE client, without changing anything. action 'check' runs every "
    "check on a module's source (Python 2.7 compile, the deny list, loops, exports, size) and "
    "sends nothing; 'list' shows the modules loaded in the headless client; 'log' shows the "
    "last checks, loads and unloads (client true: the client's own log).",
    params={
        "action": ("string", "check, list or log."),
        "name": ("string", "check: the module's name."),
        "source": ("string", "check: the complete Python 2.7 module."),
        "pid": ("integer", "list/log: the headless client's pid when more than one runs."),
        "client": ("boolean", "log: the client's own log instead of this PC's."),
    },
    required=["action"],
    approval="safe",
    keywords=["eve", "donut", "livewire", "module", "check"],
)
async def donut_livewire_check(args, ctx):
    action = str(args.get("action") or "").strip().lower()
    pid = ["--pid", str(int(args["pid"]))] if args.get("pid") else []
    if action == "check":
        name, source = str(args.get("name") or "").strip(), str(args.get("source") or "")
        problem = _source_problem(name, source)
        if problem:
            return problem
        answer, why = await _run(ctx, ["check", "--name", name, "--source-file", "-"], source)
    elif action == "list":
        answer, why = await _run(ctx, ["list", *pid])
    elif action == "log":
        answer, why = await _run(ctx, ["log", *pid, *(["--client"] if args.get("client") else [])])
    else:
        return "action is check, list or log."
    if answer is None:
        return why
    if action == "check" and answer.get("ok"):
        return ("Passed every check (nothing was sent). Exports: " + (", ".join(answer.get("exports") or []) or "none")
                + f"; {answer.get('bytes')} bytes.")
    return _say(answer)


def _livewire_risk(args, ctx):
    action = str(args.get("action") or "load").lower()
    if action == "unload":
        return "This stops a module running inside the user's EVE client."
    return ("This runs Python code inside the user's EVE client (a logged-in account): it can act in the "
            "game as that character. The checks refuse network, proxy and identity code, but not game actions.")


@toolkit.tool(
    "donut_livewire",
    "Load a Python 2.7 module into the running headless EVE client (donut) at once, no restart, "
    "or replace one loaded before (same name), call one of its functions, or unload it. Every "
    "check runs first; a refusal comes back with the line and the reason: fix the source and "
    "call again. A replacement that fails leaves the old module running. Read "
    "donut_livewire_guide first; donut_livewire_check action check tries a source without sending it.",
    params={
        "action": ("string", "load (default), call or unload."),
        "name": ("string", "The module's name, letters, digits and _, e.g. Greeter."),
        "source": ("string", "load: the complete Python 2.7 module."),
        "func": ("string", "call: the module's function to run."),
        "args": ("string", "call: its arguments as a JSON list, e.g. [1, \"x\"]."),
        "pid": ("integer", "The headless client's pid when more than one runs."),
    },
    required=["name"],
    approval="always",
    risk=_livewire_risk,
    keywords=["eve", "donut", "livewire", "hotwire", "load a module", "hot module"],
)
async def donut_livewire(args, ctx):
    action = str(args.get("action") or "load").strip().lower()
    name = str(args.get("name") or "").strip()
    pid = ["--pid", str(int(args["pid"]))] if args.get("pid") else []
    if action == "load":
        source = str(args.get("source") or "")
        problem = _source_problem(name, source)
        if problem:
            return problem
        answer, why = await _run(ctx, ["load", "--name", name, "--source-file", "-", *pid], source)
    elif action == "call":
        func = str(args.get("func") or "").strip()
        if not NAME.fullmatch(name) or not NAME.fullmatch(func):
            return "call needs the module's name and a function name (letters, digits and _)."
        try:
            values = json.loads(args.get("args") or "[]")
        except ValueError:
            return "args must be a JSON list."
        if not isinstance(values, list):
            return "args must be a JSON list."
        answer, why = await _run(ctx, ["call", "--name", name, "--func", func, "--args", json.dumps(values), *pid])
    elif action == "unload":
        if not NAME.fullmatch(name):
            return "The name is 1-32 letters, digits and _, starting with a letter."
        answer, why = await _run(ctx, ["unload", "--name", name, *pid])
    else:
        return "action is load, call or unload."
    return why if answer is None else _say(answer)
