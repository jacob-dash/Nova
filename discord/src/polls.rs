// Polls: a decision the owner makes by tapping a number under a post in the
// DM. A coding agent (or Nova) that needs a decision while the owner is away
// leaves a request file (app/discord_polls.py); the bridge posts it with one
// number reaction per option, and the owner's first reaction is the choice.
// With no reaction in time, the poll's default option is. Either way the
// choice goes to the waiting T3 Code thread as a message that repeats the
// question, so the agent does not have to ask again. See docs/discord-polls.md.
//
// Everything that decides is here and touches only the poll's own folder:
//
//   data/discord/polls/poll-<number>.json   the request, then the poll's state
//   data/discord/polls/log.jsonl            what was asked and chosen, newest 500
//   data/discord/polls/failed/              requests that can never be posted
//
// The file is the only state, so a restarted bridge carries on where the last
// one stopped. Every change reads the file anew and writes it back at once,
// with nothing awaited in between: a reaction and the time limit arriving
// together cannot both win. Posting, the reactions themselves and the message
// to the thread are bridge.rs's.
use crate::text::{prefix_u16, u16len, MESSAGE_ROOM};
use regex::Regex;
use serde_json::{json, Value};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::LazyLock;

pub const MOST_OPTIONS: usize = 9; // the keycap numbers 1 to 9
pub const GIVE_UP_SECS: u64 = 86_400; // a choice that cannot be passed on for this long is given up on
const UNREAD_SECS: u64 = 600; // a request still unreadable at this age is set aside
const LOG_KEEP: usize = 500;
const QUESTION_MOST: usize = 400; // characters of each shown in the DM; the thread gets them whole
const OPTION_MOST: usize = 80;
const CONTEXT_MOST: usize = 600;

static POLL_NAME: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^poll-(\d{1,30})\.json$").unwrap());
static POLL_ID: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^[A-Za-z0-9]{1,12}$").unwrap());
/// A thread id as T3 Code makes them (the same test as app/t3.py): above all
/// never one starting with "-", which its command-line tool would read as an option.
static THREAD_ID: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^[A-Za-z0-9][A-Za-z0-9_:.-]{0,127}$").unwrap());
static CUSTOM_EMOJI: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"<a?:\w+:\d+>").unwrap());
static LAUNCHER_LINE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r#"(?m)^"([^"]+\.exe)" "([^"]+bin\.mjs)""#).unwrap());

#[derive(Clone, Debug)]
pub struct Poll {
    pub file: PathBuf,
    pub id: String,
    pub question: String,
    pub context: String,
    pub options: Vec<String>,
    pub default: usize, // counted from 1, like everything the owner sees
    pub thread: String, // "" when nobody waits on it in T3 Code
    pub minutes: u64,
    // What the bridge adds as the poll goes along.
    pub message: String, // the post the reactions are on
    pub channel: String,
    pub posted: u64,     // when, in seconds; 0 until it is posted
    pub buttons: usize,  // number reactions put under it so far
    pub chosen: usize,   // 0 until there is a choice
    pub how: String,     // "reaction" or "timeout"
    pub decided: u64,
    pub delivered: bool, // the thread has it
    pub told: bool,      // the DM was told the thread cannot be reached yet
    // A poll for something a T3 Code thread waits on (app/t3_polls.py): the
    // choice is handed to Nova, who answers that request, and no message goes
    // to the thread. Such a poll may have no default (0): it then waits until
    // it is answered or withdrawn.
    pub request: String, // the request's ref; "" for an ordinary poll
    pub key: String,     // which of the request's questions this is; handed back as it came
    pub multi: bool,     // several options may be chosen: numbers first, then the check mark
    pub picks: Vec<usize>, // multi: the numbers ticked so far; once decided, every option chosen
}

/// What a request file turned out to be.
pub enum Request {
    Poll(Box<Poll>),
    Unreadable,      // not read or not JSON: half-written, locked or broken
    Refused(String), // read, and it can never be a poll
}

fn is_emoji(c: char) -> bool {
    matches!(c as u32,
        0x1F000..=0x1FFFF   // pictographs, emoticons, flags, skin tones
        | 0x2300..=0x23FF   // watches, hourglasses, media buttons
        | 0x2600..=0x27BF   // weather, signs, dingbats
        | 0x2B00..=0x2BFF   // stars, squares
        | 0xFE00..=0xFE0F   // "show this as a picture"
        | 0x200D | 0x20E3   // what joins pictures together, the keycap
        | 0xE0020..=0xE007F)
}

/// Text as the DM shows it: no emoji of any kind (the reactions are the only
/// ones a poll has), no stray spaces, and no longer than `most` characters.
pub fn plain(text: &str, most: usize, one_line: bool) -> String {
    let kept: String = CUSTOM_EMOJI.replace_all(text, "").chars().filter(|c| !is_emoji(*c) && (*c == '\n' || !c.is_control())).collect();
    let tidy: String = if one_line {
        kept.split_whitespace().collect::<Vec<_>>().join(" ")
    } else {
        kept.lines().map(|line| line.split_whitespace().collect::<Vec<_>>().join(" ")).collect::<Vec<_>>().join("\n").trim().to_string()
    };
    if tidy.chars().count() > most {
        format!("{}...", tidy.chars().take(most).collect::<String>().trim_end())
    } else {
        tidy
    }
}

/// The reaction that sends a poll where several options may be chosen.
pub const DONE: &str = "\u{2705}";

/// What the owner tapped under a poll.
#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Tap {
    Number(usize),
    Done,
}

pub fn tap_of(emoji: &str) -> Option<Tap> {
    if emoji.chars().filter(|c| *c != '\u{fe0f}').eq(DONE.chars()) {
        return Some(Tap::Done);
    }
    number_of(emoji).map(Tap::Number)
}

