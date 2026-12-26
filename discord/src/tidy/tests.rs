// Against a stand-in for Discord on this PC, never the real one.
use super::*;
use serde_json::json;
use std::cell::{Cell, RefCell};
use std::collections::HashMap;
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::task::spawn_local;

const OWNER: &str = "100000000000000001";
const BOT: &str = "200000000000000002";
const STRANGER: &str = "300000000000000003";
const DM: &str = "700000000000000001";
const SERVER: &str = "800000000000000001";
const NOW: u64 = 1_798_200_000_000; // 2026-12-25
const LIVE: Settings = Settings { days: 7, dry: false };
const DRY: Settings = Settings { days: 7, dry: true };

/// The id of a message posted that many days ago.
fn ago(days: f64) -> u64 {
    snowflake_at(NOW - (days * DAY_MS as f64) as u64)
}

fn post(days: f64, author: &str, words: &str) -> Value {
    json!({ "id": ago(days).to_string(), "channel_id": DM, "author": { "id": author }, "content": words, "type": 0,
        "pinned": false, "attachments": [], "edited_timestamp": null })
}

fn with(mut msg: Value, key: &str, value: Value) -> Value {
    msg[key] = value;
    msg
}

#[derive(Default)]
struct Fake {
    messages: RefCell<Vec<Value>>,
    asked: RefCell<Vec<String>>,          // "METHOD path"
    refuse: RefCell<HashMap<String, Vec<(u16, Value, String)>>>, // "METHOD": answers given first, last one first
    dm: RefCell<Value>,
}

impl Fake {
    fn deletes(&self) -> Vec<u64> {
        self.asked.borrow().iter().filter_map(|a| a.strip_prefix("DELETE ")?.rsplit('/').next()?.parse().ok()).collect()
    }
    fn ids(&self) -> Vec<u64> {
        self.messages.borrow().iter().map(|m| m["id"].as_str().unwrap().parse().unwrap()).collect()
    }
    /// As Discord does it: only the bot's own messages can be deleted, and a page is newest first.
    fn answer(&self, method: &str, path: &str) -> (u16, Value, String) {
        if let Some(first) = self.refuse.borrow_mut().get_mut(method).and_then(Vec::pop) {
            return first;
        }
        let ok = |status: u16, body: Value| (status, body, String::new());
        let (path, query) = path.split_once('?').unwrap_or((path, ""));
        let parts: Vec<&str> = path.trim_start_matches("/v10/").split('/').collect();
        match (method, parts.as_slice()) {
            ("POST", ["users", "@me", "channels"]) => ok(200, self.dm.borrow().clone()),
            ("GET", ["channels", channel, "messages"]) => {
                let value = |key: &str| query.split('&').find_map(|p| p.strip_prefix(key)?.strip_prefix('=')?.parse::<u64>().ok());
                let before = value("before").unwrap_or(u64::MAX);
                let id = |m: &Value| m["id"].as_str().unwrap().parse::<u64>().unwrap();
                let mut list: Vec<Value> = self.messages.borrow().iter().filter(|m| m["channel_id"] == **channel && id(m) < before).cloned().collect();
                list.sort_by_key(|m| std::cmp::Reverse(id(m)));
                list.truncate(value("limit").unwrap_or(50) as usize);
                ok(200, json!(list))
            }
            (_, ["channels", channel, "messages", id]) => {
                let mut all = self.messages.borrow_mut();
                let Some(at) = all.iter().position(|m| m["id"] == **id && m["channel_id"] == **channel) else {
                    return ok(404, json!({ "message": "Unknown Message", "code": 10008 }));
                };
                match method {
                    "GET" => ok(200, all[at].clone()),
                    "DELETE" if all[at]["author"]["id"] != BOT => ok(403, json!({ "message": "Cannot execute action on a DM channel", "code": 50003 })),
                    "DELETE" => { all.remove(at); (204, Value::Null, String::new()) }
                    _ => ok(405, Value::Null),
                }
            }
            _ => ok(404, json!({ "message": "Unknown Channel", "code": 10003 })),
        }
    }
}

struct Lab {
    fake: Rc<Fake>,
    place: Place,
    dir: PathBuf,
    busy: Rc<Cell<bool>>,
    asking: Rc<Cell<bool>>,
}

impl Lab {
    async fn new(messages: Vec<Value>) -> Lab {
        Lab::signed_in(messages, true).await
    }

