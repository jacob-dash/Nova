//! The k3s cluster in the WSL2 distro: its two keep-alive tasks, its pods, and the figures two of its parts give
//! about themselves. What app/cluster.py does, in the same words. Everything heavy is a child process with a time
//! limit, and wsl.exe is not started while SphereCluster is not running (it would boot the distro for nothing).
use std::collections::{BTreeMap, HashMap};
use std::time::Duration;

use serde::Deserialize;
use serde_json::{json, Map, Value};

use crate::kit::{cut, mono, text};
use crate::net::{self, CmdFault};

const PODS_EVERY: f64 = 60.0;
const TASKS_EVERY: f64 = 30.0;
const SETTLE: f64 = 120.0; // a pod may be not ready this long (a rollout, one slow probe) before it counts
const KEEP_LAST: f64 = 300.0; // a look that ran out of time may answer with the last good one for this long
const NEAR_LIMIT: f64 = 0.85;
const CNPG_METRICS: &str = "/api/v1/namespaces/sphere-data/pods/pg-1:9187/proxy/metrics";

#[derive(Clone, Default, Debug)]
pub struct Pods {
    pods: usize,
    ready: usize,
    restarts: i64,
    bad: Vec<String>,
    starting: Vec<(String, String)>,
    each: Vec<(String, bool)>,
}

#[derive(Deserialize)]
struct List {
    #[serde(default)]
    items: Vec<Pod>,
}
#[derive(Deserialize)]
struct Pod {
    #[serde(default)]
    metadata: Meta,
    #[serde(default)]
    status: Status,
}
#[derive(Deserialize, Default)]
struct Meta {
    #[serde(default)]
    namespace: String,
    #[serde(default)]
    name: String,
    #[serde(default, rename = "ownerReferences")]
    owners: Vec<Owner>,
}
#[derive(Deserialize)]
struct Owner {
    #[serde(default)]
    kind: String,
}
#[derive(Deserialize, Default)]
struct Status {
    phase: Option<String>,
    #[serde(default, rename = "containerStatuses")]
    containers: Vec<Container>,
    #[serde(default)]
    conditions: Vec<Condition>,
}
#[derive(Deserialize)]
struct Container {
    #[serde(default, rename = "restartCount")]
    restarts: i64,
    #[serde(default)]
    state: State,
}
#[derive(Deserialize, Default)]
struct State {
    waiting: Option<Waiting>,
}
#[derive(Deserialize)]
struct Waiting {
    reason: Option<String>,
}
#[derive(Deserialize)]
struct Condition {
    #[serde(default, rename = "type")]
    kind: String,
    #[serde(default)]
    status: String,
}

pub fn summarize(doc: &[u8]) -> Result<Pods, String> {
    let list: List = serde_json::from_slice(doc).map_err(|e| cut(&format!("unreadable pod list: {e}"), 160))?;
    let mut out = Pods::default();
    for pod in list.items {
        let phase = pod.status.phase.unwrap_or_default();
        // Finished jobs, pods that were replaced under a new name, and one-off runs of foreign code say nothing about
        // the cluster's health.
        let replaced = phase == "Failed" && pod.metadata.owners.iter().any(|o| o.kind == "ReplicaSet" || o.kind == "Job");
        if phase == "Succeeded" || replaced || pod.metadata.namespace == "sandbox" {
            continue;
        }
        out.pods += 1;
        let name = format!("{}/{}", pod.metadata.namespace, pod.metadata.name);
        out.restarts += pod.status.containers.iter().map(|c| c.restarts).sum::<i64>();
        let ready = phase == "Running" && pod.status.conditions.iter().any(|c| c.kind == "Ready" && c.status == "True");
        out.each.push((name.clone(), ready));
        if ready {
            out.ready += 1;
            continue;
        }
        let waits: Vec<String> = pod.status.containers.into_iter().filter_map(|c| c.state.waiting?.reason).filter(|w| !w.is_empty()).collect();
        let failing = waits.iter().find(|w| *w != "ContainerCreating" && *w != "PodInitializing");
        let why = failing.or(waits.first()).cloned().unwrap_or(if phase.is_empty() { "unknown".into() } else { phase.clone() });
        if failing.is_some() || phase == "Failed" {
            out.bad.push(format!("{name}: {why}"));
        } else {
            out.starting.push((name, why));
        }
    }
    Ok(out)
}

