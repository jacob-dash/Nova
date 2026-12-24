//! A small HTTP/1.1 server for loopback ports: one request per connection, a thread for each, at most MOST at once.
use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;
use std::time::{Duration, Instant};

const MOST: usize = 64;
const HEAD_LIMIT: usize = 32 * 1024;
const BODY_LIMIT: usize = 64 * 1024;
const PATIENCE: Duration = Duration::from_secs(10); // for the whole request to arrive

pub struct Request {
    pub method: String,
    pub path: String,
    headers: Vec<(String, String)>,
    pub body: Vec<u8>,
}

impl Request {
    pub fn header(&self, name: &str) -> &str {
        self.headers.iter().find(|(k, _)| k == name).map_or("", |(_, v)| v)
    }
}

pub struct Response {
    status: u16,
    headers: Vec<(String, String)>,
    body: Vec<u8>,
}

impl Response {
    pub fn new(status: u16, kind: &str, body: impl Into<Vec<u8>>) -> Response {
        let headers = if kind.is_empty() { Vec::new() } else { vec![("Content-Type".to_string(), kind.to_string())] };
        Response { status, headers, body: body.into() }
    }
    pub fn with(mut self, headers: Vec<(&'static str, String)>) -> Response {
        for (k, v) in headers {
            self.set(k, &v);
        }
        self
    }
    pub fn set(&mut self, name: &str, value: &str) {
        match self.headers.iter_mut().find(|(k, _)| k == name) {
            Some(known) => known.1 = value.to_string(),
            None => self.headers.push((name.to_string(), value.to_string())),
        }
    }
}

pub type Handler = Arc<dyn Fn(&Request) -> Response + Send + Sync>;

pub fn serve(listener: TcpListener, handler: Handler) {
    let busy = Arc::new(AtomicUsize::new(0));
    loop {
        let Ok((conn, _)) = listener.accept() else {
            std::thread::sleep(Duration::from_millis(50)); // one client's reset must not end the port
            continue;
        };
        if busy.load(Ordering::Relaxed) >= MOST {
            continue; // dropped: closes at once
        }
        busy.fetch_add(1, Ordering::Relaxed);
        let (handler, count) = (handler.clone(), busy.clone());
        let started = std::thread::Builder::new().stack_size(512 * 1024).spawn(move || {
            // The count goes down even when a handler panics, or 64 of those would close the port for good.
            struct Done(Arc<AtomicUsize>);
            impl Drop for Done {
                fn drop(&mut self) {
                    self.0.fetch_sub(1, Ordering::Relaxed);
                }
            }
            let _done = Done(count);
            handle(conn, &handler);
        });
        if started.is_err() {
            busy.fetch_sub(1, Ordering::Relaxed);
        }
    }
}

fn read_request(conn: &mut TcpStream) -> Option<Request> {
    let end = Instant::now() + PATIENCE;
    let mut buf = Vec::with_capacity(2048);
    let mut chunk = [0u8; 4096];
    let mut more = |buf: &mut Vec<u8>| -> Option<()> {
        let left = end.checked_duration_since(Instant::now()).filter(|d| !d.is_zero())?;
        conn.set_read_timeout(Some(left)).ok()?;
        match conn.read(&mut chunk) {
            Ok(n) if n > 0 => {
                buf.extend_from_slice(&chunk[..n]);
                Some(())
            }
            _ => None,
        }
    };
    let head_end = loop {
        if let Some(at) = buf.windows(4).position(|w| w == b"\r\n\r\n") {
            break at;
        }
        if buf.len() > HEAD_LIMIT {
            return None;
        }
        more(&mut buf)?;
    };
    let head = String::from_utf8_lossy(&buf[..head_end]).into_owned();
    let mut lines = head.split("\r\n");
    let mut first = lines.next()?.split(' ');
    let (method, target) = (first.next()?.to_string(), first.next()?);
    let path = target.split('?').next().unwrap_or("/").to_string();
    let headers: Vec<(String, String)> = lines.filter_map(|l| l.split_once(':')).map(|(k, v)| (k.trim().to_ascii_lowercase(), v.trim().to_string())).collect();
    let mut req = Request { method, path, headers, body: buf[head_end + 4..].to_vec() };
    if !req.header("transfer-encoding").is_empty() {
        // Chunked: enough for the gateway's proxy, which may pass a small post on this way.
        loop {
            if let Some(body) = unchunk(&req.body) {
                req.body = body;
                return Some(req);
            }
            if req.body.len() > BODY_LIMIT {
                return None;
            }
            more(&mut req.body)?;
        }
    }
    let length = req.header("content-length").parse::<usize>().unwrap_or(0).min(BODY_LIMIT);
    while req.body.len() < length {
        more(&mut req.body)?;
    }
    req.body.truncate(length);
    Some(req)
}

/// The body once all of it is there, else None.
fn unchunk(mut raw: &[u8]) -> Option<Vec<u8>> {
    let mut out = Vec::new();
    loop {
        let at = raw.windows(2).position(|w| w == b"\r\n")?;
        let size = std::str::from_utf8(&raw[..at]).ok()?.split(';').next()?.trim();
        let n = usize::from_str_radix(size, 16).ok()?;
        raw = &raw[at + 2..];
        if n == 0 {
            return Some(out);
        }
        out.extend_from_slice(raw.get(..n)?);
        raw = raw.get(n + 2..)?;
    }
}

fn reason(status: u16) -> &'static str {
    match status {
        200 => "OK",
        304 => "Not Modified",
        400 => "Bad Request",
        401 => "Unauthorized",
        403 => "Forbidden",
        404 => "Not Found",
        405 => "Method Not Allowed",
        409 => "Conflict",
        413 => "Content Too Large",
        421 => "Misdirected Request",
        429 => "Too Many Requests",
        _ => "Service Unavailable",
    }
}

