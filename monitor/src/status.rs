//! The status page (status_hostname): read-only and public. What app/statuspage.py does.
//!
//! What goes out is rebuilt from an allowlist (`clean`): a field added to the snapshot later stays private until it is
//! named here, and free text from the apps is replaced by a fixed phrase. Which services are public, their names, rows
//! and colours come from the Python helper (app/monitor_job.py, statuspage.layout).
use std::collections::{BTreeMap, HashMap};
use std::fmt::Write as _;
use std::io::Write as _;
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::time::Duration;

use ring::digest::{digest, SHA256};
use serde::Deserialize;
use serde_json::{json, Map, Value};

use crate::kit::{cut, listed, mono, now, round_to, text};
use crate::net::Client;
use crate::pcs::{self, is_pc, Board};
use crate::server::{Request, Response};

const PAGE: &str = "status/index.html";
const RESOURCES_TTL: f64 = 60.0;
const DETAILS: [&str; 22] = [
    "Healthy", "Responding", "No response", "Port open", "Reports it is not ok", "Connected", "Not running",
    "Not set up (game_link)", "Running, not on a server", "Joining", "Idle, game closed", "Tunnel task running",
    "All pods ready", "A pod is starting", "Some pods not ready", "No pod ready", "Connector without edge connections",
    "Connections near the limit", "WAL archiving failing", "Reporting", "Not reporting", "Low disk space",
];

/// 5-minute buckets: start -> service -> [up, degraded, down, latency sum, latency count, latency peak].
pub type Buckets = BTreeMap<i64, HashMap<std::sync::Arc<str>, [f64; 6]>>;

/// {"id": [[start, up, degraded, down, average, peak], ...]} as text, for the ids asked for.
pub fn series(buckets: &Buckets, wanted: &dyn Fn(&str) -> bool) -> String {
    let mut ids: Vec<&str> = Vec::new();
    for rows in buckets.values() {
        for id in rows.keys() {
            if !ids.contains(&&**id) && wanted(id) {
                ids.push(id);
            }
        }
    }
    ids.sort_unstable();
    let mut out = String::from("{");
    for (n, id) in ids.iter().enumerate() {
        let _ = write!(out, "{}{}:[", if n > 0 { "," } else { "" }, json!(id));
        let mut first = true;
        for (start, rows) in buckets {
            let Some([up, deg, down, sum, count, peak]) = rows.get(*id) else { continue };
            let _ = write!(out, "{}[{start},{up},{deg},{down},", if first { "" } else { "," });
            if *count > 0.0 {
                let _ = write!(out, "{},{}]", round_to(sum / count, 1), round_to(*peak, 1));
            } else {
                out.push_str("null,null]");
            }
            first = false;
        }
        out.push(']');
    }
    out.push('}');
    out
}

/// A number, a bool, null or a short text; anything else becomes null.
fn value(v: &Value) -> Value {
    match v {
        Value::String(s) => json!(cut(s, 40)),
        Value::Array(_) | Value::Object(_) => Value::Null,
        other => other.clone(),
    }
}

fn digits(s: &str, most: usize) -> bool {
    (1..=most).contains(&s.len()) && s.bytes().all(|b| b.is_ascii_digit())
}

/// The checks' own wording; anything else is only "Reports a problem", since it may quote paths.
fn detail(words: &str) -> Value {
    let shape = |s: &str| {
        s.strip_prefix("HTTP ").is_some_and(|n| n.len() == 3 && digits(n, 3))
            || s.strip_prefix("Reconnecting (").and_then(|r| r.strip_suffix(" min)")).is_some_and(|n| digits(n, 3))
            || s.strip_prefix("All ").and_then(|r| r.strip_suffix(" pods ready")).is_some_and(|n| digits(n, 4))
            || s.strip_suffix(" pods ready, the rest starting").and_then(|r| r.split_once(" of ")).is_some_and(|(a, b)| digits(a, 4) && digits(b, 4))
    };
    match words {
        "" => Value::Null,
        w if DETAILS.contains(&w) || shape(w) => json!(w),
        _ => json!("Reports a problem"),
    }
}

