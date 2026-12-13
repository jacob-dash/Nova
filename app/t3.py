"""Bridge to T3 Code, the coding-agent app on this PC, through its own `t3`
command-line tool: start threads, message them, and read what they did.
Archiving is not in that tool, so it goes through the app's local MCP
endpoint, which the user signs Nova in to once (see _sign_in)."""
import asyncio
import base64
import hashlib
import json
import os
import re
import secrets
import sqlite3
import subprocess
import time
import webbrowser
from datetime import datetime, UTC
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import httpx

from .sphere_kit import write_json

T3_HOME = Path(os.environ.get("T3CODE_HOME") or Path.home() / ".t3")
LAUNCHER = T3_HOME / "bin" / "t3.cmd"
STATE_DB = T3_HOME / "userdata" / "statev2.sqlite"
RUNTIME_STATE = T3_HOME / "userdata" / "server-runtime.json"   # where the running app listens
SETTINGS = T3_HOME / "userdata" / "settings.json"              # providers switched on, models added by hand
MODEL_MANIFEST = T3_HOME / "userdata" / "model-manifest.json"  # the app's list of current models
# Nova's sign-in to T3 Code. A .key file in this folder is never read into chat.
MCP_TOKEN = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "waifu" / "t3-mcp.key"
FINISHED = {"completed", "interrupted", "failed", "cancelled", "rolled_back"}   # thread statuses with no work left
NO_WINDOW = 0x08000000   # subprocess.CREATE_NO_WINDOW
# Threads Nova started or messaged herself, so the agent watcher can send the
# owner a follow-up on Discord when they finish (plugins/agent_watch.py).
STARTED_FILE = Path(__file__).resolve().parent.parent / "data" / "nova-threads.json"
STARTED_KEEP = 300


def remember(thread_id: str, project: str = "", title: str = "", request: str = "", path: Path | None = None):
    """Note a thread as one of Nova's own. Never raises: a lost note only costs a follow-up."""
    path = path or STARTED_FILE
    try:
        try:
            known = json.loads(path.read_text(encoding="utf-8"))
            known = known if isinstance(known, dict) else {}
        except (OSError, ValueError):
            known = {}
        entry = known.pop(thread_id, None) or {"started": datetime.now(UTC).timestamp()}
        entry.update({k: v for k, v in (("project", project), ("title", title)) if v})
        if request:
            entry["request"] = " ".join(str(request).split())[:300]
        entry["sent"] = datetime.now(UTC).timestamp()   # the latest turn Nova gave it
        known[thread_id] = entry
        for old in list(known)[:-STARTED_KEEP]:
            del known[old]
        path.parent.mkdir(parents=True, exist_ok=True)
        write_json(path, known)
    except Exception as e:
        print(f"[t3] could not note thread {thread_id}: {type(e).__name__}: {e}")


