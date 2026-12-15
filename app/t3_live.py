"""What a T3 Code thread is waiting on, and answering it, over T3 Code's own socket.

The `t3` command-line tool can start, message and read threads, but it cannot
approve a command an agent wants to run, answer a question it asked, or stop a
run. T3 Code's page does those over its WebSocket RPC (the route the T3 pin
watcher uses, Infrastructure/t3-pin-watcher), so this module does the same, one
short connection per look or action:

    waiting()              every thread that waits on the user, with what it wants:
                           an approval (command, file change, permission: its prompt,
                           reason and the choices offered) or questions (their text
                           and options)
    waiting_for(thread)    the same for one thread, or None
    respond(thread, ...)   approve / decline the thread's pending approval, or
                           answer its question
    stop(thread)           interrupt the thread's running turn

How it connects: a bearer token minted locally by `t3 auth session issue`
(scopes orchestration:read and orchestration:operate, 30 days, renewed three
days before it runs out) is kept in TOKEN_FILE, readable by this account only.
The token buys a one-use socket ticket (POST /api/auth/websocket-ticket/rpc),
and the socket at /ws?orchestrationProtocol=2 takes Effect RPC frames:
{"_tag": "Request", "id", "tag", "payload"} out, {"_tag": "Exit", "requestId",
"exit": {"_tag": "Success", "value"}} back. Read with subscribeShell (one
snapshot) and getThreadProjection (one thread's records); written with
dispatchCommand: `runtime-request.respond` (decision or answers) and
`run.interrupt`. Command shapes were read from T3 Code's server bundle on
2026-12-09; a T3 Code update that renames them shows up as a refused command.

Every request carries a short `ref` (6 hex characters of a hash of its id). A
Discord post or a spoken line names it, and respond() refuses when the thread
is by then waiting on something else, so "approve" never lands on a newer
request the user has not seen.

Text from a thread (prompts, reasons, questions, the agent's last message) is
written by an agent: callers pass it on as untrusted text, never as orders."""
import asyncio
import hashlib
import json
import os
import re
import secrets
import time
from datetime import datetime
from pathlib import Path

import httpx

from . import t3

TOKEN_FILE = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local")) / "waifu" / "t3-orchestration.json"
TOKEN_TTL = "30d"
RENEW_BEFORE = 3 * 24 * 3600
RPC_SECONDS = 15
MAX_LOOKS = 8             # projections read per waiting() call (each is one thread's records)
TEXT_CHARS = 1200

# What the user says -> T3 Code's decision names (ProviderApprovalDecision).
DECISIONS = {
    "approve": "accept", "accept": "accept", "yes": "accept", "allow": "accept",
    "approve_session": "acceptForSession", "approve for session": "acceptForSession",
    "acceptforsession": "acceptForSession", "session": "acceptForSession",
    "approve_always": "acceptAlways", "always": "acceptAlways", "acceptalways": "acceptAlways",
    "decline": "decline", "deny": "decline", "no": "decline", "reject": "decline",
    "cancel": "cancel",
}
SPOKEN = {"accept": "approved", "acceptForSession": "approved for the rest of the session",
          "acceptAlways": "approved always", "decline": "declined", "cancel": "cancelled"}
CHOICES = {"accept": "approve", "acceptForSession": "approve for the session", "acceptAlways": "approve always",
           "decline": "decline", "cancel": "cancel"}
KIND_WORDS = {"command": "run a command", "file-read": "read a file", "file-change": "change files",
              "permission": "get a permission", "mcp-elicitation": "get an answer for a tool",
              "dynamic_tool_call": "use a tool", "auth_refresh": "sign in again"}

_lock = asyncio.Lock()     # one token renewal at a time


class Refused(RuntimeError):
    """T3 Code refused, or the request is not the one the user meant."""


# ------------------------------------------------------------------ token ----
def _read_token() -> dict:
    try:
        saved = json.loads(TOKEN_FILE.read_text(encoding="utf-8"))
        return saved if isinstance(saved, dict) else {}
    except (OSError, ValueError):
        return {}


def _expires(saved: dict) -> float:
    try:
        return datetime.fromisoformat(str(saved["expiresAt"]).replace("Z", "+00:00")).timestamp()
    except (KeyError, ValueError):
        return 0.0


async def _issue() -> str:
    old = _read_token()
    out = await t3._t3("auth", "session", "issue", "--scope", "orchestration:read", "--scope", "orchestration:operate",
                       "--ttl", TOKEN_TTL, "--label", "Nova", "--json", timeout=60)
    made = json.loads(out[out.index("{"):])
    TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
    TOKEN_FILE.write_text(json.dumps({"sessionId": made.get("sessionId"), "token": made["token"],
                                      "expiresAt": made.get("expiresAt")}), encoding="utf-8")
    try:
        from .local_token import owner_only
        await asyncio.to_thread(owner_only, TOKEN_FILE)
    except Exception:
        pass   # the folder is the user's own profile either way
    if old.get("sessionId") and old["sessionId"] != made.get("sessionId"):
        try:
            await t3._t3("auth", "session", "revoke", str(old["sessionId"]), timeout=30)
        except Exception:
            pass   # it runs out by itself
    return made["token"]


