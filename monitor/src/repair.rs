//! When a service that stays broken gets a repair job in T3 Code, and how that job ended. The rules, words and state
//! file of app/repair.py. What talks to T3 Code (writing the brief, starting the thread, reading its last message)
//! stays in Python: this module only says what is to be done (`Action`) and is told how it went.
use std::collections::HashMap;
use std::path::PathBuf;

use serde_json::{json, Map, Value};

use crate::alerts::fault_of;
use crate::kit::{float, listed, options, read_json, round, setting, text, truthy, write_json};
use crate::win::Scan;

const KEEP: usize = 60; // jobs and events remembered
const POLL_SECONDS: f64 = 30.0;
const VERIFY_CHECKS: u32 = 2; // passing checks in a row that count as fixed
const DONE: [&str; 5] = ["completed", "interrupted", "failed", "cancelled", "rolled_back"];

fn defaults() -> Value {
    json!({"enabled": false, "checks": 4, "unhealthy_checks": 20, "cooldown_minutes": 60, "max_jobs": 2, "max_per_day": 3,
           "job_timeout_minutes": 120, "startup_grace_seconds": 180, "verify_minutes": 5, "log_lines": 40})
}

fn label(fault: &str) -> &str {
    match fault {
        "down" => "down",
        "disconnected" => "running but not connected or not responding",
        "unhealthy" => "responding but reporting itself unhealthy",
        other => other,
    }
}

fn is_open(job: &Value) -> bool {
    matches!(text(job, "status"), "starting" | "working" | "waiting" | "verifying")
}

fn started(job: &Value) -> f64 {
    float(job.get("started")).unwrap_or(0.0)
}

/// What has to be done outside this module; the answer comes back through `dispatched` or `polled`.
pub enum Action {
    /// Start a T3 Code thread for this job. The payload is what the brief is written from.
    Dispatch { job: String, payload: Value },
    /// Ask how these threads are doing.
    Poll { threads: Vec<String> },
}

#[derive(Default)]
struct Track {
    fault: Option<&'static str>,
    streak: u32,
    since: f64,
    up: u32,
    hold: Option<String>,
}

pub struct Repairer {
    opt: Value,
    path: Option<PathBuf>,
    /// A shadow decides as usual, but the job it would send is closed at once and nothing is started.
    pub shadow: bool,
    pub now: f64,
    boot: f64,
    loaded: bool,
    cut_off: Vec<String>,
    polled: f64,
    track: HashMap<String, Track>,
    jobs: Vec<Value>,
    events: Vec<Value>,
    paused: bool,
    paused_services: Map<String, Value>,
    pub new_id: Box<dyn FnMut(usize) -> String + Send>,
    /// Events for the phone alerts since they were last taken: (kind, job, words).
    pub news: Vec<(String, Value, String)>,
    pub actions: Vec<Action>,
}

/// The fault state of one check result, or None when there is nothing to repair.
fn classify(app: &Value, alive: bool) -> Option<&'static str> {
    let fault = text(app, "fault");
    if text(app, "status") == "up" || matches!(fault, "unconfigured" | "recovering" | "idle") {
        return None;
    }
    if text(app, "status") == "degraded" {
        return Some(match fault {
            "down" => "down",
            "disconnected" => "disconnected",
            _ => "unhealthy",
        });
    }
    Some(if alive { "disconnected" } else { "down" })
}

fn url_port(url: &str) -> Option<u64> {
    let rest = url.split_once("://")?.1;
    rest.split(['/', '?', '#']).next()?.rsplit_once(':')?.1.parse().ok()
}

fn service_ports(service: &Value, app: &Value) -> Vec<u16> {
    let given = app.get("ports").and_then(Value::as_array).cloned().unwrap_or_default();
    let mut ports = Vec::new();
    for port in url_port(text(service, "url")).into_iter().chain(service.get("port").and_then(Value::as_u64)).chain(given.iter().filter_map(Value::as_u64)) {
        if let Ok(p) = u16::try_from(port) {
            if p > 0 && !ports.contains(&p) {
                ports.push(p);
            }
        }
    }
    ports
}

