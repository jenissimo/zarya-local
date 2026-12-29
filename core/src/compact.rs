//! Only shorten new tool messages. Keep the original for the UI and never edit a cached turn.
use serde_json::Value;
use std::io::Write;

/// Measure the escaped content as it will appear on the wire. The caller
/// budgets the envelope, including the call ID, separately.
#[cfg(any(not(feature = "blood"), test))]
fn bytes(text: &str) -> usize {
    serde_json::to_string(text).unwrap().len() - 2
}

/// Limit the model's copy only. Use complete lines for paged reads so the
/// next offset neither skips data nor repeats the last completed line.
/// An individual oversized line needs a byte range instead.
pub fn bounded(text: &str, budget: usize, first_line: Option<usize>) -> Option<String> {
    #[cfg(feature = "blood")]
    {
        unsafe extern "C" {
            fn zarya_bound(text: *const u8, len: usize, budget: u64, paged: bool, first: u64, out: *mut u8, cap: usize) -> u64;
        }
        // All candidates are at most the input length plus one short hint.
        let mut out = Vec::<u8>::with_capacity(budget.min(text.len().saturating_add(96)));
        // SAFETY: input is UTF-8, the output has its own allocation, and the
        // export borrows both for this call only. A zero tag means unchanged.
        let n = unsafe {
            zarya_bound(text.as_ptr(), text.len(), budget as u64, first_line.is_some(),
                        first_line.unwrap_or(0) as u64, out.as_mut_ptr(), out.capacity())
        };
        crate::blood::check_trap();
        let size = usize::try_from(n.checked_sub(1)?).unwrap();
        assert!(size <= out.capacity());
        // SAFETY: the bound export wrote exactly this many bytes.
        unsafe { out.set_len(size) };
        Some(String::from_utf8(out).expect("Blood bounded a UTF-8 input"))
    }
    #[cfg(not(feature = "blood"))]
    rust_bounded(text, budget, first_line)
}

#[cfg(any(not(feature = "blood"), test))]
fn rust_bounded(text: &str, budget: usize, first_line: Option<usize>) -> Option<String> {
    if text.len() <= budget && bytes(text) <= budget {
        return None;
    }
    let mut room = budget.saturating_sub(64).min(text.len());
    while room > 0 {
        let mut end = room;
        while !text.is_char_boundary(end) { end -= 1; }
        let candidate = match first_line {
            Some(start) if text[..end].contains('\n') => {
                let prefix = &text[..=text[..end].rfind('\n').unwrap()];
                let next = start.saturating_add(prefix.bytes().filter(|&c| c == b'\n').count());
                format!("{prefix}[Output shortened. Use offset={next} to continue.]")
            }
            _ => {
                let mut left = end / 2;
                let mut right = text.len() - left;
                while !text.is_char_boundary(left) { left -= 1; }
                while !text.is_char_boundary(right) { right += 1; }
                let hint = match first_line {
                    Some(n) => format!("Line {n} too long. Inspect byte ranges."),
                    None => "Use smaller ranges.".into(),
                };
                format!("{}\n[Output shortened. {hint}]\n{}", &text[..left], &text[right..])
            }
        };
        let size = bytes(&candidate);
        if size <= budget { return Some(candidate); }
        room = (room.saturating_mul(budget) / size).min(room - 1);
    }
    let hint = match first_line {
        Some(start) => format!("[Read offset={start} with limit.]"),
        None => "[Output shortened.]".into(),
    };
    Some(if hint.len() <= budget { hint } else { ".".repeat(budget.min(3)) })
}

#[derive(Default)]
pub struct Compact {
    logs_only: bool,
    reads: std::collections::VecDeque<(String, String)>,
}

impl Compact {
    pub fn configured() -> Option<Self> {
        match std::env::var("ZARYA_COMPACT").as_deref() {
            Ok("1") => Some(Self::default()),
            Ok("logs") => Some(Self { logs_only: true, ..Self::default() }),
            _ => None,
        }
    }

