"""Polls: ask the owner for a decision on Discord, answered by a reaction.

A coding agent in T3 Code (or Nova) that needs a decision while the owner is
away from the desk leaves a request here as one small JSON file:

    data/discord/polls/poll-<number>.json

The Discord bridge (discord/src/polls.rs) posts it in the owner's DM with one
number reaction per option. The owner's first reaction is the choice; with no
reaction in time, the default option is. Either way the bridge sends the
choice to the T3 Code thread named in the request, as a message that repeats
the question, so nobody has to ask twice. See docs/discord-polls.md.

From a T3 Code thread (the thread is taken from T3CODE_THREAD_ID):

    python -m app.discord_polls --question "Roll back or retry?" \
        --option "Roll back" --option "Retry once" --default 1 --minutes 30

Then end the turn: the answer arrives as the thread's next message.

What a T3 Code thread waits on in T3 Code itself (an approval card, a question
card) gets its polls from app/t3_polls.py: those carry the request's `ref`,
have no default and no time limit, may let several options be chosen (`multi`),
and their choice comes back to Nova as data/discord/polls/answers/answer-<n>.json
instead of going to the thread as a message. withdraw() takes one back.

Only the standard library is used, so this can be run from anywhere."""
import argparse
import itertools
import json
import os
import re
import secrets
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MOST_OPTIONS = 9           # the keycap numbers 1 to 9
MOST_MINUTES = 1440
_THREAD_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_:.-]{0,127}")   # as app/t3.py and the bridge test it
_REF = re.compile(r"[A-Za-z0-9]{1,12}")
_seq = itertools.count()
_lock = threading.Lock()


def folder(data_dir=None) -> Path:
    return Path(data_dir or ROOT / "data") / "discord" / "polls"


def ask(question: str, options, default: int = 1, thread: str = "", context: str = "",
        minutes: int | None = None, data_dir=None, ref: str = "", key: str = "", multi: bool = False) -> dict:
    """Queue one poll for the owner's Discord DM. `default` counts from 1 and is
    what an unanswered poll comes to; `thread` is the T3 Code thread that gets
    the choice ("" for none: it is then only logged); `minutes` is how long the
    poll waits (the bridge's own setting when None). Returns {"id", "file"}.
    Raises ValueError for a poll the bridge would refuse.

    With `ref` (the ref of a request a T3 Code thread waits on) the choice is
    left for Nova in answers/ and never sent to the thread; `key` comes back
    with it, and `default` may be 0: no default, no time limit. `multi` lets
    several options be chosen (numbers, then the check mark)."""
    question = str(question or "").strip()
    options = [str(o or "").strip() for o in (options or [])]
    thread, ref = str(thread or "").strip(), str(ref or "").strip()
    if ref and not _REF.fullmatch(ref):
        raise ValueError(f"'{ref[:40]}' is not a request ref.")
    if not question:
        raise ValueError("A poll needs a question.")
    if not 2 <= len(options) <= MOST_OPTIONS or not all(options):
        raise ValueError(f"A poll takes 2 to {MOST_OPTIONS} options, none of them empty.")
    if isinstance(default, bool) or not isinstance(default, int) or not (0 if ref else 1) <= default <= len(options):
        raise ValueError("The default must be the number of one of the options, counted from 1.")
    if thread and not _THREAD_ID.fullmatch(thread):
        raise ValueError(f"'{thread[:40]}' is not a T3 Code thread id.")
    poll = {"id": secrets.token_hex(3), "question": question[:1000], "context": str(context or "").strip()[:4000],
            "options": [o[:200] for o in options], "default": default, "thread": thread, "at": time.time()}
    if minutes is not None:
        poll["minutes"] = max(1, min(MOST_MINUTES, int(minutes)))
    if ref:
        poll.update(ref=ref, key=str(key or "")[:200])
    if multi:
        poll["multi"] = True
    box = folder(data_dir)
    with _lock:
        box.mkdir(parents=True, exist_ok=True)
        # Milliseconds then a counter: unique and in order even within one millisecond.
        number = f"{int(time.time() * 1000)}{next(_seq) % 1000:03d}"
        scratch = box / f"poll-{number}.tmp"
        scratch.write_text(json.dumps(poll), encoding="utf-8")
        final = box / f"poll-{number}.json"
        os.replace(scratch, final)
    return {"id": poll["id"], "file": final}


def withdraw(file) -> bool:
    """Take a queued or posted poll back: the bridge deletes its post and clears it away.
    True when the poll was still there."""
    file = Path(file)
    try:
        if not file.exists():
            return False
        file.with_suffix(".withdrawn").touch()
        return True
    except OSError:
        return False


def answers(data_dir=None) -> list[tuple[Path, dict]]:
    """The choices the bridge left for Nova (polls queued with a ref), oldest first."""
    out = []
    for file in sorted((folder(data_dir) / "answers").glob("answer-*.json"), key=lambda f: (len(f.stem), f.stem)):
        try:
            found = json.loads(file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(found, dict):
            out.append((file, found))
    return out


def log(data_dir=None, last: int = 20) -> list[dict]:
    """The newest lines of the bridge's log of polls and choices."""
    try:
        lines = (folder(data_dir) / "log.jsonl").read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines[-last:]:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.discord_polls", description="Ask the owner for a decision on Discord.")
    parser.add_argument("--question", required=True)
    parser.add_argument("--option", action="append", default=[], help="give it once per option, 2 to 9 times")
    parser.add_argument("--default", type=int, required=True, help="the option an unanswered poll comes to, counted from 1")
    parser.add_argument("--context", default="", help="what the owner needs to know to decide")
    parser.add_argument("--thread", default=os.environ.get("T3CODE_THREAD_ID", ""), help="the T3 Code thread to answer (default: this one)")
    parser.add_argument("--minutes", type=int, default=None, help="how long the poll waits before the default applies")
    args = parser.parse_args(argv)
    try:
        made = ask(args.question, args.option, args.default, args.thread, args.context, args.minutes)
    except (ValueError, OSError) as e:
        print(f"No poll was queued: {e}", file=sys.stderr)
        return 1
    where = f"thread {args.thread}" if args.thread else "the polls log only (no thread was named)"
    print(f"Poll {made['id']} is queued for the owner's Discord DM. The choice goes to {where} as a message; do not wait in a loop for it.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
