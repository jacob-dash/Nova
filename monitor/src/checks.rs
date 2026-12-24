//! One look at one service. The same questions and the same words as app/dashboard.py (Monitor.simple and .probe).
//!
//! The looks go one after another, so each response time is the app's own. A heartbeat thread notes how late this
//! process ran during a look: a time taken while the PC was starved is taken again or left out. A timeout while the PC had
//! no processor time to spare repeats the last answer, for five minutes at most, instead of calling the app down. Nova
//! sees that by her own process standing still; this one is too light for that (it called Models and CRM down on
//! 2026-12-24 during builds at 99.8 %), so it reads the PC's load as well.
use std::collections::HashMap;
use std::net::{SocketAddr, TcpStream};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use serde::Deserialize;
use serde_json::{json, Map, Value};

use crate::cluster::Cluster;
use crate::kit::{cut, float, mono, num_json, number, round_to, text};
use crate::net::{Client, Fault, Reply};
use crate::pcs::Board;
use crate::trends::pick_health;

const LIMIT: Duration = Duration::from_millis(2500);
const BEAT: f64 = 0.01;
const STALL: f64 = 0.02;
const STARVED: f64 = 1.0;
const FULL: f64 = 0.97; // share of all processor time in use during a look that ran out of time
const KEEP_LAST: f64 = 300.0;
const EVENTS_EVERY: f64 = 60.0; // NewsMap's events of the day are megabytes for two numbers that hardly move

/// Notes the worst lateness of a short sleep while it is switched on (microseconds).
struct Beat {
    on: AtomicBool,
    at: AtomicU64,
    late: AtomicU64,
}

impl Beat {
    fn start() -> (Arc<Beat>, std::thread::Thread) {
        let beat = Arc::new(Beat { on: AtomicBool::new(false), at: AtomicU64::new(0), late: AtomicU64::new(0) });
        let own = beat.clone();
        let handle = std::thread::Builder::new().name("beat".into()).stack_size(64 * 1024).spawn(move || loop {
            if !own.on.load(Ordering::Relaxed) {
                std::thread::park();
                continue;
            }
            own.at.store((mono() * 1e6) as u64, Ordering::Relaxed);
            std::thread::sleep(Duration::from_secs_f64(BEAT));
            own.late.fetch_max((own.since() * 1e6) as u64, Ordering::Relaxed);
        }).expect("a thread can be started");
        (beat, handle.thread().clone())
    }
    fn since(&self) -> f64 {
        (mono() - self.at.load(Ordering::Relaxed) as f64 / 1e6 - BEAT).max(0.0)
    }
    fn worst(&self) -> f64 {
        (self.late.load(Ordering::Relaxed) as f64 / 1e6).max(self.since())
    }
}

/// Whether the PC had next to no processor time left between two readings. Too short a time says nothing.
fn full(before: (u64, u64), after: (u64, u64)) -> bool {
    let (idle, total) = (after.0.saturating_sub(before.0), after.1.saturating_sub(before.1));
    total > 0 && 1.0 - idle as f64 / total as f64 >= FULL
}

pub struct Looker {
    client: Client,
    pub cluster: Cluster,
    beat: Arc<Beat>,
    beater: std::thread::Thread,
    answered: HashMap<String, (f64, Value)>,
    /// The PC's (idle, total) processor time so far.
    load: fn() -> (u64, u64),
    events: Option<(f64, Value, usize)>,
}

fn headers_of(service: &Value) -> Vec<(String, String)> {
    service.get("headers").and_then(Value::as_object).into_iter().flatten()
        .filter_map(|(k, v)| Some((k.clone(), v.as_str()?.to_string()))).collect()
}

fn blank(service: &Value) -> Value {
    json!({"id": service["id"], "name": service["name"], "status": "down", "latency_ms": null, "metrics": {}, "detail": "No response", "data": {}})
}

fn ms(start: Instant) -> Value {
    json!(round_to(start.elapsed().as_secs_f64() * 1000.0, 1))
}

/// Nova's local key (app/local_token.py), new at each of her starts.
pub fn nova_token() -> String {
    let base = std::env::var_os("LOCALAPPDATA").map(std::path::PathBuf::from).unwrap_or_default();
    std::fs::read_to_string(base.join("waifu/nova-local.token")).unwrap_or_default().trim_start_matches('\u{feff}').trim().to_string()
}

