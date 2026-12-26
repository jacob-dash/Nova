// The bridge itself: who wrote what where, and what is done about it. Written
// conversation, the ! commands, reminders and pictures all happen here. A call
// is handed to the call helper (bridge.mjs, started for the length of the call
// and gone again afterwards), which is told what the owner writes meanwhile.
use crate::discord::{run_gateway, Account, Event, Fatal};
use crate::dropthread;
use crate::nova::{Given, Notice, Nova, Reply};
use crate::polls::{self, Poll};
use crate::text::{self, pieces, u16len, MESSAGE_ROOM};
use crate::{fail, Cfg};
use anyhow::{anyhow, Result};
use base64::Engine;
use futures_util::StreamExt;
use regex::Regex;
use serde_json::{json, Value};
use std::cell::{Cell, RefCell};
use std::collections::{HashMap, HashSet, VecDeque};
use std::future::Future;
use std::path::{Path, PathBuf};
use std::pin::Pin;
use std::process::Stdio;
use std::rc::Rc;
use std::sync::LazyLock;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::sync::{mpsc, oneshot, Notify};
use tokio::task::spawn_local;

const NO_WINDOW: u32 = 0x0800_0000; // nothing the bridge starts ever shows a console
const HELPER_EXIT_WAIT: Duration = Duration::from_secs(10); // a call helper still running this long after saying it quits is ended
const HELPER_SILENT_WAIT: Duration = Duration::from_secs(45); // and so is one that has printed nothing for this long: it prints a line every 10 s
const HELPER_WRITE_WAIT: Duration = Duration::from_secs(10); // a line it does not take in this time is its last

pub struct Test {
    pub text: String,
    pub answer: String,
    pub pictures: Vec<String>,
}

/// Somewhere an answer can be posted.
#[derive(Clone)]
pub enum Channel {
    /// dm: the owner's own DM with that account, which nobody else reads.
    Discord { account: Rc<Account>, id: String, name: Option<String>, dm: bool },
    /// --selftest-text: the console stands in for the DM.
    Console { name: Option<String> },
}

impl Channel {
    fn is(&self, other: &Channel) -> bool {
        match (self, other) {
            (Channel::Discord { id: a, .. }, Channel::Discord { id: b, .. }) => a == b,
            (Channel::Console { .. }, Channel::Console { .. }) => true,
            _ => false,
        }
    }
    /// Whether only the owner reads what is posted here.
    fn private(&self) -> bool {
        match self {
            Channel::Discord { dm, .. } => *dm,
            Channel::Console { name } => name.is_none(),
        }
    }
    /// How a place that is not the DM is called: "#general" or "a group chat".
    fn place(&self) -> String {
        match self {
            // Anyone in a server can name a thread, and the name goes into
            // what she is told, so only plain name characters are kept.
            Channel::Discord { name: Some(name), .. } | Channel::Console { name: Some(name) } => {
                let plain: String = name.chars().filter(|c| c.is_alphanumeric() || *c == '-' || *c == '_').take(32).collect();
                if plain.is_empty() { "a server channel".to_string() } else { format!("#{plain}") }
            }
            _ => "a group chat".to_string(),
        }
    }
}

/// A picture attached to a message. The name only decides what counts as a
/// picture; it is never used as a file name here.
#[derive(Clone)]
pub struct Shared {
    url: String,
    name: String,
    size: u64,
}

/// One reply of hers. A newer message (or the stop key) aborts it: what is
/// left of it is then not posted.
struct Turn {
    aborted: Cell<bool>,
    wake: Notify,
    line: tokio::sync::Mutex<()>, // her posts go out one at a time, in order
}

impl Turn {
    fn new() -> Rc<Self> {
        Rc::new(Turn { aborted: Cell::new(false), wake: Notify::new(), line: tokio::sync::Mutex::new(()) })
    }
    fn abort(&self) {
        self.aborted.set(true);
        self.wake.notify_waiters();
    }
    async fn cancelled(&self) {
        while !self.aborted.get() {
            self.wake.notified().await;
        }
    }
}

/// Her request for an OK, waiting for the owner's yes or no.
struct Asking {
    id: u64,
    place: Channel,
    answer: RefCell<Option<oneshot::Sender<bool>>>,
}

/// The last N names of something, the oldest forgotten first: a note of what
/// was done already that cannot grow for as long as the bridge runs.
#[derive(Default)]
struct Recent<const N: usize> {
    known: HashSet<String>,
    order: VecDeque<String>,
}

impl<const N: usize> Recent<N> {
    /// Note a name. False when it was there already.
    fn insert(&mut self, name: String) -> bool {
        if !self.known.insert(name.clone()) {
            return false;
        }
        self.order.push_back(name);
        while self.order.len() > N {
            if let Some(oldest) = self.order.pop_front() {
                self.known.remove(&oldest);
            }
        }
        true
    }
    fn contains(&self, name: &str) -> bool {
        self.known.contains(name)
    }
}

/// An outbox file being posted: its text as it goes out, and how many of its
/// messages Discord has taken, so a retry goes on where the last try stopped.
struct Posting {
    words: String,
    sent: usize,
}

#[derive(Default)]
struct State {
    asking: Option<Rc<Asking>>,
    turn: Option<Rc<Turn>>,
    picture_to: Option<Channel>, // where a picture she makes is posted
    drawing: HashMap<String, Channel>, // her picture tool calls under way, by id, and where each was asked for
    sherlock_waiting: VecDeque<(&'static str, Vec<String>, Channel)>, // engine: sherlock or maigret
    sherlock_running: bool,
    record_search_running: bool,
    discovery_running: bool,
    helper: Option<mpsc::UnboundedSender<String>>, // the call helper, while a call is on
    ringing: bool,
    unsent: bool,
    handing: bool,
    polling: bool,
    passing: HashSet<String>, // polls whose choice is on its way to its thread right now
    // Sherlock results and reminders already posted while this bridge runs,
    // so one whose file cannot be deleted or saved afterwards is not posted
    // again every few seconds. Also what was complained about in the log
    // once, so it is not said again at every look.
    sent: Recent<500>,
    posting: HashMap<String, Posting>, // outbox files part-way posted, by kind/name
    handled: Recent<200>,              // ids of the owner's messages already acted on
    counter: u64,
    netguard_seen: Option<bool>, // whether NetGuard's key list answered last time
}

pub struct App {
    cfg: Cfg,
    nova: Rc<Nova>,
    web: reqwest::Client, // for Discord's file servers: no redirects followed
    user: RefCell<Option<Rc<Account>>>,
    bot: RefCell<Option<Rc<Account>>>,
    test: Option<Test>,
    voice: bool, // Nova has a voice
    st: RefCell<State>,
}

/// Clears one of the busy flags in State when dropped, so a task that panics
/// part-way does not leave its feature switched off until the next restart.
struct Busy {
    app: Rc<App>,
    flag: fn(&mut State) -> &mut bool,
}
impl Busy {
    fn new(app: &Rc<App>, flag: fn(&mut State) -> &mut bool) -> Busy {
        Busy { app: app.clone(), flag }
    }
}
impl Drop for Busy {
    fn drop(&mut self) {
        if let Ok(mut st) = self.app.st.try_borrow_mut() {
            *(self.flag)(&mut st) = false;
        }
    }
}

struct Typing(tokio::task::JoinHandle<()>);
impl Drop for Typing {
    fn drop(&mut self) {
        self.0.abort();
    }
}

fn now_secs() -> u64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map_or(0, |d| d.as_secs())
}

fn now_ms() -> f64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map_or(0.0, |d| d.as_millis() as f64)
}

/// A daily reminder's clock time and whether it skips weekends; None for one
/// that goes off once.
fn repeat_of(item: &Value) -> Option<(u32, u32, bool)> {
    let repeat = item["repeat"].as_str()?;
    let (hour, minute) = (item["hour"].as_u64()?, item["minute"].as_u64()?);
    (hour < 24 && minute < 60).then_some((hour as u32, minute as u32, repeat == "weekdays"))
}

fn cut(text: &str, most: usize) -> String {
    if u16len(text) > most { format!("{}…", &text[..text::prefix_u16(text, most)]) } else { text.to_string() }
}

fn id_text(v: &Value) -> String {
    v.as_str().map_or_else(|| v.to_string(), str::to_string)
}

static SHARED_NAME: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?i)\.(png|jpe?g|webp|gif)$").unwrap());
/// Files Nova reads for the owner (app/documents.py says the same).
static DOCUMENT_NAME: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?i)\.(pdf|docx|log(\.\d{1,3})?|txt|md|markdown)$").unwrap());
static SHARED_FILE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^shared-[\w-]+\.(png|jpg|gif|webp|bin)$").unwrap());
static PICTURE_FILE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?i)\.(png|jpe?g|webp)$").unwrap());
static IMAGE_SAVED: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?m)^(?:Image|Screenshot) saved: (.+)$").unwrap());
/// Her tools whose result names pictures to post ("Image saved:" or
/// "Screenshot saved:" lines): plugins/image_gen.py and plugins/screenshots.py.
const PICTURE_TOOLS: [&str; 2] = ["generate_image", "send_screenshots"];
/// Tools the owner is asked about even with DISCORD_APPROVE_ALL=1: what they
/// send cannot be taken back, and a screen can show anything.
const ALWAYS_ASKS: [&str; 1] = ["send_screenshots"];
static REPORT_LINE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?m)^Report: (.+)$").unwrap());
static REPORT_NAME: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^search-[a-f0-9]{32}\.txt$").unwrap());
static OUTBOX_NAME: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^job-(\d+)\.json$").unwrap());
static MESSAGE_NAME: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^msg-(\d{1,30})\.json$").unwrap());

/// Set once the log has said the reminders file is in trouble: it is read every few seconds.
static REMINDERS_COMPLAINED: std::sync::atomic::AtomicBool = std::sync::atomic::AtomicBool::new(false);
const PRINTED_MOST: u64 = 1 << 20; // what one Python script may print and have kept
const NOTES_MOST: u64 = 256 << 10; // and of its notes (stderr)
const OUTBOX_UNREAD_SECS: u64 = 600; // an outbox file still unreadable at this age is set aside
const OUTBOX_FAILED_KEEP: usize = 50; // files kept in an outbox's failed folder, the newest

/// End a program the bridge started and everything it started in turn (the
/// call helper's browser and ffmpeg, a Python script's own children): ending
/// only the program itself leaves those running with nobody to stop them.
async fn kill_tree(child: &mut tokio::process::Child) {
    #[cfg(windows)]
    {
        // None once it has ended and been waited for: nothing of it is left to end.
        if let Some(pid) = child.id() {
            let mut command = tokio::process::Command::new("taskkill");
            command.args(["/T", "/F", "/PID", &pid.to_string()]).stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null()).creation_flags(NO_WINDOW);
            let done = tokio::time::timeout(Duration::from_secs(5), command.status()).await;
            if matches!(done, Ok(Ok(status)) if status.success()) {
                return;
            }
        }
    }
    let _ = child.start_kill(); // taskkill missing or refused: the program itself at least
}

/// Whether Discord refused a post for what is in it, so that sending the same
/// again can never work. Not being let in (401, 403), a channel that is gone
/// (404) and being told to slow down are about the connection, not the post.
fn refused_for_good(error: &anyhow::Error) -> bool {
    error.downcast_ref::<crate::discord::Refused>().is_some_and(|r| (400..500).contains(&r.status) && ![401, 403, 404, 408, 429].contains(&r.status))
}

/// Move an outbox file that can never be posted into the outbox's failed
/// folder, out of the way of the ones behind it, and keep that folder small.
fn set_aside(file: &Path) -> std::io::Result<()> {
    let folder = file.parent().unwrap_or(Path::new(".")).join("failed");
    std::fs::create_dir_all(&folder)?;
    std::fs::rename(file, folder.join(file.file_name().unwrap_or_default()))?;
    let mut kept: Vec<(SystemTime, PathBuf)> = std::fs::read_dir(&folder)?
        .flatten()
        .filter(|e| e.file_type().is_ok_and(|t| t.is_file()))
        .map(|e| (e.metadata().and_then(|m| m.modified()).unwrap_or(UNIX_EPOCH), e.path()))
        .collect();
    kept.sort();
    let extra = kept.len().saturating_sub(OUTBOX_FAILED_KEEP);
    for (_, old) in kept.into_iter().take(extra) {
        let _ = std::fs::remove_file(old);
    }
    Ok(())
}

/// What an outbox file holds.
enum Queued {
    Words(String),
    Nothing,    // read, and it has no text to post
    Unreadable, // not read or not JSON: half-written, locked or broken
}

fn queued_in(file: &Path) -> Queued {
    let Some(value) = std::fs::read_to_string(file).ok().and_then(|raw| serde_json::from_str::<Value>(raw.trim_start_matches('\u{feff}')).ok()) else {
        return Queued::Unreadable;
    };
    match value["text"].as_str().map(str::trim) {
        Some(words) if !words.is_empty() => Queued::Words(words.to_string()),
        _ => Queued::Nothing,
    }
}

fn older_than(file: &Path, seconds: u64) -> bool {
    std::fs::metadata(file).and_then(|m| m.modified()).ok().and_then(|at| at.elapsed().ok()).is_some_and(|age| age.as_secs() > seconds)
}
static CANCEL_REMINDER: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?i)^(?:cancel|delete|remove)\s+#?(\d+)$").unwrap());
static NUMBER: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^#?(\d+)$").unwrap());
static VOICE_WORD: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?i)^!(enroll|enrol|forgetvoice)(?:\s+(\w+))?$").unwrap());
static SUBMIT: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^--submit(?:\s|$)").unwrap());

const SHARED_HOSTS: [&str; 2] = ["cdn.discordapp.com", "media.discordapp.net"];
const SHARED_MAX: usize = 4; // pictures and files taken from one message
const SHARED_BYTES: u64 = 8 << 20; // the most one picture may weigh
const DOCUMENT_BYTES: u64 = 10 << 20; // the most one PDF, DOCX, log or text file may weigh
const DOCUMENTS_MAX: usize = 3; // and how many of them, and DOCUMENT_BYTES together: Nova takes no more at once
const SHARED_TOTAL: u64 = 11 << 20; // and all of one message's: as base64 they must fit one 16 MB websocket message
const SHARED_KEEP_MS: f64 = 3600e3; // a file older than this is left over
const SHARED_KEEP_BYTES: u64 = 64 << 20; // the folder never holds more than this

impl Shared {
    fn document(&self) -> bool {
        DOCUMENT_NAME.is_match(&self.name)
    }
    fn most(&self) -> u64 {
        if self.document() { DOCUMENT_BYTES } else { SHARED_BYTES }
    }
}

/// The attachments on a message that she can look at or read: pictures, and
/// PDF, DOCX, log and text files (a long message Discord turned into
/// message.txt is one too).
fn shared_in(msg: &Value) -> Vec<Shared> {
    let mut out = Vec::new();
    for a in msg["attachments"].as_array().into_iter().flatten() {
        let Some(url) = a["url"].as_str() else { continue };
        let mut name = a["filename"].as_str().unwrap_or("").to_string();
        if !SHARED_NAME.is_match(&name) && !DOCUMENT_NAME.is_match(&name) {
            if let Ok(parsed) = reqwest::Url::parse(url) {
                name = parsed.path().rsplit('/').next().unwrap_or("").to_string();
            }
        }
        if SHARED_NAME.is_match(&name) || DOCUMENT_NAME.is_match(&name) {
            out.push(Shared { url: url.to_string(), name, size: a["size"].as_u64().unwrap_or(0) });
        }
    }
    out
}

impl App {
    fn on(&self, key: &str, fallback: bool) -> bool {
        self.cfg.on(key, fallback)
    }
    fn calls(&self) -> bool {
        self.user.borrow().is_some()
    }
    fn rings(&self) -> bool {
        self.calls() && self.on("DISCORD_REMINDER_CALL", true)
    }
    fn in_call(&self) -> bool {
        self.st.borrow().helper.is_some()
    }
    /// Note that a message of the owner's (by its id) is being acted on.
    /// False when it was already: Discord handed it over twice, or both
    /// accounts read it. One with no id (a test) is always new.
    fn first_time(&self, message: &str) -> bool {
        message.is_empty() || self.st.borrow_mut().handled.insert(message.to_string())
    }

    // ------------------------------------------------------------- posting ----
    /// One message. quiet: it can hold any text, so nobody is pinged by it.
    async fn send(self: &Rc<Self>, channel: &Channel, words: &str, quiet: bool) -> Result<()> {
        match channel {
            Channel::Discord { account, id, .. } => account.send(id, words, quiet).await,
            Channel::Console { .. } => {
                println!("--- message, {} characters ---\n{words}", u16len(words));
                // Her question gets the answer the test was given.
                let question = self.st.borrow().asking.as_ref().map(|a| a.id);
                if let (Some(question), Some(test)) = (question, self.test.as_ref()) {
                    let (app, channel, answer) = (self.clone(), channel.clone(), test.answer.clone());
                    spawn_local(async move {
                        tokio::time::sleep(Duration::from_millis(50)).await;
                        if app.st.borrow().asking.as_ref().map(|a| a.id) == Some(question) {
                            println!("--- you: {answer} ---");
                            app.wrote_boxed(channel, answer, "user", Vec::new()).await;
                        }
                    });
                }
                Ok(())
            }
        }
    }

