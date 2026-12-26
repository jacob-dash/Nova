// Discord itself: one gateway connection per account (the user account she
// takes calls on, the bot account she is written to on) and the few web
// requests the bridge makes. The user account presents itself exactly as the
// library the bridge used before did, so nothing changes in Discord's eyes.
use anyhow::{anyhow, Result};
use base64::Engine;
use futures_util::{SinkExt, StreamExt};
use serde::Deserialize;
use serde_json::{json, Value};
use std::cell::{Cell, RefCell};
use std::collections::HashMap;
use std::path::Path;
use std::rc::Rc;
use std::time::Duration;
use tokio::sync::mpsc;
use tokio::time::Instant;
use tokio_tungstenite::tungstenite::Message;

const USER_AGENT: &str = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) discord/1.0.9210 Chrome/134.0.6998.205 Electron/35.3.0 Safari/537.36";
const BOT_AGENT: &str = "DiscordBot (https://github.com/jacob-dash/Nova, 0.1.0)";
const DISCORD_EPOCH: u64 = 1_420_070_400_000;
const CONNECT_WAIT: Duration = Duration::from_secs(20); // a gateway connection not open by then counts as failed
const HELLO_WAIT: Duration = Duration::from_secs(20); // and so does one that is open and says nothing

/// Discord answered a request and said no: the status it gave and its reason.
/// Kept apart from "could not be reached", so a caller can tell a message
/// Discord will never take from one worth sending again.
#[derive(Debug)]
pub struct Refused {
    pub status: u16,
    pub message: String,
}

impl std::fmt::Display for Refused {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{} {}", self.status, self.message)
    }
}

impl std::error::Error for Refused {}

/// What the bridge needs to know of a channel.
#[derive(Clone, Default)]
pub struct ChannelInfo {
    pub kind: i64, // 1 is a DM, 3 a group chat, anything else belongs to a server
    pub name: Option<String>,
    pub recipients: Vec<String>,
    pub topic: Option<String>,
}

/// Discord's answer to one plain request (Account::asked).
pub struct Answer {
    pub status: u16,
    pub body: Value,
    /// How long Discord wants to be left alone before the next request of this kind.
    pub wait: Option<Duration>,
}

/// When something with this id was made, in ms: Discord's ids hold it.
pub fn snowflake_ms(id: u64) -> u64 {
    (id >> 22) + DISCORD_EPOCH
}

/// The lowest id something made at that moment can have.
pub fn snowflake_at(ms: u64) -> u64 {
    ms.saturating_sub(DISCORD_EPOCH) << 22
}

pub enum Event {
    Ready,
    Message(Value),
    Reaction(Value), // somebody put a reaction under a post
    ReactionRemoved(Value), // or took one away again
    CallCreate(String),
    CallDelete(String),
}

/// Why a gateway connection gave up for good.
pub enum Fatal {
    Token(String),
    Intents,
}

pub struct Account {
    pub bot: bool,
    base: String, // Discord's API; a stand-in on this PC in the tests
    token: String,
    http: reqwest::Client,
    properties: Value,
    pub me: RefCell<String>,
    pub name: RefCell<String>,
    pub ready: Cell<bool>,
    channels: RefCell<HashMap<String, ChannelInfo>>,
    owner_dm: RefCell<Option<String>>,
}

fn uuid() -> String {
    let mut b = [0u8; 16];
    for byte in &mut b {
        *byte = fastrand::u8(..);
    }
    b[6] = (b[6] & 0x0f) | 0x40;
    b[8] = (b[8] & 0x3f) | 0x80;
    let hex: String = b.iter().map(|x| format!("{x:02x}")).collect();
    format!("{}-{}-{}-{}-{}", &hex[..8], &hex[8..12], &hex[12..16], &hex[16..20], &hex[20..])
}

fn now_ms() -> u64 {
    std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map_or(0, |d| d.as_millis() as u64)
}

fn nonce() -> String {
    (((now_ms().saturating_sub(DISCORD_EPOCH)) << 22) | fastrand::u64(..(1 << 22))).to_string()
}

