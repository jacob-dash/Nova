//! Nova's App Monitor as a process of its own (docs/monitor.md).
//!
//!   nova-monitor [--root <the waifu checkout>] [--home <folder with config.json and data>]
//!                                                 run; live or shadow, as config.json's "monitor_service" says
//!                                                 (without --home both are the checkout's; a trial has its own)
//!   nova-monitor replay                           a timeline on stdin, its decisions on stdout (for the tests)
//!   nova-monitor clean                            a snapshot on stdin, what the public page shows of it on stdout
//!
//! Exit codes: 0 the settings gave it another role or port (start it again), 2 no readable config.json, 3 its port is
//! taken (another copy runs).
mod alerts;
mod checks;
mod cluster;
mod kit;
mod net;
mod pcs;
mod repair;
mod replay;
mod server;
#[allow(clippy::all)]
mod sphere_auth;
mod status;
mod trends;
mod win;

use std::collections::HashMap;
use std::net::TcpListener;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex, OnceLock};
use std::time::Duration;

use serde_json::{json, Value};

use alerts::{Alerter, BridgeWatch};
use checks::Looker;
use kit::{float, local_minute, log, mono, mtime, now, read_json, setting, text, write_json};
use pcs::Board;
use repair::{Action, Repairer};
use server::{Request, Response};
use status::{Buckets, Site, Source};

const INTERVAL: f64 = 15.0;
const BUCKET: f64 = 300.0;
const WINDOW: f64 = 24.0 * 3600.0;
const STUCK_AFTER: f64 = 90.0; // no single check may take this long
const SCAN_EVERY: f64 = 30.0;
const STATE_FILES: [&str; 5] = ["phone-alerts.json", "service-repair.json", "dashboard-history.json", "ops_watch.json", "error_watch.json"];

fn as_object(v: Option<&Value>) -> Value {
    v.filter(|x| x.is_object()).cloned().unwrap_or_else(|| json!({}))
}

fn is_live(cfg: &Value) -> bool {
    as_object(cfg.get("monitor_service")).get("enabled") == Some(&Value::Bool(true))
}

fn port_of(cfg: &Value, key: &str, default: u16) -> u16 {
    float(cfg.get(key)).filter(|p| *p > 0.0 && *p < 65536.0).map_or(default, |p| p as u16)
}

fn api_port(cfg: &Value) -> u16 {
    port_of(&as_object(cfg.get("monitor_service")), "port", 8784)
}

struct State {
    cfg: Value,
    time: f64,
    apps: Vec<Value>,
    buckets: Buckets,
    ids: HashMap<String, Arc<str>>,
    layout: Value,
    services: Vec<Value>,
    watch: Vec<PathBuf>, // files whose change means the service list has to be read again
    repairs: Repairer,
    alerts: Alerter,
}

struct App {
    root: PathBuf,
    config: PathBuf,
    data: PathBuf, // where this copy keeps its state
    shadow: bool,
    state: Mutex<State>,
    board: Mutex<Board>,
    site: Site,
    jobs: Mutex<HashMap<&'static str, Job>>,
    polling: AtomicBool,
}

/// How a kind of helper run is doing.
#[derive(Default)]
struct Job {
    running: bool,
    next: f64,
    failing_since: Option<f64>,
    told: bool,
}

/// What /healthz says; it answers from the first second, long before the state is loaded.
struct Pulse {
    beat: AtomicU64, // mono, in ms, of the last sign of progress
    looked: AtomicU64,
    waiting: AtomicBool,
    app: OnceLock<Arc<App>>,
}

impl Pulse {
    fn touch(&self) {
        self.beat.store((mono() * 1000.0) as u64, Ordering::Relaxed);
    }
}

fn answer(words: Value) -> Response {
    let mut r = Response::new(200, "application/json", words.to_string());
    r.set("Cache-Control", "no-store");
    r
}

fn refuse(status: u16, why: &str) -> Response {
    Response::new(status, "application/json", json!({"error": why}).to_string())
}

