//! What the owner is told on Discord, and when. The same rules, words and state file as app/phone_alerts.py and
//! app/bridge_watch.py; tests/test_monitor_parity.py runs both over the same timelines.
use std::collections::HashMap;
use std::path::{Path, PathBuf};

use serde_json::{json, Map, Value};

use crate::kit::{float, listed, options, read_json, round, setting, text, truthy, write_json};
use crate::trends::{self, Trends};

const GROUP: usize = 3; // this many going down in one look is one outage, told as one

pub fn defaults() -> Value {
    let mut d = json!({
        "enabled": true, "after_seconds": 60, "skip": [], "critical": ["auth", "nova", "newsmap"],
        "quiet_hours": "", "max_per_hour": 6, "repairs": true, "heartbeat_url": "", "heartbeat_seconds": 60,
        "startup_grace_seconds": 90
    });
    for (k, v) in trends::defaults().as_object().unwrap() {
        d[k.as_str()] = v.clone();
    }
    d
}

fn rank(fault: &str) -> u8 {
    match fault {
        "unhealthy" => 1,
        "down" => 2,
        _ => 0,
    }
}

fn clock(t: &str) -> Option<i64> {
    let (h, m) = t.trim().split_once(':')?;
    let (h, m) = (h.trim().parse::<i64>().ok()?, m.trim().parse::<i64>().ok()?);
    ((0..24).contains(&h) && (0..60).contains(&m)).then_some(h * 60 + m)
}

/// Whether a minute of the day lies in "HH:MM-HH:MM"; false when that is unset or unreadable.
pub fn in_quiet(spec: Option<&Value>, minute: i64) -> bool {
    let Some((start, end)) = spec.and_then(Value::as_str).and_then(|s| s.split_once('-')) else { return false };
    match (clock(start), clock(end)) {
        (Some(s), Some(e)) if s != e => {
            if s < e {
                s <= minute && minute < e
            } else {
                minute >= s || minute < e
            }
        }
        _ => false,
    }
}

/// "down", "unhealthy" or "" (fine, or nothing to say about it).
pub fn fault_of(app: &Value) -> &'static str {
    match text(app, "status") {
        "up" | "unknown" => "",
        _ if matches!(text(app, "fault"), "unconfigured" | "recovering" | "idle") => "",
        "degraded" => "unhealthy",
        _ => "down",
    }
}

pub fn span(seconds: f64) -> String {
    let s = (seconds as i64).max(0);
    if s < 90 {
        return format!("{s}s");
    }
    let m = round(s as f64 / 60.0);
    if m < 90 {
        return format!("{m}m");
    }
    if m % 60 == 0 { format!("{}h", m / 60) } else { format!("{}h {}m", m / 60, m % 60) }
}

struct Track {
    fault: String,
    since: f64,
    fault_since: f64,
    told: String, // the worst fault told, "" for none
    name: String,
}

/// Queues one message; false when it could not be written.
pub type Send = Box<dyn FnMut(&str, &str) -> bool + std::marker::Send>;

pub struct Alerter {
    opt: Value,
    path: Option<PathBuf>,
    send: Send,
    boot: f64,
    /// The time and the minute of the local day of the look under way.
    pub now: f64,
    pub minute: i64,
    track: Vec<(String, Track)>, // in the order the trouble began
    sent: HashMap<String, Vec<f64>>,
    muted: Vec<(String, f64)>,
    settled: Vec<(String, (String, f64))>,
    held: Vec<String>,
    unsent: Vec<(String, String)>,
    pinged: f64,
    pub bridge: Option<BridgeWatch>,
    trends: Trends,
}

fn get<'a, T>(list: &'a [(String, T)], id: &str) -> Option<&'a T> {
    list.iter().find(|(i, _)| i == id).map(|(_, v)| v)
}

fn put<T>(list: &mut Vec<(String, T)>, id: &str, value: T) {
    match list.iter_mut().find(|(i, _)| i == id) {
        Some(known) => known.1 = value,
        None => list.push((id.to_string(), value)),
    }
}

