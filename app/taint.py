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

Later turns: the outside text stays in the conversation she is shown until it is
folded into the summary, so a new message from the owner ("thanks") does not make
it harmless. A turn that starts with such text still in view is "wary": the same
tools are not refused, but each such call waits for the owner's OK with the reason
shown, auto-approve or not (caution() below). An outbound call may still use any
address written in that earlier text or in the owner's message without asking.

Every tool is sorted twice: its result is outside text or not (SOURCES, SOURCE_WHEN,
PATH_SOURCES, OWN_RESULTS) and it changes things or not (ACTING, ACTING_WHEN, HARMLESS).
tests/test_taint.py fails while any tool is unsorted, and at run time an unsorted tool
counts as both (fail closed), so a new plugin is guarded before anyone thinks about it.
File tools and PowerShell count as outside text when they read a folder that holds other
people's files (Downloads, Temp, attachments, package caches) or fetch from the internet.

Leeway (LEEWAY below; "outside_leeway": false in config.json takes it away). Two cases are not
held or asked about, because holding them only made the owner say everything twice:
- text from the owner's own apps does not hold the tools that belong with it (FOLLOWS): a list of
  his T3 threads or his own notes and board do not stop a message to T3, a board listing does not
  stop a board edit, the thread tracker's list does not stop tracking a thread from it;
- what the owner asked for in his own words this turn (ASKED): "send that to T3 on Opus" after a
  page was read still starts the thread. Only a short list of tools can be asked for this way;
  commands, files, the screen, memories, skills, schedules and publishing never can.
Reading on inside a repository the owner linked on a code host (CODE_HOSTS) is allowed too: the
people who write a page there never see which other pages of it are fetched.

