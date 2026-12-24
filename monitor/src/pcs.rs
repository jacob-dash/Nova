//! The other PCs' reports: what app/pcs.py does, with the same state file. A report holds numbers and one label, and
//! is taken only with a sphere API key the gateway accepts.
use std::collections::{BTreeMap, HashMap};
use std::path::PathBuf;
use std::time::Duration;

use ring::digest::{digest, SHA256};
use serde_json::{json, Map, Value};

use crate::kit::{cut, options, read_json, round_to, setting, text, truthy, write_json};
use crate::net::Client;

pub const REPORT: &str = "/status/api/pcs/report";
pub const MAX_BODY: usize = 8192;
const BUCKET: f64 = 300.0;
const WINDOW: f64 = 24.0 * 3600.0;
const MAX_PCS: usize = 16;
const PER_MINUTE: usize = 6;

fn defaults() -> Value {
    json!({"enabled": true, "stale_seconds": 180, "low_disk_percent": 10, "forget_days": 7, "public": true,
           "key_check_url": "http://127.0.0.1:8700", "key_check_host": "api.spherein.space"})
}

pub fn is_pc(id: &str) -> bool {
    id.strip_prefix("pc-").is_some_and(|r| {
        (1..=24).contains(&r.len()) && !r.starts_with('-') && r.bytes().all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-')
    })
}

fn ident_of(label: &str) -> String {
    let mut out = String::new();
    for c in label.to_lowercase().chars() {
        if c.is_ascii_lowercase() || c.is_ascii_digit() {
            out.push(c);
        } else if !out.ends_with('-') {
            out.push('-');
        }
    }
    let out = cut(out.trim_matches('-'), 24);
    format!("pc-{}", if out.is_empty() { "pc" } else { &out })
}

fn num(v: Option<&Value>, low: f64, high: f64) -> Result<f64, &'static str> {
    v.and_then(Value::as_f64).filter(|n| n.is_finite() && *n >= low && *n <= high).ok_or("a figure is missing or out of range")
}

fn opt(v: Option<&Value>, low: f64, high: f64) -> Result<Option<f64>, &'static str> {
    match v {
        None | Some(Value::Null) => Ok(None),
        some => num(some, low, high).map(Some),
    }
}

fn short_list<'a>(raw: &'a Value, key: &str, most: usize) -> Result<&'a [Value], &'static str> {
    match raw.get(key) {
        Some(Value::Array(a)) if a.len() <= most => Ok(a),
        Some(v) if truthy(v) => Err("gpus / disks: short lists"),
        _ => Ok(&[]),
    }
}

/// A report with every field checked, or why it is refused.
pub fn parse(raw: &Value) -> Result<Value, &'static str> {
    if !raw.is_object() {
        return Err("not an object");
    }
    let label = text(raw, "label").trim();
    let fine = (1..=24).contains(&label.len()) && label.as_bytes()[0].is_ascii_alphanumeric()
        && label.bytes().all(|b| b.is_ascii_alphanumeric() || b" ._-".contains(&b));
    if !fine {
        return Err("label: 1-24 letters, digits, space, dot, dash or underscore");
    }
    let big = f64::from(1 << 24);
    let total = num(raw.get("mem_total_mb"), 1.0, big)?;
    let (mut gpus, mut disks) = (Vec::new(), Vec::new());
    for g in short_list(raw, "gpus", 4)? {
        if !g.is_object() {
            return Err("a gpu is not an object");
        }
        let vram = opt(g.get("vram_total_mb"), 0.0, f64::from(1 << 20))?;
        let used = opt(g.get("vram_used_mb"), 0.0, f64::from(1 << 20))?;
        let used = match (used, vram) {
            (Some(u), Some(t)) if t > 0.0 => Some(u.min(t)),
            _ => used,
        };
        gpus.push(json!({"util_percent": opt(g.get("util_percent"), 0.0, 100.0)?, "vram_used_mb": used, "vram_total_mb": vram}));
    }
    for d in short_list(raw, "disks", 12)? {
        let drive = text(d, "drive");
        if drive.len() != 1 || !drive.as_bytes()[0].is_ascii_uppercase() {
            return Err("a disk needs its drive letter");
        }
        let size = num(d.get("total_mb"), 1.0, (1u64 << 32) as f64)?;
        let free = num(d.get("free_mb"), 0.0, (1u64 << 32) as f64)?;
        disks.push(json!({"drive": drive, "free_mb": free.min(size), "total_mb": size}));
    }
    Ok(json!({"label": label, "cpu_percent": num(raw.get("cpu_percent"), 0.0, 100.0)?,
              "mem_used_mb": num(raw.get("mem_used_mb"), 0.0, big)?.min(total), "mem_total_mb": total,
              "cores": opt(raw.get("cores"), 1.0, 1024.0)?, "uptime_seconds": opt(raw.get("uptime_seconds"), 0.0, 1e9)?,
              "gpus": gpus, "disks": disks}))
}

