// Tidying the DM: her own posts older than a week are deleted, slowly, one at
// a time (DISCORD_CLEANUP, off unless set). See docs/discord-cleanup.md.
//
// Once a day the DM's older messages are read through and the ones that may
// go are put in a queue on disk:
//
//   %LOCALAPPDATA%\waifu\discord-bridge\cleanup.json   the queue (ids only), the
//                                                      counts of the last look
//
// Then they are deleted, oldest first. Each is read again right before it is
// deleted and judged by the same rules (verdict), so what changed since (it
// was pinned, its alert is open again) counts, and a wrong id in the file can
// delete nothing it should not. A restart goes on with the queue; one that
// was deleted just before a crash is simply found gone.
//
// Only the bot account ever does this, in its DM with the owner. The account
// she takes calls on is a user account: it is never used here, not even to
// count. Discord lets nobody delete another person's message in a DM, so what
// the owner wrote stays.
//
// This runs as a task of its own and sleeps between requests: alerts, polls
// and replies never wait for it, and it holds back while a message waits to
// be posted.
use crate::discord::{snowflake_at, snowflake_ms, Account, Answer};
use crate::polls;
use crate::Cfg;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::{BTreeMap, HashSet};
use std::path::{Path, PathBuf};
use std::rc::Rc;
use std::time::{Duration, Instant};

const DAY_MS: u64 = 86_400_000;
const HOUR: Duration = Duration::from_secs(3600);
const PACE: Duration = Duration::from_secs(2); // between two messages, whatever Discord would allow
const LATER: Duration = Duration::from_secs(600); // something on this PC could not be read: looked at again then
const SAVE_EVERY: u32 = 20; // deletions between two saves of the queue
const REFUSED_MOST: u32 = 3; // refusals in a row before it stops for a day
const HELD_MS: u64 = DAY_MS; // how long after a problem began its ops post can have gone out (quiet hours)

// ------------------------------------------------------------- settings ----
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Settings {
    pub days: u64,
    pub dry: bool,
}

/// None: switched off. A dry run unless DISCORD_CLEANUP_DRY_RUN says 0 outright,
/// and a number of days that is none switches nothing on.
pub fn settings(cfg: &Cfg) -> Result<Option<Settings>, String> {
    if !cfg.on("DISCORD_CLEANUP", false) {
        return Ok(None);
    }
    let days = match cfg.get("DISCORD_CLEANUP_DAYS").trim() {
        "" => 7,
        set => set.parse::<u64>().ok().filter(|d| (1..=3650).contains(d)).ok_or("DISCORD_CLEANUP_DAYS must be a whole number from 1 to 3650")?,
    };
    Ok(Some(Settings { days, dry: cfg.on("DISCORD_CLEANUP_DRY_RUN", true) }))
}

// -------------------------------------------------------- what is still open ----
/// What Nova still waits for or keeps telling about, read from her own files.
#[derive(Default)]
pub struct Open {
    polls: HashSet<String>, // ids of posts with a poll that is not dealt with
    marks: Vec<Mark>,       // words that tie a post to something open
    asking: bool,           // she waits for a yes or no right now
}

struct Mark {
    words: String,
    from: u64, // only posts made between these, in ms
    to: u64,
}

/// A JSON object from a file: None when there is no such file, an error when it cannot be read.
fn object(file: &Path) -> Result<Option<Value>, String> {
    let name = || file.file_name().unwrap_or_default().to_string_lossy().into_owned();
    match std::fs::read_to_string(file) {
        Ok(raw) => serde_json::from_str::<Value>(raw.trim_start_matches('\u{feff}')).ok().filter(Value::is_object).map(Some).ok_or_else(|| format!("{} is not readable", name())),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(None),
        Err(_) => Err(format!("{} could not be read", name())),
    }
}

