"""!steam ID|NAME|URL: a public Steam profile. With a Steam Web API key
("steam", common.key) it reads ResolveVanityURL, GetPlayerSummaries,
GetSteamLevel, GetPlayerBans and GetOwnedGames. Without one it reads the
public profile XML from steamcommunity.com. Private profiles show only what
Steam shows everyone."""
import asyncio
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

from .common import LookupError_, clean, failure, get_json, key, lines_text, one_word, rows

API = "https://api.steampowered.com"
COMMUNITY = "https://steamcommunity.com"
USAGE = ("Use `!steam ID|NAME|URL` with a SteamID64, a vanity name or a steamcommunity.com profile link, "
         "like `!steam 76561197960287930`.")
STEAMID = re.compile(r"7656119\d{10}")
VANITY = re.compile(r"[A-Za-z0-9_-]{2,32}")
URL = re.compile(r"(?:https?://)?(?:www\.)?steamcommunity\.com/(profiles|id)/([^/?#\s]+)/?(?:[?#].*)?", re.I)
NOT_FOUND = "No Steam profile found for that ID or name."
SHOWN_GAMES = 5
VISIBILITY = {1: "private", 2: "friends only", 3: "public"}


def normalize(text):
    """('id', SteamID64) or ('name', vanity name)."""
    word = one_word(text, USAGE)
    found = URL.fullmatch(word)
    if found:
        kind, value = found.group(1).lower(), found.group(2)
        if kind == "profiles":
            if not STEAMID.fullmatch(value):
                raise LookupError_("That profile link has no valid SteamID64. " + USAGE)
            return "id", value
        word = value
    if STEAMID.fullmatch(word):
        return "id", word
    if word.isdigit() or not VANITY.fullmatch(word):
        raise LookupError_("That is not a SteamID64, vanity name or profile link. " + USAGE)
    return "name", word


def day(seconds):
    try:
        return datetime.fromtimestamp(int(seconds), tz=timezone.utc).strftime("%Y-%m-%d")
    except (TypeError, ValueError, OSError):
        return ""


def hours(minutes):
    try:
        return f"{int(minutes) / 60:,.0f} h"
    except (TypeError, ValueError):
        return ""


def bans_text(bans):
    if not isinstance(bans, dict):
        return ""
    parts = []
    vac, game = int(bans.get("NumberOfVACBans") or 0), int(bans.get("NumberOfGameBans") or 0)
    parts.append(f"{vac} VAC" if vac else "no VAC")
    parts.append(f"{game} game" if game else "no game bans")
    if vac or game:
        parts.append(f"last {bans.get('DaysSinceLastBan', '?')} days ago")
    if bans.get("CommunityBanned"):
        parts.append("community banned")
    if str(bans.get("EconomyBan") or "none").lower() != "none":
        parts.append("trade ban " + clean(bans.get("EconomyBan"), 30))
    return ", ".join(parts)


# With a key: the Steam Web API.

async def api(path, cfg_key, **params):
    data = await get_json(f"{API}/{path}", params={"key": cfg_key, "format": "json", **params}, missing={})
    return data if isinstance(data, dict) else {}


async def with_key(kind, value, steam_key):
    if kind == "name":
        found = (await api("ISteamUser/ResolveVanityURL/v1/", steam_key, vanityurl=value)).get("response") or {}
        if str(found.get("success")) != "1" or not STEAMID.fullmatch(str(found.get("steamid") or "")):
            return NOT_FOUND
        value = found["steamid"]
    players = ((await api("ISteamUser/GetPlayerSummaries/v2/", steam_key, steamids=value)).get("response") or {}).get("players") or []
    if not players or not isinstance(players[0], dict):
        return NOT_FOUND
    player = players[0]

    async def quiet(coro):
        try:
            return await coro
        except (LookupError_, OSError, asyncio.TimeoutError):
            return {}

    level, bans, games = await asyncio.gather(
        quiet(api("IPlayerService/GetSteamLevel/v1/", steam_key, steamid=value)),
        quiet(api("ISteamUser/GetPlayerBans/v1/", steam_key, steamids=value)),
        quiet(api("IPlayerService/GetOwnedGames/v1/", steam_key, steamid=value, include_appinfo=1,
                  include_played_free_games=1)))
    level = (level.get("response") or {}).get("player_level")
    ban = ((bans.get("players") or [None])[0]) if isinstance(bans.get("players"), list) else None
    owned = games.get("response") or {}
    lines = [f"Steam profile: {clean(player.get('personaname')) or '(no name)'}"]
    lines += rows([("SteamID64", value), ("Real name", player.get("realname")),
                   ("Profile", player.get("profileurl")),
                   ("Visibility", VISIBILITY.get(player.get("communityvisibilitystate"), "")),
                   ("Created", day(player.get("timecreated"))), ("Country", player.get("loccountrycode")),
                   ("Last online", day(player.get("lastlogoff"))), ("Level", level),
                   ("Bans", bans_text(ban)), ("Avatar", player.get("avatarfull"))])
    if "game_count" in owned:
        lines.append(f"Games owned: {owned['game_count']}")
        top = sorted((g for g in owned.get("games") or [] if isinstance(g, dict)),
                     key=lambda g: -int(g.get("playtime_forever") or 0))[:SHOWN_GAMES]
        for g in top:
            lines.append(f"- {clean(g.get('name')) or g.get('appid')}: {hours(g.get('playtime_forever'))}")
    else:
        lines.append("Games: hidden by the profile's privacy settings.")
    lines.append("Source: Steam Web API.")
    return lines_text(lines)