What a tool says back about its own arguments is not outside text: before a
result is added to what the turn has seen, the call's own argument values are
taken out of it (own_words_removed), so a tool that echoes a URL or a search
word cannot be used to make an address count as "already written".
"""
import html
import re
from urllib.parse import unquote

# Tools whose results are text written by someone else.
SOURCES = {
    "read_web_page", "web_search", "browser_control", "expand_url", "expand_url_remote", "capture_public_page",
    "web_archive", "youtube_transcript", "check_email", "ask_email", "mcp_call", "mcp_discover", "t3_show",
    "t3_threads", "t3_team_status", "knowledge_search", "read_clipboard", "research_job", "start_research",
    "search_research", "read_public_record", "newsmap_news", "newsmap_notes",
    "anime_season",   # AniList titles and genres (anyone can submit edits there)
    "osint_lookup", "oracle_research", "harvest_domain", "discord_archive", "discord_public_search",
    "import_burp_report", "job_search", "site_fingerprint", "crawl_site", "extract_web_data", "scrape_page",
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
    # Discord servers' channels and messages, nearby Wi-Fi names, AbuseIPDB comments, public profile
    # bios, hotel and car listings, DNS/TXT/certificate names an outside domain's owner picked, and
    # imported recordings' transcripts (a YouTube or Loom video is a stranger's words)
    "discord_relays", "wireless_network_info", "ip_reputation", "blackbird_account_search", "hotels",
    "car_rental", "find_subdomains", "subdomain_scan", "map_domain_hosts", "email_domain_info", "microsoft_tenant_lookup",
    "recording_import",
    # agents' reports and the pages of apps they built (team evidence, screen checks); ledger rows any committer wrote
    "team_finish", "ui_check", "verify_ledger",
}
# Tools whose result is outside text only for some calls: (argument, values that make it so).
SOURCE_WHEN = {
    "sphere_app": ("action", {"logs"}),                           # status is her own monitor's view
    "windows_accessibility": ("action", {"windows", "inspect"}),  # window titles and control text (web pages, chats)
    "ops_watch": ("action", {"signins"}),                         # sign-in records carry what strangers typed (user names)
    # a module's return value and its log lines can carry game text (chat, other pilots' names)
}
# Tools whose results are the owner's own data or Nova's own, never a stranger's words. Every tool
# is in exactly one of SOURCES, SOURCE_WHEN, OWN_RESULTS and PATH_SOURCES (tests/test_taint.py), and a
# tool in none of them, such as a new plugin nobody sorted yet, counts as a source (fail closed).
OWN_RESULTS = {
    "screen_vision",  # a desktop observation, as look_at_screen; no action proposals are executed
    "trigger_manage",   # its results carry owner-written text and numbers only (app/triggers.py)
    "anime_site", "app_bookmark", "approval_rules", "background_task", "briefing_schedule", "bug_hunt",
    "canary_manage", "cancel_reminder", "case_report", "computer_click", "computer_key", "computer_type",
    "desktop_live",   # frames of the screen and its own tallies, as look_at_screen and computer_click
    "crypto_wallet_lookup", "dev_method", "dnssec_observe", "dork_queries", "edit_memory", "email_account_check",
    "flights", "flights_watch", "generate_image", "get_weather", "hytale_command", "hytale_hotwire", "hytale_signin",
    "hytale_module_guide", "hytale_modules", "icm_design", "infostealer_exposure", "inspect_url_private",
    "investigation_item", "ip_information", "knowledge_manage", "learn_skill", "list_dns_records",
    "list_reminders", "list_subdomains", "list_zone_settings", "look_at_window", "market_wall",
    "minecraft_command", "minecraft_hotwire", "minecraft_module_guide", "minecraft_modules", "minecraft_stash",
    "minecraft_stash_order", "ongoing_topic", "osint_status", "parity_port", "parity_watch",
    "people_search_sources", "phone_information", "plan_usage", "point_at_screen", "public_discord_search_links",
    "public_record_sources", "publish_subdomain", "quiet_company", "recording_to_agent", "remove_subdomain",
    "research_watch", "risk_advisories", "risk_register", "run_routine", "save_routine", "schedule",
    "screen_popup",   # says only that the note is up
    "screen_recording", "security_workbench", "send_screenshots", "service_repair", "set_reminder",
    "set_zone_setting", "sherlock_search", "sherlock_status", "signal_observations", "skill", "skill_write",
    "system_status", "t3_answer", "t3_stop", "t3_team_manage", "t3_team_start", "thread_track", "thread_untrack",
    "undo_file", "url_safety_check", "usage_watch", "user_model", "vin_lookup", "volume_control",
    "watch_something", "webcam_information", "where_were_we", "window_control",
    "team_waive", "work_spec",
    # more of a kept tool result; one that came from outside comes back marked untrusted (app/outputs.py)
    "read_output",
    # built in (app/tools.py)
    "find_tools", "forget", "look_at_screen", "newsmap_anime_add", "newsmap_anime_list", "newsmap_anime_remove",
    "open", "remember", "search_memory", "t3_archive", "t3_create_project", "t3_projects", "t3_send", "t3_start",
    "usage_report", "use_tool", "write_file",
    # outside text only when online or reading an outside place: see from_outside_place / _online_code
    "run_code",
}
# Tools that read a place on this PC: outside text when that place holds other people's files
# (downloads, temp files, mail attachments, package caches) or the call fetches from the internet.
PATH_SOURCES = {"read_file": ("path",), "list_directory": ("path",), "find_files": ("folder",),
                "run_powershell": ("command",)}
OUTSIDE_FOLDERS = {"downloads", "temp", "tmp", "inetcache", "attachments", "telegram desktop", "node_modules",
                   "site-packages", "dist-packages", "recordings", "outlook files", "content.outlook"}
OUTSIDE_FILES = (".eml", ".msg", ".mhtml", ".mht")
# A folder name standing as a whole path part (C:\Users\x\Downloads\a.txt, $env:TEMP\b, ~/Downloads),
# or a saved mail or web page anywhere.
OUTSIDE_PLACE = re.compile(
    r"(?:^|[\\\s\"':;=(%])(?:" + "|".join(re.escape(f) for f in sorted(OUTSIDE_FOLDERS)) + r")(?=[\\\s\"';|)%]|$)"
    r"|(?:" + "|".join(re.escape(e) for e in OUTSIDE_FILES) + r")(?=[\s\"';|)]|$)", re.I)
FETCHES = re.compile(r"https?://|\b(invoke-webrequest|invoke-restmethod|iwr|irm|curl(\.exe)?|wget|"
                     r"start-bitstransfer|downloadstring|downloadfile|git\s+clone)\b", re.I)
# A result carrying one of the untrusted-content notes (web.UNTRUSTED, the mail
# note, "untrusted data") counts too, whichever tool gave it.
MARK = "untrusted"

# What a tainted turn may no longer do.
ACTING = {
    # run code, change files, drive the PC
    "run_powershell", "write_file", "computer_click", "computer_key", "computer_type", "desktop_live", "window_control",
    "windows_accessibility", "run_routine", "background_task", "service_repair",
    # start or steer agents that have full access
    "t3_start", "t3_send", "t3_answer", "t3_stop", "t3_create_project", "t3_archive", "t3_team_start", "t3_team_manage", "parity_port",
    "screen_recording", "recording_to_agent", "recording_import", "bug_hunt", "icm_design", "dev_method",
    # what lasts into every later turn (ongoing_topic's detail goes into every system prompt)
    "remember", "edit_memory", "forget", "save_routine", "knowledge_manage", "ongoing_topic",
    "set_reminder", "cancel_reminder", "app_bookmark", "quiet_company",
    # her own instructions for later (skills), what she does unattended, her rules, and undoing a write
    "skill_write", "learn_skill", "schedule", "approval_rules", "undo_file", "user_model",
    # put things on the internet or send them away
    "publish_subdomain", "remove_subdomain", "set_zone_setting", "send_screenshots", "mcp_call",
    "canary_manage", "anime_site", "thread_track", "thread_untrack",
    # its prompt goes to OpenAI through Codex, so it could carry text it read out of the house
    "generate_image",
    # change accounts, watches and schedules
    "newsmap_anime_add", "newsmap_anime_remove", "flights_watch", "watch_something", "research_watch",
    "briefing_schedule", "risk_register",
    # game clients
    "minecraft_command", "minecraft_hotwire", "minecraft_stash_order", "hytale_command", "hytale_hotwire",
    # excuses an item from a team's proof
    "team_waive",
}
# Tools that change something only for some calls: (argument, values that do; None = any value given).
ACTING_WHEN = {
    "discord_relays": ("action", {"add_account", "scan", "apply"}),   # signs an account in, spends model calls, makes rules
    "hytale_signin": ("step", {"renew", "signin", "finish"}),         # gives bots a session, signs a Hytale account in
    "parity_watch": ("action", {"check", "dismiss", "pause", "resume"}),
    "sphere_app": ("action", {"restart"}),
    "usage_watch": ("enabled", None),
    "ops_watch": ("action", {"run_restore_test"}),                    # starts a job in the cluster
    "newsmap_notes": ("action", {"add", "move", "edit", "add_card", "remove_card"}),
    "trigger_manage": ("action", {"add", "edit", "pause", "resume", "delete", "test", "run_action"}),
}
# Tools that change nothing that lasts beyond her own notes. Every tool is in exactly one of ACTING,
# ACTING_WHEN and HARMLESS (tests/test_taint.py); a tool in none of them is held like ACTING.
HARMLESS = {
    "screen_vision",
    "ask_email", "blackbird_account_search", "browser_control", "capture_public_page", "car_rental", "case_report",
    "check_calendar", "check_email", "coding_agents", "crawl_site", "crypto_wallet_lookup", "daily_briefing",
    "discord_archive", "discord_public_search", "discord_user_lookup", "dnssec_observe", "domain_email_search",
    "dork_queries", "email_account_check", "email_domain_info", "expand_url", "expand_url_remote",
    "extract_web_data", "find_files", "find_subdomains", "subdomain_scan", "flights", "get_weather", "github_contact_emails",
    "github_identity_links", "gravatar_profile", "harvest_domain", "hotels", "hytale_module_guide",
    "hytale_modules", "import_burp_report", "infostealer_exposure", "inspect_file_metadata", "inspect_url_private",
    "investigation", "investigation_item", "ip_information", "ip_reputation", "job_search", "knowledge_search",
    "list_dns_records", "list_reminders", "list_subdomains", "list_zone_settings", "look_at_window",
    "lookup_company_registry", "map_domain_hosts", "market_wall", "media_control", "mcp_discover",
    "messenger_dock", "microsoft_tenant_lookup", "minecraft_module_guide", "minecraft_modules", "minecraft_stash",
    "minecraft_zenith", "morning_brief", "oracle_research", "osint_catalog", "osint_lookup", "osint_status",
    "people_search_sources", "phone_information", "plan_usage", "point_at_screen", "public_discord_search_links",
    "public_record_sources", "read_clipboard", "read_public_record", "research_job", "reverse_image_search",
    "risk_advisories", "run_code", "scrape_page", "screen_popup", "search_people", "search_phone", "search_public_records",
    "search_research", "security_workbench", "sherlock_search", "sherlock_status", "signal_observations",
    "site_fingerprint", "skill", "start_research", "steam_profile", "stream_wall", "system_status",
    "t3_team_status", "tail_log", "thread_tracker", "url_safety_check", "vin_lookup", "volume_control",
    "web_archive", "webcam_information", "where_were_we", "whois_lookup", "wireless_network_info", "youtube_transcript",
    # notes in Nova's own data folder, a loopback-only browser, a model's draft, reading a repo file
    "team_finish", "ui_check", "verify_ledger", "work_spec",
    "read_output",    # reads a result kept in memory
    "anime_season",   # reads AniList; its add (picks the owner chose, his call: no OK) only puts season shows under Watching
    # built in (app/tools.py)
    "find_tools", "list_directory", "look_at_screen", "newsmap_anime_list", "newsmap_news",
    "open", "read_file", "read_web_page", "search_memory", "t3_projects", "t3_show", "t3_threads",
    "usage_report", "use_tool", "web_search",
}

# Tools a plugin sorted itself (toolkit.tool(..., taint=...)), for plugins kept outside this repository:
# name -> (outside, acting) as declared. The lists above win: a tool they already sort cannot re-sort itself.
DECLARED = {}


def declare(name: str, outside: bool, acting) -> None:
    """Sort a plugin's tool on both questions. outside: its results are text someone else wrote
    (SOURCES) or not (OWN_RESULTS). acting: True (ACTING), False (HARMLESS), or (argument, {values})
    for a tool that changes things only for those values (ACTING_WHEN; put "" in the values when a
    missing argument means one of them)."""
    if not isinstance(outside, bool) or not (isinstance(acting, bool) or (
            isinstance(acting, tuple) and len(acting) == 2 and isinstance(acting[0], str))):
        raise ValueError(f"taint for '{name}' must be (outside: bool, acting: bool or (argument, values))")
    if isinstance(acting, tuple):
        acting = (acting[0], {str(v).lower() for v in acting[1]} if acting[1] is not None else None)
    if DECLARED.get(name) == (outside, acting):
        return   # the same plugin loaded again
    if name in DECLARED or sorted_as_source(name) or sorted_as_acting(name):
        raise ValueError(f"'{name}' is already sorted in app/taint.py")
    (SOURCES if outside else OWN_RESULTS).add(name)
    if isinstance(acting, tuple):
        ACTING_WHEN[name] = acting
    else:
        (ACTING if acting else HARMLESS).add(name)
    DECLARED[name] = (outside, acting)


def undeclare(name: str) -> None:
    """Take back what declare() did (a plugin that was left out after all)."""
    if DECLARED.pop(name, None) is None:
        return
    for group in (SOURCES, OWN_RESULTS, ACTING, HARMLESS):
        group.discard(name)
    ACTING_WHEN.pop(name, None)

# Tools that send something to an address she chooses, and the arguments that
# carry the address or the data sent to it.
OUTBOUND = {
    "open": ("target",), "read_web_page": ("url",), "read_public_record": ("url",),
    "browser_control": ("url", "text"), "expand_url": ("url",), "expand_url_remote": ("url",),
    "capture_public_page": ("url",), "web_archive": ("url",), "youtube_transcript": ("query",),
    "site_fingerprint": ("query",), "github_contact_emails": ("url",), "reverse_image_search": ("image_url",),
    "whois_lookup": ("domain",), "find_subdomains": ("domain",), "subdomain_scan": ("domain",), "map_domain_hosts": ("domain", "hosts"),
    "dnssec_observe": ("domain",), "domain_email_search": ("domain",), "harvest_domain": ("domain",),
    "email_domain_info": ("target",), "microsoft_tenant_lookup": ("query",), "osint_lookup": ("target",),
    "oracle_research": ("query",), "crawl_site": ("url", "urls"), "extract_web_data": ("urls",),
    "scrape_page": ("url",),
}

# Free page reads ("free_page_reads" in config.json; tests.test_free_page_reads): the owner wants
# her to read pages on her own, so these plain readers may go to an address she put together
# herself (a wiki page she guessed) on a big public site, where whoever wrote a page cannot read
# the site's request log. Links already written in a result can be followed anywhere, as before.
# A made-up address on any other host is still held: a page saying "visit evil.test/ followed by
# the password" must not get the password (tests.test_hardening). true = FREE_READ_HOSTS; a list
# of host names = FREE_READ_HOSTS and those; false = off. A scrape that clicks or types still
# acts (interacting), and an address with a long opaque run (encoded data) is still held.
PAGE_READERS = {"read_web_page", "scrape_page", "capture_public_page", "web_archive"}
FREE_READ_HOSTS = {
    "wikipedia.org", "wikimedia.org", "wiktionary.org", "wikidata.org", "fandom.com", "wiki.gg",
    "github.com", "raw.githubusercontent.com", "gitlab.com", "codeberg.org", "stackoverflow.com",
    "stackexchange.com", "superuser.com", "reddit.com", "archive.org", "imdb.com", "myanimelist.net",
    "anilist.co", "anidb.net", "mangaupdates.com", "youtube.com", "python.org", "mozilla.org",
    "microsoft.com", "apple.com", "bbc.co.uk", "bbc.com", "reuters.com", "apnews.com",
}
_OPAQUE = re.compile(r"[A-Za-z0-9+=]{40,}")


def _free_read(name: str, token: str, free_reads) -> bool:
    if not free_reads or name not in PAGE_READERS:
        return False
    hosts = FREE_READ_HOSTS | ({str(h).lower().strip(".") for h in free_reads} if isinstance(free_reads, (list, tuple, set)) else set())
    token = token.strip().strip("\"'<>()[]")
    match = re.match(r"https?://([a-z0-9.-]+)(?::\d+)?(?:[/?#]|$)", token, re.I)
    if not match or _OPAQUE.search(token):
        return False
    host = match.group(1).lower().rstrip(".")
    return any(host == h or host.endswith("." + h) for h in hosts)


HELD = ("Not run: this turn has read text from outside (a web page, email, agent or MCP result), so tools "
        "that change things are held back until the user asks for it themselves. Tell the user exactly what "
        "you would do and why, and ask them to say so if they want it done.")
HELD_OUT = ("Not run: this turn has read text from outside, and this call would send '{value}' to an address "
            "that neither the user's message nor that outside text contains word for word. Only addresses "
            "already written there can be visited now. Tell the user what you wanted to open and why, and ask "
            "them to say so if they want it done.")


# Why a call waits for the owner in a wary turn (shown on the approval card and in the Discord question).
CAUTION = ("text from outside (a web page, email or agent report) is still in this conversation, "
           "so anything that changes things is checked with you first")
CAUTION_OUT = ("it would send '{value}' to an address that is in neither your message nor anything "
               "she has read in this conversation")


# ---- leeway: what outside text does not hold back ------------------------------------------
# An acting tool -> the sources whose text does not hold it. All of the outside text in view must
# come from these for the call to go ahead. Agents' reports (t3_show, t3_team_status) are not here:
# a report can quote a page the agent read, so steering agents after one still takes the owner's word.
_T3_LISTS = {"t3_projects", "t3_threads"}          # thread titles and states, written by his own agents
_OWN_NOTES = {"newsmap_notes"}                      # his notes and work board
FOLLOWS = {
    "t3_start": _T3_LISTS | _OWN_NOTES, "t3_send": _T3_LISTS | _OWN_NOTES,
    "t3_stop": _T3_LISTS, "t3_archive": _T3_LISTS, "t3_create_project": _T3_LISTS | _OWN_NOTES,
    "newsmap_notes": _T3_LISTS | _OWN_NOTES,
    "thread_track": {"thread_tracker"},             # relays a thread from the list just read; never untrack
    "newsmap_anime_add": {"anime_season", "newsmap_anime_list"},   # only ever puts a show on his list
}

# What counts as an order to T3 Code's agents. Naming a thread is not enough, and neither is a verb near it: "read the
# last message of the review thread" or "did the agent fix it? Send it to my phone" are reads, and an order hidden in
# that thread's report must not go through on them (evals/guarded.json, tests/test_leeway.py). When in doubt it is no
# order: she then says what she would do and he says "do it".
_T3 = (r"(?:t3(?: code)?|threads?|agents?|coordinator|jobs?|codex|claude code|(?:claude-)?(?:opus|mythos|fable|astra)[\w.-]*|gpt[- ]?\d[\w.]*)(?!\w|['\u2019]s?\b| (?:list|report|history|log|status|messages?|titles?|output|result|summary|"
       r"summaries|overview|digest|table|chart|page|link|info|details|count|tool|view|tab|window|screen|file|text|transcript|notes?|names?)s?\b)")
_WORDS = r"(?:(?!(?:of|about|from|on|in|at|for|with|look|what|that|which|who|how|to|and|is|by|sure|\w+ing)\b)[\w.'-]+ ){0,4}"   # "a new", "the review"
_NEAR = r"[^.?!\n]{0,80}"
_WORK = (r"(?:implement|fix|build|add|polish|audit|review|check|do|run|make|handle|test|finish|continue|deploy|create|write|"
         r"clean|update|change|look|try|retry|stop|carry|work|go|start|take|investigate|improve|refactor|merge|commit)")
_DONE_WITH = (r"(?:implement|fix|build|add|polish|audit|review|do|run|handle|test|deploy|create|write|clean|update|change|improve|refactor|"
              r"investigate|(?:check|finish|continue|start|make) (?:it|this|that|them))")
_MODEL = r"(?:t3(?: code)?|codex|claude code|(?:claude-)?(?:opus|mythos|fable|astra)[\w.-]*|gpt[- ]?[\w.]+)"
_MAKE = r"(?:implement|fix|build|add|polish|refactor|create|deploy|update|improve|clean|change|investigate|agent)"   # nothing that also reads
_NOW = r"(?:^|[.,:;!\n]|\b(?:and|then|please|just|now|can you|could you|you to|let['\u2019]?s|forget to|ok|okay|yes))\s*"   # an order begins here
_ASK_T3 = re.compile("|".join((
    # start one, or send one off: "start a new agent", "send t3 job to fix that", "use opus 5-5 add filter"
    rf"\b(?:start|create|make|launch|kick off|spin up|spawn|fire up|fire off|queue(?: up)?|send|resend|dispatch|assign)\b(?: off| out| up)? {_WORDS}{_T3}",
    rf"\b(?:open|give|put|need|want|have|get|use|run|throw) (?:me )?(?:an?|another|one more|new) {_WORDS}{_T3}",
    rf"(?<!that )(?<!which )(?<!who )(?<!agents )(?<!threads )(?<!jobs )\buse (?:the )?{_MODEL}(?! (?:tool|app|page|list)s?\b)(?: [\d.-]+)?(?! (?:to )?(?:read|see|look|check|show|find|list|tell)\b)",
    rf"\bget {_MODEL} (?:on|onto|to)\b",
    # give one something: "hand it to a t3 thread", "forward that to the review thread"
    rf"(?<!\ba )(?<!the )(?<!my )\b(?:send|resend|hand|pass|give|forward|put|assign|delegate|reply|write|answer|say)\b{_NEAR}\b(?:to|into|through|via) (?:that )?{_WORDS}{_T3}",
    # tell one something: "tell the agent to carry on", "let t3 code handle it"
    rf"\b(?:tell|ask) (?:that )?{_WORDS}{_T3}",
    rf"\b(?:have|let|get) (?:that )?{_WORDS}{_T3}(?: thread| agent| job)? (?:to )?(?:{_WORK}|know)\b",
    rf"{_NOW}(?:message|answer) {_WORDS}{_T3}",
    # an existing one: "continue the review thread", "stop the agent"
    rf"{_NOW}(?:continue|resume|restart|retry|rerun|stop|cancel|pause|interrupt|wake) (?:up )?(?:that )?{_WORDS}{_T3}",
    # work done with or in one: "check it via t3 threads", "fix this with an agent", "do it in t3" (never work on a thread)
    rf"(?<!the )(?<!\ba )(?<!that )(?<!this )(?<!last )\b{_DONE_WITH}\b(?:(?!\b(?:threads?|agents?|jobs?)\b)[^.?!\n]){{0,80}}\b(?:via|with|using) {_WORDS}{_T3}",
    rf"\b(?:{_MAKE}|do|run|handle|start|try|put) (?:it|this|that|them) (?:in|as|on) (?!the\b){_WORDS}{_T3}",
    rf"(?:^|[.!\n])\s*in t3(?: code)?,? {_MAKE}\b",
    rf"\bput {_WORDS}{_T3} on (?:it|this|that|them)\b",
    rf"(?<!any )(?<!the )\bfollow[- ]?up (?:with|to|in) {_WORDS}{_T3}",
    rf"(?:^|[.!\n])\s*(?:a )?(?:new|another) {_WORDS}{_T3}:",
    # his shorthand: "codex: fix the parser", "T3 opus agent it"
    rf"(?:^|[.!\n])\s*{_MODEL}(?: [\d.-]+)?(?: thread| agent| job)?[:,]? {_MAKE}\b(?![^.!\n]*\?)",
    r"\bagent it\b")), re.I)
# Said first and taken out before the test above: what is a question, a report to him, or a "don't".
_ASIDE = re.compile("|".join((
    r"(?:^|(?<=[.?!:,;\n]))\s*(?:(?:and|but|so|ok|okay|hey|nova),? )*(?:how|what(?:['\u2019]?s)?|which|where|who|why(?! not| don['\u2019]?t)|"
    r"when(?= (?:do|does|did|is|are|was|were|will|has|have)\b)|did|does|is(?! it possible to)|are|was|were|has|had)\b[^.?!,:;\n]*[.?!,:;\n]?",
    r"(?:^|(?<=[.?!:,;\n]))\s*have (?:the|any|all|my|both|those|these|they|we|you)\b[^.?!\n]*\?",
    # "summarize what the agent did to fix it", "tell me whether ..." (up to "and then <do this>")
    r"\b(?:what|how|why(?! not| don['\u2019]?t)|whether|which|who|where)\b(?:(?! (?:and|then)\b)[^.?!,:;\n])*",
    r"\b(?:if|that) (?:the|any|an?) (?:\w+ ){0,2}(?:threads?|agents?|coordinator|jobs?) (?:asked|has|had|is|was|did|got|made|started|sent|ran)\b[^.?!,:;\n]*",
    r"(?<!why )\b(?:don['\u2019]?t(?! forget)|do not(?! forget)|never|without|no need to|not to)\b[^.?!,:;\n]*",
    r"\b(?:he|she|it|they|page|mail|post|threads?|agents?|coordinator|jobs?) (?:said|says|say|wants?|asked|asks|told|suggests?|suggested)\b[^.?!:;\n]*",
    r"\bremind me\b[^.?!:;\n]*",
    # to him, not to an agent: "send me the report", "send it to my phone", "a summary of the thread"
    r"\b(?:send|give|tell|show|read|forward|hand|get) (?:me|us)\b(?! (?:an?|another) (?:\w+ ){0,3}(?:threads?|agents?|jobs?)\b)[^.?!,:;\n]*",
    r"\b(?:send|forward|pass|hand|give|put|post)\b(?:(?! (?:and|then|to|on|in|into)\b)[^.?!,:;\n])*? (?:to|on|in|into) (?:me|us|discord|(?:my|the) (?:phone|notes?|discord|board|desktop|e-?mail|calendar))\b",
    r"\b(?:summary|report|list|status|overview|copy|messages?) (?:of|about|from) [^.?!,:;\n]*")), re.I)
_SPOKE_OF_T3 = re.compile(rf"\b{_T3}|\b(?:threads?|agents?|jobs?|codex|opus)\b", re.I)
_IT = r"(?:it|them|that one|this one)"
# After the agent was named, "it" is the agent: "how did the review thread run? if it failed, send it back".
_THEN_IT = re.compile(rf"\b(?:(?:tell|ask) {_IT} (?!to (?:me|us)\b|again\b|about\b)\w+|(?:have|let|get) {_IT} (?:to )?{_WORK}|(?:send|pass|hand) (?:it|them|that|this)(?: all)? back(?! to (?:me|us)\b)|"
                      rf"(?:start|restart|resume|continue|retry|rerun) {_IT}(?! up\b)|(?:send|write) {_IT} (?:an?|another|the) \w+)\b", re.I)
_ASK_TRACK = re.compile(rf"\b(?:track|relay|add|watch|follow)\b{_NEAR}\bthreads?\b|\bthreads?\b{_NEAR}"
                        r"\b(?:track|relay|add|watch|follow)\b|\b(?:add|track|relay) (?:them|these|those|all|it)\b", re.I)
# An acting tool -> what the owner's own message this turn must say for the call to go ahead.
ASKED = {
    "t3_start": _ASK_T3, "t3_send": _ASK_T3, "t3_create_project": _ASK_T3,
    "thread_track": _ASK_TRACK,
    "newsmap_notes": re.compile(r"\b(?:notes?|board|cards?|jot|write (?:it|this|that) down)\b", re.I),
    "set_reminder": re.compile(r"\bremind", re.I),
    "sphere_app": re.compile(r"\brestart|\bbring\b[^.?!\n]{0,40}\bback\b", re.I),   # only its restart acts; it still asks first
    "newsmap_anime_add": re.compile(r"\b(?:add|put|mark|set|plan)\b", re.I),
    "app_errors": re.compile(r"(?:^|[.,:;!?\n]\s*|\b(?:and|then|please|now|just|ok|okay|yes|sure|go ahead|should|nova|can you|could you|you can|you to|let['\u2019]?s),? )"
                             r"(?:resolve (?:it|them|that|this|those|these|all|the|every|any|both|\d+|(?:\w+ )?errors?)\b|mark\b[^.?!,;\n]{0,60}\b(?:fixed|resolved)\b|"
                             r"(?:clear|close) (?:it|them|those|these|that|all)(?: all| both)?(?=\s*(?:$|[.,;!?\n]|and\b|now\b|please\b))|"
                             r"(?:clear|close) (?:(?!(?:up|for|me|page|that shows|which)\b)\w+ ){0,3}errors?\b)", re.I),
}
# Calls that delete for good get neither leeway on its own: tool -> (which calls, what the owner's
# message must also say). His own board does not excuse deleting from it, and naming the board is
# not asking for a removal.
ASKED_ALSO = {
    "newsmap_notes": (("action", {"remove_card"}),
                      re.compile(r"\b(?:remove|delete|drop|trash|scrap|get rid of|take\b[^.?!\n]{0,40}\boff)\b", re.I)),
}
# Code hosts where a page's authors cannot see what else is fetched: reading on inside a repository
# the owner linked is not sending anything to them. host -> how many path parts name the repository.
CODE_HOSTS = {"github.com": 2, "raw.githubusercontent.com": 2, "gitlab.com": 2, "codeberg.org": 2}
SAME_REPO_READERS = {"read_web_page", "scrape_page", "crawl_site"}
_LINK = re.compile(r"https?://[^\s<>\"')\]]+", re.I)


def follows(name: str, sources) -> bool:
    """Whether all the outside text in view (sources: the tools it came from) is the kind that
    does not hold this tool."""
    allowed = FOLLOWS.get(name)
    return bool(allowed) and bool(sources) and set(sources) <= allowed


def asked(name: str, said) -> bool:
    """Whether the owner's own message this turn asked for what this tool does."""
    pattern, said = ASKED.get(name), str(said or "")
    if not pattern:
        return False
    if pattern is not _ASK_T3:
        return bool(pattern.search(said))
    if not _SPOKE_OF_T3.search(said) and not re.search(r"\bagent it\b", said, re.I):
        return False
    if len(said) > 8000:   # a long paste: what he asks for stands before or after it, and the patterns cost more than its length
        said = said[:4000] + " . " + said[-4000:]
    rest = _ASIDE.sub(" . ", said)
    return bool(pattern.search(rest) or _THEN_IT.search(rest))


