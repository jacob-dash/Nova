"""Minecraft, through the Nova modules of the WssConnect mod (Noosphere): see what is switched
on, switch and tune modules, and write new ones that are loaded into the running game. Also
the ZenithProxy bots of Zenith Panel, which keep playing after the game is closed.

The mod listens on the loopback address and writes its port and a token to a file in its
config folder; this talks to the newest game found there. Building a module needs the mod's
source (its hotkit project) and a JDK on this computer. Each ZenithProxy instance the panel
runs does the same in the panel's data\\control folder, and answers questions about players.

In config.json, all optional:
    minecraft_control   the folder with the mod's control files
                        (default %APPDATA%\\.minecraft\\config\\nova\\control)
    minecraft_hotkit    the mod's source folder, the one with gradlew.bat and hotkit
                        (default Desktop\\Zenith\\wssconnect)
    zenith_control      Zenith Panel's control folder (default: DISCORD_MC_LINK from the
                        Discord bridge's settings, else Desktop\\Zenith\\panel\\data\\control)
"""
import asyncio
import json
import os
import re
import shutil
from contextlib import suppress
from pathlib import Path

from app import toolkit

NAME = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,47}")
PLAYER = re.compile(r"[A-Za-z0-9_]{1,16}")
BUILD_SECONDS = 240
# what one answer may hold; the game's own limit for a line it reads is 64 KiB
MAX_COMMAND = 400
MAX_SOURCE = 200_000
# Proxy commands that set or show the party chat's secret: the user's to type in the game.
PRIVATE_ZENITH = ("pc", "partychat", "party")
QUESTIONS = ("online", "seen", "joindate", "playtime", "stats", "wisdom")
# one build at a time: they share the hotkit's build folder
_building = None


class GameError(Exception):
    """Something the model can be told as it is."""


def _discord_env(ctx, key):
    env = Path(ctx.cfg.get("discord_env") or Path(os.environ.get("LOCALAPPDATA", "")) / "waifu" / "discord.env")
    with suppress(OSError):
        for line in env.read_text(encoding="utf-8-sig", errors="replace").splitlines():
            k, _, value = line.partition("=")
            if k.strip() == key and value.strip().strip("\"'"):
                return value.strip().strip("\"'")
    return ""


def _control_dir(ctx):
    folder = str(ctx.cfg.get("minecraft_control") or os.environ.get("MINECRAFT_CONTROL") or "").strip()
    if folder:
        return Path(folder)
    return Path(os.environ.get("APPDATA", "")) / ".minecraft" / "config" / "nova" / "control"


def _zenith_dir(ctx):
    folder = str(ctx.cfg.get("zenith_control") or os.environ.get("ZENITH_CONTROL") or _discord_env(ctx, "DISCORD_MC_LINK")).strip()
    return Path(folder) if folder else Path.home() / "Desktop" / "Infrastructure" / "Zenith" / "panel" / "data" / "control"


def _hotkit(ctx):
    folder = str(ctx.cfg.get("minecraft_hotkit") or os.environ.get("MINECRAFT_HOTKIT") or "").strip()
    return Path(folder) if folder else Path.home() / "Desktop" / "Infrastructure" / "Zenith" / "wssconnect"


def _games(folder):
    """The control files in a folder as dicts with the folder added, newest first."""
    found = []
    with suppress(OSError):
        for file in folder.glob("*.json"):
            try:
                game = json.loads(file.read_text(encoding="utf-8"))
                game["port"] = int(game["port"])
                game["token"] = str(game["token"])
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                continue
            game["folder"] = folder
            game["file"] = file.stem
            found.append(game)
    found.sort(key=lambda g: g.get("started", 0) if isinstance(g.get("started"), (int, float)) else 0, reverse=True)
    return found


async def _talk(game, commands, wait):
    """Each command's answer from one game or proxy; None when it does not answer as they do."""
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
    """(game, answers) from the newest game that answers."""
    games = _games(_control_dir(ctx))
    for game in games:
        try:
            answers = await _talk(game, commands, wait)
        except (OSError, ValueError, asyncio.TimeoutError):
            continue
        if answers is not None:
            return game, answers
    if games:
        raise GameError("Minecraft's Nova mod did not answer. The game may have just closed.")
    raise GameError(f"Minecraft is not running with the Nova mod (no control file in {_control_dir(ctx)}).")


def _lines(answer):
    if answer.get("error"):
        return f"The game said: {answer['error']}"
    return "\n".join(str(line) for line in answer.get("lines") or []) or "(done)"


def _value(setting):
    value = setting.get("value")
    if isinstance(value, bool):
        return "on" if value else "off"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


