"""Add-on tools. Drop a .py file into the plugins folder and Nova has a new tool
the next time she starts; nothing in app/ needs to change.

A plugin registers each tool with a decorator:

    from app import toolkit

    @toolkit.tool(
        "roll_dice",
        "Roll some dice and say what came up.",
        {"sides": ("integer", "Optional. Sides per die, 6 by default")},
        approval="safe",
    )
    def roll_dice(args, ctx):
        return str(random.randint(1, int(args.get("sides") or 6)))

The function gets the model's arguments and ctx (see below), and returns the
text the model reads back. It may be async. Plain functions run in a worker
thread, so they may block. Raising is fine: the error text goes to the model.

approval says when the user is asked before the tool runs:

    "always"  ask every time, even with auto-approve on. The default, so a tool
              is only let off the leash on purpose.
    "ask"     ask unless "Auto-approve actions" is ticked under the gear.
    "safe"    never ask. Only for tools that change nothing and reveal nothing
              private.

A tool whose danger depends on what it is asked to do (clicking the mouse is
harmless until the click lands on "Buy") also passes risk=function(args, ctx).
It returns a short reason when this particular call is risky, and then the user
is asked whatever the level and whatever auto-approve says, with the reason
shown on the card. Return None for a call that is fine.

A tool can hand back pictures for her to look at by returning
toolkit.Pictures(text, [(PIL image, caption), ...]).

A plugin kept outside the repository sorts its own tools for the prompt-injection
guard (app/taint.py, which fails closed on an unsorted tool) with
taint=(outside, acting): outside is True when results are text someone else
wrote; acting is True, False, or (argument, {values}) when only those calls
change things. group="..." names the find_tools group it is listed under
(app/tool_families.py GROUPS is keyed by the plugin files it knows).

"tool_approval" in config.json overrides the level per tool, and
"disabled_tools" switches tools (or whole plugin files) off. Every tool, its
source and its level is listed under the gear and printed when Nova starts.

ctx gives a plugin what it needs from Nova:

    ctx.cfg          config.json as a dict
    ctx.data_dir     Nova's data folder, for the plugin's own files
    ctx.memory       her memory (app/memory.py)
    ctx.powershell   await ctx.powershell(command, timeout_seconds) -> output
    ctx.say          await ctx.say(note, notice=None) -> bool. Has her speak up
                     unprompted about the note. False when no page is open or
                     she is mid-reply, so try again later.
    ctx.tell         the same, but it waits until she has finished: True only when
                     she really said it, None when she cannot speak now, False
                     when the turn failed. For what must not be lost: on False,
                     send it to Discord (see plugins/reminders.py)
    ctx.tell_page    await ctx.tell_page(type="...", **more) -> bool. Sends an
                     event to her open page, for app.js to act on (see
                     plugins/hotkeys.py). False when no page is open.
    ctx.stop_all     await ctx.stop_all(). Cuts her off: speech stops on the page
                     and in a Discord call, and the reply under way is cancelled.
    ctx.last_heard   time.time() of the user's last message to her (0 if none
                     since she started), for plugins that care whether they
                     are around
    ctx.origin       who the tool call being run is for: None for the page on the
                     PC, else the remote client's name ("Discord"). For a tool
                     whose result arrives later and has to find its way back
                     (see plugins/sherlock.py)
    ctx.web          True when that call is for her page opened over the internet
                     (the signed-in web port, see app/weblogin.py). For a tool that
                     must only be used from the PC (see plugins/flights.py)

@toolkit.background marks an async function(ctx) that runs for as long as Nova
does, for plugins that watch for something (see plugins/reminders.py).
"""
import asyncio
import importlib.util
import inspect
import re
import sys
from pathlib import Path
from types import SimpleNamespace

LEVELS = ("safe", "ask", "always")
TYPES = ("string", "integer", "number", "boolean")


async def _nobody_listening(note, notice=None):
    return False


async def _no_page(**event):
    return False


async def _nothing_to_stop():
    return None


ctx = SimpleNamespace(
    cfg={}, data_dir=None, memory=None, powershell=None, say=_nobody_listening, tell=_nobody_listening,
    tell_page=_no_page, stop_all=_nothing_to_stop, last_heard=0.0, origin=None, web=False, job=None,
)

