// SPDX-License-Identifier: Apache-2.0
//! Short-lived TUI counters. Never copy a draft, command or tool output into the status line.
#[cfg(feature = "blood")]
#[path = "blood_activity.rs"]
mod blood_activity;
#[cfg(feature = "blood")]
pub use blood_activity::Activity;
#[cfg(not(feature = "blood"))]
pub use RustActivity as Activity;

#[cfg(any(test, not(feature = "blood")))]
use crate::{agent::Step, ext::Ext, model::Draft};
#[cfg(any(test, not(feature = "blood")))]
use serde_json::{Value, json};
#[cfg(any(test, not(feature = "blood")))]
use std::collections::VecDeque;
#[cfg(any(test, not(feature = "blood")))]
use std::time::{Duration, Instant};

#[cfg(all(test, feature = "blood"))]
use crate::blood::Decode;
#[cfg(all(test, not(feature = "blood")))]
use RustDecode as Decode;

#[cfg(any(test, not(feature = "blood")))]
#[derive(Default)]
pub struct RustActivity {
    current: Option<Operation>,
    count: u64,
    failed: u64,
    tokens: u64,
    live: RustDecode,
    decoded: u64,
    seconds: f64,
    finished: bool,
}

/// Counts come from the engine, never from text lengths or SSE events. Keep a
/// short moving window so DFlash's bursts don't turn into per-chunk spikes.
#[cfg(any(test, not(feature = "blood")))]
#[derive(Default)]
struct RustDecode {
    window: VecDeque<(u64, Instant)>,
    last: Option<(u64, Instant)>,
}

#[cfg(any(test, not(feature = "blood")))]
impl RustDecode {
    fn count(&self) -> u64 {
        self.last.map_or(0, |(n, _)| n)
    }

    fn sample(&mut self, n: u64, at: Instant) {
        if n == 0 || self.last.is_some_and(|(count, _)| n <= count) { return; }
        self.last = Some((n, at));
        while self.window.front().is_some_and(|&(_, t)| at.saturating_duration_since(t) > Duration::from_secs(2)) {
            self.window.pop_front();
        }
        if self.window.back().is_none_or(|&(_, t)| at.saturating_duration_since(t) >= Duration::from_millis(100)) {
            self.window.push_back((n, at));
        }
    }

    fn rate(&self, now: Instant) -> Option<f64> {
        let &(base, begin) = self.window.front()?;
        let (count, end) = self.last?;
        let elapsed = end.saturating_duration_since(begin).as_secs_f64();
        if elapsed < 0.3 || now.saturating_duration_since(end) >= Duration::from_secs(2) { return None; }
        Some((count - base) as f64 / elapsed)
    }
}

/// A task's final TPS is weighted by actual decode time, excluding prefill,
/// tool execution, review time, failed retries and background suggestions.
#[cfg(any(test, not(feature = "blood")))]
fn decoded(event: &Value) -> Option<(u64, f64)> {
    if event["kind"] != "turn" || !event["error"].is_null() { return None; }
    let timing = &event["timings"];
    let n = timing["predicted_n"].as_u64().or_else(|| event["completion_tokens"].as_u64())?;
    if n == 0 || n > 1 << 30 { return None; }
    let seconds = timing["predicted_ms"].as_f64().map(|ms| ms / 1000.0).or_else(|| {
        let rate = timing["predicted_per_second"].as_f64().or_else(|| timing["tok_s"].as_f64())?;
        Some(n as f64 / rate)
    })?;
    (seconds > 0.0 && seconds.is_finite()).then_some((n, seconds))
}

#[cfg(any(test, not(feature = "blood")))]
struct Operation {
    mode: &'static str,
    name: String,
    file: String,
    index: u64,
    since: Instant,
    changed: Instant,
    bytes: u64,
    tokens: u64,
    draft_tokens: u64,
    first_amount: u64,
    token_rate: bool,
    download: Option<Transfer>,
}

