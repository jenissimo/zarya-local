// SPDX-License-Identifier: Apache-2.0
//! Only costs and the text being measured cross the ABI. The transcript,
//! its journal and the decision to persist a fold stay in the host.
use super::*;

#[repr(C)]
#[derive(Default)]
struct Context {
    system: u64, tools: u64, known: u64, fresh: u64, limit: u64, requested: u64, calls: u64,
    prompt: u64, reserve: u64, budget: u64, cached: bool,
}

#[repr(C)]
struct Cost { tokens: u64, result: bool }

#[repr(u8)]
enum FoldKind { Cut, Fits, Summary }

#[repr(C)]
#[derive(Default)]
struct FoldPlan {
    fixed_bytes: u64, prefix: u64, known: u64, limit: u64, notes: u64,
    start: u64, output: u64, per_result: u64,
}

const _: () = {
    assert!(size_of::<Context>() == 88 && align_of::<Context>() == 8);
    assert!(size_of::<Cost>() == 16 && align_of::<Cost>() == 8);
    assert!(size_of::<FoldPlan>() == 64 && align_of::<FoldPlan>() == 8);
};

unsafe extern "C" {
    fn zarya_window(w: &mut Context, ids: *const u8, len: usize);
    fn zarya_fold(p: &mut FoldPlan, kind: FoldKind, rows: *const Cost, count: usize, text: *const u8, len: usize) -> bool;
    fn zarya_excerpt(row: *const u8, len: usize, tokens: u64, emergency: bool, out: *mut u8, capacity: usize) -> u64;
}

pub(super) fn excerpt(row: &str, tokens: u64, emergency: bool) -> Option<String> {
    let capacity = if emergency { row.len() } else { row.len().min((tokens as usize).saturating_mul(DENSITY as usize)) };
    let mut out = vec![0u8; capacity];
    // SAFETY: The input lives separately from the initialized output buffer.
    // The call borrows each slice for its full declared length only.
    let n = unsafe { zarya_excerpt(row.as_ptr(), row.len(), tokens, emergency, out.as_mut_ptr(), capacity) } as usize;
    crate::blood::check_trap();
    if n == 0 || n > capacity { return None; }
    out.truncate(n);
    String::from_utf8(out).ok()
}

impl FoldPlan {
    fn run(&mut self, kind: FoldKind, entries: &[Entry], text: &str) -> bool {
        let costs: Vec<_> = entries.iter().map(|e| Cost { tokens: e.tokens, result: e.result }).collect();
        // SAFETY: The records match the generated C header. Both slices are
        // read-only, disjoint from the plan and live through this call.
        let ok = unsafe { zarya_fold(self, kind, costs.as_ptr(), costs.len(), text.as_ptr(), text.len()) };
        crate::blood::check_trap();
        ok
    }
}

impl Talk {
    fn current(&self) -> Context {
        Context {
            known: self.known.0, cached: self.known.1 != 0,
            fresh: self.entries[self.known.1..].iter().map(|e| e.tokens).sum(),
            ..Context::default()
        }
    }

    fn window(&self, tools: &str, mut w: Context, ids: &str) -> Context {
        w.system = self.system.len() as u64;
        w.tools = tools.len() as u64;
        // SAFETY: The call borrows the record and the disjoint UTF-8 bytes.
        unsafe { zarya_window(&mut w, ids.as_ptr(), ids.len()) };
        crate::blood::check_trap();
        w
    }

    pub fn tokens(&self) -> u64 { self.prompt_tokens("") }

    pub fn prompt_tokens(&self, tools: &str) -> u64 {
        self.window(tools, self.current(), "").prompt
    }

    pub fn reserve(&self, tools: &str, limit: u64, requested: u64) -> u64 {
        self.window(tools, Context { limit, requested, ..Context::default() }, "").reserve
    }