/// Up when the health path answers with success, degraded when it says ok: false or answers with an error; with no
/// address, up when the port takes a connection.
fn simple(client: &mut Client, service: &Value) -> Value {
    let mut r = blank(service);
    let start = Instant::now();
    if text(service, "kind") == "tcp" {
        let port = float(service.get("port")).unwrap_or(0.0) as u16;
        r["checked"] = json!(format!("a TCP connection to 127.0.0.1:{port}"));
        match TcpStream::connect_timeout(&SocketAddr::from(([127, 0, 0, 1], port)), Duration::from_secs(2)) {
            Ok(_) => {
                r["status"] = json!("up");
                r["detail"] = json!("Port open");
                r["latency_ms"] = ms(start);
            }
            Err(e) => r["error"] = json!(cut(&format!("{}: {e}", if e.kind() == std::io::ErrorKind::TimedOut { "TimeoutError" } else { "OSError" }), 160)),
        }
        return r;
    }
    let base = text(service, "url").trim_end_matches('/');
    let path = match text(service, "health_path") { "" => "/", p => p };
    let path = if path.starts_with('/') { path.to_string() } else { format!("/{path}") };
    let answer = client.get(base, &path, &headers_of(service), LIMIT);
    r["url"] = json!(base);
    r["checked"] = json!(format!("GET {base}{path}"));
    match answer {
        Err(f) => r["error"] = json!(f.text()),
        Ok(reply) => {
            r["metrics"] = json!({"http": reply.status});
            let body: Option<Value> = if reply.body.len() < 200_000 { serde_json::from_slice(&reply.body).ok() } else { None };
            let said_no = body.as_ref().is_some_and(|b| b.get("ok") == Some(&Value::Bool(false)));
            if let Some(b) = &body {
                r["health"] = pick_health(b);
                if let Some(build) = r["health"].get("build").cloned() {
                    r["data"]["build"] = build;
                }
            }
            let (status, detail) = match (reply.ok(), said_no) {
                (true, false) => ("up", "Responding".to_string()),
                (true, true) => ("degraded", "Reports it is not ok".to_string()),
                _ => ("degraded", format!("HTTP {}", reply.status)),
            };
            r["status"] = json!(status);
            r["detail"] = json!(detail);
            r["latency_ms"] = ms(start);
        }
    }
    r
}

fn telemetry(reply: Result<Reply, Fault>, health: bool) -> Result<Vec<u8>, String> {
    let reply = reply.map_err(|f| f.text())?;
    if !(reply.ok() || (health && reply.status == 503)) {
        return Err(format!("ValueError: HTTP {}", reply.status));
    }
    Ok(reply.body)
}

fn object(body: &[u8]) -> Result<Value, String> {
    serde_json::from_slice::<Value>(body).ok().filter(Value::is_object).ok_or_else(|| "ValueError: Unexpected telemetry format".to_string())
}

#[derive(Deserialize)]
struct Events {
    events: Vec<Event>,
}
#[derive(Deserialize)]
struct Event {
    #[serde(default)]
    category: Value,
}

/// The day's events by category, the eight biggest first, without keeping the events themselves.
fn categories(body: &[u8]) -> Option<(Value, usize)> {
    let events: Events = serde_json::from_slice(body).ok()?;
    let mut counts: Vec<(String, usize)> = Vec::new();
    for e in &events.events {
        let label = cut(e.category.as_str().filter(|c| !c.is_empty()).unwrap_or("Other"), 40);
        match counts.iter_mut().find(|(l, _)| *l == label) {
            Some(known) => known.1 += 1,
            None => counts.push((label, 1)),
        }
    }
    counts.sort_by(|a, b| b.1.cmp(&a.1));
    let top: Vec<Value> = counts.into_iter().take(8).map(|(l, n)| json!({"label": l, "value": n})).collect();
    Some((json!(top), events.events.len()))
}

impl Looker {
    pub fn new() -> Looker {
        let (beat, beater) = Beat::start();
        Looker { client: Client::default(), cluster: Cluster::default(), beat, beater, answered: HashMap::new(), load: crate::win::processor_times, events: None }
    }

