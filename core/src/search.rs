//! Looks through a folder the way ripgrep and fd do: what .gitignore names is left out.
use crate::agent::Control;
use crate::tools::{BYTES, Done, listed};
use crate::wall::Access;
use regex::bytes;
#[cfg(not(feature = "blood"))]
use regex::{Regex, RegexBuilder};
use std::path::{Path, PathBuf};

#[cfg(feature = "blood")]
#[path = "blood_find.rs"]
mod blood_find;
#[cfg(feature = "blood")]
use blood_find::{Matcher, compile};
#[cfg(not(feature = "blood"))]
type Matcher = Regex;

#[cfg(not(feature = "blood"))]
fn compile(pattern: &str, braces: bool, fold: bool) -> Result<Matcher, regex::Error> {
    RegexBuilder::new(&glob(pattern, braces)).case_insensitive(fold).build()
}

/// Nobody looks for something in these without naming them.
const NEVER: &[&str] = &[".git", "node_modules"];
/// Characters of one line that grep shows.
const WIDE: usize = 500;
const HUGE: u64 = 64 * 1024 * 1024;

/// A glob as a regular expression for a path with forward slashes.
#[cfg(any(not(feature = "blood"), test))]
fn glob(pattern: &str, braces: bool) -> String {
    let chars: Vec<char> = pattern.chars().collect();
    let mut out = String::from("^");
    let (mut i, mut open) = (0, 0);
    while i < chars.len() {
        let rest = &chars[i..];
        match chars[i] {
            '*' if rest.starts_with(&['*', '*', '/']) && (i == 0 || chars[i - 1] == '/') => {
                out += "(?:.*/)?";
                i += 2;
            }
            '*' if rest.starts_with(&['*', '*']) => {
                out += ".*";
                i += 1;
            }
            '*' => out += "[^/]*",
            '?' => out += "[^/]",
            '[' => match rest.iter().skip(2).position(|&c| c == ']') {
                Some(end) => {
                    let inner: String = rest[1..end + 2].iter().collect();
                    let (not, inner) = match inner.strip_prefix(['!', '^']) {
                        Some(inner) => ("^", inner),
                        None => ("", &inner[..]),
                    };
                    out += &format!("[{not}{}]", inner.replace('\\', "\\\\").replace('[', "\\[").replace("&&", "&\\&"));
                    i += end + 2;
                }
                None => out += "\\[",
            },
            '{' if braces && rest.contains(&'}') => {
                open += 1;
                out += "(?:";
            }
            '}' if open > 0 => {
                open -= 1;
                out.push(')');
            }
            ',' if open > 0 => out.push('|'),
            '\\' if i + 1 < chars.len() => {
                i += 1;
                out += &regex::escape(&chars[i].to_string());
            }
            c => out += &regex::escape(&c.to_string()),
        }
        i += 1;
    }
    out + "$"
}

/// Which files a pattern of the model means: with a slash the path, without one the name.
struct Filter {
    matcher: Matcher,
    path: bool,
    not: bool,
}
impl Filter {
    /// Like fd, small letters match any case when `smart`.
    fn new(pattern: &str, smart: bool) -> Result<Filter, String> {
        let pattern = if cfg!(windows) { pattern.replace('\\', "/") } else { pattern.into() };
        let (not, pattern) = pattern.strip_prefix('!').map_or((false, &pattern[..]), |rest| (true, rest));
        let pattern = pattern.trim_start_matches("./").trim_start_matches('/');
        let any_case = smart && !pattern.chars().any(char::is_uppercase);
        let matcher = compile(pattern, true, any_case).map_err(|e| format!("Invalid glob pattern {pattern}: {e}"))?;
        Ok(Filter { matcher, path: pattern.contains('/'), not })
    }
    fn takes(&self, path: &str) -> bool {
        let name = path.rsplit('/').next().unwrap_or(path);
        self.matcher.is_match(if self.path { path } else { name }) != self.not
    }
}

