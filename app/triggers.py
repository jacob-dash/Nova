"""Triggers: conditions the owner set up that she watches for, announcing (or doing a little more)
when one fires. Design and usage: docs/triggers.md. Sources (where events come from) are in
app/trigger_sources.py; the tool and the loop are plugins/triggers.py.

This module has no I/O of its own besides the DocStore and the fire log, so it is all testable:

    Triggers(data_dir)        the store: add, edit, list, get, set_enabled, delete
    KINDS                     price, message, keyword: validate a condition, say which sources it
                              reads, match an event
    Engine(store, ...)        takes events, decides what fires (hysteresis, cooldown, rate caps),
                              logs, and hands each fire to a deliver callback
    announcement(fire)        the plain sentence she says; never carries outside text
    excerpt(text)             a defused quote of a message for the Discord DM only

Outside text (relay messages, headlines) can make a trigger fire. It never goes into a fire's
spoken text, her conversation, a tool result or a T3 prompt: only names reduced by safe_name() and
numbers do. The DM quote is the one place it is shown, defused by excerpt().
"""
import json
import re
import threading
import time
import unicodedata
import uuid
from datetime import datetime
from pathlib import Path

from . import trigger_chains as chains
from .db import DocStore
from .sphere_kit import gzip_old

MAX_TRIGGERS = 50
MAX_PER_TRIGGER_HOUR = 6
MAX_FIRES_PER_HOUR = 20          # all triggers together; config "triggers": {"max_fires_per_hour"}
MIN_COOLDOWN = 30
DEFAULT_COOLDOWN = {"price": 900, "message": 300, "keyword": 300, "presence": 600}
MAX_TEXT = 4000                  # longest event text looked at
MAX_AGE = 600                    # a message older than this (a rule's read-back of history) never fires
KEEP_FIRES = 10
ACTIONS = ("announce", "t3", "routine", "chain")
DELIVER = ("auto", "discord", "both")
TEXT_SOURCES = ("relay", "news", "chat")
OPS = {"below": "drops below", "above": "rises above", "up": "is up at least", "down": "is down at least",
       "move": "moves at least"}
ALIASES = {"ETH": "ETH-USD", "ETHEREUM": "ETH-USD", "BTC": "BTC-USD", "BITCOIN": "BTC-USD",
           "SP500": "SPY", "S&P": "SPY", "NASDAQ": "QQQ"}


class TriggerError(ValueError):
    pass


# ------------------------------------------------------------------ text safety ----
_CONTROL = re.compile(r"[\u0000-\u001f\u007f-\u009f​-‏‪-‮⁠-⁩﻿]")
_NAME_OK = re.compile(r"[^\w .\-#']", re.UNICODE)


def safe_name(text, limit=40):
    """A name from outside (a Discord user or channel, a headline's place) reduced to letters, digits,
    spaces and . - # ' so it can be spoken or shown without carrying markup or instructions."""
    text = unicodedata.normalize("NFKC", str(text or ""))
    text = _NAME_OK.sub("", _CONTROL.sub("", text))
    text = " ".join(text.split())[:limit].strip()
    return text or "someone"


def excerpt(text, limit=280):
    """Up to `limit` characters of a message for the owner's Discord DM, defused: no control or
    direction characters, no live mentions, links, code blocks or markdown, one line."""
    text = _CONTROL.sub(" ", unicodedata.normalize("NFKC", str(text or "")))
    text = " ".join(text.split())
    if len(text) > limit:
        text = text[:limit - 3].rstrip() + "..."
    text = re.sub(r"(?i)\b([a-z][a-z0-9+.\-]*)://", r"\1[:]//", text)          # links: not clickable
    text = text.replace("@", "@​").replace("<", "‹").replace(">", "›")
    text = text.replace("`", "'")
    text = re.sub(r"([*_~|\\\[\]()#])", r"\\\1", text)                            # markdown
    return text


def _plain(value):
    """An owner-written string (trigger name, message): one line, no control characters."""
    return " ".join(_CONTROL.sub(" ", str(value or "")).split())