/// The loopback API (docs/monitor.md). Only this PC by its own name, and only with Nova's local key, except for
/// /healthz and the status page's own files.
fn api(req: &Request, pulse: &Pulse, port: u16) -> Response {
    let host = req.header("host").to_ascii_lowercase();
    if host != format!("127.0.0.1:{port}") && host != format!("localhost:{port}") {
        return refuse(421, "unknown host");
    }
    if req.path == "/healthz" {
        let stale = mono() - pulse.beat.load(Ordering::Relaxed) as f64 / 1000.0;
        let looked = pulse.looked.load(Ordering::Relaxed);
        let (private, working) = win::memory_mb();
        let role = if pulse.waiting.load(Ordering::Relaxed) { "waiting" } else if pulse.app.get().is_some_and(|a| a.shadow) { "shadow" } else { "live" };
        // "ok" is for the keeper: a restart helps against a stuck copy, not against a service list that cannot be read.
        // Whether anything was looked at lately is "last_look", which Nova watches (app/monitor_client.py).
        let ok = stale < STUCK_AFTER;
        let body = json!({"ok": ok, "role": role, "last_look": if looked > 0 { json!(looked) } else { Value::Null }, "stale_seconds": stale.round(),
                          "build": {"commit": option_env!("NOVA_MONITOR_COMMIT"), "dirty": option_env!("NOVA_MONITOR_DIRTY").map(|d| d == "1")},
                          "private_mb": private, "working_mb": working});
        let mut r = Response::new(if ok { 200 } else { 503 }, "application/json", body.to_string());
        r.set("Cache-Control", "no-store");
        return r;
    }
    let Some(app) = pulse.app.get() else { return refuse(503, "waiting for the status port") };
    if req.path == "/status" || req.path.starts_with("/status/") {
        return app.site.answer(req, &**app, true);
    }
    let key = checks::nova_token();
    let given = req.header("x-nova-token");
    if key.is_empty() || ring::digest::digest(&ring::digest::SHA256, given.as_bytes()).as_ref() != ring::digest::digest(&ring::digest::SHA256, key.as_bytes()).as_ref() {
        return refuse(403, "Nova's local key is needed");
    }
    match (req.method.as_str(), req.path.as_str()) {
        ("GET", "/api/dashboard") => {
            let mut r = Response::new(200, "application/json", app.snapshot(true));
            r.set("Cache-Control", "no-store");
            r
        }
        ("GET", "/api/apps") => Response::new(200, "application/json", app.snapshot(false)),
        ("GET", "/api/repair") => answer(app.state.lock().unwrap().repairs.report()),
        ("POST", "/api/repair/pause" | "/api/repair/told") => {
            let Ok(asked) = serde_json::from_slice::<Value>(&req.body) else { return refuse(400, "not JSON") };
            let mut state = app.state.lock().unwrap();
            state.repairs.now = now();
            if req.path.ends_with("told") {
                let ids: Vec<String> = asked["ids"].as_array().into_iter().flatten().filter_map(|i| i.as_str().map(str::to_string)).collect();
                state.repairs.told(&ids);
            } else {
                let service = asked["service"].as_str().filter(|s| !s.is_empty());
                state.repairs.pause(service, float(asked.get("minutes")), asked["on"] != json!(false));
            }
            answer(state.repairs.report())
        }
        _ => refuse(404, "not found"),
    }
}

impl Source for App {
    fn time(&self) -> f64 {
        self.state.lock().unwrap().time
    }
    fn page(&self, icons: &HashMap<String, String>) -> String {
        let public = self.board.lock().unwrap().public();
        let s = self.state.lock().unwrap();
        let wanted = |id: &str| kit::listed(s.layout.get("public"), id) || (public && pcs::is_pc(id));
        status::clean(s.time, &s.apps, &status::series(&s.buckets, &wanted), &s.layout, public, icons)
    }
    fn layout(&self) -> Value {
        self.state.lock().unwrap().layout.clone()
    }
    fn board(&self) -> &Mutex<Board> {
        &self.board
    }
    fn settings(&self) -> (String, Vec<u64>, String) {
        let s = self.state.lock().unwrap();
        let ids = match s.cfg.get("github_user_ids") {
            Some(Value::Array(a)) => a.clone(),
            Some(one) => vec![one.clone()],
            None => Vec::new(),
        };
        let owners = ids.iter().filter_map(|i| i.as_u64().or_else(|| i.as_str()?.trim().parse().ok())).collect();
        let metrics = match text(&s.cfg, "metrics_url") { "" => "http://127.0.0.1:8890", u => u }.trim_end_matches('/').to_string();
        (text(&s.cfg, "status_hostname").trim().trim_matches('.').to_ascii_lowercase(), owners, metrics)
    }
}