@toolkit.tool(
    "minecraft_modules",
    "What the user's Minecraft client is doing: where the player is, and every Nova module "
    "with whether it is on and its settings. Read-only. Pass category to see one column "
    "(Combat, Movement, Render, Chat, World, Zenith, Hot) with its settings; without it you "
    "get every module's name and state.",
    params={"category": ("string", "One category to list with settings; leave out for an overview.")},
    approval="safe",
    keywords=["minecraft", "module", "modules", "killaura", "esp", "hud", "zenith", "noosphere", "2b2t"],
    guide="For anything about the user's Minecraft client or its Nova modules, look first with "
    "minecraft_modules, then act with minecraft_command. Modules in the Zenith category belong "
    "to the ZenithProxy bot the game is joined through. To add a feature that no module has, "
    "read minecraft_module_guide and write one with minecraft_hotwire: it is compiled and "
    "loaded into the running game, no restart. Who is online and player stats from the "
    "ZenithProxy bots come from minecraft_zenith, also while the game is closed.",
)
async def minecraft_modules(args, ctx):
    try:
        _, (status, modules) = await ask(ctx, ["status", "modules"])
    except GameError as e:
        return str(e)
    s = status.get("status") or {}
    if s.get("inWorld"):
        where = f"at {s['x']:g}, {s['y']:g}, {s['z']:g} " if all(isinstance(s.get(k), (int, float)) for k in "xyz") else ""
        health = s.get("health")
        out = [f"Account {s.get('account', '?')}: {where}in {s.get('dimension', '?')}, health "
               f"{round(health) if isinstance(health, (int, float)) else '?'}, {s.get('players', 0)} players listed"
               + (", joined through ZenithProxy" if s.get("throughZenith") else "")]
    else:
        out = [f"Account {s.get('account', '?')}: not in a world (modules can still be switched and loaded)"]
    want = str(args.get("category") or "").strip().lower()
    by_category = {}
    for m in modules.get("modules") or []:
        if isinstance(m, dict):
            by_category.setdefault(str(m.get("category", "?")), []).append(m)
    for category, mods in by_category.items():
        if want and category.lower() != want:
            continue
        if not want:
            out.append(f"{category}: " + ", ".join(str(m.get("name")) + ("*" if m.get("enabled") else "") + ("(hot)" if m.get("hot") else "") for m in mods))
            continue
        out.append(f"{category}:")
        for m in mods:
            settings = ", ".join(f"{st.get('name')}={_value(st)}" for st in m.get("settings") or [] if isinstance(st, dict))
            key = f", key {m['key']}" if m.get("key") and m.get("key") != "none" else ""
            out.append(f"  {m.get('name')}{' (hot)' if m.get('hot') else ''} [{'on' if m.get('enabled') else 'off'}{key}] {m.get('about', '')}"
                       + (f" | {settings}" if settings else ""))
    if want and len(out) == 1:
        out.append(f"No category '{want}'. There are: {', '.join(by_category)}.")
    if not want:
        out.append("(* = on. Ask with a category for settings.)")
    return "\n".join(out)


def _zenith_words(command):
    words = command.lower().split()
    return words[1:] if words[:1] in (["zenith"], ["z"]) else None


def _command_risk(args, ctx):
    command = str(args.get("command") or "").strip().lstrip("#").lower()
    if command.startswith("say "):
        return "This sends a chat line or a server command from the user's Minecraft account, where other players can see it."
    if _zenith_words(command) is not None:
        return "This runs a command on the ZenithProxy bot, which keeps acting on the server after the game is closed."
    if command.split()[:1] in (["pull"], ["pearlbot"]):
        return "This can whisper another player on the server or walk the account to a stasis chamber."
    return None


@toolkit.tool(
    "minecraft_command",
    "Run a Nova command in the user's Minecraft client, the same ones typed in chat after the "
    "prefix: 'toggle <module> [on|off]', '<module>' (its settings), '<module> <setting> <value>', "
    "'bind <module> <key|none>', 'friend add|del <name>', 'hot list|load <name>|unload <name>|reload', "
    "'finditem <item>', 'stash index|go|take <item> <n>|stop', 'newchunks info|near', "
    "'zenith <proxy command>' (for example 'zenith antiAFK on'), 'say <text>' (speaks in chat). "
    "Returns what the game answered. A zenith command's own answer shows in the game's chat, not "
    "here; see the result with minecraft_modules category Zenith.",
    params={"command": ("string", "The command, without the prefix.")},
    required=["command"],
    approval="ask",
    risk=_command_risk,
    keywords=["minecraft", "toggle", "module", "bind", "zenith", "stash", "finditem"],
)
async def minecraft_command(args, ctx):
    command = str(args["command"]).strip().lstrip("#").strip()
    if not command or len(command) > MAX_COMMAND:
        return f"A command is 1 to {MAX_COMMAND} characters."
    if command.lower() in ("status", "modules"):
        return "Use minecraft_modules for that."
    zenith = _zenith_words(command)
    if zenith and zenith[0] in PRIVATE_ZENITH:
        return "Party chat holds the user's shared secret: those proxy commands are theirs to type in the game, not mine to send."
    try:
        _, (answer,) = await ask(ctx, [command])
    except GameError as e:
        return str(e)
    text = _lines(answer)
    if zenith and zenith[0] not in ("sync", "add") and text == "(done)":
        return "Sent to ZenithProxy. Its answer shows in the game's chat; minecraft_modules category Zenith shows what is on."
    return text