type Row = (String, Vec<(String, String)>, f64);

/// Prometheus text -> (name, labels, value); comments and unreadable lines are left out.
fn parse_metrics(body: &str) -> Vec<Row> {
    body.lines().filter(|l| !l.is_empty() && !l.starts_with('#')).filter_map(parse_metric).collect()
}

fn parse_metric(line: &str) -> Option<Row> {
    let end = line.find(|c: char| !(c.is_ascii_alphanumeric() || c == '_' || c == ':')).filter(|e| *e > 0)?;
    let (name, mut rest) = line.split_at(end);
    let mut labels = Vec::new();
    if let Some(inside) = rest.strip_prefix('{') {
        let mut chars = inside.char_indices();
        let (mut key, mut value, mut quoted, mut close) = (String::new(), String::new(), false, None);
        while let Some((at, c)) = chars.next() {
            match (quoted, c) {
                (true, '\\') => value.extend(chars.next().map(|x| x.1)),
                (true, '"') => {
                    quoted = false;
                    labels.push((std::mem::take(&mut key), std::mem::take(&mut value)));
                }
                (true, c) => value.push(c),
                (false, '"') => quoted = true,
                (false, '}') => {
                    close = Some(at + 1);
                    break;
                }
                (false, '=' | ',' | ' ') => {}
                (false, c) => key.push(c),
            }
        }
        rest = &inside[close?..];
    }
    let value = rest.split_whitespace().next()?.parse().ok()?;
    Some((name.to_string(), labels, value))
}

fn total(rows: &[Row], metric: &str, label: Option<(&str, &str)>) -> Option<f64> {
    let hits: Vec<f64> = rows.iter()
        .filter(|(n, l, v)| n == metric && v.is_finite() && label.is_none_or(|(k, w)| l.iter().any(|(a, b)| a == k && b == w)))
        .map(|r| r.2).collect();
    (!hits.is_empty()).then(|| hits.iter().sum())
}

struct Figures {
    metrics: Map<String, Value>,
    data: Map<String, Value>,
    problem: Option<&'static str>,
}

fn figures_of_cnpg(body: &str) -> Figures {
    let rows = parse_metrics(body);
    let conns = total(&rows, "cnpg_backends_total", None);
    let limit = total(&rows, "cnpg_pg_settings_setting", Some(("name", "max_connections")));
    let failed = total(&rows, "cnpg_pg_stat_archiver_last_failed_time", None).unwrap_or(0.0);
    let archived = total(&rows, "cnpg_pg_stat_archiver_last_archived_time", None).unwrap_or(0.0);
    let mut metrics = Map::new();
    for (k, v) in [("connections", conns), ("max_connections", limit),
                   ("wal_files", total(&rows, "cnpg_collector_pg_wal", Some(("value", "count")))),
                   ("wal_bytes", total(&rows, "cnpg_collector_pg_wal", Some(("value", "size")))),
                   ("db_bytes", total(&rows, "cnpg_pg_database_size_bytes", None))] {
        if let Some(v) = v {
            metrics.insert(k.into(), json!(v as i64));
        }
    }
    let problem = if conns.zip(limit).is_some_and(|(c, l)| l > 0.0 && c >= NEAR_LIMIT * l) {
        Some("Connections near the limit")
    } else if failed > archived {
        Some("WAL archiving failing")
    } else if total(&rows, "cnpg_collector_up", None) == Some(0.0) {
        Some("Reports a problem")
    } else {
        None
    };
    Figures { metrics, data: Map::new(), problem }
}

type Timed<T> = Option<(f64, T)>;

#[derive(Default)]
pub struct Cluster {
    tasks: HashMap<String, (f64, String)>,
    good_tasks: HashMap<String, (f64, String)>,
    pods: Timed<Result<Pods, String>>,
    good_pods: Timed<Result<Pods, String>>,
    starting: BTreeMap<String, f64>,
    figures: HashMap<&'static str, (f64, Result<Figures, String>)>,
    client: net::Client,
    /// Nova's own word on her database link, from the last look at her.
    pub nova_db: Option<Value>,
}