/// The reaction for option n: the plain keycap number.
pub fn keycap(n: usize) -> String {
    format!("{n}\u{fe0f}\u{20e3}")
}

/// Which option a reaction's emoji stands for: a keycap 1 to 9, as Discord
/// names it with or without the "as a picture" mark. Anything else is None.
pub fn number_of(emoji: &str) -> Option<usize> {
    let mut rest = emoji.chars().filter(|c| *c != '\u{fe0f}');
    let digit = rest.next()?.to_digit(10)? as usize;
    (rest.next() == Some('\u{20e3}') && rest.next().is_none() && (1..=MOST_OPTIONS).contains(&digit)).then_some(digit)
}

fn id_of(v: &Value) -> String {
    match v {
        Value::String(s) => s.clone(),
        Value::Number(n) => n.to_string(),
        _ => String::new(),
    }
}

/// A reaction that may be a choice: where it was put and what it stands for
/// (a number, or the check mark that sends several). Only the owner's own count: `owner` is the one account ID the
/// bridge answers to, and `me` the account the bridge itself is signed in as,
/// whose reactions are the buttons. Other people, other bots and custom emoji
/// are nothing.
pub fn vote(event: &Value, owner: &str, me: &str) -> Option<(String, String, Tap)> {
    let who = id_of(&event["user_id"]);
    if owner.is_empty() || who != owner || who == me || event["member"]["user"]["bot"] == true {
        return None;
    }
    if !event["emoji"]["id"].is_null() {
        return None;
    }
    let tap = tap_of(event["emoji"]["name"].as_str()?)?;
    let (channel, message) = (id_of(&event["channel_id"]), id_of(&event["message_id"]));
    (!channel.is_empty() && !message.is_empty()).then_some((channel, message, tap))
}

fn words(raw: &Value, key: &str, most: usize) -> String {
    raw[key].as_str().unwrap_or("").trim().chars().take(most).collect()
}

impl Poll {
    pub fn read(file: &Path, usual_minutes: u64) -> Request {
        let Some(raw) = std::fs::read_to_string(file).ok().and_then(|raw| serde_json::from_str::<Value>(raw.trim_start_matches('\u{feff}')).ok()) else {
            return Request::Unreadable;
        };
        let name = file.file_name().map(|n| n.to_string_lossy().into_owned()).unwrap_or_default();
        let number = POLL_NAME.captures(&name).map(|m| m[1].to_string()).unwrap_or_default();
        let question = words(&raw, "question", 1000);
        if plain(&question, QUESTION_MOST, false).is_empty() {
            return Request::Refused("it has no question".into());
        }
        let options: Vec<String> = raw["options"].as_array().into_iter().flatten().map(|o| o.as_str().unwrap_or("").trim().chars().take(200).collect()).collect();
        if !(2..=MOST_OPTIONS).contains(&options.len()) {
            return Request::Refused(format!("it has {} options; a poll takes 2 to {MOST_OPTIONS}", options.len()));
        }
        if options.iter().any(|o| plain(o, OPTION_MOST, true).is_empty()) {
            return Request::Refused("one of its options is empty".into());
        }
        let request = words(&raw, "ref", 40);
        if !request.is_empty() && !POLL_ID.is_match(&request) {
            return Request::Refused("its request ref is not one".into());
        }
        let default = raw["default"].as_u64().unwrap_or(0) as usize;
        // Only a poll for a waiting request may go without a default: nothing is answered for the owner there.
        let open = !request.is_empty() && default == 0 && (raw["default"].is_null() || raw["default"] == 0);
        if !open && !(1..=options.len()).contains(&default) {
            return Request::Refused("its default is not one of its options".into());
        }
        let multi = raw["multi"] == true;
        let mut picks: Vec<usize> = raw["picks"].as_array().into_iter().flatten().filter_map(|n| n.as_u64()).map(|n| n as usize).filter(|n| (1..=options.len()).contains(n)).collect();
        picks.sort_unstable();
        picks.dedup();
        let thread = words(&raw, "thread", 200);
        if !thread.is_empty() && !THREAD_ID.is_match(&thread) {
            return Request::Refused("its thread is not a T3 Code thread id".into());
        }
        let minutes = raw["minutes"].as_f64().filter(|m| m.is_finite() && *m >= 1.0).map_or(usual_minutes, |m| m as u64).clamp(1, 1440);
        let id = match raw["id"].as_str() {
            Some(id) if POLL_ID.is_match(id) => id.to_string(),
            _ => number.chars().rev().take(6).collect::<Vec<_>>().into_iter().rev().collect(),
        };
        let count = |key: &str| raw[key].as_u64().unwrap_or(0);
        Request::Poll(Box::new(Poll {
            file: file.to_path_buf(),
            id,
            question,
            context: words(&raw, "context", 4000),
            default,
            thread,
            minutes,
            message: id_of(&raw["message"]),
            channel: id_of(&raw["channel"]),
            posted: count("posted"),
            buttons: (count("buttons") as usize).min(options.len() + usize::from(multi)),
            chosen: (count("chosen") as usize).min(options.len()),
            how: words(&raw, "how", 20),
            decided: count("decided"),
            delivered: raw["delivered"] == true,
            told: raw["told"] == true,
            request,
            key: words(&raw, "key", 200),
            multi,
            picks,
            options,
        }))
    }

    /// Past its time limit with no choice made. A poll without a default has no time limit.
    pub fn due(&self, now: u64) -> bool {
        self.default != 0 && self.posted > 0 && self.chosen == 0 && now >= self.posted + self.minutes * 60
    }

    /// How many reactions go under it: one per option, and the check mark when several may be chosen.
    pub fn buttons_wanted(&self) -> usize {
        self.options.len() + usize::from(self.multi)
    }

    /// The nth reaction under it.
    pub fn button(&self, n: usize) -> String {
        if n > self.options.len() {
            DONE.to_string()
        } else {
            keycap(n)
        }
    }

