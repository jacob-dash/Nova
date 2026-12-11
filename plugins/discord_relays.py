"""relays.spherein.space, the user's Discord channel relays (its own project:
Infrastructure/relays-spherein-space, github jacob-dash/relays-spherein-space, runs in k3s).

It watches Discord servers through the user's own accounts and relays messages that match a rule
to the user's relay channels. This tool lets Nova do what the page does for a new account:

    status       accounts, the servers they are in, destinations, rules
    add_account  add a Discord account by its token (kept encrypted by relays; never shown again)
    scan         read a server's channels and newest messages and ask a cheap model (Haiku) which
                 channels or whole categories look worth relaying (under a cent); waits for it
    apply        turn the scan's picks into rules: to named destinations, or a new relay channel
                 for each pick, made by the Utils bot in the relay category

It talks to the automation routes (/auto/v1) of the relays pod on Windows' 127.0.0.1:8880
(hostlink), with the key in data/relays/secrets/automation.key (made by apply-relays.sh). Those
routes refuse anything that came through the gateway, and offer no deletes, token changes or
settings. config.json: "relays_url" and "relays_key_file" override the defaults. The Discord token
goes only to that local address; no answer of this tool repeats it."""
import asyncio
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from app import toolkit

DEFAULT_URL = "http://127.0.0.1:8880"
DEFAULT_KEY = "~/Desktop/Infrastructure/data/relays/secrets/automation.key"
NOT_RUNNING = ("relays did not answer on 127.0.0.1:8880 (k3s Deployment sphere/relays, reached through "
               "hostlink). Check it with: sk -n sphere get pods -l app=relays")
SCAN_WAIT = 170          # seconds a scan call waits before saying it is still running
TOKEN = re.compile(r"[A-Za-z0-9_\-]{20,}\.[A-Za-z0-9_\-]{4,}\.[A-Za-z0-9_\-]{20,}")


class RelaysError(Exception):
    pass


def _base(ctx) -> str:
    raw = str((ctx.cfg or {}).get("relays_url") or DEFAULT_URL).strip().rstrip("/")
    parts = urlsplit(raw)
    if (parts.scheme != "http" or parts.hostname not in ("127.0.0.1", "localhost")
            or parts.username or parts.password or parts.path or parts.query):
        raise RelaysError("relays_url in config.json has to be a local address such as http://127.0.0.1:8880.")
    return raw


def _key(ctx) -> str:
    path = str((ctx.cfg or {}).get("relays_key_file") or DEFAULT_KEY)
    try:
        key = Path(os.path.expandvars(os.path.expanduser(path))).read_text(encoding="utf-8-sig").strip()
    except OSError:
        key = ""
    if len(key) < 32:
        raise RelaysError("The relays automation key could not be read (relays_key_file; apply-relays.sh makes it).")
    return key


async def _call(ctx, method, path, body=None):
    try:
        async with httpx.AsyncClient(timeout=60) as client:
            reply = await client.request(method, _base(ctx) + path, json=body,
                                         headers={"authorization": "Bearer " + _key(ctx)})
    except httpx.TransportError:
        raise RelaysError(NOT_RUNNING) from None
    try:
        data = reply.json()
    except ValueError:
        data = {}
    if reply.status_code >= 400:
        err = data.get("error")
        msg = err.get("message") if isinstance(err, dict) else err
        added = data.get("added") or []
        extra = f" ({len(added)} rules were added before that)" if added else ""
        raise RelaysError(f"{msg or 'relays answered ' + str(reply.status_code)}{extra}")
    return data


def _find_guild(view, server):
    server = str(server or "").strip()
    if not server:
        raise RelaysError("Say which server (its name or id).")
    guilds = view.get("guilds") or []
    exact = [g for g in guilds if g["id"] == server or g["name"].lower() == server.lower()]
    near = exact or [g for g in guilds if server.lower() in g["name"].lower()]
    if len(near) == 1:
        return near[0]
    if not near:
        names = ", ".join(g["name"] for g in guilds) or "none yet"
        raise RelaysError(f"No connected account is in a server called \"{server}\". Servers: {names}.")
    raise RelaysError("Several servers match: " + ", ".join(f"{g['name']} ({g['id']})" for g in near))


def _dest_ids(view, wanted):
    ids = []
    for w in [x.strip() for x in str(wanted or "").split(",") if x.strip()]:
        hit = [d for d in view.get("destinations") or []
               if str(d["id"]) == w or d["name"].lower().lstrip("#") == w.lower().lstrip("#")
               or (d.get("channel") or "").lower() == w.lower().lstrip("#")]
        if not hit:
            names = ", ".join(d["name"] for d in view.get("destinations") or []) or "none"
            raise RelaysError(f"No destination called \"{w}\". Destinations: {names}.")
        ids.append(hit[0]["id"])
    return ids


def _status_text(view):
    lines = []
    for a in view.get("accounts") or []:
        lines.append(f"Account {a['label']} ({a.get('username') or '?'}): {a['state']}, in {a.get('guilds') or 0} servers")
    for g in view.get("guilds") or []:
        lines.append(f"Server {g['name']} ({g['id']}): {g['text_channels']} text channels, {g['categories']} categories")
    for d in view.get("destinations") or []:
        where = f"#{d['channel']} in {d.get('guild') or '?'}" if d.get("channel") else "a webhook"
        lines.append(f"Destination {d['name']} (id {d['id']}): {where}")
    lines.append(f"{view.get('rules', 0)} rules. Auto-configure model: {'set up' if view.get('ai') else 'not set up'}. "
                 f"New relay channels: {'possible' if view.get('can_make_channels') else 'no relay category set'}.")
    return "\n".join(lines)


