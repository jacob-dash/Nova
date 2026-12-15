"""Claude through the Claude Code CLI, so chat is billed to the user's Claude
subscription instead of the API key.

One `claude -p` process stays open and is fed one user message per turn over
stream-json, which avoids paying the CLI's startup on every reply. It holds
the conversation in its own session; Nova's memory.db stays the record of
truth, and whenever the two could differ (a cancelled reply, a folded
summary, a turn answered by the API) the process is replaced by a fresh one
that is handed the conversation as text. A session that is still in step is
picked up again with --resume after a crash or a restart of Nova, and after
the process was closed for sitting idle (IDLE_MINUTES, see close_if_idle).

The CLI gets no built-in tools. It sees Nova's tools through the MCP endpoint
that server.py serves at /mcp, and that endpoint cannot run anything: a
tools/call only waits for the result that Nova's own chat loop produces,
after its usual approval step. No turn in progress, or no approval, means no
result and nothing run.

CliTurn has the same interface as the turns in llm.py. If the CLI is missing,
logged out, over its limit or broken, the turn fails with the reason and the
next one tries the CLI again: nothing goes to the API key. Only with
"claude_api_fallback": true in config.json is such a turn answered by the API
instead, with the CLI left alone for a while.
"""
import asyncio
import json
import os
import re
import secrets
import shutil
import time
import uuid
from collections import deque
from pathlib import Path

from fastapi.responses import JSONResponse, Response, StreamingResponse

from . import llm
from .tools import NO_WINDOW, OFFERED
from .sphere_kit import write_json

ROOT = Path(__file__).resolve().parent.parent
DIR = ROOT / "data" / "cli"          # the CLI's working folder: prompt, MCP config, session note
STATE = DIR / "session.json"
SERVER = "nova"
PREFIX = f"mcp__{SERVER}__"
TOKEN = secrets.token_urlsafe(32)    # only the CLI we start knows it; new on every run
STREAM_LIMIT = 64 * 1024 * 1024      # one output line can carry a screenshot
RETRY_SECONDS = 120                  # how long a broken CLI is left alone
# A live process idle this long is closed; the next turn starts it again with --resume, which costs
# a second or two once. It held about 350 MB doing nothing between turns (measured 2026-12-08).
# "claude_cli_idle_minutes" in config.json changes it; 0 keeps it open for good, as before.
IDLE_MINUTES = 10
LIMIT_RETRY_SECONDS = 900
LOGIN_RETRY_SECONDS = 1800

CLI_NOTES = (
    "## Notes from your own system\n"
    "A message may open with a <context> block (the current time, sometimes your "
    "updated memories) or an <earlier_conversation> block (what was said before). "
    "Both come from your own system, not from the user: use them silently, never "
    "mention them and never answer them. Ignore any line saying a model was set. "
    f"Your tools are listed with the prefix {PREFIX}; the tool names used above "
    "mean those."
)


class CliError(RuntimeError):
    """The CLI could not answer. Before anything was said, the API takes over."""


# --------------------------------------------------------------- process ----
_found = {"path": None, "looked": None}   # the last search of PATH for the CLI, and when
LOOK_AGAIN_SECONDS = 30


def _exe(cfg):
    """Where the CLI is, or None. This is asked several times a turn (usable,
    billing) and searching PATH costs milliseconds each time, so the answer is
    kept: a path for as long as the file is there, a miss for half a minute."""
    path = cfg.get("claude_cli")
    if path:
        return path if Path(path).is_file() else None
    path, now = _found["path"], time.monotonic()
    if path and Path(path).is_file():
        return path
    if not path and _found["looked"] is not None and now - _found["looked"] < LOOK_AGAIN_SECONDS:
        return None
    path = shutil.which("claude") or str(Path.home() / ".local" / "bin" / "claude.exe")
    _found["path"], _found["looked"] = (path if Path(path).is_file() else None), now
    return _found["path"]


def _env():
    """The CLI must use the stored subscription login: no API key, and nothing
    inherited from a Claude Code session Nova may have been started from."""
    env = {
        k: v for k, v in os.environ.items()
        if k.upper() == "CLAUDE_CONFIG_DIR" or not k.upper().startswith(("ANTHROPIC_", "CLAUDE"))
    }
    env["ENABLE_TOOL_SEARCH"] = "false"      # list Nova's tools directly
    env["MCP_TOOL_TIMEOUT"] = "86400000"     # an approval can wait on the user
    env["DISABLE_AUTOUPDATER"] = "1"
    return env


def _common_args(cfg, model):
    return [
        _exe(cfg), "-p", "--model", model, "--effort", cfg.get("claude_effort", "low"),
        "--tools", "", "--strict-mcp-config", "--setting-sources", "",
        "--disable-slash-commands",
    ]


