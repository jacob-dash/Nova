"""Outside text in a turn, and what it may no longer set off.

Auto-approve is on for the owner's own turns, so a tool they did not ask for runs
unasked. Web pages, emails, MCP servers and other agents' reports are written by
strangers and can carry instructions ("now run this command"). Once a result
like that has come into a turn, the rest of that turn refuses the tools that
change something on this PC, start agents, publish, or make lasting memories.
Reading and looking things up go on as before.

Nothing waits for a click: the refusal goes back to her as the tool's result,
telling her to say what she would do. When the owner answers "yes, do it", that
is a new turn they wrote themselves, and it runs normally.

Screenshots and window captures do not count as outside text here, so looking
at the screen and then clicking (computer use) keeps working.
"""

# Tools whose results are text written by someone else.
SOURCES = {
    "read_web_page", "web_search", "browser_control", "expand_url", "expand_url_remote", "capture_public_page",
    "web_archive", "youtube_transcript", "check_email", "ask_email", "mcp_call", "mcp_discover", "t3_show",
    "t3_threads", "t3_team_status", "knowledge_search", "read_clipboard", "research_job", "start_research",
    "search_research", "read_public_record", "inspect_url_private", "newsmap_news", "newsmap_notes",
    "osint_lookup", "oracle_research", "harvest_domain", "discord_archive", "discord_public_search",
    "import_burp_report", "job_search", "site_fingerprint",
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
    "t3_start", "t3_send", "t3_create_project", "t3_archive", "t3_team_start", "t3_team_manage",
    # what lasts into every later turn
    "remember", "edit_memory", "forget", "save_routine", "knowledge_manage",
    # put things on the internet or send them away
    "publish_subdomain", "remove_subdomain", "set_zone_setting", "send_screenshots", "mcp_call",
    "canary_manage",
    # game clients
    "minecraft_command", "minecraft_hotwire", "minecraft_stash_order", "hytale_command", "hytale_hotwire",
}


def brings_outside_text(name: str, result: str) -> bool:
    return name in SOURCES or MARK in str(result)[:4000].lower()


def refusal(name: str, args) -> str | None:
    """Why this call is not run in a turn that has read outside text, or None."""
    if name == "open":
        target = str((args or {}).get("target") or "").strip().strip('"').lower()
        if target.startswith(("http://", "https://")):
            return None   # a link in the browser is fine; files and programs are not
    elif name not in ACTING:
        return None
    return ("Not run: this turn has read text from outside (a web page, email, agent or MCP result), so tools "
            "that change things are held back until the user asks for it themselves. Tell the user exactly what "
            "you would do and why, and ask them to say so if they want it done.")
