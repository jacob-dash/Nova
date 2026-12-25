// Everything about words that needs no connection: cutting her answers to fit
// a Discord message, the ! commands and what each is given, reading a
// reminder's time, and the question she asks before a tool runs.
use chrono::{Datelike, Local, TimeZone, Weekday};
use fancy_regex::Regex as Fancy;
use regex::Regex;
use serde_json::Value;
use std::sync::LazyLock;

pub const MESSAGE_ROOM: usize = 1900; // Discord takes 2000 characters a message

macro_rules! re {
    ($name:ident, $kind:ident, $pattern:expr) => {
        static $name: LazyLock<$kind> = LazyLock::new(|| $kind::new($pattern).unwrap());
    };
}

/// A string's length the way Discord (and JavaScript) counts it.
pub fn u16len(s: &str) -> usize {
    s.encode_utf16().count()
}

/// Where the first `n` such characters of `s` end, never inside one.
pub fn prefix_u16(s: &str, n: usize) -> usize {
    let mut count = 0;
    for (i, ch) in s.char_indices() {
        count += ch.len_utf16();
        if count > n {
            return i;
        }
    }
    s.len()
}

re!(STRAY_TAG, Regex, r"\[[a-z]{2,16}\][ \t]*");

/// Her reply without the body tags she made up. The known ones ([happy],
/// [nod]) are taken out by name (nova.rs); a model now and then invents one
/// ([shrug]), and that is not for reading either. Taken out: one lowercase
/// word in square brackets. Left alone: an index (list[i]), a markdown link
/// or reference ([text](url), [a][b]) and anything inside code.
pub fn without_stray_tags(raw: &str) -> String {
    let mut out = String::with_capacity(raw.len());
    let mut kept = 0;
    for found in STRAY_TAG.find_iter(raw) {
        let before = raw[..found.start()].chars().next_back();
        let close = found.start() + raw[found.start()..].find(']').unwrap_or(0);
        let after = raw[close + 1..].chars().next();
        let in_code = raw[..found.start()].matches('`').count() % 2 == 1;
        let attached = before.is_some_and(|c| c.is_alphanumeric() || matches!(c, '_' | ')' | ']'));
        if in_code || attached || matches!(after, Some('(' | '[')) {
            continue;
        }
        out.push_str(&raw[kept..found.start()]);
        kept = found.end();
    }
    out.push_str(&raw[kept..]);
    out
}