    /// Post text in a channel, in as many messages as it takes.
    async fn post(self: &Rc<Self>, channel: &Channel, words: &str, quiet: bool) -> Result<()> {
        for piece in pieces(words, MESSAGE_ROOM) {
            self.send(channel, &piece, quiet).await?;
        }
        Ok(())
    }

    async fn send_file(&self, channel: &Channel, file: &Path, name: &str, words: &str) -> Result<()> {
        match channel {
            Channel::Discord { account, id, .. } => account.send_file(id, file, name, words).await,
            Channel::Console { .. } => {
                println!("--- attachment: {} ---{}", file.display(), if words.is_empty() { String::new() } else { format!("\n{words}") });
                Ok(())
            }
        }
    }

    /// Show her as typing in a channel until the returned value is dropped.
    /// Discord drops the line after ten seconds, so it is sent again before
    /// that; not while she is only waiting for the owner (waits).
    fn show_typing(self: &Rc<Self>, channel: &Channel, waits: bool) -> Typing {
        let (app, channel) = (self.clone(), channel.clone());
        Typing(spawn_local(async move {
            loop {
                if !(waits && app.st.borrow().asking.is_some()) {
                    match &channel {
                        Channel::Discord { account, id, .. } => account.typing(id).await,
                        Channel::Console { .. } => println!("  (typing)"),
                    }
                }
                tokio::time::sleep(Duration::from_secs(8)).await;
            }
        }))
    }

    /// Post a picture as an attachment. Only a file image_gen.py saved in its
    /// own folder, or a screenshot in hers (app/screenshots.py), is ever sent,
    /// whatever path is asked for.
    async fn send_picture(&self, channel: &Channel, file: &str) -> Result<()> {
        let real = std::path::absolute(file)?;
        let shown = real.to_string_lossy();
        let inside = ["images", "screenshots"].iter().any(|name| {
            let folder = format!("{}{}", self.cfg.home.join(name).to_string_lossy().to_lowercase(), std::path::MAIN_SEPARATOR);
            shown.to_lowercase().starts_with(&folder)
        });
        if !inside || !PICTURE_FILE.is_match(&shown) || !real.is_file() {
            return Err(anyhow!("that is not a picture in the images or screenshots folder"));
        }
        let name = real.file_name().map(|n| n.to_string_lossy().into_owned()).unwrap_or_default();
        self.send_file(channel, &real, &name, "").await
    }

    // -------------------------------------------------------------- Python ----
    /// Run one of the Python scripts beside the bridge with Nova's Python. No
    /// shell: the words go to it as separate arguments, exactly as written.
    /// Gives back what it printed, its notes when asked for, and why it failed.
    /// piped: the words go to it on its stdin instead (a JSON list, for a
    /// script started with --stdin), so that what is looked up is not in the
    /// command line, where every program on the PC can read it.
    async fn python(&self, script: &str, words: &[String], seconds: u64, notes: bool, piped: bool) -> (String, String, Option<String>) {
        let mut command = tokio::process::Command::new(self.cfg.python());
        command.arg(self.cfg.here.join(script));
        if piped {
            command.arg("--stdin");
        } else {
            command.args(words);
        }
        command
            .current_dir(&self.cfg.root)
            .env("PYTHONIOENCODING", "utf-8")
            .stdin(if piped { Stdio::piped() } else { Stdio::null() })
            .stdout(Stdio::piped())
            .stderr(if notes { Stdio::piped() } else { Stdio::null() })
            .kill_on_drop(true);
        #[cfg(windows)]
        command.creation_flags(NO_WINDOW);
        let mut child = match command.spawn() {
            Ok(child) => child,
            Err(e) => return (String::new(), String::new(), Some(format!("Python did not start ({e})"))),
        };
        let (mut out, mut err) = (Vec::new(), Vec::new());
        let (mut stdout, stderr, stdin) = (child.stdout.take().unwrap(), child.stderr.take(), child.stdin.take());
        let read = async {
            // Written while its output is read, so neither side waits on a full pipe.
            let given = async {
                if let Some(mut stdin) = stdin {
                    let _ = stdin.write_all(json!(words).to_string().as_bytes()).await;
                    let _ = stdin.shutdown().await;
                }
            };
            // At most 1 MB is kept, however much it prints. True when it printed that much.
            let printed = async {
                let mut limited = (&mut stdout).take(PRINTED_MOST);
                let _ = limited.read_to_end(&mut out).await;
                out.len() as u64 >= PRINTED_MOST
            };
            // Its notes: the first 256 KB are kept and the rest is read and
            // dropped, so it never stands still on notes nobody takes.
            let notes = async {
                if let Some(mut stderr) = stderr {
                    let _ = (&mut stderr).take(NOTES_MOST).read_to_end(&mut err).await;
                    let _ = tokio::io::copy(&mut stderr, &mut tokio::io::sink()).await;
                }
            };
            let printed = async { tokio::join!(printed, given).0 };
            tokio::pin!(printed, notes);
            tokio::select! {
                // Printed too much: it is ended now, not when its notes end.
                full = &mut printed => if !full { notes.await },
                _ = &mut notes => { printed.await; }
            }
        };
        let finished = tokio::time::timeout(Duration::from_secs(seconds), read).await;
        let why = match finished {
            Err(_) => {
                kill_tree(&mut child).await;
                let _ = tokio::time::timeout(Duration::from_secs(5), child.wait()).await;
                Some("it took too long".to_string())
            }
            Ok(()) if out.len() as u64 >= PRINTED_MOST => {
                kill_tree(&mut child).await; // it would wait forever to print the rest
                let _ = tokio::time::timeout(Duration::from_secs(5), child.wait()).await;
                None
            }
            Ok(()) => match child.wait().await {
                Ok(status) if status.success() => None,
                Ok(status) => Some(format!("exit code {}", status.code().unwrap_or(-1))),
                Err(e) => Some(e.to_string()),
            },
        };
        (String::from_utf8_lossy(&out).into_owned(), String::from_utf8_lossy(&err).into_owned(), why)
    }

    /// Run lookup.py and give back what it printed.
    async fn lookup(&self, what: &str, words: &[String]) -> String {
        let mut all = vec![what.to_string()];
        all.extend_from_slice(words);
        let (out, _, why) = self.python("lookup.py", &all, text::lookup_seconds(what), false, true).await;
        if !out.trim().is_empty() {
            // At most about ten messages of it are posted.
            let answer = out.trim();
            return if u16len(answer) > 20000 { format!("{}\n(The answer was too long to post in full.)", cut(answer, 20000)) } else { answer.to_string() };
        }
        log!("lookup {what} failed: {}", why.unwrap_or_else(|| "it printed nothing".into()));
        "I couldn't look that up just now (the reason is in the bridge's log).".to_string()
    }

    /// Make a picture: the saved file's path, or one plain line saying why not.
    async fn make_image(&self, shape: &str, quality: &str, prompt: &str) -> Result<String, String> {
        let words = [shape.to_string(), quality.to_string(), prompt.to_string()];
        let (out, notes, why) = self.python("image.py", &words, 420, true, false).await;
        // Diagnostic output; never contains a provider API key.
        for note in notes.lines().filter(|n| n.starts_with("[image]")) {
            log!(" {}", cut(note.trim(), 300).trim_end_matches('…'));
        }
        let made: Value = out.trim().lines().last().and_then(|l| serde_json::from_str(l).ok()).unwrap_or(Value::Null);
        if let Some(path) = made["path"].as_str().filter(|p| !p.is_empty()) {
            return Ok(path.to_string());
        }
        if let Some(error) = made["error"].as_str().filter(|e| !e.is_empty()) {
            return Err(error.to_string());
        }
        log!("image failed: {}", why.unwrap_or_else(|| "it printed nothing".into()));
        Err("I couldn't make that picture just now (the reason is in the bridge's log).".to_string())
    }

    // ------------------------------------------------------------ sherlock ----
    /// Only attach reports generated inside Nova's Sherlock report directory.
    async fn send_sherlock_report(&self, channel: &Channel, answer: &str) -> String {
        let Some(found) = REPORT_LINE.captures(answer) else { return answer.to_string() };
        let line = found.get(0).unwrap().as_str();
        let attach = async {
            let folder = std::fs::canonicalize(self.cfg.root.join("data").join("sherlock"))?;
            let file = std::fs::canonicalize(found[1].trim())?;
            let name = file.file_name().map(|n| n.to_string_lossy().into_owned()).unwrap_or_default();
            let inside = file.parent().is_some_and(|p| p.to_string_lossy().to_lowercase() == folder.to_string_lossy().to_lowercase());
            if !inside || !REPORT_NAME.is_match(&name) {
                return Err(anyhow!("invalid report path"));
            }
            self.send_file(channel, &file, "sherlock-report.txt", "").await
        };
        match attach.await {
            Ok(()) => answer.replace(line, "Full report attached."),
            Err(e) => {
                log!("could not attach Sherlock report: {e}");
                answer.replace(line, "The report is saved on the PC; I could not attach it here.")
            }
        }
    }

    /// !sherlock lookups run one after another: a lookup takes a minute or
    /// more, so a second one asked for meanwhile waits its turn. Each result
    /// is posted where it was asked for as soon as it is done.
    async fn run_sherlock_queue(self: &Rc<Self>) {
        self.st.borrow_mut().sherlock_running = true;
        let _busy = Busy::new(self, |st| &mut st.sherlock_running);
        loop {
            let next = self.st.borrow_mut().sherlock_waiting.pop_front();
            let Some((engine, words, channel)) = next else { break };
            let typed = self.show_typing(&channel, false);
            let found = self.lookup(engine, &words).await;
            let answer = self.send_sherlock_report(&channel, &found).await;
            match self.post(&channel, &answer, true).await {
                Ok(()) => log!("  {engine} lookup for {} posted, {} still waiting", words[0], self.st.borrow().sherlock_waiting.len()),
                Err(e) => log!("could not post a Sherlock result: {e}"), // the next one still runs
            }
            drop(typed);
        }
    }

    /// Sherlock lookups she was asked for over Discord. Her sherlock_search
    /// tool only queues a lookup and Nova runs it in the background, long after
    /// the reply that asked for it is over (plugins/sherlock.py). Each finished
    /// one is left as a file in data/sherlock/outbox/ and posted here, in the
    /// owner's DM, with its report. One that cannot be posted yet stays there.
    async fn hand_over_sherlock(self: &Rc<Self>) {
        if std::mem::replace(&mut self.st.borrow_mut().handing, true) {
            return;
        }
        let _busy = Busy::new(self, |st| &mut st.handing);
        self.hand_over().await;
        self.hand_over_messages().await;
    }

    /// Messages Nova left for the owner's DM (app/discord_outbox.py): phone
    /// alerts from the App Monitor and follow-ups on coding agents she started.
    /// Each is data/discord/outbox/msg-<number>.json with ready-made text,
    /// posted in number order and then deleted. One that cannot be posted yet
    /// stays there for the next look.
    async fn hand_over_messages(self: &Rc<Self>) {
        self.hand_over_from(&self.cfg.root.join("data").join("discord").join("outbox"), false).await;
    }

    async fn hand_over(self: &Rc<Self>) {
        self.hand_over_from(&self.cfg.root.join("data").join("sherlock").join("outbox"), true).await;
    }

    /// Post what waits in one outbox folder, oldest first, each file deleted
    /// once it is posted. A look ends early only for what the next look can
    /// mend (not signed in, Discord not reachable or asking to slow down): the
    /// files then stay as they are, and one that was part-way posted goes on
    /// from its next message. What can never be posted does not hold up the
    /// files behind it: a file Discord refuses for its content, or one still
    /// unreadable ten minutes on, is moved to the outbox's failed folder.
    async fn hand_over_from(self: &Rc<Self>, outbox: &Path, sherlock: bool) {
        let (kind, what) = if sherlock { ("sherlock", "a queued Sherlock result") } else { ("message", "a message from Nova") };
        let Ok(entries) = std::fs::read_dir(outbox) else { return };
        let mut queued: Vec<(u128, String)> = entries
            .flatten()
            .filter_map(|e| {
                let name = e.file_name().to_string_lossy().into_owned();
                let number = if sherlock { OUTBOX_NAME.captures(&name) } else { MESSAGE_NAME.captures(&name) }?[1].parse().ok()?;
                Some((number, name))
            })
            .collect();
        queued.sort(); // in the order they were asked for
        // What was part-way posted and is gone from the folder since is forgotten.
        self.st.borrow_mut().posting.retain(|key, _| key.split_once('/').is_none_or(|(k, name)| k != kind || queued.iter().any(|(_, n)| n == name)));
        for (_, name) in queued {
            let file = outbox.join(&name);
            let key = format!("{kind}/{name}");
            // Said once in the log, not at every look.
            let once = |note: String| {
                if self.st.borrow_mut().sent.insert(format!("noted/{key}")) {
                    log!("{note}");
                }
            };
            if !self.st.borrow().sent.contains(&key) {
                let words = match queued_in(&file) {
                    Queued::Words(words) => words,
                    Queued::Nothing => String::new(),
                    Queued::Unreadable => {
                        // Still being written, or broken: left for the next look, and set aside when it stays that way.
                        if older_than(&file, OUTBOX_UNREAD_SECS) {
                            match set_aside(&file) {
                                Ok(()) => log!("{what} could not be read for {} minutes; moved to the outbox's failed folder: {name}", OUTBOX_UNREAD_SECS / 60),
                                Err(e) => once(format!("{what} cannot be read, and could not be moved out of the way ({e}): {name}")),
                            }
                        }
                        continue;
                    }
                };
                if !words.is_empty() {
                    let Some(channel) = self.owner_channel("bot").await else { return }; // not signed in yet: at the next look
                    // A Sherlock result's report is attached once, before its first message.
                    let begun = self.st.borrow().posting.get(&key).map(|p| (p.words.clone(), p.sent));
                    let (answer, done) = match begun {
                        Some(begun) => begun,
                        None => {
                            let answer = if sherlock { self.send_sherlock_report(&channel, &words).await } else { words };
                            self.st.borrow_mut().posting.insert(key.clone(), Posting { words: answer.clone(), sent: 0 });
                            (answer, 0)
                        }
                    };
                    let mut refused = None;
                    // Lookup content can hold any text, so a Sherlock result pings nobody.
                    for piece in pieces(&answer, MESSAGE_ROOM).iter().skip(done) {
                        match self.send(&channel, piece, sherlock).await {
                            Ok(()) => {
                                if let Some(posting) = self.st.borrow_mut().posting.get_mut(&key) {
                                    posting.sent += 1;
                                }
                            }
                            Err(e) if refused_for_good(&e) => {
                                refused = Some(e);
                                break;
                            }
                            Err(e) => return log!("could not post {what} yet: {e}"),
                        }
                    }
                    self.st.borrow_mut().posting.remove(&key);
                    if let Some(e) = refused {
                        match set_aside(&file) {
                            Ok(()) => log!("Discord will not take {what} ({e}); moved to the outbox's failed folder: {name}"),
                            Err(aside) => {
                                // Not tried again at every look: it is cleared at the next one instead.
                                self.st.borrow_mut().sent.insert(key.clone());
                                once(format!("Discord will not take {what} ({e}), and it could not be moved out of the way ({aside}): {name}"));
                            }
                        }
                        continue;
                    }
                    log!("{} posted: {name}", if sherlock { "queued sherlock result" } else { "message from Nova" });
                    self.st.borrow_mut().sent.insert(key.clone());
                }
            }
            if let Err(e) = std::fs::remove_file(&file) {
                // It is not posted twice (see State.sent), and the ones behind it still go out.
                once(format!("could not clear {what} that is dealt with ({e}): {name}"));
            }
        }
    }

    // --------------------------------------------------------------- polls ----
    // A decision the owner makes by tapping a number under a post in the DM:
    // see polls.rs, which decides everything. Here is only what talks to
    // Discord and to T3 Code.
    fn polls_dir(&self) -> PathBuf {
        self.cfg.root.join("data").join("discord").join("polls")
    }

    /// How long a poll waits when its request does not say (DISCORD_POLL_MINUTES, else 30).
    fn poll_minutes(&self) -> u64 {
        self.cfg.get("DISCORD_POLL_MINUTES").trim().parse::<u64>().ok().filter(|m| *m > 0).unwrap_or(30).min(1440)
    }

    /// The owner's DM a poll was posted in, with the account that posted it;
    /// None while that account is not connected.
    async fn poll_place(&self, poll: &Poll) -> Option<(Rc<Account>, String)> {
        for via in ["bot", "user"] {
            if let Some(Channel::Discord { account, id, .. }) = self.owner_channel(via).await {
                if id == poll.channel {
                    return Some((account, id));
                }
            }
        }
        None
    }