/// Moving rate over the last two seconds of this response. Never count time
/// in permission dialogs or bytes from a previous redirect.
#[cfg(any(test, not(feature = "blood")))]
#[derive(Default)]
struct Transfer {
    total: u64,
    window: VecDeque<(Instant, u64)>,
}

#[cfg(any(test, not(feature = "blood")))]
impl Transfer {
    fn sample(&mut self, at: Instant, bytes: u64, total: Option<usize>) {
        self.total = total.map_or(0, |n| n as u64);
        if self.total < bytes { self.total = 0; }
        if self.window.back().is_none_or(|&(_, last)| last != bytes) {
            self.window.push_back((at, bytes));
        }
        while self.window.len() > 2 && at.saturating_duration_since(self.window[1].0).as_secs_f64() >= 2.0 {
            self.window.pop_front();
        }
    }

    fn speed(&self) -> f64 {
        let (Some(&(start, base)), Some(&(end, latest))) = (self.window.front(), self.window.back()) else { return 0.0 };
        let seconds = end.saturating_duration_since(start).as_secs_f64();
        if seconds < 0.3 { 0.0 } else { latest.saturating_sub(base) as f64 / seconds }
    }
}

#[cfg(any(test, not(feature = "blood")))]
impl Operation {
    fn new(mode: &'static str, name: &str, index: u64, now: Instant) -> Self {
        let name = name.chars().filter(|c| c.is_ascii_alphanumeric() || "_.-".contains(*c)).take(40).collect();
        Self { mode, name, index, since: now, changed: now, file: String::new(),
               bytes: 0, tokens: 0, draft_tokens: 0, first_amount: 0, token_rate: false, download: None }
    }
}

#[cfg(any(test, not(feature = "blood")))]
impl RustActivity {
    fn draft(&mut self, d: &Draft, now: Instant) {
        if self.current.as_ref().is_none_or(|op| op.mode != "draft" || op.index != d.index) {
            let mut op = Operation::new("draft", &d.name, d.index, now);
            // A reply-wide counter can include earlier reasoning or other calls.
            // Only the difference since the first sample belongs to this operation.
            op.token_rate = d.tokens > 0 || d.draft_tokens > 0;
            op.first_amount = if op.token_rate { d.tokens.max(d.draft_tokens) } else { d.bytes };
            self.current = Some(op);
        }
        let op = self.current.as_mut().unwrap();
        if d.name != "tool" && d.name != op.name {
            op.name.clone_from(&d.name);
        }
        if d.bytes > op.bytes || d.tokens > op.tokens || d.draft_tokens > op.draft_tokens {
            op.changed = now;
            op.bytes = op.bytes.max(d.bytes);
            op.tokens = op.tokens.max(d.tokens);
            op.draft_tokens = op.draft_tokens.max(d.draft_tokens);
        }
    }

    #[cfg(not(feature = "blood"))]
    pub fn shell(&mut self) {
        self.current = Some(Operation::new("run", "bash", 0, Instant::now()));
    }

    pub fn observe(&mut self, step: &Step) {
        self.observe_at(step, Instant::now());
    }