    /// Every service once, in order. progress is called after each one.
    pub fn all(&mut self, services: &[Value], board: &Mutex<Board>, progress: &dyn Fn()) -> Vec<Value> {
        self.beat.at.store((mono() * 1e6) as u64, Ordering::Relaxed);
        self.beat.on.store(true, Ordering::Relaxed);
        self.beater.unpark();
        let mut found: Vec<Option<Value>> = Vec::with_capacity(services.len());
        // The gateway answers for every site in the cluster. When it hangs, 25 looks of 2.5 s one after another
        // would hold up the alert by minutes: after a timeout the rest on that address are asked side by side.
        let mut hung: Vec<&str> = Vec::new();
        for s in services {
            if text(s, "kind") == "http" && hung.contains(&text(s, "url")) {
                found.push(None);
                continue;
            }
            let r = self.measured(s, board);
            if text(s, "kind") == "http" && text(&r, "error").split(':').next().is_some_and(|e| e.contains("Timeout")) {
                hung.push(text(s, "url"));
            }
            found.push(Some(r));
            progress();
        }
        let together: Vec<bool> = found.iter().map(Option::is_none).collect();
        let before = (self.load)();
        std::thread::scope(|scope| {
            for (at, s) in found.iter_mut().zip(services).filter(|(at, _)| at.is_none()) {
                scope.spawn(move || *at = Some(simple(&mut Client::default(), s)));
            }
        });
        self.beat.on.store(false, Ordering::Relaxed);
        progress();
        let full = full(before, (self.load)());
        let mut apps: Vec<Value> = found.into_iter().zip(services).zip(together)
            .filter_map(|((r, s), late)| if late { r.map(|r| self.settle(text(s, "id"), r, full)) } else { r }).collect();
        self.cluster.nova_db = None;
        if let (Some(app), Some(s)) = (apps.iter_mut().find(|a| text(a, "id") == "nova"), services.iter().find(|s| text(s, "id") == "nova")) {
            if text(app, "status") == "up" {
                self.nova_figures(app, text(s, "url"));
            }
        }
        apps
    }

    /// Nova's own figures: her database link, her build, the waiting human checks. Her open /healthz has the first
    /// two, for a Nova that does not know the other address yet.
    fn nova_figures(&mut self, app: &mut Value, base: &str) {
        let key = vec![("X-Nova-Token".to_string(), nova_token())];
        let own = self.client.get(base, "/api/monitor/own", &key, LIMIT).ok().filter(Reply::ok).and_then(|r| object(&r.body).ok());
        let Some(body) = own.or_else(|| object(&self.client.get(base, "/healthz", &[], LIMIT).ok()?.body).ok()) else { return };
        app["health"] = pick_health(&body);
        if let Some(build) = app["health"].get("build").cloned() {
            app["data"]["build"] = build;
        }
        if body.get("captcha").is_some_and(Value::is_object) {
            app["data"]["captcha"] = body["captcha"].clone();
        }
        self.cluster.nova_db = body.get("db").filter(|d| d.is_object()).map(|d| json!({"state": d["state"], "ready": d["ready"], "spooled": d["spooled"]}));
    }

    /// Keeps an answer, or gives the last one in place of a timeout that says more about the PC than about the app.
    fn settle(&mut self, id: &str, r: Value, starved: bool) -> Value {
        if !text(&r, "error").split(':').next().is_some_and(|e| e.contains("Timeout")) {
            self.answered.insert(id.to_string(), (mono(), r.clone()));
            return r;
        }
        match self.answered.get(id).filter(|a| starved && mono() - a.0 < KEEP_LAST) {
            Some((_, last)) => {
                let mut last = last.clone();
                last["latency_ms"] = Value::Null;
                last
            }
            None => r,
        }
    }

    fn measured(&mut self, service: &Value, board: &Mutex<Board>) -> Value {
        let id = text(service, "id").to_string();
        let mut r = Value::Null;
        for attempt in 0..2 {
            if attempt > 0 {
                std::thread::sleep(Duration::from_secs_f64(BEAT * 2.0));
            }
            self.beat.late.store(0, Ordering::Relaxed);
            let before = (self.load)();
            r = self.check(service, board);
            let late = self.beat.worst();
            let starved = late >= STARVED || full(before, (self.load)());
            r = self.settle(&id, r, starved);
            if r["latency_ms"].is_null() || late < STALL {
                return r;
            }
        }
        r["latency_ms"] = Value::Null;
        r
    }

