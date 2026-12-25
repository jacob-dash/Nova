// What the web page does, minus the page: send Nova what was written and
// collect her reply as it streams, over the same local /ws the page uses.
use anyhow::{anyhow, Result};
use futures_util::{SinkExt, StreamExt};
use regex::Regex;
use serde_json::{json, Value};
use std::cell::{Cell, RefCell};
use std::collections::HashMap;
use std::rc::Rc;
use std::time::Duration;
use tokio::sync::mpsc;
use tokio_tungstenite::tungstenite::client::IntoClientRequest;
use tokio_tungstenite::tungstenite::Message;

const LINE_WAIT: Duration = Duration::from_secs(15); // her /ws not open by then counts as failed
const QUOTED_MOST: usize = 1500; // characters of a replied-to post that are passed on

/// What comes with a message of the owner's, each as base64: pictures, and
/// files with their names.
#[derive(Default)]
pub struct Given {
    pub images: Vec<String>,
    pub files: Vec<(String, String)>,
}

/// A part of her reply, as it arrives.
pub enum Reply {
    /// A finished part: what she says before a tool, then after it.
    Text(String),
    /// A tool needs the owner's OK. call is her tool_start event for it.
    Approval { line: u64, id: Value, call: Option<Value>, reason: Option<String> },
}

/// What she does that is not part of a reply.
pub enum Notice {
    /// A tool_start or tool_result event, or None when they stop coming.
    Tool(Option<Value>),
    /// The stop key on the PC.
    Stop,
}

struct Busy {
    stale: bool, // a reply that was cut off is still finishing: not ours yet
    raw: String,
    said: bool,
    out: mpsc::UnboundedSender<Reply>,
}

struct Line {
    number: u64,
    out: mpsc::UnboundedSender<Option<String>>, // None hangs up
}

pub struct Nova {
    base: String,
    http: reqwest::Client,
    pub status: RefCell<Value>,
    tags: RefCell<Option<Regex>>,
    line: RefCell<Option<Line>>,
    lines: Cell<u64>,
    busy: RefCell<Option<Busy>>,
    calls: RefCell<HashMap<String, Value>>, // tool calls started and not yet finished, by id
    notices: mpsc::UnboundedSender<Notice>,
}

/// Nova's local key from %LOCALAPPDATA%\waifu\nova-local.token, or None when there is none yet.
fn local_token() -> Option<String> {
    let dir = std::env::var_os("LOCALAPPDATA")?;
    let path = std::path::Path::new(&dir).join("waifu").join("nova-local.token");
    let token = std::fs::read_to_string(path).ok()?;
    let token = token.trim_start_matches('\u{feff}').trim();
    (!token.is_empty()).then(|| token.to_string())
}

/// What goes in a user message's "quoted" field for a replied-to post: its
/// text, cut to QUOTED_MOST characters, or None when there is none to send.
pub fn quoted_field(replied: &str) -> Option<String> {
    let replied = replied.trim();
    (!replied.is_empty()).then(|| replied.chars().take(QUOTED_MOST).collect())
}

fn key(id: &Value) -> String {
    id.as_str().map_or_else(|| id.to_string(), str::to_string)
}

impl Nova {
    pub fn new(base: String, notices: mpsc::UnboundedSender<Notice>) -> Rc<Self> {
        Rc::new(Nova {
            base,
            // She is on this PC: one that does not answer in seconds is not going to.
            http: reqwest::Client::builder()
                .connect_timeout(Duration::from_secs(5))
                .timeout(Duration::from_secs(15))
                .build()
                .expect("the web client could not be made"),
            status: RefCell::new(json!({})),
            tags: RefCell::new(None),
            line: RefCell::new(None),
            lines: Cell::new(0),
            busy: RefCell::new(None),
            calls: RefCell::new(HashMap::new()),
            notices,
        })
    }