re!(SENTENCE_END, Fancy, r#"[.!?…]["')\]]*(?= )"#);
re!(LEADING_GAP, Regex, r"^(?:\s*\n| +)");
re!(FENCE, Regex, r"(?m)^```.{0,30}$");

/// Cut text into pieces of at most room characters, at the end of a paragraph
/// where there is one, else of a line, a sentence or a word. A code block that
/// is cut in two is closed in one piece and opened again in the next.
pub fn pieces(text: &str, room: usize) -> Vec<String> {
    let mut out = Vec::new();
    let mut rest = text.trim().to_string();
    let mut fence = String::new();
    while !rest.is_empty() {
        let body = if fence.is_empty() { rest.clone() } else { format!("{fence}\n{rest}") };
        if u16len(&body) <= room {
            out.push(body);
            break;
        }
        let most = room.saturating_sub(4).max(1); // leaves room to close a code block
        let head = &body[..prefix_u16(&body, most)];
        let small = |cut: Option<usize>| cut.is_none_or(|c| u16len(&head[..c]) * 2 < most);
        let mut cut = head.rfind("\n\n");
        if small(cut) {
            cut = cut.max(head.rfind('\n'));
        }
        if small(cut) {
            for m in SENTENCE_END.find_iter(head).flatten() {
                cut = cut.max(Some(m.end()));
            }
        }
        if small(cut) {
            cut = cut.max(head.rfind(' '));
        }
        let mut cut = if small(cut) { head.len() } else { cut.unwrap_or(head.len()) };
        if cut == 0 {
            cut = head.len().max(body.chars().next().map_or(1, char::len_utf8));
        }
        let mut piece = body[..cut].trim_end().to_string();
        rest = LEADING_GAP.replace(&body[cut..], "").into_owned();
        let fences: Vec<&str> = FENCE.find_iter(&piece).map(|m| m.as_str().trim_end()).collect();
        fence = if fences.len() % 2 == 1 { fences[fences.len() - 1].to_string() } else { String::new() };
        if !fence.is_empty() {
            piece.push_str("\n```");
        }
        out.push(piece);
    }
    out
}

/// What a tool call is about to do, as the page shows it under the tool's name
/// (describeCall in web/app.js). ev is Nova's tool_start event.
pub fn describe_call(ev: Option<&Value>) -> String {
    let Some(ev) = ev else { return String::new() };
    let shown = |v: Option<&Value>| match v {
        Some(Value::String(s)) => s.clone(),
        Some(Value::Null) | None => String::new(),
        Some(other) => other.to_string(),
    };
    let args = ev.get("args");
    match ev.get("name").and_then(Value::as_str) {
        Some("run_powershell") => shown(args.and_then(|a| a.get("command"))),
        Some("write_file") => format!(
            "{}\n\n{}",
            shown(args.and_then(|a| a.get("path"))),
            shown(args.and_then(|a| a.get("content")))
        ),
        _ => args
            .and_then(Value::as_object)
            .map(|m| m.values().map(|v| shown(Some(v))).collect::<Vec<_>>().join("\n"))
            .unwrap_or_default(),
    }
}

// What counts as the owner's answer to "may I?". Anything else is a new message.
re!(YES, Regex, r"(?i)^(y|yes|yep|yeah|yup|ok|okay|sure|allow|approve|approved|do it|go ahead|go for it)[.!]*$");
re!(NO, Regex, r"(?i)^(n|no|nope|nah|deny|denied|don'?t|do not|stop|cancel)[.!]*$");

/// Some(true) for a yes, Some(false) for a no, None for anything else.
pub fn yes_or_no(text: &str) -> Option<bool> {
    if YES.is_match(text) {
        Some(true)
    } else if NO.is_match(text) {
        Some(false)
    } else {
        None
    }
}

/// The question put to the owner before a tool runs. call is Nova's tool_start
/// event for it; reason is why this one call is risky, when the tool said.
pub fn ok_question(call: Option<&Value>, reason: Option<&str>, minutes: u64) -> String {
    let what = describe_call(call).replace("```", "'''").trim().to_string();
    let length = u16len(&what);
    let shown = if length > 1200 {
        format!("{}\n… ({} more characters)", &what[..prefix_u16(&what, 1200)], length - 1200)
    } else {
        what
    };
    let name = call.and_then(|c| c.get("name")).and_then(Value::as_str).filter(|n| !n.is_empty()).unwrap_or("a tool");
    let risk = reason.filter(|r| !r.is_empty()).map(|r| format!(" — careful, this could {r}")).unwrap_or_default();
    let mut lines = vec![format!("**I need your OK first.** I want to use `{name}`{risk}:")];
    if !shown.is_empty() {
        lines.push(format!("```\n{shown}\n```"));
    }
    lines.push(format!("Reply **yes** to let me or **no** to stop me. No answer in {minutes} minutes counts as no."));
    lines.join("\n")
}

/// The same question where other people can read it (a server channel, a
/// group chat): the tool's name only. What it would do (a command, a file's
/// content) goes to the owner's DM with the full question.
pub fn ok_notice(call: Option<&Value>, minutes: u64) -> String {
    let name: String = call
        .and_then(|c| c.get("name"))
        .and_then(Value::as_str)
        .unwrap_or("")
        .chars()
        .filter(|c| c.is_ascii_alphanumeric() || *c == '_' || *c == '-')
        .take(64)
        .collect();
    let name = if name.is_empty() { "a tool".to_string() } else { format!("`{name}`") };
    format!("**I need your OK first** to use {name}. The details are in our DM. Reply **yes** or **no**, here or there. No answer in {minutes} minutes counts as no.")
}

// ---------------------------------------------------------------- commands ----
// Messages that start with ! and one of these words are answered here and
// never reach Nova. Anything else, an unknown !word included, is conversation.
const COMMANDS: &[(&str, &str)] = &[
    ("help", "help"), ("commands", "help"),
    ("market", "market"), ("stock", "market"), ("ticker", "market"),
    ("calendar", "calendar"), ("cal", "calendar"), ("today", "calendar"),
    ("news", "news"),
    ("anime", "anime"), ("episodes", "anime"),
    ("animeadd", "animeadd"), ("animedel", "animedel"), ("animeremove", "animedel"),
    ("subdomains", "subdomains"), ("subdomain", "subdomains"), ("hosts", "hosts"), ("hostmap", "hosts"),
    ("whois", "whois"), ("rdap", "whois"),
    ("expand", "expand"), ("unshorten", "expand"),
    ("sherlock", "sherlock"), ("maigret", "maigret"),
    ("people", "people"), ("peoplesearch", "people"),
    ("idcrawl", "idcrawl"), ("registryfinder", "registryfinder"), ("findmypast", "findmypast"),
    ("peoplesources", "peoplesources"),
    ("phone", "phone"), ("telephone", "phone"), ("phoneinfo", "phoneinfo"),
    ("records", "records"), ("record", "records"),
    ("courts", "courts"), ("recordsources", "courts"),
    ("recordread", "recordread"), ("readrecord", "recordread"),
    ("ip", "ip"), ("geoip", "ip"),
    ("ipgeolocation", "ipgeolocation"),
    ("wifi", "wifi"), ("wireless", "wifi"),
    ("webcam", "webcam"),
    ("metadata", "metadata"), ("exif", "metadata"),
    ("github", "github"), ("ghemails", "github"),
    ("emails", "emails"), ("emailinfo", "emailinfo"),
    ("identity", "identity"), ("harvest", "harvest"), ("theharvester", "harvest"),
    ("vt", "vt"), ("virustotal", "vt"), ("urlscan", "urlscan"), ("exposure", "exposure"), ("breaches", "breaches"),
    ("investigations", "investigations"), ("research", "research"), ("researchjob", "researchjob"), ("briefing", "briefing"),
    ("wayback", "wayback"), ("pagecapture", "pagecapture"), ("pagewatch", "pagewatch"), ("company", "company"),
    ("reverse", "reverse"), ("tineye", "reverse"),
    ("privateurl", "privateurl"), ("expandproxy", "expandproxy"), ("dnssec", "dnssec"), ("dorks", "dorks"),
    ("discordsearch", "discordsearch"), ("discordarchive", "discordarchive"), ("risks", "risks"), ("kev", "kev"),
    ("signals", "signals"), ("canaries", "canaries"), ("workbench", "workbench"), ("ops", "ops"),
    // app/lookups (the registry in app/lookups/__init__.py lists these too)
    ("oracle", "oracle"), ("guided", "oracle"),
    ("accounts", "accounts"), ("emailaccounts", "accounts"), ("holehe", "accounts"),
    ("blackbird", "blackbird"), ("bb", "blackbird"),
    ("gravatar", "gravatar"),
    ("infostealer", "infostealer"), ("stealer", "infostealer"),
    ("discorduser", "discorduser"), ("duser", "discorduser"), ("snowflake", "discorduser"),
    ("steam", "steam"), ("steamid", "steam"),
    ("wallet", "wallet"), ("crypto", "wallet"), ("btc", "wallet"), ("eth", "wallet"),
    ("vin", "vin"),
    ("techstack", "techstack"), ("tech", "techstack"), ("site", "techstack"), ("fingerprint", "techstack"),
    ("mstenant", "mstenant"), ("tenant", "mstenant"), ("m365", "mstenant"),
    ("ipreputation", "ipreputation"), ("iprep", "ipreputation"), ("abuse", "ipreputation"),
    ("urlsafety", "urlsafety"), ("urlcheck", "urlsafety"), ("phishing", "urlsafety"),
    ("transcript", "transcript"), ("yt", "transcript"), ("captions", "transcript"),
    ("report", "report"), ("casereport", "report"),
    ("remind", "remind"), ("remindme", "remind"), ("reminder", "remind"),
    ("reminders", "reminders"),
    ("unremind", "unremind"),
    ("dailyreminder", "daily"), ("dailyremind", "daily"), ("daily", "daily"), ("everyday", "daily"),
    ("wakeup", "wakeup"), ("wakemeup", "wakeup"), ("alarm", "wakeup"),
    ("image", "image"), ("img", "image"), ("draw", "image"), ("imagine", "image"),
    ("brief", "brief"), ("morning", "brief"),
    ("claude-usage", "claudeusage"), ("claudeusage", "claudeusage"), ("limits", "claudeusage"),
    ("keys", "keys"), ("apikeys", "keys"),
    ("weblogin", "weblogin"),
    ("onlinehytale", "onlinehytale"), ("seenhytale", "seenhytale"), ("joindatehytale", "joindatehytale"), ("playtimehytale", "playtimehytale"), ("statshytale", "statshytale"), ("tpshytale", "tpshytale"),
    ("onlinemc", "onlinemc"), ("seenmc", "seenmc"), ("joindatemc", "joindatemc"), ("playtimemc", "playtimemc"), ("statsmc", "statsmc"), ("wisdommc", "wisdommc"),
    ("tpsmc", "tpsmc"), ("tpsminecraft", "tpsmc"),
];

fn canonical(word: &str) -> Option<&'static str> {
    COMMANDS.iter().find(|(alias, _)| *alias == word).map(|(_, name)| *name)
}

pub const SOURCE_LOOKUPS: &[&str] = &["wayback", "pagecapture", "pagewatch", "company", "reverse"];
/// app/lookups: lookup.py gets everything written as one argument and checks it.
pub const REGISTRY_LOOKUPS: &[&str] = &[
    "oracle", "accounts", "blackbird", "gravatar", "infostealer", "discorduser", "steam", "wallet", "vin", "techstack", "mstenant",
    "ipreputation", "urlsafety", "transcript", "report",
];
/// Of those, the ones about a person or a case: DM only, arguments not logged.
const REGISTRY_PRIVATE: &[&str] = &["oracle", "accounts", "blackbird", "gravatar", "infostealer", "report"];
const OPERATIONS: &[&str] = &[
    "privateurl", "expandproxy", "dnssec", "dorks", "discordsearch", "discordarchive", "risks", "kev", "signals",
    "canaries", "workbench", "ops",
];

