// SPDX-License-Identifier: Apache-2.0
//! Project Step payloads onto the counters consumed by Blood and publish
//! the resulting frame directly to Lua. Never pass a command or preview.
use crate::agent::Step;
use crate::blood::{Decode, check_trap};
use crate::ext::Ext;
use mlua::{IntoLua, Lua, Value};
use std::time::Instant;

#[repr(u8)]
enum Kind { Draft, Inference, Call, Download, Output, Result, Reply, Reset }

#[repr(C)]
#[derive(Default)]
struct State {
    count: u64,
    failed: u64,
    tokens: u64,
    decoded: u64,
    seconds: f64,
    index: u64,
    since: u64,
    changed: u64,
    bytes: u64,
    generated: u64,
    draft: u64,
    first: u64,
    total: u64,
    transfer: f64,
    head: u64,
    size: u64,
    name: u64,
    file: u64,
    mode: u8,
    finished: bool,
    by_tokens: bool,
    download: bool,
    fetch: bool,
}

#[repr(C)]
#[derive(Default)]
struct Event {
    now: u64,
    index: u64,
    bytes: u64,
    tokens: u64,
    draft: u64,
    total: u64,
    predicted: u64,
    completion: u64,
    ms: f64,
    rate: f64,
    tok_s: f64,
    has_total: bool,
    has_predicted: bool,
    has_ms: bool,
    has_rate: bool,
    success: bool,
    bad: bool,
    finished: bool,
}

#[repr(C)]
#[derive(Default)]
struct Frame {
    now: u64,
    delta: u64,
    pieces: u64,
    written: u64,
    tokens: u64,
    tps: f64,
    ms: f64,
    quiet: f64,
    speed: f64,
}

const _: () = assert!(size_of::<State>() == 152 && align_of::<State>() == 8);
const _: () = assert!(size_of::<Event>() == 96 && align_of::<Event>() == 8);
const _: () = assert!(size_of::<Frame>() == 72 && align_of::<Frame>() == 8);

unsafe extern "C" {
    fn zarya_activity(state: &mut State, kind: Kind, event: &Event, name: *const u8, n: usize,
                      path: *const u8, p: usize, labels: *mut u8, size: usize, ring: *mut u64, words: usize) -> bool;
    fn zarya_activity_frame(state: &State, frame: &mut Frame);
}

#[derive(Default)]
pub struct Activity {
    origin: Option<Instant>,
    live: Decode,
    state: State,
    labels: Vec<u8>,
    ring: Vec<[u64; 2]>,
}

impl Activity {
    fn update(&mut self, kind: Kind, mut e: Event, name: &str, path: &str, now: Instant) {
        e.now = now.saturating_duration_since(*self.origin.get_or_insert(now)).as_nanos() as u64;
        if matches!(kind, Kind::Draft | Kind::Call) {
            // UTF-8 basename followed by ASCII call name or engine-validated draft label.
            let n = 320 + if matches!(kind, Kind::Draft) { name.len().max(40) } else { 40 };
            if self.labels.len() < n {
                self.labels.resize(n, 0);
            }
        }
        if matches!(kind, Kind::Download) && self.ring.len() == self.state.size as usize {
            self.ring.rotate_left(self.state.head as usize);
            self.state.head = 0;
            self.ring.resize((self.ring.len() * 2).max(8), [0; 2]);
        }
        let ring = self.ring.as_flattened_mut();
        // SAFETY: disjoint borrowed buffers and generated C layouts. All
        // lengths are element counts. No pointers outlive this call.
        let reset = unsafe {
            zarya_activity(&mut self.state, kind, &e, name.as_ptr(), name.len(), path.as_ptr(), path.len(),
                           self.labels.as_mut_ptr(), self.labels.len(), ring.as_mut_ptr(), ring.len())
        };
        check_trap();
        if reset { self.live = Decode::default(); }
    }