fn id_of(v: &Value) -> String {
    match v {
        Value::String(s) => s.clone(),
        Value::Number(n) => n.to_string(),
        _ => String::new(),
    }
}

fn channel_info(c: &Value) -> ChannelInfo {
    let mut recipients: Vec<String> = c["recipient_ids"].as_array().map(|a| a.iter().map(id_of).collect()).unwrap_or_default();
    if let Some(list) = c["recipients"].as_array() {
        recipients.extend(list.iter().map(|r| id_of(&r["id"])));
    }
    ChannelInfo { kind: c["type"].as_i64().unwrap_or(-1), name: c["name"].as_str().map(str::to_string), recipients, topic: c["topic"].as_str().map(str::to_string) }
}

impl Account {
    pub fn new(token: &str, bot: bool) -> Rc<Self> {
        Self::at("https://discord.com/api", token, bot)
    }

    pub fn at(base: &str, token: &str, bot: bool) -> Rc<Self> {
        // The same description of itself the desktop app gives.
        let properties = json!({
            "os": "Windows",
            "browser": "Discord Client",
            "release_channel": "stable",
            "client_version": "1.0.9210",
            "os_version": "10.0.19044",
            "os_arch": "x64",
            "app_arch": "x64",
            "system_locale": "en-US",
            "has_client_mods": false,
            "client_launch_id": uuid(),
            "browser_user_agent": USER_AGENT,
            "browser_version": "35.3.0",
            "os_sdk_version": "19044",
            "client_build_number": 455964,
            "native_build_number": 69976,
            "client_event_source": null,
            "launch_signature": uuid(),
            "client_heartbeat_session_id": uuid(),
            "client_app_state": "focused",
        });
        let http = reqwest::Client::builder()
            .user_agent(if bot { BOT_AGENT } else { USER_AGENT })
            .timeout(Duration::from_secs(15))
            .build()
            .expect("the web client could not be made");
        Rc::new(Account {
            bot,
            base: base.to_string(),
            token: token.to_string(),
            http,
            properties,
            me: RefCell::new(String::new()),
            name: RefCell::new(String::new()),
            ready: Cell::new(false),
            channels: RefCell::new(HashMap::new()),
            owner_dm: RefCell::new(None),
        })
    }

    fn request(&self, method: reqwest::Method, path: &str) -> reqwest::RequestBuilder {
        if self.bot {
            return self.http.request(method, format!("{}/v10{path}", self.base)).header("Authorization", format!("Bot {}", self.token));
        }
        let zone = iana_time_zone::get_timezone().unwrap_or_else(|_| "UTC".into());
        let about = base64::engine::general_purpose::STANDARD.encode(self.properties.to_string());
        self.http
            .request(method, format!("{}/v9{path}", self.base))
            .header("accept", "*/*")
            .header("accept-language", "en-US")
            .header("priority", "u=1, i")
            .header("referer", "https://discord.com/channels/@me")
            .header("sec-ch-ua", "\"Not:A-Brand\";v=\"24\", \"Chromium\";v=\"134\"")
            .header("sec-ch-ua-mobile", "?0")
            .header("sec-ch-ua-platform", "\"Windows\"")
            .header("sec-fetch-dest", "empty")
            .header("sec-fetch-mode", "cors")
            .header("sec-fetch-site", "same-origin")
            .header("x-discord-locale", "en-US")
            .header("x-discord-timezone", zone)
            .header("x-super-properties", about)
            .header("origin", "https://discord.com")
            .header("x-debug-options", "bugReporterEnabled")
            .header("Authorization", &self.token)
    }