def _zenith_names(folder):
    """Instance id -> name from the panel's instances.json, only those two fields."""
    names = {}
    with suppress(OSError, ValueError, TypeError, AttributeError):
        for item in json.loads((folder.parent / "instances.json").read_text(encoding="utf-8")):
            if isinstance(item, dict) and item.get("id"):
                names[str(item["id"])] = str(item.get("name") or item["id"])
    return names


@toolkit.tool(
    "minecraft_zenith",
    "Ask the ZenithProxy bots that Zenith Panel runs, which stay on the server while the "
    "user's game is closed: 'online' (who is on the server now), or 'seen', 'joindate', "
    "'playtime', 'stats', 'wisdom' about one player. Read-only; nothing is sent to the server.",
    params={
        "question": ("string", "online, seen, joindate, playtime, stats or wisdom."),
        "player": ("string", "The Minecraft name, for every question but online."),
        "bot": ("string", "Which panel instance (its name or id), when there are several; leave out for all."),
    },
    required=["question"],
    approval="safe",
    keywords=["minecraft", "zenith", "zenithproxy", "panel", "online", "seen", "playtime", "2b2t"],
)
async def minecraft_zenith(args, ctx):
    question = str(args.get("question") or "").strip().lower()
    player = str(args.get("player") or "").strip()
    if question not in QUESTIONS:
        return f"The question is one of: {', '.join(QUESTIONS)}."
    if question != "online" and not PLAYER.fullmatch(player):
        return f"{question} needs a Minecraft name (letters, digits and _, up to 16)."
    folder = _zenith_dir(ctx)
    names = _zenith_names(folder)
    want = str(args.get("bot") or "").strip().lower()
    proxies = [g for g in _games(folder) if g.get("mode", "zenith") == "zenith"]
    if want:
        proxies = [g for g in proxies if want in (g["file"].lower(), names.get(g["file"], "").lower())]
    if not proxies:
        return (f"No ZenithProxy bot called {args.get('bot')} is running." if want
                else f"No ZenithProxy bot is running (no control file in {folder}). Zenith Panel starts them.")
    command = "bridge online" if question == "online" else f"bridge {question} {player}"
    out = []
    for game in proxies:
        label = names.get(game["file"], game["file"])
        try:
            answers = await _talk(game, [command], 15)
        except (OSError, ValueError, asyncio.TimeoutError):
            answers = None
        if answers is None:
            out.append(f"{label}: did not answer (it may have just stopped).")
            continue
        answer = answers[0]
        text = f"said: {answer['error']}" if answer.get("error") else " ".join(str(line) for line in answer.get("lines") or []) or "(nothing)"
        # the proxy escapes names for Discord's markdown
        text = re.sub(r"\\([_*~`|>\\])", r"\1", text)
        out.append(f"{label}: {text}" if len(proxies) > 1 else text)
    return "\n".join(out)


@toolkit.tool(
    "minecraft_module_guide",
    "How to write a new Nova module for Minecraft (Java): the rules, the hooks, the helpers, "
    "and how it is built and loaded. Read this before minecraft_hotwire. part 'example' "
    "returns a complete module instead.",
    params={"part": ("string", "'api' (default) or 'example'.")},
    approval="safe",
    keywords=["minecraft", "module", "hotwire", "write a module"],
)
def minecraft_module_guide(args, ctx):
    kit = _hotkit(ctx) / "hotkit"
    part = str(args.get("part") or "api").strip().lower()
    file = kit / "src" / "main" / "java" / "nova" / "hot" / "Example.java" if part == "example" else kit / "API.md"
    try:
        return file.read_text(encoding="utf-8")
    except OSError as e:
        return f"Could not read {file}: {e}. Set minecraft_hotkit in config.json to the mod's source folder."


def _hotwire_risk(args, ctx):
    return "This compiles the Java it is given and runs it inside the user's Minecraft client, with everything the game can do."


def _java_env():
    """The environment for gradle, with JAVA_HOME set when only java on PATH says where the JDK is."""
    env = dict(os.environ)
    if not env.get("JAVA_HOME"):
        java = shutil.which("java")
        if java:
            home = Path(java).resolve().parent.parent
            if (home / "bin" / "javac.exe").is_file() or (home / "bin" / "javac").is_file():
                env["JAVA_HOME"] = str(home)
    return env