    /// Every few seconds: post the polls that were asked for, finish their
    /// number buttons, give the default to the ones nobody answered in time,
    /// and pass on the choices that have not reached their thread yet.
    /// DISCORD_POLLS=0 switches all of it off.
    async fn look_at_polls(self: &Rc<Self>) {
        if !self.on("DISCORD_POLLS", true) || std::mem::replace(&mut self.st.borrow_mut().polling, true) {
            return;
        }
        let _busy = Busy::new(self, |st| &mut st.polling);
        let folder = self.polls_dir();
        polls::sweep_withdrawn(&folder);
        let (waiting, bad) = polls::waiting(&folder, self.poll_minutes());
        for (file, why) in bad {
            let name = file.file_name().map(|n| n.to_string_lossy().into_owned()).unwrap_or_default();
            match set_aside(&file) {
                Ok(()) => {
                    polls::record_refused(&folder, &file, &why, now_secs());
                    log!("a poll request cannot be posted ({why}); moved to the polls' failed folder: {name}");
                }
                Err(e) => {
                    if self.st.borrow_mut().sent.insert(format!("noted/poll/{name}")) {
                        log!("a poll request cannot be posted ({why}), and could not be moved out of the way ({e}): {name}");
                    }
                }
            }
        }
        for poll in waiting {
            if poll.chosen != 0 {
                self.pass_on(poll).await;
            } else if polls::withdrawn(&poll) {
                // Nova took it back (answered elsewhere, or its request is gone): the post goes too,
                // so nothing is left in the DM to tap that would do nothing.
                if poll.posted != 0 {
                    let Some((account, channel)) = self.poll_place(&poll).await else { continue };
                    if let Err(e) = account.delete_message(&channel, &poll.message).await {
                        let gone = e.downcast_ref::<crate::discord::Refused>().is_some_and(|r| r.status == 404);
                        if !gone && !refused_for_good(&e) {
                            if self.st.borrow_mut().sent.insert(format!("noted/poll-withdrawn/{}", poll.id)) {
                                log!("could not take back poll {} yet: {e}", poll.id);
                            }
                            continue;
                        }
                    }
                }
                polls::record(&folder, "withdrawn", &poll, now_secs());
                log!("poll {} withdrawn", poll.id);
                if let Err(e) = polls::clear(&poll) {
                    log!("could not clear poll {} that was withdrawn ({e})", poll.id);
                }
            } else if poll.posted == 0 {
                // Only ever in the owner's own DM.
                let Some(Channel::Discord { account, id: channel, .. }) = self.owner_channel("bot").await else { return };
                match account.send_for_id(&channel, &poll.text()).await {
                    Ok(message) => {
                        let now = now_secs();
                        if !polls::set(&poll.file, &[("message", json!(message)), ("channel", json!(channel)), ("posted", json!(now)), ("buttons", json!(0))]) {
                            log!("poll {} is posted, but its file could not be written: its reactions will not count", poll.id);
                            continue;
                        }
                        polls::record(&folder, "asked", &poll, now);
                        if poll.default == 0 {
                            log!("poll {} posted: {} options, waits for its answer", poll.id, poll.options.len());
                        } else {
                            log!("poll {} posted: {} options, {} minutes", poll.id, poll.options.len(), poll.minutes);
                        }
                        self.add_buttons(&account, &Poll { message, channel, ..poll }).await;
                    }
                    Err(e) if refused_for_good(&e) => {
                        polls::record_refused(&folder, &poll.file, "Discord will not take it", now_secs());
                        let _ = set_aside(&poll.file);
                        log!("Discord will not take poll {} ({e}); moved to the polls' failed folder", poll.id);
                    }
                    Err(e) => return log!("could not post poll {} yet: {e}", poll.id),
                }
            } else if poll.due(now_secs()) {
                if let Some(decided) = polls::decide(&poll.file, poll.default, "timeout", now_secs(), self.poll_minutes()) {
                    log!("poll {}: no answer in {} minutes, the default it is ({})", decided.id, decided.minutes, decided.chosen);
                    self.pass_on(decided).await;
                }
            } else if poll.buttons < poll.buttons_wanted() {
                if let Some((account, _)) = self.poll_place(&poll).await {
                    self.add_buttons(&account, &poll).await;
                }
            }
        }
    }

    /// The number reactions under a poll, 1 to however many options it has,
    /// and the check mark where several may be chosen.
    /// One that Discord does not take now is tried again at the next look.
    async fn add_buttons(&self, account: &Rc<Account>, poll: &Poll) {
        for n in poll.buttons + 1..=poll.buttons_wanted() {
            if let Err(e) = account.react(&poll.channel, &poll.message, &poll.button(n)).await {
                if self.st.borrow_mut().sent.insert(format!("noted/poll-buttons/{}", poll.id)) {
                    log!("could not put number {n} under poll {} yet: {e}", poll.id);
                }
                return;
            }
            polls::set(&poll.file, &[("buttons", json!(n))]);
        }
    }

    /// A poll has its choice: send it to the T3 Code thread that waits for it,
    /// say so in the DM, and clear the poll away. What cannot be done now is
    /// done at a later look; after a day it is given up on, and the DM is told.
    async fn pass_on(self: &Rc<Self>, mut poll: Poll) {
        if !self.st.borrow_mut().passing.insert(poll.id.clone()) {
            return; // already on its way
        }
        let folder = self.polls_dir();
        if !poll.request.is_empty() {
            // What a T3 Code thread waits on: Nova answers that request with the choice
            // (app/t3_polls.py) and says in the DM how it went. No message to the thread.
            if polls::hand_over(&poll, now_secs()) {
                polls::record(&folder, "handed", &poll, now_secs());
                log!("poll {}: the choice is left for Nova to answer request {}", poll.id, poll.request);
                if let Err(e) = polls::clear(&poll) {
                    log!("could not clear poll {} that is dealt with ({e})", poll.id);
                }
            } else if self.st.borrow_mut().sent.insert(format!("noted/poll-handed/{}", poll.id)) {
                log!("poll {}: its choice could not be left for Nova yet", poll.id);
            }
            self.st.borrow_mut().passing.remove(&poll.id);
            return;
        }
        let stale = now_secs().saturating_sub(poll.decided) > polls::GIVE_UP_SECS;
        if !poll.delivered && !poll.thread.is_empty() {
            match self.tell_thread(&poll.thread, &poll.thread_message()).await {
                Ok(()) => {
                    poll.delivered = true;
                    polls::set(&poll.file, &[("delivered", json!(true))]);
                    polls::record(&folder, "delivered", &poll, now_secs());
                    log!("poll {}: option {} sent to its thread", poll.id, poll.chosen);
                }
                Err(e) => {
                    if self.st.borrow_mut().sent.insert(format!("noted/poll-thread/{}", poll.id)) {
                        log!("poll {}: its thread could not be told yet ({e})", poll.id);
                    }
                }
            }
        }
        let reached = poll.delivered || poll.thread.is_empty();
        let words = if reached {
            Some(if poll.told { format!("Poll {}: the choice has reached the thread now.", poll.id) } else { poll.note((!poll.thread.is_empty()).then_some(true)) })
        } else if stale {
            Some(poll.note_gave_up())
        } else if !poll.told {
            Some(poll.note(Some(false)))
        } else {
            None
        };
        let mut said = words.is_none();
        if let Some(words) = words {
            let place = match self.poll_place(&poll).await {
                Some((account, id)) => Some(Channel::Discord { account, id, name: None, dm: true }),
                None => self.owner_channel("bot").await,
            };
            if let Some(place) = place {
                match self.send(&place, &words, true).await {
                    Ok(()) => said = true,
                    Err(e) => log!("could not post in the DM: {e}"),
                }
            }
        }
        if (reached && said) || stale {
            if !reached {
                polls::record(&folder, "undelivered", &poll, now_secs());
                log!("poll {}: its thread could not be told for a day; given up", poll.id);
            }
            if let Err(e) = std::fs::remove_file(&poll.file) {
                log!("could not clear poll {} that is dealt with ({e})", poll.id);
            }
        } else if !reached && said && !poll.told {
            polls::set(&poll.file, &[("told", json!(true))]);
        }
        self.st.borrow_mut().passing.remove(&poll.id);
    }

    /// Send a message to a T3 Code thread with T3 Code's own command-line
    /// tool, as Nova does (app/t3.py): the program its launcher names, run
    /// directly, the message on its stdin.
    async fn tell_thread(&self, thread: &str, message: &str) -> Result<(), String> {
        let home = std::env::var_os("T3CODE_HOME").map(PathBuf::from).or_else(|| std::env::var_os("USERPROFILE").or_else(|| std::env::var_os("HOME")).map(|h| PathBuf::from(h).join(".t3")));
        let Some(home) = home else { return Err("T3 Code's folder is not known".into()) };
        let launcher = home.join("bin").join("t3.cmd");
        let Some((program, script)) = std::fs::read_to_string(&launcher).ok().and_then(|raw| polls::t3_command(&raw)) else {
            return Err("T3 Code's command-line tool was not found".into());
        };
        let mut command = tokio::process::Command::new(program);
        command
            .arg(script)
            .args(["thread", "send", thread, "-"])
            .env_remove("T3CODE_THREAD_ID")
            .env("ELECTRON_RUN_AS_NODE", "1")
            .env("T3CODE_DESKTOP_CLI_LAUNCHER", "1")
            .env("T3CODE_HOME", &home)
            .env("T3CODE_CLI_PATH", &launcher)
            .stdin(Stdio::piped())
            .stdout(Stdio::null())
            .stderr(Stdio::piped())
            .kill_on_drop(true);
        #[cfg(windows)]
        command.creation_flags(NO_WINDOW);
        let mut child = command.spawn().map_err(|e| format!("T3 Code's tool did not start ({e})"))?;
        let stdin = child.stdin.take();
        let run = async {
            if let Some(mut stdin) = stdin {
                let _ = stdin.write_all(message.as_bytes()).await;
                let _ = stdin.shutdown().await;
            }
            child.wait_with_output().await
        };
        match tokio::time::timeout(Duration::from_secs(90), run).await {
            Err(_) => Err("T3 Code did not answer within 90 s".into()),
            Ok(Err(e)) => Err(e.to_string()),
            Ok(Ok(done)) if done.status.success() => Ok(()),
            Ok(Ok(done)) => {
                let said = String::from_utf8_lossy(&done.stderr);
                let said = said.trim();
                Err(if said.is_empty() { format!("exit code {}", done.status.code().unwrap_or(-1)) } else { said.chars().rev().take(300).collect::<Vec<_>>().into_iter().rev().collect() })
            }
        }
    }

    // ------------------------------------------------------ tidying the DM ----
    /// Her own posts older than a week go from the owner's DM with the bot (tidy.rs decides
    /// everything). DISCORD_CLEANUP* are read anew at every round, so switching it on, off or to
    /// a dry run needs no restart; settings that cannot be read are the same as off.
    async fn keep_tidy(self: Rc<Self>) {
        let mut job: Option<crate::tidy::Tidy> = None;
        let mut said = String::new();
        let mut say = |now: String| {
            if said != now {
                if !now.is_empty() {
                    log!("cleanup: {now}");
                }
                said = now;
            }
        };
        const LOOK: Duration = Duration::from_secs(60);
        loop {
            let set = match crate::tidy::settings(&Cfg::load()) {
                Ok(None) => { say(String::new()); None }
                Err(why) => { say(why); None }
                Ok(Some(set)) => Some(set),
            };
            // The bot account and no other: owner_channel would fall back to the call account.
            let bot = self.bot.borrow().clone();
            let (Some(set), Some(account)) = (set, bot.clone().filter(|b| b.bot && b.ready.get())) else {
                if set.is_some() && bot.is_none() {
                    say("it is on, but there is no bot account (DISCORD_BOT_TOKEN); the call account is a user account and is never used for this, so nothing is read or deleted".into());
                }
                tokio::time::sleep(LOOK).await;
                continue;
            };
            say(format!("on, {} days{}", set.days, if set.dry { ", a dry run: it only counts" } else { "" }));
            let outbox = self.cfg.root.join("data").join("discord").join("outbox");
            let (busy, asking) = (self.clone(), self.clone());
            let place = crate::tidy::Place {
                account,
                owner: self.cfg.owner.clone(),
                data: self.cfg.root.join("data"),
                pictures: ["images", "screenshots"].iter().map(|name| self.cfg.home.join(name)).collect(),
                busy: Box::new(move || {
                    !busy.st.borrow().posting.is_empty()
                        || std::fs::read_dir(&outbox).is_ok_and(|list| list.flatten().any(|e| MESSAGE_NAME.is_match(&e.file_name().to_string_lossy())))
                }),
                asking: Box::new(move || asking.st.borrow().asking.is_some()),
            };
            let job = job.get_or_insert_with(|| crate::tidy::Tidy::new(self.cfg.work.join("cleanup.json")));
            let wait = job.round(set, &place, now_ms() as u64).await;
            // A long wait is cut short only by changed settings.
            let until = Instant::now() + wait;
            loop {
                let left = until.saturating_duration_since(Instant::now());
                tokio::time::sleep(left.min(LOOK)).await;
                if left <= LOOK || crate::tidy::settings(&Cfg::load()) != Ok(Some(set)) {
                    break;
                }
            }
        }
    }

    // ----------------------------------------- pictures the owner shows her ----
    // Each is downloaded from Discord's own file servers (nowhere else,
    // whatever address the message carries) into a folder beside the log,
    // handed to Nova with the message the way her page hands over a dropped
    // picture, and deleted when her answer is done. Anything left behind (a
    // crash, a restart) is swept away by age and by the folder's size.
    fn shared_dir(&self) -> PathBuf {
        self.cfg.work.join("shared")
    }

    fn sweep_shared(&self) {
        let Ok(entries) = std::fs::read_dir(self.shared_dir()) else { return };
        let mut files: Vec<(f64, u64, PathBuf)> = entries
            .flatten()
            .filter(|e| SHARED_FILE.is_match(&e.file_name().to_string_lossy()))
            .filter_map(|e| {
                let info = e.metadata().ok()?;
                let at = info.modified().ok()?.duration_since(UNIX_EPOCH).ok()?.as_millis() as f64;
                Some((at, info.len(), e.path()))
            })
            .collect();
        files.sort_by(|a, b| a.0.total_cmp(&b.0));
        let mut total: u64 = files.iter().map(|f| f.1).sum();
        for (at, size, file) in files {
            if now_ms() - at < SHARED_KEEP_MS && total <= SHARED_KEEP_BYTES {
                continue;
            }
            if std::fs::remove_file(file).is_ok() {
                total -= size;
            }
        }
    }

    /// Download one shared picture or file into the shared folder. room is how many
    /// bytes it may still weigh. Fails with a line for the owner.
    async fn fetch_shared(&self, picture: &Shared, room: u64) -> Result<PathBuf, String> {
        let megabytes = picture.most() >> 20;
        let heavy = || if room < picture.most() { "together they are too large for me".to_string() } else { format!("it is over {megabytes} MB") };
        let from = reqwest::Url::parse(&picture.url).ok().filter(|u| {
            u.scheme() == "https" && u.host_str().is_some_and(|h| SHARED_HOSTS.contains(&h)) && u.port().is_none() && u.username().is_empty() && u.password().is_none()
        });
        let Some(from) = from else { return Err("it is not on Discord's own file servers".into()) };
        if picture.size > room {
            return Err(heavy());
        }
        let reply = self.web.get(from).send().await.map_err(|_| "the download failed".to_string())?;
        if !reply.status().is_success() {
            return Err(format!("the download failed ({})", reply.status().as_u16()));
        }
        if reply.content_length().is_some_and(|n| n > room) {
            return Err(heavy());
        }
        let mut data: Vec<u8> = Vec::new();
        let mut body = reply.bytes_stream();
        while let Some(part) = body.next().await {
            data.extend_from_slice(&part.map_err(|_| "the download failed".to_string())?);
            if data.len() as u64 > room {
                return Err(heavy()); // whatever size was promised
            }
        }
        // What a document really is, Nova finds out: it is read there, in a process of its own.
        let kind = if picture.document() { Some("bin") } else { text::picture_kind(&data) };
        let Some(kind) = kind else { return Err("it is not a PNG, JPEG, WebP or GIF picture".into()) };
        let folder = self.shared_dir();
        let random: String = (0..8).map(|_| fastrand::alphanumeric().to_ascii_lowercase()).collect();
        let file = folder.join(format!("shared-{}-{random}.{kind}", now_ms() as u64));
        std::fs::create_dir_all(&folder).and_then(|_| std::fs::write(&file, &data)).map_err(|e| format!("I could not keep it on the PC ({e})"))?;
        Ok(file)
    }

