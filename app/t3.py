"""Bridge to T3 Code, the coding-agent app on this PC, through its own `t3`
command-line tool: start threads, message them, and read what they did."""
import asyncio
import json
import os
import re
import sqlite3
from pathlib import Path

T3_HOME = Path(os.environ.get("T3CODE_HOME") or Path.home() / ".t3")
LAUNCHER = T3_HOME / "bin" / "t3.cmd"
STATE_DB = T3_HOME / "userdata" / "statev2.sqlite"
NO_WINDOW = 0x08000000   # subprocess.CREATE_NO_WINDOW


def _command():
    """The launcher is a .cmd wrapper around the app's bundled CLI. Running
    what it runs directly means messages never pass through shell quoting."""
    if not LAUNCHER.is_file():
        raise RuntimeError("T3 Code's command-line tool was not found. Open T3 Code once to install it.")
    found = re.search(r'^"([^"]+\.exe)" "([^"]+bin\.mjs)"', LAUNCHER.read_text(errors="replace"), re.M)
    if not found:
        raise RuntimeError("Could not read T3 Code's launcher; it may have changed format.")
    return [found.group(1), found.group(2)]


async def _t3(*args, stdin: str | None = None, timeout: float = 90) -> str:
    env = {k: v for k, v in os.environ.items() if k != "T3CODE_THREAD_ID"}
    env.update(
        ELECTRON_RUN_AS_NODE="1", T3CODE_DESKTOP_CLI_LAUNCHER="1",
        T3CODE_HOME=str(T3_HOME), T3CODE_CLI_PATH=str(LAUNCHER),
    )
    proc = await asyncio.create_subprocess_exec(
        *_command(), *args,
        stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        env=env, creationflags=NO_WINDOW,
    )
    try:
        out, err = await asyncio.wait_for(
            proc.communicate(stdin.encode("utf-8") if stdin is not None else None), timeout
        )
    except (asyncio.TimeoutError, asyncio.CancelledError):
        proc.kill()
        raise
    if proc.returncode != 0:
        detail = (err or out).decode("utf-8", "replace").strip()
        raise RuntimeError(detail[-600:] or f"t3 exited with code {proc.returncode}")
    return out.decode("utf-8", "replace").strip()


def projects() -> list[dict]:
    """Projects known to T3 Code. The CLI has no listing for these, so this
    reads the app's own database, strictly read-only."""
    db = sqlite3.connect(f"file:{STATE_DB.as_posix()}?mode=ro", uri=True, timeout=5)
    try:
        rows = db.execute(
            "SELECT title, workspace_root FROM projection_projects "
            "WHERE deleted_at IS NULL AND archived_at IS NULL ORDER BY updated_at DESC"
        ).fetchall()
    finally:
        db.close()
    return [{"title": title, "path": path} for title, path in rows]


def _project_path(project: str) -> str:
    """Accepts a folder path or a project's name, as she would say it."""
    project = project.strip().strip('"')
    if Path(project).is_dir():
        return project
    known = projects()
    wanted = project.lower()
    matches = [p for p in known if p["title"].lower() == wanted] or [
        p for p in known if wanted in p["title"].lower() or wanted in Path(p["path"]).name.lower()
    ]
    if len(matches) == 1:
        return matches[0]["path"]
    names = ", ".join(p["title"] for p in (matches or known))
    problem = "matches more than one project" if matches else "is not a T3 Code project"
    raise RuntimeError(f"'{project}' {problem}. Projects: {names}")


async def list_projects() -> str:
    found = projects()
    return "\n".join(f"{p['title']}  ({p['path']})" for p in found) or "No projects in T3 Code yet."


async def list_threads(project: str) -> str:
    threads = json.loads(await _t3("thread", "list", "--project", _project_path(project), "--json"))
    if not threads:
        return "No threads in that project."
    return "\n".join(f"{t['status']:<10} {t['title']}  (id {t['threadId']})" for t in threads[:15])


async def start_thread(project: str, message: str, cfg: dict) -> str:
    command = ["thread", "start", _project_path(project), "-", "--json"]
    try:
        out = await _t3(*command, stdin=message)
    except RuntimeError as e:
        if "no default model" not in str(e):
            raise
        # The project has never picked a model, so name the configured one.
        out = await _t3(*command, "--provider", cfg["t3_provider"], "--model", cfg["t3_model"], stdin=message)
    try:
        thread = json.loads(out)
        thread = thread.get("thread", thread)
        return f"Started a thread (id {thread['threadId']}). The agent is working on it now."
    except (ValueError, KeyError, AttributeError):
        return f"Started. T3 Code said: {out[:300]}"


async def send_to_thread(thread: str, message: str) -> str:
    await _t3("thread", "send", thread.strip(), "-", stdin=message)
    return "Sent. The agent will pick it up as its next turn."


async def show_thread(thread: str) -> str:
    data = json.loads(await _t3("thread", "show", thread.strip(), "--messages", "4", "--json"))
    info = data["thread"]
    lines = [f"{info['title']}: {info['status']}"]
    if info.get("pendingRequestCount"):
        lines.append("It is waiting for the user to answer a question or approve something in T3 Code.")
    for message in data.get("messages", []):
        text = message.get("text", "").strip()
        if len(text) > 1500:
            text = text[:1500] + " ... (cut)"
        lines.append(f"[{message.get('role')}] {text}")
    return "\n".join(lines)