    /// Every option chosen, in order: one, or several where the poll allows it.
    pub fn chosen_all(&self) -> Vec<usize> {
        if self.chosen == 0 {
            Vec::new()
        } else if self.picks.is_empty() {
            vec![self.chosen]
        } else {
            self.picks.clone()
        }
    }

    fn chosen_shown(&self) -> String {
        self.chosen_all().into_iter().map(|n| self.shown(n)).collect::<Vec<_>>().join("; ")
    }

    fn option(&self, n: usize) -> String {
        format!("{n}. {}", self.options.get(n.wrapping_sub(1)).map_or("", |o| o.as_str()))
    }

    fn shown(&self, n: usize) -> String {
        format!("{n}. {}", plain(self.options.get(n.wrapping_sub(1)).map_or("", |o| o.as_str()), OPTION_MOST, true))
    }

    fn wait(&self) -> String {
        match self.minutes {
            1 => "1 minute".into(),
            m if m % 60 == 0 && m > 60 => format!("{} hours", m / 60),
            60 => "1 hour".into(),
            m => format!("{m} minutes"),
        }
    }

    /// The poll as it is posted: plain text, one Discord message at most. The
    /// context gives way when there is no room for all of it.
    pub fn text(&self) -> String {
        let head = format!("**Decision needed** (poll {})\n{}", self.id, plain(&self.question, QUESTION_MOST, false));
        let list: Vec<String> = (1..=self.options.len()).map(|n| if n == self.default { format!("{} (default)", self.shown(n)) } else { self.shown(n) }).collect();
        let mut foot = if self.multi { "React with every number that applies, then with the check mark to send.".to_string() } else { "React with a number to choose.".to_string() };
        if self.default != 0 {
            foot += &format!(" No answer in {} means option {}.", self.wait(), self.default);
        }
        let rest = format!("{}\n\n{foot}", list.join("\n"));
        let mut context = plain(&self.context, CONTEXT_MOST, false);
        let room = MESSAGE_ROOM.saturating_sub(u16len(&head) + u16len(&rest) + 8);
        if u16len(&context) > room {
            context = if room > 20 { format!("{}...", context[..prefix_u16(&context, room - 3)].trim_end()) } else { String::new() };
        }
        if context.is_empty() {
            format!("{head}\n\n{rest}")
        } else {
            format!("{head}\n\n{context}\n\n{rest}")
        }
    }

    /// What the waiting thread is sent: the choice, with the whole question
    /// again, so the agent need not look anything up or ask a second time.
    pub fn thread_message(&self) -> String {
        let mut out = if self.how == "timeout" {
            format!("Discord poll {}: the owner did not react within {}, so the default option applies.\n", self.id, self.wait())
        } else if self.chosen_all().len() > 1 {
            format!("Discord poll {}: the owner chose options {} by reacting in Discord.\n", self.id, self.chosen_all().iter().map(|n| n.to_string()).collect::<Vec<_>>().join(", "))
        } else {
            format!("Discord poll {}: the owner chose option {} by reacting in Discord.\n", self.id, self.chosen)
        };
        out += &format!("\nQuestion: {}\n", self.question);
        if !self.context.is_empty() {
            out += &format!("Context: {}\n", self.context);
        }
        out += "Options:\n";
        for n in 1..=self.options.len() {
            out += &format!("{}{}\n", self.option(n), if n == self.default { " (default)" } else { "" });
        }
        out += &format!("Chosen: {}\n\nCarry on with this choice. There is no need to ask again.", self.chosen_all().into_iter().map(|n| self.option(n)).collect::<Vec<_>>().join("; "));
        out
    }

    /// The line for the DM once there is a choice. `passed`: Some(true) the
    /// thread has it, Some(false) it could not be reached yet, None nobody waits.
    pub fn note(&self, passed: Option<bool>) -> String {
        let choice = if self.how == "timeout" {
            format!("Poll {}: no answer in {}, so I went with the default, {}", self.id, self.wait(), self.chosen_shown())
        } else {
            format!("Poll {}: you chose {}", self.id, self.chosen_shown())
        };
        let end = if choice.ends_with(['.', '?', '!']) { "" } else { "." };
        match passed {
            Some(true) => format!("{choice}{end} Sent to the thread."),
            Some(false) => format!("{choice}{end} I could not reach the T3 Code thread yet and will keep trying."),
            None => format!("{choice}{end} Noted."),
        }
    }

    pub fn note_gave_up(&self) -> String {
        format!("Poll {}: I could not reach the T3 Code thread for a day and gave up. The choice was {}", self.id, self.chosen_shown())
    }
}

/// Change a poll's file: read it as it is now, set these keys, write it back.
/// Nothing is awaited in between. False when the file is gone or will not be written.
pub fn set(file: &Path, changes: &[(&str, Value)]) -> bool {
    let Some(mut raw) = std::fs::read_to_string(file).ok().and_then(|raw| serde_json::from_str::<Value>(raw.trim_start_matches('\u{feff}')).ok()).filter(Value::is_object) else {
        return false;
    };
    for (key, value) in changes {
        raw[*key] = value.clone();
    }
    let scratch = file.with_extension("tmp");
    std::fs::write(&scratch, raw.to_string()).and_then(|()| std::fs::rename(&scratch, file)).is_ok()
}

/// Make option n the poll's choice, unless it has one already: the first
/// choice stands, whatever comes after. The poll as decided, or None.
pub fn decide(file: &Path, n: usize, how: &str, now: u64, usual_minutes: u64) -> Option<Poll> {
    decide_all(file, &[n], how, now, usual_minutes)
}