# ------------------------------------------------------------------ kinds ----
def _number(value, what):
    try:
        number = float(str(value).replace(",", "").replace("$", "").replace("%", "").strip())
    except (TypeError, ValueError):
        raise TriggerError(f"{what} must be a number") from None
    if number != number or number in (float("inf"), float("-inf")):
        raise TriggerError(f"{what} must be a number")
    return number


def _price_text(value):
    return f"{value:,.2f}" if abs(value) >= 1 else f"{value:.4f}"


def canonical_symbol(symbol):
    symbol = re.sub(r"\s+", "", str(symbol or "")).upper().lstrip("$")
    return ALIASES.get(symbol, symbol)


def _who_matches(want, event):
    """want: a Discord id, a username (with or without @, a legacy #1234 ignored) or a shown name."""
    want = str(want or "").strip()
    if not want:
        return True
    if want.isdigit():
        return str(event.get("author_id") or "") == want
    want = want.lstrip("@").split("#")[0].casefold()
    return want in {str(event.get("username") or "").casefold(), str(event.get("author") or "").casefold()}


def _channel_matches(want, event):
    want = str(want or "").strip().lstrip("#")
    if not want:
        return True
    if want.isdigit():
        return str(event.get("channel_id") or "") == want
    return want.casefold() == str(event.get("channel") or "").casefold()


_NESTED = re.compile(r"\([^)]*[+*][^)]*\)\s*[+*{]")


def compile_phrase(phrase, regex=False, case=False):
    phrase = str(phrase or "").strip()
    if not phrase:
        raise TriggerError("A keyword trigger needs a phrase")
    if len(phrase) > 200:
        raise TriggerError("Keep the phrase under 200 characters")
    flags = 0 if case else re.IGNORECASE
    if regex:
        if _NESTED.search(phrase):   # (a+)+ and the like can take forever on hostile text
            raise TriggerError("That pattern repeats a repeated group; write it more simply")
        try:
            return re.compile(phrase, flags)
        except re.error as e:
            raise TriggerError(f"That is not a valid pattern: {e}") from None
    words = [re.escape(w) for w in phrase.split()]
    return re.compile(r"\s+".join(words), flags)


class Kind:
    name = ""
    level = False      # True: fires on a state (with hysteresis), not on each event

    def validate(self, args, store=None):
        raise NotImplementedError

    def sources(self, condition):
        raise NotImplementedError

    def match(self, condition, event):
        """Facts about the match (dict) or None."""
        raise NotImplementedError

    def describe(self, condition):
        raise NotImplementedError


class PriceKind(Kind):
    name, level = "price", True

    def validate(self, args, store=None):
        symbol = canonical_symbol(args.get("symbol"))
        if not re.fullmatch(r"[A-Z0-9^=.\-&]{1,15}", symbol):
            raise TriggerError("A price trigger needs a symbol on the Market Wall, such as ETH-USD or NVDA")
        op = str(args.get("op") or "").strip().lower()
        op = {"under": "below", "less": "below", "over": "above", "more": "above", "rises": "up", "falls": "down",
              "drops": "down", "change": "move", "moves": "move"}.get(op, op)
        if op not in OPS:
            raise TriggerError("op is one of: below, above (a price), up, down, move (a day change in percent)")
        value = _number(args.get("value"), "value")
        if op in ("up", "down", "move"):
            value = abs(value)
            if not 0 < value <= 100:
                raise TriggerError("A day change is a percent between 0 and 100")
        elif value <= 0:
            raise TriggerError("A price must be above zero")
        return {"symbol": symbol, "op": op, "value": value}

    def sources(self, condition):
        return ["market"]

    def holds(self, condition, quote):
        price, change, op, value = quote.get("price"), quote.get("change"), condition["op"], condition["value"]
        if op in ("below", "above"):
            if not isinstance(price, (int, float)):
                return None
            return price < value if op == "below" else price > value
        if not isinstance(change, (int, float)):
            return None
        return {"up": change >= value, "down": change <= -value, "move": abs(change) >= value}[op]

    def match(self, condition, event):
        if event.get("type") != "quote" or event.get("symbol") != condition["symbol"]:
            return None
        if not self.holds(condition, event):
            return None
        return {"symbol": condition["symbol"], "price": event.get("price"), "change": event.get("change"),
                "open": event.get("open")}

    def describe(self, condition):
        unit = _price_text(condition["value"]) if condition["op"] in ("below", "above") else f"{condition['value']:g}% in a day"
        return f"{condition['symbol']} {OPS[condition['op']]} {unit}"


