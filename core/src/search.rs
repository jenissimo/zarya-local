//! Looks through a folder the way ripgrep and fd do: what .gitignore names is left out.
use crate::agent::Control;
use crate::tools::{BYTES, Done, listed};
use crate::wall::Access;
use regex::bytes;
use regex::{Regex, RegexBuilder};
use std::path::{Path, PathBuf};

/// Nobody looks for something in these without naming them.
const NEVER: &[&str] = &[".git", "node_modules"];
/// Characters of one line that grep shows.
const WIDE: usize = 500;
const HUGE: u64 = 64 * 1024 * 1024;

/// A glob as a regular expression for a path with forward slashes.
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
    regex: Regex,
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
        let regex = RegexBuilder::new(&glob(pattern, true)).case_insensitive(any_case).build().map_err(|e| format!("Invalid glob pattern {pattern}: {e}"))?;
        Ok(Filter { regex, path: pattern.contains('/'), not })
    }
    fn takes(&self, path: &str) -> bool {
        let name = path.rsplit('/').next().unwrap_or(path);
        self.regex.is_match(if self.path { path } else { name }) != self.not
    }
}

/// One line of a .gitignore.
struct Rule {
    regex: Regex,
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
        if let Ok(regex) = RegexBuilder::new(&glob(line.trim_start_matches('/'), false)).case_insensitive(cfg!(windows)).build() {
            out.push(Rule { regex, path, keep, folder, skip, prefix: prefix.into() });
        }
    }
}

fn ignored(rules: &[Rule], path: &str, name: &str, folder: bool) -> bool {
    let last = rules.iter().rev().filter(|rule| folder || !rule.folder).find(|rule| {
        if !rule.path {
            return rule.regex.is_match(name);
        }
        if rule.prefix.is_empty() { rule.regex.is_match(&path[rule.skip..]) } else { rule.regex.is_match(&format!("{}{path}", rule.prefix)) }
    });
    last.is_some_and(|rule| !rule.keep)
}

/// Only the user's document browser and completion menu walk without agent permissions.
fn walk(root: &Path, control: &Control, access: Option<&Access>, visit: &mut dyn FnMut(&Path, &str, bool) -> bool) {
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
    step(root, "", &mut found, control, access, visit);
}

fn step(dir: &Path, at: &str, found: &mut Vec<Rule>, control: &Control, access: Option<&Access>, visit: &mut dyn FnMut(&Path, &str, bool) -> bool) -> bool {
    let known = found.len();
    rules(dir, at.len(), "", found, access);
    let mut entries: Vec<_> = std::fs::read_dir(dir).into_iter().flatten().flatten().map(|e| (e.file_name().to_string_lossy().into_owned(), e)).collect();
    entries.sort_by(|a, b| a.0.cmp(&b.0));
    let mut goes_on = true;
    for (name, entry) in entries {
        // Links are not followed, so the walk cannot run in a circle.
        let folder = entry.file_type().is_ok_and(|t| t.is_dir());
        let path = format!("{at}{name}");
        if NEVER.contains(&&name[..]) || ignored(found, &path, &name, folder) {
            continue;
        }
        let full = entry.path();
        // A permitted parent may contain private subtrees or links to private files.
        // Prune before exposing names, reading data or consulting nested ignore files.
        if access.is_some_and(|a| !a.may_read(&full)) {
            continue;
        }
        goes_on = !control.stopped() && visit(&full, &path, folder) && (!folder || step(&full, &(path + "/"), found, control, access, visit));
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
    walk(root, &Control::default(), None, &mut |full, path, folder| {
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
    walk(root, &Control::default(), None, &mut |_, path, folder| {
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
    walk(root, control, Some(access), &mut |_, path, folder| {
        if filter.takes(path) {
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
    let mut look = |full: &Path, name: &str| {
        if std::fs::metadata(full).is_ok_and(|m| m.len() > HUGE) {
            huge += 1;
            return true;
        }
        if let Ok(data) = std::fs::read(full)
            && !data[..data.len().min(8192)].contains(&0)
            && whole.is_match(&data)
        {
            scan(&data, name, &one, want, &mut hits);
        }
        !hits.more
    };
    if root.is_dir() {
        walk(root, control, Some(access), &mut |full, path, folder| folder || filter.as_ref().is_some_and(|f| !f.takes(path)) || look(full, path));
    } else {
        look(root, &root.file_name().unwrap_or_default().to_string_lossy());
    }
    if control.stopped() {
        return Err("Operation aborted".into());
    }
    let mut notices = Vec::new();
    if hits.more {
        notices.push(format!("{} matches limit reached. Use limit={} for more, or refine pattern", want.limit, want.limit * 2));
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

fn scan(data: &[u8], name: &str, regex: &bytes::Regex, want: &Want, hits: &mut Hits) {
    let lines: Vec<&[u8]> = data.split_inclusive(|&b| b == b'\n').map(|l| l.strip_suffix(b"\n").unwrap_or(l)).map(|l| l.strip_suffix(b"\r").unwrap_or(l)).collect();
    let found: Vec<usize> = (0..lines.len()).filter(|&i| regex.is_match(lines[i])).collect();
    let mut shown = 0;
    for (n, &at) in found.iter().enumerate() {
        if hits.count == want.limit {
            hits.more = true;
            return;
        }
        hits.count += 1;
        let next = found.get(n + 1).copied().filter(|_| hits.count < want.limit).unwrap_or(usize::MAX);
        for i in at.saturating_sub(want.context).max(shown)..(at + want.context + 1).min(lines.len()).min(next) {
            // Beyond the limit of bytes nothing is shown, so nothing has to be kept.
            if hits.bytes > BYTES {
                break;
            }
            let text = String::from_utf8_lossy(lines[i]);
            let sign = if i == at { ':' } else { '-' };
            let line = match text.char_indices().nth(WIDE) {
                Some((end, _)) => {
                    hits.cut = true;
                    format!("{name}{sign}{}{sign} {}... [truncated]", i + 1, &text[..end])
                }
                None => format!("{name}{sign}{}{sign} {text}", i + 1),
            };
            hits.bytes += line.len() + 1;
            hits.lines.push(line);
            shown = i + 1;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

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
