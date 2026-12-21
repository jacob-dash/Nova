"""Instant desktop commands: a short line the user says or types is done at once, with no model call.

Only a fixed grammar counts; anything else (or anything longer) is an ordinary turn:

    scroll up | scroll down [N]          N notches, 3 by default, over whatever is under the pointer
    next tab | previous tab              ctrl+tab, ctrl+shift+tab
    zoom in | zoom out                   ctrl+=, ctrl+-
    press <keys>                         a key or shortcut, as computer_key takes them
    click | double click | right click   where the pointer is
    type "..."                           the quoted text, into whatever has the keyboard (no Enter)
    open <app, folder or link>           as the open tool does
    again                                the last command once more
    a little more                        the last scroll by one notch, or the last zoom once more

The same checks as her own clicks and keys run first (plugins/_input.py, the name check in
app/screen_controls.py, the open tool's risk rule in app/tools.py). A command that would have to be
asked about, that is refused, or that comes while a desktop_live session is on is not done here:
it goes to her as an ordinary message, where the approval card and her judgement apply.

Off unless turned on in config.json: "instant_commands": {"enabled": true}. Nothing is stored and
no model is called for a command done here; app/server.py answers with one short line.
"""
import asyncio
import re

MAX_NOTCHES = 30
_last = None   # the last command done here, for "again" and "a little more"

_LEAD = re.compile(r"^\s*(?:hey\s+)?(?:nova|computer)\s*[,:]?\s+", re.IGNORECASE)
_TAIL = re.compile(r"[\s,]*(?:please|thanks|thank you)?[\s.!]*$", re.IGNORECASE)
_SCROLL = re.compile(r"^scroll\s+(up|down)(?:\s+(\d{1,3}))?$", re.IGNORECASE)
_TAB = re.compile(r"^(next|previous|prev|last)\s+tab$", re.IGNORECASE)
_ZOOM = re.compile(r"^zoom\s+(in|out)$", re.IGNORECASE)
_PRESS = re.compile(r"^press\s+([a-z0-9+\- ,=.]{1,40})$", re.IGNORECASE)
_CLICK = re.compile(r"^(?:(double|right|left)[\s-]*)?click$", re.IGNORECASE)
_TYPE = re.compile(r'^type\s+["\u201c\u201d](.{1,500})["\u201c\u201d]$', re.IGNORECASE | re.DOTALL)
_OPEN = re.compile(r"^open\s+(\S.{0,200})$", re.IGNORECASE)
_AGAIN = re.compile(r"^(?:again|do it again|once more|repeat that)$", re.IGNORECASE)
_MORE = re.compile(r"^(?:a\s+)?(?:little|bit|tad)\s+more$|^(?:a\s+)?(?:little\s+)?bit\s+more$", re.IGNORECASE)
# "open" followed by these is a request, not a target: "open the file I was working on and fix it".
_NOT_A_TARGET = re.compile(r"\b(and|then|so|that|which|i|my|me|was|were|for)\b", re.IGNORECASE)


def enabled(cfg) -> bool:
    chosen = (cfg or {}).get("instant_commands")
    return isinstance(chosen, dict) and chosen.get("enabled") is True