/// kubectl's output, or (it ran out of time, why).
fn kubectl(args: &[&str]) -> Result<Vec<u8>, (bool, String)> {
    let mut all = vec!["-d", "sphere", "-u", "root", "-e", "k3s", "kubectl"];
    all.extend(args);
    all.push("--request-timeout=15s");
    match net::run("wsl.exe", &all, None, None, Duration::from_secs(25)) {
        Err(CmdFault::Late) => Err((true, "TimeoutError: wsl.exe took over 25 s".into())),
        Err(CmdFault::Os(e)) => Err((false, cut(&format!("OSError: {e}"), 160))),
        Ok((0, out, _)) => Ok(out),
        Ok((_, out, err)) => {
            let words = String::from_utf8_lossy(if err.is_empty() { &out } else { &err }).replace('\0', "");
            Err((false, cut(words.trim().lines().last().unwrap_or("kubectl failed"), 160)))
        }
    }
}

fn result(service: &Value, detail: &str, checked: &str) -> Value {
    json!({"id": service["id"], "name": service["name"], "status": "down", "latency_ms": null, "metrics": {}, "detail": detail,
           "data": {}, "checked": checked})
}

impl Cluster {
    /// "Running", "Ready", "Disabled", ... or "missing" / "unknown".
    fn task_state(&mut self, name: &str) -> String {
        let now = mono();
        if let Some((_, state)) = self.tasks.get(name).filter(|t| now - t.0 < TASKS_EVERY) {
            return state.clone();
        }
        let state = match net::run("schtasks", &["/Query", "/TN", name, "/FO", "CSV", "/NH"], None, None, Duration::from_secs(10)) {
            // A PC at 100 % CPU takes over 10 s to start schtasks.exe, which says nothing about the cluster.
            Err(CmdFault::Late) => self.good_tasks.get(name).filter(|t| now - t.0 < KEEP_LAST).map_or("unknown".into(), |t| t.1.clone()),
            Err(CmdFault::Os(_)) => "unknown".into(),
            Ok((code, out, _)) => {
                let text = String::from_utf8_lossy(&out);
                let states: Vec<&str> = text.lines().filter_map(|l| l.trim().trim_matches('"').split("\",\"").nth(2)).collect();
                let state = if code != 0 { "missing" } else if states.contains(&"Running") { "Running" } else { states.first().copied().unwrap_or("unknown") };
                self.good_tasks.insert(name.into(), (now, state.into()));
                state.to_string()
            }
        };
        self.tasks.insert(name.into(), (mono(), state.clone()));
        state
    }

    fn pods(&mut self) -> Result<Pods, String> {
        let now = mono();
        if let Some((_, look)) = self.pods.as_ref().filter(|p| now - p.0 < PODS_EVERY) {
            return look.clone();
        }
        let look = match kubectl(&["get", "pods", "-A", "-o", "json"]) {
            // An answer that did come, good or bad, always counts; only silence is bridged.
            Err((true, why)) => self.good_pods.as_ref().filter(|p| now - p.0 < KEEP_LAST).map_or(Err(why), |p| p.1.clone()),
            Err((false, why)) => {
                self.good_pods = Some((now, Err(why.clone())));
                Err(why)
            }
            Ok(doc) => {
                let look = summarize(&doc).map(|p| self.settled(p, now));
                if look.is_ok() {
                    self.good_pods = Some((now, look.clone()));
                }
                look
            }
        };
        self.pods = Some((mono(), look.clone()));
        look
    }

    /// Pods that have been "starting" for SETTLE seconds of looks are bad after all.
    fn settled(&mut self, mut look: Pods, now: f64) -> Pods {
        let before = std::mem::take(&mut self.starting);
        self.starting = look.starting.iter().map(|(n, _)| (n.clone(), *before.get(n).unwrap_or(&now))).collect();
        let since = &self.starting;
        let (late, fine): (Vec<_>, Vec<_>) = look.starting.into_iter().partition(|(n, _)| now - since[n] >= SETTLE);
        look.bad.extend(late.into_iter().map(|(n, why)| format!("{n}: {why}")));
        look.starting = fine;
        look
    }