/// The service's live processes, each checked against the scan just taken, and the stale records skipped.
fn match_processes(service: &Value, app: &Value, scan: &Scan) -> (Vec<Value>, Vec<Value>) {
    let patterns: Vec<String> = service.get("process").and_then(Value::as_array).into_iter().flatten()
        .filter_map(Value::as_str).filter(|p| !p.trim().is_empty()).map(str::to_lowercase).collect();
    let words = |pid: u32| format!("{} {}", scan.procs[&pid].name, scan.procs[&pid].command).to_lowercase();
    let mut found: std::collections::BTreeMap<u32, Vec<String>> = Default::default();
    let mut add = |pid: u32, why: String| {
        if scan.procs.contains_key(&pid) {
            let list = found.entry(pid).or_default();
            if !list.contains(&why) {
                list.push(why);
            }
        }
    };
    for port in service_ports(service, app) {
        for pid in scan.listeners.get(&port).into_iter().flatten() {
            add(*pid, format!("listens on port {port}"));
        }
    }
    if !patterns.is_empty() {
        for pid in scan.procs.keys() {
            let words = words(*pid);
            for p in patterns.iter().filter(|p| words.contains(p.as_str())) {
                add(*pid, format!("matches '{p}'"));
            }
        }
    }
    let mut skipped = Vec::new();
    for record in app.get("pids").and_then(Value::as_array).into_iter().flatten() {
        let Some(pid) = record.get("pid").unwrap_or(record).as_u64().and_then(|p| u32::try_from(p).ok()) else { continue };
        let began = float(record.get("started")).unwrap_or(0.0);
        match scan.procs.get(&pid) {
            None => skipped.push(json!(format!("PID {pid} from the service's own record is not running (stale, skipped)"))),
            Some(p) if (!patterns.is_empty() && !patterns.iter().any(|w| words(pid).contains(w.as_str())))
                || (began > 0.0 && p.started > began + 120.0) =>
                skipped.push(json!(format!("PID {pid} from the service's own record now belongs to another program (stale, skipped)"))),
            Some(_) => add(pid, "named in the service's own record".into()),
        }
    }
    let list = found.into_iter().map(|(pid, why)| {
        let p = &scan.procs[&pid];
        json!({"pid": pid, "name": p.name, "command": p.command, "started": p.started, "why": why.join(", ")})
    }).collect();
    (list, skipped)
}

impl Repairer {
    pub fn new(cfg: &Value, path: Option<PathBuf>, now: f64) -> Repairer {
        let mut r = Repairer {
            opt: Value::Null, path, shadow: false, now, boot: now, loaded: false, cut_off: Vec::new(), polled: 0.0, track: HashMap::new(), jobs: Vec::new(),
            events: Vec::new(), paused: false, paused_services: Map::new(), new_id: Box::new(crate::kit::token_hex),
            news: Vec::new(), actions: Vec::new(),
        };
        r.set(cfg);
        r
    }

    pub fn set(&mut self, cfg: &Value) {
        self.opt = options(defaults(), cfg.get("service_repair"));
        if self.enabled() && !self.loaded {
            self.loaded = true; // also when it is switched on later: the pauses and limits in the file still hold
            self.load();
        }
    }

    pub fn enabled(&self) -> bool {
        self.opt.get("enabled") == Some(&Value::Bool(true))
    }

    fn num(&self, key: &str, low: f64) -> f64 {
        setting(&self.opt, &defaults(), key, low)
    }

    fn load(&mut self) {
        let Some(saved) = self.path.as_deref().and_then(read_json) else { return };
        self.paused = saved.get("paused").and_then(Value::as_bool).unwrap_or(false);
        self.paused_services = saved.get("paused_services").and_then(Value::as_object).cloned().unwrap_or_default();
        self.jobs = saved.get("jobs").and_then(Value::as_array).cloned().unwrap_or_default();
        self.events = saved.get("events").and_then(Value::as_array).cloned().unwrap_or_default();
        self.jobs.retain(Value::is_object);
        self.events.retain(Value::is_object);
        // The monitor stopped while these threads were being started.
        let cut_off: Vec<String> = self.jobs.iter().filter(|j| text(j, "status") == "starting").map(|j| text(j, "id").to_string()).collect();
        self.cut_off = cut_off; // closed and told at the first look: on disk they stay "starting" until then
    }