/// The layout's rows cut down to the services listed, then the other PCs, then one row per service in none.
fn groups(ids: &[&str], layout: &Value) -> Vec<(String, Option<String>, Vec<String>)> {
    let mut out = Vec::new();
    let mut placed: Vec<&str> = Vec::new();
    for g in layout["groups"].as_array().into_iter().flatten() {
        let here: Vec<&str> = g[2].as_array().into_iter().flatten().filter_map(Value::as_str).filter(|m| ids.contains(m)).collect();
        if !here.is_empty() {
            out.push((g[0].as_str().unwrap_or("").into(), g[1].as_str().map(str::to_string), here.iter().map(|m| m.to_string()).collect()));
            placed.extend(here);
        }
    }
    let machines: Vec<String> = ids.iter().filter(|i| is_pc(i) && !placed.contains(i)).map(|i| i.to_string()).collect();
    let rest: Vec<&&str> = ids.iter().filter(|i| !is_pc(i) && !placed.contains(i)).collect();
    if !machines.is_empty() {
        out.push(("pcs".into(), layout["pcs_name"].as_str().map(str::to_string), machines));
    }
    out.extend(rest.into_iter().map(|i| (i.to_string(), None, vec![i.to_string()])));
    out
}

fn is_public(layout: &Value, pcs_public: bool, id: &str) -> bool {
    listed(layout.get("public"), id) || (pcs_public && is_pc(id))
}

/// What the public page draws, as text.
pub fn clean(time: f64, apps: &[Value], series: &str, layout: &Value, pcs_public: bool, icons: &HashMap<String, String>) -> String {
    let mut rows = Vec::new();
    for app in apps {
        let id = text(app, "id");
        if !is_public(layout, pcs_public, id) {
            continue;
        }
        let name = layout["names"][id].as_str().map_or_else(|| value(app.get("name").unwrap_or(&json!(id))), |n| json!(n));
        let status = match text(app, "status") { s @ ("up" | "degraded" | "down") => s, _ => "unknown" };
        let mut row = json!({"id": id, "status": status, "latency_ms": value(&app["latency_ms"]), "name": name});
        if let Some(icon) = icons.get(id) {
            row["icon"] = json!(icon);
        } else if is_pc(id) {
            row["icon"] = json!("status/pc.svg");
        }
        row["detail"] = detail(text(app, "detail"));
        let metrics: Map<String, Value> = ["events", "events_24h", "queued", "http"].iter()
            .filter_map(|k| Some((k.to_string(), value(app["metrics"].get(*k)?)))).collect();
        row["metrics"] = Value::Object(metrics);
        rows.push(row);
    }
    let ids: Vec<&str> = rows.iter().map(|r| text(r, "id")).collect();
    let shown: Vec<Value> = groups(&ids, layout).into_iter().map(|(id, name, members)| {
        let name = name.map_or_else(|| rows.iter().find(|r| text(r, "id") == id).map_or(Value::Null, |r| r["name"].clone()), |n| json!(n));
        let mut g = json!({"id": id, "name": name, "members": members});
        if let Some(color) = layout["colors"].get(&id) {
            g["color"] = color.clone();
        }
        g
    }).collect();
    format!("{{\"time\":{time},\"interval\":15,\"bucket_seconds\":300,\"window_seconds\":86400,\"apps\":{},\"groups\":{},\"series\":{series}}}",
            Value::Array(rows), Value::Array(shown))
}

#[derive(Deserialize, Default)]
struct History {
    #[serde(default)]
    time: Value,
    #[serde(default)]
    step: Value,
    #[serde(default)]
    series: BTreeMap<String, Vec<Vec<Option<f64>>>>,
}

/// Which of the sampler's series belong to a service: its Windows process tree and its pods in the cluster.
fn owns(id: &str, key: &str) -> bool {
    let numbered = |rest: Option<&str>| rest.is_some_and(|r| r.is_empty() || r.strip_prefix('-').is_some_and(|n| digits(n, 9)));
    let own = match id {
        "cluster" => key == "k3s",
        "postgres" => key.strip_prefix("k8s:sphere-data/pg-").is_some_and(|r| r == "pooler-rw" || digits(r, 9)),
        "valkey" => key == "k8s:sphere-data/valkey",
        "tunnel" => key.strip_prefix("k8s:sphere-system/cloudflared-").is_some_and(|r| r.len() == 1 && r.as_bytes()[0].is_ascii_lowercase()),
        "registry" => key == "k8s:sphere-system/registry",
        "hostlink" => key == "k8s:sphere-system/hostlink",
        "anubis" => key == "k8s:sphere/anubis",
        "auth" => numbered(key.strip_prefix("k8s:sphere/gateway")),
        _ => numbered(key.strip_prefix("k8s:sphere/").and_then(|r| r.strip_prefix(id))),
    };
    own || key == id
}