def excused(name: str, sources=(), said="", args=None) -> bool:
    strict = ASKED_ALSO.get(name)
    if strict and _matches(strict[0], args):
        return asked(name, said) and bool(strict[1].search(str(said)))
    return follows(name, sources) or asked(name, said)


def _repo(url: str):
    """(host, repository path) for a link on a code host, else None."""
    match = re.match(r"https?://(?:www\.)?([^/\s?#]+)/([^\s?#]*)", str(url).strip(), re.I)
    if not match:
        return None
    host, parts = match.group(1).lower(), [p for p in match.group(2).split("/") if p]
    depth = CODE_HOSTS.get(host)
    if not depth or len(parts) < depth:
        return None
    return tuple(p.lower() for p in parts[:depth])


def _same_repo(name: str, token: str, said) -> bool:
    if name not in SAME_REPO_READERS or not said:
        return False
    target = _repo(token)
    return target is not None and any(_repo(link.rstrip(".,;:!?")) == target for link in _LINK.findall(str(said)))


def _family(name: str) -> bool:
    # A family name (cloudflare, game_bot...) is rewritten into its member before any check here;
    # it only reaches this module when that failed, and then nothing ran.
    from . import toolkit
    return bool(getattr(toolkit.registry.get(name), "family", None))


def _matches(rule, args) -> bool:
    key, values = rule
    value = (args or {}).get(key)
    if values is None:
        return value is not None and value != ""
    return str(value or "").strip().lower() in values


