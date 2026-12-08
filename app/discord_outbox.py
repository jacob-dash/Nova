"""Messages Nova leaves for the Discord bridge to post in the owner's DM.

Nova itself never talks to Discord. Anything she wants to tell the owner by
text while they are away from the desk (a service went down, a coding agent
she started has finished) is written here as one small JSON file:

    data/discord/outbox/msg-<number>.json     {"text": "...", "kind": "...", "at": <unix time>}

The bridge (discord/src/bridge.rs, or discord/bridge.mjs where the Rust one is
not built) looks every few seconds, posts each file in number order and then
deletes it. A file that cannot be posted yet (the bridge is not signed in, or
not running at all) simply waits, so nothing is lost while the PC is up.

The text is plain Discord markdown, already worded for a phone. Keep it short:
the bridge splits anything over Discord's 2000 characters into several posts."""
import itertools
import json
import os
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAX_CHARS = 3800          # two Discord posts at most
MAX_WAITING = 200         # the bridge has been away a long time: drop the oldest
_seq = itertools.count()
_lock = threading.Lock()


def folder(data_dir=None) -> Path:
    return Path(data_dir or ROOT / "data") / "discord" / "outbox"


def post(text: str, kind: str = "note", data_dir=None) -> Path | None:
    """Queue one message for the owner's Discord DM. Returns the file, or None
    when there was nothing to say or the folder could not be written."""
    text = str(text or "").strip()
    if not text:
        return None
    if len(text) > MAX_CHARS:
        text = text[:MAX_CHARS - 20].rstrip() + "\n... (cut short)"
    box = folder(data_dir)
    with _lock:
        try:
            box.mkdir(parents=True, exist_ok=True)
            # Milliseconds then a counter: unique and in order even within one millisecond.
            number = f"{int(time.time() * 1000)}{next(_seq) % 1000:03d}"
            scratch = box / f"msg-{number}.tmp"
            scratch.write_text(json.dumps({"text": text, "kind": kind, "at": time.time()}), encoding="utf-8")
            final = box / f"msg-{number}.json"
            os.replace(scratch, final)
            _trim(box)
            return final
        except OSError as e:
            print(f"[discord outbox] could not queue a message: {e}")
            return None


def waiting(data_dir=None) -> list[dict]:
    """The messages not posted yet, oldest first (for tests and the status tool)."""
    out = []
    for file in sorted(folder(data_dir).glob("msg-*.json"), key=lambda f: int(f.stem[4:] or 0)):
        try:
            out.append(json.loads(file.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return out


def _trim(box: Path):
    files = sorted(box.glob("msg-*.json"), key=lambda f: int(f.stem[4:] or 0))
    for old in files[:max(0, len(files) - MAX_WAITING)]:
        try:
            old.unlink()
        except OSError:
            pass


def when(stamp: float) -> str:
    """A moment as Discord shows it, in the reader's own time zone."""
    return f"<t:{int(stamp)}:t>"
