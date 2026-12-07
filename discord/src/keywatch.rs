//! Dead API key reminders. NetGuard (the firewall program, its own folder) tries
//! every API key the user's apps keep against that provider's free account
//! endpoint and serves the results on its loopback API. This only reads that
//! list every few minutes and tells the owner in the DM when a key stops
//! working, again once a day while it stays broken, and when it works again.
//! No model is involved and no provider is contacted from here.

use serde_json::{json, Map, Value};

/// Statuses worth a message: the provider refused the key, or it has run out of paid credit.
const BAD: [&str; 2] = ["dead", "no_credit"];
const DAY_SECS: i64 = 86_400;

fn label(k: &Value) -> String {
    let provider = k["provider"].as_str().unwrap_or("A key");
    let used = k["used_by"].as_array().map(|u| u.iter().filter_map(Value::as_str).take(3).collect::<Vec<_>>().join(", ")).unwrap_or_default();
    if used.is_empty() { provider.to_string() } else { format!("{provider} ({used})") }
}

fn why(k: &Value) -> String {
    let detail = k["detail"].as_str().unwrap_or("").trim();
    let status = k["status"].as_str().unwrap_or("");
    let base = if status == "no_credit" { "out of credit" } else { "refused by the provider" };
    if detail.is_empty() { base.to_string() } else { format!("{base} ({detail})") }
}

/// The hours (local, 0-23) a message may be sent in, from "9-22". Outside them
/// news waits for the next allowed poll. Anything unreadable means any hour.
pub fn hours(spec: &str) -> (u32, u32) {
    let parts: Vec<u32> = spec.split('-').filter_map(|p| p.trim().parse().ok()).collect();
    match parts[..] {
        [a, b] if a < 24 && b < 24 => (a, b),
        _ => (0, 23),
    }
}

fn allowed(hour: u32, (from, to): (u32, u32)) -> bool {
    if from <= to { hour >= from && hour <= to } else { hour >= from || hour <= to }
}

/// What to tell the owner given NetGuard's answer, and the remembered state
/// (key id -> {status, at}) updated to match. None: nothing to say now.
pub fn decide(answer: &Value, told: &mut Map<String, Value>, now: i64, hour: u32, window: (u32, u32)) -> Option<String> {
    let keys = answer["keys"].as_array()?;
    if answer["enabled"] == false {
        return None;
    }
    // Forget keys that are gone from the list (removed from the app): nothing to say about them.
    told.retain(|id, _| keys.iter().any(|k| k["id"].as_str() == Some(id)));
    if !allowed(hour, window) {
        return None;
    }
    let (mut new, mut still, mut fixed) = (Vec::new(), Vec::new(), Vec::new());
    for k in keys {
        let Some(id) = k["id"].as_str() else { continue };
        let status = k["status"].as_str().unwrap_or("");
        let before = told.get(id).cloned();
        if BAD.contains(&status) {
            let same = before.as_ref().is_some_and(|b| b["status"].as_str() == Some(status));
            let at = before.as_ref().and_then(|b| b["at"].as_i64()).unwrap_or(0);
            if !same {
                new.push(format!("- {}: {}", label(k), why(k)));
            } else if now - at >= DAY_SECS {
                let since = k["since"].as_i64().filter(|s| *s > 0).map(|s| format!(" (since {})", crate::text::stamp(s as f64 * 1000.0))).unwrap_or_default();
                still.push(format!("- {}: {}{since}", label(k), why(k)));
            } else {
                continue;
            }
            told.insert(id.to_string(), json!({ "status": status, "at": now }));
        } else if status == "ok" && before.is_some() {
            fixed.push(format!("- {}", label(k)));
            told.remove(id);
        }
        // "unknown" (network trouble, rate limits): no news either way, the old state stays.
    }
    if new.is_empty() && still.is_empty() && fixed.is_empty() {
        return None;
    }
    let mut lines = vec!["**API key check**".to_string()];
    if !new.is_empty() {
        lines.push(format!("{} stopped working:", if new.len() == 1 { "This key has" } else { "These keys have" }));
        lines.extend(new);
    }
    if !still.is_empty() {
        lines.push("Still not working:".to_string());
        lines.extend(still);
    }
    if !fixed.is_empty() {
        lines.push("Working again:".to_string());
        lines.extend(fixed);
    }
    if lines.iter().any(|l| l.ends_with(':') && !l.starts_with("Working")) {
        lines.push("Replace the key where it is listed and NetGuard checks it again within a minute. `!keys` shows every key.".to_string());
    }
    Some(lines.join("\n"))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn answer(status: &str) -> Value {
        json!({ "enabled": true, "keys": [
            { "id": "virustotal-1", "provider": "VirusTotal", "used_by": ["Nova virustotal.key"], "status": status, "detail": "HTTP 401", "since": 1_700_000_000 },
            { "id": "shodan-1", "provider": "Shodan", "used_by": [], "status": "ok" },
        ] })
    }

    #[test]
    fn a_dead_key_is_told_once_then_daily_then_when_fixed() {
        let mut told = Map::new();
        let first = decide(&answer("dead"), &mut told, 1000, 12, (9, 22)).unwrap();
        assert!(first.contains("This key has stopped working") && first.contains("VirusTotal (Nova virustotal.key): refused by the provider (HTTP 401)"), "{first}");
        assert!(!first.contains("Shodan"));
        assert_eq!(decide(&answer("dead"), &mut told, 1000 + 3600, 12, (9, 22)), None);
        let again = decide(&answer("dead"), &mut told, 1000 + DAY_SECS, 12, (9, 22)).unwrap();
        assert!(again.contains("Still not working") && again.contains("since"), "{again}");
        assert_eq!(decide(&answer("unknown"), &mut told, 1000 + DAY_SECS + 60, 12, (9, 22)), None);
        let fixed = decide(&answer("ok"), &mut told, 1000 + DAY_SECS + 120, 12, (9, 22)).unwrap();
        assert!(fixed.contains("Working again") && !fixed.contains("Replace"), "{fixed}");
        assert!(told.is_empty());
    }

    #[test]
    fn quiet_hours_hold_the_news_and_running_out_of_credit_counts() {
        let mut told = Map::new();
        assert_eq!(decide(&answer("no_credit"), &mut told, 1000, 3, (9, 22)), None);
        assert!(told.is_empty());
        let later = decide(&answer("no_credit"), &mut told, 1000 + 6 * 3600, 9, (9, 22)).unwrap();
        assert!(later.contains("out of credit"), "{later}");
        // A key that went from no credit to refused is news again.
        assert!(decide(&answer("dead"), &mut told, 1000 + 7 * 3600, 10, (9, 22)).is_some());
    }

    #[test]
    fn hours_wrap_and_bad_specs_mean_any_hour() {
        assert_eq!(hours("9-22"), (9, 22));
        assert_eq!(hours("nonsense"), (0, 23));
        assert!(allowed(23, (22, 7)) && allowed(3, (22, 7)) && !allowed(12, (22, 7)));
    }

    #[test]
    fn removed_keys_are_forgotten_and_netguard_off_says_nothing() {
        let mut told = Map::new();
        told.insert("gone-1".into(), json!({ "status": "dead", "at": 1 }));
        assert_eq!(decide(&answer("ok"), &mut told, 1000, 12, (9, 22)), None);
        assert!(told.is_empty());
        assert_eq!(decide(&json!({ "enabled": false, "keys": [] }), &mut told, 1000, 12, (9, 22)), None);
    }
}
