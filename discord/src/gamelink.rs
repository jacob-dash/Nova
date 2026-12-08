// Questions for a local game companion program: who is online, when someone
// was last seen, their play time and stats. The program answers in lines of
// text; this only passes the question on and the answer back.
//
// Two games: Hytale (the ...hytale commands, DISCORD_GAME_LINK) and Minecraft
// (the ...mc commands, DISCORD_MC_LINK: Zenith Panel's data\control folder,
// where each ZenithProxy instance writes its file). Where they are comes from
// discord.env, outside the repository:
//
//   DISCORD_GAME_LINK=C:\path\to\the\program\control
//
// `!tps...` asks for the server's ticks a second instead. The Hytale proxy
// has it per session in its `sessions` answer. ZenithProxy's control channel
// does not; the panel's management API does (`GET /api/v1/status` on the
// port and token in `instances.json`, next to the control folder).
//
// The owner's Hytale proxies are Orbi's instances (orbi.spherein.space): each
// keeps its control folder in its own instance folder, `<Orbi data>\instances\
// <id>\control` (ORBI_DATA_DIR, else Orbi's folder under the home folder).
// Those are asked first; DISCORD_GAME_LINK (a launcher-started proxy) after.
//
// That folder holds one small JSON file per running instance (port, token,
// start time). The newest instance that answers is asked, over the loopback
// address only: one line `HELLO <token>`, then `bridge <question> [name]`;
// the reply is a JSON line with `lines` (or `error`).

use std::path::{Path, PathBuf};
use std::time::Duration;

use serde_json::Value;
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use tokio::net::TcpStream;

const WAIT: Duration = Duration::from_secs(5);

/// The question a Discord command asks, or None when it is not one of them.
/// `...hytale` commands go to the Hytale companion (DISCORD_GAME_LINK), `...mc`
/// commands to the ZenithProxy instances of Zenith Panel (DISCORD_MC_LINK, the
/// panel's data\control folder).
pub fn question(command: &str) -> Option<&'static str> {
    let (base, game) = split(command)?;
    match (base, game) {
        ("online", _) => Some("online"),
        ("seen", _) => Some("seen"),
        ("joindate", _) => Some("joindate"),
        ("playtime", _) => Some("playtime"),
        ("stats", _) => Some("stats"),
        ("tps", _) => Some("tps"),
        ("wisdom", "mc") => Some("wisdom"),
        _ => None,
    }
}

/// (question part, game suffix) of a game command.
fn split(command: &str) -> Option<(&str, &'static str)> {
    for suffix in ["hytale", "mc"] {
        if let Some(base) = command.strip_suffix(suffix) {
            return Some((base, suffix));
        }
    }
    None
}

/// The discord.env setting naming the folder of the command's game.
pub fn link_key(command: &str) -> &'static str {
    match split(command) {
        Some((_, "mc")) => "DISCORD_MC_LINK",
        _ => "DISCORD_GAME_LINK",
    }
}

/// Asks the question of `command` (about `name`, for all but `online`); the answer to post.
pub async fn ask(folder: &str, command: &str, name: &str) -> String {
    let Some(question) = question(command) else { return "No answer.".to_string() };
    let mc = matches!(split(command), Some((_, "mc")));
    if mc && folder.trim().is_empty() {
        return format!("The game link is not set up ({} in discord.env).", link_key(command));
    }
    if question == "tps" {
        return if mc { mc_tps(Path::new(folder.trim())).await } else { hytale_tps(folder).await };
    }
    let name = name.split_whitespace().next().unwrap_or("").trim_start_matches('@');
    if question != "online" {
        if name.is_empty() {
            return format!("Which player? `!{command} NAME`");
        }
        if name.len() > 32 || !name.chars().all(|c| c.is_alphanumeric() || matches!(c, '_' | '-' | '.')) {
            return "That is not a player name.".to_string();
        }
    }
    let line = if question == "online" { "bridge online".to_string() } else { format!("bridge {question} {name}") };
    let found = if mc { instances(Path::new(folder.trim())) } else { hytale_instances(folder) };
    for (port, token) in found {
        if let Ok(Ok(Some(answer))) = tokio::time::timeout(WAIT, talk(port, &token, &line)).await {
            return answer;
        }
    }
    not_running(mc)
}

fn not_running(mc: bool) -> String {
    if mc { "The game companion is not running.".to_string() } else { "No Hytale proxy is running: none of Orbi's instances is up.".to_string() }
}