    fn check(&mut self, service: &Value, board: &Mutex<Board>) -> Value {
        match text(service, "kind") {
            "http" | "tcp" => simple(&mut self.client, service),
            "cluster" => self.cluster.cluster_check(service),
            "hostlink" => self.cluster.hostlink_check(service),
            "pods" => self.cluster.pods_check(service),
            "pc" => board.lock().unwrap().check(service, crate::kit::now()),
            "newsmap" | "marketwall" | "nova" | "streamwall" => self.probe(service),
            // Also "game" (the game link, which Orbi replaced in 2026-12). Down, not "not set up": a service in the list
            // that nobody can check must not look like one that is fine.
            _ => {
                let mut r = blank(service);
                r["detail"] = json!("The monitor has no check for this kind of service");
                r
            }
        }
    }

    /// The apps with a reader of their own: what they answer has to look like them.
    fn probe(&mut self, service: &Value) -> Value {
        let mut r = blank(service);
        let kind = text(service, "kind").to_string();
        let base = text(service, "url").trim_end_matches('/').to_string();
        let mut headers = headers_of(service);
        if kind == "nova" {
            headers.push(("X-Nova-Token".into(), nova_token()));
        }
        let path = match kind.as_str() { "newsmap" => "/api/health", "marketwall" => "/api/board", "nova" => "/api/status", _ => "/api/state" };
        r["url"] = json!(base);
        r["checked"] = json!(format!("GET {base}{path}, which must answer with this app's usual data"));
        let start = Instant::now();
        let reply = self.client.get(&base, path, &headers, LIMIT);
        let latency = ms(start);
        let read = telemetry(reply, kind == "newsmap").and_then(|b| object(&b)).and_then(|d| match kind.as_str() {
            "newsmap" => newsmap(&mut r, &d),
            "marketwall" => marketwall(&mut r, &d),
            "nova" => nova(&mut r, &d),
            _ => streamwall(&mut r, &d),
        });
        if let Err(why) = read {
            r["error"] = json!(cut(&why, 160));
            return r;
        }
        r["latency_ms"] = latency;
        // Optional statistics failing must not invent zero values or hide the health above.
        let more = match kind.as_str() {
            "newsmap" => self.news_events(&mut r, &base, &headers),
            "marketwall" => telemetry(self.client.get(&base, "/api/extras", &headers, LIMIT), false).and_then(|b| object(&b)).map(|m| {
                let b = &m["breadth"];
                for (key, from) in [("advancing", "up"), ("declining", "down"), ("breadth_total", "of")] {
                    r["metrics"][key] = num_json(number(b.get(from)));
                }
                let sectors: Vec<Value> = m["sectors"].as_array().into_iter().flatten().filter(|s| s.is_object()).take(15)
                    .map(|s| json!({"label": cut(text(s, "name"), 50), "value": num_json(number(s.get("change")))})).collect();
                r["data"]["sectors"] = json!(sectors);
            }),
            "nova" => telemetry(self.client.get(&base, "/api/usage", &headers, LIMIT), false).and_then(|b| object(&b)).and_then(|m| {
                let today = m.get("today").filter(|t| t.is_object()).ok_or("ValueError: Missing usage")?;
                let (input, output) = (number(today.get("input")), number(today.get("output")));
                let both = input.zip(output).map(|(a, b)| a + b);
                for (key, v) in [("calls_today", number(today.get("calls"))), ("input_tokens_today", input), ("output_tokens_today", output), ("tokens_today", both)] {
                    r["metrics"][key] = num_json(v);
                }
                Ok(())
            }),
            _ => Ok(()),
        };
        if more.is_err() {
            r["data"]["stats_unavailable"] = json!(true);
        }
        r
    }

    fn news_events(&mut self, r: &mut Value, base: &str, headers: &[(String, String)]) -> Result<(), String> {
        if self.events.as_ref().is_none_or(|e| mono() - e.0 >= EVENTS_EVERY) {
            let body = telemetry(self.client.get(base, "/api/events?hours=24", headers, LIMIT), false)?;
            let (top, n) = categories(&body).ok_or("ValueError: Missing events")?;
            self.events = Some((mono(), top, n));
        }
        if let Some((_, top, n)) = &self.events {
            r["data"]["categories"] = top.clone();
            r["metrics"]["events_24h"] = json!(n);
        }
        Ok(())
    }
}

fn set(r: &mut Value, status: &str, detail: &str) {
    r["status"] = json!(status);
    r["detail"] = json!(detail);
}