class MessageKind(Kind):
    name = "message"

    def validate(self, args, store=None):
        user = " ".join(str(args.get("user") or "").split())[:64]
        if not user:
            raise TriggerError("A message trigger needs the user: a Discord id, username or shown name")
        channel = " ".join(str(args.get("channel") or "").split())[:100].lstrip("#")
        return {"user": user, "channel": channel}

    def sources(self, condition):
        return ["relay"]

    def match(self, condition, event):
        if event.get("type") != "text" or event.get("source") != "relay":
            return None
        if not (_who_matches(condition["user"], event) and _channel_matches(condition.get("channel"), event)):
            return None
        return {"author": safe_name(event.get("author") or event.get("username")),
                "channel": safe_name(event.get("channel"), 60) if event.get("channel") else "",
                "where": "relay"}

    def describe(self, condition):
        where = f" in #{condition['channel']}" if condition.get("channel") else ""
        return f"a relayed message from {condition['user']}{where}"


class KeywordKind(Kind):
    name = "keyword"

    def validate(self, args, store=None):
        phrase = str(args.get("phrase") or "").strip()
        regex, case = bool(args.get("regex")), bool(args.get("case_sensitive"))
        compile_phrase(phrase, regex, case)
        raw = args.get("sources") or "relay"
        raw = raw.split(",") if isinstance(raw, str) else raw
        sources = sorted({str(s).strip().lower() for s in raw if str(s).strip()})
        sources = ["chat" if s in ("nova", "me", "conversation") else s for s in sources]
        bad = [s for s in sources if s not in TEXT_SOURCES]
        if bad or not sources:
            raise TriggerError(f"sources for a keyword trigger are any of: {', '.join(TEXT_SOURCES)}")
        user = " ".join(str(args.get("user") or "").split())[:64]
        channel = " ".join(str(args.get("channel") or "").split())[:100].lstrip("#")
        return {"phrase": phrase, "regex": regex, "case": case, "sources": sources, "user": user, "channel": channel}

    def sources(self, condition):
        return list(condition["sources"])

    def match(self, condition, event):
        if event.get("type") != "text" or event.get("source") not in condition["sources"]:
            return None
        if event.get("source") == "relay" and not (
                _who_matches(condition.get("user"), event) and _channel_matches(condition.get("channel"), event)):
            return None
        pattern = compile_phrase(condition["phrase"], condition["regex"], condition["case"])
        if not pattern.search(str(event.get("text") or "")[:MAX_TEXT]):
            return None
        facts = {"where": event["source"]}
        if event["source"] == "relay":
            facts.update(author=safe_name(event.get("author") or event.get("username")),
                         channel=safe_name(event.get("channel"), 60) if event.get("channel") else "")
        return facts

    def describe(self, condition):
        how = "pattern" if condition["regex"] else "phrase"
        return f"the {how} \"{condition['phrase']}\" in {', '.join(condition['sources'])}"


GAMES = ("minecraft", "hytale")
_PLAYER = re.compile(r"[A-Za-z0-9_.\-]{1,32}")
DEFAULT_MIN_OFFLINE = 600