/// Orbi's data folder: ORBI_DATA_DIR, else where Orbi keeps it under the home folder.
fn orbi_data() -> Option<PathBuf> {
    if let Some(dir) = std::env::var_os("ORBI_DATA_DIR").filter(|d| !d.is_empty()) {
        return Some(PathBuf::from(dir));
    }
    let home = std::env::var_os("USERPROFILE").or_else(|| std::env::var_os("HOME"))?;
    Some(PathBuf::from(home).join("Desktop").join("Infrastructure").join("Hytale-V").join("meridian").join("orbi").join("data"))
}

/// The Hytale proxies to ask: Orbi's instances first, then the DISCORD_GAME_LINK folder's.
fn hytale_instances(link: &str) -> Vec<(u16, String)> {
    let mut controls: Vec<PathBuf> = orbi_data()
        .and_then(|d| std::fs::read_dir(d.join("instances")).ok())
        .into_iter()
        .flatten()
        .flatten()
        .map(|e| e.path().join("control"))
        .filter(|p| p.is_dir())
        .collect();
    controls.sort();
    let mut found: Vec<(u16, String)> = controls.iter().flat_map(|c| instances(c)).collect();
    if !link.trim().is_empty() {
        found.extend(instances(Path::new(link.trim())));
    }
    found
}

/// The instances in the folder, newest first.
fn instances(folder: &Path) -> Vec<(u16, String)> {
    let mut found: Vec<(u64, u16, String)> = std::fs::read_dir(folder)
        .into_iter()
        .flatten()
        .flatten()
        .filter(|e| e.path().extension().is_some_and(|x| x == "json"))
        .filter_map(|e| {
            let v: Value = serde_json::from_str(&std::fs::read_to_string(e.path()).ok()?).ok()?;
            let port = u16::try_from(v["port"].as_u64()?).ok()?;
            Some((v["started"].as_u64().unwrap_or(0), port, v["token"].as_str()?.to_string()))
        })
        .collect();
    found.sort_by(|a, b| b.0.cmp(&a.0));
    found.into_iter().map(|(_, port, token)| (port, token)).collect()
}

/// One question to one instance. Ok(None) when it did not answer as expected.
async fn talk(port: u16, token: &str, line: &str) -> std::io::Result<Option<String>> {
    let Some(v) = exchange(port, token, line).await? else { return Ok(None) };
    if let Some(error) = v["error"].as_str() {
        return Ok(Some(error.to_string()));
    }
    let text: Vec<&str> = v["lines"].as_array().into_iter().flatten().filter_map(Value::as_str).collect();
    Ok(Some(if text.is_empty() { "No answer.".to_string() } else { text.join("\n") }))
}

/// One command line to one instance: its final JSON reply, or Ok(None).
async fn exchange(port: u16, token: &str, line: &str) -> std::io::Result<Option<Value>> {
    let stream = TcpStream::connect(("127.0.0.1", port)).await?;
    let (read, mut write) = stream.into_split();
    let mut lines = BufReader::new(read).lines();
    write.write_all(format!("HELLO {token}\n").as_bytes()).await?;
    let hello: Value = serde_json::from_str(&lines.next_line().await?.unwrap_or_default()).unwrap_or(Value::Null);
    if hello["hello"] != "ok" {
        return Ok(None);
    }
    write.write_all(format!("{line}\n").as_bytes()).await?;
    while let Some(reply) = lines.next_line().await? {
        let v: Value = serde_json::from_str(&reply).unwrap_or(Value::Null);
        if v["end"] == true {
            return Ok(Some(v));
        }
    }
    Ok(None)
}

/// Ticks a second, one decimal.
fn rate(tps: f64) -> String {
    format!("{tps:.1} TPS")
}

/// Hytale: the TPS of the sessions the newest answering proxy holds.
async fn hytale_tps(link: &str) -> String {
    for (port, token) in hytale_instances(link) {
        if let Ok(Ok(Some(v))) = tokio::time::timeout(WAIT, exchange(port, &token, "sessions")).await {
            return hytale_lines(&v);
        }
    }
    not_running(false)
}

/// The answer from a `sessions` reply: one line per server, playing sessions first.
fn hytale_lines(v: &Value) -> String {
    if let Some(error) = v["error"].as_str() {
        return error.to_string();
    }
    let mut sessions: Vec<&Value> = v["sessions"].as_array().into_iter().flatten().collect();
    if sessions.is_empty() {
        return "Not connected right now, so I cannot see the server's TPS.".to_string();
    }
    sessions.sort_by_key(|s| s["phase"] != "PLAYING");
    let mut seen: Vec<&str> = Vec::new();
    let mut lines = Vec::new();
    for s in sessions {
        let server = s["server"].as_str().unwrap_or("the server");
        if seen.contains(&server) {
            continue;
        }
        seen.push(server);
        lines.push(match s["tps"].as_f64() {
            Some(tps) => format!("{server}: {}", rate(tps)),
            None => format!("{server}: no reading yet (the server's ticks are still coming in)."),
        });
    }
    lines.join("\n")
}