    pub fn accepts(&self, name: &str, bad: bool, text: &str) -> bool {
        if self.logs_only {
            return name == "bash" && text.len() > 4096 && !text.contains("in the background")
                && (!bad || text.lines().any(|line| line.starts_with("Command exited with code ")
                    || line.starts_with("Command timed out after ")));
        }
        !bad
    }

    pub fn present(&mut self, name: &str, args: &Value, text: String) -> String {
        match name {
            "read" if text.len() > 900 && args["offset"].is_null() && args["limit"].is_null() => {
                let Some(path) = args["path"].as_str() else { return text };
                if let Some(i) = self.reads.iter().position(|(p, _)| p == path) {
                    if self.reads[i].1 == text {
                        return "[Same read result as before. Use offset=1 and limit for exact lines.]".into();
                    }
                    self.reads.remove(i);
                }
                if text.len() <= 65536 {
                    if self.reads.len() == 8 { self.reads.pop_front(); }
                    self.reads.push_back((path.into(), text.clone()));
                }
                if text.len() > 4800 { return outline(&text).unwrap_or(text); }
            }
            "grep" if text.len() > 700 && args["context"].is_null() && args["limit"].is_null() => {
                let mut last = "";
                let mut out = String::new();
                for line in text.lines() {
                    if let Some((path, rest)) = line.split_once(':')
                        && let Some((n, _)) = rest.split_once(": ")
                        && n.parse::<usize>().is_ok() {
                        if path != last {
                            out.push_str(path);
                            out.push_str(":\n");
                            last = path;
                        }
                        out.push_str(rest);
                    } else {
                        last = "";
                        out.push_str(line);
                    }
                    out.push('\n');
                }
                if out.len() < text.len() { return out; }
            }
            "bash" if text.len() > 1800 && !text.contains("Could not save the full output") => {
                if let Ok(summary) = log_summary(&text) { return summary; }
            }
            _ => {}
        }
        text
    }
}

fn outline(text: &str) -> Option<String> {
    let mut out = String::from("[Outline only. Read with offset and limit for exact lines.]\n");
    let mut count = 0;
    for (i, line) in text.lines().enumerate() {
        let s = line.trim_start();
        let py = ["class ", "def ", "async def "].iter().any(|p| s.starts_with(p));
        let c = !line.starts_with(char::is_whitespace) && s.contains('(') && s.contains('{');
        if !py && !c { continue; }
        let Some(name) = s.split(['(', ':']).next()?.split_whitespace().last() else { continue };
        if name.len() > 80 { continue; }
        if out.len() > 2300 {
            out += "[More symbols omitted]\n";
            break;
        }
        out += &format!("{} {}\n", i + 1, name);
        count += 1;
    }
    if count < 4 { return None; }
    if let Some(note) = text.lines().last().filter(|s| s.contains("Use offset=")) { out += note; }
    Some(out)
}

fn log_summary(text: &str) -> std::io::Result<String> {
    let path = crate::state::scratch().join(format!("compact-{}-{}.log", std::process::id(),
        std::time::UNIX_EPOCH.elapsed().unwrap_or_default().as_nanos()));
    let mut options = std::fs::File::options();
    options.write(true).create_new(true);
    #[cfg(unix)]
    std::os::unix::fs::OpenOptionsExt::mode(&mut options, 0o600);
    let mut file = options.open(&path)?;
    file.write_all(text.as_bytes())?;
    file.flush()?;
    Ok(excerpt(text, format!("[Excerpt. Read {} with offset=1 for command log.]", path.display())))
}