def parse(text, last=None):
    """The command a line is, or None when it is not one (then it is an ordinary turn)."""
    line = _TAIL.sub("", _LEAD.sub("", str(text or "").strip()))
    if not line or len(line) > 520:
        return None
    if _AGAIN.match(line):
        return dict(last) if last else None
    if _MORE.match(line):
        if last and last["do"] == "scroll":
            return {"do": "scroll", "by": 1 if last["by"] > 0 else -1}
        if last and last["do"] == "key" and last["keys"] in ("ctrl+=", "ctrl+-"):
            return dict(last)
        return None
    found = _SCROLL.match(line)
    if found:
        notches = min(MAX_NOTCHES, max(1, int(found.group(2) or 3)))
        return {"do": "scroll", "by": notches if found.group(1).lower() == "up" else -notches}
    found = _TAB.match(line)
    if found:
        return {"do": "key", "keys": "ctrl+tab" if found.group(1).lower() == "next" else "ctrl+shift+tab"}
    found = _ZOOM.match(line)
    if found:
        return {"do": "key", "keys": "ctrl+=" if found.group(1).lower() == "in" else "ctrl+-"}
    found = _PRESS.match(line)
    if found:
        return {"do": "key", "keys": found.group(1).strip().lower()}
    found = _CLICK.match(line)
    if found:
        return {"do": "click", "button": (found.group(1) or "left").lower()}
    found = _TYPE.match(str(text or "").strip().rstrip("."))
    if found:
        return {"do": "type", "text": found.group(1)}
    found = _OPEN.match(line)
    if found and not _NOT_A_TARGET.search(found.group(1)) and len(found.group(1).split()) <= 4:
        return {"do": "open", "target": found.group(1).strip().strip('"')}
    return None


def describe(command) -> str:
    if command["do"] == "scroll":
        return f"Scrolled {'up' if command['by'] > 0 else 'down'} {abs(command['by'])}."
    if command["do"] == "key":
        return f"Pressed {command['keys']}."
    if command["do"] == "click":
        return {"left": "Clicked.", "double": "Double-clicked.", "right": "Right-clicked."}[command["button"]]
    if command["do"] == "type":
        return f"Typed {len(command['text'])} characters."
    return f"Opened {command['target']}."


class Hands:
    """The real mouse, keyboard and open, with the checks her own tools use."""

    def blocked(self, command):
        """Why this is not done here (asked about, refused, or a session is on), or None."""
        import _input
        import _uia
        import _win

        from . import live_control, screen_controls, toolkit, tools

        if live_control.current() is not None:
            return "a live desktop session is on"
        do = command["do"]
        if do in ("key", "type") and _input.own_window(_win.foreground(), toolkit.ctx.cfg or {}):
            return "the keyboard is in her own window"
        if do == "key":
            try:
                _input.combos(command["keys"])
            except ValueError as e:
                return str(e)
            if _input.reserved_key(command["keys"], toolkit.ctx.cfg or {}):
                return "the user's own hotkeys have that key"
            return _input.key_risk(command["keys"])
        if do == "type":
            return _input.type_risk(command["text"], False)
        if do == "click":
            x, y = _input.cursor()
            return _input.click_risk(x, y, command["button"]) or screen_controls.name_risk(_uia.at_point(x, y))
        if do == "open":
            return tools.builtin_risk("open", {"target": command["target"]})
        return None

    async def do(self, command):
        import _input

        from . import tools

        if command["do"] == "open":
            return await tools._open(command["target"])
        if command["do"] == "scroll":
            x, y = _input.cursor()
            await asyncio.to_thread(_input.scroll_at, x, y, command["by"])
        elif command["do"] == "key":
            await asyncio.to_thread(_input.press, command["keys"], 1)
        elif command["do"] == "click":
            x, y = _input.cursor()
            await asyncio.to_thread(_input.click_at, x, y, command["button"])
        elif command["do"] == "type":
            await asyncio.to_thread(_input.type_text, command["text"], False)
        return None


async def handle(cfg, text, hands=None):
    """The reply line when the text was an instant command and it was done, else None (then the
    text is an ordinary turn)."""
    global _last
    if not enabled(cfg):
        return None
    command = parse(text, _last)
    if command is None:
        return None
    hands = hands or Hands()
    try:
        if await asyncio.to_thread(hands.blocked, command):
            return None
        said = await hands.do(command)
    except Exception as e:
        print(f"[instant] {command['do']} not done: {type(e).__name__}: {e}", flush=True)
        return None
    _last = command
    return said if command["do"] == "open" and said else describe(command)


def reset():
    """For the tests."""
    global _last
    _last = None