// What !help posts: one line per command, in groups. A line whose command is
// not in COMMANDS is left out, so only commands that exist are listed.
const HELP_GROUPS: &[(&str, &[(&str, &str)])] = &[
    ("Game", &[
        ("onlinehytale", "`!onlinehytale` - who is online"),
        ("seenhytale", "`!seenhytale NAME` - when a player was last seen"),
        ("joindatehytale", "`!joindatehytale NAME` - when a player was first seen"),
        ("playtimehytale", "`!playtimehytale NAME` - a player's play time"),
        ("statshytale", "`!statshytale NAME` - a player's stats"),
        ("tpshytale", "`!tpshytale` - the Hytale server's ticks a second"),
        ("onlinemc", "`!onlinemc` - who is online on the Minecraft server"),
        ("seenmc", "`!seenmc NAME` - when a Minecraft player was last seen"),
        ("joindatemc", "`!joindatemc NAME` - when a Minecraft player was first seen"),
        ("playtimemc", "`!playtimemc NAME` - a Minecraft player's play time"),
        ("statsmc", "`!statsmc NAME` - a Minecraft player's stats"),
        ("wisdommc", "`!wisdommc NAME` - something a Minecraft player once said"),
        ("tpsmc", "`!tpsmc` (or `!tpsminecraft`) - the Minecraft server's ticks a second"),
    ]),
    ("Operations workbench (DM only)", &[
        ("privateurl", "`!privateurl URL` - local URL inspection; no target contact"),
        ("expandproxy", "`!expandproxy URL` - same as !expand"),
        ("dnssec", "`!dnssec DOMAIN` - validating resolver observations"),
        ("dorks", "`!dorks DOMAIN [PHRASE]` - scoped public Google queries"),
        ("discordsearch", "`!discordsearch ID_OR_NAME` - public web references"),
        ("discordarchive", "`!discordarchive ID_OR_TEXT` - search imported local messages"),
        ("risks", "`!risks` - local assets, controls and findings"),
        ("kev", "`!kev PRODUCT_OR_CVE` - CISA known exploited vulnerability matches"),
        ("signals", "`!signals [weather]` - saved observations or NOAA bulletins"),
        ("canaries", "`!canaries` - registered tokens and received alerts"),
        ("workbench", "`!workbench ACTION TEXT` - base64_encode, base64_decode, url_encode, url_decode, sha256, headers"),
        ("ops", "`!ops TOOL {\"action\":\"...\"}` - explicit operations action; `!ops` lists tools. Imports and create/sync work here"),
    ]),
    ("Research workspace", &[
        ("vt", "`!vt DOMAIN|IP|URL|HASH` - existing VirusTotal report"),
        ("urlscan", "`!urlscan DOMAIN|IP|URL` - existing website scans"),
        ("exposure", "`!exposure PUBLIC_IP` - Shodan InternetDB observations"),
        ("breaches", "`!breaches EMAIL` - known data breaches for an email (XposedOrNot, free; DM only; sends the address to XposedOrNot)"),
        ("investigations", "`!investigations` - saved investigations (DM only)"),
        ("research", "`!research QUERY` - search saved findings (DM only)"),
        ("researchjob", "`!researchjob [ID]` - saved research job status (DM only)"),
        ("briefing", "`!briefing` - news, markets, reminders and research updates (DM only)"),
    ]),
    ("Web, company and image research (DM only)", &[
        ("wayback", "`!wayback URL`, `!wayback read URL DATE`, `!wayback compare URL DATE DATE`"),
        ("pagecapture", "`!pagecapture URL [--selector CSS] [--case ID]` - readable page text"),
        ("pagewatch", "`!pagewatch` - webpage watches; `!pagewatch --help` for create and change history"),
        ("company", "`!company NAME` - company registry; `!company --help` for exact lookups"),
        ("reverse", "`!reverse` - manual search links; `!reverse --submit [IMAGE_URL]` or attach one image to search SauceNAO (anime, manga, art) or TinEye"),
    ]),
    ("People and telephone search", &[
        ("people", "`!people NAME [--source idcrawl|registryfinder|findmypast]` - indexed public matches; `!people --help`"),
        ("idcrawl", "`!idcrawl NAME` - IDCrawl indexed profiles"),
        ("registryfinder", "`!registryfinder NAME` - gift registries (OSINT Framework entry)"),
        ("findmypast", "`!findmypast NAME` - indexed genealogy records; full records may require subscription"),
        ("peoplesources", "`!peoplesources` - people and phone-service directory with access notes"),
        ("phone", "`!phone NUMBER [--region US]` - validation and public web mentions; use +countrycode or region"),
        ("phoneinfo", "`!phoneinfo NUMBER [--region US]` - local country/type metadata; no owner or live location"),
    ]),
    ("Public records", &[
        ("records", "`!records QUERY [--state PA] [--source recap]` - search; `!records --help` for filters"),
        ("courts", "`!courts [STATE]` - official sources; also `!recordsources --category property --state PA`"),
        ("recordread", "`!recordread URL [--start NUMBER]` - read a result; text pages only"),
    ]),
    ("Lookups", &[
        ("brief", "`!brief` - your morning brief: coding agents since last time, today, weather, mail, news, markets (DM only)"),
        ("claudeusage", "`!claude-usage` - how much of your Claude subscription's 5-hour and weekly limits is used and left, and when each resets (also `!limits`, DM only)"),
        ("keys", "`!keys [check]` - which API keys in your apps still work, from NetGuard's checks; `check` tries them all again now. I also tell you when one stops working (DM only)"),
        ("market", "`!market [TICKER] [RANGE]` - the Market Wall, or one ticker. Ranges: 5D 1M 3M 6M 1Y 2Y 5Y 10Y MAX"),
        ("calendar", "`!calendar [tomorrow|week|DAYS]` - your calendar, today unless you say"),
        ("news", "`!news [WORDS]` - the biggest stories on NewsMap, or the ones that mention WORDS"),
        ("anime", "`!anime [TITLE]` - next episodes of what you're watching, or of one title"),
        ("animeadd", "`!animeadd TITLE [STATUS]` - put a show on your AniList list (Planning unless you say watching, completed, paused, dropped or rewatching)"),
        ("animedel", "`!animedel TITLE` (alias `!animeremove`) - find a show on your list; `!animedel #ID` then removes it"),
        ("weather", "`!weather [CITY]` - the weather now and the next few days"),
        ("subdomains", "`!subdomains DOMAIN` - known subdomains from public records (historical, incomplete)"),
        ("hosts", "`!hosts DOMAIN` - which known subdomains resolve, grouped by IP, with exposure and dangling CNAMEs"),
        ("whois", "`!whois DOMAIN` - public domain registration details (RDAP)"),
        ("expand", "`!expand URL` - follows the redirects through Tor, never from your IP (DM only)"),
        ("sherlock", "`!sherlock USER [GitHub,Reddit]` - public username matches and a text report"),
        ("maigret", "`!maigret USER [GitHub,Reddit]` - the same username search with maigret (top 1500 of about 3000 sites) and a text report"),
        ("ip", "`!ip [ADDRESS]` - approximate location, ISP/ASN; omit ADDRESS for your IP (DM only)"),
        ("ipgeolocation", "`!ipgeolocation ADDRESS` - approximate network location of one public IPv4/IPv6 address: country, region, city, ISP, ASN, timezone"),
        ("github", "`!github URL [--no-commits]` - public email candidates with source links"),
        ("emails", "`!emails DOMAIN` - public email candidates from search snippets with sources"),
        ("emailinfo", "`!emailinfo EMAIL_OR_DOMAIN` - MX, SPF and DMARC; does not verify a mailbox"),
        ("identity", "`!identity GITHUB_USER` - public linked accounts and GPG key identities"),
        ("harvest", "`!harvest DOMAIN [crtsh,certspotter]` - optional local theHarvester; passive sources only"),
    ]),
    ("OSINT lookups", &[
        ("oracle", "`!oracle TEXT` - paste notes or several clues; I pick out every identifier, run the lookups that fit and give one sourced brief (DM only)"),
        ("accounts", "`!accounts EMAIL` - which sites have an account registered to EMAIL (holehe; asks each site's sign-up or reset check, DM only)"),
        ("blackbird", "`!blackbird EMAIL|USERNAME` - which sites have an account for an email or username (Blackbird; usernames use the WhatsMyName list, DM only)"),
        ("gravatar", "`!gravatar EMAIL` - the public Gravatar profile tied to EMAIL: name, avatar, bio, linked accounts (DM only)"),
        ("infostealer", "`!infostealer EMAIL|DOMAIN|USERNAME` - is it in infostealer logs: counts and dates, never credentials (Hudson Rock, DM only)"),
        ("discorduser", "`!discorduser ID` - a Discord account from its numeric ID: creation date, name, avatar, banner, badges, bot or not"),
        ("steam", "`!steam ID|NAME|URL` - a public Steam profile: name, level, created, games, bans"),
        ("wallet", "`!wallet ADDRESS` - a public Bitcoin or Ethereum address: balance, transactions, first and last activity"),
        ("vin", "`!vin VIN` - decode a 17-character vehicle number: make, model, year, plant, specs, open recalls (NHTSA)"),
        ("techstack", "`!techstack DOMAIN|URL` - TLS certificate, security headers, server and framework hints, robots.txt and sitemap paths"),
        ("mstenant", "`!mstenant DOMAIN` - does the domain use Microsoft 365 / Entra: tenant ID, region, managed or federated sign-in"),
        ("ipreputation", "`!ipreputation ADDRESS` - abuse reports and scanner tags for one public IP (SANS ISC DShield, InternetDB, AbuseIPDB with a key)"),
        ("urlsafety", "`!urlsafety URL` - is it on malware or phishing blocklists (URLhaus, OpenPhish, Safe Browsing with a key); never visits it"),
        ("transcript", "`!transcript URL [LANG]` - the text of a public YouTube video's captions"),
        ("report", "`!report INVESTIGATION_ID` - one investigation as a clean shareable HTML page (and PDF when Edge is there); `!report` lists them (DM only)"),
    ]),
    ("PC information (DM only)", &[
        ("wifi", "`!wifi [nearby]` - Wi-Fi status or nearby networks on Nova's PC"),
        ("webcam", "`!webcam` - camera devices/drivers; no recording"),
        ("metadata", "`!metadata URL` - inspect a linked original; also accepts an attached image or local PATH (`!exif`)"),
    ]),
    ("Pictures", &[
        ("image", "`!image [square|portrait|landscape] [low|medium|high] WHAT` - I make a picture of WHAT and post it here (also `!draw`). Or just ask me for one in our DM"),
    ]),
    ("Reminders", &[
        ("remind", "`!remind WHEN WHAT` - set one. WHEN is like 20m, 1h30m, 6:30pm or tomorrow 9am"),
        ("reminders", "`!reminders` - what is waiting"),
        ("unremind", "`!unremind NUMBER` - cancel one"),
        ("daily", "`!dailyreminder [weekdays] TIME WHAT` - every day (or every weekday) at TIME, like `!dailyreminder 10am wake me up, I have to work`"),
        ("wakeup", "`!wakeup [weekdays] TIME [WHAT]` - a daily wake-up call: I ring you until you answer, then give you the morning brief. A daily reminder that says wake or get up is one too"),
    ]),
    ("My page in a browser (DM only)", &[
        ("weblogin", "`!weblogin` - the link to my page in a browser, from anywhere (sign in at spherein.space); `!weblogin off` closes every open page"),
    ]),
];
const HELP_CALLS: (&str, &[&str]) = ("Calls (in my call account's DM)", &[
    "`!call` - I ring you",
    "`!hangup` - I leave the call",
    "I learn your voice automatically on your first call. Speak alone for about 20 seconds; later calls reuse your saved voiceprint.",
    "`!forgetvoice` - I delete your voiceprint and learn it again automatically on your next call",
]);

