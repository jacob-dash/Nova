//! Trouble that a health check calls "up": a write backlog that grows, writes dropped, a database away, an app
//! that keeps restarting. The same rules and words as app/trends.py (tests/test_monitor_parity.py compares them).
use std::collections::{HashMap, HashSet, VecDeque};

use serde_json::{json, Map, Value};

use crate::kit::{cut, setting};

pub fn defaults() -> Value {
    json!({"trends": true, "trend_minutes": 10, "trend_min_growth": 50, "trend_backlog_max": 5000,
           "trend_clear_seconds": 120})
}

fn why(reason: &str) -> &'static str {
    match reason {
        "grew" => "write backlog growing",
        "high" => "write backlog high",
        "dropped" => "writes dropped",
        _ => "database unreachable",
    }
}

fn count(v: Option<&Value>) -> Option<f64> {
    v.and_then(Value::as_f64).filter(|n| *n >= 0.0)
}

#[derive(Clone, Copy, PartialEq)]
struct Signals {
    backlog: Option<f64>,
    dropped: Option<f64>,
    db_up: Option<bool>,
}

fn signals(health: Option<&Value>) -> Signals {
    let Some(db) = health.and_then(|h| h.get("db")).filter(|d| d.is_object()) else {
        return Signals { backlog: None, dropped: None, db_up: None };
    };
    let up = db.get("up").and_then(Value::as_bool).or(match db.get("state").and_then(Value::as_str) {
        _ if db.get("up").is_some_and(Value::is_boolean) => None,
        Some("up") => Some(true),
        Some("down") => Some(false),
        _ => None,
    });
    Signals { backlog: count(db.get("pending")).or_else(|| count(db.get("spooled"))), dropped: count(db.get("dropped")), db_up: up }
}

/// One clean "flapping" entry of sphere-metrics, or None.
fn flap(item: &Value) -> Option<Value> {
    let id = item.get("id")?.as_str()?;
    let ok = (1..=40).contains(&id.len()) && id.bytes().all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_' || b == b'-');
    let restarts = count(item.get("restarts_10m"))?;
    if !ok {
        return None;
    }
    let code = item.get("last_code").filter(|c| c.is_i64() || c.is_u64()).cloned().unwrap_or(Value::Null);
    let by = item.get("by").and_then(Value::as_str).filter(|b| matches!(*b, "exit" | "health"));
    Some(json!({"id": id, "restarts_10m": restarts as i64, "last_code": code, "by": by}))
}

/// What the monitor keeps of a /healthz body: the "db" figures, what flaps, and the build. Never the whole body.
pub fn pick_health(body: &Value) -> Value {
    let mut kept = Map::new();
    if !body.is_object() {
        return Value::Object(kept);
    }
    match body.get("db") {
        Some(Value::Object(db)) => {
            let picked: Map<String, Value> = ["up", "state", "pending", "spooled", "dropped"]
                .iter()
                .filter_map(|k| db.get(*k).map(|v| (k.to_string(), v.clone())))
                .filter(|(_, v)| !v.is_array() && !v.is_object())
                .collect();
            kept.insert("db".into(), Value::Object(picked));
        }
        Some(Value::Bool(up)) => {
            kept.insert("db".into(), json!({"up": up}));
        }
        _ => {}
    }
    if let Some(list) = body.get("flapping").and_then(Value::as_array) {
        kept.insert("flapping".into(), Value::Array(list.iter().take(30).filter_map(flap).collect()));
    }
    if let Some(build) = body.get("build").filter(|b| b.is_object()) {
        let commit = build.get("commit").and_then(Value::as_str).map(|c| cut(c, 10));
        kept.insert("build".into(), json!({"commit": commit, "dirty": build.get("dirty").and_then(Value::as_bool)}));
    }
    Value::Object(kept)
}

struct Episode {
    name: String,
    reasons: Vec<&'static str>,
    clear_since: Option<f64>,
    told: bool,
}

pub struct Trends {
    opt: Value,
    history: HashMap<String, VecDeque<(f64, Option<f64>, Option<bool>)>>,
    dropped: HashMap<String, f64>,
    episodes: HashMap<String, Episode>,
    flaps: Vec<(String, Option<f64>)>, // app id -> since when it is clear; in the order they began
}

impl Trends {
    pub fn new(opt: &Value) -> Trends {
        let mut t = Trends { opt: Value::Null, history: HashMap::new(), dropped: HashMap::new(), episodes: HashMap::new(), flaps: Vec::new() };
        t.set(opt);
        t
    }

    pub fn set(&mut self, opt: &Value) {
        let mut own = defaults();
        for (k, v) in own.as_object_mut().unwrap() {
            if let Some(given) = opt.get(k) {
                *v = given.clone();
            }
        }
        self.opt = own;
    }

    fn num(&self, key: &str, low: f64) -> f64 {
        setting(&self.opt, &defaults(), key, low)
    }