    /// One request to Discord's API; waits and tries again when told to slow down.
    async fn api(&self, method: reqwest::Method, path: &str, body: Option<&Value>, context: bool) -> Result<Value> {
        for _ in 0..4 {
            let mut request = self.request(method.clone(), path);
            if context && !self.bot {
                request = request.header("X-Context-Properties", "e30=");
            }
            if let Some(body) = body {
                request = request.json(body);
            }
            let reply = request.send().await.map_err(|e| anyhow!("Discord could not be reached ({})", e.without_url()))?;
            let status = reply.status();
            let text = reply.text().await.unwrap_or_default();
            let value: Value = serde_json::from_str(&text).unwrap_or(Value::Null);
            if status.as_u16() == 429 {
                let wait = value["retry_after"].as_f64().unwrap_or(1.0).clamp(0.1, 30.0);
                tokio::time::sleep(Duration::from_secs_f64(wait + 0.25)).await;
                continue;
            }
            if !status.is_success() {
                return Err(Refused { status: status.as_u16(), message: value["message"].as_str().unwrap_or("Discord refused it").to_string() }.into());
            }
            return Ok(value);
        }
        Err(anyhow!("Discord kept asking me to slow down"))
    }

    /// One request with no words in it, sent once: for work that is in no hurry
    /// (tidy.rs) and keeps to Discord's own waiting times in full. Only for the
    /// bot account; a user account is never automated this way.
    pub async fn asked(&self, method: reqwest::Method, path: &str) -> Result<Answer, String> {
        if !self.bot {
            return Err("this is only done with a bot account".into());
        }
        let reply = self.request(method, path).send().await.map_err(|e| format!("Discord could not be reached ({})", e.without_url()))?;
        let status = reply.status().as_u16();
        let header = |name: &str| reply.headers().get(name).and_then(|v| v.to_str().ok()).map(str::to_string);
        let seconds = |text: Option<String>| text.and_then(|t| t.trim().parse::<f64>().ok());
        let (after, left, reset) = (seconds(header("retry-after")), header("x-ratelimit-remaining"), seconds(header("x-ratelimit-reset-after")));
        let text = reply.text().await.map_err(|_| "Discord's answer broke off".to_string())?;
        let body: Value = serde_json::from_str(&text).unwrap_or(Value::Null);
        let wait = match status {
            // The longer of the two, should they ever differ.
            429 => Some(body["retry_after"].as_f64().unwrap_or(0.0).max(after.unwrap_or(0.0))).filter(|s| *s > 0.0),
            _ if left.as_deref() == Some("0") => reset,
            _ => None,
        };
        let wait = wait.filter(|s| s.is_finite() && *s >= 0.0).map(|s| Duration::from_secs_f64(s.min(7.0 * 86_400.0)));
        Ok(Answer { status, body, wait })
    }

    fn message(content: &str, _quiet: bool) -> Value {
        // Nobody is pinged by anything she posts: lookup results and her own
        // words can hold any text, @everyone included. A DM still notifies.
        // No link previews (flag 4, SUPPRESS_EMBEDS): Discord's servers fetch every link in a
        // message to build one, so a link a web page talked her into writing
        // (https://evil.test/?d=<something she read>) would deliver its data without any tool
        // running. The link itself stays clickable.
        json!({ "content": content, "tts": false, "nonce": nonce(), "flags": 4, "allowed_mentions": { "parse": [] } })
    }

    pub async fn send(&self, channel: &str, content: &str, quiet: bool) -> Result<()> {
        self.api(reqwest::Method::POST, &format!("/channels/{channel}/messages"), Some(&Self::message(content, quiet)), false).await.map(|_| ())
    }

