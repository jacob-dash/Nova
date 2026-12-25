//! !drop, written by the owner in the Discord channel of a tracked 4chan thread. The thread tracker (its own
//! program on this PC) does all of it: it looks the channel up by its id, stops relaying the thread and then
//! deletes the channel, if it is one it made. This only recognises the command, asks, and words what went wrong.
//! The same functions are in bridge.mjs; tests/discord_rust_parity.test.mjs holds the two together.
use crate::Cfg;
use serde_json::{json, Value};
use std::path::PathBuf;
use std::time::Duration;

const TRACKER: &str = "http://127.0.0.1:8875";
const WAIT: Duration = Duration::from_secs(300); // the tracker tries a slow Discord several times over
const UNSURE: &str = "no clear answer"; // it was asked, so it may have done it

/// Whether this message is the command: exactly !drop, with nothing else in it, typed as a message (type 0) or a
/// reply (19). Discord's own notices are other types: a new Discord thread's has its name as the content.
/// Deleting cannot be undone.
pub fn is_command(msg: &Value) -> bool {
    msg["content"] == "!drop" && matches!(msg["type"].as_i64(), Some(0 | 19)) && msg["attachments"].as_array().is_none_or(|a| a.is_empty())
}

/// The tracker's answer for a channel, or why there is none.
pub async fn ask(web: &reqwest::Client, cfg: &Cfg, channel: &str) -> Result<Value, String> {
    let url = match cfg.get("DISCORD_THREAD_TRACKER_URL") {
        "" => TRACKER,
        set => set.trim_end_matches('/'),
    };
    if !crate::on_this_pc(url) {
        return Err("DISCORD_THREAD_TRACKER_URL is not an address on this PC".into());
    }
    let file = match cfg.get("DISCORD_THREAD_TRACKER_KEY_FILE") {
        "" => PathBuf::from(std::env::var_os("LOCALAPPDATA").unwrap_or_default()).join("thread-tracker").join("admin-token.txt"),
        set => PathBuf::from(set),
    };
    let token = std::fs::read_to_string(file).map_err(|_| "its admin token could not be read".to_string())?;
    let sent = web.post(format!("{url}/api/drop")).header("x-admin-token", token.trim()).json(&json!({ "channel_id": channel })).timeout(WAIT).send().await;
    let failed = |e: reqwest::Error| if e.is_connect() { "it is not running".to_string() } else { UNSURE.to_string() };
    let reply = sent.map_err(failed)?;
    if !reply.status().is_success() {
        return Err(format!("it answered {}", reply.status().as_u16()));
    }
    reply.json().await.map_err(failed)
}

pub fn for_log(answer: &Result<Value, String>) -> String {
    match answer {
        Err(why) => format!("no answer from the thread tracker ({why})"),
        Ok(a) if a["tracked"] != true => "not a tracked thread's channel".into(),
        Ok(a) if a["dropped"] != true => "the thread could not be dropped".into(),
        Ok(a) if a["channel_deleted"] == true => "thread dropped, channel deleted".into(),
        Ok(_) => "thread dropped, channel kept".into(),
    }
}

/// What to say in the channel: nothing when it is gone or was never a tracked thread's. topic is the channel's,
/// for when the tracker gave no answer: the ones it makes carry its words there (TOPIC in tracker/service.py).
pub fn words(answer: &Result<Value, String>, topic: Option<&str>) -> Option<String> {
    match answer {
        Err(why) => {
            let ours = topic.is_some_and(|t| t.starts_with("Relay of the /") && t.contains("/ thread matching \""));
            ours.then(|| {
                if why == UNSURE {
                    "The thread tracker gave no clear answer, so I don't know whether this thread is dropped.".to_string()
                } else {
                    "Not dropped, and nothing was deleted: the thread tracker is not working.".to_string()
                }
            })
        }
        Ok(a) if a["tracked"] != true || (a["dropped"] == true && a["channel_deleted"] == true) => None,
        Ok(a) if a["dropped"] != true => Some(format!("Not dropped, and nothing was deleted: {}.", a["error"].as_str().unwrap_or("the thread tracker did not say why"))),
        Ok(a) => Some(format!("Tracking dropped. The channel stays: {}.", a["kept"].as_str().unwrap_or("the thread tracker did not say why"))),
    }
}
