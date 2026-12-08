"""Meridian (Hytale) and Zenith (Minecraft) are sibling projects: a proxy with
modules, a world map, pathfinding, a Discord relay and Nova control, once for
each game. This watches both repositories and, when one side gets new work,
asks Opus once whether any of it belongs on the other side too.

How tokens are kept down:

    looking     plain `git` (a fetch, then `git log`) every "poll_seconds";
                no model is involved and nothing is spent
    batching    new commits wait until a side has been quiet for
                "settle_minutes", so a burst of ten commits is one question
    filtering   merges, commits that only touch docs, lock files or ignored
                folders, and commits that are themselves ports (they carry a
                "Parity-Port:" line) never reach the model
    one call    the question is commit subjects, short bodies and changed file
                names, plus the other side's recent subjects so Opus can see
                what is already there. No diffs. One throwaway CLI process on
                the subscription, its tools off. A few thousand tokens.
    a cap       at most "max_checks_per_day" automatic questions

What Opus thinks is worth bringing across becomes a suggestion; the plugin
(plugins/parity_watch.py) has Nova ask the user about it, and a yes starts a
T3 Code thread in the other project with the commits to read.

config.json, all optional:

    "parity_watch": {
        "enabled": true,
        "poll_seconds": 300, "settle_minutes": 15, "max_checks_per_day": 6,
        "model": "claude-opus-5-5", "effort": "low", "fetch": true,
        "sides": {"meridian": {...}, "zenith": {...}}   # see DEFAULT_SIDES
    }

A side given in "sides" replaces that side's defaults key by key."""
import asyncio
import json
import re
import time
from pathlib import Path

NO_WINDOW = 0x08000000
HOME = Path.home()
DEFAULT_SIDES = {
    "meridian": {
        "label": "Meridian (Hytale)",
        "repos": [str(HOME / "Desktop" / "Infrastructure" / "Hytale-V" / "meridian")],
        "project": "Hytale-V",
        "about": "Hytale. A Rust man-in-the-middle proxy (proxy/rust) with Nova modules in the game "
                 "(ESP, fly, KillAura, Baritone pathfinding, a world map kept for good, markers, schematic "
                 "printer, Discord relay, hot Rhai modules, a control port Nova talks to), a click menu and "
                 "HUD, and an egui launcher (launcher/rust).",
        "ignore": [],
    },
    "zenith": {
        "label": "Zenith (Minecraft)",
        "repos": [str(HOME / "Desktop" / "Infrastructure" / "Zenith")],
        "project": "Zenith",
        "about": "Minecraft. A ZenithProxy fork (upstream/, Java) with Nova modules, a Rust proxy (spike/, "
                 "azalea, elytra pathing), Zenith Panel (panel/, a Rust web app with a live world map, stash "
                 "and bot control), partychat (Rust), and the WssConnect client mod (wssconnect/, Java) with "
                 "hot-loaded Nova modules.",
        "ignore": ["scratch/", "testenv/", "llms.txt", "llms-full.txt", "analyze-whole-app.md"],
    },
}
POLL_SECONDS = 300
SETTLE_MINUTES = 15
MAX_CHECKS_PER_DAY = 6
MODEL = "claude-opus-5-5"
EFFORT = "low"
RETRY_SECONDS = 1800          # after a failed question
KEEP_TIPS = 24                # commits remembered per repo as "already seen up to here"
MAX_PENDING = 40              # commits per side held for one question
HISTORY = 30                  # the other side's recent subjects shown for context
BODY_CHARS = 280
FILES_SHOWN = 8
MAX_SUGGESTIONS = 3
KEEP_SUGGESTIONS = 60
PORT_MARK = "Parity-Port:"
TRIVIAL = re.compile(
    r"(^|/)(readme[^/]*|changelog[^/]*|license[^/]*|[^/]*\.md|[^/]*\.lock|\.gitignore|\.gitattributes)$", re.I
)
SHA = re.compile(r"[0-9a-f]{7,40}")


