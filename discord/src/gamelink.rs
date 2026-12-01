// Questions for a local game companion program: who is online, when someone
// was last seen, their play time and stats. The program answers in lines of
// text; this only passes the question on and the answer back.
//
// Where it is comes from discord.env, outside the repository:
//
//   DISCORD_GAME_LINK=C:\path\to\the\program\control
//
// That folder holds one small JSON file per running instance (port, token,
// start time). The newest instance that answers is asked, over the loopback
// address only: one line `HELLO <token>`, then `bridge <question> [name]`;
// the reply is a JSON line with `lines` (or `error`).

use std::path::Path;
use std::time::Duration;

use serde_json::Value;
use tokio::io::{AsyncBufReadExt, AsyncWriteExt, BufReader};
use tokio::net::TcpStream;

const WAIT: Duration = Duration::from_secs(5);

/// The Discord command for a question, or None when it is not one of them.
pub fn question(command: &str) -> Option<&'static str> {
    match command {
        "onlinehytale" => Some("online"),
        "seenhytale" => Some("seen"),
        "joindatehytale" => Some("joindate"),
        "playtimehytale" => Some("playtime"),
        "statshytale" => Some("stats"),
        _ => None,
    }
}

/// Asks `question` (about `name`, for all but `online`); the answer to post.
pub async fn ask(folder: &str, question: &str, name: &str) -> String {
    if folder.trim().is_empty() {
        return "The game link is not set up (DISCORD_GAME_LINK in discord.env).".to_string();
    }
    let name = name.split_whitespace().next().unwrap_or("").trim_start_matches('@');
    if question != "online" {
        if name.is_empty() {
            return format!("Which player? `!{question}hytale NAME`");
        }
        if name.len() > 32 || !name.chars().all(|c| c.is_alphanumeric() || matches!(c, '_' | '-' | '.')) {
            return "That is not a player name.".to_string();
        }
    }
    let line = if question == "online" { "bridge online".to_string() } else { format!("bridge {question} {name}") };
    for (port, token) in instances(Path::new(folder.trim())) {
        if let Ok(Ok(Some(answer))) = tokio::time::timeout(WAIT, talk(port, &token, &line)).await {
            return answer;
        }
    }
    "The game companion is not running.".to_string()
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
        if v["end"] != true {
            continue;
        }
        if let Some(error) = v["error"].as_str() {
            return Ok(Some(error.to_string()));
        }
        let text: Vec<&str> = v["lines"].as_array().into_iter().flatten().filter_map(Value::as_str).collect();
        return Ok(Some(if text.is_empty() { "No answer.".to_string() } else { text.join("\n") }));
    }
    Ok(None)
}
