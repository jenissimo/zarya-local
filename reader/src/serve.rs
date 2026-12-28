//! A server for one page of one reader: standard library, this machine only, a secret in the path.
//! The page may talk only to itself: a foreign page can neither read it nor post to it.
//! It knows nothing about documents. Every question goes to the thread of the reader and waits there for its answer.
use crate::{Tr, Wake, draw};
use serde_json::Value;
use std::collections::HashMap;
use std::io::{Read, Write};
use std::net::{SocketAddr, TcpListener, TcpStream};
use std::path::PathBuf;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
use std::sync::mpsc::{Receiver, RecvTimeoutError, Sender, SyncSender, channel, sync_channel};
use std::time::Duration;

const HEAD: usize = 16 << 10;
const BODY: usize = 256 << 10;
const GUESTS: usize = 24;
const PATIENCE: Duration = Duration::from_secs(5);
/// Bigger pictures are not sent.
const PICTURE: u64 = 32 << 20;

pub enum Ask {
    Image(u32),
    Post(String, Value),
    /// Somebody listens from now on. The answer to it is the stream of messages.
    Listen(SyncSender<String>),
}

pub enum Reply {
    Json(Value),
    File(PathBuf, &'static str),
    No(String),
}

pub struct Request {
    pub ask: Ask,
    pub reply: SyncSender<Reply>,
}

pub struct Server {
    pub url: String,
    pub requests: Receiver<Request>,
    listeners: Vec<SyncSender<String>>,
    address: SocketAddr,
    stop: Arc<AtomicBool>,
}

impl Server {
    /// Tells every open page. One that does not keep up is dropped, it comes back and reads all anew.
    pub fn tell(&mut self, message: &Value) {
        if !self.listeners.is_empty() {
            let text = message.to_string();
            self.listeners.retain(|l| l.try_send(text.clone()).is_ok());
        }
    }

    pub fn listen(&mut self, listener: SyncSender<String>, first: Vec<Value>) {
        if listener.try_send(Value::Array(first).to_string()).is_ok() {
            self.listeners.push(listener);
        }
    }

