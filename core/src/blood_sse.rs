// SPDX-License-Identifier: Apache-2.0
//! A synchronous request. Blood owns the parser and all pending deltas.
//! Pointers borrowed across this boundary never survive a callback.
use super::{Call, Draft, Metrics, Piece, Reply, Trouble, tool_name};
use serde_json::Value;
use std::io::{self, BufRead};
use std::panic::{AssertUnwindSafe, catch_unwind, resume_unwind};
use std::time::{Duration, Instant};

// SseStatus values returned to Blood by send(). Invalid JSON must preserve
// partial results. Only interruption stops callbacks immediately.
const OK: u8 = 0;
const BROKEN: u8 = 1;
const LINK: u8 = 2;
const UNREAD: u8 = 3;
const IO_ERROR: u8 = 4;
const INTERRUPTED: u8 = 5;

#[repr(C)]
struct Packet {
    index: u64,
    bytes: u64,
    tokens: u64,
    draft_tokens: u64,
    kind: u8,
    has_prompt: bool,
    has_completion: bool,
    has_cached: bool,
}
const _: () = assert!(size_of::<Packet>() == 40 && align_of::<Packet>() == 8);

type Line = unsafe extern "C" fn(u64, bool, *mut u8, usize) -> i64;
type SendPacket = unsafe extern "C" fn(
    u64, &Packet, *const u8, usize, *const u8, usize, *const u8, usize,
) -> u8;

unsafe extern "C" {
    fn zarya_sse(context: u64, budget: u64, line: Line, send: SendPacket) -> u8;
}

struct Host<'a> {
    reader: &'a mut dyn BufRead,
    piece: &'a mut dyn FnMut(Piece),
    reply: &'a mut Reply,
    metrics: &'a mut Metrics,
    line: String,
    pending: bool,
    progress: Instant,
    idle: Duration,
    error: Option<io::Error>,
    why: String,
    panic: Option<Box<dyn std::any::Any + Send>>,
}

impl Host<'_> {
    fn guarded<T>(&mut self, failed: T, f: impl FnOnce(&mut Self) -> T) -> T {
        match catch_unwind(AssertUnwindSafe(|| f(self))) {
            Ok(result) => result,
            Err(payload) => {
                self.panic = Some(payload);
                failed
            }
        }
    }

    fn next_line(&mut self, refresh: bool, out: &mut [u8]) -> io::Result<i64> {
        if !self.pending {
            if refresh { self.progress = Instant::now(); }
            self.line.clear();
            if self.reader.read_line(&mut self.line)? == 0 { return Ok(0); }
            if self.progress.elapsed() > self.idle { return Err(io::ErrorKind::TimedOut.into()); }
        }
        let text = self.line.trim();
        // Keep blank records distinct from EOF. A long record is retried
        // after resizing the destination, without reading the socket twice.
        let data = if text.is_empty() { b"\n".as_slice() } else { text.as_bytes() };
        self.pending = data.len() > out.len();
        if !self.pending { out[..data.len()].copy_from_slice(data); }
        Ok(data.len() as i64)
    }

    fn accept(&mut self, p: &Packet, a: &str, b: &str, c: &str) -> bool {
        match p.kind {
            0 => (self.piece)(Piece::Think(a)),
            1 => (self.piece)(Piece::Text(a)),
            2 => (self.piece)(Piece::Tokens(p.tokens)),
            3 => (self.piece)(Piece::Call(Draft {
                name: tool_name(a), index: p.index, bytes: p.bytes,
                tokens: p.tokens, draft_tokens: p.draft_tokens,
            })),
            4 => self.reply.calls.push(Call { id: a.into(), name: b.into(), args: c.into() }),
            5 => {
                self.reply.think = a.into();
                self.reply.text = b.into();
                self.reply.draft = c.into();
                self.reply.context = p.index;
                self.reply.written = p.tokens;
            }
            6 => {
                self.reply.finish = a.into();
                self.reply.looped = b.into();
                self.metrics.id = (!c.is_empty()).then(|| c.to_owned());
                self.metrics.prompt = p.has_prompt.then_some(p.index);
                self.metrics.completion = p.has_completion.then_some(p.tokens);
                self.metrics.cached = p.has_cached.then_some(p.bytes);
            }
            7 => {
                let Ok(timings) = serde_json::from_str(a) else { return false };
                self.metrics.merge_timings(&timings);
            }
            8 => {
                self.why = if b.is_empty() {
                    a.into()
                } else {
                    let Ok(raw) = serde_json::from_str::<Value>(b) else { return false };
                    raw.to_string()
                };
            }
            9 => return serde_json::from_str::<Value>(a).is_ok(),
            _ => return false,
        }
        true
    }
}