pub struct Board {
    opt: Value,
    path: Option<PathBuf>,
    /// A shadow reads the live board's file, never writes it, and takes no reports.
    pub shadow: bool,
    latest: Map<String, Value>,
    buckets: BTreeMap<i64, HashMap<String, [f64; 6]>>, // [n, cpu sum, memory used sum, memory total, gpu sum, gpu n]
    keys: HashMap<Vec<u8>, (bool, f64)>,
    calls: HashMap<Vec<u8>, Vec<f64>>,
    saved: f64,
    dirty: bool,
}

fn f(v: &Value, key: &str) -> f64 {
    v.get(key).and_then(Value::as_f64).unwrap_or(0.0)
}

impl Board {
    pub fn new(cfg: &Value, path: Option<PathBuf>, now: f64) -> Board {
        let mut b = Board {
            opt: Value::Null, path, shadow: false, latest: Map::new(), buckets: BTreeMap::new(), keys: HashMap::new(),
            calls: HashMap::new(), saved: 0.0, dirty: false,
        };
        b.set(cfg);
        b.load(now);
        b
    }

    pub fn set(&mut self, cfg: &Value) {
        self.opt = options(defaults(), cfg.get("pc_reports").filter(|v| v.is_object()));
    }

    fn num(&self, key: &str, low: f64) -> f64 {
        let v = setting(&self.opt, &defaults(), key, f64::MIN);
        if v.is_finite() && v >= low { v } else { f(&defaults(), key) }
    }

    pub fn enabled(&self) -> bool {
        self.opt.get("enabled") != Some(&Value::Bool(false))
    }

    pub fn public(&self) -> bool {
        self.enabled() && self.opt.get("public") != Some(&Value::Bool(false))
    }

    pub fn load(&mut self, now: f64) {
        let Some(saved) = self.path.as_deref().and_then(read_json) else { return };
        self.latest.clear();
        self.buckets.clear();
        for (id, row) in saved.get("latest").and_then(Value::as_object).into_iter().flatten() {
            if let (true, Some(at), Ok(mut report)) = (is_pc(id), row.get("at").and_then(Value::as_f64), parse(row)) {
                report["at"] = json!(at);
                self.latest.insert(id.clone(), report);
            }
        }
        for (start, rows) in saved.get("buckets").and_then(Value::as_object).into_iter().flatten() {
            let Some(start) = start.parse::<i64>().ok().filter(|s| *s as f64 > now - WINDOW - BUCKET) else { continue };
            for (id, r) in rows.as_object().into_iter().flatten().filter(|(id, _)| is_pc(id)) {
                let r: Vec<f64> = r.as_array().into_iter().flatten().filter_map(Value::as_f64).collect();
                if let Ok(r) = <[f64; 6]>::try_from(r) {
                    self.buckets.entry(start).or_default().insert(id.clone(), r);
                }
            }
        }
    }