/// The !help reply. calls says whether the call account is signed in.
pub fn help_text(calls: bool) -> String {
    let mut out = vec!["**Commands** (direct lookups, without the language model)".to_string()];
    for (title, rows) in HELP_GROUPS {
        let lines: Vec<&str> = rows.iter().filter(|(name, _)| canonical(name) == Some(*name)).map(|(_, line)| *line).collect();
        if !lines.is_empty() {
            out.push(format!("\n**{title}**\n{}", lines.join("\n")));
        }
    }
    if calls {
        out.push(format!("\n**{}**\n{}", HELP_CALLS.0, HELP_CALLS.1.join("\n")));
    }
    out.push("\n`!drop` - in the channel of a tracked 4chan thread: stops tracking it and deletes the channel\n`!help` - this list".to_string());
    out.push("Commands are for you only. PC information and your own IP require our DM; public lookups, pictures and reminders also work in channels I can read. Due reminders come to our DM. To talk to me in a channel, mention me or reply to me.".to_string());
    out.join("\n")
}

// A command word may be hyphenated (!claude-usage).
re!(COMMAND, Regex, r"(?is)^!([a-z]+(?:-[a-z]+)*)(?:\s+(.*))?$");

/// (name, rest) when text is one of the commands above, else None.
pub fn command_in(text: &str) -> Option<(&'static str, String)> {
    let m = COMMAND.captures(text)?;
    let name = canonical(&m[1].to_lowercase())?;
    Some((name, m.get(2).map_or("", |r| r.as_str()).trim().to_string()))
}

/// Whether a command reads something that must stay in the DM.
pub fn private_lookup(name: &str, rest: &str) -> bool {
    SOURCE_LOOKUPS.contains(&name)
        || name == "expand"
        || OPERATIONS.contains(&name)
        || REGISTRY_PRIVATE.contains(&name)
        || ["wifi", "webcam", "metadata", "breaches", "investigations", "research", "researchjob", "briefing", "brief", "claudeusage", "weblogin", "keys", "calendar", "reminders", "unremind"].contains(&name)
        || (name == "ip" && rest.trim().is_empty())
}

/// Commands whose arguments are left out of the log.
pub fn quiet_in_log(name: &str) -> bool {
    ["breaches", "research", "ops", "privateurl", "expandproxy", "discordsearch", "discordarchive", "workbench", "canaries", "wayback", "pagecapture", "pagewatch", "company", "reverse"].contains(&name)
        || REGISTRY_PRIVATE.contains(&name)
}

/// How long lookup.py may take for one command, in seconds.
pub fn lookup_seconds(what: &str) -> u64 {
    match what {
        "sherlock" | "maigret" => 200,
        "harvest" => 175,
        "hosts" => 110,
        "report" => 90,
        "oracle" | "blackbird" => 170,
        "accounts" => 150,
        "records" | "wayback" | "reverse" => 75,
        _ => 60,
    }
}

re!(ANGLED, Regex, r"^<([^<>]+)>$");
re!(HEX16, Regex, r"^[a-f0-9]{16}$");
re!(TICKER, Regex, r"^[$^]?[A-Za-z0-9.=-]{1,12}$");
re!(CALENDAR_WORD, Regex, r"^(today|tomorrow|week|\d{1,2})$");