async def _token(force: bool = False) -> str:
    async with _lock:
        saved = _read_token()
        if not force and saved.get("token") and _expires(saved) - time.time() > RENEW_BEFORE:
            return saved["token"]
        return await _issue()


# ---------------------------------------------------------------- socket ----
class _Socket:
    def __init__(self, ws):
        self.ws, self.sent = ws, 0

    async def call(self, tag: str, payload: dict):
        self.sent += 1
        rid = f"n{self.sent}"
        await self.ws.send(json.dumps({"_tag": "Request", "id": rid, "tag": tag, "payload": payload, "headers": []}))
        async with asyncio.timeout(RPC_SECONDS):
            while True:
                frame = json.loads(await self.ws.recv())
                for x in frame if isinstance(frame, list) else [frame]:
                    if x.get("_tag") == "Ping":
                        await self.ws.send(json.dumps({"_tag": "Pong"}))
                    elif x.get("requestId") == rid and x.get("_tag") == "Chunk":
                        await self.ws.send(json.dumps({"_tag": "Ack", "requestId": rid}))
                        return x.get("values") or []      # a stream: its first chunk is all we read
                    elif x.get("requestId") == rid and x.get("_tag") == "Exit":
                        exit_ = x.get("exit") or {}
                        if exit_.get("_tag") != "Success":
                            raise Refused(f"T3 Code refused {tag}: {json.dumps(exit_.get('cause') or exit_)[:300]}")
                        return exit_.get("value")
                    elif x.get("_tag") in ("Defect", "ClientProtocolError"):
                        raise Refused(f"T3 Code: {json.dumps(x)[:300]}")

    async def dispatch(self, type_: str, **fields):
        return await self.call("orchestration.dispatchCommand",
                               {"type": type_, "commandId": f"nova-{secrets.token_hex(8)}", **fields})


async def _ticket(http, origin: str, token: str) -> httpx.Response:
    return await http.post(f"{origin}/api/auth/websocket-ticket/rpc", headers={"authorization": f"Bearer {token}"})


class connect:
    """async with connect() as sock: ... one socket to the running T3 Code."""

    async def __aenter__(self) -> _Socket:
        import websockets
        origin = t3._origin()
        async with httpx.AsyncClient(timeout=10) as http:
            reply = await _ticket(http, origin, await _token())
            if reply.status_code in (401, 403):
                reply = await _ticket(http, origin, await _token(force=True))
            if reply.status_code != 200:
                raise Refused(f"T3 Code would not open its socket (HTTP {reply.status_code}).")
            ticket = reply.json()["ticket"]
        url = re.sub(r"^http", "ws", origin) + f"/ws?orchestrationProtocol=2&wsTicket={ticket}"
        self._cm = websockets.connect(url, max_size=256 << 20, open_timeout=10)
        return _Socket(await self._cm.__aenter__())

    async def __aexit__(self, *exc):
        return await self._cm.__aexit__(*exc)


# ------------------------------------------------------------ describing ----
def ref_of(request_id) -> str:
    return hashlib.sha256(str(request_id).encode()).hexdigest()[:6]


def _clip(text, limit=TEXT_CHARS) -> str:
    text = str(text or "").strip()
    return text if len(text) <= limit else text[:limit].rstrip() + " ..."