class PresenceKind(Kind):
    """A player logging in to Minecraft (the ZenithProxy bots' view) and/or Hytale (Orbi's
    instances). Fires on the offline-to-online change, only when the player had been away at least
    min_offline seconds (a quick reconnect is not a login)."""
    name = "presence"

    def validate(self, args, store=None):
        player = str(args.get("player") or args.get("user") or "").strip().lstrip("@")
        if not _PLAYER.fullmatch(player):
            raise TriggerError("A presence trigger needs the player's in-game name (letters, digits, _ . -, up to 32)")
        raw = args.get("games") or "both"
        raw = raw.split(",") if isinstance(raw, str) else raw
        games = set()
        for g in raw:
            g = str(g).strip().lower()
            if g in ("both", "all", "any", "either"):
                games |= set(GAMES)
            elif g in ("minecraft", "mc", "noo", "zenith", "2b2t"):
                games.add("minecraft")
            elif g in ("hytale", "orbi", "meridian"):
                games.add("hytale")
            elif g:
                raise TriggerError("games is minecraft, hytale or both")
        min_offline = _duration(args.get("min_offline"), DEFAULT_MIN_OFFLINE)
        if not 0 <= min_offline <= 7 * 86400:
            raise TriggerError("min_offline is between 0 and 7 days")
        return {"player": player, "games": sorted(games or GAMES), "min_offline": min_offline}

    def sources(self, condition):
        return ["presence"]

    def match(self, condition, event):
        if event.get("type") != "presence" or event.get("game") not in condition["games"]:
            return None
        if str(event.get("name") or "").casefold() != condition["player"].casefold():
            return None
        if float(event.get("offline_for") or 0) < condition["min_offline"]:
            return None
        return {"where": "presence", "game": event["game"], "offline_for": float(event.get("offline_for") or 0),
                "simulated": bool(event.get("simulated"))}

    def describe(self, condition):
        games = " or ".join(g.capitalize() for g in condition["games"])
        return f"{condition['player']} logging in to {games}"


KINDS = {k.name: k for k in (PriceKind(), MessageKind(), KeywordKind(), PresenceKind())}


def register_kind(kind):
    """For a new kind of condition (docs/triggers.md)."""
    KINDS[kind.name] = kind


# ------------------------------------------------------------------ store ----
def _duration(value, default):
    if value in (None, ""):
        return default
    text = str(value).strip().lower()
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(s|sec|secs|seconds?|m|min|mins|minutes?|h|hrs?|hours?)?", text)
    if not match:
        raise TriggerError("cooldown is a number of minutes, or like '90s', '15m', '2h'")
    number, unit = float(match.group(1)), (match.group(2) or "m")[0]
    return int(number * {"s": 1, "m": 60, "h": 3600}[unit])


def _action(args, previous=None):
    action = dict(previous or {"kind": "announce", "say": "", "deliver": "auto"})
    if "say" in args and args.get("say") is not None:
        action["say"] = _plain(args.get("say"))[:300]
    if args.get("deliver"):
        deliver = str(args["deliver"]).strip().lower()
        if deliver not in DELIVER:
            raise TriggerError(f"deliver is one of: {', '.join(DELIVER)}")
        action["deliver"] = deliver
    then = str(args.get("then") or "").strip().lower()
    if args.get("steps") not in (None, "", []) and then in ("", "chain", "steps"):
        then = "chain"
    if then in ("none", "announce", "nothing"):
        action.update(kind="announce")
        for k in ("project", "prompt", "routine", "auto_run", "steps", "timeout"):
            action.pop(k, None)
    elif then == "chain":
        try:
            steps = chains.parse_steps(args.get("steps") if args.get("steps") not in (None, "") else action.get("steps"))
        except chains.ChainError as e:
            raise TriggerError(str(e)) from None
        timeout = _duration(args.get("timeout"), action.get("timeout") or chains.DEFAULT_TIMEOUT)
        if not 60 <= timeout <= chains.MAX_TIMEOUT:
            raise TriggerError("timeout (the whole follow-up's time limit) is between 1 minute and 24 hours")
        auto = bool(args.get("auto_run")) if "auto_run" in args else bool(action.get("auto_run"))
        action.update(kind="chain", steps=steps, timeout=timeout, auto_run=auto)
        for k in ("project", "prompt", "routine"):
            action.pop(k, None)
    elif then == "t3":
        project, prompt = _plain(args.get("project") or action.get("project")), str(args.get("prompt") or action.get("prompt") or "").strip()
        if not project or not prompt:
            raise TriggerError("then=t3 needs project and prompt (the full request for the agent)")
        if len(prompt) > 4000:
            raise TriggerError("Keep the prompt under 4,000 characters")
        action.update(kind="t3", project=project[:120], prompt=prompt, auto_run=bool(args.get("auto_run")))
        action.pop("routine", None), action.pop("steps", None), action.pop("timeout", None)
    elif then == "routine":
        routine = _plain(args.get("routine") or action.get("routine"))
        if not routine:
            raise TriggerError("then=routine needs the routine's name")
        action.update(kind="routine", routine=routine[:80], auto_run=False)   # never unattended
        action.pop("project", None), action.pop("prompt", None), action.pop("steps", None), action.pop("timeout", None)
    elif then:
        raise TriggerError("then is one of: none, t3, routine, chain")
    elif "auto_run" in args and action.get("kind") in ("t3", "chain"):
        action["auto_run"] = bool(args.get("auto_run"))
    return action