# Without a key: the public profile XML.

def parse_xml(body):
    if not isinstance(body, str) or "<!DOCTYPE" in body.upper() or "<!ENTITY" in body.upper():
        raise LookupError_("Steam sent a profile page this lookup will not read.")
    try:
        return ET.fromstring(body.strip())
    except ET.ParseError:
        raise LookupError_("Steam sent a profile page this lookup could not read.") from None


def without_key(root):
    if root.tag != "profile" or root.find("error") is not None:
        return NOT_FOUND

    def text(name):
        node = root.find(name)
        return (node.text or "").strip() if node is not None and node.text else ""

    steamid = text("steamID64")
    custom = text("customURL")
    privacy = {"public": "public", "friendsonly": "friends only", "private": "private"}.get(text("privacyState"), text("privacyState"))
    vac = text("vacBanned")
    trade = text("tradeBanState")
    bans = ("VAC banned" if vac == "1" else "no VAC") + (f", trade ban {clean(trade, 30)}" if trade and trade.lower() != "none" else "")
    lines = [f"Steam profile: {clean(text('steamID')) or '(no name)'}"]
    lines += rows([("SteamID64", steamid), ("Real name", text("realname")),
                   ("Profile", f"{COMMUNITY}/id/{custom}" if custom else f"{COMMUNITY}/profiles/{steamid}"),
                   ("Visibility", privacy), ("Created", text("memberSince")), ("Location", text("location")),
                   ("Headline", text("headline")), ("Bans", bans),
                   ("Limited account", "yes" if text("isLimitedAccount") == "1" else ""),
                   ("Hours played, last 2 weeks", text("hoursPlayed2Wk") if text("hoursPlayed2Wk") not in ("", "0.0") else ""),
                   ("Avatar", text("avatarFull"))])
    games = root.findall("mostPlayedGames/mostPlayedGame")
    if games:
        lines.append("Most played recently:")
        for g in games[:SHOWN_GAMES]:
            name = clean((g.findtext("gameName") or "").strip())
            total = (g.findtext("hoursOnRecord") or "").strip()
            lines.append(f"- {name or 'a game'}" + (f": {clean(total, 20)} h on record" if total else ""))
    if privacy != "public":
        lines.append("Level, games and creation date are hidden by the profile's privacy settings.")
    lines.append("Source: public Steam Community profile (no API key set, so level and game count are not shown).")
    return lines_text(lines)


async def report(text, ctx=None):
    steam_key = ""
    try:
        kind, value = normalize(text)
        steam_key = key(getattr(ctx, "cfg", None) if ctx else {}, "steam")
        if steam_key:
            return await with_key(kind, value, steam_key)
        url = f"{COMMUNITY}/profiles/{value}/" if kind == "id" else f"{COMMUNITY}/id/{value}/"
        try:
            body = await get_json(url, params={"xml": "1"}, text=True)
        except LookupError_ as e:
            if re.search(r"HTTP 3\d\d", str(e)):
                return NOT_FOUND
            raise
        if body is None:
            return NOT_FOUND
        return without_key(parse_xml(body))
    except Exception as e:
        answer = failure("The Steam lookup", e)
        return answer.replace(steam_key, "(key)") if steam_key else answer