    pub fn alone(&self) -> bool {
        self.listeners.is_empty()
    }
}

impl Drop for Server {
    fn drop(&mut self) {
        self.stop.store(true, Ordering::SeqCst);
        // Wakes the thread that waits for the next guest. It listens until then, so this does not wait. With a time limit Windows
        // would start a thread of its own that stays for half a minute.
        let _ = TcpStream::connect(self.address);
    }
}

fn secret() -> std::io::Result<String> {
    let mut raw = [0u8; 16];
    #[cfg(windows)]
    {
        use windows_sys::Win32::Security::Cryptography::*;
        if unsafe { BCryptGenRandom(std::ptr::null_mut(), raw.as_mut_ptr(), 16, BCRYPT_USE_SYSTEM_PREFERRED_RNG) } != 0 {
            return Err(std::io::Error::other("no random numbers"));
        }
    }
    #[cfg(not(windows))]
    std::fs::File::open("/dev/urandom")?.read_exact(&mut raw)?;
    Ok(raw.iter().map(|b| format!("{b:02x}")).collect())
}

fn same(a: &[u8], b: &[u8]) -> bool {
    a.len() == b.len() && a.iter().zip(b).fold(0, |d, (a, b)| d | (a ^ b)) == 0
}

struct House {
    host: String,
    token: String,
    requests: Sender<Request>,
    wake: Wake,
    tr: Tr,
    guests: AtomicUsize,
}

pub fn start(wake: Wake, tr: Tr) -> std::io::Result<Server> {
    let socket = TcpListener::bind((std::net::Ipv4Addr::LOCALHOST, 0))?;
    let address = socket.local_addr()?;
    let (requests, inbox) = channel();
    let house = Arc::new(House { host: address.to_string(), token: secret()?, requests, wake, tr, guests: AtomicUsize::new(0) });
    let stop = Arc::new(AtomicBool::new(false));
    let server = Server { url: format!("http://{}/{}/", house.host, house.token), requests: inbox, listeners: vec![], address, stop: stop.clone() };
    crate::thread("page", 128 << 10, move || {
        for stream in socket.incoming() {
            if stop.load(Ordering::SeqCst) {
                return;
            }
            let Ok(stream) = stream else {
                std::thread::sleep(Duration::from_millis(50));
                continue;
            };
            let house = house.clone();
            if house.guests.fetch_add(1, Ordering::SeqCst) >= GUESTS {
                house.guests.fetch_sub(1, Ordering::SeqCst);
                continue;
            }
            let guest = house.clone();
            let run = move || {
                let _ = guest.serve(stream);
                guest.guests.fetch_sub(1, Ordering::SeqCst);
            };
            if crate::thread("guest", 256 << 10, run).is_err() {
                house.guests.fetch_sub(1, Ordering::SeqCst);
            }
        }
    })?;
    Ok(server)
}

const POLICY: &str = "default-src 'none'; script-src 'self'; style-src 'self'; style-src-attr 'unsafe-inline'; img-src 'self' data:; \
    connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'";
/// A picture may be an SVG with a script in it, and somebody may open its address by itself.
const PICTURE_POLICY: &str = "default-src 'none'; style-src 'unsafe-inline'; sandbox";

fn send(s: &mut TcpStream, code: &str, kind: &str, policy: &str, extra: &str, body: &[u8]) -> std::io::Result<()> {
    let head = format!(
        "HTTP/1.1 {code}\r\nContent-Type: {kind}\r\nContent-Length: {}\r\nConnection: close\r\nCache-Control: no-store\r\n\
         X-Content-Type-Options: nosniff\r\nReferrer-Policy: no-referrer\r\nCross-Origin-Resource-Policy: same-origin\r\n\
         Cross-Origin-Opener-Policy: same-origin\r\nContent-Security-Policy: {policy}\r\n{extra}\r\n",
        body.len()
    );
    s.write_all(&[head.as_bytes(), body].concat())
}

fn refuse(s: &mut TcpStream, code: &str, why: &str) -> std::io::Result<()> {
    send(s, code, "text/plain; charset=utf-8", POLICY, "", why.as_bytes())
}

macro_rules! asset {
    ($name:literal) => {
        include_bytes!(concat!(env!("OUT_DIR"), "/", $name))
    };
}

impl House {
    fn ask(&self, ask: Ask) -> Reply {
        let (reply, answer) = sync_channel(1);
        if self.requests.send(Request { ask, reply }).is_err() {
            return Reply::No((self.tr)("The document is closed").into());
        }
        (self.wake)();
        answer.recv_timeout(PATIENCE).unwrap_or(Reply::No((self.tr)("The reader does not answer").into()))
    }