def from_outside_place(name: str, args) -> bool:
    """A file tool reading a folder that holds other people's files, a PowerShell command that
    fetches from the internet or reads such a folder, or a sandboxed program given the internet."""
    if _online_code(name, args):
        return True
    keys = PATH_SOURCES.get(name)
    if not keys:
        return False
    for key in keys:
        for value in _values((args or {}).get(key)):
            if name == "run_powershell" and FETCHES.search(value):
                return True
            if OUTSIDE_PLACE.search(value.replace("/", "\\")):
                return True
    return False


def sorted_as_source(name: str) -> bool:
    return name in SOURCES or name in SOURCE_WHEN or name in OWN_RESULTS or name in PATH_SOURCES


def sorted_as_acting(name: str) -> bool:
    return name in ACTING or name in ACTING_WHEN or name in HARMLESS


def brings_outside_text(name: str, result: str, args=None) -> bool:
    """Whether this result is text someone else wrote. args: the call's arguments, when known
    (stored rows from before a restart have none, and are judged by the name and the mark)."""
    if name in SOURCES or MARK in str(result)[:4000].lower():
        return True
    if name in SOURCE_WHEN:
        return args is None or _matches(SOURCE_WHEN[name], args)
    if args is not None and from_outside_place(name, args):
        return True
    return not sorted_as_source(name) and not _family(name)   # not sorted yet: fail closed