    pub async fn hello(&self) -> Result<Value> {
        let missing = || anyhow!("Nova is not answering at {} (start her first)", self.base);
        let reply = self.http.get(format!("{}/api/status", self.base)).send().await.map_err(|_| missing())?;
        if !reply.status().is_success() {
            return Err(missing());
        }
        let status: Value = reply.json().await.map_err(|_| missing())?;
        // Her emotion and gesture marks ([happy], [wave]) are not for reading.
        let mut tags: Vec<String> = Vec::new();
        for list in ["emotions", "gestures"] {
            tags.extend(status[list].as_array().into_iter().flatten().filter_map(Value::as_str).map(regex::escape));
        }
        *self.tags.borrow_mut() = if tags.is_empty() { None } else { Regex::new(&format!(r"(?i)\[({})\]\s*", tags.join("|"))).ok() };
        *self.status.borrow_mut() = status.clone();
        Ok(status)
    }

    fn plain(&self, raw: &str) -> String {
        let known = match self.tags.borrow().as_ref() {
            Some(tags) => tags.replace_all(raw, "").into_owned(),
            None => raw.to_string(),
        };
        // And the ones she made up ([shrug]), which the list does not name.
        crate::text::without_stray_tags(&known).trim().to_string()
    }

    async fn connect(self: &Rc<Self>) -> Result<()> {
        if self.line.borrow().is_some() {
            return Ok(());
        }
        let mut request = format!("{}/ws", self.base.replacen("http", "ws", 1)).into_client_request()?;
        request.headers_mut().insert("Origin", self.base.parse()?);
        // Her local key (app/local_token.py), written anew at each of her starts: read at every connect.
        if let Some(token) = local_token() {
            request.headers_mut().insert("X-Nova-Token", token.parse()?);
        }
        let (socket, _) = tokio::time::timeout(LINE_WAIT, tokio_tungstenite::connect_async(request))
            .await
            .map_err(|_| anyhow!("Nova's line could not be opened (no answer in {} s)", LINE_WAIT.as_secs()))?
            .map_err(|e| anyhow!("Nova's line could not be opened ({e})"))?;
        let (mut sink, mut stream) = socket.split();
        // Not the page on the PC: Nova shows that page what her tools are
        // doing for us, and keeps sending it what is meant for the page.
        sink.send(Message::Text(json!({ "type": "remote", "name": "Discord" }).to_string().into())).await?;
        let number = self.lines.get() + 1;
        self.lines.set(number);
        let (out, mut outgoing) = mpsc::unbounded_channel::<Option<String>>();
        *self.line.borrow_mut() = Some(Line { number, out });
        let nova = self.clone();
        tokio::task::spawn_local(async move {
            loop {
                tokio::select! {
                    next = outgoing.recv() => match next {
                        Some(Some(text)) => { if sink.send(Message::Text(text.into())).await.is_err() { break; } }
                        _ => break,
                    },
                    frame = stream.next() => match frame {
                        Some(Ok(Message::Text(text))) => nova.took(number, text.as_str()),
                        Some(Ok(Message::Close(_))) | Some(Err(_)) | None => break,
                        Some(Ok(_)) => {}
                    },
                }
            }
            let _ = sink.close().await;
            // A line that was hung up on purpose can close after the next one
            // has opened: the reply under way then belongs to the new one.
            let newer = nova.line.borrow().as_ref().is_some_and(|l| l.number != number);
            if newer {
                return;
            }
            nova.line.borrow_mut().take();
            nova.calls.borrow_mut().clear();
            nova.busy.borrow_mut().take();
            let _ = nova.notices.send(Notice::Tool(None));
        });
        Ok(())
    }

    pub fn disconnect(&self) {
        if let Some(line) = self.line.borrow_mut().take() {
            let _ = line.out.send(None);
        }
    }

    fn tell(&self, value: Value) -> bool {
        self.line.borrow().as_ref().is_some_and(|l| l.out.send(Some(value.to_string())).is_ok())
    }