async def _build(kit, name):
    """Builds one hot module; (ok, the build's output)."""
    proc = await asyncio.create_subprocess_exec(
        "cmd.exe", "/c", "gradlew.bat", ":hotkit:remapJar", f"-PhotModule={name}", "--offline", "-q", "--console=plain",
        cwd=str(kit), env=_java_env(), stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        stdin=asyncio.subprocess.DEVNULL)
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), BUILD_SECONDS)
    except (asyncio.TimeoutError, asyncio.CancelledError) as stopped:
        # cmd.exe alone would leave gradle and its java running.
        from app.proc import kill_tree
        await asyncio.shield(asyncio.to_thread(kill_tree, proc))
        if isinstance(stopped, asyncio.CancelledError):
            raise
        return False, f"The build took longer than {BUILD_SECONDS} seconds and was stopped."
    return proc.returncode == 0, out.decode("utf-8", "replace")


def _restore(file, before):
    with suppress(OSError):
        if before is None:
            file.unlink()
        else:
            file.write_bytes(before)


@toolkit.tool(
    "minecraft_hotwire",
    "Add a new module to the running Minecraft client, or replace one you added before: give "
    "the module's name and its whole Java source. It is compiled, put in the game's hot "
    "folder and loaded at once (no restart), switched off unless it replaces one that was on; "
    "switch it on with minecraft_command 'toggle <name> on'. On a compile or load error you get "
    "the reason: fix the source and call again; the module that ran before keeps running. "
    "Read minecraft_module_guide first.",
    params={
        "name": ("string", "The class name, letters and digits, e.g. AutoSprint. Also the module's file name."),
        "java_source": ("string", "The complete .java file: package nova.hot; one public class of that name extending Module."),
    },
    required=["name", "java_source"],
    approval="always",
    risk=_hotwire_risk,
    keywords=["minecraft", "hotwire", "new module", "add a module", "zenith", "noosphere"],
)
async def minecraft_hotwire(args, ctx):
    global _building
    name = str(args["name"]).strip()
    source = str(args["java_source"])
    if not NAME.fullmatch(name):
        return "The name is letters, digits and _, starting with a letter."
    if len(source) > MAX_SOURCE:
        return f"The source is too long: a module is at most {MAX_SOURCE} characters."
    if not re.search(r"^\s*package\s+nova\.hot\s*;", source, re.M):
        return "The source must start with: package nova.hot;"
    if not re.search(rf"\bclass\s+{re.escape(name)}\s+extends\s+Module\b", source):
        return f"The source must declare: public class {name} extends Module"
    kit = _hotkit(ctx)
    if not (kit / "gradlew.bat").is_file() or not (kit / "hotkit").is_dir():
        return f"The mod's source is not at {kit}. Set minecraft_hotkit in config.json."
    try:
        game, _ = await ask(ctx, ["hot list"])
    except GameError as e:
        return str(e)
    if _building is None:
        _building = asyncio.Lock()
    async with _building:
        file = kit / "hotkit" / "src" / "main" / "java" / "nova" / "hot" / f"{name}.java"
        hot = Path(game["folder"]).parent / "hot"
        jar = hot / f"{name}.jar"
        try:
            source_before = file.read_bytes() if file.is_file() else None
            jar_before = jar.read_bytes() if jar.is_file() else None
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(source, encoding="utf-8", newline="\n")
        except OSError as e:
            return f"Could not write {file}: {e}"
        ok, output = await _build(kit, name)
        if not ok:
            _restore(file, source_before)
            return "It did not compile:\n" + output.strip()[-3200:]
        # a game started from the source tree runs on readable names and takes the jar as compiled
        dev = bool(game.get("dev"))
        built = kit / "hotkit" / "build" / ("devlibs" if dev else "libs") / (f"{name}-dev.jar" if dev else f"{name}.jar")
        try:
            hot.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(built, jar)
        except OSError as e:
            _restore(file, source_before)
            return f"It compiled, but the jar could not be put in {hot}: {e}"
        try:
            _, (answer,) = await ask(ctx, [f"hot load {name}"])
        except GameError as e:
            return f"{name} is built and in {hot}, but the game did not answer: {e}"
        text = _lines(answer)
        if answer.get("error") or not text.startswith(("Loaded ", "Reloaded ")):
            # what is on disk stays what the game runs, so the next start loads the same
            _restore(jar, jar_before)
            _restore(file, source_before)
            return "It did not load:\n" + text[-3200:] + ("\nThe module loaded before is still running." if jar_before is not None else "")
        return text + f"\nSource: {file}"