fn newsmap(r: &mut Value, d: &Value) -> Result<(), String> {
    let (Some(ok), Some(events)) = (d.get("ok").and_then(Value::as_bool), number(d.get("events"))) else {
        return Err("ValueError: Unexpected health data".into());
    };
    let problems: Vec<String> = d["problems"].as_array().into_iter().flatten().take(3)
        .map(|p| cut(&p.as_str().map_or_else(|| p.to_string(), str::to_string), 120)).collect();
    let words = if problems.is_empty() { "App reports degraded health".to_string() } else { problems.join("; ") };
    set(r, if ok { "up" } else { "degraded" }, if ok { "Healthy" } else { &words });
    r["metrics"] = json!({"events": num_json(Some(events)), "queued": num_json(number(d.get("queued"))), "uptime_seconds": num_json(number(d.get("uptimeSec")))});
    let triage = match text(d, "triage") { "" => "Unknown", t => t };
    r["data"] = json!({"triage": cut(triage, 40), "last_poll": d["lastPollAt"], "last_triage": d["lastTriageAt"]});
    Ok(())
}

fn marketwall(r: &mut Value, d: &Value) -> Result<(), String> {
    let tiles: Vec<&Value> = d["tiles"].as_array().ok_or("ValueError: Unexpected market data")?.iter().filter(|t| t.is_object()).collect();
    let priced: Vec<&&Value> = tiles.iter().filter(|t| number(t.get("price")).is_some()).collect();
    let changes: Vec<f64> = priced.iter().filter_map(|t| number(t.get("change"))).collect();
    let average = (!changes.is_empty()).then(|| round_to(changes.iter().sum::<f64>() / changes.len() as f64, 3));
    let open = |t: &Value| t.get("open") == Some(&Value::Bool(true));
    r["metrics"] = json!({"tracked": tiles.len(), "priced": priced.len(), "open": tiles.iter().filter(|t| open(t)).count(), "average_change": average});
    let list: Vec<Value> = tiles.iter().take(30).map(|t| {
        let symbol = match text(t, "symbol") { "" => "?", s => s };
        json!({"symbol": cut(symbol, 20), "price": num_json(number(t.get("price"))), "change": num_json(number(t.get("change"))),
               "updated": num_json(number(t.get("at"))), "open": open(t)})
    }).collect();
    r["data"] = json!({"watchlist": list, "range": cut(text(d, "range"), 20)});
    set(r, "up", "Responding");
    Ok(())
}

fn nova(r: &mut Value, d: &Value) -> Result<(), String> {
    let boot = float(d.get("boot")).filter(|b| *b != 0.0);
    let (Some(boot), false) = (boot, text(d, "name").is_empty()) else { return Err("ValueError: Unexpected Nova status".into()) };
    r["metrics"] = json!({"uptime_seconds": (crate::kit::now() - boot).max(0.0)});
    let flag = |k: &str| d.get(k).is_some_and(crate::kit::truthy);
    r["data"] = json!({"tts": flag("tts"), "stt": flag("stt")});
    set(r, "up", "Responding");
    Ok(())
}