    fn took(&self, number: u64, text: &str) {
        let Ok(msg) = serde_json::from_str::<Value>(text) else { return };
        let kind = msg["type"].as_str().unwrap_or("");
        // Tool activity is passed on whichever reply it belongs to: a reply
        // that was cut off still has to report its tool as cancelled.
        match kind {
            "tool_start" => {
                self.calls.borrow_mut().insert(key(&msg["id"]), msg.clone());
                let _ = self.notices.send(Notice::Tool(Some(msg.clone())));
            }
            "tool_result" => {
                self.calls.borrow_mut().remove(&key(&msg["id"]));
                let _ = self.notices.send(Notice::Tool(Some(msg.clone())));
            }
            "stop_all" => {
                let _ = self.notices.send(Notice::Stop);
            }
            _ => {}
        }
        let mut slot = self.busy.borrow_mut();
        let Some(busy) = slot.as_mut() else { return };
        if busy.stale {
            busy.stale = kind != "done";
            return;
        }
        match kind {
            "delta" => busy.raw.push_str(msg["text"].as_str().unwrap_or("")),
            "segment_end" => {
                let part = self.plain(&busy.raw);
                busy.raw.clear();
                if !part.is_empty() {
                    busy.said = true;
                    let _ = busy.out.send(Reply::Text(part));
                }
            }
            "approval_request" => {
                let call = self.calls.borrow().get(&key(&msg["id"])).cloned();
                let _ = busy.out.send(Reply::Approval { line: number, id: msg["id"].clone(), call, reason: msg["reason"].as_str().map(str::to_string) });
            }
            "error" => {
                if !busy.said {
                    busy.said = true;
                    let _ = busy.out.send(Reply::Text(format!("({})", msg["message"].as_str().unwrap_or("something went wrong"))));
                }
            }
            "done" => {
                slot.take(); // the receiver sees the end of the reply
            }
            _ => {}
        }
    }

    /// Say text to her. Her reply arrives on the returned channel, part by
    /// part, and the channel closes when she is done. auto_approve false makes
    /// every tool that is not marked safe ask, as the page's switch does.
    /// given: the pictures and files that come with the message.
    /// quoted: the post of hers the message replies to, or "" for none. It
    /// travels in its own field, apart from the owner's words: such a post
    /// can hold anyone's text (a lookup result, an alert), and Nova must not
    /// take that for something the owner wrote.
    pub async fn ask(self: &Rc<Self>, text: &str, auto_approve: bool, given: &Given, quoted: &str) -> Result<mpsc::UnboundedReceiver<Reply>> {
        self.connect().await?;
        let (out, replies) = mpsc::unbounded_channel();
        // A reply still under way is cut off by the new message. Nova then sends a
        // 'done' for the old one: everything up to and including it is not ours.
        let stale = self.busy.borrow().is_some();
        *self.busy.borrow_mut() = Some(Busy { stale, raw: String::new(), said: false, out });
        let mut message = json!({ "type": "user", "text": text, "delivery": null });
        // Pictures go the way the page sends them: base64 in the same message.
        // Nova checks and shrinks them and shows them to her (app/vision.py).
        // Files (PDF, DOCX, logs, text) go the same way with their names; she reads them (app/documents.py).
        if !given.files.is_empty() {
            message["files"] = given.files.iter().map(|(name, data)| json!({ "name": name, "data": data })).collect();
        }
        if !given.images.is_empty() {
            message["images"] = given.images.iter().map(|data| json!({ "data": data })).collect();
        }
        if let Some(quoted) = quoted_field(quoted) {
            message["quoted"] = json!(quoted);
        }
        if !self.tell(json!({ "type": "settings", "auto_approve": auto_approve })) || !self.tell(message) {
            self.busy.borrow_mut().take();
            return Err(anyhow!("Nova's line closed"));
        }
        Ok(replies)
    }

    /// The owner's answer to a tool's request, on the line that asked.
    pub fn approve(&self, line: u64, id: &Value, allow: bool) {
        if self.line.borrow().as_ref().is_some_and(|l| l.number == line) {
            self.tell(json!({ "type": "approval", "id": id, "allow": allow }));
        }
    }
}