    pub fn shell(&mut self) {
        self.update(Kind::Call, Event::default(), "bash", "", Instant::now());
    }

    pub fn observe(&mut self, step: &Step) {
        self.observe_at(step, Instant::now());
    }

    fn observe_at(&mut self, step: &Step, now: Instant) {
        let mut e = Event::default();
        let (mut name, mut path) = ("", "");
        let kind = match step {
            Step::Tokens(n, at) => return self.live.sample(*n, *at),
            Step::Draft(d) => {
                self.live.sample(d.tokens, now);
                name = &d.name;
                (e.index, e.bytes, e.tokens, e.draft) = (d.index, d.bytes, d.tokens, d.draft_tokens);
                Kind::Draft
            }
            Step::Inference(value) => {
                e.success = value["kind"] == "turn" && value["error"].is_null();
                let t = &value["timings"];
                let predicted = t["predicted_n"].as_u64();
                let ms = t["predicted_ms"].as_f64();
                let rate = t["predicted_per_second"].as_f64();
                (e.has_predicted, e.predicted) = (predicted.is_some(), predicted.unwrap_or_default());
                (e.has_ms, e.ms) = (ms.is_some(), ms.unwrap_or_default());
                (e.has_rate, e.rate) = (rate.is_some(), rate.unwrap_or_default());
                e.completion = value["completion_tokens"].as_u64().unwrap_or_default();
                e.tok_s = t["tok_s"].as_f64().unwrap_or_default();
                Kind::Inference
            }
            Step::Call { call, args, .. } => {
                name = &call.name;
                path = args["path"].as_str().unwrap_or_default();
                Kind::Call
            }
            Step::Download { received, total, .. } => {
                e.bytes = *received as u64;
                e.has_total = total.is_some();
                e.total = total.unwrap_or_default() as u64;
                Kind::Download
            }
            Step::Output(text) => {
                e.bytes = text.len() as u64;
                Kind::Output
            }
            Step::Result { done, .. } | Step::Ran(done, _) => {
                e.bad = done.bad;
                Kind::Result
            }
            Step::Reply { written, .. } => {
                e.tokens = *written;
                Kind::Reply
            }
            Step::Cut | Step::Turn | Step::End(_) | Step::Fold => {
                e.finished = matches!(step, Step::End(Ok(false)));
                Kind::Reset
            }
            _ => return,
        };
        self.update(kind, e, name, path, now);
    }

    fn frame(&self, written: u64, pieces: u64, now: Instant) -> Frame {
        let mut f = Frame {
            now: now.saturating_duration_since(self.origin.unwrap_or(now)).as_nanos() as u64,
            delta: self.live.count(), tps: self.live.rate(now).unwrap_or_default(),
            written, pieces, ..Frame::default()
        };
        // SAFETY: immutable state and exclusive frame, borrowed for one call.
        unsafe { zarya_activity_frame(&self.state, &mut f) };
        check_trap();
        f
    }

    pub fn publish(&self, ext: &Ext, written: u64, pieces: u64) {
        self.publish_at(ext, written, pieces, Instant::now());
    }

    fn publish_at(&self, ext: &Ext, written: u64, pieces: u64, now: Instant) {
        let f = self.frame(written, pieces, now);
        ext.tell("tps", (f.tps > 0.0).then_some(f.tps));
        ext.tell("live_tokens", f.delta);
        ext.tell("tokens", f.tokens);
        ext.tell("pieces", f.pieces);
        ext.tell("tool_count", self.state.count);
        ext.tell("tool_failed", self.state.failed);
        ext.tell("written", f.written);
        ext.tell("tool", Tool(self, &f));
    }
}

// Build a fresh table per frame, preserving the Lua number types of the JSON
// conversion without an intermediate tree, key allocations or string copies.
struct Tool<'a>(&'a Activity, &'a Frame);