    async fn signed_in(messages: Vec<Value>, bot: bool) -> Lab {
        static RUN: std::sync::atomic::AtomicU32 = std::sync::atomic::AtomicU32::new(0);
        let dir = std::env::temp_dir().join(format!("nova-bridge-tidy-{}-{}", std::process::id(), RUN.fetch_add(1, std::sync::atomic::Ordering::Relaxed)));
        let _ = std::fs::remove_dir_all(&dir);
        std::fs::create_dir_all(dir.join("data")).unwrap();
        std::fs::create_dir_all(dir.join("images")).unwrap();
        let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
        let address = format!("http://{}", listener.local_addr().unwrap());
        let fake = Rc::new(Fake { messages: RefCell::new(messages), dm: RefCell::new(json!({ "id": DM, "type": 1, "recipients": [{ "id": OWNER }] })), ..Default::default() });
        let server = fake.clone();
        spawn_local(async move {
            while let Ok((mut socket, _)) = listener.accept().await {
                let mut raw = Vec::new();
                while !String::from_utf8_lossy(&raw).contains("\r\n\r\n") {
                    let mut part = [0u8; 4096];
                    match socket.read(&mut part).await { Ok(n) if n > 0 => raw.extend_from_slice(&part[..n]), _ => break }
                }
                let head = String::from_utf8_lossy(&raw).into_owned();
                let mut words = head.split(' ');
                let (method, path) = (words.next().unwrap_or("").to_string(), words.next().unwrap_or("").to_string());
                assert!(head.to_lowercase().contains("authorization: bot t\r\n"), "only ever the bot: {head}");
                server.asked.borrow_mut().push(format!("{method} {path}"));
                let (status, body, extra) = server.answer(&method, &path);
                let body = if status == 204 { String::new() } else { body.to_string() };
                let _ = socket.write_all(format!("HTTP/1.1 {status} X\r\n{extra}Content-Length: {}\r\nConnection: close\r\n\r\n{body}", body.len()).as_bytes()).await;
            }
        });
        let account = Account::at(&address, "t", bot);
        *account.me.borrow_mut() = BOT.into();
        let (busy, asking) = (Rc::new(Cell::new(false)), Rc::new(Cell::new(false)));
        let (b, a) = (busy.clone(), asking.clone());
        let place = Place { account, owner: OWNER.into(), data: dir.join("data"), pictures: vec![dir.join("images")], busy: Box::new(move || b.get()), asking: Box::new(move || a.get()) };
        Lab { fake, place, dir, busy, asking }
    }

    fn job(&self) -> Tidy {
        let mut job = Tidy::new(self.dir.join("cleanup.json"));
        job.pace = Duration::ZERO;
        job
    }

    /// Rounds at the same moment until it wants to wait.
    async fn run(&self, job: &mut Tidy, set: Settings) -> Duration {
        for _ in 0..2000 {
            let wait = job.round(set, &self.place, NOW).await;
            if wait >= Duration::from_millis(1) {
                return wait;
            }
        }
        panic!("it never came to rest");
    }

    fn state(&self, name: &str, body: Value) {
        std::fs::write(self.dir.join("data").join(name), body.to_string()).unwrap();
    }
}

impl Drop for Lab {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.dir);
    }
}

fn run<F: std::future::Future>(f: F) -> F::Output {
    let rt = tokio::runtime::Builder::new_current_thread().enable_all().build().unwrap();
    tokio::task::LocalSet::new().block_on(&rt, f)
}

#[test]
fn a_young_message_the_owners_and_another_channels_are_never_deleted() {
    run(async {
        let old = post(30.0, BOT, "an old reply");
        let stays = vec![
            post(6.99, BOT, "younger than the limit"),
            post(31.0, OWNER, "written by the owner"),
            post(32.0, STRANGER, "written by somebody else"),
            with(post(33.0, BOT, "in a server's channel"), "channel_id", json!(SERVER)),
            post(0.1, BOT, "the newest"),
        ];
        let lab = Lab::new(stays.iter().cloned().chain([old.clone()]).collect()).await;
        let mut job = lab.job();
        lab.run(&mut job, LIVE).await;
        assert_eq!(lab.fake.deletes(), vec![ago(30.0)]);
        assert_eq!(*lab.fake.messages.borrow(), stays);
        assert!(!lab.fake.asked.borrow().iter().any(|a| a.contains(SERVER)), "the other channel was never even asked for");
        assert_eq!((job.saved.deleted, job.saved.older), (1, 3));
        assert_eq!(job.saved.kept, BTreeMap::from([("written by the owner".to_string(), 1), ("written by somebody else".to_string(), 1)]));
    });
}