def remembered(path: Path | None = None) -> dict:
    try:
        known = json.loads((path or STARTED_FILE).read_text(encoding="utf-8"))
        return known if isinstance(known, dict) else {}
    except (OSError, ValueError):
        return {}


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
    command = [*_command(), *args]
    data = stdin.encode("utf-8") if stdin is not None else None
    held = []

    # Started and awaited in a worker thread: on Windows, starting a process
    # blocks for a while (CreateProcess, the virus scanner), and the agent
    # watchers call this every few seconds. Run on the event loop, it stalled
    # all of Nova, the status page with her (2026-12-07).
    def run():
        proc = subprocess.Popen(
            command, stdin=subprocess.PIPE if data is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, creationflags=NO_WINDOW,
        )
        held.append(proc)
        try:
            out, err = proc.communicate(data, timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise TimeoutError(f"t3 did not answer within {timeout:g} s") from None
        return proc.returncode, out, err

    try:
        code, out, err = await asyncio.to_thread(run)
    except asyncio.CancelledError:
        for proc in held:
            proc.kill()
        raise
    if code != 0:
        detail = (err or out).decode("utf-8", "replace").strip()
        raise RuntimeError(detail[-600:] or f"t3 exited with code {code}")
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


def _squash(text) -> str:
    """Lower case with only letters and digits: "Nova Updates" == "nova-updates"."""
    return re.sub(r"[^a-z0-9]", "", str(text).lower())


def _project_path(project: str) -> str:
    """Accepts a folder path or a project's name, as she would say it: the
    name or part of it, spacing and dashes ignored, or a folder. A folder that
    no longer exists (an old path, a moved project) still finds the project
    whose folder has the same name."""
    project = str(project).strip().strip('"')
    if Path(project).is_dir():
        return project
    known = projects()
    wanted = project.lower()
    looks_like_path = "\\" in project or "/" in project
    if looks_like_path:
        tail = _squash(Path(project.replace("\\", "/")).name)
        matches = [p for p in known if _squash(Path(p["path"]).name) == tail] if tail else []
    else:
        squashed = _squash(project)
        matches = [p for p in known if p["title"].lower() == wanted] or [
            p for p in known if squashed and _squash(p["title"]) == squashed] or [
            p for p in known if squashed and (squashed in _squash(p["title"]) or squashed in _squash(Path(p["path"]).name))]
    if len(matches) == 1:
        return matches[0]["path"]
    if matches:
        names = ", ".join(p["title"] for p in matches)
        raise RuntimeError(f"'{project}' matches more than one project: {names}. Say which.")
    import difflib
    titles = [p["title"] for p in known]
    key = _squash(Path(project.replace("\\", "/")).name if looks_like_path else project)
    near = difflib.get_close_matches(key, [_squash(t) for t in titles], n=3, cutoff=0.6)
    near = [t for t in titles if _squash(t) in near]
    hint = f" Did you mean {' or '.join(near)}?" if near else ""
    raise RuntimeError(f"'{project}' is not a T3 Code project.{hint} Projects: {', '.join(titles) or 'none yet'}")


async def list_projects() -> str:
    found = projects()
    return "\n".join(f"{p['title']}  ({p['path']})" for p in found) or "No projects in T3 Code yet."


def _same_folder(a, b) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


async def create_project(name: str, path: str = "") -> str:
    """Make a new T3 Code project: a folder (made if missing) registered with
    the app under `name`. Without a path it goes in T3 Code's own projects
    folder, where the app puts the ones made by hand."""
    name = " ".join(str(name).split()).strip('"')
    if not name:
        return "A project needs a name."
    known = projects()
    if any(p["title"].lower() == name.lower() for p in known):
        return f"There is already a T3 Code project called '{name}'. Nothing was created."
    path = str(path or "").strip().strip('"')
    if path:
        folder = Path(os.path.expandvars(os.path.expanduser(path)))
        if not folder.is_absolute():
            return "The folder must be a full path, such as C:\\Users\\me\\code\\thing. Nothing was created."
    else:
        # Folder name from the project name: lower case, dashes, nothing Windows refuses.
        slug = re.sub(r"[^a-z0-9._-]+", "-", name.lower()).strip("-.")
        if not slug:
            return "That name has no letters or numbers to name a folder with. Nothing was created."
        folder = T3_HOME / "projects" / slug
    taken = next((p for p in known if _same_folder(p["path"], folder)), None)
    if taken:
        return f"The folder {folder} already belongs to the project '{taken['title']}'. Nothing was created."
    if folder.exists() and not folder.is_dir():
        return f"{folder} is a file, not a folder. Nothing was created."
    existed = folder.is_dir()
    folder.mkdir(parents=True, exist_ok=True)
    try:
        await _t3("project", "add", str(folder), "--title", name)
    except BaseException:
        if not existed:
            try:
                folder.rmdir()   # only ever removes the empty folder made just now
            except OSError:
                pass
        raise
    kind = "the existing folder" if existed else "a new empty folder,"
    return (
        f"Created the T3 Code project '{name}' in {kind} {folder}. "
        "Start work in it with t3_start, using that name as the project."
    )


async def list_threads(project: str) -> str:
    threads = json.loads(await _t3("thread", "list", "--project", _project_path(project), "--json"))
    if not threads:
        return "No threads in that project."
    return "\n".join(f"{t['status']:<10} {t['title']}  (id {t['threadId']})" for t in threads[:15])


# What all_threads last heard about each project, so that a project where nothing
# happened is not asked again. Every `t3 thread list` starts a copy of the app's
# runtime: 0.9 s of processor time and 240 MB while it runs (measured 2026-12-07),
# and the agent watcher asked about all 32 projects every 30 s.
_listed = {"seq": None, "all_at": 0.0, "answers": {}, "active_at": {}}
RELIST_SECONDS = 90         # a project is asked again for this long after its last event
RELIST_ALL_SECONDS = 600    # and every project this often, whatever the event log says
LIST_AT_ONCE = 12           # how many copies of the CLI run side by side


def _events_since(seq, db_path: Path | None = None):
    """T3 Code writes every change to a thread as a numbered event. Returns
    (the latest number, the folders of the projects with events after seq).
    The folders are None when they cannot be told for sure (no earlier number,
    an event that is not a thread's, a thread with no known project): the
    caller then asks about every project, as it always did."""
    db = sqlite3.connect(f"file:{(db_path or STATE_DB).as_posix()}?mode=ro", uri=True, timeout=5)
    try:
        latest = db.execute("SELECT MAX(sequence) FROM orchestration_events").fetchone()[0] or 0
        if seq is None or latest < seq:
            return latest, None
        rows = db.execute(
            "SELECT DISTINCT e.aggregate_kind, p.workspace_root FROM orchestration_events e "
            "LEFT JOIN orchestration_v2_projection_threads t ON t.thread_id = e.stream_id "
            "LEFT JOIN projection_projects p ON p.project_id = t.project_id "
            "WHERE e.sequence > ? AND e.sequence <= ?", (seq, latest),
        ).fetchall()
    finally:
        db.close()
    if any(kind != "thread" or folder is None for kind, folder in rows):
        return latest, None
    return latest, {folder for _, folder in rows}


def _has_work(answer: str) -> bool:
    """Whether a project's listing shows a thread that is not at rest (or cannot be read)."""
    try:
        return any(t.get("status") not in FINISHED and t.get("status") != "idle" for t in json.loads(answer))
    except (ValueError, TypeError, AttributeError):
        return True


# ---- the pushed thread table (app/t3_feed.py), used instead of the CLI while it is live ----
USE_FEED = True            # "t3_feed": false in config.json turns it off (plugins/agent_watch.py sets this)
_feed = {"link": None, "used": 0, "cli": 0, "source": ""}   # link: "https://.../{id}", learned from one CLI answer


def _project_titles(db_path: Path | None = None) -> dict:
    """Project id -> title, for the projects all_threads would list (not deleted, not archived)."""
    db = sqlite3.connect(f"file:{(db_path or STATE_DB).as_posix()}?mode=ro", uri=True, timeout=5)
    try:
        return dict(db.execute(
            "SELECT project_id, title FROM projection_projects WHERE deleted_at IS NULL AND archived_at IS NULL"
        ).fetchall())
    finally:
        db.close()


def _link_id(thread_id: str) -> str:
    return quote(str(thread_id), safe="")


async def _link_pattern(rows: list[dict]) -> str | None:
    """A thread's link with "{id}" where its id goes. The pushed table has no links, and they
    all share one form, so it is learned once: from a listing the CLI already gave, or else
    from one `t3 thread show`."""
    if _feed["link"]:
        return _feed["link"]
    found = None
    for answer in list(_listed["answers"].values()):
        try:
            found = next(((t["threadId"], t["link"]) for t in json.loads(answer) if t.get("link")), None)
        except (ValueError, TypeError, KeyError, AttributeError):
            found = None
        if found:
            break
    if not found and rows:
        tid = rows[0]["threadId"]
        found = (tid, str((await thread_detail(tid, messages=0))["thread"].get("link") or ""))
    if found:
        tid, link = _link_id(found[0]), found[1]   # the id is percent-encoded in a link ("mcp:1" is "mcp%3A1")
        if link.startswith("https://") and link.count(tid) == 1 and link.endswith(tid):
            _feed["link"] = link.replace(tid, "{id}")
    return _feed["link"]


async def _fed_threads() -> list[dict] | None:
    """all_threads' answer from the pushed table, or None when it is not live or anything is
    unsure (the caller then asks the CLI). Every row carries "fed": True and the thread's
    "pendingRequestCount" (0 or 1), which a CLI listing does not have."""
    if not USE_FEED:
        return None
    try:
        from . import t3_feed
        rows = await asyncio.to_thread(t3_feed.read)
        if rows is None:
            return None
        titles = await asyncio.to_thread(_project_titles)
        link = await _link_pattern(rows)
        if not link:
            return None
        return [{**row, "project": titles[row["projectId"]], "link": link.replace("{id}", _link_id(row["threadId"])),
                 "parentThreadId": None, "fed": True}
                for row in rows if row.get("projectId") in titles]
    except Exception as e:
        print(f"[t3] the pushed thread table could not be used ({type(e).__name__}: {e}); asking the CLI")
        return None


async def all_threads(timeout: float = 30) -> tuple[list[dict], list[str]]:
    """Every top-level thread in every project, each with its project's title
    added as "project". Returns (threads, problems): a project that could not
    be listed is reported, never fatal.

    While the T3 pin watcher's pushed table is live (app/t3_feed.py) the answer
    comes from it and no process is started. Otherwise: one `t3 thread list`
    per project, run side by side (about two seconds for twenty projects).

    A project is only asked again when its answer may have changed: it had an
    event in the last RELIST_SECONDS, it has a thread at work, it failed last
    time, or RELIST_ALL_SECONDS have passed. Otherwise its last answer is used."""
    fed = await _fed_threads()
    if fed is not None:
        if _feed["source"] != "feed":
            print(f"[t3] thread lists now come from the pin watcher's pushed table ({len(fed)} threads)")
        _feed.update(source="feed", used=_feed["used"] + 1)
        return fed, []
    if _feed["source"] == "feed":
        print("[t3] the pushed thread table is not live; thread lists come from the CLI until it is back")
    _feed.update(source="cli", cli=_feed["cli"] + 1)
    known = await asyncio.to_thread(projects)
    now = time.monotonic()
    try:
        latest, touched = await asyncio.to_thread(_events_since, _listed["seq"])
    except Exception:   # the event log could not be read: ask about everything
        latest, touched = None, None
    answers, active_at = _listed["answers"], _listed["active_at"]
    everything = touched is None or now - _listed["all_at"] >= RELIST_ALL_SECONDS
    if not everything:
        for folder in touched:
            active_at[folder] = now
    ask = [p for p in known if everything or p["path"] not in answers
           or now - active_at.get(p["path"], -RELIST_SECONDS) < RELIST_SECONDS or _has_work(answers[p["path"]])]
    # Some at a time: all 32 at once held 7.6 GB between them for a moment and
    # filled the server's pool of worker threads.
    room = asyncio.Semaphore(LIST_AT_ONCE)

    async def one(project):
        async with room:
            return await _t3("thread", "list", "--project", project["path"], "--json", timeout=timeout)

    heard = await asyncio.gather(*(one(p) for p in ask), return_exceptions=True)
    for project, answer in zip(ask, heard):
        if isinstance(answer, BaseException):
            answers.pop(project["path"], None)   # asked again next time
        else:
            answers[project["path"]] = answer
    failed = {p["path"]: a for p, a in zip(ask, heard) if isinstance(a, BaseException)}
    for folder in set(answers) - {p["path"] for p in known}:   # a project that is gone
        del answers[folder]
        active_at.pop(folder, None)
    # The number read before asking: an event during the asking counts as new next time.
    _listed["seq"] = latest
    if everything:
        _listed["all_at"] = now
    threads, problems = [], []
    for project in known:
        answer = failed.get(project["path"]) or answers.get(project["path"])
        if answer is None:   # dropped by a call that ran alongside this one
            continue
        if isinstance(answer, BaseException):
            problems.append(f"{project['title']}: {str(answer)[:160]}")
            continue
        try:
            listed = json.loads(answer)
        except ValueError:
            problems.append(f"{project['title']}: T3 Code's answer could not be read")
            continue
        for thread in listed:
            if not thread.get("parentThreadId"):   # subagents belong to their parent
                threads.append({**thread, "project": project["title"]})
    return threads, problems


def _thread_id(value) -> str:
    """A thread id as T3 Code makes them. Anything else (above all a value
    starting with "-", which the CLI would read as an option) is refused."""
    value = str(value or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_:.-]{0,127}", value):
        raise ValueError(f"'{value[:40]}' is not a T3 Code thread id.")
    return value


async def thread_detail(thread_id: str, messages: int = 2) -> dict:
    """`t3 thread show` as data: {"thread": {...}, "messages": [...]}."""
    return json.loads(await _t3("thread", "show", _thread_id(thread_id), "--messages", str(messages), "--json", timeout=30))


async def start_job(project: str, message: str, cfg: dict, *, title: str = "",
                    worktree: str = "", branch: str = "", provider: str = "", model: str = "") -> dict:
    """Start a job and return its structured identity for persistent orchestration.

    A `model` (with its `provider`) pins the thread to that model; without one the
    project's default model is used, or the configured one when it has none."""
    folder = _project_path(project)
    command = ["thread", "start", folder, "-", "--json"]
    if model:
        command += ["--provider", provider or cfg["t3_provider"], "--model", model]
    if title:
        command += ["--title", title]
    if worktree:
        command += ["--worktree", worktree]
        if branch:
            command += ["--branch", branch]
    try:
        out = await _t3(*command, stdin=message)
    except RuntimeError as e:
        if model or "no default model" not in str(e):
            raise
        # The project has never picked a model, so name the configured one.
        out = await _t3(*command, "--provider", cfg["t3_provider"], "--model", cfg["t3_model"], stdin=message)
    thread = json.loads(out)
    thread = thread.get("thread", thread)
    if not thread.get("threadId"):
        raise RuntimeError("T3 Code did not return a thread id; check its thread list before starting again.")
    remember(thread["threadId"], project=Path(folder).name, title=title or thread.get("title") or "", request=message)
    return thread


def _load(path: Path) -> dict:
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def models() -> list[dict]:
    """Every model a thread can be started on, as {"provider", "label", "slug",
    "name"}: for each provider switched on in T3 Code, the app's current models
    for it, then the ones the user added by hand. Read from the app's own
    settings and model list, since the CLI has no listing for these."""
    manifest = _load(MODEL_MANIFEST).get("manifest") or {}
    current, known = manifest.get("currentModels") or {}, manifest.get("providers") or {}
    found = []
    for provider, instance in (_load(SETTINGS).get("providerInstances") or {}).items():
        if not isinstance(instance, dict) or instance.get("enabled") is False:
            continue
        driver = instance.get("driver") or provider
        names = {m.get("slug"): m.get("name") for m in (known.get(driver) or {}).get("models") or [] if isinstance(m, dict)}
        added = (instance.get("config") or {}).get("customModels") or []
        seen = set()
        for model in [*(current.get(driver) or []), *added]:
            slug, name = (model.get("slug"), model.get("name")) if isinstance(model, dict) else (model, None)
            if not slug or not isinstance(slug, str) or slug in seen:
                continue
            seen.add(slug)
            found.append({"provider": provider, "label": instance.get("displayName") or provider,
                          "slug": slug, "name": name or names.get(slug) or slug})
    return found


# Words people say around a model's name that are not part of it.
_FILLER = {"the", "a", "an", "model", "models", "latest", "newest", "best", "highest", "top",
           "version", "point", "dot", "on", "with", "use", "using", "available"}


def _words(text) -> list[str]:
    spaced = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", str(text or ""))   # claudeMythos -> claude Mythos
    return re.findall(r"[a-z]+|\d+", spaced.lower())


def pick_model(spoken: str, cfg: dict | None = None) -> dict:
    """The model the user meant by a name as they would say it ("mythos",
    "opus 5.5", "codex"). Of the models that fit, the highest version wins, so
    a bare family name means its newest model. Raises with the list of what is
    there when nothing fits."""
    words = [w for w in _words(spoken) if w not in _FILLER]
    named, numbers = [w for w in words if w.isalpha()], [int(w) for w in words if w.isdigit()]
    available = models()
    best = None
    for place, model in enumerate(available if words else []):
        own = set(_words(model["slug"]) + _words(model["name"]))
        where = set(_words(model["provider"]) + _words(model["label"]))
        version = [int(n) for n in re.findall(r"\d+", model["slug"])]
        if not all(w in own or w in where for w in named) or version[:len(numbers)] != numbers:
            continue
        # Its own name first (so "mythos" is a Mythos model, not any model of a
        # provider called Mythos), then version, then the provider named for it,
        # then the configured provider, then T3 Code's own order.
        rank = (sum(w in own for w in named), version, sum(w in where for w in named),
                model["provider"] == (cfg or {}).get("t3_provider"), -place)
        if best is None or rank > best[0]:
            best = (rank, model)
    if best:
        # The same model offered by another switched-on provider too ("the other Mythos"): named in
        # the result, so a thread started through the wrong one is noticed at once.
        chosen = dict(best[1])
        # Only when the pick left the configured provider: staying on it is what is expected.
        usual = (cfg or {}).get("t3_provider")
        chosen["also"] = [] if chosen["provider"] == usual else list(dict.fromkeys(
            m["label"] for m in available if m["slug"] == chosen["slug"] and m["provider"] != chosen["provider"]))
        return chosen
    names = ", ".join(dict.fromkeys(m["name"] for m in available)) or "none could be read from T3 Code"
    raise RuntimeError(f"T3 Code has no model matching '{str(spoken).strip()[:60]}'. Available: {names}. Nothing was started.")


async def start_thread(project: str, message: str, cfg: dict, model: str = "") -> str:
    """`model` is a model's name as spoken; see pick_model. Without one the
    project's default is used."""
    return (await start_named(project, message, cfg, model))[1]


async def start_named(project: str, message: str, cfg: dict, model: str = "") -> tuple[dict, str]:
    """start_thread as (the thread, what to say about it)."""
    if not str(model or "").strip():
        thread = await start_job(project, message, cfg)
        return thread, f"Started a thread (id {thread['threadId']}). The agent is working on it now."
    chosen = await asyncio.to_thread(pick_model, model, cfg)
    thread = await start_job(project, message, cfg, provider=chosen["provider"], model=chosen["slug"])
    said = f"Started a thread on {chosen['name']} (id {thread['threadId']}). The agent is working on it now."
    if chosen.get("also"):
        said += (f" It went through {chosen['label']}; {' and '.join(chosen['also'])} offers the same model, so tell the "
                 "user which was used in case they meant the other.")
    return thread, said


_NOT_FOUND = re.compile(r"(?i)\bnot (?:be )?found\b|no such thread|unknown thread")


def _missing_thread(thread, error):
    """A clearer error for a thread id T3 Code does not know (a stale or made-up id)."""
    if isinstance(error, RuntimeError) and _NOT_FOUND.search(str(error)):
        return RuntimeError(
            f"T3 Code has no thread '{str(thread)[:60]}'. Thread ids come from t3_start or from t3_projects "
            "with a project; list the project's threads and use one of those ids.")
    return error


async def send_to_thread(thread: str, message: str) -> str:
    try:
        await _t3("thread", "send", _thread_id(thread), "-", stdin=message)
    except RuntimeError as e:
        raise _missing_thread(thread, e) from None
    remember(_thread_id(thread), request=message)
    return "Sent. The agent will pick it up as its next turn."


async def show_thread(thread: str) -> str:
    try:
        data = json.loads(await _t3("thread", "show", _thread_id(thread), "--messages", "4", "--json"))
    except RuntimeError as e:
        raise _missing_thread(thread, e) from None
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


# ------------------------------------------------------------- archiving ----
class NotSignedIn(Exception):
    pass


def _origin() -> str:
    try:
        return json.loads(RUNTIME_STATE.read_text(encoding="utf-8"))["origin"]
    except (OSError, ValueError, KeyError):
        raise RuntimeError("T3 Code is not running. Open it and try again.")


_sign_in_task = None


async def _sign_in():
    """T3 Code's own sign-in for outside agents (OAuth with PKCE): open its
    approval page in the browser, wait for the user to approve there, and keep
    the token it hands back. T3 Code makes these last 30 days."""
    origin = _origin()
    verifier, state = secrets.token_urlsafe(48), secrets.token_urlsafe(16)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    answer = asyncio.get_running_loop().create_future()

    async def callback(reader, writer):
        try:
            query = parse_qs(urlsplit((await reader.readline()).split()[1].decode()).query)
            mine = query.get("state") == [state]
            text = ("Nova is connected to T3 Code." if mine and "code" in query
                    else "Nova was not connected to T3 Code.") + " You can close this tab."
            writer.write(
                f"HTTP/1.1 200 OK\r\nContent-Type: text/plain; charset=utf-8\r\n"
                f"Content-Length: {len(text)}\r\nConnection: close\r\n\r\n{text}".encode()
            )
            await writer.drain()
            if mine and not answer.done():
                answer.set_result(query)
        except (IndexError, OSError, ValueError):
            pass
        finally:
            writer.close()

    server = await asyncio.start_server(callback, "127.0.0.1", 0)
    try:
        redirect = f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}/callback"
        async with httpx.AsyncClient(timeout=20) as http:
            registered = await http.post(f"{origin}/oauth/mcp/register", json={
                "client_name": "Nova", "redirect_uris": [redirect], "token_endpoint_auth_method": "none",
            })
            registered.raise_for_status()
            client_id = registered.json()["client_id"]
            webbrowser.open(f"{origin}/oauth/mcp/authorize?" + urlencode({
                "response_type": "code", "client_id": client_id, "redirect_uri": redirect,
                "code_challenge": challenge, "code_challenge_method": "S256",
                "state": state, "resource": f"{origin}/mcp",
            }))
            query = await asyncio.wait_for(answer, 600)
            if "code" not in query:
                return   # denied
            token = await http.post(f"{origin}/oauth/mcp/token", data={
                "grant_type": "authorization_code", "code": query["code"][0], "redirect_uri": redirect,
                "client_id": client_id, "code_verifier": verifier, "resource": f"{origin}/mcp",
            })
            token.raise_for_status()
            MCP_TOKEN.parent.mkdir(parents=True, exist_ok=True)
            MCP_TOKEN.write_text(token.json()["access_token"], encoding="utf-8")
    finally:
        server.close()