impl Open {
    /// An error means it cannot be told what is open: then nothing may be deleted.
    pub fn read(data: &Path, asking: bool) -> Result<Open, String> {
        if !data.is_dir() {
            return Err("Nova's data folder is not there".into());
        }
        let mut open = Open { asking, ..Default::default() };
        let mut mark = |words: String, from: u64, to: u64| {
            if !words.trim().is_empty() {
                open.marks.push(Mark { words, from, to });
            }
        };
        let ms = |v: &Value| (v.as_f64().unwrap_or(0.0).max(0.0) * 1000.0) as u64;
        let each = |v: Option<Value>, key: &str| v.and_then(|v| v[key].as_object().cloned()).unwrap_or_default();
        // What a T3 Code thread waits on (app/t3_polls.py): its "Needs you" post names the ref at its
        // end, and the title at its start (a long one is two posts).
        let t3 = object(&data.join("t3_polls.json"))?;
        for (known, request) in each(t3.clone(), "requests").into_iter().chain(each(t3, "noted")) {
            mark(format!("ref `{known}`"), 0, u64::MAX);
            if let Some(title) = request["title"].as_str() {
                mark(format!("**Needs you:** {title}"), 0, u64::MAX);
            }
        }
        // Services told as down that are not back yet (app/phone_alerts.py): every post since that names them.
        for (id, service) in each(object(&data.join("phone-alerts.json"))?, "told") {
            mark(service["name"].as_str().unwrap_or(&id).to_string(), ms(&service["since"]), u64::MAX);
        }
        // Ops watch's open problems (plugins/ops_watch.py): the post that told each. Its figures change, so by time.
        for (_, problem) in each(object(&data.join("ops_watch.json"))?, "open") {
            let since = ms(&problem["since"]);
            mark("**Ops watch".into(), since.saturating_sub(60_000), since + HELD_MS);
        }
        // App errors not resolved yet (app/error_watch.py): posts name the first 8 characters of each.
        for (key, _) in each(object(&data.join("error_watch.json"))?, "told") {
            let print: String = key.rsplit(':').next().unwrap_or("").chars().take(8).collect();
            if !print.is_empty() {
                mark(format!("({print})"), 0, u64::MAX);
            }
        }
        // Polls: a file is there for as long as its poll is not dealt with.
        let folder = data.join("discord").join("polls");
        match std::fs::read_dir(&folder) {
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => {}
            Err(_) => return Err("the polls folder could not be read".into()),
            Ok(entries) => {
                for entry in entries {
                    let file = entry.map_err(|_| "the polls folder could not be read")?.path();
                    let name = file.file_name().unwrap_or_default().to_string_lossy().into_owned();
                    if !name.starts_with("poll-") || !name.ends_with(".json") {
                        continue;
                    }
                    match polls::Poll::read(&file, 30) {
                        polls::Request::Poll(poll) if !poll.message.is_empty() => {
                            open.polls.insert(poll.message);
                        }
                        polls::Request::Unreadable if file.exists() => return Err("a poll's file is not readable".into()),
                        _ => {}
                    }
                }
            }
        }
        Ok(open)
    }

    fn marked(&self, words: &str, at: u64) -> bool {
        self.marks.iter().any(|m| (m.from..=m.to).contains(&at) && words.contains(&m.words))
    }
}

// --------------------------------------------------------------- the rules ----
/// What one message is judged against.
pub struct Rules<'a> {
    pub me: &'a str,
    pub owner: &'a str,
    pub channel: &'a str,
    pub newest: u64,  // the DM's newest message
    pub cutoff: u64,  // in ms: only what was posted before this may go
    pub open: &'a Open,
    pub pictures: &'a [PathBuf], // where the pictures she posts are kept
}