fn streamwall(r: &mut Value, d: &Value) -> Result<(), String> {
    let all = d["slots"].as_array().ok_or("ValueError: Unexpected stream state")?;
    let slots: Vec<&Value> = all.iter().filter(|s| s.is_object()).collect();
    let has_live = slots.iter().any(|s| s.get("live").is_some_and(Value::is_boolean));
    let live = has_live.then(|| slots.iter().filter(|s| s["live"] == json!(true)).count());
    r["metrics"] = json!({"filled": slots.len(), "capacity": all.len(), "live": live, "topics": d["topics"].as_array().map_or(0, Vec::len)});
    let shown: Vec<Value> = all.iter().take(36).enumerate().map(|(i, s)| {
        if !s.is_object() {
            return Value::Null;
        }
        let title = match text(s, "title") { "" => "Untitled stream", t => t };
        let channel = match text(s, "channel") { "" => text(s, "place"), c => c };
        json!({"index": i, "title": cut(title, 120), "channel": cut(channel, 60), "live": s.get("live").filter(|l| l.is_boolean()),
               "audio": d["audio"].as_u64() == Some(i as u64)})
    }).collect();
    let flag = |k: &str| d.get(k).is_some_and(crate::kit::truthy);
    let mut data = Map::new();
    for k in ["auto", "ai", "choosing"] {
        data.insert(k.into(), json!(flag(k)));
    }
    data.insert("layout".into(), json!(cut(match text(d, "layout") { "" => "grid", l => l }, 30)));
    data.insert("slots".into(), json!(shown));
    r["data"] = Value::Object(data);
    set(r, "up", "Responding");
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{Read, Write};
    use std::net::TcpListener;

    /// Answers every connection with this text, or never when it is None.
    fn app(answer: Option<&'static str>) -> String {
        let door = TcpListener::bind("127.0.0.1:0").unwrap();
        let base = format!("http://127.0.0.1:{}", door.local_addr().unwrap().port());
        std::thread::spawn(move || {
            let mut kept = Vec::new();
            for mut s in door.incoming().flatten() {
                match answer {
                    Some(a) => {
                        let _ = s.read(&mut [0u8; 2048]);
                        let _ = write!(s, "HTTP/1.1 200 OK\r\nContent-Length: {}\r\n\r\n{a}", a.len());
                    }
                    None => kept.push(s),
                }
            }
        });
        base
    }

    fn board() -> Mutex<Board> {
        Mutex::new(Board::new(&json!({}), None, 0.0))
    }

    #[test]
    fn up_degraded_and_down() {
        let (good, bad) = (app(Some("{\"ok\":true,\"db\":{\"up\":true,\"pending\":3}}")), app(Some("{\"ok\":false}")));
        let services = [json!({"id": "a", "name": "A", "kind": "http", "url": good}), json!({"id": "b", "name": "B", "kind": "http", "url": bad}),
                        json!({"id": "c", "name": "C", "kind": "http", "url": "http://127.0.0.1:1"}),
                        json!({"id": "d", "name": "D", "kind": "http", "url": "http://example.com"})];
        let apps = Looker::new().all(&services, &board(), &|| {});
        let status: Vec<&str> = apps.iter().map(|a| text(a, "status")).collect();
        assert_eq!(status, ["up", "degraded", "down", "down"]);
        assert_eq!(apps[0]["health"]["db"]["pending"], 3);
        assert!(text(&apps[3], "error").contains("local origins"));
    }

    #[test]
    fn a_gateway_that_hangs_does_not_hold_up_the_look() {
        let base = app(None);
        let services: Vec<Value> = (0..20).map(|i| json!({"id": format!("s{i}"), "name": "S", "kind": "http", "url": base})).collect();
        let start = Instant::now();
        let apps = Looker::new().all(&services, &board(), &|| {});
        assert!(apps.len() == 20 && apps.iter().all(|a| text(a, "status") == "down"));
        assert!(start.elapsed() < Duration::from_secs(9), "{:?}", start.elapsed());
    }

    /// An app that answers at first and then never again.
    fn dying() -> String {
        let door = TcpListener::bind("127.0.0.1:0").unwrap();
        let base = format!("http://127.0.0.1:{}", door.local_addr().unwrap().port());
        std::thread::spawn(move || {
            let mut kept = Vec::new();
            for (n, mut s) in door.incoming().flatten().enumerate() {
                if n == 0 {
                    let _ = s.read(&mut [0u8; 2048]);
                    let _ = write!(s, "HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: 0\r\n\r\n");
                } else {
                    kept.push(s);
                }
            }
        });
        base
    }

    #[test]
    fn a_timeout_on_a_full_pc_repeats_the_last_answer_for_a_while() {
        static CLOCK: AtomicU64 = AtomicU64::new(0);
        static IDLE: AtomicU64 = AtomicU64::new(0);
        fn load() -> (u64, u64) {
            let t = CLOCK.fetch_add(100, Ordering::Relaxed);
            (t * IDLE.load(Ordering::Relaxed) / 100, t)
        }
        let services = [json!({"id": "a", "name": "A", "kind": "http", "url": dying()})];
        let mut l = Looker::new();
        l.load = load;
        let look = |l: &mut Looker| text(&l.all(&services, &board(), &|| {})[0], "status").to_string();
        assert_eq!(look(&mut l), "up");
        assert_eq!(look(&mut l), "up"); // the PC is full: its last answer
        l.answered.get_mut("a").unwrap().0 -= KEEP_LAST;
        assert_eq!(look(&mut l), "down"); // but not for ever
        l.answered.get_mut("a").unwrap().0 = mono();
        IDLE.store(50, Ordering::Relaxed);
        assert_eq!(look(&mut l), "down"); // the PC has time to spare: it is the app
    }
}