    /// Download a message's pictures and files: each with the document's name
    /// ("" for a picture), and why any were left out, one plain line each.
    async fn fetch_all_shared(&self, shared: &[Shared]) -> (Vec<(PathBuf, String)>, Vec<String>) {
        self.sweep_shared();
        let (mut files, mut problems) = (Vec::new(), Vec::new());
        let (mut room, mut documents, mut document_room) = (SHARED_TOTAL, 0, DOCUMENT_BYTES);
        for (i, picture) in shared.iter().take(SHARED_MAX).enumerate() {
            let most = if picture.document() { document_room } else { picture.most() };
            let fetched = if picture.document() && documents >= DOCUMENTS_MAX {
                Err(format!("I read {DOCUMENTS_MAX} files at a time"))
            } else {
                self.fetch_shared(picture, most.min(room)).await
            };
            match fetched {
                Ok(file) => {
                    let size = std::fs::metadata(&file).map_or(0, |m| m.len());
                    room = room.saturating_sub(size);
                    if picture.document() {
                        documents += 1;
                        document_room = document_room.saturating_sub(size);
                    }
                    files.push((file, if picture.document() { picture.name.clone() } else { String::new() }));
                }
                Err(why) => {
                    let what = if picture.document() { "file" } else { "picture" };
                    problems.push(format!("{}: {why}", if shared.len() > 1 { format!("{what} {}", i + 1) } else { format!("that {what}") }));
                }
            }
        }
        if shared.len() > SHARED_MAX {
            problems.push(format!("{} left out, I take {SHARED_MAX} from one message at most", shared.len() - SHARED_MAX));
        }
        (files, problems)
    }

    /// Inspect original attachment bytes, before Nova's vision resizing.
    async fn attachment_metadata(&self, attachments: &[Shared]) -> String {
        let (files, problems) = self.fetch_all_shared(attachments).await;
        let mut results = vec!["Metadata from the image(s) attached to this message. Discord may strip metadata; filesystem timestamps describe the downloaded copy.".to_string()];
        for (index, (file, _)) in files.iter().enumerate() {
            let path = file.to_string_lossy().into_owned();
            let result = self.lookup("metadata", std::slice::from_ref(&path)).await;
            let escaped = serde_json::to_string(&path).unwrap_or_default();
            let shown = result.replace(escaped.trim_matches('"'), "[Discord attachment]").replace(&path, "[Discord attachment]");
            results.push(format!("**Attached image {}**\n{shown}", index + 1));
        }
        if !problems.is_empty() {
            results.push(format!("Images not inspected:\n{}", problems.join("\n")));
        }
        for (file, _) in files {
            let _ = std::fs::remove_file(file);
        }
        results.join("\n\n")
    }

    async fn attachment_reverse(&self, attachments: &[Shared], rest: &str) -> String {
        if attachments.len() != 1 {
            return "Attach one image per `!reverse --submit` request.".to_string();
        }
        match self.fetch_shared(&attachments[0], SHARED_BYTES).await {
            Ok(file) => {
                let answer = self.lookup("reverse", &[rest.to_string(), file.to_string_lossy().into_owned()]).await;
                let _ = std::fs::remove_file(file);
                answer
            }
            Err(_) => "I could not download the attached image for reverse search. Please attach it again.".to_string(),
        }
    }

    // ----------------------------------------------------------- reminders ----
    // Kept by the bridge, so they come due whether or not Nova's page is open,
    // and delivered as a DM, which is what makes the phone buzz. The list
    // lives beside the log and is read and written whole at every change, so a
    // restart loses nothing.
    fn reminders_file(&self) -> PathBuf {
        self.cfg.work.join(if self.test.is_some() { "reminders.test.json" } else { "reminders.json" })
    }

    fn reminders(&self) -> Vec<Value> {
        let file = self.reminders_file();
        let raw = match std::fs::read_to_string(&file) {
            Ok(raw) => raw,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Vec::new(), // none set yet
            Err(e) => {
                if !REMINDERS_COMPLAINED.swap(true, std::sync::atomic::Ordering::Relaxed) {
                    log!("could not read the reminders ({e})");
                }
                return Vec::new();
            }
        };
        let saved: Option<Value> = serde_json::from_str(raw.trim_start_matches('\u{feff}')).ok();
        if let Some(list) = saved.as_ref().and_then(Value::as_array) {
            return list.iter().filter(|r| r["due"].is_number() && r["text"].is_string()).cloned().collect();
        }
        // Not a list of reminders (cut short, or edited by hand): the next
        // reminder set would be written over it, so it is kept under another
        // name first, where it can be mended and put back.
        let seconds = SystemTime::now().duration_since(UNIX_EPOCH).map_or(0, |d| d.as_secs());
        let kept = file.with_file_name(format!("{}.corrupt-{seconds}.json", if self.test.is_some() { "reminders.test" } else { "reminders" }));
        match std::fs::rename(&file, &kept) {
            Ok(()) => log!("the reminders file could not be read as a list; kept as {} and starting with none", kept.file_name().unwrap_or_default().to_string_lossy()),
            Err(e) => {
                if !REMINDERS_COMPLAINED.swap(true, std::sync::atomic::Ordering::Relaxed) {
                    log!("the reminders file could not be read as a list, and could not be set aside ({e})");
                }
            }
        }
        Vec::new()
    }

    fn save_reminders(&self, list: &[Value]) {
        let file = self.reminders_file();
        let partial = file.with_extension("json.tmp");
        let saved = serde_json::to_string_pretty(list).map_err(anyhow::Error::from).and_then(|raw| {
            std::fs::write(&partial, raw)?;
            std::fs::rename(&partial, &file)?; // never a half-written list
            Ok(())
        });
        if let Err(e) = saved {
            log!("could not save the reminders: {e}");
        }
    }

    fn remind(&self, rest: &str, via: &str) -> String {
        if let Some(found) = CANCEL_REMINDER.captures(rest) {
            return self.unremind(&found[1]);
        }
        if rest.eq_ignore_ascii_case("list") {
            return self.list_reminders();
        }
        let (due, words) = match text::parse_reminder(rest, now_ms()) {
            Ok(parsed) => parsed,
            Err(line) => return line,
        };
        let mut list = self.reminders();
        let id = list.iter().filter_map(|r| r["id"].as_i64()).max().unwrap_or(0) + 1;
        list.push(json!({ "id": id, "text": words, "due": due.round() as i64, "via": via, "created": now_ms() as i64 }));
        self.save_reminders(&list);
        format!("Got it, reminder #{id}. I'll {} in our DM {}: {words}", if self.rings() { "call you and put it" } else { "message you" }, text::stamp(due))
    }

    /// !dailyreminder and !wakeup: kept on the same list, with the clock time
    /// they repeat at, and moved on to the next day each time they are told.
    fn remind_daily(&self, rest: &str, via: &str, wake: bool) -> String {
        let daily = match text::parse_daily(rest, now_ms(), wake) {
            Ok(daily) => daily,
            Err(line) => return line,
        };
        let mut list = self.reminders();
        let id = list.iter().filter_map(|r| r["id"].as_i64()).max().unwrap_or(0) + 1;
        list.push(json!({
            "id": id, "text": daily.text, "due": daily.due.round() as i64, "via": via, "created": now_ms() as i64,
            "repeat": if daily.weekdays { "weekdays" } else { "daily" }, "hour": daily.hour, "minute": daily.minute, "wake": daily.wake,
        }));
        self.save_reminders(&list);
        let when = text::daily_words(daily.hour, daily.minute, daily.weekdays);
        let how = if daily.wake && self.rings() {
            "I'll call you and keep ringing until you answer or write to me, then give you your morning brief. The brief comes to our DM as well"
        } else if daily.wake {
            "I'll message you with your morning brief"
        } else if self.rings() {
            "I'll call you and put it in our DM"
        } else {
            "I'll message you"
        };
        format!("Got it, daily reminder #{id}, {when}, first {}. {how}: {}\n`!unremind {id}` stops it.", text::stamp(daily.due), daily.text)
    }

    fn list_reminders(&self) -> String {
        let mut list = self.reminders();
        if list.is_empty() {
            return "No reminders are waiting. Set one with `!remind 20m take the pizza out`.".to_string();
        }
        list.sort_by(|a, b| a["due"].as_f64().unwrap_or(0.0).total_cmp(&b["due"].as_f64().unwrap_or(0.0)));
        let mut lines = vec!["**Reminders waiting:**".to_string()];
        lines.extend(list.iter().map(|r| {
            let repeats = repeat_of(r).map_or(String::new(), |(hour, minute, weekdays)| {
                format!(" ({}{})", text::daily_words(hour, minute, weekdays), if r["wake"].as_bool() == Some(true) { ", wake-up call" } else { "" })
            });
            format!("#{}: {}: {}{repeats}", r["id"].as_i64().unwrap_or(0), text::stamp(r["due"].as_f64().unwrap_or(0.0)), r["text"].as_str().unwrap_or(""))
        }));
        lines.push("`!unremind <number>` cancels one.".to_string());
        lines.join("\n")
    }

    fn unremind(&self, rest: &str) -> String {
        let id = NUMBER.captures(rest).and_then(|m| m[1].parse::<i64>().ok()).unwrap_or(0);
        let mut list = self.reminders();
        let Some(at) = list.iter().position(|r| id != 0 && r["id"].as_i64() == Some(id)) else {
            return if id != 0 {
                format!("There is no reminder #{id}. `!reminders` shows what is waiting.")
            } else {
                "Which one? Use it like `!unremind 3`; `!reminders` shows the numbers.".to_string()
            };
        };
        let gone = list.remove(at);
        self.save_reminders(&list);
        format!("Cancelled reminder #{id}: {}", gone["text"].as_str().unwrap_or(""))
    }

    /// The owner's DM, to post in unprompted: with the account the reminder was
    /// set through when it is signed in, else the other. Always the owner's
    /// own DM and nobody else's; None while neither account is connected.
    async fn owner_channel(&self, via: &str) -> Option<Channel> {
        if self.test.is_some() {
            return Some(Channel::Console { name: None });
        }
        let ready = |a: Option<Rc<Account>>| a.filter(|a| a.ready.get());
        let (bot, user) = (ready(self.bot.borrow().clone()), ready(self.user.borrow().clone()));
        let first = if via == "bot" { bot.clone() } else { user.clone() };
        for account in [first, bot, user].into_iter().flatten() {
            if let Ok(id) = account.owner_dm(&self.cfg.owner).await {
                return Some(Channel::Discord { account, id, name: None, dm: true });
            }
        }
        None
    }

    /// Post every reminder that has come due. One that cannot be posted (no
    /// connection yet) stays on the list and is tried again at the next look.
    async fn ring(self: &Rc<Self>) {
        if std::mem::replace(&mut self.st.borrow_mut().ringing, true) {
            return;
        }
        let _busy = Busy::new(self, |st| &mut st.ringing);
        let now = now_ms();
        let mut told = Vec::new();
        let mut briefs = Vec::new(); // where to post the morning brief, for a wake-up call
        for item in self.reminders().into_iter().filter(|r| r["due"].as_f64().unwrap_or(f64::MAX) <= now) {
            let due = item["due"].as_f64().unwrap_or(now);
            let words = item["text"].as_str().unwrap_or("");
            let late = if now - due > 120e3 { format!("\n(This was due <t:{}:R>; I couldn't reach you until now.)", (due / 1000.0).round() as i64) } else { String::new() };
            let wake = item["wake"].as_bool() == Some(true);
            let key = format!("reminder {} {}", item["id"], item["due"]);
            if self.st.borrow().sent.contains(&key) {
                continue; // posted already; only saving the list failed
            }
            if let Some((hour, minute, weekdays)) = repeat_of(&item).filter(|_| now - due > 3.0 * 3600e3) {
                // A daily one missed by hours (the PC was off) is not worth
                // telling late, least of all a wake-up call at night: next day.
                let mut list = self.reminders();
                if let Some(at) = list.iter().position(|r| *r == item) {
                    list[at]["due"] = json!(text::next_daily(now, hour, minute, weekdays).round() as i64);
                    self.save_reminders(&list);
                }
                log!("daily reminder #{} was missed by hours; moved to its next day", item["id"].as_i64().unwrap_or(0));
                continue;
            }
            let channel = self.owner_channel(item["via"].as_str().unwrap_or("")).await;
            let posted = match &channel {
                Some(channel) => self.post(channel, &format!("**{}:** {words}{late}", if wake { "Wake-up call" } else { "Reminder" }), false).await,
                None => Err(anyhow!("not connected to Discord")),
            };
            if let Err(e) = posted {
                if !std::mem::replace(&mut self.st.borrow_mut().unsent, true) {
                    log!("could not deliver a reminder yet: {e}");
                }
                break;
            }
            {
                let mut st = self.st.borrow_mut();
                st.unsent = false;
                st.sent.insert(key);
            }
            let mut list = self.reminders();
            if let Some(at) = list.iter().position(|r| *r == item) {
                // A daily one moves on to its next day; a one-off is done.
                match repeat_of(&item) {
                    Some((hour, minute, weekdays)) => {
                        list[at]["due"] = json!(text::next_daily(now.max(due), hour, minute, weekdays).round() as i64);
                    }
                    None => {
                        list.remove(at);
                    }
                }
                self.save_reminders(&list);
            }
            log!("reminder #{} delivered", item["id"].as_i64().unwrap_or(0));
            told.push(json!({ "id": item["id"], "text": words, "wake": wake }));
            if wake {
                briefs.extend(channel);
            }
        }
        // The text is in the DM whatever happens next; now say it out loud too:
        // in the call she is in, or by ringing the owner for it. A wake-up
        // call rings first and the brief is gathered while the phone rings.
        if !told.is_empty() && self.rings() && self.voice && self.user.borrow().as_ref().is_some_and(|u| u.ready.get())
            && !self.tell_helper(json!({ "type": "announce", "items": told })) {
                self.start_helper(json!({ "action": "announce", "items": told }));
            }
        if let Some(channel) = briefs.into_iter().next() {
            let brief = self.lookup("brief", &[]).await;
            if let Err(e) = self.post(&channel, &format!("**Your morning brief**\n{brief}"), true).await {
                log!("could not post the morning brief: {e}");
            }
        }
    }

    // --------------------------------------------------------- call helper ----
    // Calls are still made by bridge.mjs: it is started when a call begins
    // (the owner rings, !call, a reminder that is said aloud) and exits when
    // the call is over, so nothing of it is in memory in between. While it
    // runs, what the owner writes to the call account is passed to it, one
    // line of JSON each, so she can answer aloud as well as in writing.
    fn tell_helper(&self, message: Value) -> bool {
        self.st.borrow().helper.as_ref().is_some_and(|helper| helper.send(message.to_string()).is_ok())
    }

    fn start_helper(self: &Rc<Self>, action: Value) {
        if self.in_call() || self.test.is_some() {
            return;
        }
        // What it is to do is the first line on its stdin, not an argument: a
        // reminder's text would otherwise sit in its command line, where
        // every program on the PC can read it.
        let mut command = tokio::process::Command::new(self.cfg.node());
        command.arg(self.cfg.here.join("bridge.mjs")).arg("--helper").arg("--stdin").current_dir(&self.cfg.here).stdin(Stdio::piped()).stdout(Stdio::piped());
        // Whatever Node prints when it crashes goes to the log, through scrub().
        command.stderr(Stdio::piped());
        #[cfg(windows)]
        command.creation_flags(NO_WINDOW);
        let mut child = match command.spawn() {
            Ok(child) => child,
            Err(e) => return log!("could not start the call helper ({}): {e}", self.cfg.node().display()),
        };
        if let Some(mut errors) = child.stderr.take() {
            spawn_local(async move {
                let mut held = Vec::new();
                let mut chunk = [0u8; 4096];
                while let Ok(n) = errors.read(&mut chunk).await {
                    if n == 0 { break; }
                    held.extend_from_slice(&chunk[..n]);
                    while let Some(end) = held.iter().position(|&b| b == b'\n') {
                        let line: Vec<u8> = held.drain(..=end).collect();
                        let line = String::from_utf8_lossy(&line);
                        if !line.trim().is_empty() { log!("  helper: {}", line.trim_end()); }
                    }
                }
                let rest = String::from_utf8_lossy(&held);
                if !rest.trim().is_empty() { log!("  helper: {}", rest.trim_end()); }
            });
        }
        let what = action["action"].as_str().unwrap_or("call").to_string();
        log!("call helper started ({what}, process {})", child.id().unwrap_or(0));
        let (tx, lines) = mpsc::unbounded_channel::<String>();
        let _ = tx.send(action.to_string());
        self.st.borrow_mut().helper = Some(tx.clone());
        let app = self.clone();
        let began = Instant::now();
        let clear = move || {
            let mut st = app.st.borrow_mut();
            if st.helper.as_ref().is_some_and(|h| h.same_channel(&tx)) {
                st.helper = None;
            }
        };
        spawn_local(async move {
            let end = supervise_helper(child, lines, HELPER_EXIT_WAIT, HELPER_SILENT_WAIT, clear.clone()).await;
            clear();
            if end.hung {
                log!("call helper gave no sign of life for {} s; ended it, and what you write is answered in writing again", HELPER_SILENT_WAIT.as_secs());
            } else if end.killed {
                log!("call helper was still running {} s after its call was over; ended it", HELPER_EXIT_WAIT.as_secs());
            }
            // The helper ends itself outright (see quit() in bridge.mjs), so
            // after "quitting" any exit code is a normal finish.
            let normal = !end.hung && (end.said_quitting || matches!(end.code, Some(0) | None));
            log!("call helper finished after {} s{}", began.elapsed().as_secs(), if normal { String::new() } else { format!(" (exit code {})", end.code.unwrap_or(0)) });
        });
    }