impl App {
    fn new(root: &Path, home: &Path, cfg: Value) -> App {
        let live = home.join("data");
        let shadow = !is_live(&cfg);
        let data = if shadow { live.join("monitor-shadow") } else { live.clone() };
        if shadow {
            // A shadow starts from what the live monitor knows now, so its decisions can be compared with hers.
            let _ = std::fs::create_dir_all(&data);
            for name in STATE_FILES {
                let _ = std::fs::copy(live.join(name), data.join(name));
            }
        }
        let at = now();
        let outbox = data.join("discord/outbox");
        kit::sweep(&data, &STATE_FILES);
        // The bridge posts from the live outbox, whoever is asking.
        let bridge = BridgeWatch::new(live.join("discord/outbox"), Box::new(alerts::running_bridge));
        let send = Box::new(move |words: &str, kind: &str| {
            log(&format!("[phone alerts] {kind}: {}", words.replace('\n', " / ")));
            alerts::outbox_post(&outbox, words, kind)
        });
        let mut repairs = Repairer::new(&cfg, Some(data.join("service-repair.json")), at);
        repairs.shadow = shadow;
        let mut board = Board::new(&cfg, Some(live.join("pcs.json")), at);
        board.shadow = shadow;
        let mut state = State {
            time: 0.0, apps: Vec::new(), buckets: Buckets::new(), ids: HashMap::new(), layout: json!({}), services: Vec::new(), watch: Vec::new(),
            repairs, alerts: Alerter::new(&cfg, Some(data.join("phone-alerts.json")), at, Some(bridge), send), cfg,
        };
        if let Some(saved) = read_json(&data.join("dashboard-history.json")) {
            state.load_history(&saved, at);
        }
        if let Some(kept) = read_json(&data.join("monitor-services.json")) {
            state.take_services(&kept);
        }
        App { root: root.to_path_buf(), config: home.join("config.json"), data, shadow, state: Mutex::new(state), board: Mutex::new(board), site: Site::new(root), jobs: Mutex::default(), polling: AtomicBool::new(false) }
    }

    fn snapshot(&self, with_series: bool) -> String {
        let s = self.state.lock().unwrap();
        let series = if with_series { status::series(&s.buckets, &|_| true) } else { "{}".into() };
        format!("{{\"time\":{},\"apps\":{},\"repair\":{},\"services\":{},\"series\":{series},\"interval\":15,\"bucket_seconds\":300,\"window_seconds\":86400}}",
                s.time, json!(s.apps), s.repairs.summary(), if with_series { "null".into() } else { json!(s.services).to_string() })
    }

    fn save_history(&self) {
        let text = {
            let s = self.state.lock().unwrap();
            let mut out = String::from("{\"buckets\":{");
            for (n, (start, rows)) in s.buckets.iter().enumerate() {
                out += &format!("{}\"{start}\":{{", if n > 0 { "," } else { "" });
                for (n, (id, r)) in rows.iter().enumerate() {
                    out += &format!("{}{}:[{},{},{},{},{},{}]", if n > 0 { "," } else { "" }, json!(id.as_ref()), r[0], r[1], r[2], kit::round_to(r[3], 1), r[4], r[5]);
                }
                out.push('}');
            }
            out + "}}"
        };
        if let Err(e) = kit::write_atomic(&self.data.join("dashboard-history.json"), text.as_bytes()) {
            log(&format!("[monitor] history not saved: {}", e.kind()));
        }
    }

