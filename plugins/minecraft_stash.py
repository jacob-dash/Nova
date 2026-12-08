"""The Minecraft stash that Zenith's bot keeps: shulker boxes indexed in one area, handed out
on order into a withdrawal chest and put back on "return all". Nova reads each stash, answers
what it holds (stock, kits), places withdrawals, follows and cancels orders, and returns the
withdrawal chest, like the Stash page of Zenith Panel.

It talks to each ZenithProxy instance's own management API (GET /api/v1/stash and the POSTs
beside it, docs/management-api.md in the Zenith repo) on loopback, with the instance's bearer
token from Zenith Panel's instances.json: the same file and token the panel itself and the
Discord bridge's !tpsmc use. The panel's sign-in is not touched.

Never shown: where the stash is. The snapshot has the area's center, the withdrawal chest and
every container's position; nothing here repeats them, and coordinates the bot puts in a note
or an error are hidden too. A kit or a box is named by a short code made from its contents,
and the code is turned back into the box's slot only in the order sent to the bot.

Orders come from here, the panel and the instance's console only; the bot takes none from chat.

In config.json, optional:
    zenith_instances    Zenith Panel's instances.json (default: next to its control folder,
                        DISCORD_MC_LINK from the Discord bridge's settings, else
                        Desktop\\Zenith\\panel\\data\\instances.json)
"""
import asyncio
import hashlib
import json
import os
import re
import time
from contextlib import suppress
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from app import toolkit

SECONDS = 5
MAX_COUNT = 1000
MAX_ITEM = 100
MAX_LINES = 40
BY = "nova"
VIEWS = ("overview", "stock", "kits", "orders", "ledger")
# three whole numbers in a row, as a position is written in notes and errors
POSITION = re.compile(r"-?\d+(?:\s*,\s*|\s+)-?\d+(?:\s*,\s*|\s+)-?\d+")
KIT = re.compile(r"kit-[0-9a-f]{8}")


class StashError(Exception):
    """Something the model can be told as it is."""


def _discord_env(ctx, key):
    env = Path(ctx.cfg.get("discord_env") or Path(os.environ.get("LOCALAPPDATA", "")) / "waifu" / "discord.env")
    with suppress(OSError):
        for line in env.read_text(encoding="utf-8-sig", errors="replace").splitlines():
            k, _, value = line.partition("=")
            if k.strip() == key and value.strip().strip("\"'"):
                return value.strip().strip("\"'")
    return ""


def _instances_file(ctx):
    file = str(ctx.cfg.get("zenith_instances") or os.environ.get("ZENITH_INSTANCES") or "").strip()
    if file:
        return Path(file)
    control = str(ctx.cfg.get("zenith_control") or os.environ.get("ZENITH_CONTROL") or _discord_env(ctx, "DISCORD_MC_LINK")).strip()
    folder = Path(control) if control else Path.home() / "Desktop" / "Infrastructure" / "Zenith" / "panel" / "data" / "control"
    return folder.parent / "instances.json"


def _instances(ctx):
    """[(id, name, base url, token)] from the panel's list; only loopback http addresses."""
    file = _instances_file(ctx)
    try:
        items = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise StashError(f"Zenith Panel's instance list could not be read ({file}): {e}") from None
    found = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict) or not item.get("id") or not item.get("token"):
            continue
        if item.get("kind") == "remote" and item.get("url"):
            base = str(item["url"]).rstrip("/")
        elif isinstance(item.get("port"), int) and 0 < item["port"] < 65536:
            base = f"http://127.0.0.1:{item['port']}"
        else:
            continue
        # the token goes nowhere but this computer
        parts = urlsplit(base)
        if parts.scheme != "http" or parts.hostname not in ("127.0.0.1", "localhost", "::1"):
            continue
        found.append((str(item["id"]), str(item.get("name") or item["id"]), base, str(item["token"])))
    return found