    fn tell_cut_off(&mut self) {
        for id in std::mem::take(&mut self.cut_off) {
            self.close(&id, "could not start", Some("The monitor restarted while the job was being sent, so it may or may not have started.".into()));
        }
    }

    pub fn state(&self) -> Value {
        json!({"paused": self.paused, "paused_services": self.paused_services, "jobs": self.jobs, "events": self.events})
    }

    fn save(&mut self) {
        let extra = self.jobs.len().saturating_sub(KEEP);
        self.jobs.drain(..extra);
        let extra = self.events.len().saturating_sub(KEEP);
        self.events.drain(..extra);
        if let Some(path) = &self.path {
            if let Err(e) = write_json(path, &self.state()) {
                crate::kit::log(&format!("[service repair] state not saved: {}", e.kind()));
            }
        }
    }

    fn open_for(&self, service: &str) -> bool {
        self.jobs.iter().any(|j| is_open(j) && text(j, "service") == service)
    }

    pub fn is_paused(&self, service: &str) -> bool {
        let until = float(self.paused_services.get(service));
        self.paused || until.is_some_and(|u| u == -1.0 || u > self.now)
    }

    /// Why no job is sent for this fault right now, or None to send one.
    fn gate(&self, service: &Value, fault: &str, streak: u32, since: f64) -> Option<String> {
        let (id, now) = (text(service, "id"), self.now);
        let allowed = service.get("repair_on").filter(|a| a.is_array());
        if service.get("repair") == Some(&Value::Bool(false)) || (allowed.is_some() && !listed(allowed, fault)) {
            return Some("not repaired automatically".into());
        }
        if self.is_paused(id) {
            return Some("paused".into());
        }
        let need = self.num(if fault == "unhealthy" { "unhealthy_checks" } else { "checks" }, 1.0) as u32;
        if streak < need {
            return Some(format!("watching, {streak} of {need} checks"));
        }
        // A service whose faults usually clear by themselves can ask to be left alone longer.
        let after = float(service.get("repair_after_minutes")).unwrap_or(0.0).max(0.0) * 60.0;
        if now - since < after {
            return Some(format!("watching, {} min before a job", round((after - (now - since)) / 60.0).max(1)));
        }
        if now - self.boot < self.num("startup_grace_seconds", 0.0) {
            return Some("Nova just started".into());
        }
        let running: Vec<&Value> = self.jobs.iter().filter(|j| is_open(j)).collect();
        if running.iter().any(|j| started(j) <= since) {
            return Some("waiting for another repair to finish".into()); // it may have begun because of that one
        }
        if running.len() >= self.num("max_jobs", 1.0) as usize {
            return Some("waiting for a free repair slot".into());
        }
        let mine: Vec<&Value> = self.jobs.iter().filter(|j| text(j, "service") == id).collect();
        let last = mine.iter().map(|j| started(j).max(float(j.get("closed")).unwrap_or(0.0))).fold(0.0, f64::max);
        let wait = self.num("cooldown_minutes", 0.0) * 60.0 - (now - last);
        if wait > 0.0 {
            return Some(format!("cooldown, {} min left", round(wait / 60.0).max(1)));
        }
        let today = mine.iter().filter(|j| now - started(j) < 86400.0 && text(j, "outcome") != "could not start").count();
        if today >= self.num("max_per_day", 1.0) as usize {
            return Some("daily repair limit reached".into());
        }
        None
    }

    fn event(&mut self, kind: &str, job: &Value, words: String) {
        let id = (self.new_id)(4);
        self.events.push(json!({"id": id, "at": self.now, "kind": kind, "service": job["service"], "name": job["name"],
                                "job": job["id"], "text": words, "summary": text(job, "summary"), "told": false}));
        self.news.push((kind.to_string(), job.clone(), words));
    }