    pub fn save(&mut self, now: f64, force: bool) {
        if self.shadow || !self.dirty || (!force && now - self.saved < 60.0) {
            return;
        }
        let Some(path) = &self.path else { return };
        let buckets: Map<String, Value> = self.buckets.iter().map(|(k, v)| (k.to_string(), json!(v))).collect();
        if write_json(path, &json!({"latest": self.latest, "buckets": buckets})).is_ok() {
            (self.saved, self.dirty) = (now, false);
        }
    }

    /// Keeps one parsed report; its PC's id, or None when the board is full.
    fn accept(&mut self, mut report: Value, now: f64) -> Option<String> {
        self.forget(now);
        let id = ident_of(text(&report, "label"));
        if !self.latest.contains_key(&id) && self.latest.len() >= MAX_PCS {
            return None;
        }
        let row = self.buckets.entry((now / BUCKET).floor() as i64 * BUCKET as i64).or_default().entry(id.clone()).or_default();
        row[0] += 1.0;
        row[1] += f(&report, "cpu_percent");
        row[2] += f(&report, "mem_used_mb");
        row[3] = f(&report, "mem_total_mb");
        let loads: Vec<f64> = report["gpus"].as_array().into_iter().flatten().filter_map(|g| g["util_percent"].as_f64()).collect();
        if !loads.is_empty() {
            row[4] += loads.iter().sum::<f64>() / loads.len() as f64;
            row[5] += 1.0;
        }
        self.buckets.retain(|k, _| *k as f64 > now - WINDOW - BUCKET);
        report["at"] = json!(now);
        self.latest.insert(id.clone(), report);
        self.dirty = true;
        self.save(now, false);
        Some(id)
    }

    fn forget(&mut self, now: f64) {
        let keep = self.num("forget_days", 0.0) * 86400.0;
        let had = self.latest.len();
        self.latest.retain(|_, r| now - f(r, "at") <= keep);
        self.dirty |= self.latest.len() != had;
    }

    /// (id, label) of every PC still remembered, in label order.
    pub fn known(&mut self, now: f64) -> Vec<(String, String)> {
        self.forget(now);
        let mut all: Vec<(String, String)> = self.latest.iter().map(|(i, r)| (i.clone(), text(r, "label").to_string())).collect();
        all.sort_by_key(|x| x.1.to_lowercase());
        all
    }

    /// The service "pc-..." as the App Monitor shows it, in the fixed phrases the status page may print.
    pub fn check(&self, service: &Value, now: f64) -> Value {
        let id = text(service, "id");
        let name = match text(service, "name") { "" => id, n => n };
        let mut result = json!({"id": id, "name": name, "status": "down", "latency_ms": null, "metrics": {}, "detail": "Not reporting",
                                "data": {}, "checked": "its reporter's last post (pc-report)"});
        let Some(row) = self.latest.get(id) else { return result };
        let age = now - f(row, "at");
        result["metrics"] = json!({"report_age_seconds": age.round_ties_even() as i64, "cpu_percent": row["cpu_percent"],
                                   "mem_used_mb": row["mem_used_mb"], "mem_total_mb": row["mem_total_mb"]});
        if age > self.num("stale_seconds", 30.0) {
            return result;
        }
        let floor = self.num("low_disk_percent", 0.0);
        let low: Vec<&Value> = row["disks"].as_array().into_iter().flatten()
            .filter(|d| f(d, "free_mb") / f(d, "total_mb") * 100.0 < floor).map(|d| &d["drive"]).collect();
        let (status, detail) = if low.is_empty() { ("up", "Reporting") } else { ("degraded", "Low disk space") };
        result["data"] = json!({"low_disks": low});
        result["status"] = json!(status);
        result["detail"] = json!(detail);
        result
    }