impl IntoLua for Tool<'_> {
    fn into_lua(self, lua: &Lua) -> mlua::Result<Value> {
        let Tool(activity, f) = self;
        let s = &activity.state;
        if s.mode == 0 { return Ok(Value::Nil); }
        let mode = ["", "draft", "run", "done", "fail"][s.mode as usize];
        let t = lua.create_table_with_capacity(0, 14)?;
        t.raw_set("mode", mode)?;
        t.raw_set("name", lua.create_string(&activity.labels[320..320 + s.name as usize])?)?;
        t.raw_set("file", lua.create_string(&activity.labels[..s.file as usize])?)?;
        t.raw_set("ms", f.ms)?;
        t.raw_set("quiet", f.quiet)?;
        t.raw_set("download", s.download)?;
        t.raw_set("total", s.total as f64)?;
        t.raw_set("bytes", s.bytes as f64)?;
        t.raw_set("speed", f.speed)?;
        t.raw_set("token_rate", s.by_tokens)?;
        t.raw_set("tokens", s.generated as f64)?;
        t.raw_set("draft_tokens", s.draft as f64)?;
        t.raw_set("count", s.count as f64)?;
        t.raw_set("failed", s.failed as f64)?;
        Ok(Value::Table(t))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use super::super::RustActivity;
    use crate::{model::{Call, Draft}, tools::Done};
    use serde_json::json;
    use std::time::Duration;

    fn call(name: &str, path: &str) -> Step {
        Step::Call {
            call: Call { name: name.into(), ..Call::default() },
            args: json!({ "path": path, "secret": "not in status" }),
            answer: std::sync::mpsc::channel().0,
        }
    }

    fn compare(a: &RustActivity, b: &Activity, ext: &Ext, now: Instant) {
        let (tps, live, tokens, written, tool) = a.snapshot(98, 7, now);
        b.publish_at(ext, 98, 7, now);
        assert_eq!(ext.told::<f64>("tps"), tps);
        for (key, n) in [("tool_count", a.count), ("tool_failed", a.failed), ("live_tokens", live),
                         ("tokens", tokens), ("pieces", 7), ("written", written)] {
            assert_eq!(ext.told::<f64>(key), Some(n as f64), "{key}");
        }
        let actual = ext.told::<mlua::Table>("tool");
        assert_eq!(tool.is_some(), actual.is_some());
        if let (Some(tool), Some(t)) = (tool, actual) {
            let values = tool.as_object().unwrap();
            assert_eq!(t.clone().pairs::<String, Value>().count(), values.len());
            for (key, value) in values {
                let key = key.as_str();
                match value {
                    serde_json::Value::String(v) => assert_eq!(t.get::<String>(key).unwrap(), *v, "{key}"),
                    serde_json::Value::Bool(v) => assert_eq!(t.get::<bool>(key).unwrap(), *v, "{key}"),
                    _ => assert_eq!(t.get::<f64>(key).unwrap(), value.as_f64().unwrap(), "{key}"),
                }
            }
        }
    }

    #[test]
    fn every_lua_field_matches_rust_across_tool_and_model_transitions() {
        let (mut a, mut b) = (RustActivity::default(), Activity::default());
        let ext = Ext::new(vec![]).unwrap();
        let start = Instant::now();
        let mut ns = 0;
        let mut event = |delay, step| {
            ns += delay;
            let now = start + Duration::from_nanos(ns);
            a.observe_at(&step, now);
            b.observe_at(&step, now);
            for offset in [0, 1_999_999_999, 2_000_000_000] {
                compare(&a, &b, &ext, now + Duration::from_nanos(offset));
            }
        };
        let draft = |name: &str, index, bytes, tokens, draft_tokens| {
            Step::Draft(Draft { name: name.into(), index, bytes, tokens, draft_tokens })
        };
        event(0, Step::Turn);
        event(0, Step::Tokens(31, start));
        event(0, draft("tool", 1, 5, 0, 0));
        event(300_000_000, draft("grep", 1, 99, 35, 3));
        event(1, draft("tool", 1, 140, 60, 9));
        event(1, draft("tool", 1, 50, 33, 8));
        event(20, draft("read", 2, 140, 160, 0));
        event(500_000_000, draft("read", 2, 300, 250, 11));
        event(5, call("read 🙈-", &format!("private/path\\\u{202e}日本\u{2066}\n\u{85}{}", "😀".repeat(90))));
        event(5, Step::Output("Приватный вывод".into()));
        event(5, Step::Output("x".into()));
        event(5, Step::Ran(Done::text("hidden"), 0.0));
        event(5, call("fetch", "a/b"));
        let hop = |received, total| Step::Download { host: "private.invalid".into(), received, total };
        event(10, hop(0, None));
        // Grow and wrap the two-second window. Include duplicate progress and
        // totals smaller than the received count, then a redirect and failure.
        for i in 0..650 {
            event(10_000_000, hop(i / 2 * 119, Some(20_000)));
        }
        event(4_000_000_000, hop(90, None));
        event(1, Step::Output("ignored".into()));
        event(1, hop(0, None));
        event(300_000_000, hop(100, Some(300)));
        event(0, Step::Result { done: Done::bad("private".into()), seconds: 0.0, answer: std::sync::mpsc::channel().0 });
        event(1, Step::Reply { text: String::new(), finish: String::new(), context: 0, written: u64::MAX });
        event(1, draft("tool", 5, 100, 15, 3));
        event(1, Step::Cut);
        event(1, Step::Fold);
        for value in [
            json!({"kind":"turn","completion_tokens":88,"timings":{"predicted_n":3,"predicted_ms":500}}),
            json!({"kind":"turn","completion_tokens":92,"timings":{"predicted_per_second":23,"tok_s":50}}),
            json!({"kind":"turn","completion_tokens":123,"timings":{"tok_s":7}}),
            json!({"kind":"turn","completion_tokens":80,"timings":{"predicted_n":0,"tok_s":6}}),
            json!({"kind":"turn","completion_tokens":77,"timings":{"predicted_ms":0,"tok_s":22}}),
            json!({"kind":"turn","completion_tokens":1,"timings":{"predicted_per_second":0,"tok_s":10}}),
            json!({"kind":"turn","completion_tokens":u64::MAX,"timings":{"tok_s":1}}),
            json!({"kind":"turn","error":"retry","completion_tokens":88,"timings":{"tok_s":1}}),
            json!({"kind":"fold","completion_tokens":100,"timings":{"tok_s":2}}),
        ] { event(10, Step::Inference(value)); }
        event(1, Step::End(Ok(true)));
        event(1, Step::End(Ok(false)));
        event(1, Step::End(Err("error".into())));
    }

    #[test]
    #[ignore = "release benchmark: status publication to Lua, excluding terminal I/O"]
    fn activity_speed() {
        let (mut a, mut b) = (RustActivity::default(), Activity::default());
        let ext = Ext::new(vec![]).unwrap();
        let measure = |f: &mut dyn FnMut()| {
            let t = Instant::now();
            for _ in 0..20_000 { f(); }
            t.elapsed().as_nanos() / 20_000
        };
        for name in ["idle", "active"] {
            let mut rust = [0; 7];
            let mut blood = [0; 7];
            for i in 0..7 {
                let mut old = || a.publish(&ext, 30, 17);
                let mut new = || b.publish(&ext, 30, 17);
                if i % 2 == 0 {
                    rust[i] = measure(&mut old);
                    blood[i] = measure(&mut new);
                } else {
                    blood[i] = measure(&mut new);
                    rust[i] = measure(&mut old);
                }
            }
            rust.sort_unstable();
            blood.sort_unstable();
            eprintln!("{name} publish ns/frame: Rust+JSON {}, Blood+direct Lua {}", rust[3], blood[3]);
            let step = call("read", "private/проект/текст.rs");
            a.observe(&step);
            b.observe(&step);
        }
    }
}