#[derive(Debug, PartialEq)]
pub enum Verdict {
    Delete(&'static str), // which kind of post it is
    Keep(&'static str),   // why it stays
}

/// Whether one message may be deleted. Anything missing or odd in it means no.
pub fn verdict(msg: &Value, rules: &Rules) -> Verdict {
    use Verdict::Keep;
    let Some(id) = msg["id"].as_str().and_then(|id| id.parse::<u64>().ok()) else { return Keep("not readable") };
    if rules.channel.is_empty() || msg["channel_id"].as_str() != Some(rules.channel) || msg.get("guild_id").is_some_and(|g| !g.is_null()) {
        return Keep("in another channel");
    }
    let author = msg["author"]["id"].as_str().unwrap_or("");
    if rules.me.is_empty() || author != rules.me || author == rules.owner || msg.get("webhook_id").is_some_and(|w| !w.is_null()) {
        return Keep(if author == rules.owner { "written by the owner" } else { "written by somebody else" });
    }
    let at = snowflake_ms(id);
    if at >= rules.cutoff {
        return Keep("too young");
    }
    if id >= rules.newest {
        return Keep("the newest message");
    }
    if !matches!(msg["type"].as_i64(), Some(0 | 19)) {
        return Keep("call and other notices");
    }
    if msg["pinned"] != false {
        return Keep("pinned");
    }
    let words = msg["content"].as_str().unwrap_or("");
    let discords_own_poll = msg.get("poll").is_some_and(|p| !p.is_null() && p["results"]["is_finalized"] != true);
    if discords_own_poll || rules.open.polls.contains(&id.to_string()) {
        return Keep("open poll or question");
    }
    if rules.open.asking && words.starts_with("**I need your OK first.**") {
        return Keep("open approval");
    }
    if rules.open.marked(words, at) {
        return Keep("alert or question still open");
    }
    if let Some(edited) = msg["edited_timestamp"].as_str() {
        let when = chrono::DateTime::parse_from_rfc3339(edited).map_or(u64::MAX, |t| t.timestamp_millis().max(0) as u64);
        if when >= rules.cutoff {
            return Keep("changed lately");
        }
    }
    let Some(files) = msg["attachments"].as_array() else { return Keep("not readable") };
    if !files.iter().all(|file| kept_here(file, rules.pictures)) {
        return Keep("file not found on the PC");
    }
    if ["sticker_items", "message_snapshots", "components"].iter().any(|key| msg[*key].as_array().is_some_and(|a| !a.is_empty())) {
        return Keep("holds something else");
    }
    Verdict::Delete(kind_of(words, !files.is_empty()))
}

/// Whether an attachment is still on this PC: a file of that name and exact size among her pictures.
fn kept_here(file: &Value, folders: &[PathBuf]) -> bool {
    let (Some(name), Some(size)) = (file["filename"].as_str(), file["size"].as_u64()) else { return false };
    if name.is_empty() || name.contains(['/', '\\', ':']) || name.starts_with('.') {
        return false;
    }
    folders.iter().any(|folder| std::fs::metadata(folder.join(name)).is_ok_and(|m| m.is_file() && m.len() == size))
}

/// What sort of post this is, for the count.
fn kind_of(words: &str, file: bool) -> &'static str {
    let starts = |list: &[&str]| list.iter().any(|s| words.starts_with(s));
    let head = words.lines().next().unwrap_or("");
    if file {
        "pictures (also on the PC)"
    } else if starts(&["**Decision needed** (poll ", "Poll ", "**Answered:**", "**Not answered:**"]) {
        "polls and their outcomes"
    } else if starts(&["**Reminder", "**Wake-up call:**"]) {
        "reminders"
    } else if starts(&["**Your morning brief**"]) {
        "morning briefs"
    } else if starts(&["**I need your OK first.**"]) {
        "approvals that are over"
    } else if words.contains("(thread `") || starts(&["**Needs you:**", "**T3 queue**"]) {
        "coding agent posts"
    } else if starts(&["**Ops watch", "**While quiet hours", "**Repair", "**New error", "**Error records", "**Human check", "**Job blocked"])
        || (head.starts_with("**") && [" is down**", " is now ", " is degraded", " is back", " has settled", " keeps ", " is stable again", " services down", " new errors**", " is stale", " is not "].iter().any(|s| head.contains(s)))
    {
        "alerts"
    } else {
        "replies and other posts"
    }
}

// ----------------------------------------------------------------- on disk ----
#[derive(Serialize, Deserialize, Default, Clone, Debug, PartialEq)]
#[serde(default)]
pub struct Saved {
    pub account: String,
    pub channel: String,
    pub days: u64,
    pub dry: bool,
    pub looked: u64,     // when the DM was last read through to its end, in ms
    pub not_before: u64, // Discord said to wait until then
    pub deleted: u64,    // by this job, since it was first switched on
    pub older: u64,      // the last look: messages older than the limit,
    pub may_go: BTreeMap<String, u64>, // her posts among them that may go, by kind,
    pub kept: BTreeMap<String, u64>,   // and what stays, by reason
    pub queue: Vec<u64>, // newest first: the oldest is taken from the end
}

fn load(file: &Path) -> Saved {
    // Broken or gone: it only costs another look at the DM.
    std::fs::read_to_string(file).ok().and_then(|raw| serde_json::from_str(&raw).ok()).unwrap_or_default()
}

fn save(file: &Path, saved: &Saved) -> bool {
    let partial = file.with_extension("json.tmp");
    let raw = serde_json::to_string(saved).unwrap_or_default();
    std::fs::write(&partial, raw).and_then(|()| std::fs::rename(&partial, file)).is_ok()
}

fn listed(counts: &BTreeMap<String, u64>) -> String {
    if counts.is_empty() {
        return "none".into();
    }
    counts.iter().map(|(what, n)| format!("{what} {n}")).collect::<Vec<_>>().join(", ")
}

// ----------------------------------------------------------------- the job ----
/// Where the job runs and what it may ask of the rest of the bridge.
pub struct Place {
    pub account: Rc<Account>,
    pub owner: String,
    pub data: PathBuf,
    pub pictures: Vec<PathBuf>,
    pub busy: Box<dyn Fn() -> bool>,   // something waits to be posted: that goes first
    pub asking: Box<dyn Fn() -> bool>, // she waits for the owner's yes or no
}

pub struct Tidy {
    file: PathBuf,
    pub saved: Saved,
    pace: Duration,
    fails: u32,   // tries in a row Discord could not be reached or was in trouble
    refused: u32, // messages in a row Discord would not delete
    unsaved: u32,
    began: Instant, // this round
}

/// How a request that brought nothing goes on.
enum Trouble {
    Wait(Duration),
    Gone,    // the message is not there any more
    Refused, // Discord will not do it for this message
}

impl Tidy {
    pub fn new(file: PathBuf) -> Tidy {
        Tidy { saved: load(&file), file, pace: PACE, fails: 0, refused: 0, unsaved: 0, began: Instant::now() }
    }

