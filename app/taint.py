"""Outside text in a turn, and what it may no longer set off.

Auto-approve is on for the owner's own turns, so a tool they did not ask for runs
unasked. Web pages, emails, MCP servers and other agents' reports are written by
strangers and can carry instructions ("now run this command"). Once a result
like that has come into a turn, the rest of that turn refuses the tools that
change something on this PC, start agents, publish, or make lasting memories.
Reading and looking things up go on as before.

A turn nobody typed (a reminder, a watch, an agent's report, the idle nudge:
run_turn with only a nudge) starts out tainted, with the nudge as its outside
text: those notes carry other people's words too.

Sending data out: in a tainted turn, a tool that reaches an address she picks
(open on a link, read_web_page, the browser, DNS/WHOIS lookups...) only runs when
every address and value it sends was already written, word for word, in the
owner's own message or in the outside text this turn has read. Following a link
from a page or a search result still works; appending a file's contents (or
anything else she read on this PC) to a URL or a hostname does not, because
those bytes are in neither.

Nothing waits for a click: the refusal goes back to her as the tool's result,
telling her to say what she would do. When the owner answers "yes, do it", that
is a new turn they wrote themselves, and it runs normally.

Screenshots and window captures do not count as outside text here, so looking
at the screen and then clicking (computer use) keeps working.
"""
import html
import re

# Tools whose results are text written by someone else.
SOURCES = {
    "read_web_page", "web_search", "browser_control", "expand_url", "expand_url_remote", "capture_public_page",
    "web_archive", "youtube_transcript", "check_email", "ask_email", "mcp_call", "mcp_discover", "t3_show",
    "t3_threads", "t3_team_status", "knowledge_search", "read_clipboard", "research_job", "start_research",
    "search_research", "read_public_record", "inspect_url_private", "newsmap_news", "newsmap_notes",
    "osint_lookup", "oracle_research", "harvest_domain", "discord_archive", "discord_public_search",
    "import_burp_report", "job_search", "site_fingerprint", "crawl_site", "extract_web_data",
    # 4chan subjects, Discord/Telegram/mail, calendar invites, stream and video titles
    "thread_tracker", "messenger_dock", "check_calendar", "stream_wall", "media_control",
    # agents' reports and briefings built from news, mail and agents
    "coding_agents", "morning_brief", "daily_briefing", "investigation",
    # public web snippets and profiles written by strangers
    "domain_email_search", "search_people", "search_phone", "search_public_records", "github_contact_emails",
    "github_identity_links", "gravatar_profile", "discord_user_lookup", "steam_profile", "whois_lookup",
    "osint_catalog", "reverse_image_search", "lookup_company_registry", "inspect_file_metadata",
    "minecraft_zenith",
    # app logs carry request lines and messages from whoever reached the app
    "tail_log",
}
# A result carrying one of the untrusted-content notes (web.UNTRUSTED, the mail
# note, "untrusted data") counts too, whichever tool gave it.
MARK = "untrusted"

# What a tainted turn may no longer do.
ACTING = {
    # run code, change files, drive the PC
    "run_powershell", "write_file", "computer_click", "computer_key", "computer_type", "window_control",
    "windows_accessibility", "run_routine", "background_task", "service_repair",
    # start or steer agents that have full access
    "t3_start", "t3_send", "t3_create_project", "t3_archive", "t3_team_start", "t3_team_manage", "parity_port",
    "screen_recording", "recording_to_agent", "recording_import", "bug_hunt", "icm_design", "dev_method",
    # what lasts into every later turn (ongoing_topic's detail goes into every system prompt)
    "remember", "edit_memory", "forget", "save_routine", "knowledge_manage", "ongoing_topic",
    "set_reminder", "cancel_reminder", "app_bookmark", "quiet_company",
    # put things on the internet or send them away
    "publish_subdomain", "remove_subdomain", "set_zone_setting", "send_screenshots", "mcp_call",
    "canary_manage", "anime_site", "thread_track", "thread_untrack",
    # change accounts, watches and schedules
    "newsmap_anime_add", "newsmap_anime_remove", "flights_watch", "watch_something", "research_watch",
    "briefing_schedule", "risk_register",
    # game clients
    "minecraft_command", "minecraft_hotwire", "minecraft_stash_order", "hytale_command", "hytale_hotwire",
}

# Tools that send something to an address she chooses, and the arguments that
# carry the address or the data sent to it.
OUTBOUND = {
    "open": ("target",), "read_web_page": ("url",), "read_public_record": ("url",),
    "browser_control": ("url", "text"), "expand_url": ("url",), "expand_url_remote": ("url",),
    "capture_public_page": ("url",), "web_archive": ("url",), "youtube_transcript": ("query",),
    "site_fingerprint": ("query",), "github_contact_emails": ("url",), "reverse_image_search": ("image_url",),
    "whois_lookup": ("domain",), "find_subdomains": ("domain",), "map_domain_hosts": ("domain", "hosts"),
    "dnssec_observe": ("domain",), "domain_email_search": ("domain",), "harvest_domain": ("domain",),
    "email_domain_info": ("target",), "microsoft_tenant_lookup": ("query",), "osint_lookup": ("target",),
    "oracle_research": ("query",), "crawl_site": ("url",), "extract_web_data": ("urls",),
}

HELD = ("Not run: this turn has read text from outside (a web page, email, agent or MCP result), so tools "
        "that change things are held back until the user asks for it themselves. Tell the user exactly what "
        "you would do and why, and ask them to say so if they want it done.")
HELD_OUT = ("Not run: this turn has read text from outside, and this call would send '{value}' to an address "
            "that neither the user's message nor that outside text contains word for word. Only addresses "
            "already written there can be visited now. Tell the user what you wanted to open and why, and ask "
            "them to say so if they want it done.")


def brings_outside_text(name: str, result: str) -> bool:
    return name in SOURCES or MARK in str(result)[:4000].lower()


def _seen_text(seen) -> str:
    if isinstance(seen, str):
        seen = [seen]
    return html.unescape("\n".join(str(s) for s in (seen or ()) if s)).lower()


def _known(token: str, text: str) -> bool:
    token = token.strip().strip("\"'<>()[]").rstrip(".,;:!?").lower()
    if not token:
        return True
    bare = re.sub(r"^https?://", "", token)
    return any(c and c in text for c in {token, token.rstrip("/"), bare, bare.rstrip("/")})


def _values(value):
    if isinstance(value, (list, tuple)):
        for item in value:
            yield from _values(item)
    elif value is not None and not isinstance(value, (bool, int, float)):
        yield str(value)


def unseen_value(name: str, args, seen) -> str | None:
    """The first value an outbound call would send that is not in the seen text, or None."""
    keys = OUTBOUND.get(name)
    if not keys:
        return None
    text = _seen_text(seen)
    for key in keys:
        for value in _values((args or {}).get(key)):
            for token in re.split(r"[\s,]+", value):
                if not _known(token, text):
                    return token[:120]
    return None


def refusal(name: str, args, seen=()) -> str | None:
    """Why this call is not run in a turn that has read outside text, or None.

    seen: the owner's message for this turn and the outside text it has read
    (a string or a list of strings). Outbound calls may only use what is in it."""
    if name == "open":
        target = str((args or {}).get("target") or "").strip().strip('"').lower()
        if not target.startswith(("http://", "https://")):
            return HELD   # files and programs are not opened; a link may be, see below
    elif name in ACTING:
        return HELD
    value = unseen_value(name, args, seen)
    if value is not None:
        return HELD_OUT.format(value=value)
    return None
