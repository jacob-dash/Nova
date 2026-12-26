// Nova's Discord bridge: optional. A separate program that lets one person (the
// owner) reach Nova through Discord, in either or both of two ways:
//
//   Writing (DISCORD_BOT_TOKEN): it signs in as a proper bot account. The owner
//   writes to the bot in a DM; Nova gets the message like anything typed on her
//   page, uses her tools, and her answer is posted in the same DM as text.
//
//   Calls (DISCORD_TOKEN): it signs in as a user account (a "self-bot", which
//   Discord's terms do not allow). The owner can write to that account in the
//   same way, and can ring it: she answers the call with her voice, her avatar
//   as the camera picture, and the owner's voice as what she hears.
//
// This program is the part that is always running, and it is small: it holds
// the connections to Discord, answers what is written, runs the ! commands and
// keeps the reminders. A call needs a browser engine, a media library and
// Discord's call encryption, which exist for Node and not for Rust, so a call
// is made by bridge.mjs: started here when a call begins and gone again when
// it ends. Nothing of Node stays in memory between calls.
//
// It is only a client of the Nova that is already running: it talks to her
// over the same local /ws the web page uses. Every connection it makes is
// outbound (Discord) or loopback (Nova), so no port is opened to the network.
// Not running it is the off switch.
//
// Settings and the Discord tokens live in %LOCALAPPDATA%\waifu\discord.env,
// outside the repository and outside OneDrive (see discord.env.example).
// The tokens are never printed: every log line passes through scrub().
//
//   nova-bridge                         sign in and wait for the owner
//   nova-bridge --selftest-text "message" [yes|no] [picture address ...]
//                                       no Discord: give Nova one written
//                                       message and print what the DM would
//                                       show, answering any request for an OK
//                                       with the second word (no by default).
//                                       It is a real message to her.
//   nova-bridge --splittest file [room] show how a text file would be cut into
//                                       Discord messages
//   nova-bridge --selftest | --vadtest | --voicetest | --leavetest ...
//                                       the call side's own tests: passed on to
//                                       bridge.mjs as they are
macro_rules! log {
    ($($part:tt)*) => { $crate::log_line(&format!($($part)*)) };
}

mod bridge;
mod discord;
mod dropthread;
mod gamelink;
mod keywatch;
mod nova;
mod polls;
mod text;
mod tidy;

use std::collections::HashMap;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::OnceLock;
use std::time::Duration;

static SECRETS: OnceLock<Vec<String>> = OnceLock::new();
static LOG_FILE: OnceLock<PathBuf> = OnceLock::new();

pub fn scrub(text: &str) -> String {
    let mut out = text.to_string();
    for secret in SECRETS.get().into_iter().flatten().filter(|s| !s.is_empty()) {
        out = out.replace(secret.as_str(), "[token]");
    }
    out
}

pub fn log_line(text: &str) {
    let line = format!("{} {}", chrono::Local::now().format("%H:%M:%S"), scrub(text));
    let _ = writeln!(std::io::stdout(), "{line}");
    if let Some(file) = LOG_FILE.get() {
        if let Ok(mut log) = std::fs::OpenOptions::new().append(true).create(true).open(file) {
            let _ = writeln!(log, "{line}");
        }
    }
}

/// From here on every log line is also written to the bridge's log.
pub fn log_to(file: &Path) {
    let _ = LOG_FILE.set(file.to_path_buf());
}

pub fn fail(message: &str) -> ! {
    log_line(message);
    std::process::exit(1)
}

pub struct Cfg {
    set: HashMap<String, String>,
    pub token: String,     // the user account she takes calls on
    pub bot_token: String, // the bot account she is written to on
    pub owner: String,
    pub here: PathBuf, // the discord folder: bridge.mjs and the Python scripts
    pub root: PathBuf, // Nova's folder
    pub home: PathBuf,
    pub work: PathBuf, // packages, log, lock: outside OneDrive
    pub env_file: PathBuf,
    pub log_file: PathBuf,
    pub nova: String,
}

