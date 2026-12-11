"""AnimeViewer: the user's AnimDL as a website for their phone.

AnimeViewer (Desktop/AnimeViewer/server.py) is a small web server that uses the
local AnimDL installation as a library: search, episodes, and playback in
AnimDL's browser player, with the video passed on through this PC. This plugin
starts and stops it and puts it on https://anime.<domain> through the Cloudflare
Tunnel, with the same publish_subdomain and remove_subdomain tools the user can
ask for by hand (plugins/cloudflare_sites.py).

Sign-in is the sphere-auth gateway's (auth.spherein.space): the site trusts only
its v2 assertion, for the owner accounts in %LOCALAPPDATA%\\AnimeViewer\\access.json.

Once started it stays started: a note in the data folder (data/anime-site.on) says
so, and NewsMap (server/animesite.js) brings the server back within seconds whenever
it is down, started detached so it outlives Nova and NewsMap. NewsMap is its only
keeper since 2026-12-08; this plugin had a second keep-alive loop of its own.

config.json, all optional: "anime_dir" (default ~/Desktop/AnimeViewer),
"animdl_dir" (default ~/animdl), "anime_port" (8796), "anime_subdomain" ("anime").
"""
import asyncio
import json
import os
import subprocess
from pathlib import Path

import httpx

from app import toolkit

ACTIONS = ("start", "stop", "status", "signin_link")   # signin_link now only says how to sign in


def _settings(ctx):
    cfg = ctx.cfg or {}
    home = Path.home()
    try:
        port = int(cfg.get("anime_port") or 8796)
    except (TypeError, ValueError):
        port = 8796
    label = str(cfg.get("anime_subdomain") or "anime").strip().lower()
    domain = str(os.environ.get("CLOUDFLARE_DOMAIN") or cfg.get("cloudflare_domain") or "").strip().lower().strip(".")
    return {
        "dir": Path(os.path.expandvars(str(cfg.get("anime_dir") or home / "Desktop" / "Infrastructure" / "AnimeViewer"))),
        "animdl": Path(os.path.expandvars(str(cfg.get("animdl_dir") or home / "animdl"))),
        "port": port, "label": label, "domain": domain,
        "hostname": f"{label}.{domain}" if domain else "",
        "flag": Path(ctx.data_dir) / "anime-site.on",
    }


async def _healthy(port):
    try:
        async with httpx.AsyncClient(timeout=4, trust_env=False) as http:
            r = await http.get(f"http://127.0.0.1:{port}/healthz")
            return r.status_code == 200 and _health_body(r.text)
    except httpx.HTTPError:
        return False


def _health_body(text):
    """The shared {"ok": true} JSON body (docs/conventions.md), or the plain `ok` older copies answer with."""
    t = (text or "").strip()
    if t == "ok":
        return True
    try:
        body = json.loads(t)
    except ValueError:
        return False
    return isinstance(body, dict) and body.get("ok") is True


def _spawn(s):
    """Start the server with AnimDL's own Python, with no window, on its own."""
    python = s["animdl"] / ".venv" / "Scripts" / "pythonw.exe"
    script = s["dir"] / "server.py"
    for needed, what in ((python, "AnimDL's Python"), (script, "AnimeViewer")):
        if not needed.is_file():
            raise FileNotFoundError(f"{what} was not found at {needed}")
    env = {**os.environ, "ANIMDL_DIR": str(s["animdl"])}
    flags = (getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
             | getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0))
    args = [str(python), str(script), "--port", str(s["port"]), "--hostname", s["hostname"] or "localhost"]
    kw = dict(cwd=str(s["dir"]), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
              stderr=subprocess.DEVNULL, close_fds=True)
    try:
        subprocess.Popen(args, creationflags=flags, **kw)
    except OSError:   # a job that does not allow breaking away
        subprocess.Popen(args, creationflags=flags & ~getattr(subprocess, "CREATE_BREAKAWAY_FROM_JOB", 0), **kw)


async def _ensure_running(s):
    if await _healthy(s["port"]):
        return True
    await asyncio.to_thread(_spawn, s)
    for _ in range(40):
        await asyncio.sleep(0.5)
        if await _healthy(s["port"]):
            return True
    return False