fn drop_id<T>(list: &mut Vec<(String, T)>, id: &str) -> Option<T> {
    list.iter().position(|(i, _)| i == id).map(|at| list.remove(at).1)
}

impl Alerter {
    pub fn new(cfg: &Value, path: Option<PathBuf>, now: f64, bridge: Option<BridgeWatch>, send: Send) -> Alerter {
        let opt = options(defaults(), cfg.get("phone_alerts"));
        let mut a = Alerter {
            trends: Trends::new(&opt), opt, path, send, boot: now, now, minute: 0, track: Vec::new(), sent: HashMap::new(),
            muted: Vec::new(), settled: Vec::new(), held: Vec::new(), unsent: Vec::new(), pinged: 0.0, bridge,
        };
        a.load();
        a
    }

    /// New settings from config.json; what was told and held stays.
    pub fn set(&mut self, cfg: &Value) {
        self.opt = options(defaults(), cfg.get("phone_alerts"));
        self.trends.set(&self.opt);
    }

    fn num(&self, key: &str, low: f64) -> f64 {
        setting(&self.opt, &defaults(), key, low)
    }

    pub fn enabled(&self) -> bool {
        self.opt.get("enabled") != Some(&Value::Bool(false))
    }

    // ---- state ----
    fn load(&mut self) {
        let Some(saved) = self.path.as_deref().and_then(read_json) else { return };
        let empty = Map::new();
        for (id, t) in saved.get("told").and_then(Value::as_object).unwrap_or(&empty) {
            if !t.get("told").is_some_and(truthy) {
                continue;
            }
            let fault = match text(t, "fault") { "" => "down", f => f }.to_string();
            let since = float(t.get("since")).unwrap_or(0.0);
            // true in files from before 2026-12-24
            let told = t["told"].as_str().filter(|s| rank(s) > 0).map_or(fault.clone(), str::to_string);
            let fault_since = float(t.get("fault_since")).filter(|f| *f != 0.0).unwrap_or(since);
            let name = match text(t, "name") { "" => id.as_str(), n => n }.to_string();
            put(&mut self.track, id, Track { fault, since, fault_since, told, name });
        }
        let texts = |v: Option<&Value>| -> Vec<String> {
            v.and_then(Value::as_array).map_or(Vec::new(), |a| a.iter().filter_map(|x| x.as_str().map(str::to_string)).collect())
        };
        self.held = texts(saved.get("held"));
        for pair in saved.get("unsent").and_then(Value::as_array).into_iter().flatten() {
            if let [t, k] = &texts(Some(pair))[..] {
                self.unsent.push((t.clone(), k.clone()));
            }
        }
        for (id, until) in saved.get("muted").and_then(Value::as_object).unwrap_or(&empty) {
            if let Some(until) = float(Some(until)) {
                put(&mut self.muted, id, until);
            }
        }
        for (id, s) in saved.get("settled").and_then(Value::as_object).unwrap_or(&empty) {
            if let Some(since) = float(s.get("since")) {
                put(&mut self.settled, id, (text(s, "name").to_string(), since));
            }
        }
        self.trim();
        if let Some(b) = &mut self.bridge {
            b.told = saved.get("backup_bridge") == Some(&Value::Bool(true));
        }
    }

    fn trim(&mut self) {
        let extra = self.held.len().saturating_sub(50);
        self.held.drain(..extra);
        let extra = self.unsent.len().saturating_sub(50);
        self.unsent.drain(..extra);
    }

