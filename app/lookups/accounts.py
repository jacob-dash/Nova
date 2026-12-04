"""!accounts EMAIL: which websites say an account is registered to an email
address, using holehe's sign-up and login-form checks.

holehe runs in its own isolated Python (%LOCALAPPDATA%\\waifu\\holehe-venv,
made by setup.ps1, or config.json holehe_python), never in Nova's: the runner
script app/lookups/holehe_runner.py is started there and prints JSON. Checks
that go through a site's password recovery are skipped by the runner, and the
partial recovery emails and phone numbers holehe can see are dropped before
they reach Nova."""
import asyncio
import json
import os
import re
import subprocess
from pathlib import Path

from .common import HOME, LookupError_, clean, failure, lines_text, one_word

USAGE = "Use `!accounts EMAIL` with one email address, like `!accounts someone@example.com`."
EMAIL = re.compile(r"[A-Za-z0-9._%+\-]{1,64}@(?:[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]{2,24}")
RUNNER = Path(__file__).with_name("holehe_runner.py")
DEFAULT_PYTHON = HOME / "holehe-venv" / "Scripts" / "python.exe"
SETUP = ("holehe is not installed: run setup.ps1, or "
         r'`python -m venv %LOCALAPPDATA%\waifu\holehe-venv` then '
         r'`%LOCALAPPDATA%\waifu\holehe-venv\Scripts\python.exe -m pip install holehe`.')
SECONDS = 120
MAX_OUTPUT = 2_000_000
SHOWN_ERRORS = 15


def normalize(text):
    email = one_word(text, USAGE).removeprefix("mailto:")
    if len(email) > 254 or ".." in email or not EMAIL.fullmatch(email):
        raise LookupError_("That is not an email address. " + USAGE)
    return email


def python_path(ctx):
    cfg = getattr(ctx, "cfg", None) or {}
    chosen = cfg.get("holehe_python") if isinstance(cfg, dict) else None
    return Path(chosen).expanduser() if chosen else DEFAULT_PYTHON


async def run_runner(python, email, seconds=SECONDS):
    """holehe_runner.py's stdout as bytes (at most MAX_OUTPUT), run by the
    isolated python with no shell. Raises TimeoutError, killing it, when it
    takes longer than seconds."""
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    proc = await asyncio.create_subprocess_exec(
        str(python), "-I", str(RUNNER), email, env=env, cwd=str(RUNNER.parent),
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    async def read():
        chunks, size = [], 0
        while size <= MAX_OUTPUT:
            chunk = await proc.stdout.read(65536)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
        if size > MAX_OUTPUT:
            raise LookupError_("holehe sent far more output than expected; nothing was read.")
        await proc.wait()
        return b"".join(chunks)

    try:
        return await asyncio.wait_for(read(), timeout=seconds)
    except BaseException:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()
        raise


def parse(output):
    try:
        data = json.loads(output.decode("utf-8", "replace"))
        results = data["results"]
        if not isinstance(results, list):
            raise TypeError
    except (ValueError, KeyError, TypeError):
        raise LookupError_("holehe did not give a readable answer; nothing to report. Try again later.") from None
    return [r for r in results if isinstance(r, dict)], [s for s in data.get("skipped") or [] if isinstance(s, str)]


def render(email, results, skipped):
    registered = sorted({clean(r.get("domain") or r.get("name"), 80) for r in results
                         if r.get("exists") is True and not r.get("rateLimit")} - {""})
    limited = sorted({clean(r.get("name"), 40) for r in results if r.get("rateLimit")} - {""})
    lines = [f"Accounts for {email}: {len(results)} sites checked, {len(registered)} say an account is registered."]
    lines.append("Account registered: " + (", ".join(registered) if registered else "none found"))
    if limited:
        shown = ", ".join(limited[:SHOWN_ERRORS]) + (f" and {len(limited) - SHOWN_ERRORS} more" if len(limited) > SHOWN_ERRORS else "")
        lines.append(f"Rate limited or errored ({len(limited)}, unknown): {shown}")
    if skipped:
        lines.append(f"Skipped {len(skipped)} checks that would use a site's password recovery.")
    lines.append("Results can be false positives, and a registered account does not prove who owns the address.")
    lines.append("Source: holehe (github.com/megadose/holehe)")
    return lines_text(lines)


async def report(text, ctx=None):
    try:
        email = normalize(text)
        python = python_path(ctx)
        if not python.is_file() or not RUNNER.is_file():
            return SETUP
        try:
            output = await run_runner(python, email)
        except (asyncio.TimeoutError, TimeoutError):
            return f"The holehe check took longer than {SECONDS} seconds and was stopped. Try again later."
        except OSError:
            return SETUP
        results, skipped = parse(output)
        return render(email, results, skipped)
    except Exception as e:
        return failure("The accounts lookup", e)