async def _call(http, base, token, method, path, body=None):
    """The instance's JSON answer; None for a 404 (no stash, or an older build)."""
    try:
        r = await http.request(method, base + path, headers={"Authorization": f"Bearer {token}"}, json=body)
    except httpx.HTTPError as e:
        raise StashError(f"not reachable ({type(e).__name__})") from None
    if r.status_code == 404:
        return None
    if r.status_code >= 400:
        raise StashError(f"answered HTTP {r.status_code}")
    try:
        return r.json()
    except ValueError:
        raise StashError("gave an answer that is not JSON") from None


async def _stashes(ctx):
    """(stashes, notes): every instance's snapshot with id and instance added, and a line for
    each instance that did not answer."""
    instances = _instances(ctx)

    async def one(http, inst):
        iid, name, base, token = inst
        try:
            snap = await _call(http, base, token, "GET", "/api/v1/stash")
        except StashError as e:
            return None, f"{name}: {e} (not running?)"
        if not isinstance(snap, dict):
            return None, None
        snap["id"], snap["instance"] = iid, name
        return snap, None

    async with httpx.AsyncClient(timeout=SECONDS, follow_redirects=False, trust_env=False) as http:
        results = await asyncio.gather(*(one(http, inst) for inst in instances))
    stashes = [s for s, _ in results if s]
    stashes.sort(key=lambda s: (not s.get("enabled"), str(s.get("name") or s["instance"]).lower()))
    return stashes, [n for _, n in results if n]


def _pick(stashes, want):
    """The stash asked for by its name or its instance's name or id; the only one when not."""
    want = str(want or "").strip().lower()
    if want:
        # an instance is one; a stash's own name may be on several
        hits = [s for s in stashes if want in (s["instance"].lower(), s["id"].lower())]
        hits = hits or [s for s in stashes if want == str(s.get("name") or "").lower()]
        if not hits:
            raise StashError(f"No stash called {want}. There are: {', '.join(_label(s) for s in stashes) or 'none'}.")
        if len(hits) > 1:
            raise StashError(f"Several stashes are called {want}; say which instance: {', '.join(_label(s) for s in hits)}.")
        return hits[0]
    if not stashes:
        raise StashError("No Zenith instance with a stash is running.")
    open_ = [s for s in stashes if s.get("enabled")]
    if len(stashes) == 1 or len(open_) == 1:
        return open_[0] if open_ else stashes[0]
    raise StashError(f"There are several stashes; say which: {', '.join(_label(s) for s in stashes)}.")


def _label(s):
    name = str(s.get("name") or "")
    return f"{name} ({s['instance']})" if name and name != s["instance"] else s["instance"]


def _hide(text):
    return POSITION.sub("(position hidden)", str(text or ""))


def _ago(ms):
    if not isinstance(ms, (int, float)) or ms <= 0:
        return ""
    s = max(0, time.time() - ms / 1000)
    if s < 90:
        return "just now"
    if s < 5400:
        return f"{round(s / 60)} min ago"
    if s < 129600:
        return f"{round(s / 3600)} h ago"
    return f"{round(s / 86400)} days ago"


# ---- what the boxes hold --------------------------------------------------------------------

def _boxes(snap):
    """Every shulker box in the stash's containers, with where it lies kept apart (only for
    orders): [(where, box)] where where is (x, y, z, slot)."""
    out = []
    for c in snap.get("containers") or []:
        if not isinstance(c, dict):
            continue
        for slot in c.get("slots") or []:
            if isinstance(slot, dict) and "shulker_box" in str(slot.get("id", "")):
                out.append(((c.get("x"), c.get("y"), c.get("z"), slot.get("slot")), slot))
    return out


def _inner_key(item):
    """An item in a box without its slot, so that copies of a kit compare the same."""
    return json.dumps({k: v for k, v in item.items() if k != "slot"}, sort_keys=True, separators=(",", ":"))


def _kit_code(box):
    contents = sorted(_inner_key(i) for i in box.get("contents") or [] if isinstance(i, dict))
    key = json.dumps([box.get("id"), box.get("name"), contents], separators=(",", ":"))
    return "kit-" + hashlib.sha1(key.encode()).hexdigest()[:8]