    pub fn state(&self) -> Value {
        let told: Map<String, Value> = self.track.iter().filter(|(_, t)| !t.told.is_empty()).map(|(i, t)| {
            (i.clone(), json!({"fault": t.fault, "since": t.since, "fault_since": t.fault_since, "told": t.told, "name": t.name}))
        }).collect();
        let last = |n: usize| n.saturating_sub(50);
        json!({
            "told": told,
            "held": &self.held[last(self.held.len())..],
            "unsent": self.unsent[last(self.unsent.len())..].iter().map(|(t, k)| json!([t, k])).collect::<Vec<_>>(),
            "muted": self.muted.iter().map(|(i, t)| (i.clone(), json!(t))).collect::<Map<_, _>>(),
            "settled": self.settled.iter().map(|(i, (n, s))| (i.clone(), json!({"name": n, "since": s}))).collect::<Map<_, _>>(),
            "backup_bridge": self.bridge.as_ref().is_some_and(|b| b.told),
        })
    }

    fn save(&self) {
        if let Some(path) = &self.path {
            if let Err(e) = write_json(path, &self.state()) {
                crate::kit::log(&format!("[phone alerts] state not saved: {}", e.kind()));
            }
        }
    }

    // ---- deciding ----
    fn quiet(&self) -> bool {
        in_quiet(self.opt.get("quiet_hours"), self.minute)
    }

    /// The flap limit: false once a service has had its share of messages this hour.
    fn allowed(&mut self, id: &str) -> bool {
        if get(&self.muted, id).is_some_and(|until| *until > self.now) {
            return false;
        }
        let (now, most) = (self.now, self.num("max_per_hour", 1.0));
        let recent = self.sent.entry(id.to_string()).or_default();
        recent.retain(|t| now - t < 3600.0);
        (recent.len() as f64) < most
    }

    /// One look at every service. Returns the lines sent (or held), for the tests.
    pub fn observe(&mut self, apps: &[Value], no_alert: &dyn Fn(&str) -> bool) -> Vec<String> {
        if !self.enabled() {
            return Vec::new();
        }
        let now = self.now;
        let skip = self.opt.get("skip").cloned();
        let skipped = |id: &str| listed(skip.as_ref(), id) || no_alert(id);
        let (mut down, mut up) = (Vec::new(), Vec::new());
        let mut changed = false;
        let late = now - self.boot < self.num("startup_grace_seconds", 0.0);
        let over: Vec<String> = self.muted.iter().filter(|(_, until)| *until <= now).map(|(i, _)| i.clone()).collect();
        for id in over {
            drop_id(&mut self.muted, &id);
            self.sent.remove(&id);
            changed = true;
        }
        let after = self.num("after_seconds", 0.0);
        for app in apps {
            let id = text(app, "id");
            if skipped(id) {
                drop_id(&mut self.settled, id);
                changed |= drop_id(&mut self.track, id).is_some();
                continue;
            }
            let fault = fault_of(app);
            let name = match text(app, "name") { "" => id, n => n }.to_string();
            if !fault.is_empty() {
                if get(&self.track, id).is_none() {
                    put(&mut self.track, id, Track { fault: fault.into(), since: now, fault_since: now, told: String::new(), name: name.clone() });
                }
                let track = &mut self.track.iter_mut().find(|(i, _)| i == id).unwrap().1;
                if track.fault != fault {
                    (track.fault, track.fault_since) = (fault.into(), now);
                }
                // A first message waits for the trouble to last, a second one for the worse state to last.
                let since = if track.told.is_empty() { track.since } else { track.fault_since };
                let worse = rank(fault) > rank(&track.told);
                let again = !track.told.is_empty();
                if worse && !late && now - since >= after && self.allowed(id) {
                    down.push((id.to_string(), name, format!("{}{fault}", if again { "now " } else { "" }), now - since));
                    self.track.iter_mut().find(|(i, _)| i == id).unwrap().1.told = fault.into();
                    changed = true;
                    drop_id(&mut self.settled, id);
                }
            } else if let Some(track) = drop_id(&mut self.track, id) {
                changed = true;
                let muted = get(&self.muted, id).is_some_and(|until| *until > now);
                if muted || (get(&self.settled, id).is_some() && track.told.is_empty()) {
                    put(&mut self.settled, id, (name, now));
                } else if !track.told.is_empty() {
                    up.push((name, now - track.since));
                }
            } else if get(&self.muted, id).is_none() && get(&self.settled, id).is_some_and(|s| now - s.1 >= after) {
                let (_, since) = drop_id(&mut self.settled, id).unwrap();
                changed = true;
                up.push((name, since - now)); // negative: up for that long already
            }
        }
        let mut lines = self.compose(&down, &up);
        if changed && lines.is_empty() {
            self.save(); // with lines, deliver has saved them together with what is told by now
        }
        let trend = self.trends.observe(now, apps, &skipped);
        self.deliver(&trend, false, "trend");
        let route = self.bridge.as_mut().map_or(Vec::new(), |b| b.observe(now));
        self.deliver(&route, false, "bridge");
        lines.extend(trend);
        lines.extend(route);
        lines
    }