    /// The status page's Other PCs panel.
    pub fn view(&mut self, now: f64) -> Value {
        let stale = self.num("stale_seconds", 30.0);
        let mut total = [0.0f64; 8];
        let mut reporting = 0;
        let mut pcs = Vec::new();
        for (id, label) in self.known(now) {
            let r = &self.latest[&id];
            let age = now - f(r, "at");
            let rows: Vec<Value> = self.buckets.iter().filter_map(|(start, b)| {
                let b = b.get(&id).filter(|b| b[0] > 0.0)?;
                let gpu = (b[5] > 0.0).then(|| round_to(b[4] / b[5], 1));
                Some(json!([start, round_to(b[1] / b[0], 2), round_to(b[2] / b[0], 1), gpu]))
            }).collect();
            pcs.push(json!({"id": id, "name": label, "fresh": age <= stale, "age_seconds": age.round_ties_even() as i64,
                            "cpu_percent": r["cpu_percent"], "cores": r["cores"], "mem_used_mb": r["mem_used_mb"],
                            "mem_total_mb": r["mem_total_mb"], "gpus": r["gpus"], "disks": r["disks"],
                            "uptime_seconds": r["uptime_seconds"], "rows": rows}));
            if age <= stale {
                reporting += 1;
                let cores = f(r, "cores");
                let sum = |list: &str, key: &str| r[list].as_array().into_iter().flatten().map(|x| f(x, key)).sum::<f64>();
                let add = [f(r, "cpu_percent") / 100.0 * cores, cores, f(r, "mem_used_mb"), f(r, "mem_total_mb"),
                           sum("gpus", "vram_used_mb"), sum("gpus", "vram_total_mb"), sum("disks", "free_mb"), sum("disks", "total_mb")];
                for (t, a) in total.iter_mut().zip(add) {
                    *t += a;
                }
            }
        }
        let t = total.map(|x| round_to(x, 2));
        json!({"time": now, "step": 300, "window_seconds": 86400, "stale_seconds": stale, "pcs": pcs,
               "total": {"cpu_cores_busy": t[0], "cores": t[1], "mem_used_mb": t[2], "mem_total_mb": t[3], "vram_used_mb": t[4],
                         "vram_total_mb": t[5], "disk_free_mb": t[6], "disk_total_mb": t[7], "reporting": reporting}})
    }

    // ---- the post ----
    fn allowed(&mut self, who: &[u8], now: f64) -> bool {
        if self.calls.len() > 200 {
            self.calls.retain(|_, v| v.last().is_some_and(|t| now - t < 60.0));
        }
        let recent = self.calls.entry(who.to_vec()).or_default();
        recent.retain(|t| now - t < 60.0);
        if recent.len() >= PER_MINUTE {
            return false;
        }
        recent.push(now);
        true
    }

    /// First half of a post: refused already, or the key to ask the gateway about (without the board locked).
    pub fn first(&mut self, auth: &str, now: f64) -> Result<Known, (u16, Value)> {
        if !self.enabled() || self.shadow {
            return Err((404, json!({"error": "not found"})));
        }
        let mut words = auth.split_whitespace();
        let key = match (words.next(), words.next(), words.next()) {
            (Some(b), Some(k), None) if b.eq_ignore_ascii_case("bearer") => k,
            _ => "",
        };
        if !(16..=200).contains(&key.len()) || !key.bytes().all(|b| b.is_ascii_alphanumeric() || b"_-.".contains(&b)) {
            return Err((401, json!({"error": "a sphere API key is required (Authorization: Bearer ...)"})));
        }
        let who = digest(&SHA256, key.as_bytes()).as_ref().to_vec();
        if !self.allowed(&who, now) {
            return Err((429, json!({"error": "too many reports"})));
        }
        let ok = self.keys.get(&who).filter(|k| k.1 > now).map(|k| k.0);
        Ok(Known {
            who, ok, key: key.to_string(),
            url: text(&self.opt, "key_check_url").trim_end_matches('/').to_string(),
            host: text(&self.opt, "key_check_host").to_string(),
        })
    }