def _kits(snap):
    """{code: {"box": one box, "where": [slots], "copies": n}}, most copies first."""
    kits = {}
    for where, box in _boxes(snap):
        kit = kits.setdefault(_kit_code(box), {"box": box, "where": []})
        kit["where"].append(where)
    for kit in kits.values():
        kit["copies"] = len(kit["where"])
    return dict(sorted(kits.items(), key=lambda kv: (-kv[1]["copies"], _box_title(kv[1]["box"]).lower())))


def _words_match(words, item_id, name):
    item_id = str(item_id or "").replace("_", " ")
    name = str(name or "").lower()
    return all(w in item_id or (name and w in name) for w in words)


def _query(text, snap):
    """Zenith's own reading of what to look for: one word that is an item key is that item,
    anything else is words that must all be in the key or the custom name."""
    lower = text.strip().lower()
    key = lower.removeprefix("minecraft:")
    if key and " " not in key:
        ids = {str(i.get("id")) for _, b in _boxes(snap) for i in [b, *(b.get("contents") or [])] if isinstance(i, dict)}
        if key in ids:
            return ("exact", key)
    return ("words", [w.replace("_", " ") for w in lower.split()])


def _item_matches(q, item):
    kind, want = q
    if kind == "exact":
        return item.get("id") == want
    return _words_match(want, item.get("id"), item.get("name"))


def _box_matches(q, box):
    """As `stash stock`: a box answers to its own key or name, or to anything it holds."""
    return _item_matches(q, box) or any(_item_matches(q, i) for i in box.get("contents") or [] if isinstance(i, dict))


def _box_title(box):
    return str(box.get("name") or str(box.get("id", "box")).replace("_", " "))


def _item_text(item):
    text = f"{item.get('count', 1)} {str(item.get('id', '?')).replace('_', ' ')}"
    if item.get("name"):
        text += f' "{item["name"]}"'
    if item.get("ench"):
        text += " (" + ", ".join(f"{str(e[0]).replace('_', ' ')} {e[1]}" for e in item["ench"] if isinstance(e, list) and len(e) == 2) + ")"
    if item.get("potion"):
        text += f" ({str(item['potion']).replace('_', ' ')})"
    return text


def _contents_text(box, limit=8):
    """What a box holds, alike items added up."""
    totals = {}
    for i in box.get("contents") or []:
        if isinstance(i, dict):
            key = _item_text({**i, "count": 0}).split(" ", 1)[1]
            totals[key] = totals.get(key, 0) + int(i.get("count") or 1)
    if not totals:
        return "empty"
    parts = [f"{n} {what}" for what, n in sorted(totals.items(), key=lambda kv: -kv[1])]
    return ", ".join(parts[:limit]) + (f", and {len(parts) - limit} more kinds" if len(parts) > limit else "")


def _describe_query(q):
    if not isinstance(q, dict):
        return "?"
    if q.get("by") == "exact":
        return str(q.get("id", "?")).replace("_", " ")
    if q.get("by") == "words":
        return " ".join(map(str, q.get("words") or []))
    if q.get("by") == "slot":
        return "one particular box"
    if q.get("by") == "like":
        return "kit " + str(q.get("name") or str(q.get("id", "box")).replace("_", " "))
    return "?"


def _order_text(o):
    count = o.get("count", 1)
    delivered = o.get("delivered") or 0
    text = f"#{o.get('id')} {count} box{'es' if count != 1 else ''} of {_describe_query(o.get('query'))}: {o.get('state', '?')}"
    if count > 1 or delivered:
        text += f", {delivered}/{count} in the chest"
    note = _hide(o.get("note"))
    if note and note != o.get("state"):
        text += f" ({note})"
    who = f"{o.get('via', '?')}" + (f" by {o['by']}" if o.get("by") else "")
    when = _ago(o.get("updated") or o.get("created"))
    return text + f" [{who}{', ' + when if when else ''}]"


def _chest_text(snap):
    if not snap.get("chest"):
        return "no withdrawal chest set (orders are refused until one is)"
    room = snap.get("chest_room")
    if not isinstance(room, dict) or not room.get("total"):
        return "withdrawal chest set, not opened by the bot since"
    used, total = room.get("used", 0), room["total"]
    seen = _ago(room.get("seen"))
    return f"withdrawal chest {used}/{total} slots used ({total - used} free{', seen ' + seen if seen else ''})"


