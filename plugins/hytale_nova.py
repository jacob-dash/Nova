"""Hytale, through the Nova modules of the Meridian proxy: see what is switched on, switch
and tune modules, and write new ones that are loaded into the running proxy.

The proxy listens on the loopback address and writes its port and a token to a file in its
control folder; this talks to the newest proxy found there. A new module is one script
(Rhai), put in the hot folder next to the proxy's settings and loaded by the proxy itself:
nothing is compiled on this computer. That needs a proxy of version 1.62 or newer.

In config.json, both optional:
    hytale_control   the proxy's control folder (default: game_link, else DISCORD_GAME_LINK
                     from the Discord bridge's settings, else Desktop\\Hytale\\control)
    hytale_source    the proxy's source folder, for the guide when no proxy is running
                     (default Desktop\\Hytale-V\\meridian\\proxy\\rust\\src)
"""
import asyncio
import json
import os
import re
from contextlib import suppress
from pathlib import Path

from app import toolkit

NAME = re.compile(r"[A-Za-z][A-Za-z0-9]{0,15}")
# what one answer may hold; the proxy's own limit for a line it reads is 1 MiB
MAX_COMMAND = 400
MAX_SOURCE = 200_000
# Commands that set or show a secret (the chat passphrase, the party secret), or speak for the
# user where only they should: typed in the game by the user, never sent from here.
PRIVATE = ("crypt", "encryptedchat", "e", "enc", "pc", "party", "partychat")
OLD = "This proxy is older than 1.62: it has no hot modules and no module list for me. It needs the newer build installed."


class GameError(Exception):
    """Something the model can be told as it is."""


def _control_dir(ctx):
    folder = str(ctx.cfg.get("hytale_control") or os.environ.get("HYTALE_CONTROL") or ctx.cfg.get("game_link") or "").strip()
    if folder:
        return Path(folder)
    # where the Discord bridge was told the proxy is
    env = Path(ctx.cfg.get("discord_env") or Path(os.environ.get("LOCALAPPDATA", "")) / "waifu" / "discord.env")
    with suppress(OSError):
        for line in env.read_text(encoding="utf-8-sig", errors="replace").splitlines():
            key, _, value = line.partition("=")
            if key.strip() == "DISCORD_GAME_LINK" and value.strip().strip("\"'"):
                return Path(value.strip().strip("\"'"))
    return Path.home() / "Desktop" / "Hytale" / "control"


def _source(ctx):
    folder = str(ctx.cfg.get("hytale_source") or os.environ.get("HYTALE_SOURCE") or "").strip()
    return Path(folder) if folder else Path.home() / "Desktop" / "Infrastructure" / "Hytale-V" / "meridian" / "proxy" / "rust" / "src"


def _orbi_data(ctx):
    folder = str(ctx.cfg.get("hytale_orbi_data") or os.environ.get("ORBI_DATA_DIR") or "").strip()
    return Path(folder) if folder else Path.home() / "Desktop" / "Infrastructure" / "Hytale-V" / "meridian" / "orbi" / "data"


def _read_games(folder):
    found = []
    with suppress(OSError):
        for file in folder.glob("*.json"):
            try:
                game = json.loads(file.read_text(encoding="utf-8"))
                game["port"] = int(game["port"])
                game["token"] = str(game["token"])
            except (OSError, ValueError, KeyError, TypeError):
                continue
            game["folder"] = folder
            found.append(game)
    found.sort(key=lambda g: g.get("started", 0), reverse=True)
    return found


def _games(ctx):
    """The running proxies' control files as dicts with the folder added. The owner's proxies
    are Orbi's instances (each keeps its control folder in its own instance folder), so those
    come first; then a proxy the Meridian launcher started, newest first."""
    found = []
    with suppress(OSError):
        for control in sorted((_orbi_data(ctx) / "instances").glob("*/control")):
            found += _read_games(control)
    return found + _read_games(_control_dir(ctx))


async def _talk(game, commands, wait):
    """Each command's answer from one proxy; None when it does not answer as the proxy does."""
    reader, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", game["port"], limit=1 << 20), 3)
    try:
        async def line():
            raw = await asyncio.wait_for(reader.readline(), wait)
            if not raw:
                raise ValueError("closed")
            return json.loads(raw)
        writer.write(f"HELLO {game['token']}\n".encode())
        await writer.drain()
        if (await line()).get("hello") != "ok":
            return None
        answers = []
        for command in commands:
            writer.write((command.replace("\n", " ").replace("\r", " ") + "\n").encode())
            await writer.drain()
            while True:
                answer = await line()
                if answer.get("end") is True:
                    answers.append(answer)
                    break
        return answers
    finally:
        writer.close()
        with suppress(Exception):
            await writer.wait_closed()