/// One line of a .gitignore.
struct Rule {
    matcher: Matcher,
    path: bool,
    keep: bool,
    folder: bool,
    /// Bytes of the paths before the folder of the .gitignore. Paths above the search have a prefix instead.
    skip: usize,
    prefix: String,
}

fn rules(folder: &Path, skip: usize, prefix: &str, out: &mut Vec<Rule>, access: Option<&Access>) {
    let file = folder.join(".gitignore");
    if access.is_some_and(|a| !a.may_read(&file)) {
        return;
    }
    let Ok(text) = std::fs::read_to_string(file) else { return };
    for line in text.lines() {
        let line = line.trim_end();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        let (keep, line) = line.strip_prefix('!').map_or((false, line), |rest| (true, rest));
        let (folder, line) = line.strip_suffix('/').map_or((false, line), |rest| (true, rest));
        let path = line.contains('/');
        // A glob ends at the name, and "dir/**" means everything in it.
        if let Ok(matcher) = compile(line.trim_start_matches('/'), false, cfg!(windows)) {
            out.push(Rule { matcher, path, keep, folder, skip, prefix: prefix.into() });
        }
    }
}

fn ignored(rules: &[Rule], path: &str, name: &str, folder: bool) -> bool {
    let last = rules.iter().rev().filter(|rule| folder || !rule.folder).find(|rule| {
        if !rule.path {
            return rule.matcher.is_match(name);
        }
        if rule.prefix.is_empty() { rule.matcher.is_match(&path[rule.skip..]) } else { rule.matcher.is_match(&format!("{}{path}", rule.prefix)) }
    });
    last.is_some_and(|rule| !rule.keep)
}

/// Only the user's document browser and completion menu walk without agent permissions.
fn walk(root: &Path, control: &Control, access: Option<&Access>, leaves: Option<&Filter>, visit: &mut dyn FnMut(&Path, &str, bool) -> bool) {
    let mut found = Vec::new();
    // Rules of the folders above count up to the root of the repository.
    if let Some(top) = root.ancestors().find(|dir| {
        let git = dir.join(".git");
        access.is_none_or(|a| a.may_read(&git)) && git.exists()
    }) {
        let above: Vec<&Path> = root.ancestors().skip(1).take_while(|dir| dir.starts_with(top)).collect();
        for dir in above.into_iter().rev() {
            let between = root.strip_prefix(dir).map(|p| p.to_string_lossy().replace('\\', "/")).unwrap_or_default();
            rules(dir, 0, &(between + "/"), &mut found, access);
        }
    }
    step(root, "", &mut found, control, access, leaves, visit);
}

fn step(dir: &Path, at: &str, found: &mut Vec<Rule>, control: &Control, access: Option<&Access>,
        leaves: Option<&Filter>, visit: &mut dyn FnMut(&Path, &str, bool) -> bool) -> bool {
    let known = found.len();
    rules(dir, at.len(), "", found, access);
    let mut entries: Vec<_> = std::fs::read_dir(dir).into_iter().flatten().flatten().map(|e| (e.file_name().to_string_lossy().into_owned(), e)).collect();
    entries.sort_by(|a, b| a.0.cmp(&b.0));
    let mut goes_on = true;
    for (name, entry) in entries {
        if control.stopped() {
            goes_on = false;
            break;
        }
        // Links are not followed, so the walk cannot run in a circle.
        let folder = entry.file_type().is_ok_and(|t| t.is_dir());
        let path = format!("{at}{name}");
        if NEVER.contains(&&name[..]) || ignored(found, &path, &name, folder) {
            continue;
        }
        // Reject nonmatching leaves before resolving their physical paths.
        // Every directory still needs an access check and may contain matches.
        if !folder && leaves.is_some_and(|f| !f.takes(&path)) {
            continue;
        }
        let full = entry.path();
        // A permitted parent may contain private subtrees or links to private files.
        // Prune before exposing names, reading data or consulting nested ignore files.
        if access.is_some_and(|a| !a.may_read(&full)) {
            continue;
        }
        goes_on = !control.stopped() && visit(&full, &path, folder)
            && (!folder || step(&full, &(path + "/"), found, control, access, leaves, visit));
        if !goes_on {
            break;
        }
    }
    found.truncate(known);
    goes_on
}