#[test]
fn a_queue_with_wrong_ids_in_it_deletes_nothing_it_should_not() {
    run(async {
        // As if the file had been damaged or edited: each is judged again before it goes.
        let stays = vec![post(1.0, BOT, "young"), post(20.0, OWNER, "the owner's"), with(post(21.0, BOT, "elsewhere"), "channel_id", json!(SERVER)), post(0.0, BOT, "newest")];
        let lab = Lab::new(stays.clone()).await;
        let saved = Saved { account: BOT.into(), channel: DM.into(), days: 7, looked: NOW, queue: vec![ago(0.0), ago(1.0), ago(20.0), ago(21.0)], ..Default::default() };
        assert!(save(&lab.dir.join("cleanup.json"), &saved));
        let mut job = lab.job();
        lab.run(&mut job, LIVE).await;
        assert!(lab.fake.deletes().is_empty() && job.saved.queue.is_empty());
        assert_eq!(*lab.fake.messages.borrow(), stays);
    });
}

#[test]
fn a_dry_run_counts_names_the_kinds_and_deletes_nothing() {
    run(async {
        let all = vec![
            post(9.0, BOT, "**Relay is down** (for 2m)"),
            post(10.0, BOT, "**Relay is back up** after 5m"),
            post(11.0, BOT, "**Reminder:** water the plants"),
            post(12.0, BOT, "Sure, here it is."),
            with(post(13.0, BOT, "kept"), "pinned", json!(true)),
            post(14.0, OWNER, "thanks"),
            post(1.0, BOT, "young"),
        ];
        let lab = Lab::new(all.clone()).await;
        let mut job = lab.job();
        let wait = lab.run(&mut job, DRY).await;
        assert_eq!(wait, Duration::from_millis(DAY_MS), "then once a day");
        assert!(lab.fake.deletes().is_empty() && *lab.fake.messages.borrow() == all);
        let saved = load(&lab.dir.join("cleanup.json"));
        assert_eq!(saved.may_go, BTreeMap::from([("alerts".to_string(), 2), ("reminders".to_string(), 1), ("replies and other posts".to_string(), 1)]));
        assert_eq!(saved.kept, BTreeMap::from([("pinned".to_string(), 1), ("written by the owner".to_string(), 1)]));
        assert!(saved.queue.is_empty() && saved.older == 6);
        assert!(!std::fs::read_to_string(lab.dir.join("cleanup.json")).unwrap().contains("plants"), "no words of a message are written down");
        // Switched to the real thing: it looks again at once and goes to work.
        lab.run(&mut job, LIVE).await;
        assert_eq!(lab.fake.deletes(), vec![ago(12.0), ago(11.0), ago(10.0), ago(9.0)], "one at a time, the oldest first");
    });
}