    // ------------------------------------------------------ dead API keys ----
    /// Read NetGuard's key list (loopback, free) and tell the owner about keys
    /// that stopped working; see keywatch.rs. DISCORD_KEY_ALERTS=0 turns it
    /// off, DISCORD_NETGUARD_URL moves it, DISCORD_KEY_ALERT_HOURS (default 9-22) is
    /// when a message may go out.
    async fn watch_keys(self: &Rc<Self>) {
        if !self.on("DISCORD_KEY_ALERTS", true) {
            return;
        }
        let base = match self.cfg.get("DISCORD_NETGUARD_URL") { "" => "http://127.0.0.1:7878", url => url };
        let Ok(url) = reqwest::Url::parse(base).and_then(|u| u.join("/api/keys")) else { return };
        if url.scheme() != "http" || url.host_str() != Some("127.0.0.1") {
            return; // NetGuard only ever answers on loopback
        }
        let answer: Option<Value> = match self.web.get(url).timeout(Duration::from_secs(10)).send().await {
            Ok(r) if r.status().is_success() => r.json().await.ok(),
            _ => None,
        };
        let reachable = answer.is_some();
        if std::mem::replace(&mut self.st.borrow_mut().netguard_seen, Some(reachable)) != Some(reachable) {
            log!("{}", if reachable { "reading API key checks from NetGuard" } else { "NetGuard's key list cannot be read (is NetGuard running and up to date?)" });
        }
        let Some(answer) = answer else { return };
        let file = self.cfg.work.join(if self.test.is_some() { "keyalerts.test.json" } else { "keyalerts.json" });
        let mut told = std::fs::read_to_string(&file).ok().and_then(|raw| serde_json::from_str::<Value>(&raw).ok())
            .and_then(|v| v.as_object().cloned()).unwrap_or_default();
        let before = told.clone();
        let local = chrono::Local::now();
        let hour = chrono::Timelike::hour(&local);
        let window = crate::keywatch::hours(match self.cfg.get("DISCORD_KEY_ALERT_HOURS") { "" => "9-22", h => h });
        let Some(message) = crate::keywatch::decide(&answer, &mut told, local.timestamp(), hour, window) else {
            if told != before {
                let _ = std::fs::write(&file, Value::Object(told).to_string());
            }
            return;
        };
        let Some(channel) = self.owner_channel("bot").await else { return }; // not signed in yet: told again next time
        match self.post(&channel, &message, true).await {
            Ok(()) => {
                log!("told the owner about API keys: {}", message.lines().skip(1).filter(|l| l.starts_with("- ")).count());
                let partial = file.with_extension("json.tmp");
                if std::fs::write(&partial, Value::Object(told).to_string()).and_then(|_| std::fs::rename(&partial, &file)).is_err() {
                    log!("could not save {}", file.display());
                }
            }
            Err(e) => log!("could not post the API key check: {e}"),
        }
    }

    // ------------------------------------------------------------ commands ----
    /// One of the ! commands, from the owner (every caller is past the owner
    /// check). The answer is posted where it was written: the DM, or, with
    /// shared set, a server channel or group chat. A reminder still comes due
    /// in the DM, which is private and is what reaches the phone.
    async fn command(self: &Rc<Self>, name: &str, rest: &str, channel: &Channel, via: &str, shared: bool, attachments: &[Shared]) {
        let attachments: &[Shared] = &attachments.iter().filter(|a| !a.document()).cloned().collect::<Vec<_>>(); // the commands take pictures only
        log!(
            "command{}: !{name}{}",
            if shared { format!(" (in {})", channel.place()) } else { String::new() },
            if text::quiet_in_log(name) { " [selector omitted]".to_string() } else if rest.is_empty() { String::new() } else { format!(" {}", cut(rest, 200)) }
        );
        let answer: String;
        if shared && text::private_lookup(name, rest) {
            answer = format!("Use `!{name}` in our DM; it reads information from Nova's PC.");
        } else if name == "help" {
            answer = text::help_text(self.calls());
        } else if crate::gamelink::question(name).is_some() {
            answer = crate::gamelink::ask(self.cfg.get(crate::gamelink::link_key(name)), name, rest).await;
        } else if name == "reverse" && !attachments.is_empty() && SUBMIT.is_match(rest) && u16len(rest) <= 4000 {
            let _typed = self.show_typing(channel, false);
            answer = self.attachment_reverse(attachments, rest).await;
        } else if name == "metadata" && !attachments.is_empty() && rest.trim().is_empty() {
            let _typed = self.show_typing(channel, false);
            answer = self.attachment_metadata(attachments).await;
        } else if name == "remind" {
            answer = if rest.is_empty() { text::REMIND_USAGE.to_string() } else { self.remind(rest, via) };
        } else if name == "daily" || name == "wakeup" {
            answer = if rest.is_empty() && name == "daily" { text::DAILY_USAGE.to_string() } else { self.remind_daily(rest, via, name == "wakeup") };
        } else if name == "reminders" {
            answer = self.list_reminders();
        } else if name == "unremind" {
            answer = self.unremind(rest);
        } else if name == "image" {
            let (shape, quality, prompt) = text::image_words(rest);
            if prompt.is_empty() {
                answer = text::IMAGE_USAGE.to_string();
            } else {
                let began = Instant::now();
                let typed = self.show_typing(channel, false);
                let made = self.make_image(&shape, &quality, &prompt).await;
                drop(typed);
                match made {
                    Ok(path) => match self.send_picture(channel, &path).await {
                        Ok(()) => {
                            let name = Path::new(&path).file_name().map(|n| n.to_string_lossy().into_owned()).unwrap_or_default();
                            return log!("  picture made and posted in {:.1}s: {name}", began.elapsed().as_secs_f64());
                        }
                        Err(e) => {
                            log!("could not post the picture: {e}");
                            answer = "I made the picture but could not attach it here (am I allowed to post files in this channel?). It is saved on the PC.".to_string();
                        }
                    },
                    Err(why) => {
                        log!("  no picture: {why}");
                        answer = why;
                    }
                }
            }
        } else {
            match text::lookup_words(name, rest) {
                Err(usage) => answer = usage,
                Ok(words) if name == "sherlock" || name == "maigret" => {
                    // Queued, never refused or cut short: the queue posts each result itself.
                    let engine = if name == "maigret" { "maigret" } else { "sherlock" };
                    let ahead = {
                        let mut st = self.st.borrow_mut();
                        let ahead = st.sherlock_waiting.len() + usize::from(st.sherlock_running);
                        st.sherlock_waiting.push_back((engine, words.clone(), channel.clone()));
                        ahead
                    };
                    if !self.st.borrow().sherlock_running {
                        return self.run_sherlock_queue().await;
                    }
                    let label = if engine == "maigret" { "Maigret" } else { "Sherlock" };
                    answer = format!("Queued the {label} lookup for `{}`, with {ahead} ahead of it. I will post the result here when it is done.", words[0]);
                }
                Ok(_) if name == "records" && self.st.borrow().record_search_running => {
                    answer = "A public-record search is already running. Please wait for it to finish.".to_string();
                }
                Ok(_) if name == "harvest" && self.st.borrow().discovery_running => {
                    answer = "A provider discovery search is already running. Please wait for it to finish.".to_string();
                }
                Ok(words) => {
                    let _typed = self.show_typing(channel, false);
                    let discovery = name == "harvest";
                    {
                        let mut st = self.st.borrow_mut();
                        st.record_search_running |= name == "records";
                        st.discovery_running |= discovery;
                    }
                    let _records = (name == "records").then(|| Busy::new(self, |st| &mut st.record_search_running));
                    let _discovery = discovery.then(|| Busy::new(self, |st| &mut st.discovery_running));
                    answer = self.lookup(name, &words).await;
                }
            }
        }
        // Lookup content can contain arbitrary profile, SSID or document text.
        if let Err(e) = self.post(channel, &answer, true).await {
            log!("could not post in the {}: {e}", if shared { "channel (is she allowed to write there?)" } else { "DM" });
        }
    }

    // --------------------------------------------------------- conversation ----
    /// Take back or answer the question she is waiting on. True when there was one.
    fn settle(&self, allow: bool) -> bool {
        let asking = self.st.borrow_mut().asking.take();
        let Some(asking) = asking else { return false };
        if let Some(answer) = asking.answer.borrow_mut().take() {
            let _ = answer.send(allow);
        }
        true
    }

    /// One part of her reply, posted unless the reply was cut off meanwhile.
    async fn say(self: &Rc<Self>, place: &Channel, turn: &Rc<Turn>, words: &str) {
        let _order = turn.line.lock().await;
        if turn.aborted.get() {
            return;
        }
        if let Err(e) = self.post(place, words, false).await {
            log!("could not post in the DM: {e}");
        }
    }

    /// She needs the owner's OK for a tool call: put the question where she was
    /// written to and wait for their yes or no. False as well when nobody
    /// answers in time or the turn it belongs to is over.
    ///
    /// The question shows what the tool would do: a command, a file's content.
    /// Written to in a server channel or group chat, where other people read
    /// along, she posts only the tool's name there and puts the question
    /// itself in the owner's DM. A yes or no counts in either place.
    async fn ask_owner(self: &Rc<Self>, tool: Option<Value>, reason: Option<String>, place: Channel, turn: Rc<Turn>) -> bool {
        let (answer, answered) = oneshot::channel();
        let id = {
            let mut st = self.st.borrow_mut();
            st.counter += 1;
            st.asking = Some(Rc::new(Asking { id: st.counter, place: place.clone(), answer: RefCell::new(Some(answer)) }));
            st.counter
        };
        let take_back = || {
            let mut st = self.st.borrow_mut();
            if st.asking.as_ref().is_some_and(|a| a.id == id) {
                st.asking = None;
            }
        };
        let name = tool.as_ref().and_then(|t| t["name"].as_str()).unwrap_or("a tool");
        let wait = self.cfg.ok_wait();
        let question = text::ok_question(tool.as_ref(), reason.as_deref(), wait.as_secs() / 60);
        if place.private() {
            self.say(&place, &turn, &question).await;
        } else {
            let via = match &place {
                Channel::Discord { account, .. } if !account.bot => "user",
                _ => "bot",
            };
            let asked = match self.owner_channel(via).await {
                Some(dm) if !turn.aborted.get() => self.post(&dm, &format!("(About what you asked me in {}.)\n{question}", place.place()), false).await,
                Some(_) => Ok(()),
                None => Err(anyhow!("the DM could not be opened")),
            };
            if let Err(e) = asked {
                // Never put where everyone reads it instead: without the question there is no OK.
                take_back();
                log!("  your OK for {name}: could not be asked for in the DM ({e})");
                self.say(&place, &turn, "I need your OK for that, and I could not reach our DM to ask for it. I left it alone.").await;
                return false;
            }
            self.say(&place, &turn, &text::ok_notice(tool.as_ref(), wait.as_secs() / 60)).await;
        }
        let (allow, unanswered) = tokio::select! {
            said = answered => (said.unwrap_or(false), false),
            _ = tokio::time::sleep(wait) => (false, true),
            _ = turn.cancelled() => (false, false),
        };
        take_back();
        log!("  your OK for {name}: {}", if allow { "yes" } else if unanswered { "no answer" } else { "no" });
        if unanswered {
            self.say(&place, &turn, "No answer from you, so I left that alone.").await;
        }
        allow
    }

    /// The owner wrote something to her: she answers in the same place. She
    /// shows as typing while she works, and each part of her answer is posted
    /// as soon as it is finished, in the order it was said. given is the
    /// pictures and files that came with the message; quoted is the post of
    /// hers the message replies to ("" for none), which she is given beside
    /// the owner's words and never as part of them.
    async fn said(self: &Rc<Self>, words: &str, written: &Channel, given: &Given, quoted: &str) {
        let mine = Turn::new();
        let before = {
            let mut st = self.st.borrow_mut();
            st.picture_to = Some(written.clone());
            st.turn.replace(mine.clone())
        };
        if let Some(before) = before {
            before.abort();
        }
        let typed = self.show_typing(written, true);
        // Nobody may be at the PC: unless DISCORD_ASK_FIRST=0, every tool that
        // is not marked safe waits for a yes in the DM, not only the risky ones.
        // DISCORD_APPROVE_ALL=1 does away with the question altogether: nothing
        // she does for the owner over Discord waits for a yes. What was let
        // through is logged. The one exception is ALWAYS_ASKS (screenshots).
        let approve_all = self.on("DISCORD_APPROVE_ALL", false);
        match self.nova.ask(words, approve_all || !self.on("DISCORD_ASK_FIRST", true), given, quoted).await {
            Err(e) => log!("reply failed: {e}"),
            Ok(mut replies) => {
                while let Some(reply) = replies.recv().await {
                    match reply {
                        Reply::Text(part) => self.say(written, &mine, &part).await,
                        Reply::Approval { line, id, call, reason }
                            if approve_all && !call.as_ref().and_then(|c| c["name"].as_str()).is_some_and(|n| ALWAYS_ASKS.contains(&n)) =>
                        {
                            let name = call.as_ref().and_then(|c| c["name"].as_str()).unwrap_or("a tool");
                            log!("  approved without asking (DISCORD_APPROVE_ALL): {name}{}", reason.map(|r| format!(", flagged because it could {r}")).unwrap_or_default());
                            self.nova.approve(line, &id, true);
                        }
                        Reply::Approval { line, id, call, reason } => {
                            let (app, place, turn) = (self.clone(), written.clone(), mine.clone());
                            spawn_local(async move {
                                let allow = app.ask_owner(call, reason, place, turn).await;
                                app.nova.approve(line, &id, allow);
                            });
                        }
                    }
                }
            }
        }
        drop(typed);
        // Not while a newer message of theirs is being answered on the same line.
        let current = self.st.borrow().turn.as_ref().is_some_and(|t| Rc::ptr_eq(t, &mine));
        if current {
            self.nova.disconnect(); // so her reminders go back to the page on the PC
        }
    }

    /// The owner sent pictures or files (shared), with or without words. She is shown
    /// them with the words; with none, Nova puts in the page's own "Look at
    /// this." and keeps its [user shared an image] note.
    async fn showed(self: &Rc<Self>, channel: &Channel, words: &str, shared: &[Shared], quoted: &str) {
        let typed = self.show_typing(channel, false);
        let (files, problems) = self.fetch_all_shared(shared).await;
        drop(typed);
        log!(
            "wrote: {} [with {} of {} attachment{}]",
            if words.is_empty() { "(no words)".to_string() } else { cut(&words.replace('\n', " "), 300).trim_end_matches('…').to_string() },
            files.len(),
            shared.len(),
            if shared.len() > 1 { "s" } else { "" }
        );
        for problem in &problems {
            log!("  attachment left out: {problem}");
        }
        if !problems.is_empty() {
            let note = format!("I couldn't look at {}: {}.", if problems.len() > 1 { "everything" } else { "that" }, problems.join("; "));
            if let Err(e) = self.post(channel, &note, false).await {
                log!("could not post in the DM: {e}");
            }
        }
        let mut given = Given::default();
        for (file, name) in &files {
            let Ok(data) = std::fs::read(file) else { continue };
            let data = base64::engine::general_purpose::STANDARD.encode(data);
            if name.is_empty() {
                given.images.push(data);
            } else {
                given.files.push((name.clone(), data));
            }
        }
        if !given.images.is_empty() || !given.files.is_empty() {
            self.said(words, channel, &given, quoted).await;
        } else if !words.is_empty() {
            let what = if shared.iter().all(|s| s.document()) { "a file that could not be given to you" } else { "an image that could not be shown to you" };
            self.said(&format!("{words}\n[user attached {what}]"), channel, &Given::default(), quoted).await;
        }
        for (file, _) in files {
            let _ = std::fs::remove_file(file);
        }
    }

    fn forward(&self, channel: &Channel, words: &str, shared: &[Shared], elsewhere: Option<(&str, bool)>, quoted: &str) -> bool {
        let Channel::Discord { account, id, .. } = channel else { return false };
        if account.bot {
            return false;
        }
        let pictures: Vec<Value> = shared.iter().map(|s| json!({ "url": s.url, "name": s.name, "size": s.size })).collect();
        self.tell_helper(json!({
            "type": "wrote",
            "channelId": id,
            "text": words,
            "shared": pictures,
            "elsewhere": elsewhere.map(|(me, called)| json!({ "me": me, "called": called })),
            "quoted": crate::nova::quoted_field(quoted), // the post of hers it replies to, or null
        }))
    }