    pub fn cluster_check(&mut self, service: &Value) -> Value {
        let mut r = result(service, "No response", "SphereCluster task, then k3s pods (kubectl in WSL)");
        let task = self.task_state("SphereCluster");
        if task != "Running" {
            r["detail"] = json!(format!("The SphereCluster task is {}: WSL stops the distro without it, so every pod is down", task.to_lowercase()));
            return r;
        }
        let look = match self.pods() {
            Ok(l) => l,
            Err(why) => {
                r["detail"] = json!(format!("kubectl did not answer: {why}"));
                return r;
            }
        };
        r["metrics"] = json!({"pods": look.pods, "ready": look.ready, "restarts": look.restarts});
        r["data"] = json!({"not_ready": look.bad.iter().take(10).collect::<Vec<_>>(),
                           "starting": look.starting.iter().take(10).map(|s| &s.0).collect::<Vec<_>>()});
        let (status, detail) = if !look.bad.is_empty() {
            let first: Vec<&str> = look.bad.iter().take(4).map(String::as_str).collect();
            ("degraded", format!("{} of {} pods not ready: {}", look.bad.len(), look.pods, first.join("; ")))
        } else if self.nova_db.as_ref().is_some_and(|d| text(d, "state") == "down") {
            ("degraded", format!("All {} pods ready, but PostgreSQL can't be reached from Windows (hostlink port 5432); Nova is spooling her writes", look.pods))
        } else if !look.starting.is_empty() {
            ("up", format!("{} of {} pods ready, the rest starting", look.ready, look.pods))
        } else {
            ("up", format!("All {} pods ready", look.pods))
        };
        r["status"] = json!(status);
        r["detail"] = json!(detail);
        if let Some(db) = &self.nova_db {
            r["data"]["nova_db"] = db.clone();
        }
        r
    }

    pub fn hostlink_check(&mut self, service: &Value) -> Value {
        let mut r = result(service, "No response", "SphereHostlink task");
        let state = self.task_state("SphereHostlink");
        if state == "Running" {
            r["status"] = json!("up");
            r["detail"] = json!("Tunnel task running");
        } else {
            r["detail"] = json!(format!("The SphereHostlink task is {}: pods (the gateway) can't reach the apps on Windows, so those sites answer 502", state.to_lowercase()));
        }
        r
    }

    fn figures(&mut self, which: &str) -> Option<&Result<Figures, String>> {
        let (key, every) = match which {
            "cloudflared" => ("cloudflared", 60.0),
            "cnpg" => ("cnpg", 300.0),
            _ => return None,
        };
        if self.figures.get(key).is_none_or(|f| mono() - f.0 >= every) {
            let found = if key == "cnpg" {
                kubectl(&["get", "--raw", CNPG_METRICS]).map(|b| figures_of_cnpg(&String::from_utf8_lossy(&b))).map_err(|e| e.1)
            } else {
                Ok(self.connectors())
            };
            self.figures.insert(key, (mono(), found));
        }
        self.figures.get(key).map(|f| &f.1)
    }

    /// The two tunnel connectors, on the node's loopback, which WSL forwards to this one.
    fn connectors(&mut self) -> Figures {
        let mut each = Map::new();
        let (mut live, mut errors, mut dark) = (0, 0, false);
        for (name, port) in [("a", 20251), ("b", 20252)] {
            let got = self.client.get(&format!("http://127.0.0.1:{port}"), "/metrics", &[], Duration::from_secs(5)).ok().filter(|r| r.status == 200);
            let n = got.map(|r| {
                let rows = parse_metrics(&String::from_utf8_lossy(&r.body));
                errors += total(&rows, "cloudflared_tunnel_request_errors", None).unwrap_or(0.0) as i64;
                total(&rows, "cloudflared_tunnel_ha_connections", None).unwrap_or(0.0) as i64
            });
            live += n.unwrap_or(0);
            dark |= n.unwrap_or(0) == 0;
            each.insert(name.into(), json!(n));
        }
        let map = |v: Value| v.as_object().cloned().unwrap_or_default();
        Figures {
            metrics: map(json!({"edge_connections": live, "request_errors": errors})),
            data: map(json!({"connectors": each})),
            problem: dark.then_some("Connector without edge connections"),
        }
    }