    /// What an answer other than "done" means, and how long to leave Discord alone.
    fn trouble(&mut self, answer: Result<Answer, String>, now: u64) -> Trouble {
        let answer = match answer {
            Ok(answer) => answer,
            Err(why) => return self.back_off(&why),
        };
        let code = answer.body["code"].as_u64().unwrap_or(0);
        match answer.status {
            429 => {
                let wait = answer.wait.unwrap_or(Duration::from_secs(60)) + Duration::from_millis(250);
                self.saved.not_before = now + (self.began.elapsed() + wait).as_millis() as u64;
                if wait >= Duration::from_secs(30) {
                    log!("cleanup: Discord asks me to wait {} s", wait.as_secs());
                    save(&self.file, &self.saved); // kept, so a restart does not ask too early
                }
                Trouble::Wait(wait)
            }
            404 if code == 10008 => Trouble::Gone,
            401 | 404 => {
                log!("cleanup: Discord answered {}; trying again in an hour", answer.status);
                Trouble::Wait(HOUR)
            }
            500.. => self.back_off(&format!("Discord answered {}", answer.status)),
            _ => Trouble::Refused,
        }
    }

    fn back_off(&mut self, why: &str) -> Trouble {
        if self.fails == 0 {
            log!("cleanup: {why}; trying again");
        }
        self.fails += 1;
        Trouble::Wait(Duration::from_secs((5u64 << self.fails.min(7)).min(600)))
    }