impl Cfg {
    pub fn load() -> Cfg {
        let home = PathBuf::from(std::env::var_os("LOCALAPPDATA").or_else(|| std::env::var_os("USERPROFILE")).unwrap_or_default()).join("waifu");
        let work = home.join("discord-bridge");
        let env_file = home.join("discord.env");
        let mut set = HashMap::new();
        let line_form = regex::Regex::new(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$").unwrap();
        if let Ok(raw) = std::fs::read_to_string(&env_file) {
            for line in raw.trim_start_matches('\u{feff}').lines() {
                if line.trim_start().starts_with('#') {
                    continue;
                }
                if let Some(m) = line_form.captures(line) {
                    let mut value = &m[2];
                    let quote = value.chars().next().filter(|c| *c == '"' || *c == '\'');
                    if value.len() >= 2 && quote.is_some_and(|q| value.ends_with(q)) {
                        value = &value[1..value.len() - 1];
                    }
                    set.insert(m[1].to_uppercase(), value.to_string());
                }
            }
        }
        for (key, value) in std::env::vars() {
            if key.starts_with("DISCORD_") || key.starts_with("NOVA_") {
                set.insert(key, value);
            }
        }
        // Where bridge.mjs and the Python scripts are: said outright, or the
        // folder this was started in, or the one it was built from.
        let has_scripts = |dir: &PathBuf| dir.join("lookup.py").is_file();
        let here = std::env::var_os("NOVA_DISCORD_DIR")
            .map(PathBuf::from)
            .or_else(|| std::env::current_dir().ok().filter(has_scripts))
            .or_else(|| std::env::current_exe().ok().and_then(|exe| exe.parent().map(Path::to_path_buf)).filter(has_scripts))
            .unwrap_or_else(|| PathBuf::from(env!("CARGO_MANIFEST_DIR")));
        let root = here.parent().map_or_else(|| here.clone(), Path::to_path_buf);
        // Only Nova's port is read from her config.
        let port = std::fs::read_to_string(root.join("config.json"))
            .ok()
            .and_then(|raw| serde_json::from_str::<serde_json::Value>(&raw).ok())
            .and_then(|config| config["port"].as_u64())
            .unwrap_or(8777);
        let value = |key: &str| set.get(key).map(|v: &String| v.trim().to_string()).unwrap_or_default();
        let nova = match value("NOVA_URL") {
            url if url.is_empty() => format!("http://127.0.0.1:{port}"),
            url => url.trim_end_matches('/').to_string(),
        };
        Cfg {
            token: value("DISCORD_TOKEN"),
            bot_token: value("DISCORD_BOT_TOKEN"),
            owner: value("DISCORD_OWNER_ID"),
            log_file: work.join("bridge.log"),
            set,
            here,
            root,
            home,
            work,
            env_file,
            nova,
        }
    }

    pub fn get(&self, key: &str) -> &str {
        self.set.get(key).map_or("", |v| v.as_str())
    }

    /// A switch: on unless it says 0, false, no or off (fallback when unset
    /// or blank, so a line like `DISCORD_ALLOW_OWNER_ACCOUNT=` stays off).
    pub fn on(&self, key: &str, fallback: bool) -> bool {
        match self.set.get(key).map(|v| v.trim()).filter(|v| !v.is_empty()) {
            Some(value) => !["0", "false", "no", "off"].contains(&value.to_lowercase().as_str()),
            None => fallback,
        }
    }

    pub fn python(&self) -> PathBuf {
        match self.get("DISCORD_PYTHON") {
            "" => self.home.join("venv").join("Scripts").join("python.exe"),
            set => PathBuf::from(set),
        }
    }

    /// The Node that runs the call helper.
    pub fn node(&self) -> PathBuf {
        PathBuf::from(match self.get("DISCORD_NODE") {
            "" => "node",
            set => set,
        })
    }

    /// How long a request for the owner's OK waits before it counts as a no.
    pub fn ok_wait(&self) -> Duration {
        let minutes = self.get("DISCORD_OK_MINUTES").parse::<f64>().ok().filter(|m| *m != 0.0 && m.is_finite()).unwrap_or(5.0);
        Duration::from_secs((minutes.clamp(1.0, 60.0) * 60.0) as u64)
    }

    /// The line under her name.
    pub fn status(&self) -> String {
        let status = self.get("DISCORD_STATUS").trim();
        status[..text::prefix_u16(status, 128)].to_string()
    }
}

/// Whether an address is a plain web address on this PC itself: 127.0.0.1,
/// localhost or [::1], with no name and password in it.
pub fn on_this_pc(address: &str) -> bool {
    let Ok(url) = reqwest::Url::parse(address) else { return false };
    // The parsed host is already in one spelling: lower case, an IPv4 address in dotted form.
    let local = matches!(url.host_str(), Some("127.0.0.1" | "localhost" | "[::1]"));
    local && matches!(url.scheme(), "http" | "https") && url.username().is_empty() && url.password().is_none()
}

#[cfg(test)]
mod tests {
    use super::on_this_pc;