/// The Markdown files below the folder, with whole paths.
pub fn documents(root: &Path, most: usize) -> Vec<PathBuf> {
    let mut files = Vec::new();
    walk(root, &Control::default(), None, None, &mut |full, path, folder| {
        let kind = path.rsplit_once('.').map_or("", |(_, kind)| kind);
        if !folder && (kind.eq_ignore_ascii_case("md") || kind.eq_ignore_ascii_case("markdown")) {
            files.push(full.to_path_buf());
        }
        files.len() < most
    });
    files
}

/// Everything below the folder that git would not leave out, as it is and in lower case.
pub fn all(root: &Path, most: usize) -> Vec<(String, String)> {
    let mut names = Vec::new();
    walk(root, &Control::default(), None, None, &mut |_, path, folder| {
        let path = path.to_string() + if folder { "/" } else { "" };
        names.push((path.clone(), path.to_lowercase()));
        names.len() < most
    });
    names
}

pub fn find(root: &Path, pattern: &str, limit: usize, control: &Control, access: &Access) -> Result<Done, String> {
    if !root.exists() {
        return Err(format!("Path not found: {}", root.display()));
    }
    // An absolute pattern below the folder means the same as a relative one.
    let start = root.to_string_lossy().replace('\\', "/") + "/";
    let filter = Filter::new(pattern.replace('\\', "/").strip_prefix(&start).unwrap_or(pattern), true)?;
    let (mut names, mut more) = (Vec::new(), false);
    walk(root, control, Some(access), Some(&filter), &mut |_, path, folder| {
        if !folder || filter.takes(path) {
            more = names.len() == limit;
            if !more {
                names.push(path.to_string() + if folder { "/" } else { "" });
            }
        }
        !more
    });
    if control.stopped() {
        return Err("Operation aborted".into());
    }
    if names.is_empty() {
        return Ok(Done::text("No files found matching pattern"));
    }
    let notice = more.then(|| format!("{limit} results limit reached. Use limit={} for more, or refine pattern", limit * 2));
    Ok(Done::text(listed(names.into_iter(), notice.into_iter().collect())))
}

pub struct Want<'a> {
    pub pattern: &'a str,
    pub glob: Option<&'a str>,
    pub any_case: bool,
    pub literal: bool,
    pub context: usize,
    pub limit: usize,
}

struct Hits {
    lines: Vec<String>,
    bytes: usize,
    count: usize,
    more: bool,
    cut: bool,
}