class Triggers:
    def __init__(self, data_dir):
        self.store = DocStore(Path(data_dir), "triggers")
        self.lock = threading.Lock()   # the tool runs in worker threads, the engine on the loop

    def list(self):
        return sorted((body for _, body in self.store.all()), key=lambda t: t.get("created") or 0)

    def get(self, key):
        key = str(key or "").strip()
        found = self.store.get(key)
        if found is None and key:
            named = [t for t in self.list() if t["name"].casefold() == key.casefold()]
            if not named:
                named = [t for t in self.list() if key.casefold() in t["name"].casefold()]
            found = named[0] if len(named) == 1 else None
            if len(named) > 1:
                raise TriggerError(f"Several triggers match '{key}': " + ", ".join(f"{t['name']} ({t['id']})" for t in named))
        if found is None:
            raise TriggerError(f"No trigger '{key}'")
        return found

    def put(self, trigger):
        trigger["updated"] = time.time()
        self.store.put(trigger["id"], trigger, trigger["updated"])
        return trigger

    def add(self, args):
        kind = str(args.get("type") or args.get("kind") or "").strip().lower()
        if kind not in KINDS:
            raise TriggerError(f"type is one of: {', '.join(KINDS)}")
        condition = KINDS[kind].validate(args, self)
        name = _plain(args.get("name"))[:80] or KINDS[kind].describe(condition)[:80]
        with self.lock:
            existing = self.list()
            if len(existing) >= MAX_TRIGGERS:
                raise TriggerError(f"There are already {MAX_TRIGGERS} triggers; delete one first")
            if any(t["name"].casefold() == name.casefold() for t in existing):
                raise TriggerError(f"There is already a trigger called '{name}'")
            cooldown = max(MIN_COOLDOWN, _duration(args.get("cooldown"), DEFAULT_COOLDOWN.get(kind, 300)))
            trigger = dict(
                id=uuid.uuid4().hex[:8], name=name, kind=kind, sources=KINDS[kind].sources(condition),
                condition=condition, action=_action(args), repeat=bool(args.get("repeat")), cooldown=cooldown,
                created=time.time(), last_fired=None, fires=0, enabled=True, armed=True, held=0, recent=[],
                history=[], pending=None)
            return self.put(trigger)

    def edit(self, key, args):
        with self.lock:
            trigger = self.get(key)
            kind = KINDS[trigger["kind"]]
            fields = {k: v for k, v in args.items() if v not in (None, "")}
            changing = {"symbol", "op", "value", "user", "channel", "phrase", "regex", "case_sensitive", "sources",
                        "player", "games", "min_offline"}
            if changing & set(fields):
                merged = dict(_condition_args(trigger), **fields)
                trigger["condition"] = kind.validate(merged, self)
                trigger["sources"] = kind.sources(trigger["condition"])
                trigger["armed"] = True
            if fields.get("name"):
                name = _plain(fields["name"])[:80]
                if any(t["name"].casefold() == name.casefold() and t["id"] != trigger["id"] for t in self.list()):
                    raise TriggerError(f"There is already a trigger called '{name}'")
                trigger["name"] = name
            if "repeat" in fields:
                trigger["repeat"] = bool(fields["repeat"])
            if "cooldown" in fields:
                trigger["cooldown"] = max(MIN_COOLDOWN, _duration(fields["cooldown"], trigger["cooldown"]))
            trigger["action"] = _action(args, trigger.get("action"))
            return self.put(trigger)

    def set_enabled(self, key, on):
        with self.lock:
            trigger = self.get(key)
            trigger.update(enabled=bool(on), armed=True if on else trigger.get("armed", True))
            return self.put(trigger)

    def delete(self, key):
        with self.lock:
            trigger = self.get(key)
            self.store.delete(trigger["id"])
            return trigger