async def _kill(ctx, s):
    # Only the AnimeViewer server on this port: matched on its command line.
    script = (
        "$found = @(Get-CimInstance Win32_Process -Filter \"Name='pythonw.exe' OR Name='python.exe'\" | "
        "Where-Object { $_.CommandLine -match 'server\\.py' -and $_.CommandLine -match '--port " + str(s["port"]) + "\\b' "
        "-and $_.CommandLine -match 'AnimeViewer' }); "
        "foreach ($p in $found) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }; $found.Count"
    )
    out = (await ctx.powershell(script, 30)).strip()
    return out.splitlines()[-1].strip() if out else "0"


async def _cloudflare(name, args, ctx):
    entry = toolkit.registry.get(name)
    if not entry:
        return f"(the {name} tool is switched off, so Cloudflare was not changed)"
    return await entry.handler(args, ctx)


def _risk(args, ctx):
    action = str(args.get("action") or "").strip().lower()
    if action == "start":
        return "this puts the anime site on the internet (behind its own sign-in)"
    return None


@toolkit.tool(
    "anime_site",
    "The user's AnimeViewer: their AnimDL as a website, for watching anime on their phone. Start it (starts the "
    "server on this PC and publishes it on https://anime.<their domain> through the Cloudflare Tunnel), stop it "
    "(takes it offline), ask its status, or how to sign in on a new device.",
    {"action": ("string", "One of: start, stop, status, signin_link")},
    required=["action"], approval="ask", risk=_risk,
    keywords=["anime", "animdl", "animeviewer", "anime site", "watch anime"],
    guide="When the user wants to watch anime on their phone, or asks to start, host or stop AnimDL or the anime "
    "site, use anime_site. After start, give them the address. A new device signs in once with 'Continue with "
    "GitHub' on the site itself. Never say the site is up unless the result says it answers.",
)
async def anime_site(args, ctx):
    action = str(args.get("action") or "").strip().lower().replace(" ", "_").replace("-", "_")
    if action not in ACTIONS:
        return f"Error: unknown action '{action}'. Use one of: {', '.join(ACTIONS)}."
    s = _settings(ctx)
    address = f"https://{s['hostname']}" if s["hostname"] else "(no cloudflare_domain in config.json)"
    try:
        if action == "status":
            up = await _healthy(s["port"])
            wanted = "meant to be on" if s["flag"].exists() else "not started"
            return (f"AnimeViewer is {'running' if up else 'not running'} on this PC (port {s['port']}), {wanted}. "
                    f"Its address is {address}. " + (await _cloudflare("list_subdomains", {}, ctx) if up else ""))
        if action == "signin_link":
            return (f"There is no sign-in link any more: open {address} on the device and sign in at the "
                    "sphere-auth gateway (GitHub + security key), like every spherein.space site.")
        if action == "stop":
            s["flag"].unlink(missing_ok=True)
            stopped = await _kill(ctx, s)
            offline = await _cloudflare("remove_subdomain", {"name": s["label"]}, ctx) if s["hostname"] else ""
            return f"AnimeViewer stopped ({stopped} process ended). {offline}"
        # start
        if not s["hostname"]:
            return "Could not start: cloudflare_domain is not set in config.json, so there is no address to publish it on."
        if not await _ensure_running(s):
            return ("Could not start: the AnimeViewer server did not answer on port "
                    f"{s['port']}. Its log is %LOCALAPPDATA%\\AnimeViewer\\server.log.")
        s["flag"].parent.mkdir(exist_ok=True)
        s["flag"].write_text("on", encoding="utf-8")
        published = await _cloudflare("publish_subdomain", {"name": s["label"], "service": f"http://localhost:{s['port']}"}, ctx)
        return (f"AnimeViewer is running on this PC. {published} Address for the phone: {address} "
                "(a new device signs in once at the sphere-auth gateway).")
    except (OSError, httpx.HTTPError) as e:
        return f"Could not {action.replace('_', ' ')}: {e}"