# What a pairing code must carry for T3 Code's "full access" level. Nothing
# lower will do: T3 Code refuses to let a session touch a thread that runs
# with more access than the session has, and the threads Nova starts run with
# full access.
FULL_ACCESS = ("orchestration:read", "orchestration:operate", "settings:write", "source-control:write")


async def _clear_clipboard(credential: str, signing_in):
    """The pairing code gives full access to T3 Code, so it leaves the
    clipboard once sign-in ends or the code expires, unless the user has
    copied something else over it by then."""
    try:
        await asyncio.wait_for(asyncio.shield(signing_in), 600)
    except BaseException:
        pass
    def clear():
        held = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", "Get-Clipboard -Raw"],
            capture_output=True, creationflags=NO_WINDOW, timeout=15,
        ).stdout.decode("utf-8", "replace").strip()
        if held == credential:
            subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", "Set-Clipboard -Value $null"],
                           creationflags=NO_WINDOW, timeout=15)
    try:
        await asyncio.to_thread(clear)
    except (OSError, subprocess.SubprocessError):
        pass


async def _start_sign_in() -> str:
    global _sign_in_task
    if _sign_in_task and not _sign_in_task.done():
        return "The T3 Code approval page is already open and waiting for the user. Nothing was archived."
    _origin()   # fail now, with a clear message, if the app is not running
    # The page wants a pairing code unless that browser is already signed in to
    # T3 Code. Make a short-lived one and leave it on the clipboard, so it never
    # has to be read out or typed.
    code_note = "If it asks for a pairing code, make one in T3 Code under Settings, Sharing and access."
    credential = ""
    try:
        made = json.loads(await _t3(
            "auth", "pairing", "create", *(part for scope in FULL_ACCESS for part in ("--scope", scope)),
            "--ttl", "10m", "--label", "Nova sign-in", "--json",
        ))
        credential = made["credential"]
        await asyncio.to_thread(
            subprocess.run, ["clip.exe"], input=credential.encode(), check=True, creationflags=NO_WINDOW
        )
        code_note = "If it asks for a pairing code, one is on the clipboard: paste it in. It works for ten minutes."
    except (RuntimeError, OSError, ValueError, KeyError, subprocess.SubprocessError):
        pass
    _sign_in_task = asyncio.create_task(_sign_in())
    # Never approved, or refused: nothing to do but let the next request ask again.
    _sign_in_task.add_done_callback(lambda task: task.cancelled() or task.exception())
    if credential:
        asyncio.create_task(_clear_clipboard(credential, _sign_in_task))
    return (
        "Nothing was archived yet: T3 Code needs the user to approve Nova once (it lasts 30 days). "
        "The approval page is now open in their browser. They should pick Full access (anything "
        "lower cannot archive threads that run with full access, as the ones started from here do) "
        f"and press Approve. {code_note} Then ask again and it will work."
    )