    pub fn result_budget<'a>(&self, tools: &str, limit: u64, requested: u64, ids: impl Iterator<Item = &'a str>) -> usize {
        let mut w = Context { limit, requested, ..self.current() };
        let mut bytes = String::new();
        for id in ids { bytes.push_str(id); w.calls += 1; }
        self.window(tools, w, &bytes).budget as usize
    }

    pub fn cut(&self, keep: u64) -> usize {
        let mut p = FoldPlan { limit: keep, ..FoldPlan::default() };
        assert!(p.run(FoldKind::Cut, &self.entries, ""));
        p.start as usize
    }

    pub fn fits_fold(&self, text: &str, cut: usize, tools: &str, ceiling: u64) -> bool {
        let mut p = FoldPlan {
            fixed_bytes: (self.system.len() + tools.len()) as u64,
            limit: ceiling.min(self.prompt_tokens(tools)), ..FoldPlan::default()
        };
        !text.trim().is_empty() && p.run(FoldKind::Fits, &self.entries[cut..], text)
    }

    pub fn summary_wire<'a>(&'a self, end: usize, ask: &'a str, tools: Option<&str>, limit: u64, notes: u64) -> Option<(Messages<'a>, u64)> {
        let mut p = FoldPlan {
            fixed_bytes: (self.system.len() + tools.unwrap_or_default().len()) as u64,
            prefix: if tools.is_some() { self.known.1 as u64 } else { 0 },
            known: self.known.0, limit, notes, ..FoldPlan::default()
        };
        if !p.run(FoldKind::Summary, &self.entries[..end], ask) { return None; }
        let mut messages = Messages::new(self, end, Some(ask));
        if p.per_result != u64::MAX {
            for i in p.start as usize..end {
                let entry = &self.entries[i];
                if entry.result && entry.tokens > p.per_result {
                    messages.rows[i + 1] = excerpt(&entry.wire, p.per_result, false)?.into();
                }
            }
        }
        Some((messages, p.output))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sample(cached: bool) -> Talk {
        let mut t = Talk::default();
        t.system("system\n中文");
        t.push(json!({"role":"user","content":[{"text":"q"},{"image_url":"image"}]}), None, None);
        t.push(json!({"role":"assistant","tool_calls":[{"id":"α"},{"id":"b"}]}), None, None);
        if cached { t.counted(670); }
        t.push(json!({"role":"tool","tool_call_id":"α","content":"a\"\\\n\t\u{0001}🌎中文".repeat(500)}), None, None);
        t.push(json!({"role":"tool","tool_call_id":"b","content":"xyz"}), None, None);
        t.push(json!({"role":"user","content":"more"}), Some("more".into()), None);
        t
    }

    #[test]
    fn windows_and_folds_match_rust() {
        let ids = ["", "a\"\\", "🌎\n", "\0\u{000c}"];
        for t in [Talk::default(), sample(false), sample(true)] {
            let r = Reference(&t);
            assert_eq!(t.tokens(), r.tokens());
            for tools in ["", "[]", "中文\n\"tools\""] {
                assert_eq!(t.prompt_tokens(tools), r.prompt_tokens(tools));
                for limit in [0, 1, 93, 256, 512, 1024, 4096, 8192, 32768, u64::MAX] {
                    assert_eq!(t.reserve(tools, limit, 2048), r.reserve(tools, limit, 2048));
                    for count in 0..=ids.len() {
                        let calls = || ids[..count].iter().copied();
                        assert_eq!(t.result_budget(tools, limit, 123, calls()), r.result_budget(tools, limit, 123, calls()));
                    }
                    assert_eq!(t.cut(limit), r.cut(limit));
                    for cut in 0..=t.len() {
                        for text in ["", " \u{2003}", "🌎\"\\\n", "\0\rabc"] {
                            assert_eq!(t.fits_fold(text, cut, tools, limit), r.fits_fold(text, cut, tools, limit));
                        }
                    }
                }
            }
        }
    }

    #[test]
    fn emergency_view_matches_rust_and_preserves_fields() {
        for text in ["ab", "xyz\n", "😴\\\"\u{000b}中文", "🪶\0\r\n"] {
            let row = json!({"before":"x","role":"tool","tool_call_id":"α\n","content":text.repeat(1200)}).to_string();
            for room in [96, 97, 140, 256, 520, 1000, 2048, 4096, 20000] {
                assert_eq!(excerpt(&row, room, true), rust_shorter(&row, room));
            }
        }
        for content in [Value::Null, json!([1, 2]), json!(123)] {
            let row = json!({"role":"tool","content":content}).to_string();
            assert!(excerpt(&row, 100, true).is_none());
        }
    }

    #[test]
    fn bounded_summary_matches_rust_byte_for_byte() {
        let ask = "ask\n\"🌎\"";
        for t in [sample(false), sample(true)] {
            let r = Reference(&t);
            let original = t.wire(t.len(), None);
            for tools in [None, Some("[]")] {
                for end in 0..=t.len() {
                    for limit in [0, 128, 768, 1024, 2048, 4096, 16384] {
                        for notes in [0, 16, 256, 1024] {
                            let schema = tools.unwrap_or("[]");
                            let actual = t.summary_wire(end, ask, tools, limit, notes)
                                .map(|(rows, n)| (body(rows, "model", n, "", "", "low", schema), n));
                            let expected = r.summary_wire(end, ask, tools, limit, notes)
                                .map(|(rows, n)| (rust_body(rows, "model", n, "", "", "low", schema), n));
                            assert!(actual == expected, "prefix={} {tools:?} {end} {limit} {notes}", t.known.1);
                        }
                    }
                }
            }
            assert_eq!(t.wire(t.len(), None), original);
        }
    }

    #[test]
    #[ignore = "release microbenchmark"]
    fn talk_speed() {
        use std::hint::black_box;
        use std::time::Instant;
        let t = sample(true);
        let r = Reference(&t);
        let ids = ["first-call", "second-call", "third-call"];
        let measure = |label: &str, loops: usize, f: &dyn Fn()| {
            f();
            let start = Instant::now();
            for _ in 0..loops { f(); }
            eprintln!("{label} {:?}/call", start.elapsed() / loops as u32);
        };
        measure("rust budget", 20_000, &|| { black_box(r.result_budget("[]", 8192, 256, ids.into_iter())); });
        measure("blood budget", 20_000, &|| { black_box(t.result_budget("[]", 8192, 256, ids.into_iter())); });
        measure("rust summary request", 500, &|| {
            let (rows, n) = r.summary_wire(t.len(), "ask", Some("[]"), 2048, 256).unwrap();
            black_box(rust_body(rows, "m", n, "", "", "low", "[]"));
        });
        measure("blood summary request", 500, &|| {
            let (rows, n) = t.summary_wire(t.len(), "ask", Some("[]"), 2048, 256).unwrap();
            black_box(body(rows, "m", n, "", "", "low", "[]"));
        });
    }
}