def _teller_text(snap):
    t = snap.get("teller") or {}
    state = str(t.get("state") or "idle")
    text = f"bot {state}"
    if t.get("order") is not None:
        text += f" on order #{t['order']}"
    if t.get("left") is not None:
        text += f", {t['left']} left this trip"
    if state == "returning" and t.get("moved") is not None:
        text += f", {t['moved']} stacks put away so far"
    return text


# ---- the views ------------------------------------------------------------------------------

def _overview(snap):
    if snap.get("error"):
        return f"{_label(snap)}: {snap['error']}"
    boxes = _boxes(snap)
    kits = _kits(snap)
    waiting = [o for o in snap.get("orders") or [] if isinstance(o, dict)]
    world = str(snap.get("world") or "").split("/")
    lines = [
        f"{_label(snap)}: {'open' if snap.get('enabled') else 'closed'}, account {snap.get('account') or '?'}"
        + (f", {world[0]}" if world[0] else "") + (f" ({world[1]})" if len(world) > 1 else ""),
        f"  {_teller_text(snap)}; {len(boxes)} shulker boxes in {len(snap.get('containers') or [])} containers, "
        f"{sum(1 for k in kits.values() if k['copies'] > 1)} kits; {len(waiting)} order{'s' if len(waiting) != 1 else ''} open",
        f"  {_chest_text(snap)}",
    ]
    lines += [f"  {_order_text(o)}" for o in waiting[:5]]
    return "\n".join(lines)


def _stock(snap, item):
    q = _query(item, snap)
    boxes = [(w, b) for w, b in _boxes(snap) if _box_matches(q, b)]
    inside = sum(int(i.get("count") or 1) for _, b in boxes for i in b.get("contents") or [] if isinstance(i, dict) and _item_matches(q, i))
    what = q[1].replace("_", " ") if q[0] == "exact" else " ".join(q[1])
    if not boxes:
        return f"{_label(snap)}: no shulker box holds {what}."
    out = [f"{_label(snap)}: {len(boxes)} shulker box{'es' if len(boxes) != 1 else ''} hold {what}"
           + (f", {inside} of it inside them" if inside else " (by the box's own name or kind)") + "."]
    kits = {}
    for _, b in boxes:
        code = _kit_code(b)
        kits.setdefault(code, [b, 0])[1] += 1
    for code, (b, n) in sorted(kits.items(), key=lambda kv: -kv[1][1])[:10]:
        out.append(f"  {code} x{n}: {_box_title(b)} ({_contents_text(b, 5)})")
    if len(kits) > 10:
        out.append(f"  and {len(kits) - 10} other kinds of box")
    return "\n".join(out)


def _kits_view(snap, item):
    kits = _kits(snap)
    if item:
        q = _query(item, snap)
        kits = {c: k for c, k in kits.items() if _box_matches(q, k["box"])}
    many = {c: k for c, k in kits.items() if k["copies"] > 1}
    shown = many or kits
    if not shown:
        return f"{_label(snap)}: no box" + (f" holds {item}." if item else "es are indexed.")
    out = [f"{_label(snap)}: {len(many)} kits (boxes with copies)" + (f" with {item}" if item else "")
           + f", {sum(1 for k in kits.values() if k['copies'] == 1)} one-of-a-kind boxes."]
    if not many:
        out.append("No kits; the boxes there are:")
    for code, k in list(shown.items())[:MAX_LINES]:
        out.append(f"  {code} x{k['copies']}: {_box_title(k['box'])} ({_contents_text(k['box'])})")
    if len(shown) > MAX_LINES:
        out.append(f"  and {len(shown) - MAX_LINES} more (ask with an item to narrow it)")
    return "\n".join(out)


def _orders_view(snap):
    orders = [o for o in snap.get("orders") or [] if isinstance(o, dict)]
    out = [f"{_label(snap)}: {_teller_text(snap)}; {_chest_text(snap)}"]
    out += [f"  {_order_text(o)}" for o in orders] or ["  No orders open."]
    return "\n".join(out)


