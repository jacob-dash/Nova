"""!discorduser ID: a Discord account from its numeric ID. The creation time
is read from the ID itself (a snowflake), so that part needs no network. The
profile (names, avatar, banner, badges) comes from the Discord API with the
bridge's bot token: DISCORD_BOT_TOKEN in the environment, else the
DISCORD_BOT_TOKEN line of %LOCALAPPDATA%\\waifu\\discord.env. The token is
never shown."""
import os
import re
from datetime import datetime, timezone

from .common import HOME, LookupError_, clean, failure, get_json, lines_text, rows

USER = "https://discord.com/api/v10/users/{}"
CDN = "https://cdn.discordapp.com"
USAGE = "Use `!discorduser ID` with one Discord user ID (17-20 digits) or a mention, like `!discorduser 80351110224678912`."
ID = re.compile(r"<@!?(\d+)>|(\d+)")
EPOCH_MS = 1420070400000
SOURCE = "Source: the ID itself (Discord snowflake)"
BADGES = ((0, "Staff"), (1, "Partner"), (2, "HypeSquad Events"), (3, "Bug Hunter"), (6, "HypeSquad Bravery"),
          (7, "HypeSquad Brilliance"), (8, "HypeSquad Balance"), (9, "Early Supporter"), (14, "Bug Hunter Gold"),
          (16, "Verified Bot"), (17, "Early Verified Bot Developer"), (18, "Moderator Programs Alumni"),
          (19, "Bot HTTP Interactions"), (22, "Active Developer"))


def normalize(text):
    words = str(text or "").split()
    found = ID.fullmatch(words[0]) if len(words) == 1 else None
    user_id = (found.group(1) or found.group(2)) if found else ""
    if not 17 <= len(user_id) <= 20:
        raise LookupError_("That is not a Discord user ID. " + USAGE)
    return int(user_id)


def created(user_id, now=None):
    """(creation time in UTC, age in words) from the snowflake."""
    when = datetime.fromtimestamp(((user_id >> 22) + EPOCH_MS) / 1000, tz=timezone.utc)
    days = ((now or datetime.now(timezone.utc)) - when).days
    if days < 0:
        return when, "in the future (not a real ID)"
    years, rest = divmod(days, 365)
    age = f"{years} year{'s' if years != 1 else ''}, {rest} day{'s' if rest != 1 else ''}" if years else \
        f"{days} day{'s' if days != 1 else ''}"
    return when, age


def bot_token():
    """The bot token, or '' when there is none."""
    token = os.environ.get("DISCORD_BOT_TOKEN", "").strip()
    if token:
        return token
    try:
        text = (HOME / "discord.env").read_text(encoding="utf-8-sig")
    except OSError:
        return ""
    for line in text.splitlines():
        name, sep, value = line.strip().partition("=")
        if sep and name.strip().removeprefix("export ").strip() == "DISCORD_BOT_TOKEN":
            return value.strip().strip('"').strip("'")
    return ""


def badges(flags):
    try:
        flags = int(flags or 0)
    except (TypeError, ValueError):
        return []
    return [name for bit, name in BADGES if flags & (1 << bit)]


def image(kind, user_id, value):
    value = str(value or "")
    if not re.fullmatch(r"(a_)?[0-9a-f]{32}", value):
        return ""
    return f"{CDN}/{kind}/{user_id}/{value}.{'gif' if value.startswith('a_') else 'png'}"


def render(user_id, user, note=""):
    when, age = created(user_id)
    lines = [f"Discord user {user_id}",
             f"Created: {when.strftime('%Y-%m-%d %H:%M:%S')} UTC ({age} ago)"]
    if user:
        color = user.get("accent_color")
        lines += rows([("Username", user.get("username")), ("Display name", user.get("global_name")),
                       ("Bot", "yes" if user.get("bot") else "no"),
                       ("System account", "yes" if user.get("system") else ""),
                       ("Avatar", image("avatars", user_id, user.get("avatar"))),
                       ("Banner", image("banners", user_id, user.get("banner"))),
                       ("Accent color", f"#{int(color):06x}" if isinstance(color, int) else ""),
                       ("Badges", ", ".join(badges(user.get("public_flags"))))])
        lines.append(SOURCE + " and the Discord API.")
    else:
        if note:
            lines.append(note)
        lines.append(SOURCE + ".")
    return lines_text(lines)


async def report(text, ctx=None):
    try:
        user_id = normalize(text)
        when, _ = created(user_id)
        if when > datetime.now(timezone.utc):
            raise LookupError_("That ID would be created in the future, so it is not a real Discord ID.")
        token = bot_token()
        if not token:
            return render(user_id, None, "Profile: needs the Discord bot token (DISCORD_BOT_TOKEN), which is not set here.")
        try:
            user = await get_json(USER.format(user_id), headers={"Authorization": f"Bot {token}"})
        except LookupError_ as e:
            return render(user_id, None, f"Profile: not read ({clean(e, 200)})")
        if not isinstance(user, dict):
            return render(user_id, None, "Profile: Discord has no user with this ID (it may be a server, channel or message ID).")
        return render(user_id, user)
    except Exception as e:
        return failure("The Discord user lookup", e)