# --------------------------------------------------------------- settings ----
def settings(cfg) -> dict:
    given = cfg.get("parity_watch")
    given = given if isinstance(given, dict) else {"enabled": given is not False}
    sides = {}
    custom = given.get("sides") if isinstance(given.get("sides"), dict) else {}
    for key in dict.fromkeys([*DEFAULT_SIDES, *custom]):
        side = {**DEFAULT_SIDES.get(key, {"label": key, "repos": [], "project": "", "about": "", "ignore": []}),
                **(custom.get(key) or {})}
        side["repos"] = [str(Path(r).expanduser()) for r in side.get("repos") or []]
        sides[key] = side
    return {
        "enabled": given.get("enabled", True) is not False,
        "poll_seconds": max(60.0, float(given.get("poll_seconds") or POLL_SECONDS)),
        "settle_minutes": max(0.0, float(given.get("settle_minutes", SETTLE_MINUTES))),
        "max_checks_per_day": int(given.get("max_checks_per_day", MAX_CHECKS_PER_DAY)),
        "model": str(given.get("model") or MODEL),
        "effort": str(given.get("effort") or EFFORT),
        "fetch": given.get("fetch", True) is not False,
        "sides": sides,
    }


def other(sides: dict, key: str) -> str:
    return next((k for k in sides if k != key), "")


# ------------------------------------------------------------------ state ----
def fresh_state() -> dict:
    return {"tips": {}, "pending": {}, "quiet_since": 0.0, "suggestions": [], "checks": [],
            "next_id": 1, "off": False, "failed_at": 0.0, "last": ""}


def load(path: Path) -> dict:
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return fresh_state()
    if not isinstance(state, dict):
        return fresh_state()
    for key, value in fresh_state().items():
        state.setdefault(key, value)
    return state


