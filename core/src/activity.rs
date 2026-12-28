// SPDX-License-Identifier: Apache-2.0
//! Short-lived TUI counters. Never copy a draft, command or tool output into the status line.
use crate::agent::Step;
use crate::ext::Ext;
use crate::model::Draft;
use serde_json::json;
use std::time::Instant;

#[derive(Default)]
pub struct Activity {
    current: Option<Operation>,
    count: u64,
    failed: u64,
    tokens: u64,
}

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
}

impl Operation {
    fn new(mode: &'static str, name: &str, index: u64) -> Self {
        let now = Instant::now();
        let name = name.chars().filter(|c| c.is_ascii_alphanumeric() || "_.-".contains(*c)).take(40).collect();
        Self { mode, name, index, since: now, changed: now, file: String::new(),
               bytes: 0, tokens: 0, draft_tokens: 0, first_amount: 0, token_rate: false }
    }
}

impl Activity {
    fn draft(&mut self, d: &Draft) {
        if self.current.as_ref().is_none_or(|op| op.mode != "draft" || op.index != d.index) {
            let mut op = Operation::new("draft", &d.name, d.index);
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
            op.changed = Instant::now();
            op.bytes = op.bytes.max(d.bytes);
            op.tokens = op.tokens.max(d.tokens);
            op.draft_tokens = op.draft_tokens.max(d.draft_tokens);
        }
    }

    pub fn shell(&mut self) {
        self.current = Some(Operation::new("run", "bash", 0));
    }

    pub fn observe(&mut self, step: &Step) {
        match step {
            Step::Draft(d) => self.draft(d),
            Step::Call { call, args, .. } => {
                let mut op = Operation::new("run", &call.name, 0);
                if let Some(path) = args["path"].as_str() {
                    op.file = path.rsplit(['/', '\\']).next().unwrap_or_default().chars()
                        .filter(|c| !c.is_control() && !matches!(c, '\u{202a}'..='\u{202e}' | '\u{2066}'..='\u{2069}'))
                        .take(80).collect();
                }
                self.current = Some(op);
            }
            Step::Output(text) => {
                if let Some(op) = self.current.as_mut().filter(|op| op.mode == "run") {
                    // This is the current preview, which can be truncated or replaced.
                    op.bytes = text.len() as u64;
                    op.changed = Instant::now();
                }
            }
            Step::Result { done, .. } | Step::Ran(done, _) => {
                self.count += 1;
                self.failed += u64::from(done.bad);
                if let Some(op) = &mut self.current {
                    op.mode = if done.bad { "fail" } else { "done" };
                    op.changed = Instant::now();
                }
            }
            Step::Reply { written, .. } => {
                self.tokens = self.tokens.saturating_add(*written);
                self.current = None;
            }
            Step::Cut | Step::Turn | Step::End(_) | Step::Fold => self.current = None,
            _ => {}
        }
    }

    pub fn publish(&self, ext: &Ext, written: u64, pieces: u64) {
        ext.tell("tokens", self.tokens);
        ext.tell("pieces", pieces);
        ext.tell("tool_count", self.count);
        ext.tell("tool_failed", self.failed);
        let delta = self.current.as_ref().filter(|op| op.mode == "draft").map_or(0, |op| op.tokens);
        ext.tell("written", written.saturating_add(pieces.max(delta)));
        let Some(op) = &self.current else {
            ext.tell("tool", mlua::Value::Nil);
            return;
        };
        let amount = if op.token_rate { op.tokens.max(op.draft_tokens) } else { op.bytes };
        let seconds = op.changed.duration_since(op.since).as_secs_f64();
        let quiet = op.changed.elapsed().as_secs_f64();
        let speed = if op.mode == "draft" && seconds > 0.3 && quiet < 2.0 {
            amount.saturating_sub(op.first_amount) as f64 / seconds
        } else { 0.0 };
        ext.tell("tool",ext.lua(&json!({
            "mode":op.mode, "name":op.name, "file":op.file,
            "ms":op.since.elapsed().as_secs_f64()*1000.0, "quiet":quiet*1000.0,
            "bytes":op.bytes, "speed":speed, "token_rate":op.token_rate,
            "tokens":op.tokens, "draft_tokens":op.draft_tokens,
            "count":self.count, "failed":self.failed,
        })));
    }
}