    /// Post a file from the PC, with words above it when there are some.
    pub async fn send_file(&self, channel: &str, file: &Path, name: &str, content: &str) -> Result<()> {
        let bytes = tokio::task::spawn_blocking({
            let file = file.to_path_buf();
            move || std::fs::read(file)
        })
        .await??;
        let mut data = Self::message(content, false);
        if self.bot {
            data["attachments"] = json!([{ "id": 0, "filename": name }]);
            let form = reqwest::multipart::Form::new()
                .text("payload_json", data.to_string())
                .part("files[0]", reqwest::multipart::Part::bytes(bytes).file_name(name.to_string()));
            let reply = self
                .request(reqwest::Method::POST, &format!("/channels/{channel}/messages"))
                .multipart(form)
                .timeout(Duration::from_secs(120))
                .send()
                .await
                .map_err(|e| anyhow!("the upload failed ({})", e.without_url()))?;
            if !reply.status().is_success() {
                return Err(anyhow!("the upload was refused ({})", reply.status().as_u16()));
            }
            return Ok(());
        }
        // A user account uploads the way the app does: ask where to put the
        // file, put it there, then post a message that points at it.
        let asked = json!({ "files": [{ "filename": name, "file_size": bytes.len(), "id": "0" }] });
        let slots = self.api(reqwest::Method::POST, &format!("/channels/{channel}/attachments"), Some(&asked), false).await?;
        let slot = &slots["attachments"][0];
        let (Some(url), Some(stored)) = (slot["upload_url"].as_str(), slot["upload_filename"].as_str()) else {
            return Err(anyhow!("Discord gave no place to upload to"));
        };
        let put = reqwest::Client::new().put(url).body(bytes).timeout(Duration::from_secs(120)).send().await.map_err(|_| anyhow!("the upload failed"))?;
        if !put.status().is_success() {
            return Err(anyhow!("the upload was refused ({})", put.status().as_u16()));
        }
        data["attachments"] = json!([{ "id": "0", "filename": name, "uploaded_filename": stored }]);
        self.api(reqwest::Method::POST, &format!("/channels/{channel}/messages"), Some(&data), false).await.map(|_| ())
    }

    /// One message, and the id Discord gave it (a poll: its reactions go under it).
    pub async fn send_for_id(&self, channel: &str, content: &str) -> Result<String> {
        let made = self.api(reqwest::Method::POST, &format!("/channels/{channel}/messages"), Some(&Self::message(content, true)), false).await?;
        match id_of(&made["id"]) {
            id if id.is_empty() => Err(anyhow!("Discord gave the post no id")),
            id => Ok(id),
        }
    }

    /// Put this account's own reaction under a post. Doing it twice changes nothing.
    pub async fn react(&self, channel: &str, message: &str, emoji: &str) -> Result<()> {
        let named: String = emoji.bytes().map(|b| format!("%{b:02X}")).collect();
        self.api(reqwest::Method::PUT, &format!("/channels/{channel}/messages/{message}/reactions/{named}/@me"), None, false).await.map(|_| ())
    }

    /// Take back one of this account's own posts (a poll nobody needs to answer any more).
    pub async fn delete_message(&self, channel: &str, message: &str) -> Result<()> {
        self.api(reqwest::Method::DELETE, &format!("/channels/{channel}/messages/{message}"), None, false).await.map(|_| ())
    }

    pub async fn typing(&self, channel: &str) {
        let _ = self.api(reqwest::Method::POST, &format!("/channels/{channel}/typing"), None, false).await;
    }

    /// The owner's DM with this account, opened when there is none yet.
    pub async fn owner_dm(&self, owner: &str) -> Result<String> {
        if let Some(id) = self.owner_dm.borrow().clone() {
            return Ok(id);
        }
        let body = if self.bot { json!({ "recipient_id": owner }) } else { json!({ "recipients": [owner] }) };
        let made = self.api(reqwest::Method::POST, "/users/@me/channels", Some(&body), true).await?;
        let id = id_of(&made["id"]);
        if id.is_empty() {
            return Err(anyhow!("Discord opened no DM"));
        }
        self.channels.borrow_mut().insert(id.clone(), channel_info(&made));
        *self.owner_dm.borrow_mut() = Some(id.clone());
        Ok(id)
    }

    /// What kind of channel this is, asked of Discord once and then remembered.
    pub async fn channel(&self, id: &str) -> ChannelInfo {
        if let Some(known) = self.channels.borrow().get(id).cloned() {
            return known;
        }
        let info = match self.api(reqwest::Method::GET, &format!("/channels/{id}"), None, false).await {
            Ok(c) => channel_info(&c),
            Err(_) => return ChannelInfo { kind: -1, ..Default::default() }, // not remembered: asked again next time
        };
        self.channels.borrow_mut().insert(id.to_string(), info.clone());
        info
    }
}

#[derive(Deserialize)]
struct Head<'a> {
    op: u8,
    #[serde(default)]
    s: Option<u64>,
    #[serde(default, borrow)]
    t: Option<&'a str>,
}