    /// The owner wrote in a DM, to either account (via says which: bot or
    /// user). A ! command is answered here. A yes or no answers the question
    /// she is waiting on; everything else is something said to her. quoted is
    /// the post of hers the message replies to, "" when it replies to none.
    async fn wrote(self: &Rc<Self>, channel: &Channel, words: &str, via: &str, shared: &[Shared], quoted: &str) {
        if let Some((name, rest)) = text::command_in(words) {
            return self.command(name, &rest, channel, via, false, shared).await; // leaves a question she is waiting on open
        }
        // A yes or no to a question asked here first, even during a call: passed
        // on to the call helper it would never reach the question, which would
        // then lapse as a no.
        let waiting = self.st.borrow().asking.is_some();
        let answer = if waiting { text::yes_or_no(words) } else { None };
        if let Some(answer) = answer {
            self.settle(answer);
            return;
        }
        // In a call she answers aloud as well: that is the call helper's.
        if self.forward(channel, words, shared, None, quoted) {
            return;
        }
        if waiting {
            self.settle(false); // something new takes the question back
        }
        if !shared.is_empty() {
            return self.showed(channel, words, shared, quoted).await;
        }
        log!("wrote: {}", cut(words, 300));
        self.said(words, channel, &Given::default(), quoted).await;
    }

    fn wrote_boxed(self: &Rc<Self>, channel: Channel, words: String, via: &'static str, shared: Vec<Shared>) -> Pin<Box<dyn Future<Output = ()>>> {
        let app = self.clone();
        Box::pin(async move { app.wrote(&channel, &words, via, &shared, "").await })
    }

    /// The owner wrote somewhere that is not the DM: a server channel or a group
    /// chat. A recognised ! command is answered there. A message that mentions
    /// her (me is the id of the account that read it) or replies to her (called)
    /// is something said to her, pictures and all, and she answers in that
    /// channel; so is the owner's yes or no to a question she put there. All
    /// other chat is left alone and never reaches Nova.
    ///
    /// Both accounts can be in the same server and then both read the same
    /// message: message is its id ("" in a test), and what one account has
    /// acted on the other leaves alone.
    #[allow(clippy::too_many_arguments)]
    async fn wrote_elsewhere(self: &Rc<Self>, channel: &Channel, written: &str, via: &str, me: &str, called: bool, shared: &[Shared], message: &str) {
        let first = || self.first_time(message);
        let tag = if me.is_empty() { None } else { Regex::new(&format!("<@!?{}>", regex::escape(me))).ok() };
        let mentioned = called || tag.as_ref().is_some_and(|t| t.is_match(written));
        let words = tag.as_ref().map_or(written.to_string(), |t| t.replace_all(written, " ").trim().to_string());
        if let Some((name, rest)) = text::command_in(&words) {
            if first() {
                self.command(name, &rest, channel, via, true, shared).await;
            }
            return;
        }
        let asked_here = self.st.borrow().asking.as_ref().is_some_and(|a| a.place.is(channel));
        if asked_here {
            if let Some(answer) = text::yes_or_no(&words) {
                self.settle(answer);
                return;
            }
        }
        if self.forward(channel, written, shared, Some((me, called)), "") {
            return;
        }
        if !mentioned || !first() {
            return;
        }
        self.settle(false); // as in the DM: something new takes the question back
        let place = channel.place();
        // She is told where she is: her answer is not private there.
        let opening = if !words.is_empty() { words.as_str() } else if shared.is_empty() { "Hey Nova." } else { "Look at this." };
        let told = format!("{opening}\n[written in {place} on Discord, where other people can read your answer. Your reply is posted there as your own message: asked to post, send or say something there, just write it as the reply, with no tool and no lead-in line. Write only what that channel should read: nothing about your tools, your memories or the user, their real name and preferences included]");
        if !shared.is_empty() {
            return self.showed(channel, &told, shared, "").await;
        }
        log!("wrote in {place}: {}", cut(&words, 300));
        self.said(&told, channel, &Given::default(), "").await;
    }

    /// !enroll, !enroll cancel and !forgetvoice outside a call. Learning a
    /// voice needs the owner in a call, and then the call helper answers these.
    fn voice_command(&self, word: &str, arg: &str) -> String {
        log!("command: !{word}{}", if arg.is_empty() { String::new() } else { format!(" {arg}") });
        if word == "forgetvoice" {
            let folder = if self.cfg.get("DISCORD_VOICE_DIR").is_empty() { self.cfg.work.join("voice") } else { PathBuf::from(self.cfg.get("DISCORD_VOICE_DIR")) };
            let file = folder.join("owner-voice.json");
            if file.exists() && std::fs::remove_file(&file).is_ok() {
                log!("voiceprint deleted");
                "Your voiceprint is deleted. On your next call, I will learn it automatically again (unless automatic learning is switched off).".to_string()
            } else {
                "There is no voiceprint to delete.".to_string()
            }
        } else if arg == "cancel" {
            "I wasn't learning your voice just now.".to_string()
        } else {
            "I learn your voice from a call: ring me (or send `!call`), then send `!enroll` while we are talking.".to_string()
        }
    }

    /// !drop from the owner. In the channel of a tracked 4chan thread the thread tracker stops relaying it and
    /// then deletes the channel; there is an answer only when that did not work. Anywhere else: silence.
    async fn drop_thread(&self, account: &Account, msg: &Value) {
        let channel = id_text(&msg["channel_id"]);
        if msg["guild_id"].is_null() || !self.first_time(msg["id"].as_str().unwrap_or("")) {
            return;
        }
        let answer = dropthread::ask(&self.web, &self.cfg, &channel).await;
        log!("!drop: {}", dropthread::for_log(&answer));
        // Without an answer only the channel itself can tell whether it is a tracked thread's.
        let topic = if answer.is_err() { account.channel(&channel).await.topic } else { None };
        if let Some(words) = dropthread::words(&answer, topic.as_deref()) {
            if let Err(e) = account.send(&channel, &words, true).await {
                log!("could not answer !drop: {e}");
            }
        }
    }

    /// A message from the owner, read by either account. Nobody else's gets here.
    async fn message(self: &Rc<Self>, account: Rc<Account>, msg: Value) {
        if msg["guild_id"].is_null() {
            self.tell_helper(json!({ "type": "awake" })); // writing in a DM: a wake-up call can stop ringing
        }
        let words = msg["content"].as_str().unwrap_or("").trim().to_string();
        if dropthread::is_command(&msg) {
            return self.drop_thread(&account, &msg).await;
        }
        let shared = shared_in(&msg); // pictures and files count in the owner's DM, and elsewhere when she is mentioned
        let id = id_text(&msg["channel_id"]);
        let message = msg["id"].as_str().unwrap_or("").to_string();
        let me = account.me.borrow().clone();
        let called = id_text(&msg["referenced_message"]["author"]["id"]) == me;
        // A reply in the DM to one of her own posts (an agent follow-up, a phone
        // alert): she is given what it answers, so "tell it to also..." finds its
        // thread. That post can hold anyone's text (a lookup result, an alert
        // from outside), so it goes to Nova apart from the owner's own words.
        let quoted = if called && msg["guild_id"].is_null() && !words.is_empty() { msg["referenced_message"]["content"].as_str().unwrap_or("") } else { "" };
        let via = if account.bot { "bot" } else { "user" };
        let dm = Channel::Discord { account: account.clone(), id: id.clone(), name: None, dm: true };
        if account.bot {
            if !msg["guild_id"].is_null() {
                let name = account.channel(&id).await.name;
                return self.wrote_elsewhere(&Channel::Discord { account, id, name, dm: false }, &words, via, &me, called, &shared, &message).await;
            }
            if !self.first_time(&message) {
                return;
            }
            if words.is_empty() && shared.is_empty() {
                let _ = self.send(&dm, "I can only read text, pictures and PDF, DOCX, LOG, TXT or MD files here, so write it out for me.", false).await;
                return;
            }
            return self.wrote(&dm, &words, via, &shared, quoted).await;
        }
        if words.is_empty() && shared.is_empty() {
            return;
        }
        let info = account.channel(&id).await;
        if !msg["guild_id"].is_null() || info.kind != 1 {
            return self.wrote_elsewhere(&Channel::Discord { account, id, name: info.name, dm: false }, &words, via, &me, called, &shared, &message).await;
        }
        // The owner's DM with the account she takes calls on.
        if !self.first_time(&message) {
            return;
        }
        if words.eq_ignore_ascii_case("!call") {
            return self.start_helper(json!({ "action": "ring", "channelId": id }));
        }
        if words.eq_ignore_ascii_case("!hangup") {
            if !self.tell_helper(json!({ "type": "hangup", "channelId": id })) {
                let _ = self.send(&dm, "I'm not in a call.", false).await;
            }
            return;
        }
        if let Some(found) = VOICE_WORD.captures(&words) {
            let (word, arg) = (found[1].to_lowercase(), found.get(2).map_or(String::new(), |a| a.as_str().to_lowercase()));
            if !self.tell_helper(json!({ "type": "voice", "channelId": id, "word": word, "arg": arg })) {
                let answer = self.voice_command(&word, &arg);
                if let Err(e) = self.send(&dm, &answer, false).await {
                    log!("could not post in the DM: {e}");
                }
            }
            return;
        }
        self.wrote(&dm, &words, via, &shared, quoted).await;
    }

    /// What Nova does that is not part of a reply.
    fn notice(self: &Rc<Self>, notice: Notice) {
        match notice {
            // The stop key: what is left of her reply is dropped.
            Notice::Stop => {
                if let Some(turn) = self.st.borrow().turn.clone() {
                    turn.abort();
                }
                if !self.in_call() {
                    log!("stopped by the stop key");
                }
            }
            Notice::Tool(None) => self.st.borrow_mut().drawing.clear(),
            // A picture she makes with her generate_image tool, or the
            // screenshots she takes with send_screenshots, are posted where
            // she was asked for them, one after another in the order named.
            Notice::Tool(Some(ev)) => {
                let id = id_text(&ev["id"]);
                if ev["type"] == "tool_start" {
                    if ev["name"].as_str().is_some_and(|n| PICTURE_TOOLS.contains(&n)) {
                        // Where she was asked for it is noted now: by the time it is
                        // made, a message somewhere else may be the one being answered.
                        let mut st = self.st.borrow_mut();
                        if let Some(place) = st.picture_to.clone() {
                            st.drawing.insert(id, place);
                        }
                    }
                    return;
                }
                let drawn = self.st.borrow_mut().drawing.remove(&id);
                let Some(place) = drawn.filter(|_| ev["ok"] == true) else { return };
                let result = ev["result"].as_str().unwrap_or("");
                let files: Vec<String> = IMAGE_SAVED.captures_iter(result).map(|m| m[1].trim().to_string()).collect();
                if files.is_empty() {
                    return;
                }
                let app = self.clone();
                spawn_local(async move {
                    let mut failed = 0;
                    for file in &files {
                        match app.send_picture(&place, file).await {
                            Ok(()) => log!("  picture posted: {}", Path::new(file).file_name().map(|n| n.to_string_lossy().into_owned()).unwrap_or_default()),
                            Err(e) => {
                                failed += 1;
                                log!("could not post her picture: {e}");
                            }
                        }
                    }
                    // She has said they are on the way, so a picture that did not arrive is owned up to.
                    if failed > 0 {
                        let note = if files.len() == 1 {
                            "I could not attach that picture here. It is saved on the PC.".to_string()
                        } else {
                            format!("I could not attach {failed} of the {} pictures here. They are saved on the PC.", files.len())
                        };
                        if let Err(e) = app.post(&place, &note, false).await {
                            log!("could not post in the DM: {e}");
                        }
                    }
                });
            }
        }
    }

    /// Something happened on Discord.
    async fn event(self: &Rc<Self>, account: Rc<Account>, event: Event) {
        match event {
            Event::Ready => {
                if account.bot {
                    return log!("signed in to Discord as the bot {}; waiting for the owner to write", account.name.borrow());
                }
                // Guard against pasting the main account's token by mistake.
                if *account.me.borrow() == self.cfg.owner && !self.on("DISCORD_ALLOW_OWNER_ACCOUNT", false) {
                    remove_lock(&self.cfg);
                    fail("This token belongs to the owner account itself. Use a separate account for Nova, or set DISCORD_ALLOW_OWNER_ACCOUNT=1 if you really mean it.");
                }
                log!("signed in to Discord as {}; waiting for the owner to call or write", account.name.borrow());
                if !self.cfg.status().is_empty() {
                    log!("status set: {}", self.cfg.status());
                }
            }
            Event::Message(msg) => {
                // Nobody but the owner is answered, anywhere.
                if id_text(&msg["author"]["id"]) == self.cfg.owner {
                    self.message(account, msg).await;
                }
            }
            // The owner rings her in their DM: pick up.
            // A reaction: the owner's own, under a poll, is that poll's choice.
            // Nobody else's is even looked at.
            Event::Reaction(reaction) => {
                if id_text(&reaction["user_id"]) != self.cfg.owner || !self.on("DISCORD_POLLS", true) {
                    return;
                }
                let me = account.me.borrow().clone();
                if let Some(poll) = polls::choose(&self.polls_dir(), &reaction, &self.cfg.owner, &me, now_secs(), self.poll_minutes()) {
                    log!("poll {}: the owner chose option {}", poll.id, poll.chosen_all().iter().map(|n| n.to_string()).collect::<Vec<_>>().join(", "));
                    self.pass_on(poll).await;
                }
            }
            // A reaction taken away: where several options may be chosen, that number is unticked.
            Event::ReactionRemoved(reaction) => {
                if id_text(&reaction["user_id"]) == self.cfg.owner && self.on("DISCORD_POLLS", true) {
                    let me = account.me.borrow().clone();
                    polls::unchoose(&self.polls_dir(), &reaction, &self.cfg.owner, &me, self.poll_minutes());
                }
            }
            Event::CallCreate(channel) => {
                if account.bot || self.in_call() {
                    return;
                }
                let info = account.channel(&channel).await;
                if info.kind == 1 && info.recipients.iter().any(|r| *r == self.cfg.owner) {
                    self.start_helper(json!({ "action": "answer", "channelId": channel }));
                }
            }
            Event::CallDelete(channel) => {
                self.tell_helper(json!({ "type": "ended", "channelId": channel }));
            }
        }
    }
}

/// How a call helper ended: its exit code, whether it had said it was
/// quitting, whether it had to be ended from here, and whether that was
/// because it had stopped giving any sign of life.
struct HelperEnd {
    code: Option<i32>,
    said_quitting: bool,
    killed: bool,
    hung: bool,
}

/// Run one call helper to its end: pass it the lines sent on `lines` (one
/// JSON message each, on its stdin), and watch its stdout for the one line it
/// prints as its call is over and it ends itself, {"type":"quitting"} (the
/// rest of its stdout repeats its log, already in bridge.log, and is only
/// drained). From that line on, `quitting` is called (the owner's messages
/// are answered in writing again at once), and if the helper is still running
/// `exit_wait` later it is ended from here. Until 2026-12-04 every reminder
/// call left a helper that never exited (Node hung in its own exit), and her
/// DMs went to it unanswered for hours.
///
/// A helper that stands still in the middle of a call would swallow them the
/// same way. So it prints a line every ten seconds ({"type":"alive"} when it
/// has nothing else to say), and one that has printed nothing at all for
/// `silent_wait` is ended from here too, browser and all, and `quitting` is
/// called. Its stdin is written by a task of its own with a time limit, so a
/// helper that takes nothing in cannot hold this up either.
async fn supervise_helper(mut child: tokio::process::Child, mut lines: mpsc::UnboundedReceiver<String>, exit_wait: Duration, silent_wait: Duration, quitting: impl FnOnce()) -> HelperEnd {
    let (heard_tx, mut heard_rx) = mpsc::unbounded_channel::<bool>(); // one per line it prints: true for "quitting"
    if let Some(out) = child.stdout.take() {
        spawn_local(async move {
            use tokio::io::AsyncBufReadExt;
            let mut out = tokio::io::BufReader::new(out).lines();
            while let Ok(Some(line)) = out.next_line().await {
                if heard_tx.send(line.trim() == r#"{"type":"quitting"}"#).is_err() {
                    break;
                }
            }
        });
    }
    let writer = child.stdin.take().map(|mut pipe| {
        spawn_local(async move {
            while let Some(line) = lines.recv().await {
                let written = tokio::time::timeout(HELPER_WRITE_WAIT, pipe.write_all(format!("{line}\n").as_bytes())).await;
                if !matches!(written, Ok(Ok(()))) {
                    return; // it takes nothing more: its stdin closes, and the rest is dropped
                }
            }
            // Nothing more will be sent. Its stdin stays open all the same:
            // to the helper, a closed one means nova-bridge is gone.
            std::future::pending::<()>().await;
        })
    });
    let mut quitting = Some(quitting);
    let mut deadline: Option<Pin<Box<tokio::time::Sleep>>> = None;
    let (mut killed, mut hung, mut said_quitting) = (false, false, false);
    let mut heard_open = true;
    let silent = tokio::time::sleep(silent_wait);
    tokio::pin!(silent);
    let code = loop {
        tokio::select! {
            exit = child.wait() => break exit.ok().and_then(|s| s.code()),
            heard = heard_rx.recv(), if heard_open => match heard {
                None => heard_open = false, // its stdout is closed: no more signs of life can come
                Some(is_quitting) => {
                    silent.as_mut().reset(tokio::time::Instant::now() + silent_wait);
                    if is_quitting && !said_quitting {
                        said_quitting = true;
                        if let Some(said) = quitting.take() { said(); }
                        deadline = Some(Box::pin(tokio::time::sleep(exit_wait)));
                    }
                }
            },
            _ = async { deadline.as_mut().unwrap().await }, if deadline.is_some() => {
                deadline = None;
                killed = true;
                kill_tree(&mut child).await;
            }
            _ = &mut silent, if !killed => {
                killed = true;
                hung = !said_quitting;
                deadline = None;
                if let Some(said) = quitting.take() { said(); }
                kill_tree(&mut child).await;
            }
        }
    };
    if let Some(writer) = writer {
        writer.abort();
    }
    HelperEnd { code, said_quitting, killed, hung }
}

