//! Talks to the local server: one request, an answer that arrives in pieces.
use crate::agent::Control;
use serde_json::{Value, json};
#[cfg(any(test, not(feature = "blood")))]
use std::collections::HashSet;
use std::io::{self, BufRead, BufReader, Read};
#[cfg(any(test, not(zarya_host)))]
use std::io::Write;
use std::net::{SocketAddr, TcpStream, ToSocketAddrs};
use std::time::{Duration, Instant};

#[cfg(feature = "blood")]
#[path = "blood_http.rs"]
mod blood_http;
#[cfg(feature = "blood")]
use blood_http::{Body, response};
#[cfg(all(feature = "blood", not(zarya_host)))]
use blood_http::write_head;
#[cfg(zarya_host)]
#[path = "blood_socket.rs"]
mod blood_socket;
#[cfg(zarya_host)]
use blood_socket::Incoming;
#[cfg(not(zarya_host))]
type Incoming = TcpStream;
#[cfg(not(feature = "blood"))]
use self::{RustBody as Body, rust_response as response, rust_write_head as write_head};
#[cfg(feature = "blood")]
#[path = "blood_sse.rs"]
mod blood_sse;
#[cfg(all(test, feature = "blood"))]
#[path = "blood_stream.rs"]
mod blood_stream;