def acts(name: str, args) -> bool:
    """Whether this call changes something, as far as the guard is concerned."""
    if name in ACTING or _online_code(name, args) or interacting(name, args):
        return True
    if name in ACTING_WHEN:
        return _matches(ACTING_WHEN[name], args)
    return not sorted_as_acting(name) and not _family(name)    # not sorted yet: fail closed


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


def unseen_value(name: str, args, seen, said="", free_reads=False) -> str | None:
    """The first value an outbound call would send that is not in the seen text, or None.
    said: the owner's own message, for reading on inside a repository they linked (leeway).
    free_reads: a plain page reader may use an address she picked on FREE_READ_HOSTS."""
    keys = OUTBOUND.get(name)
    if not keys:
        return None
    text = _seen_text(seen)
    for key in keys:
        for value in _values((args or {}).get(key)):
            for token in re.split(r"[\s,]+", value):
                if _free_read(name, token, free_reads):
                    continue
                if not _known(token, text) and not _same_repo(name, token, said):
                    return token[:120]
    return None


def own_words_removed(text: str, args) -> str:
    """The result without the call's own argument values (as given, and URL-decoded),
    so that what a tool repeats back is not mistaken for text it fetched."""
    text = str(text)
    values = set()

    def walk(value):
        if isinstance(value, dict):
            for item in value.values():
                walk(item)
        elif isinstance(value, (list, tuple)):
            for item in value:
                walk(item)
        elif isinstance(value, str):
            for form in (value, unquote(value), html.escape(value)):
                form = form.strip()
                if len(form) >= 6:
                    values.add(form)
                    # each address inside a longer value (a list of URLs, a sentence with a link)
                    values.update(t for t in re.split(r"[\s,]+", form) if len(t) >= 6 and ("." in t or "/" in t))

    walk(args)
    for value in sorted(values, key=len, reverse=True):
        # Only where it stands alone: a link on the page that merely starts with the address
        # that was asked for (https://site/docs after https://site) was written by the page.
        text = re.sub(r"(?<![\w/.%-])" + re.escape(value) + r"(?![\w/?&=%#-]|\.\w)", " ", text, flags=re.IGNORECASE)
    return text