#[test]
fn everything_that_must_stay_stays() {
    run(async {
        let file = |name: &str, size: u64| json!([{ "id": "1", "filename": name, "size": size }]);
        let recent = chrono::DateTime::from_timestamp_millis((NOW - DAY_MS) as i64).unwrap().to_rfc3339();
        let stays = [
            with(post(10.0, BOT, "x"), "pinned", json!(true)),
            post(10.1, BOT, "**Decision needed** (poll ab12)\nWhich one?"),
            post(10.2, BOT, "**Needs you:** Fix login\nfirst half of a long question"),
            post(10.3, BOT, "second half\n(thread `t`, ref `dd390e`)"),
            post(10.4, BOT, "**Relay is down** (for 2m)"),
            post(10.5, BOT, "**Ops watch**\n- the backup is 3 days old"),
            post(10.6, BOT, "**New error** in west\n- west: TypeError, once (0123abcd)"),
            with(post(10.7, BOT, "an alert written over again and again"), "edited_timestamp", json!(recent)),
            with(post(10.8, BOT, ""), "attachments", file("nova-gone.png", 5)),
            with(post(10.9, BOT, ""), "attachments", file("nova-other-size.png", 5)),
            with(post(11.0, BOT, ""), "attachments", file("../data/ops_watch.json", 5)),
            with(post(11.1, BOT, ""), "type", json!(3)), // a call
            with(post(11.2, BOT, ""), "poll", json!({ "question": {}, "results": { "is_finalized": false } })),
            with(post(11.3, BOT, ""), "sticker_items", json!([{ "id": "1" }])),
            post(11.4, BOT, "**I need your OK first.** I want to use `x`:"),
            with(post(11.5, BOT, "odd"), "pinned", Value::Null),
        ];
        let goes = [
            post(20.0, BOT, "**Relay is down** (for 2m)"), // an earlier time it was down
            post(20.1, BOT, "**Needs you:** Something else\n(thread `t`, ref `aaaaaa`)"),
            with(post(20.2, BOT, ""), "attachments", file("nova-here.png", 5)),
            with(post(20.3, BOT, "a reply"), "type", json!(19)),
            post(20.4, BOT, "**Ops watch**\n- something older"),
        ];
        let lab = Lab::new(stays.iter().chain(&goes).cloned().chain([post(0.1, OWNER, "hi")]).collect()).await;
        lab.asking.set(true);
        std::fs::write(lab.dir.join("images").join("nova-here.png"), "12345").unwrap();
        std::fs::write(lab.dir.join("images").join("nova-other-size.png"), "1234567").unwrap();
        let since = |days: f64| (NOW as f64 - days * DAY_MS as f64) / 1000.0;
        lab.state("t3_polls.json", json!({ "requests": { "dd390e": { "title": "Fix login" } }, "noted": { "eeeeee": 1.0 } }));
        lab.state("phone-alerts.json", json!({ "told": { "relay": { "name": "Relay", "since": since(10.45) } }, "held": [] }));
        lab.state("ops_watch.json", json!({ "open": { "backup": { "text": "the backup is 9 days old", "since": since(10.5), "last_seen": 1 } } }));
        lab.state("error_watch.json", json!({ "told": { "west:0123abcdef99": 5 } }));
        let polls = lab.dir.join("data").join("discord").join("polls");
        std::fs::create_dir_all(&polls).unwrap();
        std::fs::write(polls.join("poll-1.json"), json!({ "id": "ab12", "question": "Which one?", "options": ["a", "b"], "default": 0, "ref": "dd390e", "message": ago(10.1).to_string(), "channel": DM, "posted": 5 }).to_string()).unwrap();
        let mut job = lab.job();
        lab.run(&mut job, LIVE).await;
        let mut gone = lab.fake.deletes();
        gone.sort_unstable();
        let mut want: Vec<u64> = goes.iter().map(|m| m["id"].as_str().unwrap().parse().unwrap()).collect();
        want.sort_unstable();
        assert_eq!(gone, want, "{:?}", job.saved.kept);
        assert_eq!(lab.fake.ids().len(), stays.len() + 1);
        assert_eq!(job.saved.kept["file not found on the PC"], 3);
    });
}

#[test]
fn the_newest_message_stays_however_old() {
    run(async {
        let lab = Lab::new(vec![post(40.0, BOT, "a"), post(30.0, BOT, "b")]).await;
        lab.run(&mut lab.job(), LIVE).await;
        assert_eq!(lab.fake.ids(), vec![ago(30.0)]);
        // Newest once more by the time its turn comes: what was newer has been taken away meanwhile.
        let lab = Lab::new(vec![post(40.0, BOT, "a"), post(1.0, OWNER, "b")]).await;
        let mut job = lab.job();
        job.round(LIVE, &lab.place, NOW).await;
        assert_eq!(job.saved.queue, vec![ago(40.0)]);
        lab.fake.messages.borrow_mut().pop();
        lab.run(&mut job, LIVE).await;
        assert!(lab.fake.deletes().is_empty());
    });
}

#[test]
fn what_changed_since_it_was_queued_counts() {
    run(async {
        let lab = Lab::new(vec![post(9.0, BOT, "a"), post(10.0, BOT, "**Relay is down** (for 2m)"), post(11.0, BOT, "c"), post(0.1, OWNER, "hi")]).await;
        let mut job = lab.job();
        job.round(LIVE, &lab.place, NOW).await;
        assert_eq!(job.saved.queue.len(), 3);
        lab.fake.messages.borrow_mut()[0]["pinned"] = json!(true);
        lab.state("phone-alerts.json", json!({ "told": { "relay": { "name": "Relay", "since": 1.0 } } }));
        lab.run(&mut job, LIVE).await;
        assert_eq!(lab.fake.deletes(), vec![ago(11.0)]);
        // And the days: a longer limit throws the queue away and looks again.
        let lab = Lab::new(vec![post(9.0, BOT, "a"), post(0.1, OWNER, "hi")]).await;
        let mut job = lab.job();
        job.round(LIVE, &lab.place, NOW).await;
        lab.run(&mut job, Settings { days: 30, dry: false }).await;
        assert!(lab.fake.deletes().is_empty());
    });
}