pub fn grep(root: &Path, want: &Want, control: &Control, access: &Access) -> Result<Done, String> {
    if !root.exists() {
        return Err(format!("Path not found: {}", root.display()));
    }
    let pattern = if want.literal { regex::escape(want.pattern) } else { want.pattern.to_string() };
    let build = |lines: bool| bytes::RegexBuilder::new(&pattern).case_insensitive(want.any_case).multi_line(lines).crlf(lines).build();
    // The whole file first: most have no match at all, and that is quick to see.
    let (whole, one) = (build(true).map_err(|e| e.to_string())?, build(false).map_err(|e| e.to_string())?);
    let filter = want.glob.map(|glob| Filter::new(glob, false)).transpose()?;
    let mut hits = Hits { lines: Vec::new(), bytes: 0, count: 0, more: false, cut: false };
    let mut huge = 0;
    #[cfg(feature = "blood")]
    let literal = !want.any_case && want.context == 0 && !want.pattern.is_empty()
        && !want.pattern.contains(['\r', '\n']) && (want.literal || regex::escape(want.pattern) == want.pattern);
    #[cfg(feature = "blood")]
    let mut failed = None;
    let mut look = |full: &Path, name: &str| {
        if control.stopped() {
            return false;
        }
        let metadata = std::fs::metadata(full);
        if metadata.as_ref().is_ok_and(|m| m.len() > HUGE) {
            huge += 1;
            return true;
        }
        #[cfg(feature = "blood")]
        if literal && metadata.is_ok_and(|m| m.is_file() && m.len() > PAGE as u64) {
            if let Ok(file) = std::fs::File::open(full) {
                failed = scan_reader(file, name, want, &mut hits, control).err();
            }
            return failed.is_none() && !hits.more && !control.stopped();
        }
        if let Ok(data) = std::fs::read(full)
            && !data[..data.len().min(8192)].contains(&0)
        {
            #[cfg(feature = "blood")]
            if literal {
                failed = scan_literal(&data, name, want, &mut hits, control).err();
                return failed.is_none() && !hits.more && !control.stopped();
            }
            if whole.is_match(&data) {
                scan(&data, name, &one, want, &mut hits, control);
            }
        }
        !hits.more
    };
    if root.is_dir() {
        walk(root, control, Some(access), filter.as_ref(), &mut |full, path, folder| folder || look(full, path));
    } else {
        look(root, &root.file_name().unwrap_or_default().to_string_lossy());
    }
    if control.stopped() {
        return Err("Operation aborted".into());
    }
    #[cfg(feature = "blood")]
    if let Some(error) = failed {
        return Err(error.into());
    }
    let mut notices = Vec::new();
    if hits.more {
        notices.push(format!("{} matches limit reached. Use limit={} for more, or refine pattern", want.limit, want.limit.saturating_mul(2)));
    }
    if hits.cut {
        notices.push(format!("Some lines truncated to {WIDE} chars. Use read tool to see full lines"));
    }
    if huge > 0 {
        notices.push(format!("{huge} files larger than 64MB were not searched"));
    }
    if hits.count == 0 {
        return Ok(Done::text(if huge > 0 { format!("No matches found\n\n[{}]", notices.join(". ")) } else { "No matches found".into() }));
    }
    Ok(Done::text(listed(hits.lines.into_iter(), notices)))
}

impl Hits {
    fn show(&mut self, name: &str, row: usize, data: &[u8], matched: bool) {
        if self.bytes > BYTES {
            return;
        }
        let text = String::from_utf8_lossy(data.strip_suffix(b"\r").unwrap_or(data));
        let sign = if matched { ':' } else { '-' };
        let line = match text.char_indices().nth(WIDE) {
            Some((end, _)) => {
                self.cut = true;
                format!("{name}{sign}{row}{sign} {}... [truncated]", &text[..end])
            }
            None => format!("{name}{sign}{row}{sign} {text}"),
        };
        self.bytes += line.len() + 1;
        self.lines.push(line);
    }
}

/// Even a huge context needs no line index. Walk back only in the part
/// between the previous printed line and the next match.
fn scan(data: &[u8], name: &str, regex: &bytes::Regex, want: &Want, hits: &mut Hits, control: &Control) {
    let (mut start, mut shown, mut after) = (0, 0, 0);
    for (i, raw) in data.split_inclusive(|&b| b == b'\n').enumerate() {
        if i % 1024 == 0 && control.stopped() {
            return;
        }
        let line = raw.strip_suffix(b"\n").unwrap_or(raw);
        let matched = !hits.more && regex.is_match(line.strip_suffix(b"\r").unwrap_or(line));
        if matched && hits.count < want.limit {
            hits.count += 1;
            if want.context != 0 && hits.bytes <= BYTES {
                let mut begin = start;
                let mut n = 0;
                while begin > shown && n < want.context {
                    begin = data[shown..begin - 1].iter().rposition(|&b| b == b'\n').map_or(shown, |p| shown + p + 1);
                    n += 1;
                }
                for (j, prev) in data[begin..start].split_inclusive(|&b| b == b'\n').enumerate() {
                    if hits.bytes > BYTES {
                        break;
                    }
                    hits.show(name, i + 1 - n + j, &prev[..prev.len() - 1], false);
                }
            }
            hits.show(name, i + 1, line, true);
            after = want.context;
            shown = start + raw.len();
        } else {
            // A match past the limit is still ordinary trailing context.
            hits.more |= matched;
            if after != 0 {
                hits.show(name, i + 1, line, false);
                after -= 1;
                shown = start + raw.len();
            }
            if hits.more && (after == 0 || hits.bytes > BYTES) {
                break;
            }
        }
        start += raw.len();
    }
}

