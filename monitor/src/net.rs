//! Going out: a small HTTP client for this PC's own ports (connections kept between looks), the outside heartbeat,
//! and child processes with a time limit.
use std::collections::HashMap;
use std::io::{Read, Write};
use std::net::{SocketAddr, TcpStream, ToSocketAddrs};
use std::os::windows::process::CommandExt;
use std::path::Path;
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

const NO_WINDOW: u32 = 0x0800_0000;
const MAX_BODY: usize = 6_000_000;

/// Why a request got no answer: a short kind ("ReadTimeout", "ConnectError", ...) and the words.
#[derive(Debug, Clone)]
pub struct Fault {
    pub kind: &'static str,
    pub words: String,
}

impl Fault {
    fn new(kind: &'static str, words: impl ToString) -> Fault {
        Fault { kind, words: words.to_string() }
    }
    fn io(e: &std::io::Error, kind: &'static str, late: &'static str) -> Fault {
        let timed_out = matches!(e.kind(), std::io::ErrorKind::TimedOut | std::io::ErrorKind::WouldBlock);
        Fault::new(if timed_out { late } else { kind }, e)
    }
    pub fn text(&self) -> String {
        crate::kit::cut(&format!("{}: {}", self.kind, self.words), 160)
    }
}

pub struct Reply {
    pub status: u16,
    pub body: Vec<u8>,
}

impl Reply {
    pub fn ok(&self) -> bool {
        (200..300).contains(&self.status)
    }
}

/// ("127.0.0.1:8890", 8890) from a local origin; a monitored address is never anywhere else.
fn local_host(base: &str) -> Result<(String, u16), Fault> {
    let bad = || Fault::new("ValueError", "Monitoring endpoints must be local origins.");
    let host = base.strip_prefix("http://").ok_or_else(bad)?.trim_end_matches('/');
    let (name, port) = match host.rsplit_once(':') {
        Some((n, p)) if !n.ends_with(':') => (n, p.parse().map_err(|_| bad())?),
        _ => (host, 80),
    };
    if !matches!(name, "127.0.0.1" | "localhost" | "[::1]") {
        return Err(bad());
    }
    Ok((host.to_string(), port))
}

#[derive(Default)]
pub struct Client {
    open: HashMap<String, TcpStream>,
}

impl Client {
    /// GET on a kept connection. One that the app closed just as it was reused is tried once more on a new one, so
    /// it never counts as the app being down.
    pub fn get(&mut self, base: &str, path: &str, headers: &[(String, String)], limit: Duration) -> Result<Reply, Fault> {
        let (host, port) = local_host(base)?;
        if let Some(old) = self.open.remove(&host) {
            match self.ask(old, &host, path, headers, limit) {
                Err(f) if !f.kind.contains("Timeout") => {}
                other => return other,
            }
        }
        let to = SocketAddr::from(([127, 0, 0, 1], port));
        let conn = TcpStream::connect_timeout(&to, limit).map_err(|e| Fault::io(&e, "ConnectError", "ConnectTimeout"))?;
        let _ = conn.set_nodelay(true);
        self.ask(conn, &host, path, headers, limit)
    }

    fn ask(&mut self, mut conn: TcpStream, host: &str, path: &str, headers: &[(String, String)], limit: Duration) -> Result<Reply, Fault> {
        let end = Instant::now() + limit;
        let mut head = format!("GET {path} HTTP/1.1\r\n");
        if !headers.iter().any(|(k, _)| k.eq_ignore_ascii_case("host")) {
            head += &format!("Host: {host}\r\n");
        }
        for (k, v) in headers.iter().filter(|(k, v)| !k.contains(['\r', '\n', ':']) && !v.contains(['\r', '\n'])) {
            head += &format!("{k}: {v}\r\n");
        }
        head += "Accept: */*\r\nUser-Agent: nova-monitor\r\n\r\n";
        let _ = conn.set_write_timeout(Some(limit));
        conn.write_all(head.as_bytes()).map_err(|e| Fault::io(&e, "WriteError", "WriteTimeout"))?;
        let mut input = Input { conn: &mut conn, buf: Vec::new(), at: 0, end };
        let first = input.line()?;
        let status: u16 = first.strip_prefix("HTTP/1.").and_then(|l| l.get(2..5)).and_then(|s| s.parse().ok())
            .ok_or_else(|| Fault::new("RemoteProtocolError", "not an HTTP answer"))?;
        let (mut length, mut chunked, mut close) = (None, false, first.starts_with("HTTP/1.0"));
        loop {
            let line = input.line()?;
            if line.is_empty() {
                break;
            }
            let Some((k, v)) = line.split_once(':') else { continue };
            let v = v.trim();
            match k.to_ascii_lowercase().as_str() {
                "content-length" => length = v.parse::<usize>().ok(),
                "transfer-encoding" => chunked = v.to_ascii_lowercase().contains("chunked"),
                "connection" => close = v.eq_ignore_ascii_case("close"),
                _ => {}
            }
        }
        let mut body = Vec::new();
        if chunked {
            loop {
                let size = input.line()?;
                let n = usize::from_str_radix(size.split(';').next().unwrap_or("").trim(), 16)
                    .map_err(|_| Fault::new("RemoteProtocolError", "bad chunk"))?;
                if n == 0 {
                    while !input.line()?.is_empty() {}
                    break;
                }
                input.take(n, &mut body)?;
                input.line()?;
            }
        } else if let Some(n) = length {
            input.take(n, &mut body)?;
        } else if status != 204 && status != 304 {
            close = true;
            input.rest(&mut body)?;
        }
        if !close {
            self.open.insert(host.to_string(), conn);
        }
        Ok(Reply { status, body })
    }
}