fn excerpt(text: &str, mut out: String) -> String {
    out.push('\n');
    for line in text.lines() {
        if out.len() > 530 { break; }
        let lower = line.to_ascii_lowercase();
        if ["error", "fail", "exception", "traceback", "panic"].iter().any(|p| lower.contains(p)) {
            out.extend(line.chars().take(190));
            out.push('\n');
        }
    }
    let start = text.char_indices().rev().nth(749).map_or(0, |p| p.0);
    out += "...\n";
    out += &text[start..];
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[cfg(feature = "blood")]
    #[test]
    fn bounded_matches_reference_bytes() {
        for body in ["", "\n", "雪🧊\t\u{7f}\r\nabc", "\u{0}\u{b}\u{1f}\"\\", "alpha: text without a newline"] {
            let text = body.repeat(91);
            for first in [None, Some(1), Some(usize::MAX)] {
                for budget in (0..190).chain([255, 512, 2000, usize::MAX]) {
                    let got = bounded(&text, budget, first);
                    assert_eq!(got, rust_bounded(&text, budget, first), "budget={budget} first={first:?}");
                    assert!(got.as_deref().is_none_or(|s| bytes(s) <= budget));
                }
            }
        }
    }

    #[test]
    fn budgets_escaped_bytes_and_counts_only_complete_lines() {
        let body = "雪\\\"\n".repeat(200);
        let reduced = bounded(&body, 300, Some(17)).unwrap();
        let lines = reduced.lines().count() - 1;
        assert!(lines > 0 && bytes(&reduced) <= 300);
        assert!(reduced.contains(&format!("offset={}", 17 + lines)));
        let very_long = format!("first{}last", "⚡".repeat(300));
        let page = bounded(&very_long, 300, Some(91)).unwrap();
        assert!(page.starts_with("first") && page.contains("Line 91") && page.ends_with("last"));
        let output = format!("failed here\n{}\nexit 42", "雪".repeat(1000));
        let log = bounded(&output, 500, None).unwrap();
        assert!(log.starts_with("failed") && log.ends_with("exit 42") && bytes(&log) <= 500);
        assert!(bounded("all", 3, None).is_none());
    }

    #[test]
    fn exact_ranges_and_changes() {
        let mut state = Compact::default();
        let path = json!({"path":"a.py"});
        let body = "def work():\n    pass\n".repeat(260);
        let out = state.present("read", &path, body.clone());
        assert!(out.contains("3 work\n") && out.len() < body.len());
        assert!(state.present("read", &path, body.clone()).contains("Same read"));
        for range in [json!({"path":"a.py","offset":1}), json!({"path":"a.py","limit":999})] {
            assert_eq!(state.present("read", &range, body.clone()), body);
        }
        let changed = "x".repeat(1200);
        assert_eq!(state.present("read", &path, changed.clone()), changed);
        assert_eq!(Compact::default().present("read", &path, changed.clone()), changed);
    }

    #[test]
    fn grep_preserves_each_location() {
        let mut state = Compact::default();
        let body = "src/module.py:10: a: b\nsrc/module.py:11: a: b\n".repeat(30);
        let out = state.present("grep", &json!({}), body.clone());
        assert_eq!(out, format!("src/module.py:\n{}", "10: a: b\n11: a: b\n".repeat(30)));
        assert_eq!(state.present("grep", &json!({"limit":100}), body.clone()), body);
    }

    #[test]
    fn preserve_exit_and_existing_log() {
        let mode = Compact { logs_only: true, ..Compact::default() };
        let body = format!("FAIL early\n{}\n\n[Showing lines 42-800 of 800. Full output: /tmp/x.log]\n\nCommand exited with code 1", "x".repeat(5000));
        assert!(mode.accepts("bash", true, &body));
        assert!(!mode.accepts("read", false, &body));
        assert!(!Compact::default().accepts("bash", true, &body));
        let short = excerpt(&body, "[Excerpt]".into());
        assert!(short.len() < 1200 && short.contains("FAIL early") && short.contains("Full output: /tmp/x.log"));
        assert!(short.ends_with("Command exited with code 1"));
    }

    #[test]
    fn recover_log() {
        let body = format!("ERROR: one\n{}\nlast", "\u{96ea}".repeat(2000));
        let out = log_summary(&body).unwrap();
        assert!(out.contains("ERROR: one") && out.ends_with("last"));
        let path = out.strip_prefix("[Excerpt. Read ").unwrap().split_once(" with offset=").unwrap().0;
        assert_eq!(std::fs::read_to_string(path).unwrap(), body);
        std::fs::remove_file(path).unwrap();
    }
}