#[test]
fn it_goes_on_after_a_restart_and_a_message_already_gone_is_no_error() {
    run(async {
        let lab = Lab::new((0..250).map(|n| post(10.0 + n as f64 / 100.0, BOT, "old")).chain([post(0.1, OWNER, "hi")]).collect()).await;
        let mut job = lab.job();
        for _ in 0..31 {
            job.round(LIVE, &lab.place, NOW).await; // the look (three pages), then 30 deleted
        }
        assert_eq!(lab.fake.deletes().len(), 30);
        drop(job); // killed: the file still has the last ten of them
        let mut job = lab.job();
        assert_eq!(job.saved.queue.len(), 230);
        lab.run(&mut job, LIVE).await;
        assert_eq!(lab.fake.ids(), vec![ago(0.1)]);
        let deletes = lab.fake.deletes();
        assert_eq!((deletes.len(), deletes.iter().collect::<HashSet<_>>().len()), (250, 250), "each asked for once");
        assert_eq!(lab.fake.asked.borrow().iter().filter(|a| a.contains("limit=100")).count(), 4, "one look, not one a start");
        assert!(load(&lab.dir.join("cleanup.json")).queue.is_empty());
    });
}

#[test]
fn it_waits_as_long_as_discord_says_and_remembers_that() {
    run(async {
        let lab = Lab::new(vec![post(9.0, BOT, "a"), post(0.1, OWNER, "hi")]).await;
        let mut job = lab.job();
        job.round(LIVE, &lab.place, NOW).await;
        lab.fake.refuse.borrow_mut().insert("DELETE".into(), vec![(429, json!({ "retry_after": 95.5, "global": false }), String::new())]);
        let wait = job.round(LIVE, &lab.place, NOW).await;
        assert!(wait >= Duration::from_secs_f64(95.5) && wait < Duration::from_secs(97), "in full, not cut to 30 s: {wait:?}");
        assert_eq!(job.saved.queue.len(), 1, "it is not forgotten");
        // A bridge started again meanwhile does not ask too early.
        let asked = lab.fake.asked.borrow().len();
        let mut again = lab.job();
        assert!(again.round(LIVE, &lab.place, NOW + 10_000).await > Duration::from_secs(80));
        assert_eq!(lab.fake.asked.borrow().len(), asked);
        again.round(LIVE, &lab.place, NOW + 100_000).await;
        assert_eq!(lab.fake.ids(), vec![ago(0.1)]);
        // The header alone counts too, and so does "that was the last one for now".
        lab.fake.refuse.borrow_mut().insert("GET".into(), vec![(200, json!([]), "X-RateLimit-Remaining: 0\r\nX-RateLimit-Reset-After: 1.5\r\n".into()), (429, Value::Null, "Retry-After: 7\r\n".into())]);
        assert_eq!(lab.place.account.asked(reqwest::Method::GET, "/x").await.unwrap().wait, Some(Duration::from_secs(7)));
        assert_eq!(lab.place.account.asked(reqwest::Method::GET, "/x").await.unwrap().wait, Some(Duration::from_millis(1500)));
    });
}

#[test]
fn trouble_at_discord_is_waited_out_and_refusals_stop_it() {
    run(async {
        let lab = Lab::new((0..6).map(|n| post(10.0 + n as f64, BOT, "old")).chain([post(0.1, OWNER, "hi")]).collect()).await;
        let mut job = lab.job();
        job.round(LIVE, &lab.place, NOW).await;
        let down = || (503, Value::Null, String::new());
        lab.fake.refuse.borrow_mut().insert("DELETE".into(), vec![down(), down()]);
        let (first, second) = (job.round(LIVE, &lab.place, NOW).await, job.round(LIVE, &lab.place, NOW).await);
        assert!(first >= Duration::from_secs(5) && second > first && job.saved.queue.len() == 6);
        let no = || (403, json!({ "code": 50013 }), String::new());
        lab.fake.refuse.borrow_mut().insert("DELETE".into(), vec![no(), no(), no(), no()]);
        let wait = lab.run(&mut job, LIVE).await;
        assert_eq!(wait, Duration::from_millis(DAY_MS), "three refusals in a row, then a day of peace");
        assert_eq!(lab.fake.deletes().len(), 5);
        assert_eq!(lab.fake.ids().len(), 7);
    });
}