fn unangled(word: &str) -> String {
    ANGLED.replace(word, "$1").into_owned()
}

/// The arguments lookup.py is given for one of the lookup commands, or (Err) a
/// line of text to post instead when what was written cannot be right.
pub fn lookup_words(name: &str, rest: &str) -> Result<Vec<String>, String> {
    let one = |s: &str| Ok(vec![s.to_string()]);
    if SOURCE_LOOKUPS.contains(&name) {
        return if u16len(rest) <= 4000 { one(rest) } else { Err("Use a shorter research command.".into()) };
    }
    if OPERATIONS.contains(&name) {
        return if u16len(rest) <= 24000 { one(rest) } else { Err("Use a smaller operations request.".into()) };
    }
    if REGISTRY_LOOKUPS.contains(&name) {
        return if u16len(rest) <= 4000 { one(rest) } else { Err(format!("That is too long for `!{name}`.")) };
    }
    if ["vt", "urlscan", "exposure", "breaches"].contains(&name) {
        return if !rest.is_empty() && u16len(rest) <= 2048 && !rest.chars().any(char::is_whitespace) {
            Ok(vec![unangled(rest)])
        } else {
            Err(format!("Use `!{name} TARGET`."))
        };
    }
    if name == "research" {
        return if !rest.is_empty() && u16len(rest) <= 500 { one(rest) } else { Err("Use `!research QUERY`.".into()) };
    }
    if name == "researchjob" {
        return if rest.is_empty() {
            Ok(vec![])
        } else if HEX16.is_match(rest) {
            one(rest)
        } else {
            Err("Use `!researchjob [ID]`.".into())
        };
    }
    if name == "weblogin" {
        return match rest.to_lowercase().as_str() {
            "" => Ok(vec![]),
            "off" => one("off"),
            _ => Err("Use `!weblogin` or `!weblogin off`.".into()),
        };
    }
    if name == "claudeusage" {
        return if rest.is_empty() { Ok(vec![]) } else { Err("Use `!claude-usage` without arguments.".into()) };
    }
    if name == "keys" {
        return match rest.to_lowercase().as_str() {
            "" => Ok(vec![]),
            "check" => Ok(vec!["check".into()]),
            _ => Err("Use `!keys` or `!keys check`.".into()),
        };
    }
    if ["investigations", "briefing", "brief"].contains(&name) {
        return if rest.is_empty() { Ok(vec![]) } else { Err(format!("Use `!{name}` without arguments.")) };
    }
    // Quoted county/state names and the whole query are kept as written; Python
    // checks these options. It gets one literal argument, never shell code.
    if ["records", "courts", "recordread", "people", "idcrawl", "registryfinder", "findmypast", "peoplesources", "phone", "phoneinfo"].contains(&name) {
        return one(rest);
    }
    let words: Vec<String> = rest.split_whitespace().map(str::to_string).collect();
    match name {
        "emails" | "emailinfo" | "identity" => {
            if words.len() == 1 {
                Ok(words)
            } else {
                Err(format!("Use `!{name} {}`.", if name == "identity" { "GITHUB_USER" } else { "example.com" }))
            }
        }
        "harvest" => {
            if (1..=2).contains(&words.len()) { Ok(words) } else { Err("Use `!harvest example.com [crtsh,certspotter]`.".into()) }
        }
        "metadata" => {
            let mut file = rest;
            let first = file.chars().next();
            if file.len() >= 2 && matches!(first, Some('"') | Some('\'')) && file.ends_with(first.unwrap()) {
                file = &file[1..file.len() - 1];
            }
            let file = unangled(file.trim());
            if file.is_empty() {
                Err("Use `!metadata https://example.com/original.jpg`, attach an image to the same message, or give a local file path.".into())
            } else {
                Ok(vec![file])
            }
        }
        "ip" => {
            if words.len() <= 1 { Ok(words) } else { Err("Use it like `!ip` or `!ip 8.8.8.8`.".into()) }
        }
        // The title and status, as written: lookup.py reads them (a trailing status word, #ID for an exact show).
        "animeadd" | "animedel" => {
            if !words.is_empty() && u16len(rest) <= 300 {
                Ok(words)
            } else if name == "animeadd" {
                Err("Use it like `!animeadd Frieren` (adds to Planning) or `!animeadd Frieren watching`. `!animeadd #ID [status]` picks an exact AniList id.".into())
            } else {
                Err("Use `!animedel TITLE` to find the entry on your list, then `!animedel #ID` to remove it.".into())
            }
        }
        // One word, as written: lookup.py (app/ipgeo.py) checks it is a public address.
        "ipgeolocation" => {
            if words.len() == 1 {
                Ok(words)
            } else {
                Err("Use `!ipgeolocation ADDRESS` with one literal IPv4 or IPv6 address, like `!ipgeolocation 8.8.8.8`.".into())
            }
        }
        "wifi" => {
            if words.is_empty() || (words.len() == 1 && words[0].eq_ignore_ascii_case("nearby")) {
                Ok(words.iter().map(|w| w.to_lowercase()).collect())
            } else {
                Err("Use `!wifi` or `!wifi nearby`.".into())
            }
        }
        "webcam" => {
            if words.is_empty() { Ok(vec![]) } else { Err("Use `!webcam` (no arguments).".into()) }
        }
        "github" => {
            if words.is_empty() || words.len() > 2 || (words.len() == 2 && words[1] != "--no-commits") {
                return Err("Use `!github https://github.com/OWNER/REPO [--no-commits]`.".into());
            }
            let mut out = vec![unangled(&words[0])];
            out.extend(words[1..].iter().cloned());
            Ok(out)
        }
        "sherlock" | "maigret" => {
            if words.is_empty() || words.len() > 41 {
                return Err(format!("Use it like `!{name} USERNAME` or `!{name} USERNAME GitHub,Reddit`."));
            }
            Ok(vec![words[0].clone(), words[1..].join(" ")])
        }
        "subdomains" | "hosts" | "whois" | "expand" => {
            let example = if name == "expand" { "https://example.com/link" } else { "example.com" };
            if words.len() != 1 {
                return Err(format!("Use it like `!{name} {example}`."));
            }
            // Discord's angle brackets suppress embeds; they are not part of the URL.
            Ok(vec![unangled(&words[0])])
        }
        "market" => {
            if words.len() > 2 || words.iter().any(|w| !TICKER.is_match(w)) {
                return Err("Use it like `!market`, `!market NVDA` or `!market NVDA 1M`.".into());
            }
            Ok(words)
        }
        "calendar" => {
            let word = words.first().map_or("today".to_string(), |w| w.to_lowercase());
            if words.len() > 1 || !CALENDAR_WORD.is_match(&word) {
                return Err("Use it like `!calendar`, `!calendar tomorrow`, `!calendar week` or `!calendar 14` (days).".into());
            }
            Ok(match word.as_str() {
                // the PC's own date, as the calendar counts
                "tomorrow" => vec!["1".into(), (Local::now() + chrono::Duration::days(1)).format("%Y-%m-%d").to_string()],
                "today" => vec!["1".into()],
                "week" => vec!["7".into()],
                days => vec![days.parse::<u32>().unwrap_or(1).clamp(1, 60).to_string()],
            })
        }
        _ => Ok(words.into_iter().take(12).collect()), // news and anime: words to look for
    }
}