/// The same for a poll where several options may be chosen: these are its choice.
pub fn decide_all(file: &Path, picks: &[usize], how: &str, now: u64, usual_minutes: u64) -> Option<Poll> {
    let Request::Poll(poll) = Poll::read(file, usual_minutes) else { return None };
    let mut picks = picks.to_vec();
    picks.sort_unstable();
    picks.dedup();
    if poll.chosen != 0 || poll.posted == 0 || picks.is_empty() || picks.iter().any(|n| !(1..=poll.options.len()).contains(n)) || (picks.len() > 1 && !poll.multi) {
        return None;
    }
    if !set(file, &[("chosen", json!(picks[0])), ("picks", json!(picks)), ("how", json!(how)), ("decided", json!(now))]) {
        return None;
    }
    let decided = Poll { chosen: picks[0], picks, how: how.to_string(), decided: now, ..*poll };
    record(file.parent().unwrap_or(Path::new(".")), if how == "timeout" { "timeout" } else { "chosen" }, &decided, now);
    Some(decided)
}

/// The polls waiting in the folder, oldest first, and the request files that
/// can never be one, each with why.
pub fn waiting(folder: &Path, usual_minutes: u64) -> (Vec<Poll>, Vec<(PathBuf, String)>) {
    let Ok(entries) = std::fs::read_dir(folder) else { return (Vec::new(), Vec::new()) };
    let mut files: Vec<(u128, PathBuf)> = entries
        .flatten()
        .filter_map(|e| Some((POLL_NAME.captures(&e.file_name().to_string_lossy())?[1].parse().ok()?, e.path())))
        .collect();
    files.sort();
    let (mut polls, mut bad) = (Vec::new(), Vec::new());
    for (_, file) in files {
        match Poll::read(&file, usual_minutes) {
            Request::Poll(poll) => polls.push(*poll),
            Request::Refused(why) => bad.push((file, why)),
            Request::Unreadable => {
                // Still being written, or broken: left for the next look, and set aside when it stays that way.
                let old = std::fs::metadata(&file).and_then(|m| m.modified()).ok().and_then(|at| at.elapsed().ok()).is_some_and(|age| age.as_secs() > UNREAD_SECS);
                if old {
                    bad.push((file, format!("it could not be read for {} minutes", UNREAD_SECS / 60)));
                }
            }
        }
    }
    (polls, bad)
}

/// A reaction came in: when it is the owner's, on a poll that waits for its
/// choice, and one of that poll's numbers, it is the choice. The poll as
/// decided, or None for every reaction that changes nothing.
pub fn choose(folder: &Path, event: &Value, owner: &str, me: &str, now: u64, usual_minutes: u64) -> Option<Poll> {
    let (channel, message, tap) = vote(event, owner, me)?;
    let (polls, _) = waiting(folder, usual_minutes);
    let poll = polls.into_iter().find(|p| !p.message.is_empty() && p.message == message && p.channel == channel)?;
    if poll.chosen != 0 || withdrawn(&poll) {
        return None;
    }
    match (tap, poll.multi) {
        (Tap::Number(n), false) => decide(&poll.file, n, "reaction", now, usual_minutes),
        (Tap::Done, false) => None,
        // Several may be chosen: a number is ticked, and the check mark sends what is ticked.
        (Tap::Number(n), true) => {
            if (1..=poll.options.len()).contains(&n) && !poll.picks.contains(&n) {
                let mut picks = poll.picks.clone();
                picks.push(n);
                picks.sort_unstable();
                set(&poll.file, &[("picks", json!(picks))]);
            }
            None
        }
        (Tap::Done, true) => decide_all(&poll.file, &poll.picks, "reaction", now, usual_minutes),
    }
}

/// A reaction was taken away again: under a poll where several may be chosen
/// and nothing is sent yet, the owner's number is unticked. True when it was.
pub fn unchoose(folder: &Path, event: &Value, owner: &str, me: &str, usual_minutes: u64) -> bool {
    let Some((channel, message, Tap::Number(n))) = vote(event, owner, me) else { return false };
    let (polls, _) = waiting(folder, usual_minutes);
    let Some(poll) = polls.into_iter().find(|p| !p.message.is_empty() && p.message == message && p.channel == channel) else { return false };
    if !poll.multi || poll.chosen != 0 || !poll.picks.contains(&n) {
        return false;
    }
    let picks: Vec<usize> = poll.picks.iter().copied().filter(|p| *p != n).collect();
    set(&poll.file, &[("picks", json!(picks))])
}

fn number_in_name(file: &Path) -> String {
    let name = file.file_name().map(|n| n.to_string_lossy().into_owned()).unwrap_or_default();
    POLL_NAME.captures(&name).map(|m| m[1].to_string()).unwrap_or_default()
}

/// The choice of a poll for a waiting T3 Code request, left for Nova as
/// answers/answer-<the poll's number>.json. She answers the request with it
/// (app/t3_polls.py). Written whole or not at all; writing it twice changes
/// nothing. False when it could not be written.
pub fn hand_over(poll: &Poll, now: u64) -> bool {
    let folder = poll.file.parent().unwrap_or(Path::new(".")).join("answers");
    if std::fs::create_dir_all(&folder).is_err() {
        return false;
    }
    let picks = poll.chosen_all();
    let answer = json!({
        "poll": poll.id, "ref": poll.request, "key": poll.key, "thread": poll.thread, "picks": picks,
        "options": picks.iter().map(|n| poll.options[n - 1].clone()).collect::<Vec<_>>(), "how": poll.how, "at": now,
    });
    let number = number_in_name(&poll.file);
    let scratch = folder.join(format!("answer-{number}.tmp"));
    std::fs::write(&scratch, answer.to_string()).and_then(|()| std::fs::rename(&scratch, folder.join(format!("answer-{number}.json")))).is_ok()
}

/// Nova took the poll back (its request was answered elsewhere, or is gone):
/// she leaves poll-<number>.withdrawn beside it.
pub fn withdrawn(poll: &Poll) -> bool {
    poll.file.with_extension("withdrawn").exists()
}