    /// One round: look at the DM when that is due, or delete one message.
    /// Gives back how long to wait before the next.
    pub async fn round(&mut self, set: Settings, place: &Place, now: u64) -> Duration {
        if !place.account.bot {
            return HOUR; // never with a user account
        }
        self.began = Instant::now();
        if now < self.saved.not_before && self.saved.not_before - now <= DAY_MS {
            return Duration::from_millis(self.saved.not_before - now);
        }
        if (place.busy)() {
            return self.pace;
        }
        let me = place.account.me.borrow().clone();
        let Ok(channel) = place.account.owner_dm(&place.owner).await else { return Duration::from_secs(60) };
        // Only a DM (never a group chat or a server's channel) with the owner and nobody else.
        let info = place.account.channel(&channel).await;
        if me.is_empty() || me == place.owner || info.kind != 1 || info.recipients.is_empty() || info.recipients.iter().any(|r| *r != place.owner) {
            return HOUR;
        }
        if self.saved.account != me || self.saved.channel != channel {
            self.saved = Saved { account: me, channel, ..Default::default() };
        }
        if (self.saved.dry, self.saved.days) != (set.dry, set.days) {
            // Set differently since: what was queued was chosen by other rules.
            self.saved.queue.clear();
            (self.saved.dry, self.saved.days, self.saved.looked) = (set.dry, set.days, 0);
        }
        if !set.dry && !self.saved.queue.is_empty() {
            return self.delete_one(set, place, now).await;
        }
        let since = now.checked_sub(self.saved.looked).filter(|_| self.saved.looked != 0);
        match since {
            Some(since) if since < DAY_MS => Duration::from_millis(DAY_MS - since),
            _ => self.look(set, place, now).await,
        }
    }

    /// Read a page of the DM. Waits when Discord says so; an error is how long to leave it.
    async fn page(&mut self, place: &Place, query: &str, now: u64) -> Result<Vec<Value>, Duration> {
        let path = format!("/channels/{}/messages?{query}", self.saved.channel);
        for _ in 0..5 {
            let answer = place.account.asked(reqwest::Method::GET, &path).await;
            if let Ok(Answer { status: 200, body: Value::Array(list), wait }) = answer {
                self.fails = 0;
                tokio::time::sleep(wait.unwrap_or_default().max(self.pace)).await;
                return Ok(list);
            }
            match self.trouble(answer, now) {
                Trouble::Wait(wait) if wait <= Duration::from_secs(60) => tokio::time::sleep(wait).await,
                Trouble::Wait(wait) => return Err(wait),
                _ => return Err(HOUR),
            }
        }
        Err(LATER)
    }

    async fn newest(&mut self, place: &Place, now: u64) -> Result<u64, Duration> {
        let list = self.page(place, "limit=1", now).await?;
        Ok(list.first().and_then(|m| m["id"].as_str()).and_then(|id| id.parse().ok()).unwrap_or(0))
    }

    /// Read through everything older than the limit and note what may go.
    /// Broken off part-way, it starts again from the top: nothing is deleted before it is done.
    async fn look(&mut self, set: Settings, place: &Place, now: u64) -> Duration {
        let cutoff = now.saturating_sub(set.days * DAY_MS);
        let newest = match self.newest(place, now).await {
            Ok(newest) => newest,
            Err(wait) => return wait,
        };
        let open = match Open::read(&place.data, (place.asking)()) {
            Ok(open) => open,
            Err(why) => {
                log!("cleanup: {why}, so I cannot tell what is still open; nothing is deleted for now");
                return LATER;
            }
        };
        let (me, owner, channel) = (self.saved.account.clone(), place.owner.clone(), self.saved.channel.clone());
        let rules = Rules { me: &me, owner: &owner, channel: &channel, newest, cutoff, open: &open, pictures: &place.pictures };
        let (mut older, mut may_go, mut kept, mut queue) = (0u64, BTreeMap::new(), BTreeMap::new(), Vec::new());
        let mut before = snowflake_at(cutoff);
        loop {
            while (place.busy)() {
                tokio::time::sleep(self.pace).await;
            }
            let list = match self.page(place, &format!("limit=100&before={before}"), now).await {
                Ok(list) => list,
                Err(wait) => return wait,
            };
            let lowest = list.iter().filter_map(|m| m["id"].as_str()?.parse::<u64>().ok()).min();
            for msg in &list {
                older += 1;
                match verdict(msg, &rules) {
                    Verdict::Delete(kind) => {
                        *may_go.entry(kind.to_string()).or_insert(0) += 1;
                        queue.extend(msg["id"].as_str().and_then(|id| id.parse::<u64>().ok()));
                    }
                    Verdict::Keep(why) => *kept.entry(why.to_string()).or_insert(0) += 1,
                }
            }
            match lowest {
                Some(lowest) if lowest < before => before = lowest,
                _ => break, // an empty page: that was all
            }
        }
        queue.sort_unstable_by(|a, b| b.cmp(a));
        let count = queue.len();
        log!(
            "cleanup{}: {older} messages older than {} days; {count} of mine {}: {}. Kept: {}",
            if set.dry { " (dry run, nothing is deleted)" } else { "" },
            set.days,
            if set.dry { "would go" } else { "will go" },
            listed(&may_go),
            listed(&kept)
        );
        (self.saved.older, self.saved.may_go, self.saved.kept, self.saved.looked) = (older, may_go, kept, now);
        self.saved.queue = if set.dry { Vec::new() } else { queue };
        if !save(&self.file, &self.saved) {
            log!("cleanup: the queue could not be saved; trying again later");
            self.saved.queue.clear();
            self.saved.looked = 0;
            return LATER;
        }
        self.pace
    }