    fn observe_at(&mut self, step: &Step, now: Instant) {
        match step {
            Step::Tokens(n, at) => self.live.sample(*n, *at),
            Step::Draft(d) => {
                self.live.sample(d.tokens, now);
                self.draft(d, now);
            }
            Step::Inference(event) => {
                if let Some((n, seconds)) = decoded(event) {
                    self.decoded = self.decoded.saturating_add(n);
                    self.seconds += seconds;
                }
            }
            Step::Call { call, args, .. } => {
                let mut op = Operation::new("run", &call.name, 0, now);
                if let Some(path) = args["path"].as_str() {
                    op.file = path.rsplit(['/', '\\']).next().unwrap_or_default().chars()
                        .filter(|c| !c.is_control() && !matches!(c, '\u{202a}'..='\u{202e}' | '\u{2066}'..='\u{2069}'))
                        .take(80).collect();
                }
                self.current = Some(op);
            }
            Step::Download { received, total, .. } => {
                if let Some(op) = self.current.as_mut().filter(|op| op.mode == "run" && op.name == "fetch") {
                    if op.download.is_none() || *received == 0 && total.is_none() {
                        op.download = Some(Transfer::default());
                        op.changed = now;
                    }
                    if op.bytes != *received as u64 { op.changed = now; }
                    op.bytes = *received as u64;
                    op.download.as_mut().unwrap().sample(now, op.bytes, *total);
                }
            }
            Step::Output(text) => {
                if let Some(op) = self.current.as_mut().filter(|op| op.mode == "run" && op.download.is_none()) {
                    // This is the current preview, which can be truncated or replaced.
                    op.bytes = text.len() as u64;
                    op.changed = now;
                }
            }
            Step::Result { done, .. } | Step::Ran(done, _) => {
                self.count += 1;
                self.failed += u64::from(done.bad);
                if let Some(op) = &mut self.current {
                    op.mode = if done.bad { "fail" } else { "done" };
                    op.changed = now;
                }
            }
            Step::Reply { written, .. } => {
                self.tokens = self.tokens.saturating_add(*written);
                self.live = RustDecode::default();
                self.current = None;
            }
            Step::Cut | Step::Turn | Step::End(_) | Step::Fold => {
                self.finished = matches!(step, Step::End(Ok(false)));
                self.live = RustDecode::default();
                self.current = None;
            }
            _ => {}
        }
    }

    fn snapshot(&self, written: u64, pieces: u64, now: Instant) -> (Option<f64>, u64, u64, u64, Option<Value>) {
        let delta = self.live.count();
        let tps = if self.finished && self.seconds > 0.0 {
            Some(self.decoded as f64 / self.seconds)
        } else {
            self.live.rate(now)
        };
        let tps = tps.filter(|n| n.is_finite() && *n > 0.0 && *n < 1e7);
        let tokens = self.tokens.saturating_add(delta);
        let written = written.saturating_add(pieces.max(delta));
        let Some(op) = &self.current else { return (tps, delta, tokens, written, None); };
        let amount = if op.token_rate { op.tokens.max(op.draft_tokens) } else { op.bytes };
        let seconds = op.changed.duration_since(op.since).as_secs_f64();
        let quiet = now.saturating_duration_since(op.changed).as_secs_f64();
        let speed = if let Some(transfer) = &op.download {
            if quiet < 2.0 { transfer.speed() } else { 0.0 }
        } else if op.mode == "draft" && seconds > 0.3 && quiet < 2.0 {
            amount.saturating_sub(op.first_amount) as f64 / seconds
        } else { 0.0 };
        let tool = json!({
            "mode":op.mode, "name":op.name, "file":op.file,
            "ms":now.saturating_duration_since(op.since).as_secs_f64()*1000.0, "quiet":quiet*1000.0,
            "download":op.download.is_some(), "total":op.download.as_ref().map_or(0, |d| d.total),
            "bytes":op.bytes, "speed":speed, "token_rate":op.token_rate,
            "tokens":op.tokens, "draft_tokens":op.draft_tokens,
            "count":self.count, "failed":self.failed,
        });
        (tps, delta, tokens, written, Some(tool))
    }