/// Clear a poll away, with its withdrawal note when it has one.
pub fn clear(poll: &Poll) -> std::io::Result<()> {
    let _ = std::fs::remove_file(poll.file.with_extension("withdrawn"));
    std::fs::remove_file(&poll.file)
}

/// Withdrawal notes whose poll is gone already.
pub fn sweep_withdrawn(folder: &Path) {
    for entry in std::fs::read_dir(folder).into_iter().flatten().flatten() {
        let file = entry.path();
        if file.extension().is_some_and(|e| e == "withdrawn") && !file.with_extension("json").exists() {
            let _ = std::fs::remove_file(&file);
        }
    }
}

/// One line in the polls' log. The log is kept to its newest lines.
pub fn record(folder: &Path, event: &str, poll: &Poll, now: u64) {
    let mut line = json!({ "at": now, "event": event, "poll": poll.id, "question": plain(&poll.question, 120, true) });
    if !poll.thread.is_empty() {
        line["thread"] = json!(poll.thread);
    }
    if poll.chosen != 0 {
        line["chosen"] = json!(poll.chosen);
        line["option"] = json!(plain(&poll.options[poll.chosen - 1], OPTION_MOST, true));
        line["how"] = json!(poll.how);
        if poll.multi {
            line["picks"] = json!(poll.chosen_all());
        }
    }
    if !poll.request.is_empty() {
        line["ref"] = json!(poll.request);
    }
    write_log(folder, line);
}

/// The same for a request that was never a poll.
pub fn record_refused(folder: &Path, file: &Path, why: &str, now: u64) {
    let name = file.file_name().map(|n| n.to_string_lossy().into_owned()).unwrap_or_default();
    write_log(folder, json!({ "at": now, "event": "refused", "file": name, "why": why }));
}

fn write_log(folder: &Path, line: Value) {
    let log = folder.join("log.jsonl");
    let Ok(mut out) = std::fs::OpenOptions::new().append(true).create(true).open(&log) else { return };
    let _ = writeln!(out, "{line}");
    drop(out);
    let Ok(all) = std::fs::read_to_string(&log) else { return };
    let lines: Vec<&str> = all.lines().collect();
    if lines.len() > LOG_KEEP + 100 {
        let _ = std::fs::write(&log, format!("{}\n", lines[lines.len() - LOG_KEEP..].join("\n")));
    }
}

/// What T3 Code's `t3.cmd` launcher runs: the program and its script. Run
/// directly, a message never passes through a shell (as app/t3.py does it).
pub fn t3_command(launcher: &str) -> Option<(String, String)> {
    LAUNCHER_LINE.captures(launcher).map(|m| (m[1].to_string(), m[2].to_string()))
}

#[cfg(test)]
mod tests {
    use super::*;

    const OWNER: &str = "111111111111111111";
    const BOT: &str = "222222222222222222";
    const STRANGER: &str = "333333333333333333";