    /// One look at everything, and what follows from it.
    fn look(self: &Arc<App>, looker: &mut Looker, scan: &mut (f64, Option<win::Scan>), pulse: &Pulse) {
        let services = self.state.lock().unwrap().services.clone();
        if services.is_empty() {
            // The helper has not read the list yet; Job::after speaks up when it cannot, and that has to get out.
            let mut s = self.state.lock().unwrap();
            (s.alerts.now, s.alerts.minute) = (now(), local_minute());
            s.alerts.tick();
            return;
        }
        let mut apps = looker.all(&services, &self.board, &|| pulse.touch());
        let wants = self.state.lock().unwrap().repairs.wants_scan(&apps);
        if !wants {
            scan.1 = None;
        } else if scan.1.is_none() || mono() - scan.0 > SCAN_EVERY {
            *scan = (mono(), Some(win::scan()));
        }
        let by_id: HashMap<String, Value> = services.iter().map(|s| (text(s, "id").to_string(), s.clone())).collect();
        let mut state = self.state.lock().unwrap();
        let s = &mut *state;
        let at = now();
        s.record(at, &apps);
        s.repairs.now = at;
        (s.alerts.now, s.alerts.minute) = (at, local_minute());
        s.repairs.observe(&apps, &by_id, scan.1.as_ref());
        s.pass_news();
        if s.repairs.enabled() {
            for app in &mut apps {
                app["repair"] = s.repairs.snapshot(text(app, "id"));
            }
        }
        s.alerts.observe(&apps, &|id| by_id.get(id).is_some_and(|x| x.get("alert") == Some(&Value::Bool(false))));
        s.alerts.tick();
        if !self.shadow {
            if let Some(url) = s.alerts.heartbeat_due() {
                std::thread::spawn(move || {
                    if let Err(why) = net::ping(&url) {
                        log(&format!("[phone alerts] heartbeat failed: {why}"));
                    }
                });
            }
        }
        (s.time, s.apps) = (at, apps);
        pulse.looked.store(at as u64, Ordering::Relaxed);
        let actions = std::mem::take(&mut s.repairs.actions);
        drop(state);
        for action in actions {
            let app = self.clone();
            std::thread::spawn(move || app.act(action));
        }
    }

    fn act(&self, action: Action) {
        let (job, answer) = match action {
            Action::Dispatch { job, payload } => (Some(job), self.helper("dispatch", &payload, 200)),
            Action::Poll { threads } => {
                if self.polling.swap(true, Ordering::Relaxed) {
                    return; // T3 Code is slow: the last question is still open
                }
                let answer = self.helper("poll", &json!({"threads": threads}), 200);
                self.polling.store(false, Ordering::Relaxed);
                (None, answer)
            }
        };
        let mut s = self.state.lock().unwrap();
        s.repairs.now = now();
        (s.alerts.now, s.alerts.minute) = (now(), local_minute());
        match (job, answer) {
            (Some(job), Ok(a)) if a.get("error").is_none() => s.repairs.dispatched(&job, Ok(a)),
            (Some(job), Ok(a)) => s.repairs.dispatched(&job, Err(text(&a, "error").to_string())),
            (Some(job), Err(why)) => {
                log(&format!("[service repair] {why}"));
                s.repairs.dispatched(&job, Err("The helper that talks to T3 Code did not finish, so the job may or may not have started.".into()));
            }
            (None, Ok(a)) => s.repairs.polled(&a["threads"]),
            (None, Err(why)) => log(&format!("[service repair] {why}")), // asked again; the job's time limit still runs
        }
        s.pass_news();
    }

    /// `python -m app.monitor_job <what>`: JSON in, its last line of output is JSON. The words of a failure are for the
    /// log only (they may hold paths).
    fn helper(&self, what: &str, input: &Value, seconds: u64) -> Result<Value, String> {
        let base = std::env::var_os("LOCALAPPDATA").map(PathBuf::from).unwrap_or_default();
        let python = std::env::var("NOVA_PYTHON").unwrap_or_else(|_| base.join("waifu/venv/Scripts/python.exe").to_string_lossy().into_owned());
        let data = self.data.to_string_lossy().into_owned();
        let config = self.config.to_string_lossy().into_owned();
        let args = ["-m", "app.monitor_job", what, "--data", &data, "--config", &config];
        match net::run(&python, &args, Some(&self.root), Some(input.to_string().as_bytes()), Duration::from_secs(seconds)) {
            Err(net::CmdFault::Late) => Err(format!("helper {what} took over {seconds} s")),
            Err(net::CmdFault::Os(e)) => Err(format!("helper {what} did not start: {e}")),
            Ok((code, out, err)) => {
                let out = String::from_utf8_lossy(&out);
                let last = out.trim().lines().last().and_then(|l| serde_json::from_str::<Value>(l).ok()).filter(Value::is_object);
                match (code, last) {
                    (0, Some(v)) => Ok(v),
                    _ => Err(format!("helper {what} failed ({code}): {}", kit::cut(String::from_utf8_lossy(&err).trim().lines().last().unwrap_or(""), 300))),
                }
            }
        }
    }