    fn serve(&self, mut s: TcpStream) -> std::io::Result<()> {
        s.set_read_timeout(Some(PATIENCE))?;
        s.set_write_timeout(Some(PATIENCE))?;
        s.set_nodelay(true)?;
        let mut raw = Vec::new();
        let mut part = [0u8; 4096];
        let end = loop {
            if let Some(e) = raw.windows(4).position(|w| w == b"\r\n\r\n") {
                break e;
            }
            let n = s.read(&mut part)?;
            if n == 0 || raw.len() > HEAD {
                return refuse(&mut s, "400 Bad Request", "");
            }
            raw.extend_from_slice(&part[..n]);
        };
        let head = String::from_utf8_lossy(&raw[..end]).into_owned();
        let mut lines = head.split("\r\n");
        let mut first = lines.next().unwrap_or("").split(' ');
        let (method, target) = (first.next().unwrap_or(""), first.next().unwrap_or(""));
        let mut heads: HashMap<String, &str> = HashMap::new();
        let mut twice = false;
        for (k, v) in lines.filter_map(|l| l.split_once(':')) {
            let k = k.to_ascii_lowercase();
            twice |= heads.contains_key(&k) && matches!(k.as_str(), "host" | "origin" | "content-length" | "transfer-encoding");
            heads.insert(k, v.trim());
        }
        let origin = heads.get("origin").copied();
        let own = format!("http://{}", self.host);
        let allowed = !twice
            && heads.get("host") == Some(&self.host.as_str())
            && origin.is_none_or(|o| o == own)
            && matches!(heads.get("sec-fetch-site").copied(), None | Some("same-origin" | "none"))
            && (method != "POST" || origin.is_some() && heads.get("content-type").is_some_and(|t| t.starts_with("application/json")));
        let path = target.strip_prefix('/').and_then(|t| t.split_once('/')).filter(|(t, _)| same(t.as_bytes(), self.token.as_bytes())).map(|(_, p)| p.split('?').next().unwrap_or(""));
        let (true, Some(path)) = (allowed, path) else {
            return refuse(&mut s, "403 Forbidden", "");
        };
        match method {
            "GET" => self.get(&mut s, path),
            "POST" => {
                let size: usize = heads.get("content-length").and_then(|n| n.parse().ok()).unwrap_or(usize::MAX);
                if size > BODY {
                    return refuse(&mut s, "413 Content Too Large", "");
                }
                let mut body = raw[end + 4..].to_vec();
                while body.len() < size {
                    let n = s.read(&mut part)?;
                    if n == 0 {
                        return Ok(());
                    }
                    body.extend_from_slice(&part[..n]);
                }
                body.truncate(size);
                let Ok(body) = serde_json::from_slice(&body) else {
                    return refuse(&mut s, "400 Bad Request", "");
                };
                match self.ask(Ask::Post(path.to_string(), body)) {
                    Reply::Json(v) => send(&mut s, "200 OK", "application/json", POLICY, "", v.to_string().as_bytes()),
                    Reply::No(why) => refuse(&mut s, "400 Bad Request", &why),
                    Reply::File(..) => Ok(()),
                }
            }
            _ => refuse(&mut s, "405 Method Not Allowed", ""),
        }
    }

    fn get(&self, s: &mut TcpStream, path: &str) -> std::io::Result<()> {
        const JS: &str = "text/javascript; charset=utf-8";
        const CSS: &str = "text/css; charset=utf-8";
        let packed: Option<(&str, &[u8])> = match path {
            "" => Some(("text/html; charset=utf-8", asset!("index.html"))),
            "page.js" => Some((JS, asset!("page.js"))),
            "page.css" => Some((CSS, asset!("page.css"))),
            "wireframe.js" => Some((JS, asset!("wireframe.js"))),
            "wireframe.css" => Some((CSS, asset!("wireframe.css"))),
            _ => None,
        };
        if let Some((kind, body)) = packed {
            return send(s, "200 OK", kind, POLICY, "Content-Encoding: deflate\r\n", body);
        }
        if path == "pele.js" {
            return send(s, "200 OK", JS, POLICY, "", draw::script().as_bytes());
        }
        if path == "events" {
            return self.stream(s);
        }
        if let Some(n) = path.strip_prefix("image/").and_then(|n| n.parse().ok())
            && let Reply::File(file, kind) = self.ask(Ask::Image(n))
            && std::fs::metadata(&file).is_ok_and(|m| m.is_file() && m.len() <= PICTURE)
            && let Ok(body) = std::fs::read(&file)
        {
            return send(s, "200 OK", kind, PICTURE_POLICY, "", &body);
        }
        refuse(s, "404 Not Found", "")
    }

    fn stream(&self, s: &mut TcpStream) -> std::io::Result<()> {
        let (messages, inbox) = sync_channel::<String>(256);
        let (reply, _) = sync_channel(1);
        if self.requests.send(Request { ask: Ask::Listen(messages), reply }).is_err() {
            return refuse(s, "404 Not Found", "");
        }
        (self.wake)();
        s.write_all(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nCache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\nConnection: close\r\n\r\nretry: 500\n\n")?;
        loop {
            // JSON has no line breaks of its own.
            match inbox.recv_timeout(Duration::from_secs(15)) {
                Ok(m) => s.write_all(format!("data: {m}\n\n").as_bytes())?,
                Err(RecvTimeoutError::Timeout) => s.write_all(b": still here\n\n")?,
                Err(_) => return Ok(()),
            }
        }
    }
}