async def ask(ctx, commands, wait=20):
    """(game, answers) from the newest proxy that answers."""
    games = _games(ctx)
    for game in games:
        try:
            answers = await _talk(game, commands, wait)
        except (OSError, ValueError, asyncio.TimeoutError):
            continue
        if answers is not None:
            return game, answers
    if games:
        raise GameError("The Meridian proxy did not answer. It may have just closed.")
    raise GameError("No Meridian proxy is running: none of Orbi's instances (orbi.spherein.space) is up. Start one there.")


def _lines(answer):
    if answer.get("error"):
        return f"The proxy said: {answer['error']}"
    return "\n".join(str(line) for line in answer.get("lines") or []) or "(done)"


def _value(setting):
    value = setting.get("value")
    if isinstance(value, bool):
        return "on" if value else "off"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


@toolkit.tool(
    "hytale_modules",
    "What the user's Hytale game is doing, through the Meridian proxy: where the player is, and "
    "every Nova module with whether it is on and its settings. Read-only. Pass category to see "
    "one column (Combat, Movement, Render, Chat, World, Hot) with what each module does and its "
    "settings; without it you get every module's name and state.",
    params={"category": ("string", "One category to list with settings; leave out for an overview.")},
    approval="safe",
    keywords=["hytale", "module", "modules", "killaura", "esp", "hud", "meridian", "proxy", "nova module"],
    guide="For anything about the user's Hytale game or its Nova modules, look first with "
    "hytale_modules, then act with hytale_command. To add a feature that no module has, read "
    "hytale_module_guide and write one with hytale_hotwire: it is loaded into the running proxy "
    "at once, with no restart.",
)
async def hytale_modules(args, ctx):
    try:
        _, (status, modules) = await ask(ctx, ["status", "modules json"])
    except GameError as e:
        return str(e)
    listed = modules.get("modules")
    if modules.get("error") or not isinstance(listed, list) or any(not isinstance(m, dict) for m in listed):
        return OLD
    s = status.get("status") or {}
    if s.get("inWorld"):
        where = f"at {s.get('x', '?')}, {s.get('y', '?')}, {s.get('z', '?')}" if "x" in s else "in a world"
        health = f", health {round(s['health'])} of {round(s.get('healthMax', 0))}" if "health" in s else ""
        out = [f"Account {s.get('account') or '?'}: {where}{health}, {s.get('players', 0)} players listed, {s.get('inView', 0)} in view"]
    elif s.get("attached"):
        out = [f"Account {s.get('account') or '?'}: joining, not in a world yet"]
    else:
        out = ["No game is connected through the proxy just now (modules can still be switched and loaded)."]
    want = str(args.get("category") or "").strip().lower()
    by_category = {}
    for m in listed:
        by_category.setdefault(str(m.get("category", "?")), []).append(m)
    for category, mods in by_category.items():
        if want and category.lower() != want:
            continue
        if not want:
            out.append(f"{category}: " + ", ".join(str(m.get("name")) + ("*" if m.get("enabled") else "") + ("(hot)" if m.get("hot") else "") for m in mods))
            continue
        out.append(f"{category}:")
        for m in mods:
            settings = ", ".join(f"{s.get('name')}={_value(s)}" + (f" [{s['set']}]" if s.get("set") else "") for s in m.get("settings") or [])
            state = "on" if m.get("enabled") else "off"
            if m.get("error"):
                state = f"off, failed: {m['error']}"
            out.append(f"  {m.get('name')} ({m.get('word')}{', hot' if m.get('hot') else ''}) [{state}] {m.get('about', '')}" + (f" | {settings}" if settings else ""))
    if want and len(out) == 1:
        out.append(f"No category '{want}'. There are: {', '.join(by_category)}.")
    if not want:
        out.append("(* = on. Ask with a category for what each does and its settings. A setting in [brackets] is the command that sets it; a hot module's is '<module> <setting> <value>'.)")
    return "\n".join(out)


def _word(args):
    return str(args.get("command") or "").strip().lstrip("$").split(" ", 1)[0].lower()


def _command_risk(args, ctx):
    command = str(args.get("command") or "").strip().lstrip("$").lower()
    words = command.split()
    if any(w in ("statbot", "votereminder", "vr") for w in words[:3]):
        return "This makes the user's Hytale account answer or post in the server's public chat by itself."
    if words[:1] == ["autolog"] or words[:2] == ["relog", "reconnect"] or (words[:1] in (["toggle"], ["t"]) and any(w in ("autolog", "relog") for w in words[1:2])):
        return "This changes when the user's Hytale account leaves or rejoins the server by itself."
    if words[:1] in (["relay"], ["discord"]) or (words[:1] in (["toggle"], ["t"]) and any(w in ("relay", "discord") for w in words[1:2])):
        return "This switches what the proxy posts to the user's Discord channels."
    return None