unsafe extern "C" fn line(context: u64, refresh: bool, dst: *mut u8, len: usize) -> i64 {
    // SAFETY: Blood calls one callback at a time, with a non-empty,
    // exclusively writable slice disjoint from the host and its reader.
    let host = unsafe { &mut *(context as *mut Host<'_>) };
    host.guarded(-2, |h| {
        let dst = unsafe { std::slice::from_raw_parts_mut(dst, len) };
        h.next_line(refresh, dst).unwrap_or_else(|error| {
            h.error = Some(error);
            -1
        })
    })
}

unsafe extern "C" fn send(
    context: u64, packet: &Packet,
    a: *const u8, na: usize, b: *const u8, nb: usize, c: *const u8, nc: usize,
) -> u8 {
    unsafe fn text(_: &Packet, p: *const u8, len: usize) -> Option<&str> {
        if len == 0 { return Some(""); }
        std::str::from_utf8(unsafe { std::slice::from_raw_parts(p, len) }).ok()
    }
    // SAFETY: the three immutable buffers and packet belong to Blood
    // through this callback. A zero-sized slice can have a null pointer.
    let host = unsafe { &mut *(context as *mut Host<'_>) };
    host.guarded(INTERRUPTED, |h| {
        let fields = unsafe { (text(packet, a, na), text(packet, b, nb), text(packet, c, nc)) };
        match fields {
            (Some(a), Some(b), Some(c)) if h.accept(packet, a, b, c) => OK,
            _ => BROKEN,
        }
    })
}

pub(super) fn read(
    mut reader: impl BufRead, budget: u64, piece: &mut dyn FnMut(Piece),
    reply: &mut Reply, metrics: &mut Metrics, idle: Duration,
) -> Result<(), Trouble> {
    let mut host = Host {
        reader: &mut reader, piece, reply, metrics, idle, progress: Instant::now(),
        line: String::new(), pending: false, error: None, why: String::new(), panic: None,
    };
    // SAFETY: exactly one call owns this host on the current thread.
    // Neither callback retains borrows or unwinds through the C ABI.
    let status = unsafe { zarya_sse(std::ptr::from_mut(&mut host) as u64, budget, line, send) };
    crate::blood::check_trap();
    // Blood stops dispatching on interruption and has dropped all state.
    if let Some(payload) = host.panic { resume_unwind(payload); }
    match status {
        OK => Ok(()),
        BROKEN | INTERRUPTED => Err(Trouble::Link(tr!("the answer broke off"))),
        LINK => Err(Trouble::Link(host.why)),
        UNREAD => Err(Trouble::Unread(host.why)),
        IO_ERROR => Err(host.error.expect("missing SSE read error").into()),
        _ => panic!("invalid Blood SSE result"),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::model::{RustStream, read_events};
    use serde_json::json;
    use std::io::{BufReader, Cursor, Read};

    fn replay(rust: bool, data: &[u8], budget: u64) -> Value {
        let mut stream = BufReader::with_capacity(3, Cursor::new(data));
        let (mut reply, mut metrics) = (Reply::default(), Metrics::default());
        let mut pieces = Vec::new();
        let mut emit = |part: Piece<'_>| pieces.push(match part {
            Piece::Think(s) => json!(["think", s]),
            Piece::Text(s) => json!(["text", s]),
            Piece::Tokens(n) => json!(["tokens", n]),
            Piece::Call(d) => json!(["call", d.index, d.name, d.bytes, d.tokens, d.draft_tokens]),
        });
        let idle = Duration::from_secs(60);
        reply.trouble = if rust {
            read_events::<RustStream>(&mut stream, budget, &mut emit, &mut reply, &mut metrics, idle)
        } else {
            read(&mut stream, budget, &mut emit, &mut reply, &mut metrics, idle)
        }.err();
        let error = reply.trouble.as_ref().map(|e| match e {
            Trouble::Link(s) | Trouble::Unread(s) | Trouble::Refused(s) => s,
        });
        let mut rest = Vec::new();
        stream.read_to_end(&mut rest).unwrap();
        let calls: Vec<_> = reply.calls.iter().map(|c| json!([c.id, c.name, c.args])).collect();
        json!([pieces, reply.think, reply.text, calls, reply.draft, reply.finish, reply.context,
               reply.written, reply.looped, error, metrics.event("turn", &reply, false), rest])
    }

    fn compare(data: &[u8], budget: u64) {
        assert_eq!(replay(false, data, budget), replay(true, data, budget),
                   "{:?}", String::from_utf8_lossy(&data[..data.len().min(120)]));
    }

    #[test]
    fn framing_errors_and_json_match() {
        for line in [
            "", "data:", "data: null", "data: []", "data: {", "data: [DONE]",
            "data: {\"id\":\"\\ud800\"}", "data: {\"bad\":\"\\uDC00\"}",
            "data: {\"id\":\"seen\",\"x\":1e400,\"x\":1}", "data: {\"id\":\"seen\",\"x\":[{\"z\":-1e400}]}",
            "data: {\"id\":\"seen\",\"x\":1.7976931348623158e308}",
            "data: {\"id\":\"seen\",\"x\":1.7976931348623157E308}",
            "data: {\"error\":{\"z\":1,\"a\":1.0,\"message\":false}}",
            "data: {\"error\":{\"code\":504,\"message\":\"\"}}",
            "data: {\"error\":{\"code\":503,\"message\":\"try again\"}}",
            "data: {\"error\":false}", "data: {\"choices\":[{\"delta\":{\"error\":0}}]}",
            "data: {\"id\":\"a\",\"id\":\"b\",\"choices\":[{\"delta\":{\"content\":\"gone\",\"cont\\u0065nt\":\"\\uD834\\uDD1E\"},\"finish_reason\":\"stop\"}]}",
            "data: {\"usage\":{\"prompt_tokens\":-0,\"completion_tokens\":1.0},\"choices\":[{\"finish_reason\":\"stop\"}]}",
            "\u{2003}data:\u{2003}[DONE]\u{202F}", "data:\u{2003}{}",
        ] {
            compare(format!(": heartbeat\r\n\r\n{line}\r\ndata: [DONE]\nunused\n").as_bytes(), 0);
        }
        compare(b"data: {\"choices\":[{\"delta\":{\"content\":\"abc\"}}]}\ndata: \xff\n", 0);
        for depth in [125,126,127,128,129] {
            compare(format!("data: {{\"id\":\"seen\",\"x\":{}0{}}}\n", "[".repeat(depth), "]".repeat(depth)).as_bytes(), 0);
        }
    }

    fn wire(events: &[Value]) -> String {
        let mut data = String::new();
        for event in events { data.push_str(&format!("data: {event}\r\n\n")); }
        data
    }

    #[test]
    fn deltas_counts_loops_and_stops_match() {
        let repeated = "猫🌍".repeat(3000);
        let delta = |d: Value| json!({"choices":[{"delta":d}]});
        let end = json!({"choices":[{"finish_reason":"stop"}]});
        let first = json!({"id":"a","usage":{"completion_tokens":5},"timings":{"mode":"m","prompt":"private","n":1.5,"on":true}});
        let last = json!({"id":"b","usage":{"prompt_tokens":u64::MAX,"completion_tokens":8,"prompt_tokens_details":{"cached_tokens":2}},"timings":{"n":8,"secret":[1]}});
        for events in [
            vec![first.clone(), delta(json!({"content":"行💡","reasoning_content":"思","zarya_tokens":2})), end.clone(), last.clone()],
            vec![first.clone(), end.clone(), last.clone(), delta(json!({"content":"late"}))],
            vec![first.clone(), end.clone(), json!({"usage":{"completion_tokens":13},"choices":[{"delta":false}]})],
            vec![delta(json!({"tool_progress":{"index":1,"name":"bad name","tokens":9,"draft_tokens":8,"bytes":1}})),
                 delta(json!({"tool_progress":{"index":0,"name":"ok","tokens":9,"draft_tokens":10}})), end.clone()],
            vec![delta(json!({"reasoning_content":"1234567890123456789012345678901234","content":"\u{a0}"})),delta(json!({"reasoning_content":"5"})),end.clone()],
            vec![delta(json!({"reasoning_content":repeated}))],
            vec![delta(json!({"content":repeated}))],
            vec![delta(json!({"tool_draft":{"name":"run","text":repeated}}))],
            vec![delta(json!({"tool_calls":[{"function":{"arguments":repeated}}]}))],
            vec![end.clone(), delta(json!({})), last],
        ] {
            let input = wire(&events);
            for budget in [0, 10] {
                compare(input.as_bytes(), budget);
                compare(format!("{input}data: [DONE]\nignored\n").as_bytes(), budget);
            }
        }
    }

    #[test]
    fn incremental_batches_match_even_on_failure() {
        let parts = |calls: Value| json!({"choices":[{"delta":{"tool_calls":calls}}]});
        let draft = json!({"choices":[{"delta":{"tool_draft":{"name":"run","text":"💡"}}}]});
        let first = parts(json!([{"id":"a","function":{"name":"re","arguments":"{"}}]));
        for tail in [
            json!(false), json!([]), json!([{"index":1}]), json!([{"index":null}]), json!([{"index":3}]),
            json!([{"index":0,"id":"b"}]), json!([{"index":0,"function":{"name":"ad","arguments":"}"}}]),
            json!([{"id":"a","function":{"name":"run"}}]),
            json!([{"id":"b","function":{"name":"run","arguments":"[]"}}]),
            json!([{"index":0,"function":{"arguments":"}"}},{"id":"a","function":{"name":"run"}}]),
            json!([{"index":0,"function":{"arguments":"}"}},{"id":"b","function":{"name":"run","arguments":"{\"k\":1e400}"}}]),
            json!([{"index":0,"function":{"arguments":"}"}},{"id":"b","function":{"name":"run","arguments":"{}"}}]),
        ] {
            for reason in ["stop","length","tool_calls","other"] {
                let end = json!({"choices":[{"finish_reason":reason}]});
                let input = wire(&[draft.clone(),first.clone(),parts(tail.clone()),end]);
                compare(input.as_bytes(), 0);
                compare(format!("{input}data: [DONE]\n").as_bytes(), 0);
            }
        }
    }

    #[test]
    fn callback_panics_return_to_rust_before_unwinding() {
        let data = b"data: {\"choices\":[{\"delta\":{\"reasoning_content\":\"a\",\"content\":\"b\"}}]}\nnext\n";
        let mut stream = data.as_slice();
        let mut count = 0;
        let panic = catch_unwind(AssertUnwindSafe(|| {
            let _ = read(&mut stream, 0, &mut |_| { count += 1; panic!("consumer"); },
                         &mut Reply::default(), &mut Metrics::default(), Duration::from_secs(60));
        })).unwrap_err();
        assert_eq!(panic.downcast_ref::<&str>(), Some(&"consumer"));
        assert_eq!((count, stream), (1, b"next\n".as_slice()));
        struct Bad;
        impl Read for Bad {
            fn read(&mut self, _: &mut [u8]) -> io::Result<usize> { panic!("reader") }
        }
        let panic = catch_unwind(|| {
            let _ = read(BufReader::new(Bad), 0, &mut |_| {}, &mut Reply::default(),
                         &mut Metrics::default(), Duration::from_secs(60));
        }).unwrap_err();
        assert_eq!(panic.downcast_ref::<&str>(), Some(&"reader"));
        compare(data, 0);
    }

    #[test]
    #[ignore = "release benchmark of full SSE parsing and delivery, excluding network"]
    fn sse_speed() {
        use std::hint::black_box;
        for (count, rounds) in [(60, 300), (1800, 15)] {
            let mut events: Vec<_> = include_str!("talk.rs").split_inclusive('\n').cycle().take(count)
                .enumerate().map(|(i,text)| json!({"choices":[{"delta":{"content":text,"zarya_tokens":i+1}}]})).collect();
            events.push(json!({"choices":[{"finish_reason":"stop"}]}));
            let input = wire(&events) + "data: [DONE]\n";
            compare(input.as_bytes(), 0);
            for mode in ["Rust", "Blood counters", "Blood SSE"] {
                let start = Instant::now();
                for _ in 0..rounds {
                    let (mut reply,mut metrics) = (Reply::default(), Metrics::default());
                    let input = black_box(input.as_bytes());
                    let idle = Duration::from_secs(60);
                    let result = match mode {
                        "Rust" => read_events::<RustStream>(input,0,&mut |_|{},&mut reply,&mut metrics,idle),
                        "Blood counters" => read_events::<crate::model::blood_stream::Blood>(input,0,&mut |_|{},&mut reply,&mut metrics,idle),
                        _ => read(input,0,&mut |_|{},&mut reply,&mut metrics,idle),
                    };
                    assert!(result.is_ok());
                    black_box((reply, metrics));
                }
                eprintln!("{mode} {count} deltas, {} bytes, {rounds} runs: {:?}", input.len(), start.elapsed()/rounds);
            }
        }
    }
}