#[cfg(feature = "blood")]
fn scan_literal(data: &[u8], name: &str, want: &Want, hits: &mut Hits, control: &Control) -> Result<(), &'static str> {
    scan_page(data, 0, name, want, hits, control)
}

#[cfg(feature = "blood")]
const PAGE: usize = 512 * 1024;

#[cfg(feature = "blood")]
fn scan_reader(mut reader: impl std::io::Read, name: &str, want: &Want, hits: &mut Hits, control: &Control) -> Result<(), &'static str> {
    use std::io::Read;
    let before = (hits.lines.len(), hits.bytes, hits.count, hits.more, hits.cut);
    let mut buf = Vec::with_capacity(PAGE);
    let (mut total, mut line) = (0, 0);
    while !hits.more && !control.stopped() {
        let carry = buf.len();
        let limit = (HUGE + 1 - total).min(PAGE as u64);
        // read_to_end on Take fills even when Read returns short blocks.
        // Restore earlier files if this file fails or grows beyond the cap.
        buf.reserve(limit as usize);
        let read = reader.by_ref().take(limit).read_to_end(&mut buf);
        let Some(n) = read.ok().filter(|&n| n as u64 <= HUGE - total) else {
            hits.lines.truncate(before.0);
            (hits.bytes, hits.count, hits.more, hits.cut) = (before.1, before.2, before.3, before.4);
            break;
        };
        let eof = (n as u64) < limit;
        let Some((end, breaks)) = crate::blood::literal_page(&buf[carry..], total == 0, eof)? else { break };
        total += n as u64;
        if end != 0 || eof {
            let used = carry + end;
            scan_page(&buf[..used], line, name, want, hits, control)?;
            if eof || hits.more { break; }
            line += breaks;
            buf.copy_within(used.., 0);
            buf.truncate(n - end);
        }
    }
    Ok(())
}

#[cfg(feature = "blood")]
fn scan_page(data: &[u8], mut line: usize, name: &str, want: &Want, hits: &mut Hits, control: &Control) -> Result<(), &'static str> {
    let mut rows = [[0u64; 3]; 128];
    let mut start = 0;
    while start < data.len() && !control.stopped() {
        // One extra result distinguishes an exact fit from a truncated answer.
        let cap = (want.limit - hits.count).saturating_add(1).min(rows.len());
        let buf = &data[start..];
        let n = crate::blood::literal_batch(buf, want.pattern.as_bytes(), &mut rows[..cap])?;
        let base = line;
        for &[number, begin, end] in &rows[..n] {
            if hits.count == want.limit {
                hits.more = true;
                return Ok(());
            }
            let text = buf.get(begin as usize..end as usize).ok_or("Invalid Blood search range")?;
            line = base + number as usize;
            hits.count += 1;
            hits.show(name, line, text, true);
        }
        if n < cap {
            break;
        }
        start += rows[n - 1][2] as usize + 1;
    }
    Ok(())
}

#[cfg(all(test, feature = "blood"))]
#[path = "blood_grep_tests.rs"]
mod blood_grep_tests;

#[cfg(test)]
mod tests {
    use super::*;

    fn empty() -> Hits {
        Hits { lines: vec![], bytes: 0, count: 0, more: false, cut: false }
    }

    // The unbounded implementation is useful as an independent oracle on small fixtures.
    fn reference(data: &[u8], re: &bytes::Regex, want: &Want) -> Hits {
        let lines: Vec<_> = data.split_inclusive(|&b| b == b'\n').map(|s| s.strip_suffix(b"\n").unwrap_or(s)).collect();
        let found: Vec<_> = (0..lines.len()).filter(|&i| re.is_match(lines[i].strip_suffix(b"\r").unwrap_or(lines[i]))).collect();
        let mut out = empty();
        let mut shown = 0;
        out.more = found.len() > want.limit;
        for (n, &at) in found.iter().take(want.limit).enumerate() {
            out.count += 1;
            let next = found.get(n + 1).filter(|_| out.count < want.limit).copied().unwrap_or(lines.len());
            let end = at.saturating_add(want.context).saturating_add(1).min(next);
            for i in at.saturating_sub(want.context).max(shown)..end {
                if out.bytes > BYTES { break; }
                out.show("test", i + 1, lines[i], i == at);
                shown = i + 1;
            }
        }
        out
    }