pub enum Piece<'a> {
    Think(&'a str),
    Text(&'a str),
    /// Cumulative accepted output tokens for this request, independent of SSE framing.
    Tokens(u64),
    /// Progress only. This never creates an executable tool call.
    Call(Draft),
}

#[derive(Default, Debug)]
pub struct Draft {
    pub name: String,
    pub index: u64,
    pub bytes: u64,
    pub tokens: u64,
    pub draft_tokens: u64,
}

fn tool_name(s: &str) -> String {
    if (1..=64).contains(&s.len()) && s.bytes().all(|c| c.is_ascii_alphanumeric() || b"_.-".contains(&c)) {
        s.to_owned()
    } else {
        "tool".to_owned()
    }
}

#[cfg(any(test, not(feature = "blood")))]
impl Draft {
    fn from_event(value: &Value) -> Option<Self> {
        let index = value.get("index")?.as_u64()?;
        let count = |key: &str| value[key].as_u64().filter(|&n| n <= 1 << 30).unwrap_or(0);
        let (bytes,tokens,draft_tokens) = (count("bytes"),count("tokens"),count("draft_tokens"));
        if index > 4096 || bytes + tokens + draft_tokens == 0 || (tokens > 0 && draft_tokens > tokens) {
            return None;
        }
        Some(Self { name: tool_name(value["name"].as_str()?), index, bytes, tokens, draft_tokens })
    }
}

#[derive(Default)]
pub struct Call {
    pub id: String,
    pub name: String,
    pub args: String,
}

/// The whole answer, or as much of it as came before the trouble.
#[derive(Default)]
pub struct Reply {
    pub think: String,
    pub text: String,
    pub calls: Vec<Call>,
    /// What there is of a call that the server gives only when it is complete.
    pub draft: String,
    pub finish: String,
    pub context: u64,
    pub written: u64,
    pub trouble: Option<Trouble>,
    /// The last words of an answer that went round in circles.
    pub looped: String,
}

/// How an answer ends that was nothing but thinking for too long.
#[cfg(any(test, not(feature = "blood")))]
pub const THOUGHTS: &str = "thoughts";
/// How one ends that only repeats itself.
pub const LOOP: &str = "loop";

// The idle clock observes changes, including a missing count becoming zero.
// Keep optionality explicit in both implementations and across the C ABI.
#[cfg(any(test, not(feature = "blood")))]
#[repr(C)]
#[derive(Clone, Copy, Debug, Default, PartialEq)]
struct Observation {
    size: u64,
    calls: u64,
    prompt: u64,
    completion: u64,
    tokens: u64,
    bytes: u64,
    draft_tokens: u64,
    has_prompt: bool,
    has_completion: bool,
    has_tokens: bool,
    has_bytes: bool,
    has_draft_tokens: bool,
    finished: bool,
}

#[cfg(any(test, not(feature = "blood")))]
impl Observation {
    fn new(reply: &Reply, args: usize, metrics: &Metrics, status: &Value) -> Self {
        let tokens = status["tokens"].as_u64();
        let bytes = status["bytes"].as_u64();
        let draft_tokens = status["draft_tokens"].as_u64();
        Self {
            size: (reply.think.len() + reply.text.len() + args + reply.draft.len()) as u64,
            calls: reply.calls.len() as u64,
            prompt: metrics.prompt.unwrap_or_default(),
            completion: metrics.completion.unwrap_or_default(),
            tokens: tokens.unwrap_or_default(),
            bytes: bytes.unwrap_or_default(),
            draft_tokens: draft_tokens.unwrap_or_default(),
            has_prompt: metrics.prompt.is_some(),
            has_completion: metrics.completion.is_some(),
            has_tokens: tokens.is_some(),
            has_bytes: bytes.is_some(),
            has_draft_tokens: draft_tokens.is_some(),
            finished: !reply.finish.is_empty(),
        }
    }
}

#[cfg(any(test, not(feature = "blood")))]
#[repr(C)]
#[derive(Debug, Default, PartialEq)]
struct Stream {
    previous: Observation,
    tokens: u64,
    look: u64,
    context: u64,
    seen: bool,
    accepted: bool,
    refresh: bool,
    inspect: bool,
    over_budget: bool,
}

#[cfg(any(test, not(feature = "blood")))]
trait Processor {
    fn advance(s: &mut Stream, now: &Observation, tokens: u64, thinking: u64, budget: u64);
    /// The byte offset before a repeated suffix, without UTF-8 alignment.
    fn repetition(text: &[u8], backtrack: bool) -> Option<usize>;
}

#[cfg(any(test, not(feature = "blood")))]
struct RustStream;

/// So much of the end is looked at, each time after so many new bytes.
#[cfg(any(test, not(feature = "blood")))]
const WINDOW: usize = 16000;
#[cfg(any(test, not(feature = "blood")))]
const STEP: u64 = 2000;

/// The pieces of 16 bytes that are in there. In 372 long thoughts, texts and calls the four that went round in circles had
/// less than 9 different ones in 100 bytes, and everything else had more than 33, generated assembly too.
#[cfg(any(test, not(feature = "blood")))]
impl Processor for RustStream {
    fn advance(s: &mut Stream, now: &Observation, tokens: u64, thinking: u64, budget: u64) {
        if !s.seen { s.look = WINDOW as u64; }
        s.accepted = tokens > s.tokens && tokens <= 1 << 30;
        if s.accepted { s.tokens = tokens; }
        s.refresh = s.accepted || !s.seen || s.previous != *now;
        s.previous = *now;
        s.seen = true;
        s.context = if now.has_completion && now.has_prompt && now.prompt > 0 {
            now.prompt.saturating_add(now.completion)
        } else { 0 };
        s.inspect = now.size >= s.look && !now.finished;
        if s.inspect { s.look = now.size + STEP; }
        s.over_budget = budget > 0 && thinking.saturating_mul(10) > budget.saturating_mul(34)
            && now.calls == 0 && !now.finished;
    }

    fn repetition(text: &[u8], backtrack: bool) -> Option<usize> {
        let mut start = text.len().checked_sub(WINDOW)?;
        let known: HashSet<_> = text[start..].windows(16).collect();
        if known.len() * 100 >= WINDOW * 15 { return None; }
        while backtrack && start >= 500 && text[start - 500..start].windows(16).filter(|gram| known.contains(gram)).count() > 240 {
            start -= 500;
        }
        Some(start)
    }
}

/// The start of the letter at this byte.
#[cfg(any(test, not(feature = "blood")))]
fn letter(text: &str, mut at: usize) -> usize {
    while !text.is_char_boundary(at) {
        at -= 1;
    }
    at
}

pub enum Trouble {
    /// The server could not read what the model has written, mostly a tool call.
    Unread(String),
    /// Nobody answers, or the connection has broken off.
    Link(String),
    /// The server does not want this request.
    Refused(String),
}
impl From<io::Error> for Trouble {
    fn from(why: io::Error) -> Trouble {
        if matches!(why.kind(), io::ErrorKind::TimedOut | io::ErrorKind::WouldBlock) {
            Trouble::Link("Inference connection timed out. Check the local server or increase ZARYA_STREAM_TIMEOUT (seconds).".into())
        } else {
            Trouble::Link(why.to_string())
        }
    }
}

/// One HTTP attempt, including requests that never reached the final usage chunk.
/// Keep server decode time separate from the time seen by the harness.
#[derive(Default)]
pub struct Metrics {
    id: Option<String>,
    first_delta_s: Option<f64>,
    wall_s: f64,
    prompt: Option<u64>,
    completion: Option<u64>,
    cached: Option<u64>,
    timings: Value,
}

impl Metrics {
    #[cfg(any(test, not(feature = "blood")))]
    fn update(&mut self, event: &Value) {
        if self.id.is_none() {
            self.id = event["id"].as_str().filter(|s| !s.is_empty()).map(String::from);
        }
        let usage = &event["usage"];
        self.prompt = usage["prompt_tokens"].as_u64().or(self.prompt);
        self.completion = usage["completion_tokens"].as_u64().or(self.completion);
        self.cached = usage["prompt_tokens_details"]["cached_tokens"].as_u64().or(self.cached);
        self.merge_timings(&event["timings"]);
    }

    fn merge_timings(&mut self, timings: &Value) {
        // Do not pass a server's arbitrary strings, prompts or token arrays to the event log.
        if let Some(timings) = timings.as_object() {
            for (key, value) in timings {
                if value.is_number() || value.is_boolean() || (key == "mode" && value.is_string()) {
                    self.timings[key] = value.clone();
                }
            }
        }
    }

    pub fn event(self, kind: &str, reply: &Reply, cancelled: bool) -> Value {
        let error = match &reply.trouble {
            _ if cancelled => Some("cancelled"),
            Some(Trouble::Link(_)) => Some("link"),
            Some(Trouble::Unread(_)) => Some("unread"),
            Some(Trouble::Refused(_)) => Some("refused"),
            None => None,
        };
        let cached = self.cached.or_else(|| self.timings["cached_tokens"].as_u64()).or_else(|| self.timings["cache_n"].as_u64());
        let new_input = self.prompt.zip(cached).and_then(|(prompt, reused)| prompt.checked_sub(reused));
        json!({
            "type": "inference", "kind": kind, "id": self.id, "wall_s": self.wall_s, "first_delta_s": self.first_delta_s,
            "finish": (!reply.finish.is_empty()).then_some(&reply.finish), "error": error,
            "prompt_tokens": self.prompt, "completion_tokens": self.completion, "cached_tokens": cached,
            "new_input": new_input, "timings": self.timings,
        })
    }
}

/// `address` is like `localhost:8080/v1`. After `thoughts` tokens of nothing but thinking the answer ends there, zero lets it go on.
pub fn ask(address: &str, body: &str, thoughts: u64, control: &Control, piece: &mut dyn FnMut(Piece)) -> (Reply, Metrics) {
    let start = Instant::now();
    let mut reply = Reply::default();
    let mut metrics = Metrics::default();
    let mut first = None;
    let end = talk(address, body, thoughts, control, &mut |part| {
        if !matches!(part, Piece::Tokens(_)) {
            first.get_or_insert_with(|| start.elapsed().as_secs_f64());
        }
        piece(part);
    }, &mut reply, &mut metrics);
    control.keep(None);
    metrics.first_delta_s = first;
    metrics.wall_s = start.elapsed().as_secs_f64();
    reply.trouble = end.err();
    (reply, metrics)
}

/// Windows knocks at a closed port for two seconds, and the first address of `localhost` is mostly a closed one.
fn connect(host: &str) -> io::Result<TcpStream> {
    #[cfg(zarya_host)]
    if let Some(result) = blood_socket::loopback(host) { return result; }
    let mut places: Vec<SocketAddr> = host.to_socket_addrs()?.collect();
    places.sort_by_key(SocketAddr::is_ipv6);
    let mut trouble = io::ErrorKind::NotFound.into();
    for place in places {
        let time = if place.ip().is_loopback() { 100 } else { 10_000 };
        match TcpStream::connect_timeout(&place, Duration::from_millis(time)) {
            Ok(stream) => return stream.set_nodelay(true).map(|_| stream),
            Err(why) => trouble = why,
        }
    }
    Err(trouble)
}

/// One small question. Nothing means that nobody is there.
pub fn call(host: &str, route: &str, body: Option<&str>, time: Duration) -> Option<Value> {
    let stream = connect(host).ok()?;
    stream.set_read_timeout(Some(time)).ok()?;
    let (status, mut reader) = send(stream, host, route, body).ok()?;
    let mut text = String::new();
    let _ = reader.read_to_string(&mut text);
    let said = serde_json::from_str(&text).unwrap_or(Value::Null);
    // Some servers answer like this while they load.
    Some(if status == 503 && body.is_none() { serde_json::json!({ "loaded": false }) } else { said })
}

type Answer = BufReader<Body<BufReader<Incoming>>>;

/// Allow a cold prefill. Bound silence, not the total duration of a long answer.
fn idle_limit() -> Duration {
    let seconds = std::env::var("ZARYA_STREAM_TIMEOUT").ok().and_then(|s| s.parse().ok())
        .filter(|n| (1..=86400).contains(n)).unwrap_or(600);
    Duration::from_secs(seconds)
}

fn request(stream: TcpStream, host: &str, path: &str, body: &str, idle: Duration) -> io::Result<(u32, Answer)> {
    stream.set_write_timeout(Some(idle))?;
    stream.set_read_timeout(Some(idle))?;
    send(stream, host, &format!("{path}/chat/completions"), Some(body))
}

fn talk(address: &str, body: &str, thoughts: u64, control: &Control, piece: &mut dyn FnMut(Piece), reply: &mut Reply, metrics: &mut Metrics) -> Result<(), Trouble> {
    let (host, path) = address.split_once('/').unwrap_or((address, "v1"));
    let stream = connect(host).map_err(|_| io::Error::other(tr!("the server of the model does not answer: {}", host)))?;
    control.keep(Some(stream.try_clone()?));
    let idle = idle_limit();
    let (status, reader) = request(stream, host, path, body, idle)?;
    if status != 200 {
        let mut text = String::new();
        reader.take(2000).read_to_string(&mut text)?;
        let why = tr!("the server has answered {}: {}", status, text.trim());
        return Err(if text.contains("function call") || text.contains("tool parameter") {
            Trouble::Unread(why)
        } else if status == 0 || status >= 500 {
            Trouble::Link(why)
        } else {
            Trouble::Refused(why)
        });
    }
    read_stream(reader, thoughts, piece, reply, metrics, idle)
}

fn read_stream(reader: impl BufRead, thoughts: u64, piece: &mut dyn FnMut(Piece), reply: &mut Reply, metrics: &mut Metrics, idle: Duration) -> Result<(), Trouble> {
    #[cfg(feature = "blood")]
    return blood_sse::read(reader, thoughts, piece, reply, metrics, idle);
    #[cfg(not(feature = "blood"))]
    read_events::<RustStream>(reader, thoughts, piece, reply, metrics, idle)
}

#[cfg(any(test, not(feature = "blood")))]
fn read_events<P: Processor>(mut reader: impl BufRead, thoughts: u64, piece: &mut dyn FnMut(Piece), reply: &mut Reply, metrics: &mut Metrics, idle: Duration) -> Result<(), Trouble> {
    let mut line = String::new();
    let mut stream = Stream::default();
    let mut progress = Instant::now();
    let mut args = reply.calls.iter().map(|call| call.args.len()).sum::<usize>();
    loop {
        line.clear();
        if reader.read_line(&mut line)? == 0 {
            // Some servers close after the finish reason. Never commit tools on that shortcut.
            if !reply.finish.is_empty() && reply.calls.is_empty() && reply.draft.is_empty() {
                return complete(reply);
            }
            return Err(Trouble::Link(tr!("the answer broke off")));
        }
        // Heartbeats and empty SSE comments must not keep a stalled request alive.
        if progress.elapsed() > idle {
            return Err(io::Error::from(io::ErrorKind::TimedOut).into());
        }
        let Some(data) = line.trim().strip_prefix("data:") else { continue };
        if data.trim() == "[DONE]" {
            return complete(reply);
        }
        let event = serde_json::from_str::<Value>(data).map_err(|_| Trouble::Link(tr!("the answer broke off")))?;
        if !event.is_object() {
            return Err(Trouble::Unread("Invalid SSE event".into()));
        }
        metrics.update(&event);
        if event["error"].is_null() && (!event["choices"][0]["error"].is_null()
            || !event["choices"][0]["delta"]["error"].is_null()) {
            return Err(Trouble::Unread("Error in streamed choice".into()));
        }
        if !event["error"].is_null() {
            let why = event["error"]["message"].as_str().map_or(event["error"].to_string(), String::from);
            return Err(if event["error"]["code"].as_u64().is_some_and(|code| code >= 500) { Trouble::Link(why) } else { Trouble::Unread(why) });
        }
        args += take(&event, reply, piece)?;
        let delta = &event["choices"][0]["delta"];
        let now = Observation::new(reply, args, metrics, &delta["tool_progress"]);
        let tokens = delta["zarya_tokens"].as_u64().unwrap_or_default();
        P::advance(&mut stream, &now, tokens, reply.think.len() as u64, thoughts);
        if stream.accepted { piece(Piece::Tokens(stream.tokens)); }
        if stream.refresh { progress = Instant::now(); }
        // Usage can arrive across several chunks. A completion count alone
        // must not replace the estimate of the whole prompt in Talk.
        if let Some(written) = metrics.completion {
            reply.written = written;
            reply.context = stream.context;
        }
        if stream.inspect {
            let (source, thinking) = if !reply.draft.is_empty() {
                (&reply.draft, false)
            } else if let Some(call) = reply.calls.last() {
                (&call.args, false)
            } else if !reply.text.trim().is_empty() {
                (&reply.text, false)
            } else {
                (&reply.think, true)
            };
            if let Some(start) = P::repetition(source.as_bytes(), thinking) {
                reply.looped = source[letter(source, source.len() - 200)..].into();
                if thinking {
                    reply.think.truncate(letter(&reply.think, start));
                }
                reply.finish = LOOP.into();
                return Ok(());
            }
        }
        // Even when total output counts are available, they include control and tool tokens.
        if stream.over_budget && reply.draft.is_empty() && reply.text.trim().is_empty() {
            reply.finish = THOUGHTS.into();
            return Ok(());
        }
    }
}

/// Returns the status and what follows the head.
fn send(stream: TcpStream, host: &str, route: &str, body: Option<&str>) -> io::Result<(u32, Answer)> {
    #[cfg(zarya_host)]
    let stream = Incoming::send(stream, host, route, body)?;
    #[cfg(not(zarya_host))]
    let stream = {
        let mut stream = stream;
        write_head(&mut stream, host, route, body)?;
        stream.write_all(body.unwrap_or_default().as_bytes())?;
        stream
    };
    let (status, body) = response(BufReader::new(stream))?;
    Ok((status, BufReader::new(body)))
}

#[cfg(any(test, not(feature = "blood")))]
fn rust_write_head(stream: &mut impl Write, host: &str, route: &str, body: Option<&str>) -> io::Result<()> {
    let method = if body.is_some() { "POST" } else { "GET" };
    let body = body.unwrap_or_default();
    let progress = if method == "POST" && route.ends_with("/chat/completions") { "X-Zarya-Progress: 1\r\n" } else { "" };
    write!(stream, "{method} /{route} HTTP/1.1\r\nHost: {host}\r\nContent-Type: application/json\r\nAccept: text/event-stream, application/json\r\n{progress}Connection: close\r\nContent-Length: {}\r\n\r\n", body.len())
}

#[cfg(any(test, not(feature = "blood")))]
fn rust_response<R: BufRead>(mut reader: R) -> io::Result<(u32, RustBody<R>)> {
    let mut line = String::new();
    reader.read_line(&mut line)?;
    let status: u32 = line.split(' ').nth(1).and_then(|s| s.parse().ok()).unwrap_or(0);
    let (mut chunked, mut left) = (false, usize::MAX);
    loop {
        line.clear();
        if reader.read_line(&mut line)? == 0 || line.trim().is_empty() {
            break;
        }
        let line = line.to_ascii_lowercase();
        chunked |= line.starts_with("transfer-encoding: chunked");
        if let Some(size) = line.strip_prefix("content-length:").and_then(|size| size.trim().parse().ok()) {
            left = size;
        }
    }
    Ok((status, RustBody { inner: reader, chunked, left: if chunked { 0 } else { left }, first: true }))
}

/// Validate every member before the first side effect. These are the shape
/// checks used by Zarya's tools. Business rules still belong to each tool.
pub fn validate_batch(calls: &[Call], advertised: &str) -> Result<(), Trouble> {
    if calls.is_empty() {
        return Ok(());
    }
    let tools = serde_json::from_str::<Vec<Value>>(advertised)
        .map_err(|_| Trouble::Unread("Invalid tool list".into()))?;
    for call in calls {
        let tool = tools.iter().find(|t| t["function"]["name"].as_str() == Some(call.name.as_str()))
            .ok_or_else(|| Trouble::Unread(format!("Tool {} not found", call.name)))?;
        let mut args = if call.args.trim().is_empty() { json!({}) } else {
            serde_json::from_str(&call.args).map_err(|_| Trouble::Unread(format!("{}: invalid argument JSON", call.name)))?
        };
        // Normalize only the validation copy of the built-in tools' documented
        // compatibility forms. Do not coerce arbitrary extension arguments.
        let params = &tool["function"]["parameters"];
        if matches!(call.name.as_str(),"read"|"bash"|"job"|"grep"|"find"|"ls")
            && let Some(fields) = args.as_object_mut() {
            for (name, v) in fields {
                if let Some(s) = v.as_str() {
                    match params["properties"][name]["type"].as_str() {
                        Some("number") => {
                            if let Some(n) = s.trim().parse::<f64>().ok().and_then(serde_json::Number::from_f64) {
                                *v = Value::Number(n);
                            }
                        }
                        Some("boolean") if matches!(s, "true" | "false") => *v = Value::Bool(s == "true"),
                        _ => {}
                    }
                }
            }
        }
        if call.name == "edit" && args.is_object() {
            if let Some(s) = args["edits"].as_str() {
                args["edits"] = serde_json::from_str(s).map_err(|_| Trouble::Unread("edit.edits: expected an array of replacements".into()))?;
            }
            if args["edits"].is_object() {
                args["edits"] = json!([args["edits"]]);
            }
            if args.get("oldText").is_some() || args.get("newText").is_some() {
                let one = json!({"oldText":args["oldText"],"newText":args["newText"]});
                if args.get("edits").is_none() { args["edits"] = json!([]); }
                if let Some(items) = args["edits"].as_array_mut() { items.push(one); }
            }
            if args["edits"].as_array().is_some_and(Vec::is_empty) {
                return Err(Trouble::Unread("edit.edits: expected at least one replacement".into()));
            }
        }
        if !args.is_object() {
            return Err(Trouble::Unread(format!("{}: expected an object", call.name)));
        }
        shape(&args, params, &call.name).map_err(Trouble::Unread)?;
        if call.name == "fetch" && params["properties"].get("url").is_some() {
            crate::network::validate(&args).map_err(Trouble::Unread)?;
        }
        if call.name == "bash" {
            let fields = &params["properties"];
            if fields.get("argv").is_some() {
                crate::direct::validate(&args).map_err(Trouble::Unread)?;
            } else if fields.get("command").is_some() && args.get("argv").is_some() {
                return Err(Trouble::Unread("bash.argv: not supported by this version of the tool".into()));
            }
        }
    }
    Ok(())
}

fn expected(schema: &Value) -> String {
    match &schema["type"] {
        Value::String(kind) => kind.clone(),
        Value::Array(kinds) => kinds.iter().filter_map(Value::as_str).collect::<Vec<_>>().join(" or "),
        _ => "value".into(),
    }
}

fn shape(value: &Value, schema: &Value, path: &str) -> Result<(), String> {
    if schema == &Value::Bool(false) {
        return Err(format!("{path}: unexpected field"));
    }
    let matches_type = |kind: &str| match kind {
        "object" => value.is_object(),
        "array" => value.is_array(),
        "string" => value.is_string(),
        "integer" => value.is_i64() || value.is_u64(),
        "number" => value.is_number(),
        "boolean" => value.is_boolean(),
        "null" => value.is_null(),
        _ => true,
    };
    if schema["type"].as_str().is_some_and(|s| !matches_type(s))
        || schema["type"].as_array().is_some_and(|types| !types.iter().filter_map(Value::as_str).any(matches_type))
    {
        return Err(format!("{path}: expected {}", expected(schema)));
    }
    if schema["enum"].as_array().is_some_and(|items| !items.contains(value)) {
        return Err(format!("{path}: expected one of {}", schema["enum"]));
    }
    if let Some(constant) = schema.get("const").filter(|&v| v != value) {
        return Err(format!("{path}: expected {constant}"));
    }
    if let Some(fields) = value.as_object() {
        let required = schema["required"].as_array().into_iter().flatten().filter_map(Value::as_str);
        for name in required.clone() {
            if !fields.contains_key(name) {
                return Err(format!("{path}.{name}: missing required {}", expected(&schema["properties"][name])));
            }
        }
        for (key, field) in fields {
            let declared = schema["properties"].get(key);
            // An optional null is absent in Lua (nil) and native option readers.
            // A required null still has to pass the advertised type check.
            if field.is_null() && declared.is_some() && !required.clone().any(|name| name == key) {
                continue;
            }
            let rule = declared.unwrap_or(&schema["additionalProperties"]);
            shape(field, rule, &format!("{path}.{}", tool_name(key)))?;
        }
    }
    if let Some(items) = value.as_array() {
        let min = schema["minItems"].as_u64().unwrap_or(0);
        if items.len() < min as usize {
            return Err(format!("{path}: expected at least {min} items"));
        }
        for (i, item) in items.iter().enumerate() {
            shape(item, &schema["items"], &format!("{path}[{i}]"))?;
        }
    }
    Ok(())
}

/// A failed batch must not run even its first, otherwise valid, write.
#[cfg(any(test, not(feature = "blood")))]
fn complete(reply: &Reply) -> Result<(), Trouble> {
    if reply.finish.is_empty() {
        return Err(Trouble::Link(tr!("the answer broke off")));
    }
    if reply.finish == "length" {
        // The agent discards all calls and the keeper handles the cut separately.
        return Ok(());
    }
    if !reply.draft.is_empty() || reply.finish == "tool_calls" && reply.calls.is_empty() {
        return Err(Trouble::Unread("Incomplete tool call".into()));
    }
    let mut ids = HashSet::new();
    for call in &reply.calls {
        if !matches!(reply.finish.as_str(), "tool_calls" | "stop") || call.name.trim().is_empty() {
            return Err(Trouble::Unread("Incomplete tool call".into()));
        }
        if call.id.trim().is_empty() || !ids.insert(&call.id) {
            return Err(Trouble::Unread("Missing or duplicate tool call ID".into()));
        }
        // A single bad call already gets a detailed error as its tool result.
        if reply.calls.len() > 1 && !call.args.trim().is_empty() && !serde_json::from_str::<Value>(&call.args).is_ok_and(|v| v.is_object()) {
            return Err(Trouble::Unread("Invalid arguments in a tool call batch".into()));
        }
    }
    Ok(())
}

/// Return just the new argument bytes so progress never rescans older calls.
#[cfg(any(test, not(feature = "blood")))]
fn take(event: &Value, reply: &mut Reply, piece: &mut dyn FnMut(Piece)) -> Result<usize, Trouble> {
    let mut added = 0;
    let choice = &event["choices"][0];
    let delta = &choice["delta"];
    if !reply.finish.is_empty() && (!delta.is_null() && delta.as_object().is_none_or(|o| !o.is_empty()) || !choice["finish_reason"].is_null()) {
        return Err(Trouble::Unread("Unexpected data after the finish reason".into()));
    }
    if let Some(text) = delta["reasoning_content"].as_str().filter(|t| !t.is_empty()) {
        reply.think.push_str(text);
        piece(Piece::Think(text));
    }
    if let Some(text) = delta["content"].as_str().filter(|t| !t.is_empty()) {
        reply.text.push_str(text);
        piece(Piece::Text(text));
    }
    if let Some(progress) = Draft::from_event(&delta["tool_progress"]) {
        piece(Piece::Call(progress));
    }
    if let Some(text) = delta["tool_draft"]["text"].as_str().filter(|s| !s.is_empty()) {
        reply.draft.push_str(text);
        piece(Piece::Call(Draft {
            name: tool_name(delta["tool_draft"]["name"].as_str().unwrap_or("")),
            bytes: reply.draft.len() as u64, ..Draft::default()
        }));
    }
    if !delta["tool_calls"].is_null() && !delta["tool_calls"].is_array() {
        return Err(Trouble::Unread("Invalid tool call batch".into()));
    }
    for part in delta["tool_calls"].as_array().into_iter().flatten() {
        reply.draft.clear();
        let at = match (part.get("index"), part["index"].as_u64()) {
            (None, _) => reply.calls.len(),
            (_, Some(i)) if i <= reply.calls.len() as u64 => i as usize,
            _ => return Err(Trouble::Unread("Invalid tool call index".into())),
        };
        if at == reply.calls.len() {
            reply.calls.push(Call::default());
        }
        let call = &mut reply.calls[at];
        if let Some(id) = part["id"].as_str().filter(|id| !id.is_empty()) {
            if !call.id.is_empty() && call.id != id {
                return Err(Trouble::Unread("Conflicting IDs for the same tool call".into()));
            }
            call.id = id.into();
        }
        call.name.push_str(part["function"]["name"].as_str().unwrap_or(""));
        let args = part["function"]["arguments"].as_str().unwrap_or("");
        call.args.push_str(args);
        added += args.len();
        piece(Piece::Call(Draft {
            name: tool_name(&call.name), index: at as u64, bytes: call.args.len() as u64, ..Draft::default()
        }));
    }
    if let Some(finish) = choice["finish_reason"].as_str() {
        reply.finish = finish.into();
    }
    Ok(added)
}

/// The body of an HTTP/1.1 answer without the sizes of its chunks.
#[cfg(any(test, not(feature = "blood")))]
struct RustBody<R> {
    inner: R,
    chunked: bool,
    left: usize,
    first: bool,
}
#[cfg(any(test, not(feature = "blood")))]
impl<R: BufRead> Read for RustBody<R> {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        if self.chunked && self.left == 0 {
            let mut line = String::new();
            if !self.first {
                self.inner.read_line(&mut line)?;
                line.clear();
            }
            self.first = false;
            self.inner.read_line(&mut line)?;
            self.left = usize::from_str_radix(line.trim().split(';').next().unwrap_or(""), 16).unwrap_or(0);
            if self.left == 0 {
                return Ok(0);
            }
        }
        let room = buf.len().min(self.left);
        let n = self.inner.read(&mut buf[..room])?;
        self.left -= n;
        Ok(n)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn read(events: &[Value], end: &str) -> (Reply, Value) {
        let mut wire = String::new();
        for event in events {
            wire.push_str(&format!("data: {event}\n\n"));
        }
        wire.push_str(end);
        let (mut reply, mut metrics) = (Reply::default(), Metrics::default());
        reply.trouble = read_stream(wire.as_bytes(), 0, &mut |_| {}, &mut reply, &mut metrics, Duration::from_secs(60)).err();
        let event = metrics.event("turn", &reply, false);
        (reply, event)
    }
    const DONE: &str = "data: [DONE]\n\n";
    fn call(index: usize, id: &str, args: &str) -> Value {
        json!({"choices":[{"delta":{"tool_calls":[{"id":id, "index":index, "function":{"name":"read","arguments":args}}]}}]})
    }
    fn finish() -> Value {
        json!({"choices":[{"delta":{},"finish_reason":"tool_calls"}]})
    }

    #[test]
    fn streaming_token_counters_are_metadata_only_and_monotone() {
        let mut wire = String::new();
        for value in [json!(3), json!(3), json!(-1), json!(u64::MAX), json!("9"), json!(2), json!(19)] {
            let event = json!({"choices":[{"delta":{"zarya_tokens":value}}]});
            wire.push_str(&format!("data: {event}\n\n"));
        }
        let end = json!({"choices":[{"delta":{"content":"hello","zarya_tokens":36},"finish_reason":"stop"}]});
        wire.push_str(&format!("data: {end}\n\n{DONE}"));
        let (mut reply, mut metrics) = (Reply::default(), Metrics::default());
        let mut counts = vec![];
        let mut on_piece = |piece: Piece<'_>| if let Piece::Tokens(n) = piece { counts.push(n); };
        assert!(read_stream(wire.as_bytes(), 0, &mut on_piece, &mut reply, &mut metrics, Duration::from_secs(60)).is_ok());
        assert_eq!(counts, [3, 19, 36]);
        assert_eq!(reply.text, "hello");
        assert!(reply.think.is_empty() && reply.calls.is_empty());
        assert_eq!((reply.context, reply.written), (0, 0));
    }

    #[test]
    fn progress_does_not_execute_or_append_arguments() {
        let progress = json!({"choices":[{"delta":{"tool_progress":{
            "name":"write","index":0,"tokens":189,"draft_tokens":95,"bytes":983,
            "arguments":"never forward this"
        }}}]});
        let mut reply = Reply::default();
        let mut values = vec![];
        let on_piece = &mut |piece: Piece<'_>| if let Piece::Call(d) = piece {
            values.push((d.name,d.index,d.bytes,d.tokens,d.draft_tokens));
        };
        assert!(take(&progress,&mut reply,on_piece).is_ok());
        assert_eq!(values, [("write".into(),0,983,189,95)]);
        assert!(reply.calls.is_empty() && reply.draft.is_empty() && reply.written == 0);
        let (partial,_) = read(&[progress.clone(),finish()],DONE);
        assert!(partial.trouble.is_some() && partial.calls.is_empty());
        let (complete,_) = read(&[progress,call(0,"one","{}"),finish()],DONE);
        assert!(complete.trouble.is_none());
        assert_eq!(complete.calls.len(),1);
        assert_eq!(complete.calls[0].args,"{}");
    }

    #[test]
    fn tool_status_only_accepts_bounded_counters_and_plain_names() {
        let invalid = json!({"index":0,"name":"write","tokens":1,"draft_tokens":5});
        assert!(Draft::from_event(&invalid).is_none());
        let huge = json!({"index":0,"name":"write","tokens":u64::MAX});
        assert!(Draft::from_event(&huge).is_none());
        let item = json!({"index":0,"name":"write\nother","bytes":5});
        assert_eq!(Draft::from_event(&item).unwrap().name,"tool");
    }

    #[test]
    fn context_requires_both_usage_counts() {
        let answer = json!({"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]});
        let completion = json!({"choices":[],"usage":{"completion_tokens":9}});
        let prompt = json!({"choices":[],"usage":{"prompt_tokens":6200}});
        for usage in [completion.clone(), json!({"choices":[],"usage":{"prompt_tokens":0,"completion_tokens":9}})] {
            let (reply, _) = read(&[answer.clone(), usage], DONE);
            assert!(reply.trouble.is_none());
            assert_eq!((reply.written, reply.context), (9, 0));
        }
        let (reply, _) = read(&[answer.clone(), prompt.clone()], DONE);
        assert_eq!((reply.written, reply.context), (0, 0));
        let (reply, _) = read(&[answer, prompt, completion], DONE);
        assert!(reply.trouble.is_none());
        assert_eq!((reply.written, reply.context), (9, 6209));
    }

    #[test]
    fn telemetry_is_numeric_and_missing_counts_stay_missing() {
        let text = json!({"id":"r1","choices":[{"delta":{"content":"private"},"finish_reason":"stop"}]});
        let stats = json!({"choices":[],"usage":{"prompt_tokens":70,"completion_tokens":9,"prompt_tokens_details":{"cached_tokens":52}},
            "timings":{"mode":"graph","seconds":0.5,"rounds":2,"draft_skipped":false,"ids":[123],"message":"private"}});
        let (_, event) = read(&[text.clone(), stats], DONE);
        assert_eq!(event["id"], "r1");
        assert_eq!(event["new_input"], 18);
        assert_eq!(event["completion_tokens"], 9);
        assert_eq!(event["timings"], json!({"mode":"graph","seconds":0.5,"rounds":2,"draft_skipped":false}));
        assert!(!event.to_string().contains("private"));
        let (_, event) = read(&[text], DONE);
        for key in ["cached_tokens", "new_input", "prompt_tokens", "completion_tokens", "timings"] {
            assert!(event[key].is_null());
        }
    }

    #[test]
    fn two_reads_in_order_even_if_the_second_finishes_first() {
        let a = call(0, "a", "{\"key\":");
        let b = call(1, "b", "{\"key\":\"B\"}");
        let tail = json!({"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"arguments":"\"A\"}"}}]}}]});
        let (reply, _) = read(&[a, b, tail, finish()], DONE);
        assert!(reply.trouble.is_none());
        assert_eq!(reply.calls.len(), 2);
        assert_eq!(reply.calls[0].args, "{\"key\":\"A\"}");
        assert_eq!(reply.calls[1].id, "b");
    }

    #[test]
    fn interrupted_or_ambiguous_batches_are_rejected() {
        let a = || call(0, "a", "{}");
        for other in [call(1, "a", "{}"), call(1, "", "{}"), call(2, "b", "{}"), call(0, "b", ""), call(1, "b", "{")] {
            assert_eq!(read(&[a(), other, finish()], DONE).1["error"], "unread");
        }
        assert_eq!(read(&[a()], DONE).1["error"], "link");
        assert_eq!(read(&[a(), finish()], "").1["error"], "link");
        assert_eq!(read(&[a(), finish()], "data: {\n\ndata: [DONE]\n\n").1["error"], "link");
        assert_eq!(read(&[a(), json!({"error":{"message":"failed","code":400}})], DONE).1["error"], "unread");
        assert_eq!(read(&[finish()], DONE).1["error"], "unread");
    }

    #[test]
    fn silence_before_headers_and_inside_a_partial_tool_call_is_bounded() {
        use std::net::TcpListener;
        let idle = Duration::from_millis(100);
        for headers in [false, true] {
            let listener = TcpListener::bind("127.0.0.1:0").unwrap();
            let address = listener.local_addr().unwrap();
            let client = TcpStream::connect(address).unwrap();
            let (mut peer, _) = listener.accept().unwrap();
            if headers {
                write!(peer, "HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n\r\ndata: {}\n\n", call(0, "partial", "{")).unwrap();
            }
            let mut reply = Reply::default();
            let result = match request(client, &address.to_string(), "v1", "{}", idle) {
                Ok((200, reader)) => read_stream(reader, 0, &mut |_| {}, &mut reply, &mut Metrics::default(), idle),
                Ok(_) => panic!("unexpected HTTP status"),
                Err(e) => Err(e.into()),
            };
            assert!(matches!(result, Err(Trouble::Link(s)) if s.contains("timed out")));
            assert!(reply.finish.is_empty());
            assert_eq!(reply.calls.len(), usize::from(headers));
        }
    }

    #[test]
    fn arguments_report_nested_paths_and_accept_only_optional_nulls() {
        let catalog = include_str!("../test/tools.json");
        let check = |name: &str, args: Value| validate_batch(&[Call {
            id: "a".into(), name: name.into(), args: args.to_string()
        }], catalog);
        assert!(check("read", json!({"path":"a","limit":null})).is_ok());
        for (name, args, expected) in [
            ("read", json!({"path":null}), "read.path: expected string"),
            ("read", json!({"path":"a","limit":false}), "read.limit: expected number"),
            ("write", json!({"path":"a"}), "write.content: missing required string"),
            ("edit", json!({"path":"a","edits":[{"oldText":"a","newText":true}]}), "edit.edits[0].newText: expected string"),
            ("job", json!({"action":"restart"}), "job.action: expected one of"),
        ] {
            let Err(Trouble::Unread(why)) = check(name, args) else { panic!("accepted bad args for {name}") };
            assert!(why.contains(expected), "{why}");
        }
    }

    #[test]
    fn reject_a_bad_member_before_dispatch() {
        let catalog = include_str!("../test/tools.json");
        let first = || Call { id:"a".into(), name:"write".into(), args:r#"{"path":"out","content":"test"}"#.into() };
        let second = |name:&str, args:&str| Call { id:"b".into(), name:name.into(), args:args.into() };
        assert!(validate_batch(&[first(), second("read",r#"{"path":"b"}"#)],catalog).is_ok());
        assert!(validate_batch(&[first(), second("job",r#"{"id":"1","action":"wait"}"#)],catalog).is_ok());
        for args in [r#"{"path":"f","oldText":"a","newText":"b"}"#,
                     r#"{"path":"f","edits":{"oldText":"a","newText":"b"}}"#,
                     r#"{"path":"f","edits":"[{\"oldText\":\"a\",\"newText\":\"b\"}]"}"#] {
            assert!(validate_batch(&[first(),second("edit",args)],catalog).is_ok());
        }
        for bad in [second("job",r#"{"id":"abc","action":"wait"}"#), second("unknown","{}"), second("read","{}"), second("read",r#"{"path":1}"#),
                    second("edit",r#"{"path":"x","edits":[{"oldText":"x","newText":false}]}"#)] {
            assert!(validate_batch(&[first(), bad],catalog).is_err());
        }
    }

    #[test]
    fn nested_stream_errors_do_not_commit_calls() {
        let a = call(0,"a","{}");
        for event in [json!({"choices":[{"error":{"message":"failure"}}]}),
                      json!({"choices":[{"delta":{"error":{"message":"failure"}}}]})] {
            assert_eq!(read(&[a.clone(),event,finish()],DONE).1["error"],"unread");
        }
        let text = json!({"choices":[{"delta":{"content":"<tool_call>write</tool_call>"},"finish_reason":"stop"}]});
        let (reply,_) = read(&[text], DONE);
        assert!(reply.trouble.is_none() && reply.calls.is_empty());
    }

    #[test]
    #[ignore = "requires local Quick logs, never executes recorded commands"]
    fn validate_saved_calls() {
        use std::fs;
        let root = std::path::PathBuf::from(std::env::var_os("ZARYA_TEST_QUICK_LOGS").unwrap());
        let (mut batches, mut total, mut rejected) = (0,0,0);
        for task in fs::read_dir(root).unwrap().flatten() {
            let log = task.path().join("try01/talk.jsonl");
            if !log.is_file() { continue; }
            let mut tools = String::new();
            for line in fs::read_to_string(log).unwrap().lines() {
                let row: Value = serde_json::from_str(line).unwrap();
                if row["tools"].is_array() { tools = row["tools"].to_string(); }
                for message in row["new"].as_array().into_iter().flatten() {
                    let Some(calls) = message["tool_calls"].as_array() else { continue };
                    if calls.is_empty() { continue; }
                    let calls: Vec<_> = calls.iter().map(|v| Call {
                        name:v["function"]["name"].as_str().unwrap().into(),
                        id:v["id"].as_str().unwrap().into(),
                        args:v["function"]["arguments"].as_str().unwrap().into(),
                    }).collect();
                    batches += 1;
                    total += calls.len();
                    if validate_batch(&calls,&tools).is_err() { rejected += 1; }
                }
            }
        }
        println!("batches {batches}, calls {total}, rejected {rejected}");
        assert!(total > 0);
        assert_eq!(rejected,0);
    }
}