class _Mcp:
    """One short conversation with T3 Code's MCP endpoint."""

    def __init__(self, http, origin, token):
        self.http, self.url, self.sent = http, f"{origin}/mcp", 0
        self.headers = {"Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream"}

    async def _post(self, method, params=None, notify=False):
        body = {"jsonrpc": "2.0", "method": method, **({"params": params} if params is not None else {})}
        if not notify:
            self.sent += 1
            body["id"] = self.sent
        reply = await self.http.post(self.url, headers=self.headers, json=body)
        if reply.status_code in (401, 403):
            raise NotSignedIn()
        reply.raise_for_status()
        if reply.headers.get("mcp-session-id"):
            self.headers["Mcp-Session-Id"] = reply.headers["mcp-session-id"]
        if notify:
            return None
        text = reply.text
        if "event-stream" in reply.headers.get("content-type", ""):
            # Server-sent events: the answer is the data line carrying our id.
            for line in text.splitlines():
                if line.startswith("data:") and f'"id":{self.sent}' in line.replace(" ", ""):
                    text = line[5:]
        message = json.loads(text)
        if "error" in message:
            raise RuntimeError(message["error"].get("message") or "T3 Code refused the request.")
        return message["result"]

    async def open(self):
        await self._post("initialize", {
            "protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "Nova", "version": "1"},
        })
        await self._post("notifications/initialized", notify=True)

    async def call(self, tool, **args):
        result = await self._post("tools/call", {"name": tool, "arguments": args})
        if result.get("isError"):
            text = next((part.get("text") for part in result.get("content") or [] if part.get("text")), "")
            try:
                text = json.loads(text)["message"]
            except (ValueError, KeyError, TypeError):
                pass
            raise RuntimeError(text or f"T3 Code's {tool} failed.")
        return result.get("structuredContent") or {}