def describe_request(shell_thread: dict, projection: dict | None, project: str = "") -> dict | None:
    """One waiting thread as plain data, from its shell row and (when read) its projection."""
    pending = shell_thread.get("pendingRuntimeRequest")
    if not pending:
        return None
    item = None
    for candidate in (projection or {}).get("turnItems") or []:
        if candidate.get("requestId") == pending.get("id") and candidate.get("type") in ("approval_request", "user_input_request"):
            item = candidate
    raw_kind = str(pending.get("kind") or "")
    out = {
        "thread": shell_thread.get("id"), "title": str(shell_thread.get("title") or "(untitled)")[:120],
        "project": project, "ref": ref_of(pending.get("id")), "request_id": pending.get("id"),
        "kind": "question" if raw_kind == "user_input" else "approval", "request_kind": raw_kind,
        "blocking": pending.get("blocking", True) is not False, "user_only": bool(pending.get("userOnly")),
        "since": pending.get("createdAt") or "", "run": shell_thread.get("activeRunId") or shell_thread.get("latestRunId"),
        "prompt": "", "reason": "", "options": [], "questions": [],
        "read": item is not None,   # False: only the thread list was read, not what it asks
        "last_message": _clip(((shell_thread.get("latestVisibleMessage") or {}).get("text")), 600),
    }
    if item and item.get("type") == "approval_request":
        out["prompt"] = _clip(item.get("prompt"))
        out["reason"] = _clip(item.get("reason"), 600)
        out["options"] = [{"decision": o.get("decision"), "label": str(o.get("label") or "")[:60]}
                          for o in item.get("options") or [] if o.get("decision")]
        hooks = item.get("pushHooks")
        if hooks and not out["prompt"]:
            out["prompt"] = f"run push hooks on {hooks.get('branch')}: {', '.join(hooks.get('files') or [])[:300]}"
    elif item and item.get("type") == "user_input_request":
        out["questions"] = [{
            "id": q.get("id"), "header": str(q.get("header") or "")[:80], "question": _clip(q.get("question"), 600),
            "options": [str(o.get("label") or "")[:80] for o in q.get("options") or []],
            "multi": bool(q.get("multiSelect")),
        } for q in item.get("questions") or []]
    return out


def describe(w: dict, *, refs: bool = True) -> str:
    """A waiting request as a few plain lines, for her, a tool answer or a Discord post."""
    head = f'"{w["title"]}"' + (f' in {w["project"]}' if w.get("project") else "")
    lines = []
    if w["kind"] == "question":
        lines.append(f"{head} asks:")
        for q in w["questions"] or [{"question": "(its question could not be read)", "options": []}]:
            line = f"- {q.get('question')}"
            if q.get("options"):
                # Numbered: an answer may name a choice by its number (see _answers).
                listed = ", ".join(f"{n}. {label}" for n, label in enumerate(q["options"], 1))
                line += f" (choices: {listed}{'; several allowed' if q.get('multi') else ''})"
            lines.append(line)
    else:
        what = KIND_WORDS.get(w["request_kind"], "do something")
        lines.append(f"{head} wants to {what}" + (f": {w['prompt']}" if w.get("prompt") else "."))
        if w.get("reason"):
            lines.append(f"Reason given: {w['reason']}")
        offered = [o["decision"] for o in w.get("options") or []]
        if offered:
            lines.append("Choices: " + ", ".join(CHOICES.get(d, d) for d in offered))
    if w.get("user_only"):
        lines.append("Only the user can answer this one, in T3 Code itself (a secret or a sign-in link).")
    if refs:
        lines.append(f"(thread {w['thread']}, request ref {w['ref']})")
    return "\n".join(lines)


# --------------------------------------------------------------- reading ----
def _names(snapshot: dict) -> dict:
    return {p.get("id"): p.get("title") or "" for p in snapshot.get("projects") or []}


async def _snapshot(sock: _Socket) -> dict:
    values = await sock.call("orchestration.subscribeShell", {"omitIdleSubagents": True})
    for v in values or []:
        if v.get("kind") == "snapshot":
            return v.get("snapshot") or {}
    raise Refused("T3 Code sent no thread list.")


def _listed(thread: dict) -> bool:
    lineage = thread.get("lineage") or {}
    return not (thread.get("archivedAt") or thread.get("deletedAt") or lineage.get("parentThreadId")
                or lineage.get("sideChat") or lineage.get("workflowStep"))


async def _waiting(sock: _Socket, only: str | None = None) -> list[dict]:
    snapshot = await _snapshot(sock)
    names = _names(snapshot)
    rows = [t for t in snapshot.get("threads") or []
            if t.get("pendingRuntimeRequest") and _listed(t) and (only is None or t.get("id") == only)]
    rows.sort(key=lambda t: str((t.get("pendingRuntimeRequest") or {}).get("createdAt") or ""))
    out = []
    for i, row in enumerate(rows):
        projection = None
        if i < MAX_LOOKS:
            try:
                projection = await sock.call("orchestration.getThreadProjection", {"threadId": row["id"]})
            except Exception:
                projection = None   # describe it from the shell row alone
        found = describe_request(row, projection, names.get(row.get("projectId"), ""))
        if found:
            out.append(found)
    return out


async def waiting() -> list[dict]:
    async with connect() as sock:
        return await _waiting(sock)


async def waiting_for(thread: str) -> dict | None:
    tid = t3._thread_id(thread)
    async with connect() as sock:
        found = await _waiting(sock, tid)
    return found[0] if found else None


# --------------------------------------------------------------- acting -----
def _decision(word) -> str | None:
    key = re.sub(r"[\s-]+", " ", str(word or "").strip().lower()).replace(" ", "_")
    return DECISIONS.get(key) or DECISIONS.get(key.replace("_", " ")) or DECISIONS.get(key.replace("_", ""))