/// The sampler's day per public group: [time, CPU % of the PC, private MB]. `full` (the owner) adds the whole PC.
fn clean_resources(h: &History, layout: &Value, full: bool) -> Value {
    let whole = |r: &[Option<f64>], n: usize| r.len() >= n && r[..n].iter().all(Option::is_some);
    let mut ids: Vec<&str> = layout["public"].as_array().into_iter().flatten().filter_map(Value::as_str)
        .filter(|id| h.series.iter().any(|(k, rows)| !rows.is_empty() && owns(id, k))).collect();
    ids.sort_unstable();
    let shown: Vec<Value> = groups(&ids, layout).into_iter().map(|(id, name, members)| {
        let mut bins: BTreeMap<i64, [f64; 2]> = BTreeMap::new();
        for member in &members {
            for (_, rows) in h.series.iter().filter(|(k, _)| owns(member, k)) {
                for r in rows.iter().filter(|r| whole(r, 4)) {
                    let b = bins.entry(r[0].unwrap() as i64).or_default();
                    b[0] += r[1].unwrap();
                    b[1] += r[3].unwrap();
                }
            }
        }
        let name = name.map(Value::from).or_else(|| layout["names"].get(&id).cloned()).unwrap_or_else(|| json!(id));
        let rows: Vec<Value> = bins.iter().map(|(t, b)| json!([t, round_to(b[0], 3), round_to(b[1], 1)])).collect();
        json!({"id": id, "name": name, "rows": rows})
    }).collect();
    let mut out = json!({"time": value(&h.time), "step": value(&h.step), "window_seconds": 86400, "groups": shown});
    if full {
        let pc: Vec<&Vec<Option<f64>>> = h.series.get("_pc").into_iter().flatten().filter(|r| whole(r, 5)).collect();
        let rows: Vec<Value> = pc.iter().map(|r| json!([r[0].unwrap() as i64, round_to(r[1].unwrap(), 2), r[3].unwrap().round_ties_even() as i64])).collect();
        out["pc"] = json!({"rows": rows, "total_mb": pc.last().map(|r| r[4].unwrap().round_ties_even() as i64)});
    }
    out
}

fn gzip(data: &[u8]) -> Vec<u8> {
    let mut z = flate2::write::GzEncoder::new(Vec::with_capacity(data.len() / 4), flate2::Compression::new(5));
    let _ = z.write_all(data);
    z.finish().unwrap_or_default()
}

/// (the text, its gzip form)
type Packed = std::sync::Arc<(Vec<u8>, Vec<u8>)>;

fn packed(text: String) -> Packed {
    let raw = text.into_bytes();
    let small = gzip(&raw);
    std::sync::Arc::new((raw, small))
}

struct Kept {
    snapshot: Option<(f64, Packed)>,
    resources: [Option<Packed>; 2],
    asked: Option<f64>,
}

/// What the page needs from the running monitor.
pub trait Source: Send + Sync {
    /// The time of the newest look.
    fn time(&self) -> f64;
    /// `clean` of the newest look.
    fn page(&self, icons: &HashMap<String, String>) -> String;
    fn layout(&self) -> Value;
    fn board(&self) -> &Mutex<Board>;
    /// (status_hostname, github_user_ids, metrics_url) of the settings.
    fn settings(&self) -> (String, Vec<u64>, String);
}

pub struct Site {
    web: PathBuf,
    icons: HashMap<String, String>, // service id -> status/icons/<file>
    kept: Mutex<Kept>,
    sampler: Mutex<Client>,
}

fn kind_of(name: &str) -> &'static str {
    match name.rsplit('.').next().unwrap_or("") {
        "html" => "text/html; charset=utf-8",
        "css" => "text/css; charset=utf-8",
        "js" => "text/javascript; charset=utf-8",
        "svg" => "image/svg+xml",
        "png" => "image/png",
        "webmanifest" => "application/manifest+json",
        _ => "application/octet-stream",
    }
}

/// The page's own files, by the path they are asked for. Nothing outside this list is served.
fn file_for(path: &str) -> Option<&'static str> {
    Some(match path {
        "/" | "/dashboard" => PAGE,
        "/status/sphere-ui.css" => "status/sphere-ui.css",
        "/status/status.css" => "status/status.css",
        "/status/status.js" => "status/status.js",
        "/tv.js" => "tv.js",
        "/status/logo.svg" => "status/logo.svg",
        "/status/pc.svg" => "status/pc.svg",
        "/status/favicon-32.png" | "/favicon.ico" => "status/favicon-32.png",
        "/status/apple-touch-icon.png" | "/apple-touch-icon.png" => "status/apple-touch-icon.png",
        "/status/icon-192.png" => "status/icon-192.png",
        "/status/icon-512.png" => "status/icon-512.png",
        "/status/site.webmanifest" => "status/site.webmanifest",
        _ => return None,
    })
}