struct Input<'a> {
    conn: &'a mut TcpStream,
    buf: Vec<u8>,
    at: usize,
    end: Instant,
}

impl Input<'_> {
    /// More bytes; false at the end of the stream.
    fn fill(&mut self) -> Result<bool, Fault> {
        let left = self.end.saturating_duration_since(Instant::now());
        if left.is_zero() {
            return Err(Fault::new("ReadTimeout", "no full answer in time"));
        }
        let _ = self.conn.set_read_timeout(Some(left));
        if self.at > 0 {
            self.buf.drain(..self.at);
            self.at = 0;
        }
        let had = self.buf.len();
        self.buf.resize(had + 16 * 1024, 0);
        let got = self.conn.read(&mut self.buf[had..]);
        self.buf.truncate(had + *got.as_ref().unwrap_or(&0));
        got.map(|n| n > 0).map_err(|e| Fault::io(&e, "ReadError", "ReadTimeout"))
    }

    fn line(&mut self) -> Result<String, Fault> {
        loop {
            if let Some(n) = self.buf[self.at..].iter().position(|b| *b == b'\n') {
                let line = String::from_utf8_lossy(&self.buf[self.at..self.at + n]).trim_end().to_string();
                self.at += n + 1;
                return Ok(line);
            }
            if self.buf.len() - self.at > 32 * 1024 {
                return Err(Fault::new("RemoteProtocolError", "header too long"));
            }
            if !self.fill()? {
                return Err(Fault::new("RemoteProtocolError", "disconnected without an answer"));
            }
        }
    }

    fn take(&mut self, mut n: usize, body: &mut Vec<u8>) -> Result<(), Fault> {
        if n > MAX_BODY || body.len() + n > MAX_BODY {
            return Err(Fault::new("ValueError", "Telemetry response too large"));
        }
        while n > 0 {
            let have = (self.buf.len() - self.at).min(n);
            body.extend_from_slice(&self.buf[self.at..self.at + have]);
            self.at += have;
            n -= have;
            if n > 0 && !self.fill()? {
                return Err(Fault::new("RemoteProtocolError", "answer cut short"));
            }
        }
        Ok(())
    }

    fn rest(&mut self, body: &mut Vec<u8>) -> Result<(), Fault> {
        loop {
            let have = self.buf.len() - self.at;
            self.take(have, body)?;
            if !self.fill()? {
                return Ok(());
            }
        }
    }
}

/// GET an https address and throw the answer away: the outside watcher only wants to be called. The words of a
/// failure never hold the address (it is a secret). A redirect is not followed and counts as a failure.
pub fn ping(url: &str) -> Result<(), String> {
    let rest = url.strip_prefix("https://").ok_or("not https")?;
    let (host, path) = rest.split_once('/').map_or((rest, String::from("/")), |(h, p)| (h, format!("/{p}")));
    let (name, port) = host.rsplit_once(':').map_or((host, 443), |(n, p)| (n, p.parse().unwrap_or(443)));
    let limit = Duration::from_secs(10);
    let mut last = String::from("no address");
    for to in (name, port).to_socket_addrs().map_err(|_| "name not found")? {
        let conn = match TcpStream::connect_timeout(&to, limit) {
            Ok(c) => c,
            Err(e) => {
                last = e.kind().to_string();
                continue;
            }
        };
        let _ = (conn.set_read_timeout(Some(limit)), conn.set_write_timeout(Some(limit)));
        let tls = native_tls::TlsConnector::new().map_err(|_| "no TLS")?;
        let mut conn = tls.connect(name, conn).map_err(|_| "TLS failed")?;
        conn.write_all(format!("GET {path} HTTP/1.1\r\nHost: {host}\r\nUser-Agent: nova-monitor\r\nConnection: close\r\n\r\n").as_bytes())
            .map_err(|e| e.kind().to_string())?;
        let mut head = [0u8; 12];
        conn.read_exact(&mut head).map_err(|e| e.kind().to_string())?;
        return if head[9] == b'2' { Ok(()) } else { Err(format!("answered {}", String::from_utf8_lossy(&head[9..]))) };
    }
    Err(last)
}