pub const IMAGE_USAGE: &str = "Tell me what to draw, like `!image a fox reading under a lamp, watercolor` or `!image landscape high a rainy neon street at night`.";

/// "landscape high a rainy street" -> (shape, quality, prompt). The leading
/// words are only taken as settings when a description follows them.
pub fn image_words(rest: &str) -> (String, String, String) {
    let mut words: Vec<&str> = rest.split_whitespace().collect();
    let (mut shape, mut quality) = ("auto".to_string(), "-".to_string());
    while words.len() > 1 {
        let word = words[0].to_lowercase();
        if shape == "auto" && ["square", "portrait", "tall", "landscape", "wide"].contains(&word.as_str()) {
            shape = match word.as_str() { "tall" => "portrait".into(), "wide" => "landscape".into(), _ => word };
        } else if quality == "-" && ["low", "medium", "high", "draft", "hd"].contains(&word.as_str()) {
            quality = match word.as_str() { "draft" => "low".into(), "hd" => "high".into(), _ => word };
        } else {
            break;
        }
        words.remove(0);
    }
    (shape, quality, words.join(" "))
}

/// What a file really is, by its first bytes: png, jpg, gif, webp or None.
pub fn picture_kind(data: &[u8]) -> Option<&'static str> {
    if data.len() < 12 {
        None
    } else if data[..4] == [0x89, 0x50, 0x4e, 0x47] {
        Some("png")
    } else if data[..3] == [0xff, 0xd8, 0xff] {
        Some("jpg")
    } else if data.starts_with(b"GIF8") {
        Some("gif")
    } else if data.starts_with(b"RIFF") && &data[8..12] == b"WEBP" {
        Some("webp")
    } else {
        None
    }
}

// ---- reminders.
re!(DURATION, Fancy, r"(?i)^(\d+(?:\.\d+)?)\s*(seconds?|secs?|s|minutes?|mins?|m|hours?|hrs?|h|days?|d)(?![a-z])[\s,]*(?:and\s+)?");
re!(CLOCK, Fancy, r"(?i)^(?:(today|tomorrow)\s+)?(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?(?![a-z0-9:])\s*");
re!(BARE_MINUTES, Fancy, r"^(\d{1,4})\s+(?=\S)");
re!(LEAD_ME, Regex, r"(?i)^me\s+");
re!(LEAD_IN, Regex, r"(?i)^in\s+");
re!(LEAD_AT, Regex, r"(?i)^at\s");
re!(LEAD_TO, Regex, r"(?i)^(to|that)\s+");
pub const REMIND_USAGE: &str = "Tell me when and what, like `!remind 20m take the pizza out`, `!remind 1h30m call mom`, `!remind 6:30pm leave for dinner` or `!remind tomorrow 9am dentist`.";
const DAY_MS: f64 = 86400e3;

/// The PC's local date of `from` (ms), at hour:minute, in ms.
fn local_at(from: f64, hour: u32, minute: u32, next_day: bool) -> f64 {
    let Some(base) = Local.timestamp_millis_opt(from as i64).single() else { return from };
    let mut date = base.date_naive();
    if next_day {
        date = date.succ_opt().unwrap_or(date);
    }
    let Some(naive) = date.and_hms_opt(hour, minute, 0) else { return from };
    let found = Local.from_local_datetime(&naive);
    found.earliest().or_else(|| found.latest()).map_or(from, |t| t.timestamp_millis() as f64)
}

/// "20m take the pizza out" -> (due in ms, text), or the line to post instead.
/// A time on the clock is the PC's local time and means the next time it reads
/// that; without am or pm, an hour up to 12 means whichever comes first.
pub fn parse_reminder(input: &str, now: f64) -> Result<(f64, String), String> {
    let mut rest = LEAD_ME.replace(input.trim(), "").into_owned();
    let span = LEAD_IN.replace(&rest, "").into_owned();
    let (mut left, mut ms) = (span.as_str(), 0f64);
    while let Ok(Some(m)) = DURATION.captures(left) {
        let unit = match m[2].chars().next().map(|c| c.to_ascii_lowercase()) {
            Some('s') => 1e3,
            Some('m') => 60e3,
            Some('h') => 3600e3,
            _ => DAY_MS,
        };
        ms += m[1].parse::<f64>().unwrap_or(0.0) * unit;
        left = &left[m.get(0).unwrap().end()..];
    }
    let due;
    if left.len() != span.len() {
        due = now + ms;
        rest = left.to_string();
    } else if let Some(m) = CLOCK.captures(&rest).ok().flatten().filter(|m| {
        m.get(1).is_some() || m.get(3).is_some() || m.get(4).is_some() || LEAD_AT.is_match(&rest)
    }) {
        let hour: u32 = m[2].parse().unwrap_or(99);
        let minute: u32 = m.get(3).map_or(0, |x| x.as_str().parse().unwrap_or(99));
        let half = m.get(4).and_then(|x| x.as_str().chars().next()).map(|c| c.to_ascii_lowercase());
        if hour > 23 || minute > 59 || (half.is_some() && !(1..=12).contains(&hour)) {
            return Err(format!("I can't read \"{}\" as a time. {REMIND_USAGE}", m[0].trim()));
        }
        let hours: Vec<u32> = match half {
            Some(h) => vec![hour % 12 + if h == 'p' { 12 } else { 0 }],
            None if (1..=12).contains(&hour) => vec![hour % 12, hour % 12 + 12],
            None => vec![hour],
        };
        let tomorrow = m.get(1).is_some_and(|d| d.as_str().eq_ignore_ascii_case("tomorrow"));
        let from = if tomorrow { local_at(now, 0, 0, true) } else { now };
        due = hours
            .iter()
            .map(|&h| {
                let at = local_at(from, h, minute, false);
                if at > from || (tomorrow && at == from) { at } else { at + DAY_MS }
            })
            .fold(f64::INFINITY, f64::min);
        let end = m.get(0).unwrap().end();
        rest = rest[end..].to_string();
    } else if let Ok(Some(m)) = BARE_MINUTES.captures(&rest) {
        due = now + m[1].parse::<f64>().unwrap_or(0.0) * 60e3; // a bare number is minutes
        let end = m.get(0).unwrap().end();
        rest = rest[end..].to_string();
    } else {
        return Err(REMIND_USAGE.to_string());
    }
    let text = LEAD_TO.replace(&rest, "").trim().to_string();
    if text.is_empty() {
        return Err(format!("What should I remind you of? {REMIND_USAGE}"));
    }
    if due - now < 1e3 {
        return Err("That is no time at all. Give me at least a second.".into());
    }
    if due - now > 366.0 * DAY_MS {
        return Err("That is more than a year away, which is further than I keep reminders.".into());
    }
    Ok((due, text[..prefix_u16(&text, 1500)].to_string()))
}

// ---- daily reminders: the same time every day, or every weekday. One that
// mentions waking up (or set with !wakeup) is a wake-up call: she keeps
// ringing until the owner answers and then gives them the morning brief.
re!(DAILY_DAYS, Regex, r"(?i)^(?:(?:every|each|on)\s+)?(day|daily|everyday|weekdays?|workdays?)\b[\s,]*");
re!(DAILY_CLOCK, Fancy, r"(?i)^(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?(?![a-z0-9:])[\s,]*");
re!(WAKE_WORDS, Regex, r"(?i)\b(wake|waking|get\s+up|alarm)\b");
pub const DAILY_USAGE: &str = "Tell me the time and what, like `!dailyreminder 10am wake me up, I have to work` or `!dailyreminder weekdays 7:30am leave for work`. Without am or pm the time is on the 24-hour clock.";
pub const WAKE_TEXT: &str = "time to get up";