    fn reasons(&mut self, id: &str, now: f64, sig: Signals) -> Vec<&'static str> {
        let window = self.num("trend_minutes", 1.0) * 60.0;
        let (growth, most) = (self.num("trend_min_growth", 1.0), self.num("trend_backlog_max", 1.0));
        let rows = self.history.entry(id.to_string()).or_default();
        rows.push_back((now, sig.backlog, sig.db_up));
        while rows.len() > 1 && now - rows[1].0 >= window {
            rows.pop_front(); // keeps one row at least a window old, when there is one
        }
        let mut found = Vec::new();
        let full = now - rows[0].0 >= window;
        let backlog: Option<Vec<f64>> = rows.iter().map(|r| r.1).collect();
        if let Some(b) = backlog {
            if full && b.iter().all(|n| *n > 0.0) && b[b.len() - 1] - b[0] >= growth {
                found.push("grew");
            }
        }
        if sig.backlog.is_some_and(|b| b >= most) {
            found.push("high");
        }
        if full && rows.iter().all(|r| r.2 == Some(false)) {
            found.push("away");
        }
        if let Some(dropped) = sig.dropped {
            if self.dropped.insert(id.to_string(), dropped).is_some_and(|last| dropped > last) {
                found.push("dropped");
            }
        }
        found
    }

    /// One look at every service: the lines to send.
    pub fn observe(&mut self, now: f64, apps: &[Value], skipped: &dyn Fn(&str) -> bool) -> Vec<String> {
        if self.opt.get("trends") == Some(&Value::Bool(false)) {
            return Vec::new();
        }
        let mut lines = Vec::new();
        let mut seen: HashSet<&str> = HashSet::new();
        let mut flapping: Vec<(String, Value)> = Vec::new();
        let mut reported = false;
        for app in apps {
            let Some(id) = app.get("id").and_then(Value::as_str).filter(|i| !i.is_empty()) else { continue };
            seen.insert(id);
            if skipped(id) {
                self.forget(id);
                continue;
            }
            if let Some(list) = app.get("health").and_then(|h| h.get("flapping")).and_then(Value::as_array) {
                reported = true;
                for item in list {
                    let Some(flapper) = item.get("id").and_then(Value::as_str).filter(|i| !i.is_empty()) else { continue };
                    match flapping.iter_mut().find(|(i, _)| i == flapper) {
                        Some(known) => known.1 = item.clone(),
                        None => flapping.push((flapper.to_string(), item.clone())),
                    }
                }
            }
            let sig = signals(app.get("health"));
            if sig == (Signals { backlog: None, dropped: None, db_up: None }) {
                self.history.remove(id); // nothing reported (down, or no such fields): no history, no verdict
                continue;
            }
            let name = app.get("name").and_then(Value::as_str).filter(|n| !n.is_empty()).unwrap_or(id);
            let found = self.reasons(id, now, sig);
            if !found.is_empty() {
                let line = self.alert_line(name, &found, sig);
                let episode = self.episodes.entry(id.to_string()).or_insert_with(|| Episode {
                    name: name.to_string(),
                    reasons: Vec::new(),
                    clear_since: None,
                    told: false,
                });
                episode.clear_since = None;
                let new: Vec<&'static str> = found.iter().copied().filter(|r| !episode.reasons.contains(r)).collect();
                episode.reasons.extend(&new);
                if !episode.told || new.contains(&"dropped") {
                    episode.told = true; // lost writes are news of their own
                    lines.push(line);
                }
            } else if let Some(episode) = self.episodes.get_mut(id) {
                let since = *episode.clear_since.get_or_insert(now);
                if now - since >= setting(&self.opt, &defaults(), "trend_clear_seconds", 0.0) {
                    let episode = self.episodes.remove(id).unwrap();
                    let _ = episode.name;
                    lines.push(format!("**{name} is back to normal** (database writes)"));
                }
            }
        }
        let gone: Vec<String> = self.history.keys().filter(|i| !seen.contains(i.as_str())).cloned().collect();
        for id in gone {
            self.forget(&id);
        }
        if reported {
            lines.extend(self.restarts(now, &flapping, skipped));
        }
        lines
    }

    fn restarts(&mut self, now: f64, flapping: &[(String, Value)], skipped: &dyn Fn(&str) -> bool) -> Vec<String> {
        let mut lines = Vec::new();
        for (id, item) in flapping {
            if skipped(id) {
                self.flaps.retain(|(i, _)| i != id);
                continue;
            }
            if let Some(known) = self.flaps.iter_mut().find(|(i, _)| i == id) {
                known.1 = None;
                continue;
            }
            self.flaps.push((id.clone(), None));
            let why = if item.get("by").and_then(Value::as_str) == Some("health") {
                " (killed after failed health checks)".to_string()
            } else {
                match item.get("last_code") {
                    Some(code) if !code.is_null() => format!(" (last exit code {code})"),
                    _ => String::new(),
                }
            };
            let times = item.get("restarts_10m").and_then(Value::as_f64).unwrap_or(0.0) as i64;
            lines.push(format!("**{id} keeps restarting:** {times} restarts in 10 minutes{why}"));
        }
        let clear = self.num("trend_clear_seconds", 0.0);
        self.flaps.retain_mut(|(id, clear_since)| {
            if flapping.iter().any(|(i, _)| i == id) {
                return true;
            }
            let over = now - *clear_since.get_or_insert(now) >= clear;
            if over {
                lines.push(format!("**{id} is stable again** (no more restarts)"));
            }
            !over
        });
        lines
    }

    fn forget(&mut self, id: &str) {
        self.history.remove(id);
        self.dropped.remove(id);
        self.episodes.remove(id);
    }

    fn alert_line(&self, name: &str, found: &[&'static str], sig: Signals) -> String {
        let what: Vec<&str> = found.iter().map(|r| why(r)).collect();
        let mut figures = Vec::new();
        if let Some(b) = sig.backlog {
            figures.push(format!("backlog {}", b as i64));
        }
        if let Some(d) = sig.dropped.filter(|_| found.contains(&"dropped")) {
            figures.push(format!("dropped {} so far", d as i64));
        }
        if sig.db_up == Some(false) {
            figures.push(if found.contains(&"away") {
                format!("database away for at least {}m", self.num("trend_minutes", 1.0) as i64)
            } else {
                "database away".to_string()
            });
        }
        let tail = if figures.is_empty() { String::new() } else { format!(" ({})", figures.join(", ")) };
        format!("**{name} is degraded:** {}{tail}", what.join(", "))
    }
}