const LINKED: [&str; 8] = ["status/sphere-ui.css", "status/status.css", "status/status.js", "tv.js", "status/logo.svg",
                           "status/favicon-32.png", "status/apple-touch-icon.png", "status/site.webmanifest"];

/// A cache whose lock was held in a panic is still only a cache: it is filled again, not given up for good.
fn whole<T>(kept: &Mutex<T>) -> std::sync::MutexGuard<'_, T> {
    kept.lock().unwrap_or_else(std::sync::PoisonError::into_inner)
}

fn hex(data: &[u8]) -> String {
    digest(&SHA256, data).as_ref()[..5].iter().map(|b| format!("{b:02x}")).collect()
}

impl Site {
    pub fn new(root: &Path) -> Site {
        let web = root.join("web");
        let mut icons = HashMap::new();
        for file in std::fs::read_dir(web.join("status/icons")).into_iter().flatten().flatten() {
            let name = file.file_name().to_string_lossy().into_owned();
            if let Some((id, "svg" | "png")) = name.rsplit_once('.') {
                if id.bytes().all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_' || b == b'-') {
                    icons.insert(id.to_string(), format!("status/icons/{name}"));
                }
            }
        }
        Site { web, icons, kept: Mutex::new(Kept { snapshot: None, resources: [None, None], asked: None }), sampler: Mutex::new(Client::default()) }
    }

    fn base_headers(local: bool) -> Vec<(&'static str, String)> {
        let frame = if local { "http://127.0.0.1:* http://localhost:*" } else { "'none'" };
        vec![
            // "private" keeps Cloudflare from turning this into hours of browser cache; CDN-Cache-Control keeps it out of the edge.
            ("Cache-Control", "private, no-cache".into()),
            ("CDN-Cache-Control", "no-store".into()),
            ("Strict-Transport-Security", "max-age=31536000".into()),
            ("X-Robots-Tag", "noindex, nofollow".into()),
            ("Content-Security-Policy", format!("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; \
              img-src 'self' data:; manifest-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors {frame}")),
            ("X-Content-Type-Options", "nosniff".into()),
            ("Referrer-Policy", "no-referrer".into()),
        ]
    }

    /// The page, its files linked by content version: a phone never pairs a new page with old styles.
    fn html(&self) -> Option<String> {
        let mut html = std::fs::read_to_string(self.web.join(PAGE)).ok()?;
        for name in LINKED {
            let Ok(raw) = std::fs::read(self.web.join(name)) else { continue };
            let version = hex(&raw);
            for attr in ["href", "src"] {
                html = html.replace(&format!("{attr}=\"{name}\""), &format!("{attr}=\"{name}?v={version}\""));
            }
        }
        Some(html)
    }

    /// Whether the gateway vouches for the owner on the status host.
    fn owner(&self, req: &Request, host: &str, owners: &[u64]) -> bool {
        let token = req.header("x-sphere-auth");
        if !token.starts_with("v2.") || host.is_empty() {
            return false;
        }
        crate::sphere_auth::identity(Some(token), host, false)
            .and_then(|who| match &who["sub"] { Value::String(s) => s.parse().ok(), other => other.as_u64() })
            .is_some_and(|sub| owners.contains(&sub))
    }

    fn resources(&self, src: &dyn Source, full: bool, metrics_url: &str) -> Option<Packed> {
        // One fetch per RESOURCES_TTL however many pages are open; a failure is kept for that long too.
        let mut sampler = whole(&self.sampler);
        let fresh = whole(&self.kept).asked.is_some_and(|at| mono() - at < RESOURCES_TTL);
        if !fresh {
            let got = sampler.get(metrics_url, "/api/history?since=24h&step=5m", &[], Duration::from_secs(4)).ok().filter(|r| r.ok());
            let layout = src.layout();
            let both = got.and_then(|r| serde_json::from_slice::<History>(&r.body).ok())
                .map(|h| [false, true].map(|full| packed(clean_resources(&h, &layout, full).to_string())));
            let mut kept = whole(&self.kept);
            kept.resources = both.map_or([None, None], |[a, b]| [Some(a), Some(b)]);
            kept.asked = Some(mono());
        }
        whole(&self.kept).resources[usize::from(full)].clone()
    }

    fn data(&self, req: &Request, headers: Vec<(&'static str, String)>, body: Option<Packed>) -> Response {
        let Some(body) = body else {
            return Response::new(503, "application/json", "{\"error\":\"unavailable\"}").with(headers);
        };
        let zipped = req.header("accept-encoding").to_ascii_lowercase().split(',').any(|p| p.split(';').next().unwrap_or("").trim() == "gzip");
        let mut r = Response::new(200, "application/json", if zipped { body.1.clone() } else { body.0.clone() }).with(headers);
        r.set("Cache-Control", "no-store");
        r.set("Vary", "Accept-Encoding");
        if zipped {
            r.set("Content-Encoding", "gzip");
        }
        r
    }

    /// Everything on the status port, and (local) /status on this PC's own ports. Anything not named here is a 404.
    pub fn answer(&self, req: &Request, src: &dyn Source, local: bool) -> Response {
        let (host, owners, metrics_url) = src.settings();
        let headers = Self::base_headers(local);
        let path = if local && req.path == "/status" { "/" } else { req.path.as_str() };
        let plain = |code: u16, words: &str| Response::new(code, "text/plain; charset=utf-8", words).with(Self::base_headers(local));
        if !local && (host.is_empty() || req.header("host").to_ascii_lowercase() != host) {
            return plain(421, "Unknown host");
        }
        if path == pcs::REPORT {
            if req.method != "POST" {
                return plain(404, "Not found");
            }
            let first = src.board().lock().unwrap().first(req.header("authorization"), now());
            let (code, words) = match first {
                Err(refused) => refused,
                Ok(known) => {
                    let ok = known.ask(); // the board is not locked meanwhile
                    src.board().lock().unwrap().second(&known, ok, &req.body, now())
                }
            };
            let mut r = Response::new(code, "application/json", words.to_string()).with(headers);
            r.set("Cache-Control", "no-store");
            return r;
        }
        if req.method != "GET" && req.method != "HEAD" {
            let mut r = plain(405, "Read-only");
            r.set("Allow", "GET, HEAD");
            return r;
        }
        match path {
            "/" | "/dashboard" => match self.html() {
                Some(html) => Response::new(200, kind_of(PAGE), html).with(headers),
                None => plain(503, "Unavailable"),
            },
            "/status/api/pcs" => {
                let mut board = src.board().lock().unwrap();
                if !board.public() {
                    return plain(404, "Not found");
                }
                let mut r = Response::new(200, "application/json", board.view(now()).to_string()).with(headers);
                r.set("Cache-Control", "no-store");
                r
            }
            "/status/api/resources" => {
                let full = local || self.owner(req, &host, &owners);
                self.data(req, headers, self.resources(src, full, &metrics_url))
            }
            "/status/api" | "/api/dashboard" => {
                // Every open page asks every 5 s and a look comes every 15: the text is kept per look.
                let time = src.time();
                let mut kept = whole(&self.kept);
                if kept.snapshot.as_ref().is_none_or(|(t, _)| *t != time) {
                    kept.snapshot = (time > 0.0).then(|| (time, packed(src.page(&self.icons))));
                }
                let body = kept.snapshot.as_ref().map(|s| s.1.clone());
                drop(kept);
                self.data(req, headers, body)
            }
            _ => {
                let icon = self.icons.iter().find(|(_, file)| path.strip_prefix('/') == Some(file.as_str()));
                let name = match (file_for(path), icon) {
                    (Some(name), _) => name,
                    // An icon's name is its service's id: only for a service this page shows.
                    (None, Some((id, file))) if is_public(&src.layout(), false, id) => file.as_str(),
                    _ => return plain(404, "Not found"),
                };
                let Ok(raw) = std::fs::read(self.web.join(name)) else { return plain(404, "Not found") };
                let tag = format!("\"{}\"", hex(&raw));
                let known = req.header("if-none-match").split(',').any(|t| t.trim().trim_start_matches("W/") == tag);
                let mut r = if known { Response::new(304, "", "") } else { Response::new(200, kind_of(name), raw) }.with(headers);
                r.set("ETag", &tag);
                r
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_known_words_go_out() {
        for fine in ["Responding", "HTTP 502", "All 37 pods ready", "36 of 37 pods ready, the rest starting"] {
            assert_eq!(detail(fine), json!(fine));
        }
        for secret in ["kubectl did not answer: x", "HTTP 50x", "All of them pods ready", "2 of 37 pods not ready: sphere/a: Error"] {
            assert_eq!(detail(secret), "Reports a problem");
        }
        assert_eq!(detail(""), Value::Null);
    }

    #[test]
    fn a_series_belongs_to_its_service_only() {
        assert!(owns("music", "music") && owns("music", "k8s:sphere/music") && owns("music", "k8s:sphere/music-0"));
        assert!(!owns("music", "k8s:sphere/music-bot") && !owns("auth", "k8s:sphere/auth-x") && owns("auth", "k8s:sphere/gateway-1"));
    }
}