    fn same(a: &Hits, b: &Hits) {
        assert_eq!(a.lines, b.lines);
        assert_eq!((a.bytes, a.count, a.more, a.cut), (b.bytes, b.count, b.more, b.cut));
    }

    #[test]
    fn scan_matches_reference() {
        let control = Control::default();
        let data = ["ЖЖЖ\r\n\nЖ\nskip\n", "ж\n\n\n\nЖЖЖx\n", "Ж\r\nЖ\r\nЖ"].concat().repeat(85);
        let mut broken = vec![0xff, 10, 13, 10];
        broken.extend_from_slice("Ж".repeat(1600).as_bytes());
        broken.extend_from_slice(b"\nZ\n\n");
        let many = "Z".repeat(570) + "\n";
        let long = many.repeat(300);
        for pattern in ["Ж", "Z", "^$", "x$", ".+", "skip", "ЖЖ", "no"] {
            let re = bytes::Regex::new(pattern).unwrap();
            for bytes in [data.as_bytes(), &broken, long.as_bytes(), b"", b"\n", b"Z\n\nZ\r"] {
                for limit in [1, 2, 100, 127, 128, 129, usize::MAX] {
                    for context in [0, 1, 3, usize::MAX] {
                        let w = Want { pattern, glob: None, any_case: false, literal: false, limit, context };
                        let expected = reference(bytes, &re, &w);
                        let mut out = empty();
                        scan(bytes, "test", &re, &w, &mut out, &control);
                        same(&expected, &out);
                        #[cfg(feature = "blood")]
                        if context == 0 && regex::escape(pattern) == pattern {
                            let mut other = empty();
                            scan_literal(bytes, "test", &w, &mut other, &control).unwrap();
                            same(&expected, &other);
                        }
                    }
                }
            }
        }
    }

    #[cfg(feature = "blood")]
    #[test]
    #[ignore = "release benchmark, set ZARYA_SEARCH_LOG to the Blood 50 MB fixture"]
    fn search_speed() {
        let data = std::fs::read(std::env::var_os("ZARYA_SEARCH_LOG").unwrap()).unwrap();
        let control = Control::default();
        for pattern in ["ERROR", "NEEDLE_A", "svc-(0[0-9]|1[0-5]).*ms=[89][0-9]{2}"] {
            let re = bytes::Regex::new(pattern).unwrap();
            for limit in [100, usize::MAX] {
                let w = Want { pattern, glob: None, any_case: false, literal: false, limit, context: 0 };
                let expected = reference(&data, &re, &w);
                let trials = if regex::escape(pattern) == pattern { 3 } else { 2 };
                let mut ms = vec![vec![]; trials];
                for run in 0..15 {
                    for k in 0..trials {
                        let arm = (run + k) % trials;
                        let mut out = empty();
                        let begin = std::time::Instant::now();
                        match arm {
                            0 => out = reference(&data, &re, &w),
                            1 => scan(&data, "test", &re, &w, &mut out, &control),
                            _ => scan_literal(&data, "test", &w, &mut out, &control).unwrap(),
                        }
                        let elapsed = begin.elapsed().as_secs_f64() * 1000.0;
                        same(&expected, &out);
                        if run >= 3 { ms[arm].push(elapsed); }
                    }
                }
                let medians: Vec<_> = ms.iter_mut().map(|times| {
                    times.sort_by(f64::total_cmp);
                    (times[5] + times[6]) * 0.5
                }).collect();
                eprintln!("{pattern} {limit}: old / streaming / optional Blood {medians:.3?} ms");
            }
        }
    }