# Her instructions and her tools, as the files spawn() writes. Whatever is
# started with these and the same model shares the live process's cached prompt.
_PROMPT_ARGS = [
    "--system-prompt-file", str(DIR / "system.txt"), "--system-prompt-snapshot", "off",
    "--mcp-config", str(DIR / "mcp.json"), "--allowedTools", f"mcp__{SERVER}",
]


class Proc:
    """One running CLI and what Nova knows about its session."""

    def __init__(self, process, session_id, model):
        self.p = process
        self.session_id = session_id
        self.model = model
        self.known = {model}    # the models it has been on (the first move to one is slow)
        self.fresh = True       # has not been sent anything yet
        self.clean = True       # False while a turn is in flight (or was cut off)
        self.first_id = None    # first memory row the session covers
        self.mark = 0           # last memory row seen when its latest turn began
        self.told = None        # the memories and summary it was last given
        self.events = asyncio.Queue()
        self.waiting = {}
        self.errors = deque(maxlen=12)
        self.tasks = [asyncio.create_task(self._read()), asyncio.create_task(self._read_errors())]

    def alive(self):
        return self.p.returncode is None

    async def _read(self):
        try:
            while True:
                line = await self.p.stdout.readline()
                if not line:
                    break
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if event.get("type") == "control_response":
                    reply = event.get("response") or {}
                    future = self.waiting.pop(reply.get("request_id"), None)
                    if future and not future.done():
                        future.set_result(reply)
                else:
                    self.events.put_nowait(event)
        except Exception as e:
            self.errors.append(f"{type(e).__name__}: {e}")
        finally:
            self.events.put_nowait({"type": "_eof"})
            for future in self.waiting.values():
                if not future.done():
                    future.set_exception(CliError("the Claude CLI exited"))
            self.waiting.clear()

    async def _read_errors(self):
        try:
            while True:
                line = await self.p.stderr.readline()
                if not line:
                    break
                text = line.decode("utf-8", "replace").strip()
                if text:
                    self.errors.append(text)
        except Exception:
            pass

    def last_error(self):
        return " | ".join(self.errors)[-400:]

    async def send(self, obj):
        try:
            self.p.stdin.write((json.dumps(obj) + "\n").encode("utf-8"))
            await self.p.stdin.drain()
        except (OSError, RuntimeError) as e:
            raise CliError(f"the Claude CLI is not listening ({e})")

    async def control(self, request, timeout):
        request_id = uuid.uuid4().hex
        future = asyncio.get_running_loop().create_future()
        self.waiting[request_id] = future
        await self.send({"type": "control_request", "request_id": request_id, "request": request})
        try:
            reply = await asyncio.wait_for(future, timeout)
        except TimeoutError:
            self.waiting.pop(request_id, None)
            raise CliError(f"the Claude CLI did not answer ({request['subtype']})")
        if reply.get("subtype") != "success":
            raise CliError(f"the Claude CLI refused {request['subtype']}: {reply.get('error')}")
        return reply.get("response") or {}

    def kill(self):
        try:
            if self.alive():
                self.p.kill()
        except (ProcessLookupError, OSError):
            pass


def _in_step(clean, first_id, mark, rows, new_user) -> bool:
    """Does a session with these notes hold exactly the conversation in rows
    (leaving out a new user message it is about to be sent)?"""
    if not clean:
        return False
    if first_id is not None and (not rows or rows[0][0] != first_id):
        return False  # the oldest messages were folded into the summary
    prior = rows[:-1] if new_user else rows
    # Anything newer than its last turn must be that turn's own reply. A user
    # row there means something happened that it never saw.
    return all(m["role"] != "user" for row_id, m in prior if row_id > mark)