def _condition_args(trigger):
    c = dict(trigger["condition"])
    if "case" in c:
        c["case_sensitive"] = c.pop("case")
    return c


# ------------------------------------------------------------------ wording ----
def describe(trigger):
    return KINDS[trigger["kind"]].describe(trigger["condition"])


def _when(stamp):
    return time.strftime("%a %H:%M", time.localtime(stamp)) if stamp else "never"


def line(trigger):
    """One line about a trigger for her tool results: owner-written text and numbers only."""
    a = trigger.get("action") or {}
    then = {"t3": f"; then a T3 thread in {a.get('project')}" + (" (runs by itself)" if a.get("auto_run") else " (offered)"),
            "routine": f"; then offers routine {a.get('routine')}",
            "chain": f"; then {chains.describe_steps(a.get('steps') or [], a.get('auto_run'))}"
                     f" (time limit {chains._minutes(a.get('timeout') or chains.DEFAULT_TIMEOUT)})"}.get(a.get("kind"), "")
    state = "on" if trigger["enabled"] else ("done" if not trigger["repeat"] and trigger.get("fires") else "paused")
    return (f"{trigger['id']} \"{trigger['name']}\": {describe(trigger)}; {state}; "
            f"{'repeats' if trigger['repeat'] else 'once'}, cooldown {trigger['cooldown'] // 60 or 1} min; "
            f"fired {trigger.get('fires', 0)} times, last {_when(trigger.get('last_fired'))}; "
            f"delivers {a.get('deliver', 'auto')}{then}")


def facts_text(trigger, facts):
    """What happened, in words safe to speak: numbers and safe_name()d names only."""
    kind = trigger["kind"]
    if kind == "price":
        c = trigger["condition"]
        bits = []
        if isinstance(facts.get("price"), (int, float)):
            bits.append(f"{c['symbol']} is at {_price_text(facts['price'])}")
        if isinstance(facts.get("change"), (int, float)):
            bits.append(f"{facts['change']:+.2f}% today")
        target = (f"the line was {_price_text(c['value'])}" if c["op"] in ("below", "above")
                  else f"the line was {c['value']:g}% in a day")
        closed = "" if facts.get("open", True) else ", its market is closed"
        return ", ".join(bits) + f" ({target}{closed})"
    where = facts.get("where")
    if where == "presence":
        away = _away(facts.get("offline_for"))
        sim = " (a simulated join, for a test)" if facts.get("simulated") else ""
        return f"{trigger['condition']['player']} logged in to {str(facts.get('game') or '').capitalize()}{away}{sim}"
    if where == "relay":
        place = f" in #{facts['channel']}" if facts.get("channel") else ""
        what = "a relayed message" if kind == "message" else f"\"{trigger['condition']['phrase']}\" in a relayed message"
        return f"{what} from {facts.get('author', 'someone')}{place}"
    if where == "news":
        return f"\"{trigger['condition']['phrase']}\" came up in a NewsMap headline"
    if where == "chat":
        return f"\"{trigger['condition']['phrase']}\" came up in what you said to me"
    return "its condition was met"


def _away(seconds):
    try:
        seconds = float(seconds)
    except (TypeError, ValueError):
        return ""
    if seconds >= 2 * 86400:
        return f", away {seconds / 86400:.0f} days or more"
    if seconds >= 3600:
        return f", away {seconds / 3600:.0f} h or more"
    return f", away {max(1, round(seconds / 60))} min or more"


def facts_brief(trigger, facts):
    """What happened, for her tool results, the fire history and a T3 prompt: no names from outside."""
    if trigger["kind"] in ("price", "presence"):
        return facts_text(trigger, facts)   # numbers and the owner's own words only
    return {"relay": "a relayed message matched", "news": "a NewsMap headline matched",
            "chat": "your own message matched"}.get(facts.get("where"), "its condition was met")