pub enum CmdFault {
    Late,
    Os(String),
}

/// What a pipe has given so far, and whether it closed.
#[derive(Default)]
struct Piped(std::sync::Mutex<(Vec<u8>, bool)>, std::sync::Condvar);

impl Piped {
    fn read(pipe: Option<impl Read + Send + 'static>) -> std::sync::Arc<Piped> {
        let piped = std::sync::Arc::new(Piped::default());
        let own = piped.clone();
        std::thread::spawn(move || {
            let mut chunk = [0u8; 8192];
            if let Some(mut p) = pipe {
                while let Some(n) = p.read(&mut chunk).ok().filter(|n| *n > 0) {
                    own.0.lock().unwrap().0.extend_from_slice(&chunk[..n]);
                }
            }
            own.0.lock().unwrap().1 = true;
            own.1.notify_all();
        });
        piped
    }

    /// Waits for the end of the pipe, this long at most.
    fn closed(&self, wait: Duration) -> bool {
        self.1.wait_timeout_while(self.0.lock().unwrap(), wait, |p| !p.1).unwrap().0.1
    }

    fn take(&self) -> Vec<u8> {
        std::mem::take(&mut self.0.lock().unwrap().0)
    }
}

/// Runs a program to its end: (exit code, stdout, stderr). Killed when it takes longer than the limit.
pub fn run(program: &str, args: &[&str], cwd: Option<&Path>, input: Option<&[u8]>, limit: Duration) -> Result<(i32, Vec<u8>, Vec<u8>), CmdFault> {
    let os = |e: std::io::Error| CmdFault::Os(e.to_string());
    let mut command = Command::new(program);
    command.args(args).creation_flags(NO_WINDOW).stdout(Stdio::piped()).stderr(Stdio::piped());
    command.stdin(if input.is_some() { Stdio::piped() } else { Stdio::null() });
    if let Some(folder) = cwd {
        command.current_dir(folder);
    }
    let end = Instant::now() + limit;
    let mut child = command.spawn().map_err(os)?;
    if let (Some(mut pipe), Some(data)) = (child.stdin.take(), input.map(<[u8]>::to_vec)) {
        std::thread::spawn(move || pipe.write_all(&data));
    }
    let (out, err) = (Piped::read(child.stdout.take()), Piped::read(child.stderr.take()));
    // The pipes close when the program ends, unless something it started kept them: then its own end counts, seen
    // within a second, and what it had said by then.
    while Instant::now() < end {
        let slice = end.saturating_duration_since(Instant::now()).min(Duration::from_secs(1));
        let closed = out.closed(slice) && err.closed(slice);
        if let Some(status) = child.try_wait().map_err(os)? {
            if !closed {
                (out.closed(Duration::from_millis(200)), err.closed(Duration::from_millis(200)));
            }
            return Ok((status.code().unwrap_or(-1), out.take(), err.take()));
        }
        if closed {
            std::thread::sleep(Duration::from_millis(5));
        }
    }
    // With everything it started.
    let _ = Command::new("taskkill").args(["/T", "/F", "/PID", &child.id().to_string()]).creation_flags(NO_WINDOW)
        .stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null()).status();
    let _ = child.kill();
    let _ = child.wait();
    Err(CmdFault::Late)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_program_that_ended_counts_as_ended_even_when_its_child_keeps_the_pipes() {
        let began = Instant::now();
        let got = run("cmd", &["/c", "echo hi& start /b ping -n 20 127.0.0.1"], None, None, Duration::from_secs(15));
        let Ok((code, out, _)) = got else { panic!("late") };
        assert!(code == 0 && String::from_utf8_lossy(&out).contains("hi") && began.elapsed() < Duration::from_secs(8));
    }

    #[test]
    fn a_program_that_takes_too_long_is_ended() {
        let began = Instant::now();
        assert!(matches!(run("ping", &["-n", "30", "127.0.0.1"], None, None, Duration::from_secs(1)), Err(CmdFault::Late)));
        assert!(began.elapsed() < Duration::from_secs(10));
        let (code, out, _) = run("cmd", &["/c", "echo done& exit 3"], None, None, Duration::from_secs(10)).ok().unwrap();
        assert_eq!((code, String::from_utf8_lossy(&out).trim()), (3, "done"));
    }
}