registry = {}     # tool name -> SimpleNamespace(spec, handler, approval, source)
jobs = []         # (source, async function) started by the server
guidance = []     # lines for her instructions, one per tool that has any
problems = []     # plugins or tools that could not be loaded, for the tool list
_keywords = set()
_mention = None
_reserved = set()
_loading = None   # the plugin file being imported right now
_pictures = []    # what the tool call that just ran wants her to see


class Pictures:
    """A tool result that comes with pictures: text, and [(PIL image, caption)]."""

    def __init__(self, text, images):
        self.text, self.images = str(text), list(images)


def tool(name, description, params=None, required=(), approval="always", keywords=(), guide="", risk=None,
         taint=None, group=None):
    """Register a tool. params is {name: (type, description)}. keywords are words
    in a request that mean she will need her tools (it picks the stronger model);
    guide is a sentence for her instructions on when and how to use the tool;
    risk(args, ctx) names what is dangerous about one particular call, if anything."""
    params = params or {}
    if not re.fullmatch(r"[a-z][a-z0-9_]{1,48}", name):
        raise ValueError(f"tool name '{name}' must be lowercase letters, digits and underscores")
    if name in _reserved or name in registry:
        raise ValueError(f"there is already a tool called '{name}'")
    if approval not in LEVELS:
        raise ValueError(f"approval for '{name}' must be one of {', '.join(LEVELS)}")
    for key, (kind, _) in params.items():
        if kind not in TYPES:
            raise ValueError(f"'{key}' of '{name}' must be one of {', '.join(TYPES)}")
    missing = [key for key in required if key not in params]
    if missing:
        raise ValueError(f"'{name}' requires {missing}, which it does not describe")

    def register(fn):
        registry[name] = SimpleNamespace(
            spec={
                "type": "function",
                "function": {
                    "name": name,
                    "description": description,
                    "parameters": {
                        "type": "object",
                        "properties": {k: {"type": t, "description": d} for k, (t, d) in params.items()},
                        "required": list(required),
                    },
                },
            },
            handler=fn, approval=approval, source=_loading, risk=risk,
            keywords=tuple(keywords), guide=guide.strip(), hidden=False, family=None, members=None,
            taint=taint, group=group,
        )
        return fn

    return register