// -------------------------------------------------------------- starting ----
fn process_runs(pid: u32) -> bool {
    let mut command = std::process::Command::new("tasklist");
    command.args(["/FI", &format!("PID eq {pid}"), "/FO", "CSV", "/NH"]);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(NO_WINDOW);
    }
    // Only a bridge counts; a stale file could name an unrelated program.
    let Ok(out) = command.output() else { return false };
    let name = image_name(&String::from_utf8_lossy(&out.stdout));
    // Node is the bridge only when it runs bridge.mjs as the bridge, which its command line says.
    let line = if name == "node.exe" { command_line(pid) } else { None };
    is_bridge(&name, line.as_deref())
}

/// The program's name in tasklist's CSV line for one process; a line that lists none gives none.
fn image_name(listed: &str) -> String {
    let first = listed.trim().split(',').next().unwrap_or("").trim();
    first.strip_prefix('"').and_then(|name| name.strip_suffix('"')).unwrap_or("").to_lowercase()
}

/// The command line of a process: Some("") when it is gone, None when it could not be asked.
fn command_line(pid: u32) -> Option<String> {
    let mut command = std::process::Command::new("powershell.exe");
    command.args(["-NoProfile", "-NonInteractive", "-Command", &format!("(Get-CimInstance Win32_Process -Filter 'ProcessId={pid}' -ErrorAction Stop).CommandLine")]);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(NO_WINDOW);
    }
    let out = command.output().ok().filter(|out| out.status.success())?;
    Some(String::from_utf8_lossy(&out.stdout).trim().to_string())
}

/// Whether a running program is a bridge that holds the lock: nova-bridge itself, or Node
/// running bridge.mjs as the whole bridge (as the call helper or a test it holds none). Node
/// whose command line could not be read counts, so a failed look never lets a second copy in.
fn is_bridge(name: &str, command_line: Option<&str>) -> bool {
    const NOT_THE_BRIDGE: [&str; 6] = ["--selftest", "--vadtest", "--leavetest", "--voicetest", "--splittest", "--helper"];
    match (name, command_line) {
        (name, _) if name.starts_with("nova-bridge") => true,
        ("node.exe", None) => true,
        ("node.exe", Some(line)) => line.contains("bridge.mjs") && !NOT_THE_BRIDGE.iter().any(|flag| line.contains(flag)),
        _ => false,
    }
}

/// bridge.pid while this bridge holds it. It stays open for as long as the bridge runs, shared
/// for reading only: Windows then lets no second copy delete or rewrite it, and NewsMap can
/// still read the number in it.
static LOCK: std::sync::Mutex<Option<std::fs::File>> = std::sync::Mutex::new(None);

fn remove_lock(cfg: &Cfg) {
    drop(LOCK.lock().unwrap_or_else(|e| e.into_inner()).take()); // it cannot be deleted while open
    let lock = cfg.work.join("bridge.pid");
    if std::fs::read_to_string(&lock).is_ok_and(|pid| pid.trim() == std::process::id().to_string()) {
        let _ = std::fs::remove_file(lock);
    }
}

/// Takes the lock for process `me`: the file is made only if it is not there, so of two copies
/// starting at once one gets it. A file that is there holds when `runs` says the process in it
/// is a running bridge, or when it cannot be removed (a bridge has it open). Any other is left
/// by a bridge that was killed, and is replaced. Ok(None): the file could not be made at all,
/// and the bridge runs without it, as it always has.
fn take_lock(lock: &Path, me: u32, runs: &dyn Fn(u32) -> bool) -> Result<Option<std::fs::File>, String> {
    use std::io::Write;
    for _ in 0..3 {
        let mut new = std::fs::OpenOptions::new();
        new.write(true).create_new(true);
        #[cfg(windows)]
        {
            use std::os::windows::fs::OpenOptionsExt;
            new.share_mode(1); // FILE_SHARE_READ
        }
        match new.open(lock) {
            Ok(mut file) => {
                let _ = file.write_all(me.to_string().as_bytes());
                let _ = file.flush();
                return Ok(Some(file));
            }
            Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => {
                let other: u32 = std::fs::read_to_string(lock).ok().and_then(|pid| pid.trim().parse().ok()).unwrap_or(0);
                if other != 0 && other != me && runs(other) {
                    return Err(format!("The bridge is already running (process {other})."));
                }
                if let Err(e) = std::fs::remove_file(lock) {
                    if e.kind() != std::io::ErrorKind::NotFound {
                        return Err(format!("The bridge is already running ({} is in use: {e}).", lock.display()));
                    }
                }
            }
            Err(e) => {
                log!("could not write {}: {e}", lock.display());
                return Ok(None);
            }
        }
    }
    Err(format!("The bridge is already running ({} keeps coming back).", lock.display()))
}

/// Refuse to start beside another copy: two would both answer the same call.
fn only_one(cfg: &Cfg) {
    let _ = std::fs::create_dir_all(&cfg.work);
    match take_lock(&cfg.work.join("bridge.pid"), std::process::id(), &process_runs) {
        Ok(held) => *LOCK.lock().unwrap_or_else(|e| e.into_inner()) = held,
        Err(why) => fail(&why),
    }
}