def _picks_text(guild, st):
    res = st.get("result") or {}
    picks = res.get("picks") or []
    lines = [f"Scan of {guild['name']}: read {res.get('read_channels')} channels, about "
             f"${(res.get('usage') or {}).get('dollars', 0):.4f}."]
    if res.get("summary"):
        lines.append(res["summary"])
    for p in picks:
        what = f"category {p['name']} ({p['channels']} channels)" if p["scope"] == "category" else f"#{p['name']}"
        done = ", already relayed" if p.get("covered") else ""
        lines.append(f"- {p['score']}/10 {what} [id {p['id']}]{done}: {p['why']}")
    if not picks:
        lines.append("Nothing looked worth relaying.")
    return "\n".join(lines)


async def _wait_scan(ctx, guild):
    waited = 0
    while True:
        st = await _call(ctx, "GET", f"/auto/v1/scan/{guild['id']}")
        if st.get("state") in ("done", "error", "none") or waited >= SCAN_WAIT:
            return st
        await asyncio.sleep(4)
        waited += 4


def _risk(args, ctx):
    action = str(args.get("action") or "").strip().lower()
    if action == "add_account":
        return "this signs a Discord account in to relays (it reads that account's servers from now on)"
    if action == "apply":
        return "this adds relay rules (and may make new Discord channels)"
    return None


@toolkit.tool(
    "discord_relays",
    "The user's Discord relays (relays.spherein.space): status; add_account (a Discord account by its token); "
    "scan (a cheap model reads a server's channels and says which channels or whole categories are worth "
    "relaying); apply (make rules from the scan's picks, to destinations or a new relay channel each).",
    {
        "action": ("string", "One of: status, add_account, scan, apply"),
        "token": ("string", "add_account: the Discord token the user gave"),
        "label": ("string", "add_account: optional name for the account"),
        "server": ("string", "scan/apply: the server's name or id"),
        "picks": ("string", "apply: optional comma-separated pick ids; default every pick scored 7 or more"),
        "destinations": ("string", "apply: comma-separated destination names or ids"),
        "new_channels": ("boolean", "apply: a new relay channel for each pick"),
    },
    required=["action"], approval="ask", risk=_risk,
    keywords=["relays", "relay channel", "discord token", "relay the server", "auto-configure"],
    guide="When the user hands over a Discord token for relays or asks to relay a server's channels, use "
    "discord_relays: add_account, then scan the server, show the picks, then apply what the user agrees to "
    "(new_channels when they want a channel per pick). Never repeat the token.",
)
async def discord_relays(args, ctx):
    action = str(args.get("action") or "").strip().lower()
    if getattr(ctx, "web", False) and action in ("add_account", "apply"):
        return "Not done: relays can only be changed from the PC or the owner's Discord."
    try:
        if action == "status":
            return _status_text(await _call(ctx, "GET", "/auto/v1/overview"))
        if action == "add_account":
            token = str(args.get("token") or "").strip().strip('"')
            if not TOKEN.fullmatch(token.removeprefix("Bot ")):
                return "That does not look like a Discord token (three parts separated by dots)."
            label = str(args.get("label") or "").strip()[:60] or "account"
            out = await _call(ctx, "POST", "/auto/v1/accounts", {"label": label, "token": token, "bot": False})
            # Wait for it to sign in and list its servers (READY), up to a minute.
            for _ in range(20):
                await asyncio.sleep(3)
                view = await _call(ctx, "GET", "/auto/v1/overview")
                acc = next((a for a in view.get("accounts") or [] if a["id"] == out.get("id")), None)
                if acc and acc["state"] in ("token_rejected", "needs_attention", "error"):
                    return f"Added as {label}, but Discord did not accept it ({acc['state']})."
                if acc and acc["state"] == "online" and acc.get("guilds"):
                    servers = [g["name"] for g in view.get("guilds") or [] if out.get("id") in g.get("accounts", [])]
                    return (f"Added {label} ({acc.get('username') or '?'}), online in {len(servers)} servers: "
                            + ", ".join(servers))
            return f"Added {label}; it has not finished signing in yet. Ask for the status in a minute."
        if action in ("scan", "apply"):
            view = await _call(ctx, "GET", "/auto/v1/overview")
            guild = _find_guild(view, args.get("server"))
            if action == "scan":
                st = await _call(ctx, "GET", f"/auto/v1/scan/{guild['id']}")
                if st.get("state") not in ("reading", "thinking"):
                    await _call(ctx, "POST", f"/auto/v1/scan/{guild['id']}")
                st = await _wait_scan(ctx, guild)
                if st.get("state") == "error":
                    return f"The scan of {guild['name']} failed: {st.get('error')}"
                if st.get("state") != "done":
                    return f"Still scanning {guild['name']} ({st.get('read')} of {st.get('total')} channels read). Ask again shortly."
                return _picks_text(guild, st)
            picks = [p.strip() for p in str(args.get("picks") or "").split(",") if p.strip()] or None
            body = {"destination_ids": _dest_ids(view, args.get("destinations")),
                    "new_channel_each": bool(args.get("new_channels"))}
            if picks:
                body["picks"] = picks
            out = await _call(ctx, "POST", f"/auto/v1/apply/{guild['id']}", body)
            added = out.get("added") or []
            if not added:
                return "No rule added: no pick matched (unknown ids, scored under 7, or already relayed)."
            return f"Added {len(added)} rules in {guild['name']}: " + ", ".join(
                ("category " if a["scope"] == "category" else "#") + a["name"] for a in added) + \
                ". Each reads back the last few minutes, so recent messages are relayed too."
        return "Unknown action: use status, add_account, scan or apply."
    except RelaysError as e:
        return str(e)