# ---- families -----------------------------------------------------------------
# A family is one tool the model sees in place of several related ones
# (cloudflare: list, publish, remove, ...). It picks a member by its selector
# arguments ("action", or "game" and "action"), and the call is then rewritten
# into a call to that member with resolve() before anything else looks at it,
# so the member's own approval level, risk check, validation and handler all
# apply unchanged. The members stay registered but hidden: a call to one by its
# own name (older conversations, routines, tests) still works.
def family(name, description, members, selectors=("action",), selector_help=None, guide="", keywords=(), param_help=None):
    """members maps a selector key ("list", or "minecraft:command" for two
    selectors) to a member tool name, or to {"tool": name, "args": {fixed
    arguments}, "rename": {family argument: member argument}}. Members that
    are not loaded (a disabled plugin) are left out; with none left there is
    no family. Returns the family's entry, or None."""
    if name in _reserved or name in registry:
        raise ValueError(f"there is already a tool called '{name}'")
    resolved = {}
    for key, spec in members.items():
        spec = {"tool": spec} if isinstance(spec, str) else dict(spec)
        spec.setdefault("args", {})
        spec.setdefault("rename", {})
        if spec["tool"] in registry and not registry[spec["tool"]].family:
            resolved[str(key).lower()] = spec
    if not resolved:
        return None
    selector_help = selector_help or {}
    props, used_by, order = {}, {}, []
    for key, spec in resolved.items():
        member = registry[spec["tool"]].spec["function"]["parameters"]
        back = {v: k for k, v in spec["rename"].items()}
        for param, schema in member["properties"].items():
            if param in spec["args"]:
                continue   # fixed by the family
            outer = back.get(param, param)
            if outer in selectors:
                raise ValueError(f"family '{name}': member argument '{param}' clashes with a selector; rename it")
            if outer in props and props[outer]["type"] != schema["type"]:
                raise ValueError(f"family '{name}': '{outer}' is a {props[outer]['type']} in one member and a "
                                 f"{schema['type']} in another")
            if outer not in props:
                props[outer] = {"type": schema["type"], "description": schema["description"]}
                order.append(outer)
            used_by.setdefault(outer, []).append(key.split(":")[-1])
    keys = list(resolved)
    for outer, text in (param_help or {}).items():
        if outer in props:
            props[outer]["description"] = text
            used_by[outer] = [k.split(":")[-1] for k in keys]   # said in the help itself
    for outer in order:
        users = sorted(set(used_by[outer]))
        if len(users) < len(set(k.split(":")[-1] for k in keys)):
            shown = ", ".join(users[:6]) + (f" and {len(users) - 6} more" if len(users) > 6 else "")
            props[outer]["description"] = props[outer]["description"].rstrip() + f" (for {shown})"
    choices = {}
    for i, sel in enumerate(selectors):
        values = []
        for key in keys:
            part = key.split(":")[i]
            if part not in values:
                values.append(part)
        choices[sel] = values
    selector_props = {
        sel: {"type": "string", "description": selector_help.get(sel) or ("One of: " + ", ".join(choices[sel]))}
        for sel in selectors
    }
    lines, by_tool = [], {}
    for key, spec in resolved.items():   # actions that share a member share a line
        by_tool.setdefault(spec["tool"], []).append(key.replace(":", " "))
    for tool_name, keys_ in by_tool.items():
        about = registry[tool_name].spec["function"]["description"]
        first = re.split(r"(?<=[.!?])\s", about, maxsplit=1)[0].rstrip(".")
        if len(selectors) == 1:
            shown = ", ".join(keys_)
        else:   # "game=minecraft action=stash", so the model sends each word in its own field
            shown = ", ".join(" ".join(f"{s}={v}" for s, v in zip(selectors, k.split(" "))) for k in keys_)
        lines.append(f"{shown}: {first[:160]}")
    text = description.rstrip() + "\n" + "\n".join(lines)
    entry = SimpleNamespace(
        spec={
            "type": "function",
            "function": {
                "name": name,
                "description": text,
                "parameters": {
                    "type": "object",
                    "properties": {**selector_props, **props},
                    "required": list(selectors),
                },
            },
        },
        handler=None, approval=None, source="families", risk=None, keywords=tuple(keywords),
        guide=guide.strip(), hidden=False, family=dict(selectors=tuple(selectors), members=resolved),
        members=sorted({s["tool"] for s in resolved.values()}),
    )
    registry[name] = entry
    for spec in resolved.values():
        registry[spec["tool"]].hidden = name
    if keywords:
        _keywords.update(k.lower() for k in keywords)
        _compile_mentions()
    return entry


class ResolveError(ValueError):
    """A family call that names no member, or a use_tool call that names no tool."""


def _loose_key(members, selectors, args):
    """The one member key that a sloppy call still names: every selector's words
    run together ("minecraft stash", "game=minecraft action=stash", "stash-order")
    and matched against each key's parts. None when no key or more than one fits."""
    words = []
    for sel in selectors:
        words += re.findall(r"[a-z0-9_]+", str(args.get(sel) or "").lower().replace(f"{sel}=", " "))
    words = [w for w in words if w not in selectors]
    if not words:
        return None
    fits = []
    for key in members:
        parts = key.split(":")
        if len(parts) > 1 and not all(p in words for p in parts[:-1]) and not all(
                str(args.get(s) or "").strip().lower() == p for s, p in zip(selectors[:-1], parts[:-1])):
            continue
        last = parts[-1]
        if last in words or "_".join(words[-2:]) == last:
            fits.append(key)
    return fits[0] if len(fits) == 1 else None