    fn close(&mut self, id: &str, outcome: &str, summary: Option<String>) {
        let now = self.now;
        let Some(job) = self.jobs.iter_mut().find(|j| text(j, "id") == id) else { return };
        job["status"] = json!("closed");
        job["outcome"] = json!(outcome);
        job["closed"] = json!(now);
        if let Some(s) = summary {
            job["summary"] = json!(s);
        }
        let job = job.clone();
        for t in self.track.values_mut() {
            (t.streak, t.since) = (0, 0.0); // every fault has to prove itself again after a repair
        }
        let (name, state) = (text(&job, "name"), label(text(&job, "fault")));
        let (kind, words) = match outcome {
            "fixed" => ("fixed", format!("{name} was {state}; repair job {id} finished and it passes its checks again.")),
            "could not start" => ("failed", format!("{name} is {state}, and the repair job could not be sent to T3 Code.")),
            "timed out" => ("failed", format!("{name} was {state}; repair job {id} ran past its time limit and was given up on. Its thread was left as it is.")),
            "needs user" => ("failed", format!("{name} is {state}; repair job {id} says it needs the user to do something.")),
            _ => ("failed", format!("{name} was {state}; repair job {id} ended and it is still not passing its checks.")),
        };
        self.event(kind, &job, words);
        self.save();
    }

    /// The thread was started ({"thread", "project"}), or why it was not.
    pub fn dispatched(&mut self, id: &str, answer: Result<Value, String>) {
        match answer {
            Ok(a) => {
                let Some(job) = self.jobs.iter_mut().find(|j| text(j, "id") == id) else { return };
                job["thread"] = a["thread"].clone();
                job["project"] = a["project"].clone();
                job["status"] = json!("working");
                let job = job.clone();
                let words = format!("{} is {}. Repair job {id} was sent to T3 Code to find and fix the cause.", text(&job, "name"), label(text(&job, "fault")));
                self.event("dispatched", &job, words);
                self.save();
            }
            Err(why) => self.close(id, "could not start", Some(why)),
        }
    }

    /// Gives up on jobs past their time limit, then asks after the rest.
    fn poll(&mut self) {
        let limit = self.num("job_timeout_minutes", 1.0) * 60.0;
        let asked: Vec<(String, String, bool)> = self.jobs.iter().filter(|j| matches!(text(j, "status"), "working" | "waiting"))
            .map(|j| (text(j, "id").to_string(), text(j, "thread").to_string(), self.now - started(j) > limit)).collect();
        for (id, _, _) in asked.iter().filter(|a| a.2) {
            self.close(id, "timed out", None);
        }
        let threads: Vec<String> = asked.into_iter().filter(|a| !a.2).map(|a| a.1).collect();
        if !threads.is_empty() {
            self.actions.push(Action::Poll { threads });
        }
    }

    /// {thread id: {"status", "pending", "claim", "summary"}}; a thread left out could not be read.
    pub fn polled(&mut self, answers: &Value) {
        for job in self.jobs.iter_mut().filter(|j| matches!(text(j, "status"), "working" | "waiting")) {
            let Some(seen) = answers.get(text(job, "thread")) else { continue };
            let status = text(seen, "status").to_string();
            if DONE.contains(&status.as_str()) || (status == "idle" && self.now - started(job) > 180.0) {
                job["status"] = json!("verifying");
                job["finished"] = json!(self.now);
                job["thread_status"] = json!(status);
                job["claim"] = seen["claim"].clone();
                job["summary"] = json!(text(seen, "summary"));
            } else {
                job["status"] = json!(if seen.get("pending").is_some_and(truthy) { "waiting" } else { "working" });
            }
        }
        self.save();
    }