def announcement(fire):
    """The sentence she says or posts when a trigger fires. Owner-written words, numbers and
    safe names only: never the text of a message or headline."""
    t = fire["trigger"]
    text = f"Trigger \"{t['name']}\": {fire['facts_text']}."
    say = (t.get("action") or {}).get("say")
    if say:
        text += f" {say}"
    if fire.get("test"):
        text = "Test of " + text[0].lower() + text[1:]
    action = t.get("action") or {}
    if action.get("kind") == "t3" and not fire.get("test"):
        text += (f" Started a T3 thread in {action['project']}." if action.get("auto_run") and fire.get("ran")
                 else f" I can start the T3 job in {action['project']} when you say so.")
    elif action.get("kind") == "routine" and not fire.get("test"):
        text += f" I can run the routine {action['routine']} when you say so."
    elif action.get("kind") == "chain" and not fire.get("test"):
        text += (" Its follow-up has started." if fire.get("chain") else
                 f" Its follow-up could not start: {fire.get('chain_error') or 'unknown'}." if fire.get("chain_error") else "")
    return text


def nudge(text):
    """The note her model is given to say it (a nudge turn: no tools, never stored)."""
    return ("(One of the user's triggers has just fired. Tell them now in one or two plain sentences, no "
            f"emojis and nothing else: {text} Do not mention this note.)")