fn handle(mut conn: TcpStream, handler: &Handler) {
    let _ = conn.set_write_timeout(Some(PATIENCE));
    let _ = conn.set_nodelay(true);
    let Some(req) = read_request(&mut conn) else { return };
    let r = handler(&req);
    let mut out = format!("HTTP/1.1 {} {}\r\n", r.status, reason(r.status));
    for (k, v) in &r.headers {
        out += &format!("{k}: {v}\r\n");
    }
    out += &format!("Content-Length: {}\r\nConnection: close\r\n\r\n", r.body.len());
    let mut out = out.into_bytes();
    if req.method != "HEAD" && r.status != 304 {
        out.extend_from_slice(&r.body);
    }
    if conn.write_all(&out).is_ok() {
        let _ = conn.shutdown(std::net::Shutdown::Write);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn chunks_are_put_together() {
        assert_eq!(unchunk(b"3\r\nabc\r\n2;x\r\nde\r\n0\r\n\r\n").unwrap(), b"abcde");
        assert!(unchunk(b"9\r\nabc\r\n0\r\n\r\n").is_none());
    }

    #[test]
    fn a_chunk_may_hold_what_looks_like_the_end() {
        let door = TcpListener::bind("127.0.0.1:0").unwrap();
        let to = door.local_addr().unwrap();
        std::thread::spawn(move || serve(door, Arc::new(|r| Response::new(200, "text/plain", r.body.clone()))));
        let mut c = TcpStream::connect(to).unwrap();
        c.write_all(b"POST / HTTP/1.1\r\nHost: x\r\nTransfer-Encoding: chunked\r\n\r\n7\r\na0\r\n\r\nb\r\n").unwrap();
        std::thread::sleep(Duration::from_millis(200));
        c.write_all(b"2\r\ncd\r\n0\r\n\r\n").unwrap();
        let mut s = String::new();
        let _ = c.read_to_string(&mut s);
        assert!(s.ends_with("a0\r\n\r\nbcd"), "{s}");
    }

    #[test]
    fn a_panic_in_a_handler_does_not_use_up_the_port() {
        let door = TcpListener::bind("127.0.0.1:0").unwrap();
        let to = door.local_addr().unwrap();
        std::thread::spawn(move || serve(door, Arc::new(|r| if r.path == "/bad" { panic!("no") } else { Response::new(200, "text/plain", "hi") })));
        let ask = |path: &str| {
            let mut c = TcpStream::connect(to).unwrap();
            write!(c, "GET {path} HTTP/1.1\r\nHost: x\r\n\r\n").unwrap();
            let mut s = String::new();
            let _ = c.read_to_string(&mut s);
            s
        };
        for _ in 0..MOST + 5 {
            ask("/bad");
        }
        assert!(ask("/").ends_with("hi"));
    }
}