    /// Runs a kind of helper on a thread when it is due; one of each kind at a time.
    fn start_job(self: &Arc<App>, what: &'static str, every: f64) {
        {
            let mut jobs = self.jobs.lock().unwrap();
            let job = jobs.entry(what).or_default();
            if job.running || mono() < job.next {
                return;
            }
            job.running = true;
        }
        let app = self.clone();
        std::thread::spawn(move || {
            let input = if what == "services" { json!({"pcs": app.board.lock().unwrap().known(now())}) } else { json!({}) };
            let mut answer = app.helper(what, &input, 240);
            if what == "services" {
                answer = answer.and_then(|found| {
                    if !found["services"].as_array().is_some_and(|s| !s.is_empty()) {
                        return Err("helper services gave an empty list".into());
                    }
                    if let Err(e) = write_json(&app.data.join("monitor-services.json"), &found) {
                        log(&format!("[monitor] service list not kept: {}", e.kind()));
                    }
                    app.state.lock().unwrap().take_services(&found);
                    Ok(found)
                });
            }
            if let Err(why) = &answer {
                log(&format!("[monitor] {why}"));
            }
            let failed = answer.is_err();
            let words = {
                let mut jobs = app.jobs.lock().unwrap();
                let job = jobs.entry(what).or_default();
                job.running = false;
                job.next = mono() + if failed { every.min(60.0) } else { every };
                job.after(what, failed, mono())
            };
            if let Some(words) = words {
                let mut s = app.state.lock().unwrap();
                (s.alerts.now, s.alerts.minute) = (now(), local_minute());
                s.alerts.deliver(&[words], false, "alert");
            }
        });
    }

    /// What reads the files the service list is made from, when one of them changed or another PC came or went.
    fn list_stamp(&self) -> (Vec<Option<u128>>, Vec<(String, String)>) {
        let watch = self.state.lock().unwrap().watch.clone();
        (watch.iter().map(|p| mtime(p)).collect(), self.board.lock().unwrap().known(now()))
    }
}

impl Job {
    /// The line to send when a kind of helper keeps failing, and when it works again. Until then nobody looks at
    /// what it looks at, and that must not pass for "all is well".
    fn after(&mut self, what: &str, failed: bool, at: f64) -> Option<String> {
        let covers = match what {
            "errors" => "new errors inside the apps",
            "ops" => "backups, the restore test, undeployed work and memory growth",
            _ => "which services to watch (the last known list is used)",
        };
        if !failed {
            self.failing_since = None;
            return std::mem::take(&mut self.told).then(|| format!("**Checked again:** {covers}."));
        }
        let since = *self.failing_since.get_or_insert(at);
        if self.told || at - since < 900.0 {
            return None;
        }
        self.told = true;
        Some(format!("**Not being checked** for {}: {covers}. The monitor's helper keeps failing.", alerts::span(at - since)))
    }
}

impl State {
    fn take_services(&mut self, found: &Value) {
        self.services = found["services"].as_array().cloned().unwrap_or_default();
        self.layout = found["layout"].clone();
        self.watch = found["watch"].as_array().into_iter().flatten().filter_map(|p| p.as_str().map(PathBuf::from)).collect();
    }