    /// One part of the cluster, from the same pod list: the details are fixed phrases the status page may show.
    pub fn pods_check(&mut self, service: &Value) -> Value {
        let mut r = result(service, "Not running", "k3s pods (kubectl in WSL), shared with the cluster check");
        if self.task_state("SphereCluster") != "Running" {
            return r;
        }
        let Ok(look) = self.pods() else {
            r["detail"] = json!("No response");
            return r;
        };
        let prefixes: Vec<&str> = service.get("pods").and_then(Value::as_array).into_iter().flatten().filter_map(Value::as_str).collect();
        let mine: Vec<&(String, bool)> = look.each.iter().filter(|(n, _)| prefixes.iter().any(|p| n.starts_with(p))).collect();
        let ready = mine.iter().filter(|m| m.1).count();
        r["metrics"] = json!({"pods": mine.len(), "ready": ready});
        r["data"] = json!({"not_ready": mine.iter().filter(|m| !m.1).take(10).map(|m| &m.0).collect::<Vec<_>>()});
        let (status, detail) = if ready == 0 {
            ("down", "No pod ready")
        } else if ready == mine.len() {
            ("up", "All pods ready")
        } else if mine.iter().all(|m| m.1 || look.starting.iter().any(|s| s.0 == m.0)) {
            ("up", "A pod is starting")
        } else {
            ("degraded", "Some pods not ready")
        };
        r["status"] = json!(status);
        r["detail"] = json!(detail);
        if ready > 0 {
            match self.figures(text(service, "scrape")) {
                Some(Err(why)) => r["data"]["metrics_error"] = json!(why),
                Some(Ok(f)) => {
                    for (key, add) in [("metrics", &f.metrics), ("data", &f.data)] {
                        for (k, v) in add {
                            r[key][k.as_str()] = v.clone();
                        }
                    }
                    if let Some(problem) = f.problem.filter(|_| status == "up") {
                        r["status"] = json!("degraded");
                        r["detail"] = json!(problem);
                    }
                }
                None => {}
            }
        }
        r
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn pod(ns: &str, name: &str, phase: &str, ready: bool, waiting: Option<&str>) -> Value {
        json!({"metadata": {"namespace": ns, "name": name}, "status": {"phase": phase,
               "conditions": [{"type": "Ready", "status": if ready { "True" } else { "False" }}],
               "containerStatuses": [{"restartCount": 2, "state": waiting.map_or(json!({}), |w| json!({"waiting": {"reason": w}}))}]}})
    }

    #[test]
    fn a_starting_pod_counts_only_once_it_stays_so() {
        let doc = json!({"items": [pod("sphere", "a", "Running", true, None), pod("sphere", "b", "Pending", false, Some("ContainerCreating")),
                                   pod("sandbox", "x", "Failed", false, None), pod("sphere", "c", "Pending", false, Some("ImagePullBackOff"))]});
        let look = summarize(doc.to_string().as_bytes()).unwrap();
        assert_eq!((look.pods, look.ready, look.restarts), (3, 1, 6));
        assert_eq!(look.bad, ["sphere/c: ImagePullBackOff"]);
        let mut c = Cluster::default();
        assert_eq!(c.settled(look.clone(), 0.0).bad.len(), 1);
        assert_eq!(c.settled(look.clone(), 60.0).bad.len(), 1);
        assert_eq!(c.settled(look, 121.0).bad[1], "sphere/b: ContainerCreating");
    }

    #[test]
    fn metrics_with_labels_and_escapes() {
        let rows = parse_metrics("# HELP x\na_total{name=\"max_connections\",v=\"a\\\"}b\"} 97\na_total 3\nbad{ 4\nn NaN\n");
        assert_eq!(total(&rows, "a_total", None), Some(100.0));
        assert_eq!(total(&rows, "a_total", Some(("name", "max_connections"))), Some(97.0));
        assert_eq!(total(&rows, "n", None), None);
    }
}