def save(path: Path, state: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    scratch = path.with_suffix(".tmp")
    scratch.write_text(json.dumps(state, indent=1), encoding="utf-8")
    scratch.replace(path)


# -------------------------------------------------------------------- git ----
async def git(repo: str, *args, timeout: float = 60) -> str:
    process = await asyncio.create_subprocess_exec(
        "git", "-C", repo, *args, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        stdin=asyncio.subprocess.DEVNULL, creationflags=NO_WINDOW,
    )
    try:
        out, err = await asyncio.wait_for(process.communicate(), timeout)
    except BaseException:
        if process.returncode is None:
            process.kill()
        raise
    if process.returncode:
        raise RuntimeError(err.decode("utf-8", "replace").strip()[:300] or f"git {args[0]} failed")
    return out.decode("utf-8", "replace")


async def tips(repo: str, fetch: bool) -> list[str]:
    """The commits worth following in a repo: HEAD, its upstream branch and the
    remote's default branch, after a quiet fetch (a failed fetch is no reason
    not to look at what is here)."""
    if fetch:
        try:
            await git(repo, "fetch", "--quiet", "--no-tags", timeout=90)
        except Exception as e:
            print(f"[parity_watch] fetch failed in {repo}: {e}")
    found = []
    for ref in ("HEAD", "@{upstream}", "refs/remotes/origin/HEAD"):
        try:
            found.append((await git(repo, "rev-parse", "--verify", "--quiet", ref + "^{commit}")).strip())
        except Exception:
            pass
    return list(dict.fromkeys(t for t in found if t))


async def _known(repo: str, shas: list[str]) -> list[str]:
    kept = []
    for sha in shas:
        try:
            await git(repo, "cat-file", "-e", sha + "^{commit}", timeout=15)
            kept.append(sha)
        except Exception:
            pass
    return kept


def parse_log(text: str) -> list[dict]:
    """`git log --numstat` in the format new_commits asks for, as dicts."""
    commits = []
    for chunk in text.split("\x1e"):
        if "\x1d" not in chunk:
            continue
        head, _, stats = chunk.partition("\x1d")
        parts = head.split("\x1f")
        if len(parts) < 5:
            continue
        files = []
        for line in stats.strip().splitlines():
            bits = line.split("\t")
            if len(bits) == 3:
                added, removed, name = bits
                files.append({"path": name.strip(), "add": int(added) if added.isdigit() else 0,
                              "del": int(removed) if removed.isdigit() else 0})
        commits.append({"sha": parts[0].strip(), "short": parts[1].strip(), "at": int(parts[2] or 0),
                        "subject": parts[3].strip(), "body": parts[4].strip(), "files": files})
    return commits


async def new_commits(repo: str, old: list[str], new: list[str], limit: int = MAX_PENDING) -> list[dict]:
    """Commits reachable from `new` and from none of `old`, newest first, merges left out."""
    old = await _known(repo, old)
    if not old:
        return []
    text = await git(repo, "log", "--no-merges", f"--max-count={limit}", "--numstat",
                     "--format=%x1e%H%x1f%h%x1f%ct%x1f%s%x1f%b%x1d", *new, "--not", *old)
    return parse_log(text)


def worth_asking(commit: dict, ignore=()) -> bool:
    """False for commits Opus need not see: ports already, or only docs, lock
    files and ignored folders."""
    if PORT_MARK.lower() in commit.get("body", "").lower():
        return False
    real = [f["path"] for f in commit.get("files") or []
            if not TRIVIAL.search(f["path"]) and not any(f["path"].startswith(p) for p in ignore)]
    return bool(real)


async def history(repo: str, count: int = HISTORY) -> list[str]:
    try:
        return [line for line in (await git(repo, "log", "--no-merges", f"--max-count={count}",
                                            "--format=%h %s", "HEAD")).splitlines() if line.strip()]
    except Exception:
        return []


# ---------------------------------------------------------------- looking ----
async def look(state: dict, conf: dict, now: float | None = None) -> int:
    """One sweep of every repo, no model involved. New commits go to
    state["pending"]; the first look at a repo only notes where it is.
    Returns how many commits were added."""
    now = now or time.time()
    added = 0
    for key, side in conf["sides"].items():
        for repo in side["repos"]:
            if not Path(repo, ".git").exists():
                continue
            current = await tips(repo, conf["fetch"])
            if not current:
                continue
            seen = state["tips"].get(repo) or []
            if seen and not set(current) <= set(seen):
                found = await new_commits(repo, seen, current)
                held = state["pending"].setdefault(key, [])
                have = {c["sha"] for c in held}
                for commit in reversed(found):   # oldest first
                    if commit["sha"] in have:
                        continue
                    commit["repo"] = repo
                    commit["ask"] = worth_asking(commit, side.get("ignore") or ())
                    held.append(commit)
                    added += 1
                del held[:-MAX_PENDING]
            state["tips"][repo] = list(dict.fromkeys([*current, *seen]))[:KEEP_TIPS]
    if added:
        state["quiet_since"] = now
    return added


def due(state: dict, conf: dict, now: float | None = None) -> bool:
    """Is it time for the automatic question?"""
    now = now or time.time()
    if state.get("off") or not any(c.get("ask") for held in state["pending"].values() for c in held):
        return False
    if now - state.get("quiet_since", 0) < conf["settle_minutes"] * 60:
        return False
    if now - state.get("failed_at", 0) < RETRY_SECONDS:
        return False
    today = [t for t in state["checks"] if now - t < 86400]
    return len(today) < conf["max_checks_per_day"]


# --------------------------------------------------------------- the question
def _files(commit: dict) -> str:
    files = sorted(commit.get("files") or [], key=lambda f: f["add"] + f["del"], reverse=True)
    shown = ", ".join(f"{f['path']} +{f['add']}-{f['del']}" for f in files[:FILES_SHOWN])
    more = len(files) - FILES_SHOWN
    return shown + (f", and {more} more" if more > 0 else "")


def prompt(state: dict, conf: dict, histories: dict) -> str:
    sides = conf["sides"]
    lines = [
        "Two sibling projects by the same developer do the same kinds of things for two different games: "
        "a proxy with modules, a world map, pathfinding, a Discord relay, a control channel for the "
        "developer's assistant Nova, and a UI. Ideas move between them; code mostly does not, since the "
        "games, protocols and languages differ.",
        "",
    ]
    for key, side in sides.items():
        lines.append(f"[{key}] {side['label']}: {side.get('about') or ''}")
    for key, held in state["pending"].items():
        asked = [c for c in held if c.get("ask")]
        if not asked or key not in sides:
            continue
        lines += ["", f"New commits on [{key}], oldest first:"]
        for c in asked:
            lines.append(f"- {c['short']} {c['subject']}")
            body = " ".join(c.get("body", "").split())
            if body:
                lines.append(f"  {body[:BODY_CHARS]}{' ...' if len(body) > BODY_CHARS else ''}")
            lines.append(f"  files: {_files(c)}")
        target = other(sides, key)
        if histories.get(target):
            lines += ["", f"Recent commits on [{target}], newest first, for what it already has:"]
            lines += [f"- {h}" for h in histories[target]]
    lines += [
        "",
        "Which of the new commits describe something worth building on the other side as well? Suggest only "
        "what makes sense in the other game and that it does not already have. Leave out fixes to code only "
        "one side has, stack-specific security or dependency work, removals, refactors, docs, version bumps "
        "and builds. Group commits that make one feature. At most 3 suggestions.",
        "",
        'Reply with JSON only, no prose: {"suggestions": [{"from": "<side key>", "commits": ["<short sha>"], '
        '"title": "<at most 8 words>", "why": "<one sentence: what the user gains on the other side>", '
        '"port": "<two to four sentences: what to build there and where, in that project\'s terms>", '
        '"size": "small|medium|large", "confidence": "high|medium|low"}]}. '
        'When nothing is worth it: {"suggestions": []}',
    ]
    return "\n".join(lines)


def parse_answer(text: str, state: dict, conf: dict) -> list[dict]:
    """The model's JSON as checked suggestions: known sides and commits only,
    low confidence left out."""
    match = re.search(r"\{.*\}", text or "", re.S)
    if not match:
        raise ValueError("the answer had no JSON in it")
    data = json.loads(match.group(0))
    found = []
    for item in (data.get("suggestions") or [])[:MAX_SUGGESTIONS]:
        if not isinstance(item, dict):
            continue
        source = str(item.get("from") or "").strip().lower()
        if source not in conf["sides"] or str(item.get("confidence") or "").lower() == "low":
            continue
        held = state["pending"].get(source, [])
        chosen = []
        for sha in item.get("commits") or []:
            sha = str(sha).strip().lower()
            if not SHA.fullmatch(sha):
                continue
            hit = next((c for c in held if c["sha"].startswith(sha)), None)
            if hit and hit not in chosen:
                chosen.append(hit)
        if not chosen or not str(item.get("title") or "").strip():
            continue
        found.append({
            "from": source, "to": other(conf["sides"], source), "commits": [c["sha"] for c in chosen],
            "repo": chosen[0]["repo"], "subjects": [c["subject"] for c in chosen],
            "title": str(item["title"]).strip()[:80], "why": str(item.get("why") or "").strip()[:300],
            "port": str(item.get("port") or "").strip()[:800], "size": str(item.get("size") or "").strip()[:10],
            "confidence": str(item.get("confidence") or "").strip()[:10],
        })
    return found


async def ask_model(cfg: dict, conf: dict, text: str) -> str:
    """One question to Opus: the subscription CLI in a throwaway process with
    its tools off, else the API when Nova is set up for it."""
    from . import cli, llm

    asked = {**cfg, "claude_model": conf["model"], "claude_effort": conf["effort"]}
    if cli.usable(cfg):
        try:
            return await cli.complete(asked, text)
        except cli.CliError as e:
            if not cli.api_fallback(cfg):
                raise
            print(f"[parity_watch] the CLI could not answer, the API will: {e}")
    response = await llm._client(cfg).messages.create(
        model=conf["model"], max_tokens=1500, messages=[{"role": "user", "content": text}],
    )
    llm._report_claude(cfg, response, conf["model"])
    return "".join(b.text for b in response.content if b.type == "text").strip()


async def check(state: dict, cfg: dict, conf: dict, asker=None, now: float | None = None) -> list[dict]:
    """Ask about everything pending, add what comes back as suggestions and
    clear the pending commits. Raises when the model could not be asked; the
    commits then stay pending for the next try."""
    now = now or time.time()
    asked = {k: [c for c in held if c.get("ask")] for k, held in state["pending"].items()}
    if not any(asked.values()):
        state["pending"] = {}
        state["last"] = "Nothing new worth a look."
        return []
    histories = {}
    for key in asked:
        target = other(conf["sides"], key)
        if asked[key] and target and target not in histories:
            repos = conf["sides"][target]["repos"]
            histories[target] = await history(repos[0]) if repos else []
    state["checks"] = [t for t in state["checks"] if now - t < 86400] + [now]
    try:
        answer = await (asker or ask_model)(cfg, conf, prompt(state, conf, histories))
        found = parse_answer(answer, state, conf)
    except Exception:
        state["failed_at"] = now
        raise
    for item in found:
        item.update(id=f"p{state['next_id']}", at=now, state="new", thread="")
        state["next_id"] += 1
    state["suggestions"] = (state["suggestions"] + found)[-KEEP_SUGGESTIONS:]
    looked = sum(len(v) for v in asked.values())
    state["last"] = (f"Opus read {looked} new commit{'s' * (looked != 1)} and suggested "
                     f"{len(found) or 'nothing'} to bring across.")
    state["pending"], state["failed_at"] = {}, 0.0
    return found


# ------------------------------------------------------------ porting -------
def find(state: dict, ident: str) -> dict | None:
    ident = str(ident or "").strip().lower().lstrip("#")
    if ident.isdigit():
        ident = "p" + ident
    return next((s for s in state["suggestions"] if s["id"] == ident), None)


def open_suggestions(state: dict) -> list[dict]:
    return [s for s in state["suggestions"] if s["state"] in ("new", "told")]


def job_message(item: dict, conf: dict, notes: str = "") -> str:
    source, target = conf["sides"][item["from"]], conf["sides"][item["to"]]
    repos = target["repos"]
    shorts = " ".join(c[:9] for c in item["commits"])
    lines = [
        f"Bring a change from {source['label']} to {target['label']}.",
        "",
        f"{item['title']}",
        f"Why: {item['why']}" if item.get("why") else None,
        f"What to build: {item['port']}" if item.get("port") else None,
        f"From the user: {notes.strip()}" if notes.strip() else None,
        "",
        f"The original is in the {source['label']} repository at {item['repo']}, commit"
        f"{'s' * (len(item['commits']) != 1)} {shorts}:",
        *[f"- {s}" for s in item.get("subjects") or []],
        f"Read it first: git -C \"{item['repo']}\" show --stat {shorts}, then the diffs of the files that matter.",
        "",
        f"Do the work in {' and '.join(repos) if repos else 'this project'}. Bring the idea, not the code: "
        "follow this project's own architecture, language and conventions, and the way it already does similar "
        "features. Build it and run the project's tests or checks. Commit on the current branch in the "
        "repository's usual message style, ending the message with this line:",
        f"{PORT_MARK} {item['from']}@{shorts.replace(' ', ',')}",
        "(Nova's parity watcher reads that line, so it never suggests sending this port back.) Do not push.",
        "When done, say what you built, what you left out and why, and how to try it.",
    ]
    return "\n".join(line for line in lines if line is not None).replace("\n\n\n", "\n\n")


def status(state: dict, conf: dict, now: float | None = None) -> str:
    now = now or time.time()
    if not conf["enabled"]:
        return 'The parity watcher is switched off in config.json ("parity_watch").'
    sides = " and ".join(s["label"] for s in conf["sides"].values())
    lines = [f"Parity watcher for {sides}: {'paused' if state.get('off') else 'watching'}."]
    held = sum(1 for v in state["pending"].values() for c in v if c.get("ask"))
    if held:
        wait = max(0, conf["settle_minutes"] * 60 - (now - state.get("quiet_since", 0)))
        lines.append(f"{held} new commit{'s' * (held != 1)} waiting for Opus"
                     + (f" (asks in about {int(wait // 60) + 1} min, once the repos are quiet)." if wait else "."))
    today = len([t for t in state["checks"] if now - t < 86400])
    lines.append(f"Opus asked {today} time{'s' * (today != 1)} in the last day (cap {conf['max_checks_per_day']}).")
    if state.get("last"):
        lines.append(f"Last check: {state['last']}")
    for s in open_suggestions(state):
        frm, to = conf["sides"][s["from"]]["label"], conf["sides"][s["to"]]["label"]
        lines.append(f"[{s['id']}] {frm} -> {to}: {s['title']} ({s.get('size') or '?'}). {s['why']}")
    sent = [s for s in state["suggestions"] if s["state"] == "sent"][-3:]
    for s in sent:
        lines.append(f"[{s['id']}] sent to T3 Code: {s['title']} (thread {s['thread']})")
    if not open_suggestions(state):
        lines.append("No open suggestions.")
    return "\n".join(lines)