    /// Finished jobs get their outcome from the checks, not from the agent's word.
    fn settle(&mut self) {
        let mut done = Vec::new();
        for job in self.jobs.iter().filter(|j| text(j, "status") == "verifying") {
            let track = self.track.get(text(job, "service"));
            let claim = text(job, "claim");
            let outcome = if track.is_some_and(|t| t.up >= VERIFY_CHECKS) {
                "fixed"
            } else if matches!(claim, "needs user" | "not fixed") && track.is_some_and(|t| t.fault.is_some()) {
                claim
            } else if self.now - float(job.get("finished")).unwrap_or(self.now) > self.num("verify_minutes", 0.0) * 60.0 {
                let ended = text(job, "thread_status");
                if DONE.contains(&ended) && ended != "completed" { "failed" } else { "not fixed" }
            } else {
                continue;
            };
            done.push((text(job, "id").to_string(), outcome.to_string()));
        }
        for (id, outcome) in done {
            self.close(&id, &outcome, None);
        }
    }

    /// One sample: count faults, ask for jobs that are due, settle finished ones. scan is taken only when something is not up.
    pub fn observe(&mut self, apps: &[Value], services: &HashMap<String, Value>, scan: Option<&Scan>) {
        if !self.enabled() {
            return;
        }
        self.tell_cut_off();
        for app in apps {
            let id = text(app, "id").to_string();
            let bare = json!({"id": id, "name": app.get("name").cloned().unwrap_or_else(|| json!(id))});
            let service = services.get(&id).unwrap_or(&bare);
            let up = text(app, "status") == "up";
            let (procs, skipped) = match scan {
                Some(s) if !up => match_processes(service, app, s),
                _ => Default::default(),
            };
            let fault = classify(app, !procs.is_empty());
            let open = self.open_for(&id);
            let track = self.track.entry(id.clone()).or_default();
            // A streak counts one kind of fault: "it answers that it is not ok" and "it does not answer" never add up.
            if (fault == Some("unhealthy")) != (track.fault == Some("unhealthy")) {
                (track.streak, track.since) = (0, 0.0);
            }
            (track.fault, track.hold) = (fault, None);
            let Some(fault) = fault else {
                (track.streak, track.since) = (0, 0.0);
                track.up = if up { track.up + 1 } else { 0 };
                continue;
            };
            track.up = 0;
            if open {
                (track.streak, track.since) = (0, 0.0);
                continue;
            }
            if track.streak == 0 {
                track.since = self.now;
            }
            track.streak += 1;
            let (streak, since) = (track.streak, track.since);
            let hold = self.gate(service, fault, streak, since);
            let send = hold.is_none();
            self.track.get_mut(&id).unwrap().hold = hold;
            if !send {
                continue;
            }
            let name = [text(service, "name"), &id].into_iter().find(|n| !n.is_empty()).unwrap().to_string();
            let job_id = format!("r-{}", (self.new_id)(3));
            let mut job = json!({"id": job_id, "service": id, "name": name, "fault": fault, "status": "starting", "started": self.now,
                                 "thread": null, "project": null, "outcome": null, "summary": "", "closed": null});
            if self.shadow {
                job["status"] = json!("closed");
                job["outcome"] = json!("shadow");
                job["closed"] = json!(self.now);
                crate::kit::log(&format!("[service repair] shadow: would send a job for {id} ({fault})"));
            }
            self.jobs.push(job.clone());
            self.save();
            if !self.shadow {
                let mut history: Vec<Value> = self.jobs.iter().filter(|j| text(j, "service") == id && text(j, "id") != job_id).cloned().collect();
                history.sort_by(|a, b| started(b).total_cmp(&started(a)));
                history.truncate(5);
                let track = json!({"streak": streak, "since": since, "procs": procs, "skipped": skipped});
                let payload = json!({"job": job, "service": service, "app": app, "track": track, "history": history});
                self.actions.push(Action::Dispatch { job: job_id, payload });
            }
            let track = self.track.get_mut(&id).unwrap();
            (track.streak, track.since) = (0, 0.0);
        }
        self.settle();
        if self.now - self.polled >= POLL_SECONDS && self.jobs.iter().any(|j| matches!(text(j, "status"), "working" | "waiting")) {
            self.polled = self.now;
            self.poll();
        }
    }