async def continue_on_model(thread: str, provider: str, model: str, message: str) -> None:
    """Switch a thread to another model and send it a message, so its next turn
    carries on in the same thread with everything it has done so far. The CLI
    cannot change a thread's model, so this goes through the MCP endpoint.
    Raises NotSignedIn when the user has not approved Nova there (or the
    approval ran out); it never opens the approval page by itself."""
    thread = _thread_id(thread)
    try:
        token = MCP_TOKEN.read_text(encoding="utf-8").strip()
    except OSError:
        raise NotSignedIn() from None
    async with httpx.AsyncClient(timeout=30) as http:
        mcp = _Mcp(http, _origin(), token)
        await mcp.open()
        await mcp.call("t3_thread_configure", threadId=thread, modelSelection={"instanceId": provider, "model": model})
        await mcp.call("t3_thread_send", threadId=thread, message=message, mode="auto")


ALL_PROJECTS = {"all", "*", "all projects", "every project", "everything"}


def _hours_idle(thread: dict, now: datetime) -> float:
    """Hours since T3 Code last recorded activity on the thread. One whose
    age cannot be read counts as fresh, so it is never swept up by age."""
    try:
        return (now - datetime.fromisoformat(thread["updatedAt"].replace("Z", "+00:00"))).total_seconds() / 3600
    except (KeyError, ValueError, AttributeError, TypeError):
        return 0.0


