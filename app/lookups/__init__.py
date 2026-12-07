"""Plain-text OSINT lookups shared by the Discord `!` commands, her page and
her tools.

Each entry names one lookup. The module app/lookups/<module>.py has
`async def report(text, ctx) -> str`: text is everything written after the
command, ctx carries cfg (config.json) and data_dir. The answer is plain text
and never raises. Where each one is wired:

    discord/lookup.py         runs report() for `lookup.py NAME TEXT`
    discord/src/text.rs       COMMANDS, help, private/quiet/seconds (Rust bridge)
    discord/bridge.mjs        the same tables (Node fallback); keep in step
    app/server.py             GET /api/lookup/NAME?q=TEXT for her page
    web/app.js                `!NAME TEXT` typed on her page
    plugins/osint_lookups.py  one tool per entry for Nova herself

tests/test_lookups_registry.py checks that the Rust and Node tables list
every name and alias here."""
from dataclasses import dataclass, field
import importlib


@dataclass(frozen=True)
class Lookup:
    name: str                 # canonical ! command
    module: str               # app/lookups/<module>.py
    tool: str                 # Nova's tool name
    usage: str                # the one-line !help entry (markdown backticks)
    summary: str              # the tool description
    param: str                # what the tool's one "query" argument is
    aliases: tuple = ()
    private: bool = False     # DM only, and its arguments are left out of the log
    seconds: int = 60         # how long the bridge waits for lookup.py
    keywords: tuple = ()
    approval: str = "safe"    # toolkit level for the tool
    extra: dict = field(default_factory=dict)


