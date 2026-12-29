// SPDX-License-Identifier: Apache-2.0
//! Borrow the persistent wire rows through one synchronous request. Only
//! excerpts replacing oversized tool results own separate message strings.
use super::Talk;
use std::borrow::Cow;

pub(crate) struct Messages<'a> {
    pub(super) rows: Vec<Cow<'a, str>>,
    ask: Option<&'a str>,
}

impl<'a> Messages<'a> {
    pub(super) fn new(talk: &'a Talk, end: usize, ask: Option<&'a str>) -> Self {
        let mut rows = Vec::with_capacity(end + 1);
        rows.push(Cow::Borrowed(talk.system.as_str()));
        rows.extend(talk.entries[..end].iter().map(|e| Cow::Borrowed(e.wire.as_str())));
        Self { rows, ask }
    }
}

#[repr(C)]
struct Request {
    most: u64,
    rows: u64,
    bytes: u64,
    ask: bool,
}
const _: () = assert!(size_of::<Request>() == 32 && align_of::<Request>() == 8);

type CopyRow = unsafe extern "C" fn(u64, u64, *mut u8, usize) -> u64;
unsafe extern "C" {
    fn zarya_request(
        request: &Request, model: *const u8, model_len: usize, question: *const u8, question_len: usize,
        effort: *const u8, effort_len: usize, tools: *const u8, tools_len: usize,
        defaults: *const u8, defaults_len: usize, extra: *const u8, extra_len: usize,
        context: u64, copy: CopyRow, out: *mut u8, capacity: usize,
    ) -> u64;
}