# ------------------------------------------------------------------ log ----
class FireLog:
    def __init__(self, data_dir):
        self.folder = Path(data_dir) / "triggers"

    def write(self, entry):
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            day = datetime.now().strftime("%Y-%m-%d")
            with open(self.folder / f"fires-{day}.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps(dict(entry, at=entry.get("at") or time.time()), ensure_ascii=False) + "\n")
            gzip_old(self.folder, exts=(".jsonl",))
        except OSError as e:
            print(time.strftime("%H:%M:%S"), f"[triggers] could not write the fire log: {e}", flush=True)

    def read(self, day=None):
        day = day or datetime.now().strftime("%Y-%m-%d")
        try:
            return [json.loads(l) for l in (self.folder / f"fires-{day}.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
        except (OSError, ValueError):
            return []


# ------------------------------------------------------------------ engine ----
class Engine:
    """Decides what fires. deliver(fire) is awaited for each fire (plugins/triggers.py)."""

    def __init__(self, store, log, deliver, max_per_hour=MAX_FIRES_PER_HOUR, clock=time.time):
        self.store, self.log, self.deliver, self.clock = store, log, deliver, clock
        self.max_per_hour = max_per_hour
        self.fired = []          # times of every fire in the last hour, all triggers
        self.capped_note = 0     # when the "held back" line was last logged

    def fires_last_hour(self, now=None):
        """Fires in the last hour, all triggers, from what the store keeps (so a restart does not reset
        the cap), or from memory when that is more."""
        now = self.clock() if now is None else now
        kept = sum(len([t for t in (x.get("recent") or []) if now - t < 3600]) for x in self.store.list())
        return max(kept, len([t for t in self.fired if now - t < 3600]))

    def wanted_sources(self):
        return {s for t in self.store.list() if t["enabled"] for s in t["sources"]}

    def wanted_symbols(self):
        return {t["condition"]["symbol"] for t in self.store.list() if t["enabled"] and t["kind"] == "price"}

    def wanted_games(self):
        return {g for t in self.store.list() if t["enabled"] and t["kind"] == "presence" for g in t["condition"]["games"]}

    async def take(self, events):
        """Run a batch of events (one poll, or pushed ones) against every enabled trigger."""
        now = self.clock()
        out = []
        for trigger in self.store.list():
            if not trigger["enabled"]:
                continue
            kind = KINDS.get(trigger["kind"])
            if kind is None:
                continue
            if kind.level:
                fire = await self._level(trigger, kind, events, now)
                if fire:
                    out.append(fire)
                continue
            for event in events:
                if event.get("type") == "text" and event.get("at") and now - event["at"] > MAX_AGE:
                    continue
                facts = kind.match(trigger["condition"], event)
                if facts is None:
                    continue
                fire = await self._fire(trigger, facts, event, now)
                if fire:
                    out.append(fire)
                trigger = self.store.get(trigger["id"]) or trigger
                if not trigger["enabled"]:
                    break
        return out

    async def _level(self, trigger, kind, events, now):
        quotes = [e for e in events if e.get("type") == "quote" and e.get("symbol") == trigger["condition"]["symbol"]]
        if not quotes:
            return None
        quote = quotes[-1]
        holds = kind.holds(trigger["condition"], quote)
        if holds is None:
            return None
        if not holds:
            if not trigger.get("armed", True):
                with self.store.lock:
                    current = self.store.store.get(trigger["id"])
                    if current:
                        current["armed"] = True
                        self.store.put(current)
            return None
        if not trigger.get("armed", True):
            return None
        return await self._fire(trigger, kind.match(trigger["condition"], quote), quote, now)

    def _blocked(self, trigger, now):
        if trigger.get("last_fired") and now - trigger["last_fired"] < trigger["cooldown"]:
            return "cooldown"
        if len([t for t in trigger.get("recent") or [] if now - t < 3600]) >= MAX_PER_TRIGGER_HOUR:
            return "trigger_rate"
        self.fired = [t for t in self.fired if now - t < 3600]
        if self.fires_last_hour(now) >= self.max_per_hour:
            return "global_rate"
        return None

    async def _fire(self, trigger, facts, event, now):
        with self.store.lock:
            current = self.store.store.get(trigger["id"])
            if not current or not current["enabled"]:
                return None
            why = self._blocked(current, now)
            if why:
                current["held"] = current.get("held", 0) + 1
                if KINDS[current["kind"]].level:
                    current["armed"] = False   # this crossing is spent; it re-arms when the condition clears
                self.store.put(current)
                if why != "cooldown" or now - self.capped_note > 300:
                    self.capped_note = now
                    self.log.write(dict(id=current["id"], name=current["name"], kind=current["kind"], outcome=why,
                                        facts=facts_text(current, facts)))
                return None
            current.update(last_fired=now, fires=current.get("fires", 0) + 1, armed=False,
                           recent=[t for t in (current.get("recent") or []) if now - t < 3600] + [now])
            if not current["repeat"]:
                current["enabled"] = False
            said, brief = facts_text(current, facts), facts_brief(current, facts)
            current["history"] = ([dict(at=now, facts=brief)] + list(current.get("history") or []))[:KEEP_FIRES]
            action = current.get("action") or {}
            if action.get("kind") in ("t3", "routine") and not action.get("auto_run"):
                current["pending"] = dict(at=now, facts=brief)
            self.store.put(current)
            self.fired.append(now)
        fire = dict(trigger=current, facts=facts, facts_text=said, at=now, simulated=bool(event.get("simulated")),
                    quote=excerpt(event.get("text")) if event.get("type") == "text" and event.get("source") != "chat" else "")
        try:
            outcome = await self.deliver(fire)
        except Exception as e:   # a failed delivery is logged, never retried into a flood
            outcome = f"delivery failed: {type(e).__name__}: {e}"
        self.log.write(dict(id=current["id"], name=current["name"], kind=current["kind"], outcome="fired",
                            facts=said, source=event.get("source"), delivered=outcome,
                            simulated=bool(event.get("simulated")) or None, chain=fire.get("chain")))
        return fire


_WATCH = re.compile(
    r"\b(tell|let|alert|notify|ping|warn|dm|message|text)\s+me\s+(know\s+)?(when|if|whenever|the next time|"
    r"once|as soon as|every time)\b|\b(price alert|triggers?)\b|"
    r"\b(when|whenever|if|once)\b[^.?!]{0,60}\b(drops?|falls?|rises?|goes|crosses|hits|reaches|moves?|posts?|"
    r"says|mentions?|shows up|comes up|logs? (?:in|on)|joins?|gets? on)\b", re.I)


def hint(text):
    """A line for the turn's context when a message asks to be told when something happens:
    trigger_manage waits on demand, and the chat model otherwise answers with a promise to watch."""
    if not _WATCH.search(str(text or "")[:2000]):
        return ""
    return ("If this asks you to tell the user when something happens (a price crossing a line or moving a "
            "percent, a relayed Discord message from someone, a phrase turning up in relays, the news or their "
            "messages, a player logging in to Minecraft or Hytale), that is trigger_manage (find_tools shows its arguments, use_tool runs it); never just "
            "promise to watch. A plain 'remind me at a time' is reminders.")