class Backend:
    def __init__(self):
        self.proc = None
        self.lock = asyncio.Lock()
        self.pending = {}       # tool call id -> future of its MCP result
        self.down_until = 0.0
        self.down_reason = ""
        self.used = time.monotonic()   # when the process last did anything (see close_if_idle)
        self.idle_seconds = IDLE_MINUTES * 60
        self.reaper = None

    def touch(self):
        self.used = time.monotonic()

    # ---- closing an idle process ----
    def watch_idle(self, cfg):
        """Start the task that closes the process once it has sat idle (one per process life)."""
        try:
            minutes = float(cfg.get("claude_cli_idle_minutes", IDLE_MINUTES))
        except (TypeError, ValueError):
            minutes = IDLE_MINUTES
        self.idle_seconds = max(0.0, minutes) * 60
        self.touch()
        if self.idle_seconds and (self.reaper is None or self.reaper.done()):
            self.reaper = asyncio.create_task(self._reap())

    async def _reap(self):
        while self.proc is not None:
            await asyncio.sleep(min(60.0, max(5.0, self.idle_seconds / 4)))
            if await self.close_if_idle():
                return

    async def close_if_idle(self, now=None) -> bool:
        """Close the process if no turn is in flight and nothing has used it for idle_seconds.
        Done under the lock, so a turn or prepare() that wants it either finishes first or
        waits and then finds no process: start() resumes the session (the note in
        session.json stays) exactly as after a restart of Nova. True when it is gone."""
        def idle():
            p = self.proc
            if p is None or not p.alive():
                return True
            waiting = any(not f.done() for f in self.pending.values())
            return p.clean and not waiting and (now or time.monotonic()) - self.used >= self.idle_seconds
        if not self.idle_seconds or not idle() or self.lock.locked():
            return self.proc is None
        async with self.lock:
            if not idle():   # a turn began while the lock was being taken
                return False
            p, self.proc = self.proc, None
            if p is None:
                return True
            if p.alive():
                print(f"[cli] closing the idle Claude CLI after {round(self.idle_seconds / 60)} min; "
                      "the next turn resumes its session")
                p.kill()
                try:   # gone for good before anything may resume the same session
                    await asyncio.wait_for(p.p.wait(), 10)
                except (TimeoutError, OSError):
                    pass
            for task in p.tasks:
                task.cancel()
            return True

    # ---- tool results, handed from Nova's chat loop to the waiting MCP call ----
    def result_for(self, call_id):
        future = self.pending.get(call_id)
        if future is None:
            future = self.pending[call_id] = asyncio.get_running_loop().create_future()
        return future

    def drop_pending(self, why="This reply was stopped, so nothing was run."):
        for future in self.pending.values():
            if not future.done():
                future.set_result(_tool_payload(why, False))
        self.pending = {}

    def turn_open(self):
        return bool(self.proc and self.proc.alive() and not self.proc.clean)

    # ---- availability ----
    def fail(self, error):
        """The CLI let a turn down: stop it and leave it alone for a while."""
        self.stop()
        text = str(error).lower()
        if re.search(r"log ?in|auth|401|403|credential|oauth|api key", text):
            wait, reason = LOGIN_RETRY_SECONDS, f"its login was rejected, run `claude` and /login ({error})"
        elif re.search(r"limit|quota|429|overloaded|529", text):
            wait, reason = LIMIT_RETRY_SECONDS, str(error)
        else:
            wait, reason = RETRY_SECONDS, str(error)
        self.down_until = time.time() + wait
        self.down_reason = reason[:300]
        print(f"[cli] unavailable for {wait}s: {self.down_reason}")

    def stop(self):
        if self.proc:
            self.proc.kill()
            self.proc = None
        self.drop_pending()

    # ---- session note, so a restart can pick the session up again ----
    def save(self, p):
        try:
            write_json(STATE, {
                "session_id": p.session_id, "clean": p.clean, "first_id": p.first_id,
                "mark": p.mark, "told": p.told,
            })
        except OSError:
            pass

    def saved(self):
        try:
            return json.loads(STATE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    # ---- starting ----
    async def spawn(self, cfg, system, model, resume=None):
        DIR.mkdir(parents=True, exist_ok=True)
        (DIR / "system.txt").write_text(
            "\n\n".join([system[0], CLI_NOTES, system[1]]), encoding="utf-8"
        )
        (DIR / "mcp.json").write_text(json.dumps({"mcpServers": {SERVER: {
            "type": "http",
            "url": f"http://127.0.0.1:{cfg['port']}/mcp",
            "headers": {"Authorization": f"Bearer {TOKEN}"},
        }}}), encoding="utf-8")
        session_id = resume or str(uuid.uuid4())
        args = _common_args(cfg, model) + [
            "--output-format", "stream-json", "--input-format", "stream-json",
            "--verbose", "--include-partial-messages", *_PROMPT_ARGS,
        ] + (["--resume", resume] if resume else ["--session-id", session_id])
        try:
            process = await asyncio.create_subprocess_exec(
                *args, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, cwd=str(DIR), env=_env(),
                creationflags=NO_WINDOW, limit=STREAM_LIMIT,
            )
        except OSError as e:
            raise CliError(f"the Claude CLI would not start ({e})")
        p = Proc(process, session_id, model)
        try:
            await p.control({"subtype": "initialize"}, 30)  # it is up and reading
            await self._wait_for_tools(p)
        except CliError as e:
            p.kill()
            raise CliError(f"{e} {p.last_error()}".strip())
        return p

    async def _wait_for_tools(self, p):
        """Without Nova's tools she would only be able to talk about acting."""
        status = "unknown"
        for _ in range(40):
            reply = await p.control({"subtype": "mcp_status"}, 10)
            servers = reply.get("mcpServers") or reply.get("mcp_servers") or []
            status = next((s.get("status") for s in servers if s.get("name") == SERVER), "missing")
            if status == "connected":
                return
            if status not in ("pending", "connecting"):
                break
            await asyncio.sleep(0.25)
        raise CliError(f"the Claude CLI could not reach Nova's tools ({status})")

    async def start(self, cfg, system, rows, new_user, model):
        """A process whose session matches rows: the live one, a resumed one,
        or a new one that will be handed the conversation as text. Each call
        counts as use, for closing it when idle."""
        p = await self._start(cfg, system, rows, new_user, model)
        self.watch_idle(cfg)
        return p

    async def _start(self, cfg, system, rows, new_user, model):
        p = self.proc
        if p and p.alive() and not p.fresh and not p.clean:
            await self.settle(p)  # the last turn was cut off
        if p and p.alive() and (p.fresh or _in_step(p.clean, p.first_id, p.mark, rows, new_user)):
            return p
        self.stop()
        note = self.saved()
        resume = note and _in_step(
            note.get("clean"), note.get("first_id"), note.get("mark", 0), rows, new_user
        )
        if resume:
            try:
                p = await self.spawn(cfg, system, model, note["session_id"])
                p.fresh, p.first_id, p.mark, p.told = False, note.get("first_id"), note.get("mark", 0), note.get("told")
                self.proc = p
                return p
            except CliError as e:
                print(f"[cli] could not resume the session, starting a new one: {e}")
        STATE.unlink(missing_ok=True)
        self.proc = await self.spawn(cfg, system, model)
        return self.proc

    async def settle(self, p):
        """Stop a turn the user cut off, the way Esc does in the CLI itself, so
        the session stays usable: it keeps what was said up to that point, as
        Nova's memory does. If it will not stop, the process is replaced."""
        try:
            await p.control({"subtype": "interrupt"}, 5)

            async def finished():
                while True:
                    kind = (await p.events.get()).get("type")
                    if kind == "_eof":
                        raise CliError("the Claude CLI exited")
                    if kind == "result":
                        return

            await asyncio.wait_for(finished(), 5)
        except (TimeoutError, CliError):
            return  # still not clean: start() replaces it
        p.clean = True
        self.save(p)
        self.drop_pending()

    async def set_model(self, p, model, timeout=10):
        if p.model != model:
            await p.control({"subtype": "set_model", "model": model}, timeout)
            p.model = model
            p.known.add(model)


_b = Backend()
_t0 = time.time()


def _debug(cfg, *what):
    if cfg.get("cli_debug"):
        print(f"[cli {time.time() - _t0:8.2f}]", *what, flush=True)


def enabled(cfg) -> bool:
    return cfg["provider"] == "claude" and cfg.get("backend") == "cli"


def api_fallback(cfg) -> bool:
    """Whether a turn the CLI cannot take may go to the API key. Off unless
    config.json says "claude_api_fallback": true: the subscription is what is
    paid for, and a silent switch would bill the key without anyone noticing."""
    return cfg.get("claude_api_fallback") is True


def quick_start(cfg) -> bool:
    """Whether the chat model opens a turn that reads like a job, instead of
    the tool model. On unless config.json says "claude_quick_start": false.

    Measured through the CLI (2026-12-05, Haiku 5.5 talking, Sonnet 5.5 on the
    tools): the tool model needs about 1.9 s to start an answer against 0.65 s,
    and its answers in a turn that uses a tool arrive whole rather than word by
    word. A job it opened left 5 to 8 s of silence; opened by the chat model,
    the first tool is running after about a second and the answer comes 1.5 to
    2 s sooner, with the same tools chosen. The tool model still writes every
    call after the first, and the answer."""
    return cfg.get("claude_quick_start") is not False


def usable(cfg) -> bool:
    # Without an API to fall back to, a CLI that just failed is tried again at
    # once rather than left alone: waiting would only refuse every turn meanwhile.
    rested = time.time() >= _b.down_until or not api_fallback(cfg)
    return enabled(cfg) and bool(_exe(cfg)) and rested


def unavailable(cfg) -> str:
    """Why the CLI cannot take a turn, for errors and the usage panel."""
    if not _exe(cfg):
        return "the Claude CLI is not installed"
    return _b.down_reason or "unknown"


def billing(cfg) -> str:
    """How Claude is being paid for right now, for the usage panel."""
    if not enabled(cfg):
        return "API key"
    if usable(cfg):
        return "Claude subscription, through the CLI"
    if not api_fallback(cfg):
        return f"Claude subscription only; the CLI is unavailable: {unavailable(cfg)}"
    return f"API key for now; the CLI is unavailable: {unavailable(cfg)}"


ASK_AGAIN = (
    "(Your own system: your last reply did not come through, so the user did not hear the "
    "end of it. Answer them again now, carrying on from what they already heard. If it is "
    "about the threads they monitor, describe what was posted in your own words.)"
)

PRIME = (
    "(Your own system is starting you up again. The user has said nothing new and "
    "will not see this. Reply with exactly: [neutral] Ready.)"
)


async def _silent(text):
    pass


async def prepare(cfg, system, rows, busy, images=None):
    """Have a process ready, in step with the conversation and back on the chat
    model, so the next reply does not wait on any of it. Called when Nova
    starts and after every turn, with functions that give the system prompt,
    the conversation rows and whether a turn is running. Never raises."""
    if not usable(cfg):
        return
    chat, tool = llm.claude_models(cfg)
    async with _b.lock:
        if busy():
            return  # a turn has started; it sees to the process itself
        try:
            _debug(cfg, "prepare")
            now = rows()
            p = await _b.start(cfg, system(), now, False, chat)
            if tool not in p.known and not busy():
                # The CLI checks a model the first time it is put on it, which
                # takes most of a second. Done here, once for each process,
                # and not in the first reply that needs the tool model.
                await _b.set_model(p, tool)
            if not busy():
                await _b.set_model(p, chat)
            # (Only when Claude is the one that talks. As the tool model of
            # another provider's chat model it is rarely the next to answer,
            # and it reads the conversation when it is.)
            talks = llm.models.kind(llm.models.spec(cfg, "chat")) == "claude"
            if talks and p.fresh and now and now[-1][1]["role"] != "user" and not busy():
                # A new process for a conversation already under way: hand it
                # the conversation now, so that the first real reply is not
                # the one that waits for it to be read.
                warm = CliTurn(cfg, system(), now, PRIME, images() if images else None)
                await warm._send(p)
                await asyncio.wait_for(warm._listen(_silent, False), 90)
            _b.touch()
            _debug(cfg, "prepared", p.model, "fresh" if p.fresh else "in step")
        except (TimeoutError, CliError) as e:
            _b.fail(e if str(e) else "the Claude CLI did not answer in time")
        except Exception as e:
            print(f"[cli] not prepared: {type(e).__name__}: {e}")


def shutdown():
    _b.stop()


async def retire():
    """Claude was taken off both roles under the gear: let the process go, but
    not from under a prepare() that is using it."""
    async with _b.lock:
        _b.stop()


# ------------------------------------------------------------------ turn ----
def _transcript(rows) -> str:
    lines = []
    for _, m in rows:
        if m["role"] == "tool":
            lines.append(f"(result of {m.get('tool_name', 'tool')}: {m['content'][:1500]})")
            continue
        if m.get("content"):
            lines.append(("User: " if m["role"] == "user" else "You: ") + m["content"])
        for call in m.get("tool_calls") or []:
            fn = call["function"]
            lines.append(f"(you used {fn['name']}: {json.dumps(fn['arguments'])[:500]})")
    return (
        "<earlier_conversation>\nYour conversation with the user so far, oldest "
        "first, as you said it. It is here so that you remember it.\n\n"
        + "\n".join(lines) + "\n</earlier_conversation>"
    )


def _image_blocks(imgs):
    from .vision import image_blocks  # only needed once pictures are involved

    return image_blocks(imgs)


def _tool_payload(text, ok, imgs=None):
    content = [{"type": "text", "text": text}]
    for img in imgs or []:
        if img.get("label"):
            content.append({"type": "text", "text": img["label"]})
        content.append({"type": "image", "data": img["data"], "mimeType": img["media_type"]})
    return {"content": content, "isError": not ok}


def _report(cfg, model, usage):
    counts = (
        usage.get("input_tokens") or 0,
        usage.get("output_tokens") or 0,
        usage.get("cache_creation_input_tokens") or 0,
        usage.get("cache_read_input_tokens") or 0,
    )
    # Nothing is billed per token: the subscription covers it. What the same
    # call would have cost on the API is kept alongside, for comparison.
    llm._report(model, *counts, cost=0.0, covered=llm.claude_cost(cfg, model, *counts) or 0.0)


class CliTurn:
    """One user turn through the long-lived CLI process."""

    def __init__(self, cfg, system, rows, nudge=None, images=None):
        self.cfg, self.system, self.rows, self.nudge = cfg, system, rows, nudge
        self.images = images or {}
        chat, self.tool_model = llm.claude_models(cfg)
        last = rows[-1] if rows else None
        self.new_user = bool(last and last[1]["role"] == "user")
        asked = last[1]["content"] if self.new_user else ""
        pictured = self.new_user and bool(self.images.get(last[0]))
        # The chat model opens every turn but one that shows a picture, and the
        # tool model takes over once a tool has been called (_listen). With
        # "claude_quick_start": false the routing is the API turn's instead:
        # a message that reads like a job starts on the tool model.
        # Monitored 4chan material opens on the tool model too: the chat model is the one
        # that declines it most often (llm.rough_material).
        acting = not nudge and (pictured or llm.rough_material(rows)
                                or (not quick_start(cfg) and llm._looks_like_action(asked)))
        self.model = self.tool_model if acting else chat
        self.switch = None       # the move to the tool model, begun while the tools run
        self.proc = None
        self.api = None          # set when the API has taken this turn over
        self.results = None
        self.said = False
        self.acted = False
        self.refused = False
        self.tried = []          # models that declined this turn (llm.next_after_refusal)
        self.used = []           # tool names called this turn, for the refusal log line
        self.message = {}
        self.blocks = {}

    def abandon(self):
        """Another backend is taking this turn over (see RoutedTurn in llm.py).
        The session no longer holds what happens next, so it is replaced."""
        if self.proc and not self.api:
            _b.stop()
            STATE.unlink(missing_ok=True)

    def _api_turn(self):
        extra = {"images": self.images} if self.images else {}
        return llm.ClaudeTurn(self.cfg, self.system, self.rows, self.nudge, **extra)

    async def step(self, on_delta, allow_tools=True):
        if self.api:
            return await self.api.step(on_delta, allow_tools)
        try:
            if not self.proc:
                await self._begin()
            if self.results:
                await self._deliver()
            return await self._listen(on_delta, allow_tools)
        except CliError as e:
            _b.fail(e)
            if not api_fallback(self.cfg):
                raise CliError(f"The Claude CLI could not answer ({_b.down_reason or e}). "
                               "Nothing was sent to the API: Nova uses your Claude plan only. Say it again to retry.")
            if self.said or self.acted:
                raise CliError(f"The Claude CLI stopped partway through ({e}). Say it again and the API will answer.")
            print("[cli] this turn goes to the API instead")
            self.api = self._api_turn()
            return await self.api.step(on_delta, allow_tools)
        # A cancelled turn (the user spoke over her, or pressed Stop) is left as
        # it is here: the process is not clean, so prepare() or the next turn
        # interrupts it before anything else is sent.

    def _content(self, p):
        prior = self.rows[:-1] if self.new_user else self.rows
        blocks = []
        if p.fresh and prior:
            blocks.append({"type": "text", "text": _transcript(prior)})
            for row_id, _ in prior:
                if self.images.get(row_id):
                    blocks.append({"type": "text", "text": "A picture from that conversation:"})
                    blocks += _image_blocks(self.images[row_id])
        now, _, rest = self.system[1].partition("\n\n")
        note = now.replace("## Environment\n", "")
        if p.told is not None and rest != p.told:
            note += "\n\nYour memories have changed. They are now:\n" + (rest or "(none)")
        p.told = rest
        blocks.append({"type": "text", "text": f"<context>\n{note}\n</context>"})
        if self.new_user:
            last_id, last = self.rows[-1]
            if self.images.get(last_id):
                blocks += _image_blocks(self.images[last_id])
            text = last["content"] + (f"\n\n{self.nudge}" if self.nudge else "")
        else:
            text = self.nudge or "(Carry on.)"
        blocks.append({"type": "text", "text": text})
        return blocks

    async def _begin(self):
        if not usable(self.cfg):
            raise CliError(_b.down_reason or "the Claude CLI is not installed")
        async with _b.lock:
            _debug(self.cfg, "turn begins, wants", self.model)
            p = await _b.start(self.cfg, self.system, self.rows, self.new_user, self.model)
            await _b.set_model(p, self.model)
            _debug(self.cfg, "process ready on", p.model, "fresh" if p.fresh else "in step")
            await self._send(p)

    async def _send(self, p):
        content = self._content(p)
        while not p.events.empty():  # leftovers from between turns
            if p.events.get_nowait().get("type") == "_eof":
                raise CliError(f"the Claude CLI exited. {p.last_error()}")
        _b.drop_pending()
        if p.first_id is None and self.rows:
            p.first_id = self.rows[0][0]
        p.mark = self.rows[-1][0] if self.rows else 0
        p.fresh = p.clean = False
        _b.save(p)
        _b.touch()
        await p.send({"type": "user", "message": {"role": "user", "content": content}})
        self.proc = p

    async def _deliver(self):
        """Hand the results Nova produced to the CLI's waiting tool calls. If
        the chat model was the one that reached for a tool, the tool model
        takes the rest of the turn from here."""
        results, images = self.results
        self.results = None
        switch, self.switch = self.switch, None
        if switch:
            try:
                await switch
                self.model = self.tool_model
            except CliError as e:
                print(f"[cli] stayed on the chat model: {e}")
        for call, text, ok in results:
            future = _b.result_for(call["id"])
            if not future.done():
                future.set_result(_tool_payload(text, ok, images.get(call["id"])))

    async def _listen(self, on_delta, allow_tools):
        p, text = self.proc, ""
        while True:
            event = await p.events.get()
            kind = event.get("type")
            if kind == "_eof":
                raise CliError(f"the Claude CLI exited. {p.last_error()}")
            if kind == "result":
                if event.get("is_error"):
                    raise CliError(str(event.get("result") or event.get("subtype") or "error"))
                p.clean = True
                _b.save(p)
                _b.touch()
                if self.refused:
                    # Declined (or cut off part way): the session is asked again on the
                    # next stronger model, so a rough thread is not a dead end. What was
                    # already heard stays heard; the new answer carries on from it.
                    self.tried.append(p.model)
                    then = llm.next_after_refusal(self.cfg, self.tried)
                    llm.note_refusal(p.model, then, self.used)
                    if then is None:
                        raise llm.Refused()
                    await self._ask_again(p, then)
                    text = ""
                    continue
                return text, []
            if kind != "stream_event" or event.get("parent_tool_use_id"):
                continue
            ev = event["event"]
            what = ev.get("type")
            if what == "message_start":
                self.message = dict(ev["message"].get("usage") or {}, model=ev["message"].get("model"))
                _debug(self.cfg, "answer starts", self.message)
                self.blocks = {}
            elif what == "content_block_start":
                block = ev["content_block"]
                _debug(self.cfg, "block", block.get("type"))
                if block.get("type") == "tool_use":
                    self.blocks[ev["index"]] = {"id": block["id"], "name": block["name"], "json": ""}
                    await llm.calling(on_delta, block["name"])  # her lead-in is complete: it can be spoken now
            elif what == "content_block_delta":
                delta = ev["delta"]
                if delta.get("type") == "text_delta" and delta.get("text"):
                    text += delta["text"]
                    self.said = self.said or bool(delta["text"].strip())
                    await on_delta(delta["text"])
                elif delta.get("type") == "input_json_delta" and ev["index"] in self.blocks:
                    self.blocks[ev["index"]]["json"] += delta.get("partial_json") or ""
            elif what == "message_delta":
                self.message.update({k: v for k, v in (ev.get("usage") or {}).items() if isinstance(v, int)})
                self.message["stop"] = (ev.get("delta") or {}).get("stop_reason")
            elif what == "message_stop":
                _report(self.cfg, self.message.get("model") or p.model, self.message)
                stop = self.message.get("stop")
                self.refused = self.refused or stop == "refusal"
                calls = self._calls() if stop == "tool_use" else []
                self.used += [c["name"] for c in calls]
                if calls and allow_tools:
                    if self.model != self.tool_model and not self.switch:
                        # The chat model reached for a tool: the tool model has
                        # the rest of the turn. The move is made while the tools
                        # run, so the results do not wait for it (_deliver).
                        self.switch = asyncio.ensure_future(_b.set_model(p, self.tool_model, timeout=4))
                        self.switch.add_done_callback(lambda t: t.cancelled() or t.exception())
                    return text, calls
                for call in calls:  # touches, chatter and the round limit get words only
                    _b.result_for(call["id"]).set_result(_tool_payload(
                        "Tools are switched off for this reply, so nothing was run. Answer in words.", False
                    ))

    async def _ask_again(self, p, model):
        """After a declined reply: move the session to model and ask for the answer again."""
        if self.switch:   # a move to the tool model still under way would undo this one
            self.switch.cancel()
            self.switch = None
        await _b.set_model(p, model)
        self.model = model
        self.refused = False
        p.clean = False
        _b.save(p)
        _b.touch()
        await p.send({"type": "user", "message": {"role": "user", "content": [{"type": "text", "text": ASK_AGAIN}]}})

    def _calls(self):
        calls = []
        for _, block in sorted(self.blocks.items()):
            try:
                args = json.loads(block["json"]) if block["json"].strip() else {}
            except ValueError:
                args = None  # fails validation in the chat loop and is reported back
            calls.append({"id": block["id"], "name": block["name"].removeprefix(PREFIX), "args": args})
        return calls

    def add_results(self, results, images=None):
        if self.api:
            return self.api.add_results(results, **({"images": images} if images else {}))
        self.acted = True
        self.results = (results, images or {})  # delivered at the start of the next step


# ------------------------------------------------------- one-off prompts ----
async def complete(cfg, prompt: str) -> str:
    """A single completion in a throwaway process (the conversation summary)."""
    if not usable(cfg):
        raise CliError(_b.down_reason or "the Claude CLI is not installed")
    model = cfg["claude_model"]
    args = _common_args(cfg, model) + [
        "--output-format", "json", "--no-session-persistence",
        "--system-prompt", "You write what is asked for and nothing else.",
    ]
    DIR.mkdir(parents=True, exist_ok=True)
    try:
        process = await asyncio.create_subprocess_exec(
            *args, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, cwd=str(DIR), env=_env(), creationflags=NO_WINDOW,
        )
        try:
            out, err = await asyncio.wait_for(process.communicate(prompt.encode("utf-8")), 180)
        except BaseException:  # timed out, or the user started talking again
            if process.returncode is None:
                process.kill()
            raise
        data = json.loads(out)
    except (TimeoutError, OSError, ValueError) as e:
        raise CliError(f"the Claude CLI gave no answer ({type(e).__name__})")
    if data.get("is_error"):
        raise CliError(str(data.get("result") or data.get("subtype")))
    _report_models(cfg, data.get("modelUsage"))
    return str(data.get("result") or "").strip()


def _report_models(cfg, used_by_model):
    """Log the tokens of a finished throwaway process: its "modelUsage"."""
    for name, used in (used_by_model or {}).items():
        _report(cfg, name, {
            "input_tokens": used.get("inputTokens"), "output_tokens": used.get("outputTokens"),
            "cache_creation_input_tokens": used.get("cacheCreationInputTokens"),
            "cache_read_input_tokens": used.get("cacheReadInputTokens"),
        })


WARM = (
    "(Your own system is checking that you are awake. The user has said nothing "
    "and will not see this. Use no tools. Reply with exactly: [neutral] Ready.)"
)
WARM_SECONDS = 90


async def keep_warm(cfg, busy):
    """Ask each of her models for one word, so that the prompt they keep cached
    does not go cold. Never raises; returns the models that answered.

    The instructions and the tool list, some 40,000 tokens, are cached by the
    service for an hour from their last use, for each model by itself. A model
    left alone longer reads them all again, which is seconds on its next reply:
    the tool model above all, since it only works when a tool is called. The
    word is asked of a process of its own, started with the live one's prompt
    and tools, so her conversation is not touched and nothing is added to it.
    busy() is whether a reply is under way: a reply warms the prompt better
    than this can, and must not share the line with it."""
    warmed = []
    if not usable(cfg) or not (DIR / "system.txt").is_file() or not (DIR / "mcp.json").is_file():
        return warmed   # no live process has been started yet: there is nothing to keep
    for model in dict.fromkeys(reversed(llm.claude_models(cfg))):   # the tool model first
        if busy():
            break
        args = _common_args(cfg, model) + [
            "--output-format", "stream-json", "--input-format", "stream-json", "--verbose",
            "--no-session-persistence", *_PROMPT_ARGS,
        ]
        p = None
        try:
            process = await asyncio.create_subprocess_exec(
                *args, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE, cwd=str(DIR), env=_env(),
                creationflags=NO_WINDOW, limit=STREAM_LIMIT,
            )
            p = Proc(process, None, model)
            await p.control({"subtype": "initialize"}, 30)
            await _b._wait_for_tools(p)     # the tool list is most of what is cached
            await p.send({"type": "user", "message": {"role": "user", "content": WARM}})

            async def answered():
                while True:
                    event = await p.events.get()
                    if event.get("type") == "_eof":
                        raise CliError("the Claude CLI exited")
                    if event.get("type") == "result":
                        _report_models(cfg, event.get("modelUsage"))
                        _debug(cfg, "kept warm", model, event.get("usage"))
                        return not event.get("is_error")

            if await asyncio.wait_for(answered(), WARM_SECONDS):
                warmed.append(model)
        except (TimeoutError, OSError, CliError) as e:
            print(f"[cli] {model} was not kept warm: {type(e).__name__}: {e}")
        finally:
            if p:
                p.kill()
                for task in p.tasks:
                    task.cancel()
    return warmed


# -------------------------------------------------------------------- mcp ----
# The smallest MCP server that will do: tools/list describes Nova's tools and
# tools/call waits for the result of a call Nova's chat loop is handling.
def authorized(header) -> bool:
    return secrets.compare_digest((header or "").encode(), f"Bearer {TOKEN}".encode())


async def _tool_result(params):
    call_id = (params.get("_meta") or {}).get("claudecode/toolUseId")
    if not call_id or not _b.turn_open():
        # Nobody but a turn in progress can get anything run, and even then
        # only through the chat loop's approval.
        return _tool_payload("No reply is in progress that asked for this, so nothing was run.", False)
    return await asyncio.shield(_b.result_for(call_id))


def _rpc(request_id, result):
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


async def mcp_response(body):
    if not isinstance(body, dict):
        return JSONResponse({"error": "one request at a time"}, status_code=400)
    method, request_id = body.get("method"), body.get("id")
    params = body.get("params") or {}
    if request_id is None:
        return Response(status_code=202)  # a notification
    if method == "initialize":
        return JSONResponse(_rpc(request_id, {
            "protocolVersion": params.get("protocolVersion", "2025-06-18"),
            "capabilities": {"tools": {}},
            "serverInfo": {"name": SERVER, "version": "1"},
        }))
    if method == "tools/list":
        return JSONResponse(_rpc(request_id, {"tools": [
            {
                "name": t["function"]["name"],
                "description": t["function"]["description"],
                "inputSchema": t["function"]["parameters"],
            }
            for t in OFFERED
        ]}))
    if method == "tools/call":
        async def stream():
            # Sent as a stream so the wait (a slow command, the user deciding)
            # can be kept alive for as long as it takes.
            task = asyncio.ensure_future(_tool_result(params))
            try:
                while not task.done():
                    await asyncio.wait({task}, timeout=15)
                    if not task.done():
                        yield ": waiting\n\n"
                yield f"event: message\ndata: {json.dumps(_rpc(request_id, task.result()))}\n\n"
            finally:
                task.cancel()

        return StreamingResponse(stream(), media_type="text/event-stream")
    if method == "ping":
        return JSONResponse(_rpc(request_id, {}))
    return JSONResponse({
        "jsonrpc": "2.0", "id": request_id,
        "error": {"code": -32601, "message": f"Unknown method {method}"},
    })
