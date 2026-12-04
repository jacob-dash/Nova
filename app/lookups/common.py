"""What every lookup in app/lookups shares: plain-text cleaning, API keys,
bounded JSON reads from the public internet, and one-line failure messages.

A lookup module exposes `async def report(text, cfg) -> str`. The answer is
always plain text (no emoji, no markdown tables), never raises, and is cut to
LIMIT characters so the Discord bridge can post it as one or a few messages.
Everything a service sends back was written by strangers: it is shown, never
followed."""
import asyncio
import json
import os
import re
import unicodedata
from pathlib import Path

import httpx

from .. import web

LIMIT = 1900          # one Discord message holds 2000 characters
LONG_LIMIT = 7600     # for reports the bridge splits into a few messages
FIELD = 160           # of any one value a service sends
SECONDS = 25          # for one service call, redirects included
MAX_BYTES = 2_000_000
AGENT = "NovaLookup/1.0 (one lookup when its user asks; https://github.com/jacob-dash/Nova)"
HOME = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "waifu"


class LookupError_(Exception):
    """A plain sentence to answer with: the input was wrong or a service said no."""


def clean(value, field=FIELD):
    """One value from a service as a short piece of plain text: no control
    characters, no emoji or other pictographs, one line, at most field long."""
    if value is None or isinstance(value, (dict, list)):
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    text = "".join(" " if ch.isspace() else ch for ch in str(value)
                   if ch.isspace() or not (unicodedata.category(ch)[0] == "C"
                                           or unicodedata.category(ch) in ("So", "Sk", "Cs")
                                           or "︀" <= ch <= "️"))
    text = " ".join(text.split())
    return text if len(text) <= field else text[:field - 3].rstrip() + "..."


def lines_text(lines, limit=LIMIT):
    """Lines joined, empty ones dropped, cut at a line break under limit."""
    text = "\n".join(str(line) for line in lines if line is not None and str(line) != "")
    if len(text) <= limit:
        return text
    cut = text.rfind("\n", 0, limit - 20)
    return text[:cut if cut > 0 else limit - 20].rstrip() + "\n(cut short)"


def rows(pairs, unknown=None):
    """'Label: value' lines; pairs with no value are left out, or shown as
    unknown when that is given."""
    out = []
    for label, value in pairs:
        value = clean(value) if not isinstance(value, str) else clean(value, 400)
        if value:
            out.append(f"{label}: {value}")
        elif unknown is not None:
            out.append(f"{label}: {unknown}")
    return out


def key(cfg, name):
    """An optional API key: NAME_API_KEY in the environment, name_api_key in
    config.json, the file named by name_key_file, or %LOCALAPPDATA%\\waifu\\name.key.
    '' when none is set. Never logged or shown."""
    cfg = cfg or {}
    value = os.environ.get(name.upper() + "_API_KEY") or cfg.get(name + "_api_key")
    files = [cfg.get(name + "_key_file"), HOME / f"{name}.key"]
    for file in files:
        if value or not file:
            continue
        try:
            value = Path(file).expanduser().read_text(encoding="utf-8-sig").strip()
        except OSError:
            pass
    return str(value or "").strip()


def failure(what, error):
    """One line for a lookup that went wrong, without a traceback."""
    if isinstance(error, LookupError_):
        return str(error)
    if isinstance(error, TimeoutError):
        return f"{what} timed out. Try again in a moment."
    why = clean(error, 200).rstrip(".") or type(error).__name__
    return f"{what} failed: {why}. Try again in a moment."


async def get_json(url, headers=None, params=None, method="GET", data=None, json_body=None,
                   seconds=SECONDS, missing=None, text=False):
    """A JSON answer (or text when text=True) from one fixed service endpoint.
    Only public addresses are reached (app/web.py), redirects are not followed,
    and at most MAX_BYTES are read. 404 gives missing; other errors raise
    LookupError_ with a plain sentence."""
    async with asyncio.timeout(seconds):
        await web._check_public(url)
        async with web.public_client(timeout=httpx.Timeout(15, connect=8), follow_redirects=False) as client:
            async with client.stream(method, url, params=params, data=data, json=json_body,
                                     headers={"User-Agent": AGENT, "Accept": "application/json",
                                              **(headers or {})}) as r:
                if r.status_code == 404:
                    return missing
                if r.status_code == 429:
                    raise LookupError_("The service is rate limiting lookups right now; try again later.")
                if r.status_code in (401, 403):
                    raise LookupError_("The service refused access (a missing or wrong API key, or a blocked request).")
                if r.status_code >= 300:
                    raise LookupError_(f"The service answered HTTP {r.status_code}.")
                body = await web.read_limited(r, MAX_BYTES, strict=True)
    decoded = body.decode(r.charset_encoding or "utf-8", "replace")
    if text:
        return decoded
    try:
        return json.loads(decoded)
    except ValueError:
        raise LookupError_("The service sent something that is not JSON.") from None


def one_word(text, usage):
    """The single word written, or LookupError_ with the usage line."""
    words = str(text or "").split()
    if len(words) != 1:
        raise LookupError_(usage)
    return re.sub(r"^<([^<>]+)>$", r"\1", words[0])