    fn folder(name: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("nova-bridge-polls-{name}-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn request(dir: &Path, number: u64, body: Value) -> PathBuf {
        let file = dir.join(format!("poll-{number}.json"));
        std::fs::write(&file, body.to_string()).unwrap();
        file
    }

    fn deploy_poll() -> Value {
        json!({
            "id": "k3f9", "question": "The migration failed on staging. What now?", "context": "Branch fix/login, 3 of 41 tests fail.",
            "options": ["Roll back", "Retry once", "Leave it for tonight"], "default": 3, "thread": "thread-abc123", "minutes": 30,
        })
    }

    /// A poll as it stands once the bridge has posted it.
    fn posted(dir: &Path, number: u64, at: u64) -> Poll {
        let file = request(dir, number, deploy_poll());
        assert!(set(&file, &[("message", json!("900")), ("channel", json!("500")), ("posted", json!(at)), ("buttons", json!(3))]));
        let Request::Poll(poll) = Poll::read(&file, 30) else { panic!("not a poll") };
        *poll
    }

    /// MESSAGE_REACTION_ADD as the gateway sends it for a DM.
    fn reaction(user: &str, emoji: &str, message: &str) -> Value {
        json!({ "user_id": user, "channel_id": "500", "message_id": message, "emoji": { "id": null, "name": emoji }, "type": 0 })
    }

    #[test]
    fn numbers_are_the_only_reactions_that_mean_anything() {
        assert_eq!(keycap(2), "2\u{fe0f}\u{20e3}");
        assert_eq!(number_of(&keycap(1)), Some(1));
        assert_eq!(number_of("9\u{20e3}"), Some(9), "Discord also names it without the picture mark");
        for other in ["", "2", "0\u{fe0f}\u{20e3}", "#\u{fe0f}\u{20e3}", "\u{1f44d}", "12\u{20e3}", "2\u{20e3}x", "\u{1f51f}"] {
            assert_eq!(number_of(other), None, "{other:?}");
        }
    }

    #[test]
    fn the_poll_is_plain_text_and_fits_one_message() {
        let dir = folder("text");
        let mut body = deploy_poll();
        body["question"] = json!("Ship it now? \u{1f680}\u{1f525} <:shipit:123456789012345678>");
        body["options"] = json!(["Yes \u{2705}", "No \u{274c}\u{fe0f}", "Ask me \u{1f9d1}\u{200d}\u{1f4bb} later"]);
        let Request::Poll(poll) = Poll::read(&request(&dir, 1, body.clone()), 30) else { panic!("not a poll") };
        let text = poll.text();
        assert_eq!(
            text,
            "**Decision needed** (poll k3f9)\nShip it now?\n\nBranch fix/login, 3 of 41 tests fail.\n\n1. Yes\n2. No\n3. Ask me later (default)\n\nReact with a number to choose. No answer in 30 minutes means option 3."
        );
        assert!(!text.chars().any(is_emoji) && !text.contains("<:"));
        // The longest poll there can be still goes out as one message, its context cut to what room there is.
        body["question"] = json!("q".repeat(2000));
        body["context"] = json!("c ".repeat(4000));
        body["options"] = json!((0..9).map(|_| "o".repeat(400)).collect::<Vec<_>>());
        let Request::Poll(long) = Poll::read(&request(&dir, 2, body), 30) else { panic!("not a poll") };
        assert!(u16len(&long.text()) <= MESSAGE_ROOM, "{}", u16len(&long.text()));
        assert!(long.text().contains("9. ooo") && long.text().ends_with("means option 3."));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn a_request_that_cannot_be_a_poll_is_refused() {
        let dir = folder("refused");
        let with = |key: &str, value: Value| {
            let mut body = deploy_poll();
            body[key] = value;
            Poll::read(&request(&dir, 7, body), 30)
        };
        assert!(matches!(with("question", json!("  \u{1f680} ")), Request::Refused(_)), "nothing but emoji is no question");
        assert!(matches!(with("options", json!(["only one"])), Request::Refused(_)));
        assert!(matches!(with("options", json!((0..10).map(|n| n.to_string()).collect::<Vec<_>>())), Request::Refused(_)));
        assert!(matches!(with("options", json!(["a", " "])), Request::Refused(_)));
        assert!(matches!(with("default", json!(0)), Request::Refused(_)));
        assert!(matches!(with("default", json!(4)), Request::Refused(_)));
        assert!(matches!(with("default", Value::Null), Request::Refused(_)));
        assert!(matches!(with("thread", json!("--project")), Request::Refused(_)), "never an option for the t3 tool");
        assert!(matches!(with("thread", json!("a b")), Request::Refused(_)));
        assert!(matches!(with("thread", json!("")), Request::Poll(p) if p.thread.is_empty()));
        assert!(matches!(with("minutes", Value::Null), Request::Poll(p) if p.minutes == 30));
        assert!(matches!(with("minutes", json!(100000)), Request::Poll(p) if p.minutes == 1440));
        assert!(matches!(with("id", json!("../x")), Request::Poll(p) if p.id == "7"));
        std::fs::write(dir.join("poll-8.json"), "{\"question\": \"cut sho").unwrap();
        assert!(matches!(Poll::read(&dir.join("poll-8.json"), 30), Request::Unreadable));
        let (polls, bad) = waiting(&dir, 30);
        assert_eq!((polls.len(), bad.len()), (1, 0), "a half-written file waits for the next look");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn only_the_owners_own_number_reaction_on_the_poll_counts() {
        let dir = folder("who");
        let poll = posted(&dir, 1, 1000);
        let two = keycap(2);
        let try_it = |event: Value| choose(&dir, &event, OWNER, BOT, 1010, 30);
        assert!(try_it(reaction(STRANGER, &two, "900")).is_none(), "somebody else");
        assert!(try_it(reaction(BOT, &two, "900")).is_none(), "the bridge's own button");
        let mut other_bot = reaction(OWNER, &two, "900");
        other_bot["member"] = json!({ "user": { "id": OWNER, "bot": true } });
        assert!(try_it(other_bot).is_none(), "anything marked a bot");
        assert!(try_it(reaction(OWNER, &two, "901")).is_none(), "another message");
        let mut elsewhere = reaction(OWNER, &two, "900");
        elsewhere["channel_id"] = json!("501");
        assert!(try_it(elsewhere).is_none(), "another channel");
        assert!(try_it(reaction(OWNER, "\u{1f44d}", "900")).is_none(), "not a number");
        assert!(try_it(reaction(OWNER, &keycap(4), "900")).is_none(), "a number the poll does not have");
        let mut custom = reaction(OWNER, &two, "900");
        custom["emoji"]["id"] = json!("123");
        assert!(try_it(custom).is_none(), "a server's own emoji named like a number");
        assert!(try_it(json!({ "user_id": OWNER })).is_none() && try_it(Value::Null).is_none(), "half an event");
        // The owner's account being the one the bridge is signed in as: its buttons are not choices.
        assert!(choose(&dir, &reaction(OWNER, &two, "900"), OWNER, OWNER, 1010, 30).is_none());
        assert!(choose(&dir, &reaction(OWNER, &two, "900"), "", BOT, 1010, 30).is_none(), "no owner set: nobody counts");
        let Request::Poll(still) = Poll::read(&poll.file, 30) else { panic!("gone") };
        assert_eq!(still.chosen, 0, "none of that chose anything");
        assert!(!dir.join("log.jsonl").exists());
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn the_first_choice_wins_and_goes_to_the_thread_with_the_question() {
        let dir = folder("first");
        let poll = posted(&dir, 1, 1000);
        let chosen = choose(&dir, &reaction(OWNER, &keycap(2), "900"), OWNER, BOT, 1010, 30).expect("the owner's reaction is the choice");
        assert_eq!((chosen.chosen, chosen.how.as_str(), chosen.decided), (2, "reaction", 1010));
        // A second tap, a change of mind and the time limit all come too late.
        assert!(choose(&dir, &reaction(OWNER, &keycap(1), "900"), OWNER, BOT, 1011, 30).is_none());
        assert!(choose(&dir, &reaction(OWNER, &keycap(2), "900"), OWNER, BOT, 1012, 30).is_none());
        assert!(decide(&poll.file, 3, "timeout", 9999, 30).is_none());
        let Request::Poll(kept) = Poll::read(&poll.file, 30) else { panic!("gone") };
        assert_eq!((kept.chosen, kept.how.as_str(), kept.decided), (2, "reaction", 1010));
        assert!(!kept.due(99999), "a decided poll never times out");
        assert_eq!(
            chosen.thread_message(),
            "Discord poll k3f9: the owner chose option 2 by reacting in Discord.\n\nQuestion: The migration failed on staging. What now?\nContext: Branch fix/login, 3 of 41 tests fail.\nOptions:\n1. Roll back\n2. Retry once\n3. Leave it for tonight (default)\nChosen: 2. Retry once\n\nCarry on with this choice. There is no need to ask again."
        );
        assert_eq!(chosen.note(Some(true)), "Poll k3f9: you chose 2. Retry once. Sent to the thread.");
        assert_eq!(chosen.note(Some(false)), "Poll k3f9: you chose 2. Retry once. I could not reach the T3 Code thread yet and will keep trying.");
        let log = std::fs::read_to_string(dir.join("log.jsonl")).unwrap();
        let lines: Vec<Value> = log.lines().map(|l| serde_json::from_str(l).unwrap()).collect();
        assert_eq!(lines.len(), 1, "one choice, one line");
        assert_eq!(lines[0], json!({ "at": 1010, "event": "chosen", "poll": "k3f9", "question": "The migration failed on staging. What now?", "thread": "thread-abc123", "chosen": 2, "option": "Retry once", "how": "reaction" }));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn no_answer_in_time_means_the_default_and_says_so() {
        let dir = folder("timeout");
        let poll = posted(&dir, 1, 1000);
        assert!(!poll.due(1000 + 30 * 60 - 1));
        assert!(poll.due(1000 + 30 * 60));
        let unposted = request(&dir, 2, deploy_poll());
        let Request::Poll(waits) = Poll::read(&unposted, 30) else { panic!("not a poll") };
        assert!(!waits.due(u64::MAX / 2), "the time limit runs from when the owner could see it");
        assert!(decide(&unposted, 3, "timeout", 5000, 30).is_none());
        let late = decide(&poll.file, poll.default, "timeout", 2800, 30).expect("the default is chosen");
        assert_eq!((late.chosen, late.how.as_str()), (3, "timeout"));
        assert_eq!(late.note(Some(true)), "Poll k3f9: no answer in 30 minutes, so I went with the default, 3. Leave it for tonight. Sent to the thread.");
        assert_eq!(late.note(None), "Poll k3f9: no answer in 30 minutes, so I went with the default, 3. Leave it for tonight. Noted.");
        assert!(late.thread_message().starts_with("Discord poll k3f9: the owner did not react within 30 minutes, so the default option applies.\n"));
        assert!(late.thread_message().contains("\nChosen: 3. Leave it for tonight\n"));
        // The owner taps after all: too late, the thread was already told.
        assert!(choose(&dir, &reaction(OWNER, &keycap(1), "900"), OWNER, BOT, 2801, 30).is_none());
        let log = std::fs::read_to_string(dir.join("log.jsonl")).unwrap();
        assert!(log.contains("\"event\":\"timeout\"") && log.contains("\"chosen\":3") && log.lines().count() == 1);
        let _ = std::fs::remove_dir_all(&dir);
    }

    /// A poll for something a T3 Code thread waits on, as app/t3_polls.py queues it, once posted.
    fn request_poll(dir: &Path, number: u64, multi: bool) -> Poll {
        let file = request(dir, number, json!({
            "id": "ab12cd", "question": "Which checks should the card show?", "context": "\"Status card\" in NewsMap asks (question 1 of 3)",
            "options": ["Uptime", "Latency", "Certificates"], "default": 0, "thread": "mcp:98565df4", "ref": "dd390e", "key": "q-checks", "multi": multi,
        }));
        assert!(set(&file, &[("message", json!("900")), ("channel", json!("500")), ("posted", json!(1000)), ("buttons", json!(3))]));
        let Request::Poll(poll) = Poll::read(&file, 30) else { panic!("not a poll") };
        *poll
    }

    fn answer_left(dir: &Path, number: u64) -> Value {
        serde_json::from_str(&std::fs::read_to_string(dir.join("answers").join(format!("answer-{number}.json"))).unwrap()).unwrap()
    }

    #[test]
    fn a_poll_for_a_waiting_request_has_no_default_and_never_times_out() {
        let dir = folder("request");
        let poll = request_poll(&dir, 1, false);
        assert_eq!((poll.request.as_str(), poll.key.as_str(), poll.default, poll.multi), ("dd390e", "q-checks", 0, false));
        assert!(!poll.due(u64::MAX / 2), "nothing is ever answered for the owner");
        assert_eq!(
            poll.text(),
            "**Decision needed** (poll ab12cd)\nWhich checks should the card show?\n\n\"Status card\" in NewsMap asks (question 1 of 3)\n\n1. Uptime\n2. Latency\n3. Certificates\n\nReact with a number to choose."
        );
        assert_eq!(poll.buttons_wanted(), 3);
        // Only such a poll may go without a default, and its ref must look like one.
        let mut plain_one = deploy_poll();
        plain_one["default"] = json!(0);
        assert!(matches!(Poll::read(&request(&dir, 2, plain_one), 30), Request::Refused(_)));
        let mut odd = deploy_poll();
        odd["ref"] = json!("../../x");
        assert!(matches!(Poll::read(&request(&dir, 3, odd), 30), Request::Refused(_)));
        let mut wrong = deploy_poll();
        wrong["ref"] = json!("dd390e");
        wrong["default"] = json!(7);
        assert!(matches!(Poll::read(&request(&dir, 4, wrong), 30), Request::Refused(_)), "a default that is no option is still refused");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn the_choice_of_a_request_poll_is_left_for_nova() {
        let dir = folder("handed");
        request_poll(&dir, 41, false);
        let chosen = choose(&dir, &reaction(OWNER, &keycap(2), "900"), OWNER, BOT, 1010, 30).expect("the owner's reaction is the choice");
        assert_eq!((chosen.chosen, chosen.chosen_all()), (2, vec![2]));
        assert!(hand_over(&chosen, 1011));
        assert_eq!(
            answer_left(&dir, 41),
            json!({ "poll": "ab12cd", "ref": "dd390e", "key": "q-checks", "thread": "mcp:98565df4", "picks": [2], "options": ["Latency"], "how": "reaction", "at": 1011 })
        );
        assert!(hand_over(&chosen, 1011), "leaving it twice changes nothing");
        assert_eq!(std::fs::read_dir(dir.join("answers")).unwrap().count(), 1);
        let log = std::fs::read_to_string(dir.join("log.jsonl")).unwrap();
        assert!(log.contains("\"ref\":\"dd390e\"") && log.lines().count() == 1);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn several_options_are_ticked_and_the_check_mark_sends_them() {
        let dir = folder("multi");
        let poll = request_poll(&dir, 5, true);
        assert_eq!(poll.buttons_wanted(), 4);
        assert_eq!((poll.button(3), poll.button(4)), (keycap(3), DONE.to_string()));
        assert!(poll.text().ends_with("\n\nReact with every number that applies, then with the check mark to send."));
        let tap = |emoji: &str, at: u64| choose(&dir, &reaction(OWNER, emoji, "900"), OWNER, BOT, at, 30);
        assert!(tap(DONE, 1001).is_none(), "nothing ticked, nothing to send");
        assert!(tap(&keycap(3), 1002).is_none(), "a number only ticks");
        assert!(tap(&keycap(1), 1003).is_none());
        assert!(tap(&keycap(1), 1004).is_none(), "twice is once");
        assert!(tap(&keycap(2), 1005).is_none());
        assert!(tap(&keycap(7), 1006).is_none(), "a number it does not have");
        assert!(choose(&dir, &reaction(STRANGER, DONE, "900"), OWNER, BOT, 1007, 30).is_none(), "nobody else sends it");
        // A change of mind before sending: the reaction is taken away again.
        assert!(!unchoose(&dir, &reaction(STRANGER, &keycap(2), "900"), OWNER, BOT, 30));
        assert!(!unchoose(&dir, &reaction(OWNER, DONE, "900"), OWNER, BOT, 30));
        assert!(unchoose(&dir, &reaction(OWNER, &keycap(2), "900"), OWNER, BOT, 30));
        assert!(!unchoose(&dir, &reaction(OWNER, &keycap(2), "900"), OWNER, BOT, 30), "it was unticked already");
        let Request::Poll(ticked) = Poll::read(&poll.file, 30) else { panic!("gone") };
        assert_eq!((ticked.chosen, ticked.picks.clone()), (0, vec![1, 3]));
        let sent = tap("\u{2705}\u{fe0f}", 1010).expect("the check mark sends what is ticked");
        assert_eq!((sent.chosen, sent.chosen_all(), sent.how.as_str()), (1, vec![1, 3], "reaction"));
        assert!(tap(&keycap(2), 1011).is_none() && tap(DONE, 1012).is_none(), "sent is sent");
        assert!(!unchoose(&dir, &reaction(OWNER, &keycap(1), "900"), OWNER, BOT, 30), "and cannot be unticked after");
        assert!(hand_over(&sent, 1013));
        let answer = answer_left(&dir, 5);
        assert_eq!((answer["picks"].clone(), answer["options"].clone()), (json!([1, 3]), json!(["Uptime", "Certificates"])));
        assert_eq!(sent.note(None), "Poll ab12cd: you chose 1. Uptime; 3. Certificates. Noted.");
        // A poll with one choice takes no check mark and no second number.
        let single = request_poll(&dir, 6, false);
        assert!(set(&single.file, &[("message", json!("901"))]));
        assert!(choose(&dir, &reaction(OWNER, DONE, "901"), OWNER, BOT, 1020, 30).is_none());
        assert!(decide_all(&single.file, &[1, 2], "reaction", 1021, 30).is_none());
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn a_withdrawn_poll_takes_no_choice_and_is_cleared_with_its_note() {
        let dir = folder("withdrawn");
        let poll = request_poll(&dir, 9, false);
        assert!(!withdrawn(&poll));
        std::fs::write(dir.join("poll-9.withdrawn"), "").unwrap();
        std::fs::write(dir.join("poll-77.withdrawn"), "").unwrap();
        assert!(withdrawn(&poll));
        assert!(choose(&dir, &reaction(OWNER, &keycap(1), "900"), OWNER, BOT, 1010, 30).is_none(), "its request is gone");
        assert_eq!(waiting(&dir, 30).0.len(), 1, "the note is not taken for a request");
        sweep_withdrawn(&dir);
        assert!(!dir.join("poll-77.withdrawn").exists() && dir.join("poll-9.withdrawn").exists(), "only a note without its poll is swept");
        clear(&poll).unwrap();
        assert!(!poll.file.exists() && !dir.join("poll-9.withdrawn").exists());
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn the_log_stays_small_and_the_launcher_is_read() {
        let dir = folder("log");
        let poll = posted(&dir, 1, 1000);
        for n in 0..LOG_KEEP as u64 + 150 {
            record(&dir, "asked", &poll, n);
        }
        let log = std::fs::read_to_string(dir.join("log.jsonl")).unwrap();
        assert!(log.lines().count() <= LOG_KEEP + 100);
        assert!(log.lines().last().unwrap().contains(&format!("\"at\":{}", LOG_KEEP + 149)), "the newest is kept");
        let _ = std::fs::remove_dir_all(&dir);
        let launcher = "@echo off\r\nset ELECTRON_RUN_AS_NODE=1\r\n\"C:\\Apps\\T3 Code\\T3 Code.exe\" \"C:\\Apps\\T3 Code\\resources\\cli\\bin.mjs\" %*\r\n";
        assert_eq!(t3_command(launcher), Some(("C:\\Apps\\T3 Code\\T3 Code.exe".to_string(), "C:\\Apps\\T3 Code\\resources\\cli\\bin.mjs".to_string())));
        assert_eq!(t3_command("@echo off\r\nnode cli.js %*"), None);
    }
}