    #[test]
    fn globs() {
        let takes = |pattern: &str, path: &str| Filter::new(pattern, true).unwrap().takes(path);
        for (pattern, yes, no) in [
            ("*.py", "src/deep/c.PY", "a.pyc"),
            ("**/b.py", "src/b.py", "src/bb.py"),
            ("**/b.py", "b.py", "b.pyx"),
            ("src/**/*.ts", "src/deep/d.ts", "lib/src/d.ts"),
            ("src/**/*.ts", "src/d.ts", "src/d.js"),
            ("src/*.ts", "src/d.ts", "src/deep/d.ts"),
            ("*.{toml,md}", ".cfg/f.toml", "f.txt"),
            ("[a-c]?.txt", "b1.txt", "d1.txt"),
            ("[!a].x", "b.x", "a.x"),
            ("Make*", "Makefile", "makefile"),
            ("src/**", "src/a/b", "src"),
            ("a+b(1).txt", "a+b(1).txt", "aab1.txt"),
        ] {
            assert!(takes(pattern, yes), "{pattern} {yes}");
            assert!(!takes(pattern, no), "{pattern} {no}");
        }
    }

    #[test]
    fn nested_find_honors_ignore_boundaries_and_cancellation() {
        let root = std::env::temp_dir().join(format!("zarya-find-{}", std::process::id()));
        std::fs::create_dir(&root).unwrap();
        std::fs::create_dir(root.join(".git")).unwrap();
        for (path, data) in [
            (".gitignore", "src/**/generated.rs\r\n*.tmp\r\n"),
            ("src/.gitignore", "!save.tmp\n/skip/\n"),
            ("src/hidden/private.rs", "match"),
            ("src/skip/file.rs", "match"),
            ("src/deep/generated.rs", "match"),
            ("src/deep/private.RS", "match"),
            ("src/deep/Заря.RS", "match"),
            ("src/deep/save.tmp", "visible"),
            ("src/deep/discard.tmp", "ignored"),
            ("src/deep/.gitignore", "*.RS\n"),
        ] {
            let path = root.join(path);
            std::fs::create_dir_all(path.parent().unwrap()).unwrap();
            std::fs::write(path, data).unwrap();
        }
        let src = root.join("src");
        let mut access = Access::new(&root, &[], &[], None, false);
        access.protect_store(&src.join("hidden")).unwrap();
        // The glob also accepts this private file and an alias into a private subtree.
        access.protect_store(&src.join("deep/private.RS")).unwrap();
        #[cfg(unix)]
        std::os::unix::fs::symlink("hidden/private.rs", src.join("alias.RS")).unwrap();
        #[cfg(windows)]
        {
            let link = std::process::Command::new("cmd").current_dir(&src)
                .args(["/d", "/c", "mklink", "/J", "alias.RS", "hidden"]).output().unwrap();
            assert!(link.status.success(), "{link:?}");
        }
        // A private ignore file may neither remove a result nor be listed.
        access.protect_store(&src.join("deep/.gitignore")).unwrap();
        let control = Control::default();
        let query = |pattern| find(&src, pattern, 50, &control, &access).map(|d| d.text);
        assert_eq!(query("**/*.rs").unwrap(), "deep/Заря.RS");
        assert_eq!(query("*.tmp").unwrap(), "deep/save.tmp");
        assert_eq!(query("!.gitignore").unwrap(), "deep/\ndeep/save.tmp\ndeep/Заря.RS");
        assert_eq!(query("**/.gitignore").unwrap(), ".gitignore");
        let want = Want { pattern: "match", glob: Some("**/*.RS"), any_case: false, literal: true, context: 0, limit: 1 };
        assert_eq!(grep(&src, &want, &control, &access).unwrap().text, "deep/Заря.RS:1: match");
        let want = Want { limit: 10, ..want };
        assert_eq!(grep(&src, &want, &control, &access).unwrap().text, "deep/Заря.RS:1: match");
        control.stop();
        assert_eq!(query("*").unwrap_err(), "Operation aborted");
        assert_eq!(query("*.absent").unwrap_err(), "Operation aborted");
        assert!(grep(&src, &want, &control, &access).is_err_and(|e| e == "Operation aborted"));
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn looks_like_ripgrep() {
        let root = std::env::temp_dir().join(format!("zarya-search-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        for (path, text) in [
            ("a.py", "import os\nprint('Hello')\r\nend\n"),
            ("src/b.py", "x = 1\nhello = 2\ny = 3\nz = 4\nhello()\n"),
            ("src/deep/d.ts", "const hello = 1"),
            ("src/.gitignore", "/deep/skip.txt\n*.tmp\n!keep.tmp\n"),
            ("src/deep/skip.txt", "hello"),
            ("src/deep/x.tmp", "hello"),
            ("src/deep/keep.tmp", "hello"),
            ("out/e.py", "hello"),
            ("node_modules/x/g.py", "hello"),
            (".cfg/f.toml", "a = 1"),
            (".gitignore", "out/\n# note\n"),
            ("bin", "hello\0hello"),
        ] {
            let path = root.join(path);
            std::fs::create_dir_all(path.parent().unwrap()).unwrap();
            std::fs::write(path, text).unwrap();
        }
        let control = Control::default();
        let access = Access::new(&root, &[], &[], None, false);
        let find_ = |dir: &str, pattern: &str, limit| find(&root.join(dir), pattern, limit, &control, &access).unwrap().text;
        assert_eq!(find_("", "*.py", 1000), "a.py\nsrc/b.py");
        assert_eq!(find_("", "deep", 1000), "src/deep/");
        assert_eq!(find_("", "*.{toml,ts}", 1000), ".cfg/f.toml\nsrc/deep/d.ts");
        assert_eq!(find_("src", "*", 1000), ".gitignore\nb.py\ndeep/\ndeep/d.ts\ndeep/keep.tmp");
        assert_eq!(find_("", "*.py", 1), "a.py\n\n[1 results limit reached. Use limit=2 for more, or refine pattern]");
        assert_eq!(find_("", "*.zig", 9), "No files found matching pattern");
        assert!(find(&root.join("no"), "*", 9, &control, &access).is_err_and(|e| e.starts_with("Path not found: ")));

        let base = Want { pattern: "hello", glob: None, any_case: false, literal: false, context: 0, limit: 100 };
        let grep_ = |want: Want| grep(&root, &want, &control, &access).map_or_else(|e| e, |d| d.text);
        assert_eq!(grep_(Want { ..base }), "src/b.py:2: hello = 2\nsrc/b.py:5: hello()\nsrc/deep/d.ts:1: const hello = 1\nsrc/deep/keep.tmp:1: hello");
        assert_eq!(grep_(Want { any_case: true, glob: Some("*.py"), ..base }), "a.py:2: print('Hello')\nsrc/b.py:2: hello = 2\nsrc/b.py:5: hello()");
        assert_eq!(grep_(Want { glob: Some("src/*.py"), context: 1, ..base }), "src/b.py-1- x = 1\nsrc/b.py:2: hello = 2\nsrc/b.py-3- y = 3\nsrc/b.py-4- z = 4\nsrc/b.py:5: hello()");
        assert_eq!(grep_(Want { pattern: "hello()", literal: true, ..base }), "src/b.py:5: hello()");
        assert_eq!(grep_(Want { pattern: "'\\)$", ..base }), "a.py:2: print('Hello')");
        assert_eq!(grep_(Want { limit: 1, context: 1, ..base }), "src/b.py-1- x = 1\nsrc/b.py:2: hello = 2\nsrc/b.py-3- y = 3\n\n[1 matches limit reached. Use limit=2 for more, or refine pattern]");
        assert_eq!(grep_(Want { pattern: "nothing", ..base }), "No matches found");
        assert!(grep_(Want { pattern: "(", ..base }).contains("unclosed group"));
        assert_eq!(grep(&root.join("src/b.py"), &Want { pattern: "z", ..base }, &control, &access).unwrap().text, "b.py:4: z = 4");
        std::fs::remove_dir_all(root).unwrap();
    }
}