LOOKUPS = (
    Lookup("oracle", "oracle", "oracle_research",
           "`!oracle TEXT` - paste notes or several clues; I pick out every identifier, run the lookups that fit and give one sourced brief (DM only)",
           "Guided research: pull every identifier (email, phone, IP, domain, URL, username, crypto wallet, VIN, Discord or Steam ID) out of free text, run the matching public-source lookups together and return one sourced brief. Optionally saves it to an investigation.",
           "Free text with one or more identifiers. Add 'save to INVESTIGATION_ID' to keep the brief as evidence",
           aliases=("guided",), private=True, seconds=170, approval="ask",
           keywords=("oracle", "pivot", "investigate these", "look into these")),
    Lookup("accounts", "accounts", "email_account_check",
           "`!accounts EMAIL` - which sites have an account registered to EMAIL (holehe; asks each site's sign-up or reset check, DM only)",
           "Check which websites report an account registered to an email address, using holehe's sign-up and password-reset checks. Never signs in, never triggers a reset email. Results can be wrong; a site saying yes is not proof the person owns it.",
           "One email address", aliases=("emailaccounts", "holehe"), private=True, seconds=150, approval="ask",
           keywords=("registered accounts", "holehe", "accounts for email")),
    Lookup("blackbird", "blackbird", "blackbird_account_search",
           "`!blackbird EMAIL|USERNAME` - which sites have an account for an email or username (Blackbird; usernames use the WhatsMyName list, DM only)",
           "Find websites with an account for an email address (Blackbird's sign-up checks) or a username (the WhatsMyName list, about 650 sites, a different source from Sherlock and maigret), with public profile details where a site shows them. Never signs in. Results can be wrong.",
           "One email address or one username", aliases=("bb",), private=True, seconds=170, approval="ask",
           keywords=("blackbird", "whatsmyname", "accounts for username")),
    Lookup("gravatar", "gravatar", "gravatar_profile",
           "`!gravatar EMAIL` - the public Gravatar profile tied to EMAIL: name, avatar, bio, linked accounts (DM only)",
           "Read the public Gravatar profile for an email address (looked up by its SHA-256 hash): display name, avatar, location, bio and linked accounts.",
           "One email address", private=True, keywords=("gravatar", "avatar for email")),
    Lookup("infostealer", "infostealer", "infostealer_exposure",
           "`!infostealer EMAIL|DOMAIN|USERNAME` - is it in infostealer logs: counts and dates, never credentials (Hudson Rock, DM only)",
           "Check Hudson Rock's free Cavalier OSINT index for infostealer infections tied to an email, domain or username: counts, dates, machine type. Never returns passwords or stolen data.",
           "An email address, a domain, or 'username NAME'", aliases=("stealer",), private=True, approval="ask",
           keywords=("infostealer", "stealer logs", "hudson rock")),
    Lookup("discorduser", "discorduser", "discord_user_lookup",
           "`!discorduser ID` - a Discord account from its numeric ID: creation date, name, avatar, banner, badges, bot or not",
           "Look up a Discord user by numeric ID (snowflake): account creation time (read from the ID itself), username, display name, avatar and banner links, public badges, bot flag.",
           "A Discord user ID (17-20 digits) or a <@mention>", aliases=("duser", "snowflake"),
           keywords=("discord id", "discord user", "snowflake")),
    Lookup("steam", "steam", "steam_profile",
           "`!steam ID|NAME|URL` - a public Steam profile: name, level, created, games, bans",
           "Look up a public Steam profile by SteamID64, vanity name or profile URL: names, creation date, level, country, game count and most played, VAC and game bans. Uses the Steam Web API with a key, or the public profile XML without one.",
           "SteamID64, vanity name or steamcommunity.com URL", aliases=("steamid",),
           keywords=("steam profile", "steamid")),
    Lookup("wallet", "wallet", "crypto_wallet_lookup",
           "`!wallet ADDRESS` - a public Bitcoin or Ethereum address: balance, transactions, first and last activity",
           "Read a public Bitcoin or Ethereum (EVM) address from block explorers: balance, transaction count, received and sent totals, first and last activity, recent transactions. Ownership is never shown on-chain.",
           "One BTC or ETH address", aliases=("crypto", "btc", "eth"),
           keywords=("wallet", "bitcoin address", "ethereum address", "crypto address")),
    Lookup("vin", "vin", "vin_lookup",
           "`!vin VIN` - decode a 17-character vehicle number: make, model, year, plant, specs, open recalls (NHTSA)",
           "Decode a 17-character vehicle identification number with NHTSA vPIC (make, model, year, trim, body, engine, plant) and list recalls for that make, model and year. Never names an owner.",
           "One 17-character VIN", keywords=("vin", "vehicle identification")),
    Lookup("techstack", "techstack", "site_fingerprint",
           "`!techstack DOMAIN|URL` - TLS certificate, security headers, server and framework hints, robots.txt and sitemap paths",
           "Fingerprint one public website with a single normal visit: TLS certificate (issuer, dates, names), HTTP security headers, server and technology hints, robots.txt disallowed paths and sitemap count.",
           "A domain or https URL", aliases=("tech", "site", "fingerprint"),
           keywords=("tech stack", "what is this site built with", "security headers", "tls certificate")),
    Lookup("mstenant", "mstenant", "microsoft_tenant_lookup",
           "`!mstenant DOMAIN` - does the domain use Microsoft 365 / Entra: tenant ID, region, managed or federated sign-in",
           "Check whether a domain is a Microsoft 365 / Entra ID tenant from Microsoft's public sign-in discovery endpoints: tenant ID, cloud region, managed or federated, the federation sign-in host.",
           "One domain", aliases=("tenant", "m365"), keywords=("microsoft tenant", "office 365", "entra", "azure ad")),
    Lookup("ipreputation", "ipreputation", "ip_reputation",
           "`!ipreputation ADDRESS` - abuse reports and scanner tags for one public IP (SANS ISC DShield, InternetDB, AbuseIPDB with a key)",
           "Reputation of one public IP address: SANS ISC DShield threat feeds, Tor exits and known scanners, Shodan InternetDB tags and open ports, and AbuseIPDB reports when a key is set.",
           "One public IPv4 or IPv6 address", aliases=("iprep", "abuse"),
           keywords=("ip reputation", "abuseipdb", "dshield", "tor exit", "malicious ip")),
    Lookup("urlsafety", "urlsafety", "url_safety_check",
           "`!urlsafety URL` - is it on malware or phishing blocklists (URLhaus, OpenPhish, Safe Browsing with a key); never visits it",
           "Check one URL against public malware and phishing blocklists (URLhaus, OpenPhish, Google Safe Browsing when a key is set) without visiting it. Not being listed is not proof it is safe.",
           "One http or https URL", aliases=("urlcheck", "phishing"),
           keywords=("is this link safe", "phishing link", "malware url", "url safety")),
    Lookup("transcript", "transcript", "youtube_transcript",
           "`!transcript URL [LANG]` - the text of a public YouTube video's captions",
           "Fetch the public captions of a YouTube video as text, with timestamps every so often. Optional language code after the URL.",
           "A YouTube URL or video ID, optionally followed by a language code like en",
           aliases=("yt", "captions"), seconds=60, keywords=("transcript", "captions", "what does the video say")),
    Lookup("report", "report", "case_report",
           "`!report INVESTIGATION_ID` - one investigation as a clean shareable HTML page (and PDF when Edge is there); `!report` lists them (DM only)",
           "Export a saved investigation (evidence, notes, entities, sources) as a clean HTML report, and a PDF when Microsoft Edge is installed. Returns where it was saved and the page link.",
           "An investigation ID, or empty to list investigations", aliases=("casereport",), private=True, seconds=90,
           keywords=("case report", "export investigation", "report for client")),
)

BY_NAME = {item.name: item for item in LOOKUPS}
ALIASES = {alias: item.name for item in LOOKUPS for alias in (item.name, *item.aliases)}


def find(name):
    """The entry for a name or alias, or None."""
    return BY_NAME.get(ALIASES.get(str(name).lower(), ""))


async def run(name, text, ctx):
    """The plain-text answer of one lookup. Never raises."""
    item = find(name)
    if item is None:
        return f"Unknown lookup '{name}'."
    try:
        module = importlib.import_module(f"{__name__}.{item.module}")
        return await module.report(str(text or "").strip(), ctx) or "(nothing)"
    except Exception as e:   # one plain line, whatever broke
        from .common import failure
        return failure(f"The {item.name} lookup", e)