#[test]
fn alerts_go_first_and_what_cannot_be_read_stops_it() {
    run(async {
        let lab = Lab::new(vec![post(9.0, BOT, "a"), post(0.1, OWNER, "hi")]).await;
        let mut job = lab.job();
        lab.busy.set(true);
        job.round(LIVE, &lab.place, NOW).await;
        assert!(lab.fake.asked.borrow().is_empty(), "nothing is asked of Discord while a message waits to be posted");
        lab.busy.set(false);
        // Its state cannot be read: what is still open cannot be told, before the look and before a deletion.
        std::fs::write(lab.dir.join("data").join("phone-alerts.json"), "{\"told\": {").unwrap();
        assert_eq!(job.round(LIVE, &lab.place, NOW).await, LATER);
        std::fs::remove_file(lab.dir.join("data").join("phone-alerts.json")).unwrap();
        job.round(LIVE, &lab.place, NOW).await;
        assert_eq!(job.saved.queue.len(), 1);
        lab.state("t3_polls.json", json!([]));
        assert_eq!(job.round(LIVE, &lab.place, NOW).await, LATER);
        assert!(lab.fake.deletes().is_empty() && job.saved.queue.len() == 1);
        assert!(Open::read(&lab.dir.join("nowhere"), false).is_err());
    });
}

#[test]
fn only_the_bot_and_only_the_dm_with_the_owner() {
    run(async {
        let all = vec![post(9.0, BOT, "a"), post(0.1, OWNER, "hi")];
        // The call account is a user account: nothing is asked with it at all.
        let lab = Lab::signed_in(all.clone(), false).await;
        lab.job().round(LIVE, &lab.place, NOW).await;
        lab.job().round(DRY, &lab.place, NOW).await;
        assert!(lab.place.account.asked(reqwest::Method::GET, "/x").await.is_err());
        assert!(lab.fake.asked.borrow().is_empty());
        for dm in [
            json!({ "id": DM, "type": 3, "recipients": [{ "id": OWNER }] }),
            json!({ "id": DM, "type": 0 }),
            json!({ "id": DM, "type": 1, "recipients": [{ "id": STRANGER }] }),
            json!({ "id": DM, "type": 1, "recipients": [{ "id": OWNER }, { "id": STRANGER }] }),
            json!({ "id": DM, "type": 1 }),
        ] {
            let lab = Lab::new(all.clone()).await;
            *lab.fake.dm.borrow_mut() = dm.clone();
            assert_eq!(lab.job().round(LIVE, &lab.place, NOW).await, HOUR, "{dm}");
            assert_eq!(lab.fake.asked.borrow().len(), 1, "{dm}: only the DM was asked for");
        }
    });
}

#[test]
fn it_is_off_and_then_dry_unless_told_otherwise() {
    let cfg = |set: &[(&str, &str)]| {
        let none = PathBuf::new;
        Cfg { set: set.iter().map(|(k, v)| (k.to_string(), v.to_string())).collect(), token: String::new(), bot_token: String::new(), owner: String::new(),
            here: none(), root: none(), home: none(), work: none(), env_file: none(), log_file: none(), nova: String::new() }
    };
    let on = ("DISCORD_CLEANUP", "1");
    assert_eq!(settings(&cfg(&[])), Ok(None));
    assert_eq!(settings(&cfg(&[("DISCORD_CLEANUP", ""), ("DISCORD_CLEANUP_DRY_RUN", "0")])), Ok(None));
    assert_eq!(settings(&cfg(&[on])), Ok(Some(DRY)));
    assert_eq!(settings(&cfg(&[on, ("DISCORD_CLEANUP_DRY_RUN", "")])), Ok(Some(DRY)));
    assert_eq!(settings(&cfg(&[on, ("DISCORD_CLEANUP_DRY_RUN", "0"), ("DISCORD_CLEANUP_DAYS", "14")])), Ok(Some(Settings { days: 14, dry: false })));
    for bad in ["0", "-1", "7 days", "0.5", "99999"] {
        assert!(settings(&cfg(&[on, ("DISCORD_CLEANUP_DAYS", bad)])).is_err(), "{bad}");
    }
}