    fn load_history(&mut self, saved: &Value, at: f64) {
        for (start, rows) in saved["buckets"].as_object().into_iter().flatten() {
            let Some(start) = start.parse::<i64>().ok().filter(|s| *s as f64 > at - WINDOW - BUCKET) else { continue };
            for (id, r) in rows.as_object().into_iter().flatten() {
                let r: Vec<f64> = r.as_array().into_iter().flatten().filter_map(Value::as_f64).collect();
                if let Ok(r) = <[f64; 6]>::try_from(r) {
                    let id = self.intern(id);
                    self.buckets.entry(start).or_default().insert(id, r);
                }
            }
        }
    }

    fn intern(&mut self, id: &str) -> Arc<str> {
        if let Some(known) = self.ids.get(id) {
            return known.clone();
        }
        let new: Arc<str> = Arc::from(id);
        self.ids.insert(id.to_string(), new.clone());
        new
    }

    fn record(&mut self, at: f64, apps: &[Value]) {
        let start = (at / BUCKET).floor() as i64 * BUCKET as i64;
        for a in apps {
            let id = self.intern(text(a, "id"));
            let row = self.buckets.entry(start).or_default().entry(id).or_default();
            row[match text(a, "status") { "up" => 0, "degraded" => 1, _ => 2 }] += 1.0;
            if let Some(ms) = a["latency_ms"].as_f64() {
                row[3] += ms;
                row[4] += 1.0;
                row[5] = row[5].max(ms);
            }
        }
        self.buckets.retain(|k, _| *k as f64 > at - WINDOW - BUCKET);
    }

    fn pass_news(&mut self) {
        for (kind, job, words) in std::mem::take(&mut self.repairs.news) {
            self.alerts.repair_event(&kind, &job, &words);
        }
    }
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    match args.first().map(String::as_str) {
        Some("replay") => return replay::run(),
        Some("clean") => return replay::clean(),
        _ => {}
    }
    let given = |name: &str| args.iter().position(|a| a == name).and_then(|at| args.get(at + 1)).map(PathBuf::from);
    let root = given("--root").unwrap_or_else(|| std::env::current_dir().unwrap_or_default());
    let home = given("--home").unwrap_or_else(|| root.clone());
    let file = home.join("config.json");
    let Some(cfg) = read_json(&file).filter(Value::is_object) else {
        log("[monitor] config.json is missing or unreadable here");
        std::process::exit(2);
    };
    let mut stamp = mtime(&file);
    let port = api_port(&cfg);
    let Ok(door) = TcpListener::bind(("127.0.0.1", port)) else {
        log("[monitor] its port is taken: another copy is running");
        std::process::exit(3);
    };
    let pulse = Arc::new(Pulse { beat: AtomicU64::new(0), looked: AtomicU64::new(0), waiting: AtomicBool::new(is_live(&cfg)), app: OnceLock::new() });
    pulse.touch();
    let own = pulse.clone();
    std::thread::spawn(move || server::serve(door, Arc::new(move |req: &Request| api(req, &own, port))));

    // The new settings when config.json changed. Another role or port: this copy ends and the next one starts with it.
    let reread = |stamp: &mut Option<u128>, old: &Value| -> Option<Value> {
        let seen = mtime(&file);
        if seen == *stamp {
            return None;
        }
        let new = read_json(&file).filter(Value::is_object)?; // half-written: looked at again
        *stamp = seen;
        let same = |k: &str| new.get(k) == old.get(k);
        if new.get("monitor_service") != old.get("monitor_service") || !same("status_port") || !same("status_hostname") {
            return Some(Value::Null);
        }
        Some(new)
    };

    let mut public = None;
    if is_live(&cfg) {
        log("[monitor] live: waiting for the status port, which whoever monitors holds");
        let wanted = port_of(&cfg, "status_port", 8779);
        loop {
            pulse.touch();
            if let Ok(door) = TcpListener::bind(("127.0.0.1", wanted)) {
                public = Some(door);
                break;
            }
            if reread(&mut stamp, &cfg).is_some_and(|c| c.is_null()) {
                log("[monitor] the settings changed: starting again");
                return;
            }
            std::thread::sleep(Duration::from_secs(1));
        }
    }
    // config.json may have changed while it waited: what counts is what it says now.
    let mut cfg = cfg;
    let seen = mtime(&file);
    if let Some(new) = read_json(&file).filter(Value::is_object) {
        stamp = seen; // only after a good read: a half-written file is read again by the loop
        if is_live(&new) != is_live(&cfg) || api_port(&new) != port || (is_live(&new) && port_of(&new, "status_port", 8779) != port_of(&cfg, "status_port", 8779)) {
            log("[monitor] the settings changed: starting again");
            return;
        }
        cfg = new;
    }
    let app = Arc::new(App::new(&root, &home, cfg.clone()));
    let _ = pulse.app.set(app.clone());
    pulse.waiting.store(false, Ordering::Relaxed);
    log(if app.shadow { "[monitor] shadow: looks and decides, sends nothing" } else { "[monitor] live" });
    if let Some(door) = public {
        let site = app.clone();
        std::thread::spawn(move || server::serve(door, Arc::new(move |req: &Request| site.site.answer(req, &*site, false))));
    }