/// Minecraft: the TPS each ZenithProxy instance of the panel sees.
async fn mc_tps(control: &Path) -> String {
    let file = control.parent().unwrap_or(control).join("instances.json");
    let Ok(list) = std::fs::read_to_string(&file).map_err(drop).and_then(|t| serde_json::from_str::<Value>(&t).map_err(drop)) else {
        return "Zenith Panel's instance list is missing (instances.json next to DISCORD_MC_LINK).".to_string();
    };
    let Ok(http) = reqwest::Client::builder().no_proxy().timeout(WAIT).build() else { return "No answer.".to_string() };
    let mut lines = Vec::new();
    // Only instances the panel runs on this PC: their API answers on the loopback address.
    for inst in list.as_array().into_iter().flatten().filter(|i| i["url"].is_null()) {
        let (Some(port), Some(token)) = (inst["port"].as_u64().and_then(|p| u16::try_from(p).ok()), inst["token"].as_str()) else { continue };
        let name = inst["name"].as_str().unwrap_or("ZenithProxy");
        let reply = http.get(format!("http://127.0.0.1:{port}/api/v1/status")).bearer_auth(token).send().await;
        let status = match reply {
            Ok(r) if r.status().is_success() => r.json::<Value>().await.unwrap_or(Value::Null),
            _ => Value::Null,
        };
        lines.push(format!("{name}: {}", mc_line(&status)));
    }
    if lines.is_empty() { "Zenith Panel has no instances on this PC.".to_string() } else { lines.join("\n") }
}

/// One instance's part of the answer, from its `/api/v1/status` reply (Null when it did not answer).
fn mc_line(status: &Value) -> String {
    let server = status["server"].as_str().map(|s| format!(" on {s}")).unwrap_or_default();
    match status["state"].as_str() {
        None => "not running.".to_string(),
        Some("online") => match status["tps"].as_f64() {
            Some(tps) => format!("{}{server}.", rate(tps)),
            None => format!("online{server}, no reading yet."),
        },
        Some("queue") => match status["queue"]["position"].as_u64() {
            Some(n) => format!("in the queue{server} (position {n}), so no TPS yet."),
            None => format!("in the queue{server}, so no TPS yet."),
        },
        Some(state) => format!("{state}{server}, so no TPS."),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    /// Asks the Orbi instances running on this PC: `cargo test live_orbi -- --ignored --nocapture`.
    #[tokio::test]
    #[ignore]
    async fn live_orbi_online() {
        let answer = ask("", "onlinehytale", "").await;
        println!("{answer}");
        assert!(answer.contains("online"), "{answer}");
    }

    #[test]
    fn tps_commands() {
        assert_eq!(question("tpshytale"), Some("tps"));
        assert_eq!(question("tpsmc"), Some("tps"));
        assert_eq!(link_key("tpsmc"), "DISCORD_MC_LINK");
        assert_eq!(link_key("tpshytale"), "DISCORD_GAME_LINK");
        assert_eq!(question("wisdomhytale"), None);
    }

    #[test]
    fn hytale_answers() {
        let v = json!({"sessions": [
            {"server": "a.example", "phase": "JOINING", "tps": null},
            {"server": "b.example", "phase": "PLAYING", "tps": 19.84},
            {"server": "a.example", "phase": "PLAYING", "tps": 12.0},
        ]});
        assert_eq!(hytale_lines(&v), "b.example: 19.8 TPS\na.example: 12.0 TPS");
        assert_eq!(hytale_lines(&json!({"sessions": []})), "Not connected right now, so I cannot see the server's TPS.");
        assert!(hytale_lines(&json!({"sessions": [{"server": "c", "phase": "CONNECTING", "tps": null}]})).contains("no reading yet"));
    }

    #[test]
    fn minecraft_answers() {
        assert_eq!(mc_line(&json!({"state": "online", "tps": 19.743, "server": "x.net:25565"})), "19.7 TPS on x.net:25565.");
        assert_eq!(mc_line(&json!({"state": "queue", "queue": {"position": 142}, "tps": null})), "in the queue (position 142), so no TPS yet.");
        assert_eq!(mc_line(&json!({"state": "disconnected"})), "disconnected, so no TPS.");
        assert_eq!(mc_line(&Value::Null), "not running.");
    }
}