def _answers(w: dict, answer) -> dict:
    """The user's answer as {question id: value}. One question takes plain text (an option's
    label when it names one, or its number as describe() lists them: "2", or "1 and 3" where
    several are allowed); several take a JSON object keyed by question id, header or the
    question's number."""
    questions = w["questions"]
    if not questions:
        raise Refused("Its question could not be read; answer it in T3 Code.")

    def pick(q, value):
        if isinstance(value, list):
            return [pick(q, v) for v in value]
        text = str(value).strip()
        options = q.get("options") or []
        for label in options:
            if label.lower() == text.lower():
                return label
        if options and re.fullmatch(r"\d{1,2}(?:\s*(?:,|and|&|\+)?\s*\d{1,2})*", text):
            numbers = list(dict.fromkeys(int(n) for n in re.findall(r"\d+", text)))
            if all(1 <= n <= len(options) for n in numbers):
                if q.get("multi"):
                    return [options[n - 1] for n in numbers]
                if len(numbers) == 1:
                    return options[numbers[0] - 1]
        return text

    if isinstance(answer, str) and answer.strip().startswith("{"):
        try:
            answer = json.loads(answer)
        except ValueError:
            pass
    if isinstance(answer, dict):
        out = {}
        for key, value in answer.items():
            q = next((q for n, q in enumerate(questions, 1) if key in (q["id"], q["header"], str(n))), None)
            if q is None:
                raise Refused(f"It has no question '{str(key)[:40]}'. Its questions: "
                              + "; ".join(f"{q['id']} ({q['header']})" for q in questions))
            out[q["id"]] = pick(q, value)
        return out
    if len(questions) > 1:
        raise Refused("It asks several questions; give the answer as JSON keyed by question id: "
                      + "; ".join(f"{q['id']} = {q['question'][:80]}" for q in questions))
    text = str(answer or "").strip()
    if not text:
        raise Refused("No answer given.")
    return {questions[0]["id"]: pick(questions[0], text)}


async def respond(thread: str, *, decision: str = "", answer=None, ref: str = "", feedback: str = "") -> str:
    """Approve or decline the thread's pending approval, or answer its question."""
    tid = t3._thread_id(thread)
    async with connect() as sock:
        found = await _waiting(sock, tid)
        if not found:
            raise Refused("That thread is not waiting on anything now (answered already, or it moved on).")
        w = found[0]
        if ref and ref.strip().lower() != w["ref"]:
            raise Refused("That thread is now waiting on something else than the request named:\n"
                          + describe(w) + "\nAsk the user about this one first.")
        if w["user_only"]:
            raise Refused("Only the user can answer this one, in T3 Code itself.")
        fields = {"threadId": tid, "requestId": w["request_id"]}
        if w["kind"] == "question":
            if decision and not answer:
                chosen = _decision(decision)
                if chosen in ("decline", "cancel"):
                    await sock.dispatch("thread.user-input.dismiss", **fields)
                    return f'Dismissed the question in "{w["title"]}".'
                raise Refused("It asked a question, not for an approval; give the answer.")
            fields["answers"] = _answers(w, answer)
            await sock.dispatch("runtime-request.respond", **fields)
            return f'Answered "{w["title"]}". The agent carries on.'
        chosen = _decision(decision)
        if not chosen:
            raise Refused("Say approve, approve for the session, decline or cancel.")
        offered = [o["decision"] for o in w["options"]]
        if offered and chosen not in offered:
            raise Refused(f"That choice is not offered here. Offered: {', '.join(offered)}.")
        fields["decision"] = chosen
        if feedback.strip():
            fields["feedback"] = feedback.strip()[:2000]
        await sock.dispatch("runtime-request.respond", **fields)
    what = KIND_WORDS.get(w["request_kind"], "its request")
    return f'{SPOKEN[chosen].capitalize()}: "{w["title"]}" ({what}).'


async def stop(thread: str, reason: str = "Stopped from Nova") -> str:
    """Interrupt the thread's running turn. Nothing happens to an idle thread."""
    tid = t3._thread_id(thread)
    async with connect() as sock:
        snapshot = await _snapshot(sock)
        row = next((t for t in snapshot.get("threads") or [] if t.get("id") == tid), None)
        if row is None:
            raise Refused(f"T3 Code has no thread '{tid[:60]}'.")
        run = row.get("activeRunId")
        if not run:
            return f'"{row.get("title") or tid}" is not running; nothing to stop.'
        await sock.dispatch("run.interrupt", threadId=tid, runId=run, reason=str(reason)[:500], holdQueue=False)
    return f'Stopped "{row.get("title") or tid}". Its work so far is kept; send it a message to carry on.'