@toolkit.tool(
    "hytale_command",
    "Run a Nova command in the user's Hytale proxy, the same ones typed in the game's chat after "
    "the $: 'toggle <module> [on|off]', '<module>' (its state and settings), '<module> <setting> "
    "<value>' (as hytale_modules shows them), 'hide <module> [on|off]' (off the HUD), 'friend "
    "add|del <name>', 'friends', 'bind <key> toggle <module>', 'binds', 'hot list|load <name>|"
    "unload <name>|reload', 'help <module>'. Returns what the proxy answered. Commands that need "
    "the game's own connection (tp, freecam, baritone, stash) answer that they are typed in the game.",
    params={"command": ("string", "The command, without the $.")},
    required=["command"],
    approval="ask",
    risk=_command_risk,
    keywords=["hytale", "toggle", "module", "bind", "meridian", "nova command"],
)
async def hytale_command(args, ctx):
    command = str(args["command"]).strip().lstrip("$").strip()
    if not command or len(command) > MAX_COMMAND:
        return f"A command is 1 to {MAX_COMMAND} characters."
    word = command.split(" ", 1)[0].lower()
    if word in ("status", "modules", "m"):
        return "Use hytale_modules for that."
    if word in PRIVATE:
        return "Encrypted chat and party chat hold the user's passphrases: those commands are theirs to type in the game, not mine to send."
    try:
        _, (answer,) = await ask(ctx, [f"nova {command}"])
    except GameError as e:
        return str(e)
    return _lines(answer)


@toolkit.tool(
    "hytale_module_guide",
    "How to write a new Nova module for Hytale (a Rhai script): the hooks, the functions, the "
    "limits, with a small complete module. Read this before hytale_hotwire. part 'example' "
    "returns a longer module that uses most of it.",
    params={"part": ("string", "'api' (default) or 'example'.")},
    approval="safe",
    keywords=["hytale", "module", "hotwire", "write a module", "rhai"],
)
async def hytale_module_guide(args, ctx):
    example = str(args.get("part") or "api").strip().lower() == "example"
    # the running proxy's own guide fits the proxy that will run the module
    with suppress(GameError):
        _, (answer,) = await ask(ctx, ["guide example" if example else "guide"])
        if isinstance(answer.get("guide"), str):
            return answer["guide"]
    file = _source(ctx) / ("HotExample.rhai" if example else "HOT.md")
    try:
        return file.read_text(encoding="utf-8")
    except OSError as e:
        return f"No proxy of version 1.62 or newer is running, and I could not read {file}: {e}. Set hytale_source in config.json to the proxy's source folder."


def _hotwire_risk(args, ctx):
    return ("This runs a script inside the user's Hytale proxy: it can read and rewrite what the game and the server "
            "say to each other, send chat as the user, and run any Nova command.")


@toolkit.tool(
    "hytale_hotwire",
    "Add a new module to the running Hytale proxy, or replace one you added before: give the "
    "module's name and its whole Rhai source. It is put in the proxy's hot folder and loaded at "
    "once (no restart), switched off unless it replaces one that was on; switch it on with "
    "hytale_command 'toggle <name> on'. If it does not compile or load you get the reason with "
    "the line: fix the source and call again. Read hytale_module_guide first.",
    params={
        "name": ("string", "The module's name, letters and digits, e.g. AutoGreet. Also its file name and its command."),
        "source": ("string", "The complete .rhai file: describe(...) and settings at the top, then the hook functions."),
    },
    required=["name", "source"],
    approval="always",
    risk=_hotwire_risk,
    keywords=["hytale", "hotwire", "new module", "add a module", "rhai"],
)
async def hytale_hotwire(args, ctx):
    name = str(args["name"]).strip()
    source = str(args["source"])
    if not NAME.fullmatch(name):
        return "The name is 1 to 16 letters and digits, starting with a letter."
    if not re.search(r"^\s*fn\s+\w+\s*\(", source, re.M):
        return "The source has no function: a module does its work in hooks such as fn on_tick() { ... }. Read hytale_module_guide."
    if len(source) > MAX_SOURCE:
        return f"The source is too long: a module is at most {MAX_SOURCE} characters."
    try:
        game, (listed,) = await ask(ctx, ["hot list"])
    except GameError as e:
        return str(e)
    if not isinstance(listed.get("hot"), dict):
        return OLD
    hot = game["folder"].parent / "hot"
    file = hot / f"{name}.rhai"
    try:
        hot.mkdir(parents=True, exist_ok=True)
        # the same module under another case is the same file to the proxy
        same = next((f for f in hot.glob("*.rhai") if f.stem.lower() == name.lower()), None)
        before = same.read_text(encoding="utf-8") if same else None
        if same and same.name != file.name:
            same.unlink()
        file.write_text(source, encoding="utf-8", newline="\n")
    except OSError as e:
        return f"Could not write {file}: {e}"
    try:
        _, (answer,) = await ask(ctx, [f"hot load {name}"])
    except GameError as e:
        return f"{name} is in {hot}, but the proxy did not answer: {e}"
    if answer.get("ok") is False or answer.get("error"):
        # what was there stays what is there: the proxy still runs the module it had
        with suppress(OSError):
            if before is None:
                file.unlink()
            else:
                file.write_text(before, encoding="utf-8", newline="\n")
        return "It did not load:\n" + _lines(answer)[-3200:] + ("\nThe module loaded before is still running." if before is not None else "")
    return _lines(answer) + f"\nSource: {file}"