#[derive(Default)]
struct Session {
    id: String,
    resume: String,
    seq: Option<u64>,
}

/// Keep one account connected for as long as the bridge runs: sign in, answer
/// Discord's heartbeat, pick the session up again after a dropped connection.
/// Only what the bridge acts on is passed on. Returns only when Discord refuses
/// the account outright.
pub async fn run_gateway(account: Rc<Account>, intents: Option<u64>, status: String, events: mpsc::UnboundedSender<(Rc<Account>, Event)>) -> Fatal {
    let mut session = Session::default();
    let mut fails = 0u32;
    loop {
        account.ready.set(false);
        let version = if account.bot { 10 } else { 9 };
        let host = if session.id.is_empty() || session.resume.is_empty() { "wss://gateway.discord.gg".to_string() } else { session.resume.clone() };
        let url = format!("{}/?v={version}&encoding=json", host.trim_end_matches('/'));
        // A connection that never finishes opening is a failed one: tried again like any other.
        let socket = match tokio::time::timeout(CONNECT_WAIT, tokio_tungstenite::connect_async(url.as_str())).await {
            Ok(Ok((socket, _))) => socket,
            failed => {
                let why = match failed {
                    Ok(Err(e)) => e.to_string(),
                    _ => format!("no answer in {} s", CONNECT_WAIT.as_secs()),
                };
                if fails == 0 {
                    log!("{} connection: could not reach Discord ({why}); trying again", if account.bot { "bot" } else { "call account" });
                }
                fails += 1;
                tokio::time::sleep(Duration::from_secs((5 * fails as u64).min(60))).await;
                continue;
            }
        };
        let (mut sink, mut stream) = socket.split();
        let mut beat: Option<Duration> = None;
        let mut next_beat = Instant::now() + Duration::from_secs(3600);
        let mut acked = true;
        let mut fresh = false; // Discord threw the session away: sign in anew
        let mut closed: Option<u16> = None;
        let hello_by = Instant::now() + HELLO_WAIT;
        macro_rules! send {
            ($value:expr) => {
                if sink.send(Message::Text($value.to_string().into())).await.is_err() {
                    break;
                }
            };
        }
        loop {
            tokio::select! {
                _ = tokio::time::sleep_until(next_beat), if beat.is_some() => {
                    if !acked { break; }          // a dead connection: it never answered the last one
                    acked = false;
                    next_beat = Instant::now() + beat.unwrap();
                    send!(json!({ "op": 1, "d": session.seq }));
                }
                // Open, but Discord never said Hello: nothing would ever come of it.
                _ = tokio::time::sleep_until(hello_by), if beat.is_none() => break,
                frame = stream.next() => {
                    let text = match frame {
                        Some(Ok(Message::Text(text))) => text,
                        Some(Ok(Message::Close(frame))) => { closed = frame.map(|f| u16::from(f.code)); break; }
                        Some(Ok(_)) => continue,
                        _ => break,
                    };
                    let text = text.as_str();
                    let Ok(head) = serde_json::from_str::<Head>(text) else { continue };
                    if head.s.is_some() { session.seq = head.s; }
                    match head.op {
                        0 => {
                            let kind = head.t.unwrap_or("");
                            if !matches!(kind, "READY" | "RESUMED" | "MESSAGE_CREATE" | "MESSAGE_REACTION_ADD" | "MESSAGE_REACTION_REMOVE" | "CALL_CREATE" | "CALL_DELETE" | "CHANNEL_CREATE") { continue; }
                            let Ok(mut whole) = serde_json::from_str::<Value>(text) else { continue };
                            let d = whole["d"].take();
                            match kind {
                                "READY" => {
                                    fails = 0;
                                    session.id = d["session_id"].as_str().unwrap_or("").to_string();
                                    session.resume = d["resume_gateway_url"].as_str().unwrap_or("").to_string();
                                    *account.me.borrow_mut() = id_of(&d["user"]["id"]);
                                    let name = d["user"]["username"].as_str().unwrap_or("?");
                                    *account.name.borrow_mut() = match d["user"]["discriminator"].as_str() {
                                        Some(tag) if account.bot && tag != "0" => format!("{name}#{tag}"),
                                        _ => name.to_string(),
                                    };
                                    if let Some(list) = d["private_channels"].as_array() {
                                        let mut known = account.channels.borrow_mut();
                                        for c in list { known.insert(id_of(&c["id"]), channel_info(c)); }
                                    }
                                    account.ready.set(true);
                                    // The line under her name.
                                    if !account.bot && !status.is_empty() {
                                        send!(json!({ "op": 3, "d": { "status": "online", "since": 0, "activities": [{ "name": " ", "type": 4, "state": status }], "afk": true } }));
                                    }
                                    let _ = events.send((account.clone(), Event::Ready));
                                }
                                "RESUMED" => { fails = 0; account.ready.set(true); }
                                "CHANNEL_CREATE" => { account.channels.borrow_mut().insert(id_of(&d["id"]), channel_info(&d)); }
                                "MESSAGE_CREATE" => { let _ = events.send((account.clone(), Event::Message(d))); }
                                "MESSAGE_REACTION_ADD" => { let _ = events.send((account.clone(), Event::Reaction(d))); }
                                "MESSAGE_REACTION_REMOVE" => { let _ = events.send((account.clone(), Event::ReactionRemoved(d))); }
                                "CALL_CREATE" => { let _ = events.send((account.clone(), Event::CallCreate(id_of(&d["channel_id"])))); }
                                _ => { let _ = events.send((account.clone(), Event::CallDelete(id_of(&d["channel_id"])))); }
                            }
                        }
                        1 => send!(json!({ "op": 1, "d": session.seq })),
                        7 => break,
                        9 => {
                            fresh = !serde_json::from_str::<Value>(text).map(|v| v["d"].as_bool().unwrap_or(false)).unwrap_or(false);
                            break;
                        }
                        10 => {
                            let every = serde_json::from_str::<Value>(text).ok().and_then(|v| v["d"]["heartbeat_interval"].as_u64()).unwrap_or(41250);
                            beat = Some(Duration::from_millis(every));
                            next_beat = Instant::now() + Duration::from_millis((every as f64 * fastrand::f64()) as u64);
                            acked = true;
                            if !session.id.is_empty() {
                                send!(json!({ "op": 6, "d": { "token": account.token, "session_id": session.id, "seq": session.seq } }));
                            } else if account.bot {
                                let mut d = json!({
                                    "token": account.token,
                                    "intents": intents.unwrap_or(0),
                                    "properties": { "os": "windows", "browser": "nova-bridge", "device": "nova-bridge" },
                                });
                                if !status.is_empty() {
                                    d["presence"] = json!({ "since": null, "afk": false, "status": "online", "activities": [{ "name": status, "state": status, "type": 4 }] });
                                }
                                send!(json!({ "op": 2, "d": d }));
                            } else {
                                send!(json!({ "op": 2, "d": {
                                    "capabilities": 0,
                                    "properties": account.properties,
                                    "compress": false,
                                    "client_state": { "guild_versions": {} },
                                    "presence": { "status": "online", "since": 0, "activities": [], "afk": true },
                                    "token": account.token,
                                } }));
                            }
                        }
                        11 => acked = true,
                        _ => {}
                    }
                }
            }
        }
        let _ = sink.close().await;
        account.ready.set(false);
        match closed {
            Some(4004) => return Fatal::Token("the token was refused".into()),
            Some(4013) | Some(4014) => return Fatal::Intents,
            Some(code @ (4010..=4012)) => return Fatal::Token(format!("Discord closed the connection for good ({code})")),
            Some(4007) | Some(4009) => fresh = true,
            _ => {}
        }
        if fresh {
            session = Session::default();
        }
        fails += 1;
        // Straight back the first time (a routine reconnect), then more slowly.
        let wait = if fails <= 1 { 1000 + fastrand::u64(..4000) } else { (5000 * fails as u64).min(60_000) };
        tokio::time::sleep(Duration::from_millis(wait)).await;
    }
}