#[derive(Debug, PartialEq)]
pub struct Daily {
    pub due: f64,
    pub hour: u32,
    pub minute: u32,
    pub weekdays: bool,
    pub wake: bool,
    pub text: String,
}

fn weekend(ms: f64) -> bool {
    Local.timestamp_millis_opt(ms as i64).single().is_some_and(|t| matches!(t.weekday(), Weekday::Sat | Weekday::Sun))
}

/// The first time after `after` (ms) that the clock reads hour:minute, on a
/// weekday when weekdays is set.
pub fn next_daily(after: f64, hour: u32, minute: u32, weekdays: bool) -> f64 {
    let mut day = after;
    for _ in 0..8 {
        let at = local_at(day, hour, minute, false);
        if at > after && !(weekdays && weekend(at)) {
            return at;
        }
        day = local_at(day, 12, 0, true); // noon the next day: clear of clock changes
    }
    after + DAY_MS
}

/// "weekdays 10am wake me up" -> Daily, or the line to post instead. wake:
/// set with !wakeup, where the words may be left out.
pub fn parse_daily(input: &str, now: f64, wake: bool) -> Result<Daily, String> {
    let mut rest = LEAD_ME.replace(input.trim(), "").into_owned();
    let mut weekdays = false;
    if let Some(m) = DAILY_DAYS.captures(&rest) {
        weekdays = m[1].to_ascii_lowercase().starts_with('w');
        rest = rest[m.get(0).unwrap().end()..].to_string();
    }
    let Ok(Some(m)) = DAILY_CLOCK.captures(&rest) else { return Err(DAILY_USAGE.to_string()) };
    let hour: u32 = m[1].parse().unwrap_or(99);
    let minute: u32 = m.get(2).map_or(0, |x| x.as_str().parse().unwrap_or(99));
    let half = m.get(3).and_then(|x| x.as_str().chars().next()).map(|c| c.to_ascii_lowercase());
    if hour > 23 || minute > 59 || (half.is_some() && !(1..=12).contains(&hour)) {
        return Err(format!("I can't read \"{}\" as a time. {DAILY_USAGE}", m[0].trim()));
    }
    let hour = match half {
        Some(h) => hour % 12 + if h == 'p' { 12 } else { 0 },
        None => hour,
    };
    let end = m.get(0).unwrap().end();
    rest = rest[end..].to_string();
    if let Some(m) = DAILY_DAYS.captures(&rest) {
        weekdays = weekdays || m[1].to_ascii_lowercase().starts_with('w'); // "10am weekdays ..."
        rest = rest[m.get(0).unwrap().end()..].to_string();
    }
    let mut text = LEAD_TO.replace(&rest, "").trim().to_string();
    if text.is_empty() {
        if !wake {
            return Err(format!("What should I remind you of? {DAILY_USAGE}"));
        }
        text = WAKE_TEXT.to_string();
    }
    let wake = wake || WAKE_WORDS.is_match(&text);
    let text = text[..prefix_u16(&text, 1500)].to_string();
    Ok(Daily { due: next_daily(now, hour, minute, weekdays), hour, minute, weekdays, wake, text })
}

/// "every day at 10:00 AM" or "every weekday at 7:30 AM".
pub fn daily_words(hour: u32, minute: u32, weekdays: bool) -> String {
    let (h12, half) = (if hour.is_multiple_of(12) { 12 } else { hour % 12 }, if hour < 12 { "AM" } else { "PM" });
    format!("every {} at {h12}:{minute:02} {half}", if weekdays { "weekday" } else { "day" })
}

