//! `nova-monitor replay`: a timeline on stdin, the decisions on stdout, one JSON line each. No clock, no files, no
//! network. tests/test_monitor_parity.py sends the same timeline through the Python classes and compares.
//!
//! First line: {"cfg", "boot"}. Then one line per look: {"now", "minute", "apps", "services", "send_ok", "bridge",
//! "scan", "start_ok", "threads", "pause"}. Answer: {"lines", "messages", "alerts", "repairs", "snap", "beat"}.
use std::collections::HashMap;
use std::io::BufRead;
use std::sync::{Arc, Mutex};

use serde_json::{json, Value};

use crate::alerts::{Alerter, BridgeWatch};
use crate::kit::{float, text, truthy};
use crate::repair::{Action, Repairer};
use crate::win::{Process, Scan};

fn scan_of(v: &Value) -> Option<Scan> {
    let mut scan = Scan::default();
    for (port, pids) in v.get("listeners")?.as_object()? {
        let pids = pids.as_array()?.iter().filter_map(Value::as_u64).map(|p| p as u32).collect();
        scan.listeners.insert(port.parse().ok()?, pids);
    }
    for (pid, p) in v.get("procs")?.as_object()? {
        let p = Process { name: p[0].as_str()?.into(), command: p[1].as_str()?.into(), started: p[2].as_f64()? };
        scan.procs.insert(pid.parse().ok()?, p);
    }
    Some(scan)
}

pub fn run() {
    let mut input = std::io::stdin().lock().lines().map_while(Result::ok);
    let head: Value = serde_json::from_str(&input.next().unwrap_or_default()).expect("the first line is JSON");
    let boot = float(head.get("boot")).unwrap_or(0.0);
    let messages: Arc<Mutex<Vec<Value>>> = Default::default();
    let ok = Arc::new(Mutex::new(true));
    let bridge: Arc<Mutex<&'static str>> = Arc::new(Mutex::new("full"));
    let (sent, works, runs) = (messages.clone(), ok.clone(), bridge.clone());
    let nowhere = std::env::temp_dir().join("nova-monitor-replay-has-no-outbox");
    let watch = BridgeWatch::new(nowhere, Box::new(move || *runs.lock().unwrap()));
    let mut alerts = Alerter::new(&head["cfg"], None, boot, Some(watch), Box::new(move |m, k| {
        let works = *works.lock().unwrap();
        if works {
            sent.lock().unwrap().push(json!([m, k]));
        }
        works
    }));
    let mut repairs = Repairer::new(&head["cfg"], None, boot);
    let mut n = 0;
    repairs.new_id = Box::new(move |_| {
        n += 1;
        format!("id{n}")
    });
    for line in input {
        let look: Value = serde_json::from_str(&line).expect("a look is JSON");
        let now = float(look.get("now")).unwrap();
        (alerts.now, alerts.minute, repairs.now) = (now, look["minute"].as_i64().unwrap_or(720), now);
        *ok.lock().unwrap() = look.get("send_ok").is_none_or(truthy);
        *bridge.lock().unwrap() = match look.get("bridge").and_then(Value::as_str) {
            Some("fallback") => "fallback",
            Some("none") => "none",
            Some("unknown") => "unknown",
            _ => "full",
        };
        if let Some(p) = look.get("pause").filter(|p| p.is_object()) {
            repairs.pause(p["service"].as_str(), p["minutes"].as_f64(), p["on"] == json!(true));
        }
        let services: HashMap<String, Value> = look["services"].as_array().into_iter().flatten().map(|s| (text(s, "id").to_string(), s.clone())).collect();
        let apps = look["apps"].as_array().cloned().unwrap_or_default();
        repairs.observe(&apps, &services, scan_of(&look["scan"]).as_ref());
        let mut briefs = Vec::new();
        for action in std::mem::take(&mut repairs.actions) {
            match action {
                Action::Dispatch { job, payload } => {
                    briefs.push(payload);
                    let ok = look.get("start_ok").is_none_or(truthy);
                    repairs.dispatched(&job, if ok { Ok(json!({"thread": format!("t-{job}"), "project": "p"})) } else { Err("RuntimeError: no".into()) });
                }
                Action::Poll { threads } => {
                    let all = &look["threads"];
                    let seen: serde_json::Map<String, Value> = threads.into_iter().filter_map(|t| Some((t.clone(), all.get(&t).or(all.get("*"))?.clone()))).collect();
                    repairs.polled(&Value::Object(seen));
                }
            }
        }
        for (kind, job, words) in std::mem::take(&mut repairs.news) {
            alerts.repair_event(&kind, &job, &words);
        }
        let no_alert = |id: &str| services.get(id).is_some_and(|s| s.get("alert") == Some(&Value::Bool(false)));
        let lines = alerts.observe(&apps, &no_alert);
        alerts.tick();
        let snap: Vec<Value> = apps.iter().map(|a| repairs.snapshot(text(a, "id"))).collect();
        let answer = json!({"lines": lines, "messages": std::mem::take(&mut *messages.lock().unwrap()), "alerts": alerts.state(),
                            "repairs": repairs.state(), "snap": snap, "briefs": briefs, "beat": alerts.heartbeat_due().is_some()});
        println!("{answer}");
    }
}

/// {"snapshot", "layout", "pcs_public", "icons"} -> what the public page would draw.
pub fn clean() {
    let v: Value = serde_json::from_reader(std::io::stdin().lock()).expect("JSON on stdin");
    let snap = &v["snapshot"];
    let mut buckets = crate::status::Buckets::new();
    for (id, rows) in snap["series"].as_object().into_iter().flatten() {
        for r in rows.as_array().into_iter().flatten() {
            let n = |i: usize| r[i].as_f64().unwrap_or(0.0);
            let row = [n(1), n(2), n(3), n(4), if r[4].is_null() { 0.0 } else { 1.0 }, n(5)];
            buckets.entry(n(0) as i64).or_default().insert(std::sync::Arc::from(id.as_str()), row);
        }
    }
    let pcs = truthy(&v["pcs_public"]);
    let icons = v["icons"].as_object().into_iter().flatten().filter_map(|(k, i)| Some((k.clone(), i.as_str()?.to_string()))).collect();
    let wanted = |id: &str| crate::kit::listed(v["layout"].get("public"), id) || (pcs && crate::pcs::is_pc(id));
    let apps = snap["apps"].as_array().cloned().unwrap_or_default();
    println!("{}", crate::status::clean(float(snap.get("time")).unwrap_or(0.0), &apps, &crate::status::series(&buckets, &wanted), &v["layout"], pcs, &icons));
}