/// test, for --selftest-text: one written message and the answer to give when
/// she asks for an OK. Nothing signs in to Discord then.
pub async fn run(cfg: Cfg, test: Option<Test>) -> Result<()> {
    if test.is_none() {
        if !cfg.on("DISCORD_ENABLED", false) {
            fail(&format!("The Discord bridge is switched off. Set DISCORD_ENABLED=1 in {} to use it.", cfg.env_file.display()));
        }
        if cfg.token.is_empty() && cfg.bot_token.is_empty() {
            fail(&format!("No DISCORD_BOT_TOKEN (to write to her) or DISCORD_TOKEN (to call her) in {}.", cfg.env_file.display()));
        }
        if !Regex::new(r"^\d{15,22}$").unwrap().is_match(&cfg.owner) {
            fail(&format!("DISCORD_OWNER_ID in {} must be your own account's user ID (digits).", cfg.env_file.display()));
        }
        only_one(&cfg);
        if std::fs::metadata(&cfg.log_file).is_ok_and(|m| m.len() > 512_000) {
            let _ = std::fs::rename(&cfg.log_file, cfg.log_file.with_extension("log.old"));
        }
        crate::log_to(&cfg.log_file);
    }

    let (notices, mut noticed) = mpsc::unbounded_channel();
    let nova = Nova::new(cfg.nova.clone(), notices);
    let status = match nova.hello().await {
        Ok(status) => status,
        Err(e) => {
            remove_lock(&cfg);
            return Err(e);
        }
    };
    let testing = test.is_some();
    let user = if cfg.token.is_empty() || testing { None } else { Some(Account::new(&cfg.token, false)) };
    let web = reqwest::Client::builder().redirect(reqwest::redirect::Policy::none()).timeout(Duration::from_secs(30)).build()?;
    let app = Rc::new(App { cfg, nova, web, user: RefCell::new(user), bot: RefCell::new(None), test, voice: status["tts"].as_bool().unwrap_or(false) || status["tts"].is_string(), st: RefCell::new(State::default()) });
    app.sweep_shared(); // pictures the owner shared that outlived their answer
    {
        let app = app.clone();
        spawn_local(async move {
            while let Some(notice) = noticed.recv().await {
                app.notice(notice);
            }
        });
    }

    if let Some(test) = app.test.as_ref() {
        // No Discord: the DM is this console. DISCORD_TEST_CHANNEL=name: the
        // message is one in a server channel of that name instead, where she
        // is mentioned as <@0>.
        let shared = shared_in(&json!({ "attachments": test.pictures.iter().map(|url| json!({ "url": url })).collect::<Vec<_>>() }));
        let place = app.cfg.get("DISCORD_TEST_CHANNEL").to_string();
        let words = test.text.trim();
        if !place.is_empty() {
            app.wrote_elsewhere(&Channel::Console { name: Some(place) }, words, "user", "0", false, &shared, "").await;
        } else if !words.is_empty() || !shared.is_empty() {
            app.wrote(&Channel::Console { name: None }, words, "user", &shared, "").await;
        } else {
            println!("(nothing to send: no words and no picture)");
        }
        app.ring().await; // reminders (kept apart, in reminders.test.json) that are due by now
        app.watch_keys().await; // NetGuard's key list, remembered apart in keyalerts.test.json
        return Ok(());
    }

    let (events, mut happened) = mpsc::unbounded_channel();
    // ---- writing: the bot account. Conversation in the owner's DM with it, and
    // the owner's ! commands in any server channel it can read. A DM's text
    // needs no privileged intent. Reading the owner's commands in a server
    // does: "Message Content Intent", switched on for the bot in the Developer
    // Portal. Without it Discord refuses the sign-in, and the bot signs in
    // again asking for DMs only.
    if !app.cfg.bot_token.is_empty() {
        let (app, events) = (app.clone(), events.clone());
        spawn_local(async move {
            // 1 << 13: reactions in a DM, which is how a poll is answered (polls.rs).
            const DMS: u64 = (1 << 12) | (1 << 0) | (1 << 9) | (1 << 13);
            const SERVERS: u64 = DMS | (1 << 15);
            let mut why = String::new();
            for intents in [SERVERS, DMS] {
                let account = Account::new(&app.cfg.bot_token, true);
                *app.bot.borrow_mut() = Some(account.clone());
                match run_gateway(account, Some(intents), app.cfg.status(), events.clone()).await {
                    Fatal::Intents if intents == SERVERS => log!("the bot may not read messages in servers (switch on \"Message Content Intent\" for it in the Discord Developer Portal, under Bot); in a server it will only answer when mentioned, and ! commands will only work in its DM or after a mention"),
                    Fatal::Intents => { why = "its intents were refused".into(); break; }
                    Fatal::Token(reason) => { why = reason; break; }
                }
            }
            *app.bot.borrow_mut() = None;
            // With a call account as well, calls still work; alone, there is nothing to run.
            if app.user.borrow().is_none() {
                remove_lock(&app.cfg);
                fail(&format!("Discord did not accept DISCORD_BOT_TOKEN ({why}). Check it in {}.", app.cfg.env_file.display()));
            }
            log!("Discord did not accept DISCORD_BOT_TOKEN ({why}); only calls will work.");
        });
    }
    // ---- calls: the user account.
    let call_account = app.user.borrow().clone();
    if let Some(account) = call_account {
        let (app, events) = (app.clone(), events.clone());
        spawn_local(async move {
            let why = match run_gateway(account, None, app.cfg.status(), events).await {
                Fatal::Token(reason) => reason,
                Fatal::Intents => "the connection was refused".into(),
            };
            *app.user.borrow_mut() = None;
            // With the bot signed in, writing, reminders and Nova's alerts still work; alone, there is nothing to run.
            if app.bot.borrow().is_none() {
                remove_lock(&app.cfg);
                fail(&format!("Discord did not accept DISCORD_TOKEN ({why}). Check it in {}.", app.cfg.env_file.display()));
            }
            log!("Discord did not accept DISCORD_TOKEN ({why}); calls will not work, writing still does. Check it in {}.", app.cfg.env_file.display());
        });
    }
    drop(events);

    for (seconds, job) in [(5u64, 0u8), (5, 1), (600, 2), (600, 3), (5, 4)] {
        let app = app.clone();
        spawn_local(async move {
            loop {
                tokio::time::sleep(Duration::from_secs(seconds)).await;
                match job {
                    0 => app.ring().await,
                    1 => app.hand_over_sherlock().await,
                    3 => app.watch_keys().await,
                    4 => app.look_at_polls().await,
                    _ => app.sweep_shared(),
                }
            }
        });
    }
    {
        let app = app.clone();
        spawn_local(async move {
            tokio::time::sleep(Duration::from_secs(120)).await; // first whatever waits after a start
            app.keep_tidy().await;
        });
    }
    {
        let app = app.clone();
        spawn_local(async move {
            let _ = tokio::signal::ctrl_c().await;
            remove_lock(&app.cfg);
            std::process::exit(0);
        });
    }
    while let Some((account, event)) = happened.recv().await {
        let app = app.clone();
        spawn_local(async move { app.event(account, event).await });
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn pictures_and_files_are_taken_and_other_attachments_left() {
        let at = |name: &str| json!({ "url": format!("https://cdn.discordapp.com/attachments/1/2/{name}?ex=1"), "filename": name, "size": 5 });
        let names = ["a.PNG", "report.pdf", "b.docx", "app.log", "app.log.2", "message.txt", "readme.md", "x.zip", "y.exe", "old.doc"];
        let shared = shared_in(&json!({ "attachments": names.iter().map(|n| at(n)).collect::<Vec<_>>() }));
        assert_eq!(shared.iter().map(|s| (s.name.as_str(), s.document())).collect::<Vec<_>>(),
            [("a.PNG", false), ("report.pdf", true), ("b.docx", true), ("app.log", true), ("app.log.2", true), ("message.txt", true), ("readme.md", true)]);
        assert!(SHARED_FILE.is_match("shared-1-ab12cd34.bin")); // swept away like the pictures
    }

    #[test]
    fn only_a_bridge_holds_the_lock() {
        assert_eq!(image_name("\"node.exe\",\"1234\",\"Console\",\"2\",\"24,924 K\"\r\n"), "node.exe");
        assert_eq!(image_name("\"Nova-Bridge.exe\",\"98444\",\"Console\",\"2\",\"5,424 K\""), "nova-bridge.exe");
        assert_eq!(image_name("INFO: No tasks are running which match the specified criteria.\r\n"), "");
        assert!(is_bridge("nova-bridge.exe", None));
        assert!(is_bridge("node.exe", Some("\"C:\\Program Files\\nodejs\\node.exe\" C:\\x\\discord\\bridge.mjs")));
        // Node doing anything else, the call helper and the tests included, is not the bridge.
        assert!(!is_bridge("node.exe", Some("node server/index.js")));
        assert!(!is_bridge("node.exe", Some("node C:\\x\\discord\\bridge.mjs --helper answer 1")));
        assert!(!is_bridge("node.exe", Some("node bridge.mjs --selftest-text hi")));
        assert!(!is_bridge("node.exe", Some("")), "gone by the time it was asked");
        assert!(is_bridge("node.exe", None), "could not be asked: no second copy on a guess");
        assert!(!is_bridge("chrome.exe", None) && !is_bridge("", None));
    }

    #[test]
    fn the_lock_goes_to_one_copy_and_a_dead_ones_is_replaced() {
        let dir = std::env::temp_dir().join(format!("nova-bridge-lock-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let lock = dir.join("bridge.pid");
        let runs = |pid: u32| pid == 100 || pid == 200;
        let held = take_lock(&lock, 100, &runs).unwrap().expect("a new lock");
        assert_eq!(std::fs::read_to_string(&lock).unwrap(), "100", "NewsMap can read it while it is held");
        assert_eq!(take_lock(&lock, 200, &runs).unwrap_err(), "The bridge is already running (process 100).");
        // Its number means nothing to anyone (not written yet, or not a bridge), but it is open: held.
        #[cfg(windows)]
        assert!(take_lock(&lock, 200, &|_| false).unwrap_err().contains("is in use"));
        drop(held);
        // Left by a bridge that was killed: process 100 is gone, or is another program now.
        let again = take_lock(&lock, 200, &|_| false).unwrap().expect("the stale lock is replaced");
        assert_eq!(std::fs::read_to_string(&lock).unwrap(), "200");
        drop(again);
        // A file that names this very process is an older one's, the number given out again.
        assert!(take_lock(&lock, 200, &runs).unwrap().is_some());
        std::fs::write(&lock, "not a number").unwrap();
        assert!(take_lock(&lock, 300, &runs).unwrap().is_some());
        assert_eq!(std::fs::read_to_string(&lock).unwrap(), "300");
        // Many at once: exactly one gets it.
        let _ = std::fs::remove_file(&lock);
        let got: Vec<_> = std::thread::scope(|scope| {
            let starters: Vec<_> = (1..=8u32).map(|me| { let lock = &lock; scope.spawn(move || take_lock(lock, me, &|_| true)) }).collect();
            starters.into_iter().map(|s| s.join().unwrap()).collect()
        });
        assert_eq!(got.iter().filter(|g| matches!(g, Ok(Some(_)))).count(), 1, "{got:?}");
        drop(got);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn outbox_message_names_sort_by_number() {
        assert!(MESSAGE_NAME.is_match("msg-1796631787318001.json"));
        assert!(!MESSAGE_NAME.is_match("msg-1.tmp"));
        assert!(!MESSAGE_NAME.is_match("job-1.json"));
        let n: u128 = MESSAGE_NAME.captures("msg-1796631787318001.json").unwrap()[1].parse().unwrap();
        assert_eq!(n, 1796631787318001);
    }

    #[test]
    fn a_replied_to_post_travels_apart_from_the_owners_words() {
        use crate::nova::quoted_field;
        assert_eq!(quoted_field(""), None);
        assert_eq!(quoted_field("  \n"), None);
        assert_eq!(quoted_field(" Done: Fix login (thread `abc`) ").as_deref(), Some("Done: Fix login (thread `abc`)"));
        assert_eq!(quoted_field(&"é".repeat(2000)).map(|q| q.chars().count()), Some(1500));
    }

    #[test]
    fn what_was_done_already_is_remembered_up_to_a_point() {
        let mut recent: Recent<3> = Recent::default();
        assert!(recent.insert("a".into()) && recent.insert("b".into()) && recent.insert("c".into()));
        assert!(!recent.insert("a".into()), "a repeat is told apart");
        assert!(recent.insert("d".into()));
        assert!(!recent.contains("a") && recent.contains("b") && recent.contains("d"), "the oldest is forgotten first");
        assert_eq!((recent.known.len(), recent.order.len()), (3, 3));
    }

    #[test]
    fn only_a_post_discord_refuses_for_itself_is_given_up_on() {
        let refused = |status: u16| anyhow::Error::new(crate::discord::Refused { status, message: "no".into() });
        assert!(refused_for_good(&refused(400)) && refused_for_good(&refused(413)));
        for status in [401, 403, 404, 408, 429, 500, 502, 503] {
            assert!(!refused_for_good(&refused(status)), "{status}");
        }
        assert!(!refused_for_good(&anyhow!("Discord could not be reached")));
    }

    #[test]
    fn an_outbox_file_is_read_set_aside_and_the_failed_folder_kept_small() {
        let dir = std::env::temp_dir().join(format!("nova-bridge-outbox-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        let file = |name: &str, raw: &str| {
            let path = dir.join(name);
            std::fs::write(&path, raw).unwrap();
            path
        };
        assert!(matches!(queued_in(&file("msg-1.json", "{\"text\": \" hello \"}")), Queued::Words(w) if w == "hello"));
        assert!(matches!(queued_in(&file("msg-2.json", "{\"text\": \"  \"}")), Queued::Nothing));
        assert!(matches!(queued_in(&file("msg-3.json", "{\"kind\": \"alert\"}")), Queued::Nothing));
        assert!(matches!(queued_in(&file("msg-4.json", "{\"text\": \"cut sho")), Queued::Unreadable));
        assert!(matches!(queued_in(&dir.join("msg-5.json")), Queued::Unreadable));
        assert!(!older_than(&dir.join("msg-4.json"), 60) && !older_than(&dir.join("msg-5.json"), 0));
        for n in 0..OUTBOX_FAILED_KEEP + 5 {
            set_aside(&file(&format!("msg-{}.json", 100 + n), "{}")).unwrap();
        }
        assert!(!dir.join("msg-100.json").exists());
        let kept = std::fs::read_dir(dir.join("failed")).unwrap().count();
        assert_eq!(kept, OUTBOX_FAILED_KEEP);
        assert!(dir.join("failed").join(format!("msg-{}.json", 100 + OUTBOX_FAILED_KEEP + 4)).exists(), "the newest is kept");
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// A stand-in call helper: Node running `script`, piped as nova-bridge pipes the real one.
    fn helper(script: &str) -> tokio::process::Child {
        tokio::process::Command::new("node").arg("-e").arg(script).stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::null()).kill_on_drop(true).spawn().expect("node")
    }

    fn run<F: Future>(f: F) -> F::Output {
        let rt = tokio::runtime::Builder::new_current_thread().enable_all().build().unwrap();
        tokio::task::LocalSet::new().block_on(&rt, f)
    }

    #[test]
    fn a_helper_that_hangs_after_quitting_is_ended() {
        run(async {
            // As on 2026-12-04: the call is over, it says so, and never exits.
            let child = helper(r#"console.log('10:00:26 left the call'); console.log('{"type":"quitting"}'); setInterval(() => {}, 1000);"#);
            let (_tx, lines) = mpsc::unbounded_channel();
            let told = Rc::new(Cell::new(false));
            let t = told.clone();
            let began = Instant::now();
            let end = tokio::time::timeout(Duration::from_secs(20), supervise_helper(child, lines, Duration::from_millis(500), Duration::from_secs(45), move || t.set(true))).await.expect("it was never ended");
            assert!(told.get(), "her messages were not taken back from it");
            assert!(end.said_quitting && end.killed);
            assert!(began.elapsed() < Duration::from_secs(10));
        });
    }

    #[test]
    fn a_helper_that_ends_itself_is_left_to() {
        run(async {
            // The new quit() in bridge.mjs: say so, then end the process outright.
            let child = helper(r#"const end = () => process.kill(process.pid, 'SIGKILL'); setTimeout(end, 500); process.stdout.write('{"type":"quitting"}\n', end); setInterval(() => {}, 1000);"#);
            let (_tx, lines) = mpsc::unbounded_channel();
            let end = tokio::time::timeout(Duration::from_secs(20), supervise_helper(child, lines, Duration::from_secs(5), Duration::from_secs(45), || {})).await.expect("it never ended");
            assert!(end.said_quitting && !end.killed);
        });
    }

    #[test]
    fn what_the_owner_writes_reaches_the_helper_and_a_call_is_not_cut_short() {
        run(async {
            // It only quits when told the call ended; until then it is left alone.
            let child = helper(r#"require('readline').createInterface({ input: process.stdin }).on('line', (l) => { if (JSON.parse(l).type === 'ended') { console.log('{"type":"quitting"}'); process.exit(0); } });"#);
            let (tx, lines) = mpsc::unbounded_channel();
            tx.send(json!({ "type": "wrote", "text": "hi" }).to_string()).unwrap();
            let sender = tx.clone();
            spawn_local(async move {
                tokio::time::sleep(Duration::from_millis(1500)).await;
                sender.send(json!({ "type": "ended" }).to_string()).unwrap();
            });
            let began = Instant::now();
            let end = tokio::time::timeout(Duration::from_secs(20), supervise_helper(child, lines, Duration::from_millis(300), Duration::from_secs(45), || {})).await.expect("it never ended");
            assert!(began.elapsed() >= Duration::from_millis(1400), "ended before the call was over");
            assert_eq!(end.code, Some(0));
            assert!(!end.killed);
        });
    }

    #[test]
    fn a_helper_that_goes_silent_mid_call_is_ended_with_what_it_started() {
        run(async {
            // It starts a program of its own (as the real one starts a browser), says which, and stands still.
            let note = std::env::temp_dir().join(format!("nova-bridge-kid-{}.txt", std::process::id()));
            let _ = std::fs::remove_file(&note);
            let child = helper(r#"const kid = require('child_process').spawn(process.execPath, ['-e', 'setInterval(() => {}, 1000)'], { stdio: 'ignore' }); require('fs').writeFileSync(require('path').join(require('os').tmpdir(), 'nova-bridge-kid-' + process.ppid + '.txt'), String(kid.pid)); for (;;) {}"#);
            let (tx, lines) = mpsc::unbounded_channel();
            // More than a pipe holds: writing to it must not hold anything up.
            for _ in 0..64 {
                tx.send("x".repeat(64 << 10)).unwrap();
            }
            let told = Rc::new(Cell::new(false));
            let t = told.clone();
            let began = Instant::now();
            let end = tokio::time::timeout(Duration::from_secs(30), supervise_helper(child, lines, Duration::from_secs(5), Duration::from_secs(3), move || t.set(true))).await.expect("it was never ended");
            assert!(told.get(), "her messages were not taken back from it");
            assert!(end.hung && end.killed && !end.said_quitting);
            assert!(began.elapsed() >= Duration::from_secs(3) && began.elapsed() < Duration::from_secs(20));
            let kid: u32 = std::fs::read_to_string(&note).ok().and_then(|pid| pid.trim().parse().ok()).expect("the stand-in never said what it started");
            let _ = std::fs::remove_file(&note);
            #[cfg(windows)]
            {
                tokio::time::sleep(Duration::from_millis(500)).await;
                let listed = std::process::Command::new("tasklist").args(["/FI", &format!("PID eq {kid}"), "/FO", "CSV", "/NH"]).output().unwrap();
                assert_eq!(image_name(&String::from_utf8_lossy(&listed.stdout)), "", "what the helper started outlived it");
            }
            #[cfg(not(windows))]
            let _ = kid;
        });
    }

    #[test]
    fn a_helper_that_keeps_saying_it_is_alive_is_left_alone() {
        run(async {
            let child = helper(r#"setInterval(() => console.log('{"type":"alive"}'), 300); setTimeout(() => process.exit(0), 2500);"#);
            let (_tx, lines) = mpsc::unbounded_channel();
            let end = tokio::time::timeout(Duration::from_secs(20), supervise_helper(child, lines, Duration::from_secs(5), Duration::from_secs(1), || {})).await.expect("it never ended");
            assert!(!end.killed && !end.hung);
            assert_eq!(end.code, Some(0));
        });
    }

    const OWNER: &str = "100000000000000001";
    const HERE: &str = "700000000000000001";

    /// A stand-in for Discord and the thread tracker at once: notes what is asked, as "METHOD path body".
    async fn stand_in(answer: (u16, Value), topic: &'static str) -> (String, Rc<RefCell<Vec<String>>>) {
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = format!("http://{}", listener.local_addr().unwrap());
        let asked = Rc::new(RefCell::new(Vec::new()));
        let seen = asked.clone();
        spawn_local(async move {
            while let Ok((mut socket, _)) = listener.accept().await {
                let mut raw = Vec::new();
                let (head, body) = loop {
                    let mut part = [0u8; 4096];
                    let n = socket.read(&mut part).await.unwrap_or(0);
                    raw.extend_from_slice(&part[..n]);
                    let text = String::from_utf8_lossy(&raw).into_owned();
                    let Some((head, body)) = text.split_once("\r\n\r\n") else {
                        if n == 0 { break (String::new(), String::new()) } else { continue }
                    };
                    let length = head.lines().find_map(|l| l.to_lowercase().strip_prefix("content-length: ").and_then(|v| v.parse::<usize>().ok())).unwrap_or(0);
                    if body.len() >= length || n == 0 {
                        break (head.to_string(), body.to_string());
                    }
                };
                let words: Vec<&str> = head.split(' ').collect();
                let path = words.get(1).copied().unwrap_or("").to_string();
                let key = if head.to_lowercase().contains("x-admin-token: tok\r\n") || head.to_lowercase().ends_with("x-admin-token: tok") { " with the token" } else { "" };
                seen.borrow_mut().push(format!("{} {path} {body}{key}", words[0]));
                let (status, reply) = match path.as_str() {
                    "/api/drop" => answer.clone(),
                    p if p.ends_with("/messages") => (200, json!({})),
                    _ => (200, json!({ "id": HERE, "type": 0, "name": "general-a", "topic": topic })),
                };
                let reply = reply.to_string();
                let _ = socket.write_all(format!("HTTP/1.1 {status} X\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{reply}", reply.len()).as_bytes()).await;
            }
        });
        (address, asked)
    }

    /// What one message leads to, asked of the stand-in, through the real way in (App::event), sent twice.
    fn after(change: Value, answer: (u16, Value), topic: &'static str) -> Vec<String> {
        let runtime = tokio::runtime::Builder::new_current_thread().enable_all().build().unwrap();
        tokio::task::LocalSet::new().block_on(&runtime, async move {
            static RUN: std::sync::atomic::AtomicU32 = std::sync::atomic::AtomicU32::new(0);
            let (address, asked) = stand_in(answer, topic).await;
            let dir = std::env::temp_dir().join(format!("nova-bridge-drop-{}-{}", std::process::id(), RUN.fetch_add(1, std::sync::atomic::Ordering::Relaxed)));
            std::fs::create_dir_all(&dir).unwrap();
            std::fs::write(dir.join("token.txt"), "tok\n").unwrap();
            let set = HashMap::from([("DISCORD_THREAD_TRACKER_URL".to_string(), address.clone()), ("DISCORD_THREAD_TRACKER_KEY_FILE".to_string(), dir.join("token.txt").to_string_lossy().into_owned())]);
            let at = |name: &str| dir.join(name);
            let cfg = Cfg { set, token: String::new(), bot_token: String::new(), owner: OWNER.into(), here: at("here"), root: at("root"), home: at("home"), work: at("work"), env_file: at("env"), log_file: at("log"), nova: address.clone() };
            let (notices, _noticed) = mpsc::unbounded_channel();
            let app = Rc::new(App { nova: Nova::new(address.clone(), notices), cfg, web: reqwest::Client::new(), user: RefCell::new(None), bot: RefCell::new(None), test: None, voice: false, st: RefCell::new(State::default()) });
            let mut msg = json!({ "id": "9", "channel_id": HERE, "guild_id": "55", "type": 0, "content": "!drop", "attachments": [], "author": { "id": OWNER } });
            for (key, value) in change.as_object().unwrap() {
                msg[key] = value.clone();
            }
            // Both her accounts read a server's messages.
            for bot in [false, true] {
                app.event(Account::at(&address, "t", bot), Event::Message(msg.clone())).await;
            }
            let _ = std::fs::remove_dir_all(&dir);
            let asked = asked.borrow().clone();
            asked
        })
    }

    const OURS: &str = "Relay of the /a/ thread matching \"general\" (4chan thread tracker).";

    #[test]
    fn drop_asks_the_tracker_once_and_is_silent_when_it_worked_or_nothing_is_tracked() {
        let asked = vec![format!("POST /api/drop {{\"channel_id\":\"{HERE}\"}} with the token")];
        for answer in [json!({ "tracked": true, "dropped": true, "channel_deleted": true }), json!({ "tracked": false }), json!({}), json!([])] {
            assert_eq!(after(json!({}), (200, answer.clone()), OURS), asked, "{answer}");
        }
        // No answer from the tracker in a channel that is not one of its own: silence too.
        let seen = after(json!({}), (503, json!({ "error": "x" })), "Chat about anything");
        assert!(!seen.iter().any(|a| a.contains("/messages")), "{seen:?}");
    }

    #[test]
    fn only_the_owner_writing_exactly_drop_in_a_server_reaches_the_tracker() {
        for change in [
            json!({ "author": { "id": "100000000000000002" } }),
            json!({ "content": "!drop it" }),
            json!({ "type": 18 }), // a Discord thread the owner named !drop
            json!({ "content": "!Drop" }),
            json!({ "content": "please !drop" }),
            json!({ "content": "!drops" }),
            json!({ "content": "drop" }),
            json!({ "attachments": [{ "id": "1", "url": "https://cdn.discordapp.com/a.txt", "filename": "a.txt" }] }),
            json!({ "guild_id": null }), // our DM: nothing at all, Nova is not asked either
        ] {
            let seen = after(change.clone(), (200, json!({ "tracked": true, "dropped": true, "channel_deleted": true })), OURS);
            assert!(!seen.iter().any(|a| a.starts_with("POST")), "{change}: {seen:?}");
        }
    }

    #[test]
    fn drop_says_there_what_did_not_work() {
        let said = |answer: (u16, Value)| after(json!({}), answer, OURS).into_iter().filter(|a| a.contains("/messages")).collect::<Vec<_>>();
        let failed = said((200, json!({ "tracked": true, "dropped": false, "error": "the change could not be saved" })));
        assert_eq!(failed.len(), 1);
        assert!(failed[0].contains("Not dropped, and nothing was deleted: the change could not be saved."), "{failed:?}");
        let kept = said((200, json!({ "tracked": true, "dropped": true, "channel_deleted": false, "kept": "the tracker did not make this channel" })));
        assert!(kept.len() == 1 && kept[0].contains("Tracking dropped. The channel stays: the tracker did not make this channel."), "{kept:?}");
        let down = said((503, json!({ "error": "not loaded" })));
        assert!(down.len() == 1 && down[0].contains("Not dropped, and nothing was deleted: the thread tracker is not working."), "{down:?}");
    }
}