def _ledger_view(snap, limit):
    ledger = [o for o in snap.get("ledger") or [] if isinstance(o, dict)]
    out = [f"{_label(snap)}: the last {min(limit, len(ledger))} finished orders, newest first"]
    out += [f"  {_order_text(o)}" for o in ledger[:limit]] or ["  None yet."]
    return "\n".join(out)


@toolkit.tool(
    "minecraft_stash",
    "The Minecraft stash run by Zenith's stash bot: shulker boxes it has indexed, handed out "
    "into a withdrawal chest on order. Read-only. view: 'overview' (default; every stash: open "
    "or closed, the bot's state, how many boxes, open orders, how full the withdrawal chest is), "
    "'stock' with item (how many boxes hold it and how much is inside, as 'stash stock'), "
    "'kits' (boxes with identical copies, each with a kit code; item narrows it), 'orders' (the "
    "queue with progress), 'ledger' (finished orders, newest first).",
    params={
        "view": ("string", "overview, stock, kits, orders or ledger."),
        "item": ("string", "For stock and kits: an item key (totem_of_undying) or words (golden apple)."),
        "stash": ("string", "Which stash (its name or its instance's), when there are several."),
        "limit": ("integer", "For ledger: how many (default 10, up to 50)."),
    },
    approval="safe",
    keywords=["stash", "shulker", "kit", "kits", "withdraw", "withdrawal", "zenith", "minecraft", "stock"],
    guide="Questions about the Minecraft stash (what it holds, kits, orders, the withdrawal chest) "
    "go to minecraft_stash; withdrawals, cancelling and returning the chest to "
    "minecraft_stash_order. Never say or guess where the stash or its withdrawal chest is: the "
    "tools leave positions out on purpose so screen sharing cannot leak them.",
)
async def minecraft_stash(args, ctx):
    view = str(args.get("view") or "overview").strip().lower()
    if view not in VIEWS:
        return f"The view is one of: {', '.join(VIEWS)}."
    item = str(args.get("item") or "").strip()[:MAX_ITEM]
    if view == "stock" and not item:
        return "stock needs an item: a key like totem_of_undying, or words like golden apple."
    try:
        stashes, notes = await _stashes(ctx)
        if view == "overview" and not args.get("stash"):
            if not stashes:
                return "No Zenith instance with a stash is running." + ("\n" + "\n".join(notes) if notes else "")
            return "\n".join([_overview(s) for s in stashes] + notes)
        snap = _pick(stashes, args.get("stash"))
    except StashError as e:
        return str(e)
    if snap.get("error"):
        return f"{_label(snap)}: {snap['error']}"
    if view == "overview":
        return _overview(snap)
    if view == "stock":
        return _stock(snap, item)
    if view == "kits":
        return _kits_view(snap, item)
    if view == "orders":
        return _orders_view(snap)
    limit = args.get("limit") if isinstance(args.get("limit"), int) else 10
    return _ledger_view(snap, max(1, min(50, limit)))


# ---- orders ---------------------------------------------------------------------------------

def _order_risk(args, ctx):
    action = str(args.get("action") or "").strip().lower()
    if action == "withdraw":
        return "The stash bot fetches these shulker boxes and puts them in the withdrawal chest, where anyone at it can take them."
    if action == "return":
        return "The stash bot empties the withdrawal chest back into the stash."
    return None


def _instance_of(ctx, snap):
    for iid, _, base, token in _instances(ctx):
        if iid == snap["id"]:
            return base, token
    raise StashError(f"{snap['instance']} is no longer in Zenith Panel's list.")


async def _post(ctx, snap, path, body):
    base, token = _instance_of(ctx, snap)
    async with httpx.AsyncClient(timeout=SECONDS, follow_redirects=False, trust_env=False) as http:
        return await _call(http, base, token, "POST", path, body)