    #[test]
    fn nova_is_only_ever_reached_on_this_pc() {
        for good in ["http://127.0.0.1:8777", "http://localhost:8777", "http://LOCALHOST:8777", "http://[::1]:8777", "http://0x7f.0.0.1:8777"] {
            assert!(on_this_pc(good), "{good}");
        }
        for bad in ["", "127.0.0.1:8777", "http://192.168.1.5:8777", "http://nova.example.com", "http://127.0.0.1.example.com:8777", "http://localhost.example.com", "http://user:pw@127.0.0.1:8777", "http://127.0.0.1@example.com:8777", "ws://127.0.0.1:8777", "http://[::2]:8777"] {
            assert!(!on_this_pc(bad), "{bad}");
        }
    }
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let cfg = Cfg::load();
    let _ = SECRETS.set(vec![cfg.token.clone(), cfg.bot_token.clone()]);
    let mode = args.first().map_or("", |a| a.as_str());
    let test = match mode {
        "" => None,
        "--selftest-text" => Some(bridge::Test {
            text: args.get(1).cloned().unwrap_or_else(|| "Say hello in one short sentence.".into()),
            answer: args.get(2).cloned().filter(|a| !a.is_empty()).unwrap_or_else(|| "no".into()),
            pictures: args.iter().skip(3).cloned().collect(),
        }),
        "--splittest" => {
            let raw = std::fs::read_to_string(args.get(1).map_or("", |a| a.as_str())).unwrap_or_else(|e| fail(&format!("cannot read that file: {e}")));
            let room = args.get(2).and_then(|r| r.parse().ok()).filter(|r| *r > 0).unwrap_or(text::MESSAGE_ROOM);
            for piece in text::pieces(&raw, room) {
                println!("--- {} characters ---\n{piece}", text::u16len(&piece));
            }
            return;
        }
        // A dry run of the polls in a folder of request files (a copy, never
        // the live one): nothing signs in to Discord and no thread is told.
        //   nova-bridge --polltest <folder> <owner id> <bridge id>
        // Each poll is printed as it would be posted and marked as posted
        // (message = its poll id, channel 1). Every line on stdin is then
        // taken as one MESSAGE_REACTION_ADD event (MESSAGE_REACTION_REMOVE
        // with "removed": true in it), and what it leads to is printed:
        // nothing, the message its thread would be sent, or, for a poll about
        // a waiting T3 Code request, the answer left for Nova in answers/.
        "--polltest" => {
            let word = |n: usize| args.get(n).cloned().unwrap_or_default();
            let (folder, owner, me) = (PathBuf::from(word(1)), word(2), word(3));
            let now = || std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map_or(0, |d| d.as_secs());
            let (waiting, bad) = polls::waiting(&folder, 30);
            for (file, why) in bad {
                println!("--- refused: {} ({why}) ---", file.file_name().unwrap_or_default().to_string_lossy());
            }
            for poll in waiting.iter().filter(|p| polls::withdrawn(p)) {
                println!("--- poll {} is withdrawn: its post would be deleted ---", poll.id);
                let _ = polls::clear(poll);
            }
            for poll in waiting.iter().filter(|p| p.posted == 0 && p.file.exists()) {
                let buttons = (1..=poll.buttons_wanted()).map(|n| if n > poll.options.len() { "check".to_string() } else { n.to_string() }).collect::<Vec<_>>().join(" ");
                println!("--- poll {}, {} characters, reactions {buttons} ---\n{}", poll.id, text::u16len(&poll.text()), poll.text());
                polls::set(&poll.file, &[("message", serde_json::json!(poll.id)), ("channel", serde_json::json!("1")), ("posted", serde_json::json!(now())), ("buttons", serde_json::json!(poll.buttons_wanted()))]);
            }
            for line in std::io::stdin().lines().map_while(Result::ok).filter(|l| !l.trim().is_empty()) {
                let event = serde_json::from_str::<serde_json::Value>(&line).unwrap_or_default();
                if event["removed"] == true {
                    println!("--- reaction removed: {}", if polls::unchoose(&folder, &event, &owner, &me, 30) { "unticked" } else { "ignored" });
                    continue;
                }
                match polls::choose(&folder, &event, &owner, &me, now(), 30) {
                    Some(poll) if !poll.request.is_empty() => {
                        let left = polls::hand_over(&poll, now());
                        let _ = polls::clear(&poll);
                        println!("--- reaction counted: poll {} chose {:?}; answer for Nova (request {}) {} ---", poll.id, poll.chosen_all(), poll.request, if left { "left in answers" } else { "could not be written" });
                    }
                    Some(poll) => println!("--- reaction counted: {}\n--- to thread {} ---\n{}", poll.note(Some(true)), poll.thread, poll.thread_message()),
                    None => println!("--- reaction ignored (or a number only ticked): {line}"),
                }
            }
            return;
        }
        // For tests/discord_rust_parity.test.mjs: answer questions about the
        // words-only functions, one line of JSON in, one out, so they can be
        // held against the same functions in bridge.mjs.
        "--parity" => {
            use serde_json::{json, Value};
            for line in std::io::stdin().lines().map_while(Result::ok) {
                let Ok(ask) = serde_json::from_str::<Value>(&line) else { continue };
                let word = |key: &str| ask[key].as_str().unwrap_or("").to_string();
                let answer = match ask["fn"].as_str().unwrap_or("") {
                    "help" => json!(text::help_text(ask["calls"].as_bool().unwrap_or(false))),
                    "command" => text::command_in(&word("text")).map_or(Value::Null, |(name, rest)| json!({ "name": name, "rest": rest })),
                    "words" => match text::lookup_words(&word("name"), &word("rest")) {
                        Ok(words) => json!(words),
                        Err(usage) => json!(usage),
                    },
                    "private" => json!(text::private_lookup(&word("name"), &word("rest"))),
                    "remind" => match text::parse_reminder(&word("text"), ask["now"].as_f64().unwrap_or(0.0)) {
                        Ok((due, words)) => json!({ "due": due, "text": words }),
                        Err(error) => json!({ "error": error }),
                    },
                    "daily" => match text::parse_daily(&word("text"), ask["now"].as_f64().unwrap_or(0.0), ask["wake"].as_bool().unwrap_or(false)) {
                        Ok(d) => json!({ "due": d.due, "hour": d.hour, "minute": d.minute, "weekdays": d.weekdays, "wake": d.wake, "text": d.text }),
                        Err(error) => json!({ "error": error }),
                    },
                    "dailywords" => json!(text::daily_words(ask["hour"].as_u64().unwrap_or(0) as u32, ask["minute"].as_u64().unwrap_or(0) as u32, ask["weekdays"].as_bool().unwrap_or(false))),
                    "image" => {
                        let (shape, quality, prompt) = text::image_words(&word("text"));
                        json!({ "shape": shape, "quality": quality, "prompt": prompt })
                    }
                    "drop" => json!(crate::dropthread::is_command(&ask["message"])),
                    "dropwords" => {
                        let answer = ask["failed"].as_str().map_or_else(|| Ok(ask["answer"].clone()), |why| Err(why.to_string()));
                        json!(crate::dropthread::words(&answer, ask["topic"].as_str()))
                    }
                    "yesno" => json!(text::yes_or_no(&word("text"))),
                    "question" => json!(text::ok_question(ask.get("call"), ask["reason"].as_str(), 5)),
                    _ => Value::Null,
                };
                println!("{answer}");
            }
            return;
        }
        // The call side's own tests are bridge.mjs's.
        "--selftest" | "--vadtest" | "--voicetest" | "--leavetest" => {
            let status = std::process::Command::new(cfg.node()).arg(cfg.here.join("bridge.mjs")).args(&args).current_dir(&cfg.here).status();
            std::process::exit(status.ok().and_then(|s| s.code()).unwrap_or(1));
        }
        other => fail(&format!("I do not know {other}. See the top of src/main.rs for what there is.")),
    };
    // What the owner writes, and Nova's local key with it, goes to this address.
    if !on_this_pc(&cfg.nova) {
        fail("NOVA_URL must point at Nova on this PC: http://127.0.0.1:<port>, http://localhost:<port> or http://[::1]:<port>. Fix or remove it in discord.env.");
    }
    let testing = test.is_some();
    let runtime =tokio::runtime::Builder::new_current_thread().enable_all().build().expect("the runtime could not start");
    let done = tokio::task::LocalSet::new().block_on(&runtime, bridge::run(cfg, test));
    match done {
        Ok(()) => std::process::exit(0),
        Err(e) if testing => fail(&format!("text selftest failed: {e}")),
        Err(e) => fail(&format!("could not start: {e}")),
    }
}