# --------------------------------------------------------------- sign-ins ----
# Orbi's bots that lost their Hytale session: a DM when it happens, and this tool to fix it
# from the reply (app/hytale_signin.py, Orbi's src/signin.rs).
SIGNIN_LOOK_SECONDS = 30
SIGNIN_LINK_NOTE = ("Sign in there. On this PC it finishes by itself. On a phone the last page will not load: "
                    "copy that page's address and send it to me. The link works for 10 minutes.")


def _signin_dir(ctx):
    return _orbi_data(ctx) / "signin"


@toolkit.background
async def watch_hytale_signins(ctx):
    if ctx.cfg.get("hytale_signin_alerts") is False:
        return
    from app import discord_outbox, hytale_signin
    while True:
        try:
            status = hytale_signin.read_status(_signin_dir(ctx))
            if status is not None:
                notes = hytale_signin.load_notes(ctx.data_dir)
                messages, kept = hytale_signin.changes(status, notes)
                for text in messages:
                    discord_outbox.post(text, kind="hytale-signin", data_dir=ctx.data_dir)
                if kept != notes:
                    hytale_signin.save_notes(ctx.data_dir, kept)
        except Exception as e:   # a bad file now is not a reason to stop watching
            print(f"[hytale] sign-in watch: {type(e).__name__}: {e}")
        await asyncio.sleep(SIGNIN_LOOK_SECONDS)


@toolkit.tool(
    "hytale_signin",
    "The Hytale accounts Orbi's bots play as, when their session is lost. step 'status' (default) "
    "shows each account. 'renew' gives the account's bots a new session (when it was refused; ends "
    "the account's session anywhere else). 'signin' starts a sign-in and returns the link to send "
    "the user. 'finish' takes the address the sign-in's last page landed on, pasted by the user.",
    params={
        "step": ("string", "status, renew, signin or finish."),
        "account": ("string", "The account's name (the bots' Hytale username)."),
        "url": ("string", "finish: the whole address the user pasted."),
    },
    approval="ask",
    keywords=["hytale", "sign in", "signin", "renew", "session", "orbi", "account"],
)
async def hytale_signin(args, ctx):
    from app import hytale_signin as signin
    step = str(args.get("step") or "status").strip().lower().replace(" ", "")
    account = str(args.get("account") or "").strip()
    folder = _signin_dir(ctx)
    status = signin.read_status(folder)
    if step == "status":
        return signin.describe(status)
    if step not in ("renew", "signin", "finish"):
        return "step is status, renew, signin or finish."
    if status is None:
        return signin.describe(None)
    if step != "finish" and not account:
        names = [a.get("username") for a in status.get("accounts") or [] if a.get("state") != "ok"]
        if len(names) != 1:
            return "Which account? " + signin.describe(status)
        account = str(names[0])
    url = str(args.get("url") or "").strip()
    if step == "finish" and not url.lower().startswith("http"):
        return "finish needs the whole address the sign-in's last page landed on (it starts with http)."
    try:
        answer = await signin.request(folder, step, account, url)
    except TimeoutError:
        return "Orbi did not answer. It may not be running."
    text = str(answer.get("text") or "")
    login = answer.get("login") or {}
    if login.get("url"):
        text += f"\nSign-in link for the user: {login['url']}\n{SIGNIN_LINK_NOTE}"
    return ("Done: " if answer.get("ok") else "Not done: ") + text