    // ---- reporting ----
    /// What the page shows for one service.
    pub fn snapshot(&self, id: &str) -> Value {
        let public = |j: Option<&Value>| j.map_or(Value::Null, |j| {
            json!({"id": j["id"], "status": j["status"], "fault": j["fault"], "thread": j["thread"], "started": j["started"],
                   "closed": j["closed"], "outcome": j["outcome"], "summary": j["summary"]})
        });
        let mine = || self.jobs.iter().rev().filter(|j| text(j, "service") == id);
        let track = self.track.get(id);
        json!({"fault": track.and_then(|t| t.fault), "streak": track.map_or(0, |t| t.streak), "hold": track.and_then(|t| t.hold.clone()),
               "job": public(mine().find(|j| is_open(j))), "last": public(mine().find(|j| text(j, "status") == "closed"))})
    }

    pub fn summary(&self) -> Value {
        json!({"enabled": self.enabled(), "paused": self.paused, "open": self.jobs.iter().filter(|j| is_open(j)).count(),
               "max_jobs": self.num("max_jobs", 1.0) as i64})
    }

    /// Pause or resume all repairs, or one service's (for some minutes, or until resumed).
    pub fn pause(&mut self, service: Option<&str>, minutes: Option<f64>, on: bool) {
        match service {
            None => self.paused = on,
            Some(s) if on => {
                let until = minutes.filter(|m| *m > 0.0).map_or(json!(-1), |m| json!(self.now + m * 60.0));
                self.paused_services.insert(s.to_string(), until);
            }
            Some(s) => {
                self.paused_services.shift_remove(s);
            }
        }
        self.save();
    }

    /// What Nova's tools and her voice need: untold events, the pauses, the threads that are repairs.
    pub fn report(&self) -> Value {
        json!({"summary": self.summary(), "paused_services": self.paused_services,
               "events": self.events.iter().filter(|e| !e.get("told").is_some_and(truthy)).collect::<Vec<_>>(),
               "threads": self.jobs.iter().filter_map(|j| j["thread"].as_str()).collect::<Vec<_>>()})
    }

    pub fn told(&mut self, ids: &[String]) {
        for e in &mut self.events {
            if ids.iter().any(|i| i == text(e, "id")) {
                e["told"] = json!(true);
            }
        }
        self.save();
    }

    /// Whether any app needs the process list (which is only read then).
    pub fn wants_scan(&self, apps: &[Value]) -> bool {
        self.enabled() && apps.iter().any(|a| text(a, "status") != "up" && !fault_of(a).is_empty())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn file(state: Value) -> PathBuf {
        let path = std::env::temp_dir().join(format!("nova-monitor-repair-{}.json", crate::kit::token_hex(4)));
        write_json(&path, &state).unwrap();
        path
    }

    #[test]
    fn switched_on_later_it_still_knows_the_pauses() {
        let path = file(json!({"paused": false, "paused_services": {"music": -1}, "jobs": [], "events": []}));
        let mut r = Repairer::new(&json!({}), Some(path.clone()), 1e6);
        assert!(!r.is_paused("music"));
        r.set(&json!({"service_repair": {"enabled": true}}));
        let paused = r.is_paused("music");
        r.pause(Some("west"), None, true);
        r.set(&json!({"service_repair": {"enabled": true}}));
        let _ = std::fs::remove_file(path);
        assert!(paused && r.is_paused("music") && r.is_paused("west"));
    }

    #[test]
    fn a_job_cut_off_while_being_sent_is_told() {
        let path = file(json!({"jobs": [{"id": "r-1", "service": "music", "name": "Music", "fault": "down", "status": "starting", "started": 1.0}]}));
        let mut r = Repairer::new(&json!({"service_repair": {"enabled": true}}), Some(path.clone()), 1e6);
        r.pause(Some("west"), None, true); // saves: a stop now must leave it to be told by the next copy
        assert!(r.news.is_empty() && read_json(&path).unwrap()["jobs"][0]["status"] == "starting");
        r.observe(&[], &HashMap::new(), None);
        let _ = std::fs::remove_file(path);
        assert!(r.news.len() == 1 && r.news[0].0 == "failed" && r.events.len() == 1);
    }
}
