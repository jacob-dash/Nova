//! Small things every module uses: time, JSON files, and reading JSON the way the Python side does.
use std::io::Write;
use std::path::Path;
use std::sync::OnceLock;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use ring::rand::{SecureRandom, SystemRandom};
use serde_json::Value;
use windows_sys::Win32::Foundation::SYSTEMTIME;
use windows_sys::Win32::System::SystemInformation::GetLocalTime;

/// Unix time in seconds.
pub fn now() -> f64 {
    SystemTime::now().duration_since(UNIX_EPOCH).map_or(0.0, |d| d.as_secs_f64())
}

/// Seconds since this process first asked: never jumps with the clock.
pub fn mono() -> f64 {
    static START: OnceLock<Instant> = OnceLock::new();
    START.get_or_init(Instant::now).elapsed().as_secs_f64()
}

fn local_time() -> SYSTEMTIME {
    unsafe {
        let mut t: SYSTEMTIME = std::mem::zeroed();
        GetLocalTime(&mut t);
        t
    }
}

/// The minute of the local day, 0 to 1439.
pub fn local_minute() -> i64 {
    let t = local_time();
    i64::from(t.wHour) * 60 + i64::from(t.wMinute)
}

/// One log line, stamped. The keeper sends stdout to a file.
pub fn log(text: &str) {
    let t = local_time();
    let mut out = std::io::stdout().lock();
    let _ = writeln!(out, "{:04}-{:02}-{:02} {:02}:{:02}:{:02} {text}", t.wYear, t.wMonth, t.wDay, t.wHour, t.wMinute, t.wSecond);
    let _ = out.flush();
}

pub fn token_hex(bytes: usize) -> String {
    let mut raw = vec![0u8; bytes];
    let _ = SystemRandom::new().fill(&mut raw);
    raw.iter().map(|b| format!("{b:02x}")).collect()
}

/// JSON from a file (a UTF-8 byte order mark is fine), or None.
pub fn read_json(path: &Path) -> Option<Value> {
    let raw = std::fs::read(path).ok()?;
    serde_json::from_slice(raw.strip_prefix(b"\xef\xbb\xbf").unwrap_or(&raw)).ok()
}

/// Written beside the file, flushed, then put in its place: a reader sees the old file or the new one.
pub fn write_atomic(path: &Path, data: &[u8]) -> std::io::Result<()> {
    if let Some(folder) = path.parent() {
        std::fs::create_dir_all(folder)?;
    }
    let name = path.file_name().map(|n| n.to_string_lossy().into_owned()).unwrap_or_default();
    let tmp = path.with_file_name(format!("{name}.{}.{}.tmp", std::process::id(), token_hex(4)));
    let written = (|| {
        let mut f = std::fs::File::create(&tmp)?;
        f.write_all(data)?;
        f.sync_all()
    })();
    if let Err(e) = written {
        let _ = std::fs::remove_file(&tmp);
        return Err(e);
    }
    for i in 0..21u64 {
        match std::fs::rename(&tmp, path) {
            Ok(()) => return Ok(()),
            // A reader (antivirus, backup) can hold the target for a moment on Windows.
            Err(e) if i == 20 => {
                let _ = std::fs::remove_file(&tmp);
                return Err(e);
            }
            Err(_) => std::thread::sleep(Duration::from_millis(25 * (i + 1))),
        }
    }
    Ok(())
}

pub fn write_json(path: &Path, value: &Value) -> std::io::Result<()> {
    write_atomic(path, serde_json::to_string(value)?.as_bytes())
}

/// A file's modification time in nanoseconds, or None when it is not there.
pub fn mtime(path: &Path) -> Option<u128> {
    std::fs::metadata(path).ok()?.modified().ok()?.duration_since(UNIX_EPOCH).ok().map(|d| d.as_nanos())
}

/// Python's float(value): a number, a numeric text or a bool; None for anything else.
pub fn float(v: Option<&Value>) -> Option<f64> {
    match v? {
        Value::Number(n) => n.as_f64(),
        Value::String(s) => s.trim().parse().ok(),
        Value::Bool(b) => Some(f64::from(u8::from(*b))),
        _ => None,
    }
}

/// A finite number that is not a bool, else None.
pub fn number(v: Option<&Value>) -> Option<f64> {
    v.and_then(Value::as_f64).filter(|n| n.is_finite())
}

/// A number as JSON, whole ones without ".0".
pub fn num_json(v: Option<f64>) -> Value {
    match v {
        Some(n) if n.fract() == 0.0 && n.abs() < 9e15 => Value::from(n as i64),
        Some(n) => Value::from(n),
        None => Value::Null,
    }
}

pub fn text<'a>(v: &'a Value, key: &str) -> &'a str {
    v.get(key).and_then(Value::as_str).unwrap_or("")
}

/// The first n characters.
pub fn cut(s: &str, n: usize) -> String {
    s.chars().take(n).collect()
}

/// Python's round(x) for display: halves go to the even neighbour.
pub fn round(x: f64) -> i64 {
    x.round_ties_even() as i64
}

/// round(x, digits)
pub fn round_to(x: f64, digits: i32) -> f64 {
    let m = 10f64.powi(digits);
    (x * m).round_ties_even() / m
}

/// `{**defaults, **given}`; a bare true / false stands for {"enabled": ...}, as in config.json.
pub fn options(defaults: Value, given: Option<&Value>) -> Value {
    let mut out = defaults;
    match given {
        Some(Value::Object(g)) => {
            for (k, v) in g {
                out[k.as_str()] = v.clone();
            }
        }
        None | Some(Value::Null) => {}
        Some(other) => out["enabled"] = Value::Bool(truthy(other)),
    }
    out
}

pub fn truthy(v: &Value) -> bool {
    match v {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64() != Some(0.0),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

/// max(low, float(opt[key])), or the default when that is no number.
pub fn setting(opt: &Value, defaults: &Value, key: &str, low: f64) -> f64 {
    float(opt.get(key)).or_else(|| float(defaults.get(key))).unwrap_or(0.0).max(low)
}

/// Whether a list in the settings names this text.
pub fn listed(list: Option<&Value>, what: &str) -> bool {
    list.and_then(Value::as_array).is_some_and(|a| a.iter().any(|v| v.as_str() == Some(what)))
}