/// A moment as Discord shows it in the reader's own time zone, with how far off it is.
pub fn stamp(ms: f64) -> String {
    let s = (ms / 1000.0).round() as i64;
    format!("<t:{s}:f> (<t:{s}:R>)")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_tag_she_made_up_is_not_posted() {
        assert_eq!(without_stray_tags("[shrug] Turns out I can't."), "Turns out I can't.");
        assert_eq!(without_stray_tags("Fine. [shrug] Whatever.\n\n[facepalm] Really."), "Fine. Whatever.\n\nReally.");
        // What is not a tag stays: an index, a link, a reference, code, a number, capitals.
        for kept in ["list[i] and row[index]", "[the page](https://example.com)", "[one][two]", "`git commit [options]`", "```\nrun [options]\n```", "see [1] and [TODO]", "[two words]"] {
            assert_eq!(without_stray_tags(kept), kept);
        }
    }

    #[test]
    fn short_text_is_one_piece() {
        assert_eq!(pieces("  hello  ", MESSAGE_ROOM), vec!["hello"]);
        assert!(pieces("   ", MESSAGE_ROOM).is_empty());
    }

    #[test]
    fn long_text_is_cut_at_a_paragraph_and_fits() {
        let text = format!("{}\n\n{}", "a ".repeat(600).trim(), "b ".repeat(600).trim());
        let out = pieces(&text, MESSAGE_ROOM);
        assert_eq!(out.len(), 2);
        assert!(out[0].ends_with('a') && out[1].starts_with('b'));
        assert!(out.iter().all(|p| u16len(p) <= MESSAGE_ROOM));
    }

    #[test]
    fn a_cut_code_block_is_closed_and_reopened() {
        let text = format!("```py\n{}```", "print('x')\n".repeat(300));
        let out = pieces(&text, MESSAGE_ROOM);
        assert!(out.len() > 1);
        assert!(out[0].ends_with("\n```"));
        assert!(out[1].starts_with("```py\n"));
        assert!(out.iter().all(|p| u16len(p) <= MESSAGE_ROOM));
    }

    #[test]
    fn an_unbroken_run_is_cut_anywhere() {
        let out = pieces(&"x".repeat(5000), MESSAGE_ROOM);
        assert_eq!(out.iter().map(|p| p.len()).sum::<usize>(), 5000);
        assert!(out.iter().all(|p| u16len(p) <= MESSAGE_ROOM));
    }

    #[test]
    fn commands_are_recognised() {
        assert_eq!(command_in("!stock NVDA 1M"), Some(("market", "NVDA 1M".to_string())));
        assert_eq!(command_in("!HELP"), Some(("help", String::new())));
        assert_eq!(command_in("!nonsense x"), None);
        assert_eq!(command_in("hello !help"), None);
        assert_eq!(command_in("!remind 20m a\nb"), Some(("remind", "20m a\nb".to_string())));
        for written in ["!claude-usage", "!claudeusage", "!limits", "!Claude-Usage  "] {
            assert_eq!(command_in(written.trim_end()), Some(("claudeusage", String::new())), "{written}");
        }
        for written in ["!claude-", "!-limits", "!claude--usage", "!claude-usages", "!help-me"] {
            assert_eq!(command_in(written), None, "{written}");
        }
        assert_eq!(lookup_words("claudeusage", ""), Ok(vec![]));
        assert_eq!(lookup_words("claudeusage", "now"), Err("Use `!claude-usage` without arguments.".into()));
        assert!(private_lookup("claudeusage", "") && help_text(false).contains("`!claude-usage`"));
        assert_eq!(command_in("!apikeys"), Some(("keys", String::new())));
        assert_eq!(lookup_words("keys", "Check"), Ok(vec!["check".into()]));
        assert!(lookup_words("keys", "now").is_err() && private_lookup("keys", "") && help_text(false).contains("`!keys [check]`"));
    }

    #[test]
    fn lookup_arguments() {
        assert_eq!(lookup_words("market", "NVDA 1M"), Ok(vec!["NVDA".into(), "1M".into()]));
        assert!(lookup_words("market", "a b c").is_err());
        assert_eq!(lookup_words("whois", "<example.com>"), Ok(vec!["example.com".into()]));
        assert_eq!(lookup_words("calendar", "week"), Ok(vec!["7".into()]));
        assert_eq!(lookup_words("calendar", "99"), Ok(vec!["60".into()]));
        assert_eq!(lookup_words("sherlock", "bob GitHub, Reddit"), Ok(vec!["bob".into(), "GitHub, Reddit".into()]));
        assert_eq!(lookup_words("metadata", "\"C:\\a b.jpg\""), Ok(vec!["C:\\a b.jpg".into()]));
        assert!(lookup_words("webcam", "now").is_err());
        assert!(private_lookup("ip", "") && !private_lookup("ip", "8.8.8.8"));
        assert_eq!(command_in("!ipgeolocation 192.99.92.129"), Some(("ipgeolocation", "192.99.92.129".to_string())));
        assert_eq!(lookup_words("ipgeolocation", "2001:4860:4860::8888"), Ok(vec!["2001:4860:4860::8888".into()]));
        assert!(lookup_words("ipgeolocation", "").is_err() && lookup_words("ipgeolocation", "8.8.8.8 1.1.1.1").is_err());
        assert!(help_text(false).contains("`!ipgeolocation ADDRESS`"));
        // app/lookups: aliases, one literal argument, privacy and timeouts
        assert_eq!(command_in("!btc bc1qexample"), Some(("wallet", "bc1qexample".to_string())));
        assert_eq!(command_in("!holehe a@b.example"), Some(("accounts", "a@b.example".to_string())));
        assert_eq!(lookup_words("oracle", "mail a@b.example and 8.8.8.8"), Ok(vec!["mail a@b.example and 8.8.8.8".into()]));
        assert_eq!(lookup_words("report", ""), Ok(vec!["".into()]));
        assert!(lookup_words("vin", &"x".repeat(4001)).is_err());
        assert!(private_lookup("oracle", "x") && quiet_in_log("infostealer") && !private_lookup("vin", "x"));
        assert_eq!(lookup_seconds("oracle"), 170);
        assert!(help_text(false).contains("`!vin VIN`") && help_text(false).contains("OSINT lookups"));
        assert_eq!(command_in("!animeremove #179966"), Some(("animedel", "#179966".to_string())));
        assert_eq!(lookup_words("animeadd", "Secrets of the Silent Witch planning").map(|w| w.len()), Ok(6));
        assert!(lookup_words("animeadd", "").unwrap_err().starts_with("Use it like `!animeadd"));
        assert!(lookup_words("animedel", "").unwrap_err().starts_with("Use `!animedel TITLE`"));
        assert!(!private_lookup("animeadd", "Frieren") && help_text(false).contains("`!animedel TITLE`"));
        // The calendar and reminder texts are never posted in a server.
        assert!(["calendar", "reminders", "unremind"].iter().all(|name| private_lookup(name, "")));
    }

    #[test]
    fn reminders_by_duration() {
        let now = 1_700_000_000_000f64;
        assert_eq!(parse_reminder("20m take the pizza out", now), Ok((now + 1200e3, "take the pizza out".into())));
        assert_eq!(parse_reminder("me in 1h30m to call mom", now), Ok((now + 5400e3, "call mom".into())));
        assert_eq!(parse_reminder("1 hour and 5 minutes, stretch", now), Ok((now + 3900e3, "stretch".into())));
        assert_eq!(parse_reminder("15 check the oven", now), Ok((now + 900e3, "check the oven".into())));
        assert!(parse_reminder("20m", now).is_err());
        assert!(parse_reminder("soon do it", now).is_err());
        assert!(parse_reminder("400d too far", now).is_err());
    }

    #[test]
    fn reminders_by_clock() {
        let now = Local.with_ymd_and_hms(2026, 6, 10, 10, 0, 0).unwrap().timestamp_millis() as f64;
        let at = |d: u32, h: u32, m: u32| Local.with_ymd_and_hms(2026, 6, d, h, m, 0).unwrap().timestamp_millis() as f64;
        assert_eq!(parse_reminder("6:30pm leave for dinner", now), Ok((at(10, 18, 30), "leave for dinner".into())));
        assert_eq!(parse_reminder("tomorrow 9am dentist", now), Ok((at(11, 9, 0), "dentist".into())));
        assert_eq!(parse_reminder("at 11 I have an interview", now), Ok((at(10, 11, 0), "I have an interview".into())));
        assert_eq!(parse_reminder("at 9 walk", now), Ok((at(10, 21, 0), "walk".into())));
        assert_eq!(parse_reminder("9:15am standup", now), Ok((at(11, 9, 15), "standup".into())));
        assert!(parse_reminder("25:00 nothing", now).is_err());
    }

    #[test]
    fn daily_reminders() {
        // 2026-06-10 is a Wednesday.
        let now = Local.with_ymd_and_hms(2026, 6, 10, 10, 0, 0).unwrap().timestamp_millis() as f64;
        let at = |d: u32, h: u32, m: u32| Local.with_ymd_and_hms(2026, 6, d, h, m, 0).unwrap().timestamp_millis() as f64;
        let d = parse_daily("10am wake me up, i have to work", now, false).unwrap();
        assert_eq!((d.due, d.hour, d.minute, d.weekdays, d.wake), (at(11, 10, 0), 10, 0, false, true));
        assert_eq!(d.text, "wake me up, i have to work");
        let d = parse_daily("every day at 6:30pm take my pills", now, false).unwrap();
        assert_eq!((d.due, d.hour, d.minute, d.wake), (at(10, 18, 30), 18, 30, false));
        let d = parse_daily("weekdays 7am", now, true).unwrap();
        assert_eq!((d.weekdays, d.text.as_str(), d.wake), (true, WAKE_TEXT, true));
        assert_eq!(next_daily(at(12, 8, 0), 7, 0, true), at(15, 7, 0)); // Friday -> Monday
        assert_eq!(next_daily(at(12, 8, 0), 7, 0, false), at(13, 7, 0));
        assert!(parse_daily("10am", now, false).is_err());
        assert!(parse_daily("soon stretch", now, false).is_err());
        assert!(parse_daily("13pm x", now, false).is_err());
        assert_eq!(daily_words(0, 5, true), "every weekday at 12:05 AM");
    }

    #[test]
    fn image_settings_need_a_description() {
        assert_eq!(image_words("wide hd a street"), ("landscape".into(), "high".into(), "a street".into()));
        assert_eq!(image_words("square"), ("auto".into(), "-".into(), "square".into()));
    }

    #[test]
    fn answers() {
        assert_eq!(yes_or_no("Go ahead!"), Some(true));
        assert_eq!(yes_or_no("dont"), Some(false));
        assert_eq!(yes_or_no("yes please"), None);
    }
}