@toolkit.tool(
    "minecraft_stash_order",
    "Act on the Minecraft stash run by Zenith's stash bot. action 'withdraw': the bot fetches "
    "count shulker boxes (1 to 1000) into the withdrawal chest, either boxes holding item (an "
    "item key or words, as minecraft_stash stock) or copies of a kit (its code from "
    "minecraft_stash kits or stock, like kit-1a2b3c4d). 'cancel' with order: stops an order and "
    "puts back what it took. 'return': the bot empties the withdrawal chest back into the stash. "
    "Follow an order with minecraft_stash view orders.",
    params={
        "action": ("string", "withdraw, cancel or return."),
        "item": ("string", "For withdraw: what the boxes hold, an item key or words."),
        "kit": ("string", "For withdraw instead of item: a kit code, kit-xxxxxxxx."),
        "count": ("integer", "For withdraw: how many boxes, 1 to 1000."),
        "order": ("integer", "For cancel: the order's number."),
        "stash": ("string", "Which stash (its name or its instance's), when there are several."),
    },
    required=["action"],
    approval="ask",
    risk=_order_risk,
    keywords=["stash", "withdraw", "kit", "shulker", "cancel", "return", "zenith", "minecraft"],
)
async def minecraft_stash_order(args, ctx):
    action = str(args.get("action") or "").strip().lower()
    if action not in ("withdraw", "cancel", "return"):
        return "The action is withdraw, cancel or return."
    try:
        stashes, _ = await _stashes(ctx)
        snap = _pick(stashes, args.get("stash"))
        if snap.get("error"):
            return f"{_label(snap)}: {snap['error']}"
        if action == "cancel":
            order = args.get("order")
            if not isinstance(order, int) or order < 1:
                return "cancel needs the order's number (minecraft_stash view orders lists them)."
            answer = await _post(ctx, snap, "/api/v1/stash/cancel", {"id": order, "by": BY})
            if answer is None:
                return f"{_label(snap)}: this instance's Zenith has no stash."
            if answer.get("ok"):
                return f"{_label(snap)}: order #{order} cancelled; what it took goes back."
            return f"{_label(snap)} refused: {_hide(answer.get('error') or 'no reason given')}"
        if action == "return":
            answer = await _post(ctx, snap, "/api/v1/stash/return", {})
            if answer is None:
                return (f"{_label(snap)}: this instance's Zenith cannot return the withdrawal chest yet; "
                        "it needs the newer Zenith build, which the user has to restart it into.")
            if answer.get("ok"):
                return f"{_label(snap)}: the bot is emptying the withdrawal chest into the stash. {_chest_text(snap)}."
            return f"{_label(snap)} refused: {_hide(answer.get('error') or 'no reason given')}"
        # withdraw
        count = args.get("count", 1)
        if not isinstance(count, int) or isinstance(count, bool) or not 1 <= count <= MAX_COUNT:
            return f"count is a whole number of boxes, 1 to {MAX_COUNT}."
        kit = str(args.get("kit") or "").strip().lower()
        item = str(args.get("item") or "").strip()
        if kit:
            if not KIT.fullmatch(kit):
                return "A kit code looks like kit-1a2b3c4d (from minecraft_stash kits)."
            found = _kits(snap).get(kit)
            if not found:
                return f"{_label(snap)} has no kit {kit} now (the index may have changed); look again with minecraft_stash kits."
            if count > found["copies"]:
                return f"{_label(snap)} has {found['copies']} of kit {kit} ({_box_title(found['box'])}); ask for at most that many."
            x, y, z, slot = found["where"][0]
            target = f"like:@{x},{y},{z}:{slot}"
            what = f"kit {_box_title(found['box'])}"
        elif item:
            if len(item) > MAX_ITEM or item.startswith("@") or item.lower().startswith("like:"):
                return f"item is an item key or words, up to {MAX_ITEM} characters; for one kind of box use its kit code."
            target, what = item, item
        else:
            return "withdraw needs an item or a kit code."
        answer = await _post(ctx, snap, "/api/v1/stash/withdraw", {"item": target, "count": count, "by": BY})
        if answer is None:
            return f"{_label(snap)}: this instance's Zenith has no stash."
        if answer.get("ok"):
            return (f"{_label(snap)}: order #{answer.get('id')} placed, {count} box{'es' if count != 1 else ''} of {what} "
                    f"to the withdrawal chest. {_chest_text(snap)}.")
        return f"{_label(snap)} refused: {_hide(answer.get('error') or 'no reason given')}"
    except StashError as e:
        return str(e)