    let mut looker = Looker::new();
    let mut scan = (0.0, None);
    let (mut next_look, mut next_save) = (0.0, mono() + 60.0);
    let mut listed = None; // what the current service list was made from
    {
        let mut jobs = app.jobs.lock().unwrap();
        jobs.entry("errors").or_default().next = mono() + 90.0; // let everything settle after a start
        jobs.entry("ops").or_default().next = mono() + 120.0;
    }
    loop {
        pulse.touch();
        if let Some(new) = reread(&mut stamp, &cfg) {
            if new.is_null() {
                log("[monitor] the settings changed: starting again");
                app.save_history();
                app.board.lock().unwrap().save(now(), true);
                return;
            }
            let mut s = app.state.lock().unwrap();
            s.alerts.set(&new);
            s.repairs.set(&new);
            s.cfg = new.clone();
            drop(s);
            app.board.lock().unwrap().set(&new);
            cfg = new;
            listed = None;
        }
        if app.shadow {
            app.board.lock().unwrap().load(now());
        }
        let failing = app.jobs.lock().unwrap().get("services").is_some_and(|j| j.failing_since.is_some());
        if listed.as_ref() != Some(&app.list_stamp()) || failing {
            let first = app.state.lock().unwrap().services.is_empty();
            listed = Some(app.list_stamp());
            app.start_job("services", if failing { 60.0 } else { 0.0 });
            if first {
                // Nothing to look at until the list is there.
                while app.jobs.lock().unwrap().get("services").is_some_and(|j| j.running) {
                    pulse.touch();
                    std::thread::sleep(Duration::from_millis(200));
                }
                listed = Some(app.list_stamp());
            }
        }
        if mono() >= next_look {
            next_look = mono() + INTERVAL;
            app.look(&mut looker, &mut scan, &pulse);
        }
        if cfg.get("error_watch") != Some(&Value::Bool(false)) {
            let conf = as_object(cfg.get("error_watch"));
            app.start_job("errors", setting(&conf, &json!({"check_seconds": 60}), "check_seconds", 120.0)); // half a second of CPU a run
        }
        if cfg.get("ops_watch") != Some(&Value::Bool(false)) {
            let conf = as_object(cfg.get("ops_watch"));
            app.start_job("ops", setting(&conf, &json!({"check_minutes": 30}), "check_minutes", 5.0) * 60.0);
        }
        if mono() >= next_save {
            next_save = mono() + 60.0;
            app.save_history();
            app.board.lock().unwrap().save(now(), false);
        }
        std::thread::sleep(Duration::from_secs_f64((next_look - mono()).clamp(0.05, 2.0)));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_helper_that_keeps_failing_is_told_once_and_so_is_its_return() {
        let mut j = Job::default();
        assert!(j.after("errors", true, 0.0).is_none() && j.after("errors", true, 800.0).is_none());
        assert!(j.after("errors", true, 901.0).unwrap().contains("Not being checked"));
        assert!(j.after("errors", true, 2000.0).is_none());
        assert!(j.after("errors", false, 2100.0).unwrap().contains("Checked again"));
        assert!(j.after("errors", false, 2200.0).is_none());
    }

    #[test]
    fn the_switch_decides_the_role() {
        assert!(!is_live(&json!({})) && !is_live(&json!({"monitor_service": true})) && is_live(&json!({"monitor_service": {"enabled": true}})));
    }
}