unsafe extern "C" fn copy_row(context: u64, index: u64, dst: *mut u8, cap: usize) -> u64 {
    // SAFETY: The synchronous caller owns the Messages value throughout.
    // No allocation, indexing panic, or unwinding inside the C callback.
    let messages = unsafe { &*(context as *const Messages<'_>) };
    let Some(row) = messages.rows.get(index as usize) else { return u64::MAX };
    if row.len() > cap { return u64::MAX; }
    if !row.is_empty() {
        // SAFETY: Blood lends a writable subslice of the separate final
        // buffer. The host rows are immutable and remain live.
        unsafe { std::ptr::copy_nonoverlapping(row.as_ptr(), dst, row.len()) };
    }
    row.len() as u64
}

pub(crate) fn body(
    messages: Messages<'_>, model: &str, most: u64, defaults: &str, extra: &str, effort: &str, tools: &str,
) -> String {
    let question = messages.ask.unwrap_or_default();
    let rows = messages.rows.len();
    let bytes = messages.rows.iter().map(|row| row.len()).sum::<usize>();
    let request = Request { most, rows: rows as u64, bytes: bytes as u64, ask: messages.ask.is_some() };
    // Allow space for the fixed fields and ordinary escaping. When the
    // actual escaped size exceeds the estimate, no rows are copied yet.
    let capacity = bytes + rows + model.len() + question.len() + tools.len()
        + defaults.len() + extra.len() + effort.len() + 256;
    let mut out = Vec::<u8>::with_capacity(capacity);
    loop {
        // SAFETY: Inputs and row context stay live for this call. The
        // destination is disjoint. Blood only writes within its capacity.
        let n = unsafe {
            zarya_request(
                &request, model.as_ptr(), model.len(), question.as_ptr(), question.len(),
                effort.as_ptr(), effort.len(), tools.as_ptr(), tools.len(),
                defaults.as_ptr(), defaults.len(), extra.as_ptr(), extra.len(),
                std::ptr::from_ref(&messages) as u64, copy_row, out.as_mut_ptr(), out.capacity(),
            )
        } as usize;
        crate::blood::check_trap();
        assert_ne!(n, 0, "inconsistent Blood history row length");
        if n > out.capacity() {
            out.reserve_exact(n);
            continue;
        }
        // SAFETY: A successful write covers the entire returned prefix.
        unsafe { out.set_len(n) };
        return String::from_utf8(out).expect("Blood produced invalid request bytes");
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::talk::rust_body;
    use serde_json::{Value, json};

    const TOOLS: &str = r#"[{"type":"function","function":{"name":"edit","parameters":{"z":1,"a":2}}}]"#;
    const DEFAULTS: &str = r#","chat_template_kwargs":{"enable_thinking":false},"temperature":0.15"#;
    const QUICK: &str = r#","temperature":0,"top_k":1"#;

    fn history() -> Talk {
        let mut t = Talk::default();
        t.system("⌘ 中文\n\"system\"");
        t.push(json!({"role":"user","content":[
            {"type":"text","text":"image?"}, {"type":"image_url","image_url":{"url":"data:image/png;base64,AAECAwQ="}}
        ]}), Some("image?".into()), None);
        t.push(json!({"role":"assistant","reasoning_content":"think\n","content":null,
            "tool_calls":[{"id":"a🌍","function":{"name":"edit","arguments":"{\"path\":\"foo\"}"}}]
        }), None, None);
        t.counted(300);
        t.push(json!({"role":"tool","tool_call_id":"a🌍","content":"ok\0\n\\"}), None, None);
        t
    }

    #[test]
    fn exact_requests_for_continuations_quick_and_custom_endpoints() {
        let mut t = history();
        let escaped = "\u{0}\u{1}\u{b}\u{c}\t\n\r\"\\🌍".repeat(120);
        for round in 0..3 {
            for ask in [None, Some(""), Some("continue\n\"?\""), Some(escaped.as_str())] {
                for tools in ["[]", "[ ]", TOOLS] {
                    for (model, most, defaults, extra, effort) in [
                        ("remote/模型", 4096, "", "", "medium"),
                        ("id\n\"α\"", 200, DEFAULTS, QUICK, "low"),
                        ("engine", u64::MAX, r#","zarya_owner":17"#, "", "high"),
                        (escaped.as_str(), 0, "", QUICK, escaped.as_str()),
                    ] {
                        let messages = t.messages(ask);
                        assert!(messages.rows.iter().all(|r| matches!(r, Cow::Borrowed(_))));
                        let actual = body(messages, model, most, defaults, extra, effort, tools);
                        let expected = rust_body(t.wire(t.len(), ask), model, most, defaults, extra, effort, tools);
                        assert_eq!(actual, expected);
                        let payload: Value = serde_json::from_str(&actual).unwrap();
                        assert_eq!(payload["messages"].as_array().unwrap().len(), t.len() + 1 + usize::from(ask.is_some()));
                        assert_eq!(payload.get("tools").is_some(), tools != "[]");
                    }
                }
            }
            if round == 0 {
                t.push(json!({"role":"assistant","content":"next part"}), None, None);
                t.push(json!({"role":"user","content":"continue"}), None, None);
            } else if round == 1 {
                t.fold("notes", 3);
            }
        }
    }

    #[test]
    fn folding_only_owns_the_changed_rows() {
        let mut t = history();
        t.push(json!({"role":"assistant","tool_calls":[{"id":"second"}]}), None, None);
        t.push(json!({"role":"tool","tool_call_id":"second","content":"line\n".repeat(4000)}), None, None);
        let original = t.wire(t.len(), None);
        let (messages, n) = t.summary_wire(t.len(), "summarize", Some(TOOLS), 2048, 256).unwrap();
        assert!(messages.rows[..t.len()].iter().all(|row| matches!(row, Cow::Borrowed(_))));
        assert!(matches!(messages.rows.last(), Some(Cow::Owned(_))));
        let actual = body(messages, "remote", n, DEFAULTS, "", "low", TOOLS);
        let (wire, m) = crate::talk::Reference(&t).summary_wire(t.len(), "summarize", Some(TOOLS), 2048, 256).unwrap();
        assert_eq!(actual, rust_body(wire, "remote", m, DEFAULTS, "", "low", TOOLS));
        assert_eq!(t.wire(t.len(), None), original);
    }

    #[test]
    #[ignore = "release microbenchmark"]
    fn request_speed() {
        use std::hint::black_box;
        use std::time::Instant;
        let mut t = history();
        let measure = |label: &str, loops: u32, f: &dyn Fn() -> String| {
            let n = f().len();
            let start = Instant::now();
            for _ in 0..loops { black_box(f()); }
            eprintln!("{label} {n} bytes {:?}/call", start.elapsed() / loops);
        };
        for (count, loops) in [(0, 5000), (100, 500), (900, 50)] {
            for _ in 0..count {
                t.push(json!({"role":"assistant","content":"message ".repeat(128)}), None, None);
            }
            let rust = || rust_body(t.wire(t.len(), Some("next")), "model", 200, DEFAULTS, QUICK, "low", TOOLS);
            let blood = || body(t.messages(Some("next")), "model", 200, DEFAULTS, QUICK, "low", TOOLS);
            assert_eq!(rust(), blood());
            measure("rust request", loops, &rust);
            measure("blood request", loops, &blood);
        }
    }
}