    pub fn publish(&self, ext: &Ext, written: u64, pieces: u64) {
        let (tps, delta, tokens, written, tool) = self.snapshot(written, pieces, Instant::now());
        ext.tell("tps", tps);
        ext.tell("live_tokens", delta);
        ext.tell("tokens", tokens);
        ext.tell("pieces", pieces);
        ext.tell("tool_count", self.count);
        ext.tell("tool_failed", self.failed);
        ext.tell("written", written);
        ext.tell("tool", tool.as_ref().map(|value| ext.lua(value)));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_body_bytes_in_transfer_stats_and_each_hop_starts_fresh() {
        let mut a = RustActivity { current: Some(Operation::new("run", "fetch", 0, Instant::now())), ..RustActivity::default() };
        let hop = |received, total| Step::Download { host: "download.invalid".into(), received, total };
        a.observe(&hop(0, None));
        a.observe(&hop(500, Some(1000)));
        a.observe(&Step::Output("a status line".into()));
        let op = a.current.as_ref().unwrap();
        assert_eq!((op.bytes, op.download.as_ref().unwrap().total), (500, 1000));
        a.observe(&hop(0, None));
        let op = a.current.as_ref().unwrap();
        let transfer = op.download.as_ref().unwrap();
        assert_eq!((op.bytes, transfer.total, transfer.speed()), (0, 0, 0.0));
        let mut d = Transfer::default();
        let start = Instant::now();
        for i in 0..=4 {
            d.sample(start + Duration::from_secs(i), 100 * i, Some(1000));
        }
        assert_eq!((d.total, d.speed()), (1000, 100.0));
        d.sample(start + Duration::from_secs(5), 500, Some(490));
        assert_eq!(d.total, 0);
        a.observe(&Step::Cut);
        assert!(a.current.is_none());
    }

    #[test]
    fn live_rate_ignores_duplicates_prefill_and_stale_windows() {
        let mut d = Decode::default();
        let t = Instant::now();
        let second = Duration::from_secs(1);
        d.sample(35, t);
        d.sample(45, t + Duration::from_millis(50));
        assert!(d.rate(t + Duration::from_millis(50)).is_none());
        d.sample(235, t + second);
        d.sample(235, t + second * 2);
        d.sample(101, t + second * 2);
        assert_eq!(d.rate(t + second * 2), Some(200.0));
        assert!(d.rate(t + second * 3).is_none());
        d.sample(240, t + second * 4);
        assert!(d.rate(t + second * 4).is_none());
        d.sample(300, t + second * 5);
        assert_eq!(d.rate(t + second * 5), Some(60.0));
    }

    #[test]
    #[cfg(feature = "blood")]
    fn blood_matches_rust_decode() {
        let start = Instant::now();
        let mut rust = RustDecode::default();
        let mut blood = Decode::default();
        let mut sample = |n, ns| {
            let at = start + Duration::from_nanos(ns);
            rust.sample(n, at);
            blood.sample(n, at);
            assert_eq!(rust.count(), blood.count(), "count after {n} at {ns} ns");
            for offset in [0, 1_999_999_999, 2_000_000_000] {
                let now = at + Duration::from_nanos(offset);
                assert_eq!(rust.rate(now), blood.rate(now), "rate after {n} at {ns} + {offset} ns");
            }
        };
        for (n, ns) in [
            (0, 0), (10, 0), (11, 99_999_999), (12, 100_000_000),
            (30, 299_999_999), (31, 300_000_000), (32, 1_477_111_111),
            (32, 1_500_000_000), (6, 1_600_000_000), (33, 120_000_000),
            (40, 2_000_000_000), (41, 2_000_000_001),
        ] {
            sample(n, ns);
        }
        // Fill all 21 slots and wrap many times, including a long pause.
        for i in 0..500 {
            sample(50 + 3 * i, 5_000_000_000 + i * 100_000_000);
        }
        sample(u64::MAX, 55_000_000_000);
    }

    #[test]
    fn final_tps_uses_only_successful_turn_decode_time() {
        let mut a = RustActivity::default();
        for event in [
            json!({"kind":"turn","completion_tokens":501,"timings":{"predicted_n":500,"predicted_ms":2000}}),
            json!({"kind":"turn","completion_tokens":100,"timings":{"tok_s":100}}),
            json!({"kind":"turn","error":"cancelled","completion_tokens":9,"timings":{"tok_s":9}}),
            json!({"kind":"fold","completion_tokens":55,"timings":{"predicted_per_second":11}}),
            json!({"kind":"turn","completion_tokens":99,"wall_s":11}),
            json!({"kind":"turn","completion_tokens":9,"timings":{"tok_s":0}}),
        ] { a.observe(&Step::Inference(event)); }
        assert_eq!((a.decoded, a.seconds), (600, 3.0));
        a.observe(&Step::Turn);
        a.observe(&Step::Tokens(80, Instant::now()));
        a.observe(&Step::Cut);
        assert_eq!(a.live.count(), 0);
    }
}