async def archive_threads(project: str = "", threads: str = "", idle_hours=None, settle: bool = False) -> str:
    """Archive the named threads, or with none named the finished threads in
    the project (or in every project, with project "all") that have had no
    activity for `idle_hours`. Archived threads leave the thread list but
    keep everything, and can be brought back from T3 Code. With `settle`
    they go to T3 Code's Settled group instead and stay in the list."""
    wanted = [t for t in re.split(r"[\s,;]+", str(threads or "").strip()) if t]
    project = str(project or "").strip().strip('"')
    everywhere = project.lower() in ALL_PROJECTS
    action, verb = ("settle", "Settled") if settle else ("archive", "Archived")
    nothing = f"Nothing was {verb.lower()}."
    if not wanted and not project:
        return f"Say which project to tidy (or all), or which thread ids to {action}. {nothing}"
    try:
        # Unasked, a sweep of every project or into Settled only takes threads idle for a day.
        hours = (24.0 if everywhere or settle else 0.0) if idle_hours in (None, "") else max(0.0, float(idle_hours))
    except (TypeError, ValueError):
        return f"idle_hours must be a number of hours. {nothing}"
    folder = None if wanted or everywhere else _project_path(project)
    try:
        token = MCP_TOKEN.read_text(encoding="utf-8").strip()
    except OSError:
        return await _start_sign_in()
    titles, skipped, recent, done, failed = {}, 0, 0, [], []
    try:
        async with httpx.AsyncClient(timeout=30) as http:
            mcp = _Mcp(http, _origin(), token)
            await mcp.open()
            if not wanted:
                scope = {"allProjects": True}
                if not everywhere:
                    found, cursor = [], 0
                    while cursor is not None:
                        page = await mcp.call("t3_project_list", cursor=cursor, limit=100)
                        found += page["projects"]
                        cursor = page.get("nextCursor")
                    project_id = next((p["id"] for p in found if _same_folder(p["workspaceRoot"], folder)), None)
                    if project_id is None:
                        return f"T3 Code did not list that project. {nothing}"
                    scope = {"projectId": project_id}
                now, cursor = datetime.now(UTC), 0
                while cursor is not None:
                    page = await mcp.call("t3_thread_list", **scope, cursor=cursor, limit=100, includeSubagents=False)
                    for thread in page["threads"]:
                        if thread["status"] not in FINISHED:
                            skipped += 1
                        elif settle and thread.get("settled"):
                            pass   # already there
                        elif hours and _hours_idle(thread, now) < hours:
                            recent += 1
                        else:
                            titles[thread["threadId"]] = thread["title"]
                    cursor = page.get("nextCursor")
                wanted = list(titles)
            for thread_id in wanted:
                try:
                    await mcp.call("t3_thread_organize", action=action, threadId=thread_id)
                    done.append(titles.get(thread_id, thread_id))
                except RuntimeError as e:
                    failed.append(f"{thread_id}: {e}")
    except NotSignedIn:
        MCP_TOKEN.unlink(missing_ok=True)   # expired, or revoked in T3 Code
        return await _start_sign_in()
    except httpx.HTTPError as e:
        return f"Could not reach T3 Code ({e.__class__.__name__}). Is it open? {verb} {len(done)} before that."
    if any("broader than parent mode" in f for f in failed):
        # Signed in with less access than those threads run with: sign in again.
        MCP_TOKEN.unlink(missing_ok=True)
        return f"{verb} {len(done)}, but the rest need a sign-in with full access. " + await _start_sign_in()
    lines = [f"{verb} {len(done)} thread{'' if len(done) == 1 else 's'}." if done else nothing]
    lines += [f"  {title[:80]}" for title in done[:30]]
    if len(done) > 30:
        lines.append(f"  ... and {len(done) - 30} more")
    if skipped:
        lines.append(f"Left alone {skipped} that {'is' if skipped == 1 else 'are'} still working, waiting on the user or not started.")
    if recent:
        lines.append(f"Left alone {recent} finished but active within the last {hours:g} hours.")
    if failed:
        lines += [f"Could not {action}:"] + [f"  {f}" for f in failed[:10]]
    if done and settle:
        lines.append("They are in T3 Code's Settled group: still in the app, nothing archived or deleted, and any can be unsettled there.")
    elif done:
        lines.append("They are kept, not deleted, and can be restored from the archived threads in T3 Code.")
    return "\n".join(lines)