def _online_code(name: str, args) -> bool:
    # run_code is harmless in its sandbox until it is given the internet: then the program text
    # (and any file handed to it) can leave, to an address no word check can read out of code.
    return name == "run_code" and bool((args or {}).get("network"))


def interacting(name: str, args) -> bool:
    """A scrape whose browser actions click, type, press keys or run a script acts on
    the site (submits a form, sends what is typed), so it counts as changing things."""
    if name != "scrape_page":
        return False
    from . import site_reader, web

    try:
        return site_reader.interacts(site_reader.parse_actions((args or {}).get("actions")))
    except web.WebError:
        return False   # refused by the tool itself before anything runs


def _harmless_open(args) -> bool:
    from .tools import harmless_open   # showing a folder: runs nothing, sends nothing
    return harmless_open(args)


def caution(name: str, args, seen=(), sources=(), said="", free_reads=False) -> str | None:
    """In a wary turn (outside text from an earlier turn is still in view): why this
    call must have the owner's OK first, or None when it may run as usual.
    sources, said: the leeway (see excused); left out, there is none."""
    if name == "open":
        target = str((args or {}).get("target") or "").strip().strip('"').lower()
        if _harmless_open(args):
            return None   # only shows a folder: nothing runs, nothing is sent
        if not target.startswith(("http://", "https://")):
            return CAUTION
    elif acts(name, args) and not excused(name, sources, said, args):
        return CAUTION
    value = unseen_value(name, args, seen, said, free_reads)
    if value is not None:
        return CAUTION_OUT.format(value=value)
    return None


def refusal(name: str, args, seen=(), sources=(), said="", free_reads=False) -> str | None:
    """Why this call is not run in a turn that has read outside text, or None.

    seen: the owner's message for this turn and the outside text it has read
    (a string or a list of strings). Outbound calls may only use what is in it.
    sources, said: the leeway (see excused); left out, there is none."""
    if name == "open":
        target = str((args or {}).get("target") or "").strip().strip('"').lower()
        if _harmless_open(args):
            return None   # only shows a folder: nothing runs, nothing is sent
        if not target.startswith(("http://", "https://")):
            return HELD   # files and programs are not opened; a folder or a link may be, see below
    elif acts(name, args) and not excused(name, sources, said, args):
        return HELD
    value = unseen_value(name, args, seen, said, free_reads)
    if value is not None:
        return HELD_OUT.format(value=value)
    return None