    /// Second half: what the gateway said about the key (None: it did not answer), and the report itself.
    pub fn second(&mut self, known: &Known, ok: Option<bool>, body: &[u8], now: f64) -> (u16, Value) {
        let Some(ok) = ok else { return (503, json!({"error": "the key could not be checked, try again"})) };
        if known.ok.is_none() {
            if self.keys.len() > 200 {
                self.keys.clear();
            }
            self.keys.insert(known.who.clone(), (ok, now + if ok { 300.0 } else { 30.0 }));
        }
        if !ok {
            return (401, json!({"error": "the key was refused"}));
        }
        if body.len() > MAX_BODY {
            return (413, json!({"error": "too large"}));
        }
        let report = match serde_json::from_slice::<Value>(body).map_err(|_| "not JSON").and_then(|v| parse(&v)) {
            Ok(r) => r,
            Err(why) => return (400, json!({"error": why})),
        };
        match self.accept(report, now) {
            Some(id) => (200, json!({"ok": true, "id": id})),
            None => (409, json!({"error": "too many PCs"})),
        }
    }
}

/// A key that looks like one, and what is known about it.
pub struct Known {
    who: Vec<u8>,
    ok: Option<bool>,
    key: String,
    url: String,
    host: String,
}

impl Known {
    /// Whether the gateway takes this key: true, false, or None when it does not answer.
    pub fn ask(&self) -> Option<bool> {
        if self.ok.is_some() {
            return self.ok;
        }
        let headers = [("Host", self.host.clone()), ("Authorization", format!("Bearer {}", self.key)), ("Accept-Language", "en".into())];
        let headers: Vec<(String, String)> = headers.into_iter().map(|(k, v)| (k.to_string(), v)).collect();
        match Client::default().get(&self.url, "/v1/me", &headers, Duration::from_secs(8)) {
            Ok(r) if r.status == 200 => Some(true),
            Ok(r) if r.status < 500 => Some(false),
            _ => None,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn report(label: &str) -> Value {
        json!({"label": label, "cpu_percent": 20, "mem_used_mb": 1000, "mem_total_mb": 4000, "cores": 8,
               "disks": [{"drive": "C", "free_mb": 5, "total_mb": 100}]})
    }

    #[test]
    fn only_numbers_and_a_short_label_get_in() {
        assert!(parse(&report("Lab PC")).is_ok());
        for bad in ["", "<b>", "a label that is far too long to be one"] {
            assert!(parse(&report(bad)).is_err());
        }
        let mut r = report("x");
        r["user"] = json!("somebody");
        assert!(parse(&r).unwrap().get("user").is_none());
    }

    #[test]
    fn a_pc_goes_down_when_it_stops_and_is_forgotten_after_a_week() {
        let mut b = Board::new(&json!({}), None, 0.0);
        assert_eq!(b.accept(parse(&report("Lab PC")).unwrap(), 1000.0).as_deref(), Some("pc-lab-pc"));
        let s = json!({"id": "pc-lab-pc", "name": "Lab PC"});
        assert_eq!(b.check(&s, 1010.0)["detail"], "Low disk space");
        assert_eq!(b.check(&s, 1200.0)["detail"], "Not reporting");
        assert_eq!(b.view(1010.0)["total"]["cpu_cores_busy"], 1.6);
        assert!(b.known(1000.0 + 8.0 * 86400.0).is_empty());
    }

    #[test]
    fn a_post_needs_a_key_and_may_not_flood() {
        let mut b = Board::new(&json!({}), None, 0.0);
        assert_eq!(b.first("", 1.0).err().unwrap().0, 401);
        let auth = "Bearer abcdefghijklmnopqrst";
        let known = b.first(auth, 1.0).ok().unwrap();
        let body = report("x").to_string();
        assert_eq!(b.second(&known, None, body.as_bytes(), 1.0).0, 503);
        assert_eq!(b.second(&known, Some(false), body.as_bytes(), 1.0).0, 401);
        assert_eq!(b.first(auth, 2.0).ok().unwrap().ok, Some(false));
        assert_eq!(b.second(&known, Some(true), body.as_bytes(), 40.0).0, 200);
        for _ in 0..4 {
            assert!(b.first(auth, 3.0).is_ok());
        }
        assert_eq!(b.first(auth, 3.0).err().unwrap().0, 429);
    }
}
