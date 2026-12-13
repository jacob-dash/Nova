"""Hytale bots that lost their session: telling the owner, and their answer back to Orbi.

Orbi (the panel that runs the Hytale bots) watches every account its bots play as and writes
what it sees to `<orbi data>/signin/status.json` (no tokens in it):

    {"at": <unix s>, "accounts": [{"key", "username", "state": "ok" | "refused" | "signed_out",
      "since", "instances": [<bot names>], "game_here", "login", "last": {"at", "text"}}]}

- refused: something else signed the account in (a game on another PC, a script), so the bots'
  session was taken away. A new session from the saved sign-in fixes it ("renew"), but that ends
  the account's session anywhere else, so it is only done when the owner says so.
- signed_out: the saved sign-in itself was refused; the account has to be signed in again on
  Hytale's page ("signin" gives the link, "finish" takes the address its last page landed on).

`changes()` decides which DMs to send for a new look; `request()` drops a request for Orbi in
`signin/requests/` and waits for its answer in `signin/replies/`."""
import asyncio
import json
import os
import secrets
import time
from contextlib import suppress
from pathlib import Path

STALE_SECONDS = 180      # Orbi writes at least every minute; older means it is not running
REPLY_SECONDS = 40       # a renewal mints over HTTP; Orbi looks every 5 s
NOTES_FILE = "hytale-signin.json"


def read_status(folder: Path, now: float | None = None) -> dict | None:
    """Orbi's newest status, or None when it is missing, unreadable or stale."""
    try:
        status = json.loads((folder / "status.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(status, dict) or not isinstance(status.get("accounts"), list):
        return None
    if (now or time.time()) - float(status.get("at") or 0) > STALE_SECONDS:
        return None
    return status


def _bots(account: dict) -> str:
    names = [str(n) for n in account.get("instances") or []][:6]
    return ", ".join(names) or "none"


def problem_text(account: dict) -> str:
    name = str(account.get("username") or "?")
    if account.get("state") == "signed_out":
        return (f"**Hytale sign-in needed**\nAccount: {name} (bots: {_bots(account)})\n"
                f"The saved sign-in was refused, so the bots cannot get a session.\n"
                f"Reply \"sign in {name}\" and I will send you the sign-in link.")
    here = ("\nHytale is open on this PC as this account: closing it may be enough." if account.get("game_here") else "")
    return (f"**Hytale session refused**\nAccount: {name} (bots: {_bots(account)})\n"
            f"Something else signed this account in (a game on another PC, or a script), so the bots are out.{here}\n"
            f"Reply \"renew {name}\" and I will give them a new session. That ends the account's session anywhere else.")


def fixed_text(account: dict) -> str:
    last = (account.get("last") or {}).get("text")
    return f"**Hytale sign-in fixed**: {account.get('username') or '?'} is good again" + (f" ({last})." if last else ".")


def changes(status: dict, notes: dict) -> tuple[list[str], dict]:
    """The DMs a look at Orbi's status calls for, and the notes to keep: one DM when an account
    goes wrong (again when it goes wrong another way), one when it is good again."""
    told = dict(notes.get("told") or {})
    out = []
    seen = set()
    for account in status.get("accounts") or []:
        if not isinstance(account, dict) or not account.get("key"):
            continue
        key = str(account["key"])
        seen.add(key)
        state = account.get("state")
        if state in ("refused", "signed_out"):
            mark = f"{state}@{account.get('since')}"
            if told.get(key, {}).get("mark") != mark:
                # A sign-in is already under way: the owner asked for it and has the link.
                if not account.get("login"):
                    out.append(problem_text(account))
                told[key] = {"mark": mark, "state": state, "username": account.get("username")}
        elif state == "ok" and key in told:
            out.append(fixed_text(account))
            told.pop(key)
    # An account no bot plays as any more is no longer news.
    for key in [k for k in told if k not in seen]:
        told.pop(key)
    return out, {"told": told}


def load_notes(data_dir: Path) -> dict:
    with suppress(OSError, ValueError):
        notes = json.loads((Path(data_dir) / NOTES_FILE).read_text(encoding="utf-8"))
        if isinstance(notes, dict):
            return notes
    return {}


def save_notes(data_dir: Path, notes: dict) -> None:
    path = Path(data_dir) / NOTES_FILE
    with suppress(OSError):
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(notes), encoding="utf-8")
        os.replace(tmp, path)


async def request(folder: Path, op: str, username: str = "", url: str = "", wait: float = REPLY_SECONDS) -> dict:
    """Asks Orbi for `op` and returns its answer ({"ok", "text", "login"}). Raises TimeoutError
    when Orbi does not answer (it is not running)."""
    rid = f"{int(time.time() * 1000)}-{secrets.token_hex(4)}"
    requests = folder / "requests"
    requests.mkdir(parents=True, exist_ok=True)
    body = {"id": rid, "op": op, "username": username}
    if url:
        body["url"] = url
    tmp = requests / f"{rid}.tmp"
    tmp.write_text(json.dumps(body), encoding="utf-8")
    os.replace(tmp, requests / f"{rid}.json")
    reply = folder / "replies" / f"{rid}.json"
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline:
        await asyncio.sleep(0.5)
        with suppress(OSError, ValueError):
            answer = json.loads(reply.read_text(encoding="utf-8"))
            with suppress(OSError):
                reply.unlink()
            return answer
    with suppress(OSError):
        (requests / f"{rid}.json").unlink()
    raise TimeoutError("Orbi did not answer")


def describe(status: dict | None) -> str:
    """The status for the model: one line per account."""
    if status is None:
        return "Orbi is not running (or has not written its sign-in status), so I cannot see the Hytale accounts."
    lines = []
    for a in status.get("accounts") or []:
        state = {"ok": "fine", "refused": "session refused (needs renew)",
                 "signed_out": "signed out (needs sign in)"}.get(a.get("state"), str(a.get("state")))
        line = f"{a.get('username')}: {state}; bots: {_bots(a)}"
        if a.get("login"):
            line += f"; a sign-in is waiting: {a['login'].get('url')}"
        if (a.get("last") or {}).get("text"):
            line += f"; last: {a['last']['text']}"
        lines.append(line)
    return "\n".join(lines) or "No Orbi bot plays as a Hytale account."