    fn compose(&mut self, down: &[(String, String, String, f64)], up: &[(String, f64)]) -> Vec<String> {
        let mut lines = Vec::new();
        let mut urgent = false;
        for (id, ..) in down {
            self.sent.entry(id.clone()).or_default().push(self.now);
        }
        if down.len() >= GROUP {
            let names: Vec<&str> = down.iter().map(|d| d.1.as_str()).collect();
            lines.push(format!("**{} services down at once:** {}. Likely the PC, its network, the tunnel or the auth gateway \
                                rather than each app.", down.len(), names.join(", ")));
            urgent = true;
        } else {
            for (id, name, fault, lasted) in down {
                lines.push(format!("**{name} is {fault}** (for {})", span(*lasted)));
                urgent |= listed(self.opt.get("critical"), id);
                if self.sent[id].len() as f64 >= self.num("max_per_hour", 1.0) {
                    put(&mut self.muted, id, self.now + 3600.0);
                    lines.push(format!("**{name} keeps going up and down.** No more messages about it for an hour, then how it stands."));
                }
            }
        }
        for (name, lasted) in up {
            lines.push(if *lasted >= 0.0 {
                format!("**{name} is back up** after {}", span(*lasted))
            } else {
                format!("**{name} has settled:** up for {} without a break", span(-lasted))
            });
        }
        self.deliver(&lines, urgent, "alert");
        lines
    }

    pub fn deliver(&mut self, lines: &[String], urgent: bool, kind: &str) {
        if lines.is_empty() {
            return;
        }
        if self.quiet() && !urgent {
            let stamp = format!("<t:{}:t>", self.now as i64);
            self.held.extend(lines.iter().map(|l| format!("{stamp} {l}")));
            self.save();
            return;
        }
        let mut message = lines.join("\n");
        if !self.held.is_empty() && !self.quiet() {
            message = format!("{}\n\n{message}", self.flush());
        }
        self.post(&message, kind);
    }

    /// Queue one message. It is saved first, in one write with the state that calls it told, and taken out once queued:
    /// dying in between repeats it at worst, and never loses it. One that could not be queued (disk full, folder
    /// locked) waits for tick.
    fn post(&mut self, message: &str, kind: &str) {
        self.unsent.push((message.to_string(), kind.to_string()));
        self.save();
        if (self.send)(message, kind) {
            self.unsent.pop();
            self.save();
        }
    }

    fn flush(&mut self) -> String {
        let held = std::mem::take(&mut self.held); // saved by post, together with the message they are now in
        let first = held.len().saturating_sub(25);
        let more = if first > 0 { format!("\n(and {first} earlier)") } else { String::new() };
        format!("**While quiet hours were on:**\n{}{more}", held[first..].join("\n"))
    }

    /// Every look: what could not be queued before, and the quiet-hours digest once they are over.
    pub fn tick(&mut self) {
        if !self.enabled() {
            return;
        }
        if !self.unsent.is_empty() {
            let send = &mut self.send;
            self.unsent.retain(|(message, kind)| !send(message, kind));
            self.save();
        }
        if !self.held.is_empty() && !self.quiet() {
            let digest = self.flush();
            self.post(&digest, "digest");
        }
    }