def resolve_family(name, args):
    """(member name, member arguments) for a call to a family, else the call
    unchanged. Raises ResolveError with a message for the model."""
    entry = registry.get(name)
    if not entry or not entry.family:
        return name, args
    args = dict(args) if isinstance(args, dict) else {}
    selectors = entry.family["selectors"]
    members = entry.family["members"]
    key = ":".join(str(args.get(sel) or "").strip().lower() for sel in selectors)
    spec = members.get(key)
    if spec is None:
        key = _loose_key(members, selectors, args) or key
        spec = members.get(key)
    if spec is None:
        if len(selectors) == 1:
            valid = ", ".join(members)
        else:
            valid = "; ".join(k.replace(":", " ") for k in members)
        missing = [s for s in selectors if not str(args.get(s) or "").strip()]
        lead = f"'{name}' needs {' and '.join(missing)}" if missing else f"'{name}' has no {' '.join(selectors)} '{key.replace(':', ' ')}'"
        raise ResolveError(f"Invalid arguments: {lead}. Choose from: {valid}.")
    out = {}
    for key_, value in args.items():
        if key_ in selectors:
            continue
        out[spec["rename"].get(key_, key_)] = value
    out.update(spec["args"])
    return spec["tool"], out


def background(fn):
    """Mark an async function(ctx) to run for as long as Nova does."""
    if not inspect.iscoroutinefunction(fn):
        raise ValueError(f"background job '{fn.__name__}' must be an async function")
    jobs.append((_loading, fn))
    return fn


def load(folder: Path, reserved=(), disabled=()):
    """Import every plugin in the folder. A plugin that fails is left out and
    reported; it never stops Nova from starting."""
    global _loading, _mention
    _reserved.update(reserved)
    disabled = {str(d).lower().removesuffix(".py") for d in disabled}
    if folder.is_dir() and str(folder) not in sys.path:
        sys.path.append(str(folder))  # plugins share helpers kept in _name.py files
    for path in sorted(folder.glob("*.py")) if folder.is_dir() else []:
        if path.name.startswith("_") or path.stem.lower() in disabled:
            continue
        _loading = f"{folder.name}/{path.name}"
        before, jobs_before = set(registry), len(jobs)
        try:
            spec = importlib.util.spec_from_file_location(f"nova_plugin_{path.stem}", path)
            spec.loader.exec_module(importlib.util.module_from_spec(spec))
        except Exception as e:  # a broken plugin takes none of its tools with it
            for name in set(registry) - before:
                del registry[name]
            del jobs[jobs_before:]
            problems.append(f"{_loading} was not loaded: {type(e).__name__}: {e}")
        finally:
            _loading = None
    for name in [n for n in registry if n in disabled]:
        del registry[name]
    for name, entry in list(registry.items()):
        if getattr(entry, "taint", None) is not None:
            from . import taint
            try:
                taint.declare(name, *entry.taint)
            except (TypeError, ValueError) as e:   # left out, like a plugin that failed
                del registry[name]
                problems.append(f"{entry.source}: tool '{name}' was not loaded: {e}")
                continue
        _keywords.update(k.lower() for k in entry.keywords)
    # guidance is filled by app/tools.py once it knows which tools she is
    # offered directly: the guide of a tool she finds with find_tools comes
    # back with it there instead of sitting in every prompt.
    _compile_mentions()


def _compile_mentions():
    global _mention
    if _keywords:
        words = "|".join(re.escape(k) for k in sorted(_keywords, key=len, reverse=True))
        _mention = re.compile(rf"\b({words})\b", re.IGNORECASE)


def mentions(text: str) -> bool:
    """Does this request use a word some plugin said means work for its tool?"""
    return bool(_mention and _mention.search(text))


def risk(name: str, args) -> str | None:
    """Why this call must have the user's OK first, or None when it need not.
    A check that fails counts as risky: better to ask than to guess."""
    try:
        name, args = resolve_family(name, args)
    except ResolveError:
        return None   # nothing runs: the call is answered with the reason
    entry = registry.get(name)
    if not entry or not entry.risk:
        return None
    try:
        return entry.risk(args if isinstance(args, dict) else {}, ctx) or None
    except Exception as e:
        return f"its safety check failed ({type(e).__name__}), so it is treated as risky"


async def run(name: str, args: dict) -> str:
    name, args = resolve_family(name, args)
    handler = registry[name].handler
    _pictures.clear()
    if inspect.iscoroutinefunction(handler):
        result = await handler(args, ctx)
    else:
        result = await asyncio.to_thread(handler, args, ctx)
    if isinstance(result, Pictures):
        _pictures.extend(result.images)
        result = result.text
    return "(done)" if result is None else str(result)


def take_pictures() -> list:
    """The pictures the tool call that just ran returned, handed over once."""
    taken = list(_pictures)
    _pictures.clear()
    return taken
