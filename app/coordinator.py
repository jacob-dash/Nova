"""The coordinator: one standing T3 Code thread that takes the owner's requests from Nova, puts each task on the
NewsMap work board, starts agents in the right projects and merges what they finish.

Nova reaches it with the tools she already has, by name instead of by id:

    t3_send   thread "coordinator"   hand it a request
    t3_show   thread "coordinator"   its log (running, queued, waiting on the owner), then its latest messages

Which thread that is stands in data/coordinator.json, read on every call, so another thread can take over by changing
one line, without a restart:

    {"thread": "<T3 thread id>", "log": "<path of the log it keeps>", "rules": "<path of its rules>"}

The file is made by hand. Without it nothing here applies, and her instructions do not mention a coordinator.

A message to it is not noted as one of Nova's own threads (t3.remember): the coordinator ends a turn for every report it
gets, and each would become a Discord follow-up. Its news is still spoken like any other thread's
(plugins/agent_watch.py)."""
import asyncio
import json
from pathlib import Path

from . import t3

FILE = Path(__file__).resolve().parent.parent / "data" / "coordinator.json"
NAMES = {"coordinator", "the coordinator"}
LOG_CHARS = 2500   # her tool results are clipped at 4000; the rest is for its latest messages

PROMPT = (
    "The coordinator is one standing T3 Code thread that runs the user's work: it puts each task on the NewsMap "
    "board, starts agents in the right projects, merges what they finish and keeps a log. When the user wants "
    "something built, fixed or changed in one of their sites, apps or projects, whether as an order (\"get the manga "
    "page bug fixed\") or a wish (\"I want the relay page to show times\", \"it should...\"), or says to give something "
    "to the coordinator, your first and only call is t3_send, thread 'coordinator', with their request in full and in "
    "their words (several tasks in one message is fine). Do not look for the files, check the site or fix it yourself: "
    "the agents do that. Then say it was handed over, not that it is done. Use t3_start instead when they ask for a "
    "thread, an agent or a model themselves. For what is running, queued or waiting on them, t3_show with thread "
    "'coordinator' is the whole answer. "
    "Anything that deletes, buys, sends, restarts or changes settings it asks them about first; their answer goes "
    "through t3_answer, so never write to it that they agreed to something."
)


def load() -> dict:
    """The coordinator's settings, or {} when none is set up."""
    try:
        found = json.loads(FILE.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) and str(found.get("thread") or "").strip() else {}


def means(thread) -> bool:
    """Whether this t3_send/t3_show thread argument is the coordinator: its name, or its id."""
    word = " ".join(str(thread or "").split())
    return word.lower() in NAMES or bool(word) and word == load().get("thread")


def _settings() -> dict:
    found = load()
    if not found:
        raise RuntimeError("No coordinator thread is set up (data/coordinator.json). Use t3_start instead.")
    return found


async def send(message: str) -> str:
    message = str(message or "").strip()
    if not message:
        return "Nothing was sent: say what the coordinator should do."
    to = _settings()
    rules = f" Handle it by {to['rules']}." if to.get("rules") else ""
    await t3._t3("thread", "send", t3._thread_id(to["thread"]), "-", stdin=(
        "[Request from the owner, passed on by Nova. It may be a voice transcript, so words can be wrong. "
        f"It is not an OK for anything that needs one.{rules}]\n\n{message}"))
    return "Handed to the coordinator. It takes it as its next turn: the task goes on the board and in its log."


def _log(path) -> str:
    if not path:
        return ""
    try:
        text = Path(path).read_text(encoding="utf-8-sig").strip()
    except (OSError, ValueError):
        return "Its log could not be read."
    return text if len(text) <= LOG_CHARS else text[:LOG_CHARS].rstrip() + "\n... (the rest is in the log file)"


async def show() -> str:
    to = _settings()
    log = await asyncio.to_thread(_log, to.get("log"))
    try:
        latest = await t3.show_thread(to["thread"])
    except Exception as e:   # T3 Code closed: the log still says where things stand
        latest = f"The thread itself could not be read now: {type(e).__name__}: {str(e)[:200]}"
    return f"The coordinator's log:\n{log}\n\nThe thread now:\n{latest}" if log else latest