    pub fn repair_event(&mut self, kind: &str, job: &Value, words: &str) {
        if !self.enabled() || self.opt.get("repairs") == Some(&Value::Bool(false)) {
            return;
        }
        let name = [text(job, "name"), text(job, "service"), "a service"].into_iter().find(|n| !n.is_empty()).unwrap();
        let id = text(job, "id");
        let mut line = match kind {
            "dispatched" => format!("**Repair started: {name}.** A repair agent was sent to T3 Code (job {id})."),
            "fixed" => format!("**Repaired: {name}** (job {id})."),
            _ => format!("**Repair failed: {name}** (job {id}). {words}"),
        };
        let summary = text(job, "summary").split_whitespace().collect::<Vec<_>>().join(" ");
        if !text(job, "summary").is_empty() && kind != "dispatched" {
            let dots = if summary.chars().count() > 600 { "..." } else { "" };
            line += &format!("\n> {}{dots}", crate::kit::cut(&summary, 600));
        }
        let urgent = listed(self.opt.get("critical"), text(job, "service"));
        self.deliver(&[line], urgent, "repair");
    }

    // ---- heartbeat ----
    /// The outside watcher's address when a ping is due. None while no alert can get out: then it should speak up.
    pub fn heartbeat_due(&mut self) -> Option<String> {
        let url = text(&self.opt, "heartbeat_url").trim().to_string();
        let every = self.num("heartbeat_seconds", 15.0);
        if !self.enabled() || !url.starts_with("https://") || self.now - self.pinged < every {
            return None;
        }
        if self.bridge.as_ref().is_some_and(|b| b.blocked(self.now)) {
            return None;
        }
        self.pinged = self.now;
        Some(url)
    }
}

// ---- the outbox (app/discord_outbox.py) --------------------------------------------------------------------

const MAX_CHARS: usize = 3800;
const MAX_WAITING: usize = 200;

/// data/discord/outbox/msg-<ms><3 digits>.json, posted by the Discord bridge in number order.
pub fn outbox_post(folder: &Path, message: &str, kind: &str) -> bool {
    use std::sync::atomic::{AtomicU64, Ordering};
    static SEQ: AtomicU64 = AtomicU64::new(0);
    let mut message = message.trim().to_string();
    if message.is_empty() {
        return true; // nothing to say is not a failure
    }
    if message.chars().count() > MAX_CHARS {
        message = format!("{}\n... (cut short)", crate::kit::cut(&message, MAX_CHARS - 20).trim_end());
    }
    let number = format!("{}{:03}", (crate::kit::now() * 1000.0) as u64, SEQ.fetch_add(1, Ordering::Relaxed) % 1000);
    let body = json!({"text": message, "kind": kind, "at": crate::kit::now()});
    if let Err(e) = write_json(&folder.join(format!("msg-{number}.json")), &body) {
        crate::kit::log(&format!("[discord outbox] could not queue a message: {}", e.kind()));
        return false;
    }
    let mut waiting = outbox_numbers(folder);
    waiting.sort_unstable();
    for old in &waiting[..waiting.len().saturating_sub(MAX_WAITING)] {
        let _ = std::fs::remove_file(folder.join(format!("msg-{old}.json")));
    }
    true
}

fn outbox_numbers(folder: &Path) -> Vec<u64> {
    std::fs::read_dir(folder).into_iter().flatten().flatten()
        .filter_map(|e| e.file_name().to_str()?.strip_prefix("msg-")?.strip_suffix(".json")?.parse().ok())
        .collect()
}

// ---- which Discord bridge runs (app/bridge_watch.py) -------------------------------------------------------

const LOOK_EVERY: f64 = 60.0;
const SETTLED: f64 = 120.0;
const STUCK: f64 = 300.0;

