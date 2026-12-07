"""!blackbird EMAIL|USERNAME: which websites have an account for an email
address (Blackbird's own checks) or a username (the WhatsMyName list, about
650 sites, a different source from Sherlock and maigret).

Blackbird runs in its own isolated Python (%LOCALAPPDATA%\\waifu\\blackbird-venv
and the checkout %LOCALAPPDATA%\\waifu\\blackbird, made by setup.ps1, or
config.json blackbird_python / blackbird_dir), never in Nova's: the runner
script app/lookups/blackbird_runner.py is started there and prints JSON. Its AI
features, which send results to Blackbird's server, are never used."""
import asyncio
import json
import os
import re
import subprocess
from pathlib import Path

from .common import HOME, LookupError_, clean, failure, lines_text, one_word
from .accounts import EMAIL

USAGE = "Use `!blackbird EMAIL` or `!blackbird USERNAME`, like `!blackbird someone@example.com`."
USERNAME = re.compile(r"[A-Za-z0-9._\-]{2,40}")
RUNNER = Path(__file__).with_name("blackbird_runner.py")
SETUP = ("Blackbird is not installed: run setup.ps1, or clone https://github.com/p1ngul1n0/blackbird to "
         r"%LOCALAPPDATA%\waifu\blackbird and install its requirements.txt into %LOCALAPPDATA%\waifu\blackbird-venv.")
SECONDS = 150
MAX_OUTPUT = 2_000_000
SHOWN = 60


def normalize(text):
    value = one_word(text, USAGE).removeprefix("mailto:").lstrip("@")
    if "@" in value:
        if len(value) > 254 or ".." in value or not EMAIL.fullmatch(value):
            raise LookupError_("That is not an email address. " + USAGE)
        return "email", value
    if not USERNAME.fullmatch(value):
        raise LookupError_("A username is 2 to 40 letters, digits, dots, dashes or underscores. " + USAGE)
    return "username", value


def paths(ctx):
    cfg = getattr(ctx, "cfg", None) or {}
    cfg = cfg if isinstance(cfg, dict) else {}
    folder = Path(cfg.get("blackbird_dir") or HOME / "blackbird").expanduser()
    python = Path(cfg.get("blackbird_python") or HOME / "blackbird-venv" / "Scripts" / "python.exe").expanduser()
    return python, folder


async def run_runner(python, folder, kind, value, seconds=SECONDS):
    """blackbird_runner.py's stdout (at most MAX_OUTPUT bytes), run with no
    shell. Raises TimeoutError, killing it, after seconds."""
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    proc = await asyncio.create_subprocess_exec(
        str(python), "-I", str(RUNNER), kind, value, env=env, cwd=str(folder),
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    async def read():
        out = await proc.stdout.read(MAX_OUTPUT + 1)
        if len(out) > MAX_OUTPUT:
            raise LookupError_("Blackbird sent far more output than expected; nothing was read.")
        await proc.wait()
        return out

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
        if not isinstance(data["found"], list) or not isinstance(data["checked"], int):
            raise TypeError
    except (ValueError, KeyError, TypeError):
        raise LookupError_("Blackbird did not give a readable answer; nothing to report. Try again later.") from None
    data["found"] = [r for r in data["found"] if isinstance(r, dict) and r.get("name")]
    return data


def render(kind, value, data):
    found = data["found"]
    lines = [f"Blackbird {kind} search for {value}: {data['checked']} sites checked, {len(found)} report an account."]
    if not found:
        lines.append("Account found: none")
    for row in found[:SHOWN]:
        details = "; ".join(f"{clean(m.get('name'), 30)}: {clean(m.get('value'), 120)}"
                            for m in row.get("metadata") or [] if isinstance(m, dict) and m.get("value"))[:300]
        # For an email the checked URL is a sign-up API, not a profile, so only the site is named.
        where = "" if kind == "email" else " " + clean(row.get("url"), 200)
        lines.append(f"- {clean(row.get('name'), 60)}{where}{' (' + details + ')' if details else ''}")
    if len(found) > SHOWN:
        lines.append(f"... and {len(found) - SHOWN} more.")
    if data.get("errors"):
        lines.append(f"{data['errors']} sites did not answer or errored (unknown).")
    lines.append("Results can be false positives, and a matching account does not prove who owns it.")
    lines.append("Source: Blackbird (github.com/p1ngul1n0/blackbird)" + (", WhatsMyName list" if kind == "username" else ""))
    return lines_text(lines)


async def report(text, ctx=None):
    try:
        kind, value = normalize(text)
        python, folder = paths(ctx)
        if not python.is_file() or not (folder / "src" / "config.py").is_file() or not RUNNER.is_file():
            return SETUP
        try:
            output = await run_runner(python, folder, kind, value)
        except TimeoutError:
            return f"The Blackbird search took longer than {SECONDS} seconds and was stopped. Try again later."
        except OSError:
            return SETUP
        return render(kind, value, parse(output))
    except Exception as e:
        return failure("The blackbird lookup", e)