    /// The oldest message in the queue: read again, judged again, and deleted when it may still go.
    async fn delete_one(&mut self, set: Settings, place: &Place, now: u64) -> Duration {
        let Some(&id) = self.saved.queue.last() else { return self.pace };
        // A newer one of the queue still being there, this cannot be the newest message.
        let newest = if self.saved.queue.len() > 1 { u64::MAX } else {
            match self.newest(place, now).await {
                Ok(newest) => newest,
                Err(wait) => return wait,
            }
        };
        let path = format!("/channels/{}/messages/{id}", self.saved.channel);
        let read = place.account.asked(reqwest::Method::GET, &path).await;
        let msg = match read {
            Ok(Answer { status: 200, body, .. }) => body,
            other => return self.settle(other, now),
        };
        // Read as late as can be: what opened since counts too.
        let open = match Open::read(&place.data, (place.asking)()) {
            Ok(open) => open,
            Err(why) => {
                log!("cleanup: {why}, so I cannot tell what is still open; nothing is deleted for now");
                return LATER;
            }
        };
        let rules = Rules {
            me: &self.saved.account, owner: &place.owner, channel: &self.saved.channel, newest,
            cutoff: now.saturating_sub(set.days * DAY_MS), open: &open, pictures: &place.pictures,
        };
        if msg["id"].as_str() != Some(id.to_string().as_str()) || matches!(verdict(&msg, &rules), Verdict::Keep(_)) {
            return self.done(self.pace);
        }
        let answer = place.account.asked(reqwest::Method::DELETE, &path).await;
        match answer {
            Ok(Answer { status: 200..=299, wait, .. }) => {
                self.saved.deleted += 1;
                (self.fails, self.refused) = (0, 0);
                self.done(wait.unwrap_or_default().max(self.pace))
            }
            other => self.settle(other, now),
        }
    }

    /// The message at the end of the queue did not come or did not go.
    fn settle(&mut self, answer: Result<Answer, String>, now: u64) -> Duration {
        let status = answer.as_ref().map_or(0, |a| a.status);
        match self.trouble(answer, now) {
            Trouble::Wait(wait) => wait,
            Trouble::Gone => self.done(self.pace),
            Trouble::Refused => {
                self.refused += 1;
                if self.refused < REFUSED_MOST {
                    return self.done(self.pace);
                }
                // Too many refused requests and Discord shuts the whole bridge out.
                log!("cleanup: Discord refused {} messages in a row ({status}); stopping for a day", self.refused);
                self.refused = 0;
                self.saved.not_before = now + DAY_MS;
                save(&self.file, &self.saved);
                Duration::from_millis(DAY_MS)
            }
        }
    }

    /// The message at the end of the queue is dealt with.
    fn done(&mut self, wait: Duration) -> Duration {
        self.saved.queue.pop();
        self.unsaved += 1;
        if self.unsaved >= SAVE_EVERY || self.saved.queue.is_empty() {
            self.unsaved = 0;
            save(&self.file, &self.saved);
        }
        if self.saved.queue.is_empty() {
            log!("cleanup: the queue is done; {} deleted so far in all", self.saved.deleted);
        }
        wait
    }
}

#[cfg(test)]
mod tests;