pub struct BridgeWatch {
    outbox: PathBuf,
    look: Box<dyn FnMut() -> &'static str + std::marker::Send>,
    kind: &'static str,
    since: f64,
    looked: Option<f64>,
    pub told: bool,
}

/// "full", "fallback", "none", or "unknown" when it cannot be told.
pub fn running_bridge() -> &'static str {
    let base = std::env::var_os("LOCALAPPDATA").map(PathBuf::from).unwrap_or_default();
    let pid = match std::fs::read_to_string(base.join("waifu/discord-bridge/bridge.pid")) {
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return "none",
        Err(_) => return "unknown",
        Ok(t) => t.trim().parse::<u32>(),
    };
    let Ok(pid) = pid else { return "unknown" };
    let all = crate::win::processes();
    if all.is_empty() {
        return "unknown";
    }
    match all.iter().find(|p| p.pid == pid).map(|p| p.exe.as_str()) {
        Some(exe) if exe.starts_with("nova-bridge") => "full",
        Some(exe) if exe.starts_with("node") => "fallback",
        _ => "none",
    }
}

impl BridgeWatch {
    pub fn new(outbox: PathBuf, look: Box<dyn FnMut() -> &'static str + std::marker::Send>) -> BridgeWatch {
        BridgeWatch { outbox, look, kind: "unknown", since: 0.0, looked: None, told: false }
    }

    fn observe(&mut self, now: f64) -> Vec<String> {
        if self.looked.is_some_and(|at| now - at < LOOK_EVERY) {
            return Vec::new();
        }
        self.looked = Some(now);
        let kind = (self.look)();
        if kind != self.kind {
            (self.kind, self.since) = (kind, now);
        }
        if kind == "fallback" && !self.told && now - self.since >= SETTLED {
            self.told = true;
            return vec!["**Nova is on her backup Discord bridge.** The full one is missing or will not start. Messages still \
                         arrive; polls do not, so questions come as messages to reply to.".to_string()];
        }
        if kind == "full" && self.told {
            self.told = false;
            return vec!["**The full Discord bridge is back.** Polls work again.".to_string()];
        }
        Vec::new()
    }

    fn blocked(&self, now: f64) -> bool {
        let oldest = outbox_numbers(&self.outbox).into_iter().min().map_or(0.0, |n| now - n as f64 / 1e6);
        (self.kind == "none" && now - self.since >= STUCK) || oldest >= STUCK
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// What is on disk at the moment a message is queued already holds that message: dying there loses nothing.
    #[test]
    fn a_message_is_on_disk_before_it_is_queued() {
        let path = std::env::temp_dir().join(format!("nova-monitor-alerts-{}.json", crate::kit::token_hex(4)));
        let seen: std::sync::Arc<std::sync::Mutex<Vec<Value>>> = Default::default();
        let (own, file) = (seen.clone(), path.clone());
        let send: Send = Box::new(move |_, _| {
            own.lock().unwrap().push(read_json(&file).unwrap_or(Value::Null));
            true
        });
        let mut a = Alerter::new(&json!({"phone_alerts": {"after_seconds": 0, "startup_grace_seconds": 0}}), Some(path.clone()), 1e6, None, send);
        a.minute = 720;
        for (n, status) in ["down", "up"].iter().enumerate() {
            a.now = 1e6 + 15.0 * n as f64;
            a.observe(&[json!({"id": "music", "name": "Music", "status": status})], &|_| false);
        }
        let after = read_json(&path).unwrap();
        let _ = std::fs::remove_file(path);
        let seen = seen.lock().unwrap();
        assert!(seen[0]["unsent"][0][0].as_str().unwrap().contains("Music is down") && seen[0]["told"]["music"]["told"] == "down");
        assert!(seen[1]["unsent"][0][0].as_str().unwrap().contains("back up") && seen[1]["told"] == json!({}));
        assert_eq!(after["unsent"], json!([]));
    }
}
