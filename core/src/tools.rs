//! Files for the model. The answers are the ones Muse knows from Pi, word for word.
use crate::agent::Control;
use crate::search;
use crate::wall::Access;
use serde_json::Value;
use std::cell::RefCell;
use std::collections::HashMap;
use std::fs::{File, OpenOptions};
use std::hash::{DefaultHasher, Hasher};
use std::io::{BufRead, BufReader, Read, Seek, Write};
use std::path::{Component, Path, PathBuf};

/// What one answer may hold.
pub const LINES: usize = 2000;
pub const BYTES: usize = 50 * 1024;
const PICTURE: u64 = 8 * 1024 * 1024;

#[derive(Default)]
pub struct Done {
    pub text: String,
    pub bad: bool,
    /// What the user sees instead of the text. Lines that begin with + or - are changes.
    pub view: Option<String>,
    /// A picture as a data: address.
    pub image: Option<String>,
}
impl Done {
    pub fn text(text: impl Into<String>) -> Done {
        Done { text: text.into(), ..Done::default() }
    }
    pub fn bad(text: String) -> Done {
        Done { bad: true, ..Done::text(text) }
    }
}

pub fn size(bytes: usize) -> String {
    match bytes {
        0..1024 => format!("{bytes}B"),
        1024..0x10_0000 => format!("{:.1}KB", bytes as f64 / 1024.0),
        _ => format!("{:.1}MB", bytes as f64 / 1048576.0),
    }
}

pub fn text<'a>(args: &'a Value, tool: &str, name: &str) -> Result<&'a str, String> {
    args[name].as_str().ok_or_else(|| format!("{tool} needs the argument \"{name}\", a string."))
}
/// Models like to send numbers as strings.
pub fn number(args: &Value, name: &str) -> Option<f64> {
    args[name].as_f64().or_else(|| args[name].as_str()?.trim().parse().ok())
}
pub fn flag(args: &Value, name: &str) -> bool {
    args[name].as_bool().unwrap_or(args[name] == "true")
}
fn count(args: &Value, name: &str, usual: usize) -> usize {
    number(args, name).map_or(usual, |n| n.max(1.0) as usize)
}

/// A path as the model writes it: also ~, and on Windows the names Git Bash uses.
pub fn place(cwd: &Path, temp: &Path, path: &str) -> PathBuf {
    let path: String = path.trim().trim_start_matches('@').chars().map(|c| if matches!(c, '\u{a0}' | '\u{2000}'..='\u{200a}' | '\u{202f}' | '\u{3000}') { ' ' } else { c }).collect();
    let home = || std::env::var_os(if cfg!(windows) { "USERPROFILE" } else { "HOME" }).map(PathBuf::from).unwrap_or_default();
    let full = if path == "~" {
        home()
    } else if let Some(rest) = path.strip_prefix("~/").or_else(|| path.strip_prefix("~\\")) {
        home().join(rest)
    } else if cfg!(windows) && path.starts_with('/') {
        let mut parts = path[1..].splitn(2, '/');
        let (first, rest) = (parts.next().unwrap_or(""), parts.next().unwrap_or(""));
        if first.len() == 1 && first.as_bytes()[0].is_ascii_alphabetic() {
            PathBuf::from(format!("{}:\\{rest}", first.to_uppercase()))
        } else if first == "tmp" {
            temp.join(rest)
        } else {
            cwd.join(&path)
        }
    } else {
        cwd.join(&path)
    };
    let mut out = PathBuf::new();
    for part in full.components() {
        match part {
            Component::CurDir => {}
            Component::ParentDir => drop(out.pop()),
            part => out.push(part),
        }
    }
    out
}

fn why(error: std::io::Error, path: &Path, what: &str) -> String {
    match error.kind() {
        std::io::ErrorKind::NotFound => format!("ENOENT: no such file or directory, {what} '{}'", path.display()),
        std::io::ErrorKind::PermissionDenied => format!("EACCES: permission denied, {what} '{}'", path.display()),
        _ => format!("{error}, {what} '{}'", path.display()),
    }
}

/// Everything that only looks at files or changes them. Commands are in shell.rs.
pub fn run(name: &str, args: &Value, cwd: &Path, access: &Access, control: &Control) -> Result<Done, String> {
    run_checked(name, args, cwd, access, control, None)
}

type BeforeReplace<'a> = Option<&'a dyn Fn(&Path) -> Result<(), String>>;

pub fn run_checked(name: &str, args: &Value, cwd: &Path, access: &Access, control: &Control, check: BeforeReplace<'_>) -> Result<Done, String> {
    let needed = matches!(name, "read" | "write" | "edit");
    let given = if needed { text(args, name, "path")? } else { args["path"].as_str().filter(|p| !p.is_empty()).unwrap_or(".") };
    let path = place(cwd, &access.temp(), given);
    if !access.may_read(&path) {
        return Err(format!("{} holds keys and is closed for the agent. Ask the user to do this step.", path.display()));
    }
    if matches!(name, "write" | "edit") && !access.may_change(&path) {
        return Err(access.refusal(&path));
    }
    match name {
        "read" => read(&path, given, number(args, "offset"), number(args, "limit")),
        "write" => write(&path, given, text(args, name, "content")?, check),
        "edit" => edit(&path, given, args, check),
        "ls" => ls(&path, count(args, "limit", 500), access),
        "find" => search::find(&path, text(args, name, "pattern")?, count(args, "limit", 1000), control, access),
        "grep" => {
            let want = search::Want {
                pattern: text(args, name, "pattern")?,
                glob: args["glob"].as_str(),
                any_case: flag(args, "ignoreCase"),
                literal: flag(args, "literal"),
                context: number(args, "context").unwrap_or(0.0).max(0.0) as usize,
                limit: count(args, "limit", 100),
            };
            search::grep(&path, &want, control, access)
        }
        _ => Err(format!("Tool {name} not found")),
    }
}

fn picture(head: &[u8]) -> Option<&'static str> {
    match head {
        [0x89, b'P', b'N', b'G', ..] => Some("image/png"),
        [0xff, 0xd8, 0xff, ..] => Some("image/jpeg"),
        [b'G', b'I', b'F', b'8', ..] => Some("image/gif"),
        [b'R', b'I', b'F', b'F', _, _, _, _, b'W', b'E', b'B', b'P', ..] => Some("image/webp"),
        [b'B', b'M', _, _, _, _, 0, 0, 0, 0, ..] => Some("image/bmp"),
        _ => None,
    }
}

fn base64(data: &[u8]) -> String {
    const SIGNS: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::with_capacity(data.len().div_ceil(3) * 4);
    for three in data.chunks(3) {
        let bits = (three[0] as u32) << 16 | (*three.get(1).unwrap_or(&0) as u32) << 8 | *three.get(2).unwrap_or(&0) as u32;
        for i in 0..4 {
            out.push(if i <= three.len() { SIGNS[(bits >> (18 - 6 * i) & 63) as usize] as char } else { '=' });
        }
    }
    out
}

// The worker owns a thread for its lifetime. Keep just a fingerprint of the
// text seen by read, without adding a version field to the model's protocol.
thread_local! {
    static READS: RefCell<HashMap<PathBuf, u64>> = RefCell::new(HashMap::new());
}

fn fingerprint(data: &[u8]) -> u64 {
    let mut hash = DefaultHasher::new();
    for line in data.split_inclusive(|b| *b == b'\n') {
        hash.write(line);
    }
    hash.finish()
}

pub(crate) fn saw_current(path: &Path) -> bool {
    let Some(known) = READS.with_borrow(|reads| reads.get(&crate::wall::real(path)).copied()) else { return false };
    std::fs::read(path).is_ok_and(|now| known == fingerprint(&now))
}

fn updated(path: &Path, data: &[u8]) {
    READS.with_borrow_mut(|reads| {
        if let Some(last) = reads.get_mut(&crate::wall::real(path)) {
            *last = fingerprint(data);
        }
    });
}

fn read(path: &Path, name: &str, offset: Option<f64>, limit: Option<f64>) -> Result<Done, String> {
    if path.is_dir() {
        return Err("EISDIR: illegal operation on a directory, read. Use ls to see what is in it.".into());
    }
    let file = File::open(path).map_err(|e| why(e, path, "access"))?;
    let bytes = file.metadata().map_or(0, |m| m.len());
    let mut reader = BufReader::with_capacity(1 << 16, file);
    let head = reader.fill_buf().map_err(|e| why(e, path, "read"))?;
    if let Some(kind) = picture(head) {
        if bytes > PICTURE {
            return Ok(Done::text(format!("Read image file [{kind}]\nThe image was left out: it has {}, the limit is 8MB. Make a smaller copy and read that.", size(bytes as usize))));
        }
        let mut data = Vec::new();
        reader.read_to_end(&mut data).map_err(|e| why(e, path, "read"))?;
        return Ok(Done { image: Some(format!("data:{kind};base64,{}", base64(&data))), ..Done::text(format!("Read image file [{kind}]")) });
    }
    if head[..head.len().min(8192)].contains(&0) {
        return Ok(Done::text(format!("[Binary file, {}. Look into it with bash: file, xxd, strings.]", size(bytes as usize))));
    }

    let from = offset.map_or(0, |n| n.max(1.0) as usize - 1);
    let to = limit.map_or(usize::MAX, |n| from.saturating_add(n.max(0.0) as usize));
    // Lines as text.split("\n") counts them: a line break at the end begins one more, empty line.
    let (mut total, mut taken, mut held, mut ends_empty) = (0, 0, 0, false);
    let mut first = 0;
    let mut shown: Vec<String> = Vec::new();
    let mut line = Vec::new();
    let mut hash = DefaultHasher::new();
    loop {
        line.clear();
        let n = reader.read_until(b'\n', &mut line).map_err(|e| why(e, path, "read"))?;
        if n > 0 {
            hash.write(&line);
        }
        let more = line.last() == Some(&b'\n');
        if (from..to).contains(&total) {
            let end = line.len() - more as usize;
            let end = end - (more && line[..end].last() == Some(&b'\r')) as usize;
            if taken == 0 {
                first = end;
            }
            if held <= BYTES && shown.len() <= LINES {
                shown.push(String::from_utf8_lossy(&line[..end]).into_owned());
            }
            held += end + 1;
            taken += 1;
            ends_empty = end == 0;
        }
        total += 1;
        if n == 0 || !more {
            break;
        }
    }
    if from >= total {
        return Err(format!("Offset {} is beyond end of file ({total} lines total)", from + 1));
    }
    READS.with_borrow_mut(|reads| reads.insert(crate::wall::real(path), hash.finish()));
    if first > BYTES {
        let at = from + 1;
        return Ok(Done::text(format!("[Line {at} is {}, exceeds 50.0KB limit. Use bash: sed -n '{at}p' {name} | head -c {BYTES}]", size(first))));
    }
    if taken - (ends_empty as usize) > LINES || held.saturating_sub(1) > BYTES {
        let (mut fit, mut room) = (0, 0);
        while fit < shown.len().min(LINES) && room + shown[fit].len() + (fit > 0) as usize <= BYTES {
            room += shown[fit].len() + (fit > 0) as usize;
            fit += 1;
        }
        let limit = if fit < LINES { " (50.0KB limit)" } else { "" };
        return Ok(Done::text(format!("{}\n\n[Showing lines {}-{} of {total}{limit}. Use offset={} to continue.]", shown[..fit].join("\n"), from + 1, from + fit, from + fit + 1)));
    }
    let mut out = shown.join("\n");
    if from + taken < total {
        out += &format!("\n\n[{} more lines in file. Use offset={} to continue.]", total - from - taken, from + taken + 1);
    }
    Ok(Done::text(out))
}

fn write(path: &Path, name: &str, content: &str, check: BeforeReplace<'_>) -> Result<Done, String> {
    if let Some(verify) = check { verify(path)?; }
    if let Some(folder) = path.parent() {
        std::fs::create_dir_all(folder).map_err(|e| why(e, folder, "mkdir"))?;
    }
    if content.is_empty() {
        // Create an empty file if absent. An existing one is never truncated
        // even if another writer arrives between opening and checking it.
        let file = OpenOptions::new().write(true).create(true).truncate(false).open(path).map_err(|e| why(e, path, "open"))?;
        if file.metadata().map_err(|e| why(e, path, "stat"))?.len() > 0 {
            return Err(format!("Refusing to empty {name} with write. To remove text, use edit with the exact oldText."));
        }
    } else if let Some(verify) = check {
        // The content captured on entry must still be the content on the
        // handle being written. A concurrent creation must not be truncated.
        match std::fs::read(path) {
            Ok(old) => {
                if READS.with_borrow(|reads| reads.get(&crate::wall::real(path)).is_some_and(|last| *last != fingerprint(&old))) {
                    return Err(conflict(name));
                }
                verify(path)?;
                replace_if_current(path, name, &old, content.as_bytes())?;
            }
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => {
                verify(path)?;
                let mut file = OpenOptions::new().write(true).create_new(true).open(path).map_err(|e| why(e, path, "create"))?;
                file.write_all(content.as_bytes()).map_err(|e| why(e, path, "write"))?;
            }
            Err(e) => return Err(why(e, path, "read")),
        }
    } else {
        std::fs::write(path, content).map_err(|e| why(e, path, "open"))?;
    }
    updated(path, content.as_bytes());
    Ok(Done { view: Some(content.into()), ..Done::text(format!("Successfully wrote to {name}")) })
}

fn ls(path: &Path, limit: usize, access: &Access) -> Result<Done, String> {
    if !path.exists() {
        return Err(format!("Path not found: {}", path.display()));
    }
    if !path.is_dir() {
        return Err(format!("Not a directory: {}", path.display()));
    }
    let entries = std::fs::read_dir(path).map_err(|e| format!("Cannot read directory: {e}"))?;
    let mut names: Vec<(String, String)> = entries
        .flatten()
        .filter(|entry| access.may_read(&entry.path()))
        .map(|entry| {
            let name = entry.file_name().to_string_lossy().into_owned();
            (name.to_lowercase(), name + if entry.path().is_dir() { "/" } else { "" })
        })
        .collect();
    names.sort();
    if names.is_empty() {
        return Ok(Done::text("(empty directory)"));
    }
    let more = names.len() > limit;
    let notice = more.then(|| format!("{limit} entries limit reached. Use limit={} for more", limit * 2));
    Ok(Done::text(listed(names.into_iter().take(limit).map(|(_, name)| name), notice.into_iter().collect())))
}

/// Lines up to the limit of bytes, and in brackets what was left out.
pub fn listed(lines: impl Iterator<Item = String>, mut notices: Vec<String>) -> String {
    let mut out = String::new();
    for line in lines {
        if out.len() + line.len() + 1 > BYTES {
            notices.push("50.0KB limit reached".into());
            break;
        }
        if !out.is_empty() {
            out.push('\n');
        }
        out += &line;
    }
    if !notices.is_empty() {
        out += &format!("\n\n[{}]", notices.join(". "));
    }
    out
}

/// A piece of the file and what comes in its place.
struct Swap {
    from: usize,
    to: usize,
    new: String,
}

fn edits(args: &Value) -> Vec<(String, String)> {
    let one = |v: &Value| Some((v["oldText"].as_str()?.replace("\r\n", "\n"), v["newText"].as_str()?.replace("\r\n", "\n")));
    // Some models send the list as a string, or a single edit without a list.
    let parsed = args["edits"].as_str().and_then(|s| serde_json::from_str::<Value>(s).ok());
    let list = parsed.as_ref().unwrap_or(&args["edits"]);
    let mut out: Vec<_> = match list {
        Value::Array(list) => list.iter().filter_map(one).collect(),
        other => one(other).into_iter().collect(),
    };
    out.extend(one(args));
    out
}

/// Quotes, dashes and spaces that models mix up, and spaces at the end of a line. Keeps the number of lines.
fn plain(text: &str) -> String {
    let lines: Vec<String> = text
        .split('\n')
        .map(|line| {
            line.trim_end()
                .chars()
                .map(|c| match c {
                    '\u{2018}'..='\u{201b}' => '\'',
                    '\u{201c}'..='\u{201f}' => '"',
                    '\u{2010}'..='\u{2015}' | '\u{2212}' => '-',
                    '\u{a0}' | '\u{2002}'..='\u{200a}' | '\u{202f}' | '\u{205f}' | '\u{3000}' => ' ',
                    c => c,
                })
                .collect()
        })
        .collect();
    lines.join("\n")
}

/// Bytes from the start of the line of `from` to the end of the line of `to`, without its line break.
fn whole_lines(text: &str, from: usize, to: usize) -> (usize, usize) {
    let start = text[..from].rfind('\n').map_or(0, |at| at + 1);
    // An edit that ends with a line break does not touch the next line.
    let last = if to > from && text[..to].ends_with('\n') { to - 1 } else { to };
    (start, text[last..].find('\n').map_or(text.len(), |at| last + at))
}

fn conflict(name: &str) -> String {
    format!("{name} changed since it was read. No edit was applied. Read the affected lines again before retrying.")
}

/// Recheck the exact bytes on the handle that will be written. Opening with
/// truncate, or opening by path a second time, would lose intervening changes.
fn replace_if_current(path: &Path, name: &str, old: &[u8], new: &[u8]) -> Result<(), String> {
    let mut options = OpenOptions::new();
    options.read(true).write(true);
    #[cfg(windows)]
    {
        use std::os::windows::fs::OpenOptionsExt;
        options.share_mode(1); // FILE_SHARE_READ, no other writer or rename
    }
    let mut file = options.open(path).map_err(|e| why(e, path, "open"))?;
    #[cfg(unix)]
    {
        use std::os::fd::AsRawFd;
        // Advisory on Unix. Never wait on a different editor's lock.
        if unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) } != 0 {
            let error = std::io::Error::last_os_error();
            if error.kind() != std::io::ErrorKind::Unsupported {
                return Err(why(error, path, "lock"));
            }
        }
    }
    let mut buf = [0; 8192];
    for chunk in old.chunks(buf.len()) {
        let part = &mut buf[..chunk.len()];
        match file.read_exact(part) {
            Ok(()) if part == chunk => {}
            Err(e) if e.kind() != std::io::ErrorKind::UnexpectedEof => return Err(why(e, path, "read")),
            _ => return Err(conflict(name)),
        }
    }
    if file.read(&mut buf[..1]).map_err(|e| why(e, path, "read"))? != 0 {
        return Err(conflict(name));
    }
    file.rewind().and_then(|_| file.write_all(new)).map_err(|e| why(e, path, "write"))?;
    if new.len() < old.len() {
        file.set_len(new.len() as u64).map_err(|e| why(e, path, "truncate"))?;
    }
    Ok(())
}

fn edit(path: &Path, name: &str, args: &Value, check: BeforeReplace<'_>) -> Result<Done, String> {
    let edits = edits(args);
    if edits.is_empty() {
        return Err("Edit tool input is invalid. edits must contain at least one replacement.".into());
    }
    let raw = std::fs::read(path).map_err(|e| match e.kind() {
        std::io::ErrorKind::NotFound => format!("Could not edit file: {name}. Error code: ENOENT."),
        _ => format!("Could not edit file: {name}. {e}."),
    })?;
    if READS.with_borrow(|reads| reads.get(&crate::wall::real(path)).is_some_and(|last| *last != fingerprint(&raw))) {
        return Err(conflict(name));
    }
    let Ok(raw) = String::from_utf8(raw) else {
        return Err(format!("Could not edit file: {name}. It is not UTF-8 text; change it with bash."));
    };
    let (mark, old) = raw.strip_prefix('\u{feff}').map_or(("", &raw[..]), |rest| ("\u{feff}", rest));
    let text = old.replace("\r\n", "\n");
    let many = edits.len() > 1;

    let exact = edits.iter().all(|(old, _)| !old.is_empty() && text.contains(old));
    let base = if exact { text.clone() } else { plain(&text) };
    let mut swaps: Vec<(usize, Swap)> = Vec::new();
    for (i, (wanted, new)) in edits.iter().enumerate() {
        if wanted.is_empty() {
            return Err(if many { format!("edits[{i}].oldText must not be empty in {name}.") } else { format!("oldText must not be empty in {name}.") });
        }
        let wanted = if exact { wanted.clone() } else { plain(wanted) };
        let found = base.matches(&wanted[..]).count();
        if found == 0 || wanted.is_empty() {
            return Err(if many {
                format!("Could not find edits[{i}] in {name}. The oldText must match exactly including all whitespace and newlines.")
            } else {
                format!("Could not find the exact text in {name}. The old text must match exactly including all whitespace and newlines.")
            });
        }
        if found > 1 {
            return Err(if many {
                format!("Found {found} occurrences of edits[{i}] in {name}. Each oldText must be unique. Please provide more context to make it unique.")
            } else {
                format!("Found {found} occurrences of the text in {name}. The text must be unique. Please provide more context to make it unique.")
            });
        }
        let from = base.find(&wanted[..]).unwrap();
        swaps.push((i, Swap { from, to: from + wanted.len(), new: new.clone() }));
    }
    swaps.sort_by_key(|(_, swap)| swap.from);
    if let Some(two) = swaps.windows(2).find(|two| two[0].1.to > two[1].1.from) {
        return Err(format!("edits[{}] and edits[{}] overlap in {name}. Merge them into one edit or target disjoint regions.", two[0].0, two[1].0));
    }
    let mut swaps: Vec<Swap> = swaps.into_iter().map(|(_, swap)| swap).collect();
    if !exact {
        swaps = widened(&text, &base, swaps);
    }
    let mut new = String::with_capacity(text.len());
    let mut at = 0;
    for swap in &swaps {
        new += &text[at..swap.from];
        new += &swap.new;
        at = swap.to;
    }
    new += &text[at..];
    if new == text {
        return Err(if many {
            format!("No changes made to {name}. The replacements produced identical content.")
        } else {
            format!("No changes made to {name}. The replacement produced identical content. This might indicate an issue with special characters or the text not existing as expected.")
        });
    }
    let view = changes(&text, &swaps);
    let whole = mark.to_string() + &if old.contains("\r\n") { spliced(old, &swaps) } else { new };
    if let Some(verify) = check { verify(path)?; }
    replace_if_current(path, name, raw.as_bytes(), whole.as_bytes())?;
    updated(path, whole.as_bytes());
    Ok(Done { view: Some(view), ..Done::text(format!("Successfully replaced {} block(s) in {name}.", edits.len())) })
}

/// Swaps found in the plain text become whole lines of the real one, so that the lines beside them keep every byte.
fn widened(text: &str, base: &str, swaps: Vec<Swap>) -> Vec<Swap> {
    let starts = |text: &str| -> Vec<usize> { [0].into_iter().chain(text.match_indices('\n').map(|(at, _)| at + 1)).collect() };
    let (real, bare) = (starts(text), starts(base));
    let line = |at: usize| bare.partition_point(|&start| start <= at) - 1;
    let end = |starts: &[usize], text: &str, i: usize| starts.get(i + 1).map_or(text.len(), |&next| next - 1);
    let mut out: Vec<(usize, usize, Vec<Swap>)> = Vec::new();
    for swap in swaps {
        let (first, last) = (line(swap.from), line(swap.to));
        match out.last_mut() {
            Some((_, to, group)) if first <= *to => {
                *to = last.max(*to);
                group.push(swap);
            }
            _ => out.push((first, last, vec![swap])),
        }
    }
    out.into_iter()
        .map(|(first, last, group)| {
            let (mut new, mut at) = (String::new(), bare[first]);
            for swap in group {
                new += &base[at..swap.from];
                new += &swap.new;
                at = swap.to;
            }
            new += &base[at..end(&bare, base, last)];
            Swap { from: real[first], to: end(&real, text, last), new }
        })
        .collect()
}

/// The same swaps in a file with Windows line ends. Untouched lines keep theirs, new ones get that of the place.
fn spliced(old: &str, swaps: &[Swap]) -> String {
    let returns: Vec<usize> = old.match_indices("\r\n").enumerate().map(|(n, (at, _))| at - n).collect();
    let real = |at: usize| at + returns.partition_point(|&r| r < at);
    let mut out = String::with_capacity(old.len());
    let mut at = 0;
    for swap in swaps {
        let from = real(swap.from);
        out += &old[at..from];
        let end = old[from..].find('\n').map(|n| from + n).or_else(|| old[..from].rfind('\n'));
        let windows = end.is_some_and(|n| n > 0 && old.as_bytes()[n - 1] == b'\r');
        out += &if windows { swap.new.replace('\n', "\r\n") } else { swap.new.clone() };
        at = real(swap.to);
    }
    out + &old[at..]
}

/// The changed lines with their numbers and a little around them.
fn changes(text: &str, swaps: &[Swap]) -> String {
    const AROUND: usize = 2;
    let mut out: Vec<String> = Vec::new();
    let (mut shift, mut told) = (0isize, 0);
    let width = (text.lines().count() + 1).to_string().len();
    let mut i = 0;
    while i < swaps.len() {
        // Swaps in the same line belong together.
        let (from, mut to) = whole_lines(text, swaps[i].from, swaps[i].to);
        let (mut fresh, mut at) = (String::new(), from);
        while let Some(swap) = swaps.get(i).filter(|swap| swap.from <= to) {
            fresh += &text[at..swap.from];
            fresh += &swap.new;
            at = swap.to;
            to = to.max(whole_lines(text, swap.from, swap.to).1);
            i += 1;
        }
        fresh += &text[at.min(to)..to];
        let old: Vec<&str> = text[from..to].split('\n').collect();
        let fresh = if at > to { fresh.strip_suffix('\n').unwrap_or(&fresh) } else { &fresh };
        let new: Vec<&str> = if fresh.is_empty() && old != [""] { Vec::new() } else { fresh.split('\n').collect() };
        let same = old.iter().zip(&new).take_while(|(a, b)| a == b).count();
        let tail = old[same..].iter().rev().zip(new[same..].iter().rev()).take_while(|(a, b)| a == b).count();
        let first = text[..from].matches('\n').count() + same;
        let lines: Vec<&str> = text.split('\n').collect();
        let (begin, end) = (first, first + old.len() - same - tail);
        if told > 0 && begin.saturating_sub(AROUND) > told {
            out.push(" …".into());
        }
        for n in begin.saturating_sub(AROUND).max(told)..begin {
            out.push(format!("  {:>width$} {}", (n + 1) as isize + shift, lines[n]));
        }
        for (n, line) in lines[begin..end].iter().enumerate() {
            out.push(format!("- {:>width$} {line}", begin + n + 1));
        }
        for (n, line) in new[same..new.len() - tail].iter().enumerate() {
            out.push(format!("+ {:>width$} {line}", (begin + n + 1) as isize + shift));
        }
        shift += new.len() as isize - old.len() as isize;
        let next = swaps.get(i).map_or(usize::MAX, |swap| text[..swap.from].matches('\n').count());
        told = (end + AROUND).min(lines.len()).min(next);
        for n in end..told.max(end) {
            out.push(format!("  {:>width$} {}", (n + 1) as isize + shift, lines[n]));
        }
        told = told.max(end);
    }
    out.join("\n")
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn room(name: &str) -> PathBuf {
        let path = std::env::temp_dir().join(format!("zarya-test-{}-{name}", std::process::id()));
        let _ = std::fs::remove_dir_all(&path);
        std::fs::create_dir_all(&path).unwrap();
        path
    }
    fn go(cwd: &Path, name: &str, args: Value) -> Result<Done, String> {
        run(name, &args, cwd, &Access::new(cwd, &[], &[], None, false), &Control::default())
    }
    fn said(cwd: &Path, name: &str, args: Value) -> String {
        go(cwd, name, args).map_or_else(|e| format!("ERR {e}"), |d| d.text)
    }

    #[test]
    fn searches_skip_private_children_and_their_aliases() {
        let dir = room("private-search");
        let store = dir.join("iterations");
        std::fs::create_dir(&store).unwrap();
        std::fs::write(store.join("hidden.txt"), "private marker").unwrap();
        std::fs::write(dir.join("visible.txt"), "public marker").unwrap();
        let mut access = Access::new(&dir, &[], &[], None, false);
        access.protect_store(&store).unwrap();
        #[cfg(unix)]
        {
            use std::os::unix::fs::symlink;
            symlink(&store, dir.join("alias")).unwrap();
            symlink(store.join("hidden.txt"), dir.join("link.txt")).unwrap();
            std::fs::write(store.join("rules"), "visible.txt\n").unwrap();
            symlink(store.join("rules"), dir.join(".gitignore")).unwrap();
        }
        let tool = |name, args| run(name, &args, &dir, &access, &Control::default());
        for (name, pattern, expected) in [
            ("ls", "*", "visible.txt"),
            ("find", "*", "visible.txt"),
            ("grep", "marker", "visible.txt:1: public marker"),
        ] {
            assert!(tool(name, json!({"path":"iterations", "pattern":pattern})).is_err());
            let result = tool(name, json!({"path":".", "pattern":pattern, "limit":1})).unwrap();
            assert_eq!(result.text, expected);
        }
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn reads_like_pi() {
        let dir = room("read");
        assert_eq!(said(&dir, "write", json!({ "path": "a.txt", "content": "one\ntwo\nthree\n" })), "Successfully wrote to a.txt");
        assert_eq!(said(&dir, "read", json!({ "path": "a.txt" })), "one\ntwo\nthree\n");
        assert_eq!(said(&dir, "read", json!({ "path": "a.txt", "offset": 2, "limit": "1" })), "two\n\n[2 more lines in file. Use offset=3 to continue.]");
        assert_eq!(said(&dir, "read", json!({ "path": "a.txt", "offset": 9 })), "ERR Offset 9 is beyond end of file (4 lines total)");
        assert!(said(&dir, "read", json!({ "path": "no.txt" })).starts_with("ERR ENOENT: no such file or directory, access '"));
        let long: String = (1..=5000).map(|i| format!("{i}\n")).collect();
        std::fs::write(dir.join("long.txt"), &long).unwrap();
        let s = said(&dir, "read", json!({ "path": "long.txt" }));
        assert!(s.starts_with("1\n2\n") && s.ends_with("2000\n\n[Showing lines 1-2000 of 5001. Use offset=2001 to continue.]"), "{}", &s[s.len() - 90..]);
        let exact: String = (1..=2000).map(|i| format!("{i}\n")).collect();
        std::fs::write(dir.join("exact.txt"), &exact).unwrap();
        assert_eq!(said(&dir, "read", json!({ "path": "exact.txt" })), exact);
        std::fs::write(dir.join("wide.txt"), "x".repeat(60).repeat(1000) + "\nend").unwrap();
        assert!(said(&dir, "read", json!({ "path": "wide.txt" })).starts_with("[Line 1 is 58.6KB, exceeds 50.0KB limit. Use bash: sed -n '1p' wide.txt | head -c 51200]"));
        std::fs::write(dir.join("fat.txt"), (0..1000).map(|_| "y".repeat(99) + "\n").collect::<String>()).unwrap();
        assert!(said(&dir, "read", json!({ "path": "fat.txt" })).ends_with("[Showing lines 1-512 of 1001 (50.0KB limit). Use offset=513 to continue.]"));
        std::fs::write(dir.join("win.txt"), "a\r\nb\r\n").unwrap();
        assert_eq!(said(&dir, "read", json!({ "path": "win.txt" })), "a\nb\n");
        std::fs::write(dir.join("bin"), [1, 0, 2]).unwrap();
        assert!(said(&dir, "read", json!({ "path": "bin" })).starts_with("[Binary file, 3B"));
        std::fs::write(dir.join("p.png"), [0x89, b'P', b'N', b'G']).unwrap();
        assert_eq!(go(&dir, "read", json!({ "path": "p.png" })).unwrap().image.unwrap(), "data:image/png;base64,iVBORw==");
        assert_eq!(said(&dir, "read", json!({})), "ERR read needs the argument \"path\", a string.");
        assert_eq!(said(&dir, "ls", json!({ "limit": 2 })), "a.txt\nbin\n\n[2 entries limit reached. Use limit=4 for more]");
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn empty_write_only_creates_or_keeps_an_empty_file() {
        let dir = room("empty-write");
        let file = dir.join("a");
        let write = |content: &str| said(&dir, "write", json!({ "path": "a", "content": content }));
        assert_eq!(write(""), "Successfully wrote to a");
        assert_eq!(write(""), "Successfully wrote to a");
        assert_eq!(write("original\n"), "Successfully wrote to a");
        assert!(write("").starts_with("ERR Refusing to empty"));
        assert_eq!(std::fs::read_to_string(&file).unwrap(), "original\n");
        assert_eq!(write("replacement\n"), "Successfully wrote to a");
        assert_eq!(std::fs::read_to_string(&file).unwrap(), "replacement\n");
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn stale_read_needs_a_refresh_but_own_changes_do_not() {
        let dir = room("versions");
        let path = dir.join("a");
        let read = || said(&dir, "read", json!({ "path": "./a", "limit": 1 }));
        let edit = |old: &str, new: &str| said(&dir, "edit", json!({ "path": "a", "oldText": old, "newText": new }));
        std::fs::write(&path, "one\r\ntwo\r\n").unwrap();
        assert!(read().starts_with("one\n"));
        // Equal size, same oldText, a change outside the visible range.
        std::fs::write(&path, "one\r\nsix\r\n").unwrap();
        assert!(edit("one", "1").contains("changed since it was read"));
        assert_eq!(std::fs::read_to_string(&path).unwrap(), "one\r\nsix\r\n");
        read();
        assert!(edit("one", "1").starts_with("Successfully"));
        assert!(edit("six", "second").starts_with("Successfully"));
        assert_eq!(std::fs::read_to_string(&path).unwrap(), "1\r\nsecond\r\n");
        said(&dir, "write", json!({ "path": "a", "content": "final" }));
        assert!(edit("final", "done").starts_with("Successfully"));
        assert_eq!(std::fs::read_to_string(&path).unwrap(), "done");
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn changed_during_edit_is_not_overwritten() {
        let dir = room("last-check");
        let path = dir.join("a");
        for newer in ["same size", "short", "original! more"] {
            std::fs::write(&path, newer).unwrap();
            assert_eq!(replace_if_current(&path, "a", b"original!", b"replacement"), Err(conflict("a")));
            assert_eq!(std::fs::read_to_string(&path).unwrap(), newer);
        }
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn edits_like_pi() {
        let dir = room("edit");
        let file = dir.join("a.txt");
        let edit = |edits: Value| said(&dir, "edit", json!({ "path": "a.txt", "edits": edits }));
        let is = |text: &str| assert_eq!(std::fs::read_to_string(&file).unwrap(), text);
        std::fs::write(&file, "one\ntwo\nthree\n").unwrap();
        assert_eq!(edit(json!([{ "oldText": "two", "newText": "2" }])), "Successfully replaced 1 block(s) in a.txt.");
        is("one\n2\nthree\n");
        assert_eq!(edit(json!([{ "oldText": "zzz", "newText": "2" }])), "ERR Could not find the exact text in a.txt. The old text must match exactly including all whitespace and newlines.");
        assert!(edit(json!([{ "oldText": "e", "newText": "2" }])).starts_with("ERR Found 3 occurrences of the text in a.txt."));
        assert!(edit(json!([{ "oldText": "2", "newText": "2" }])).starts_with("ERR No changes made to a.txt."));
        assert!(edit(json!([{ "oldText": "one\n2", "newText": "" }, { "oldText": "2\nth", "newText": "" }])).starts_with("ERR edits[0] and edits[1] overlap"));
        assert_eq!(edit(json!("[{\"oldText\":\"three\",\"newText\":\"3\"},{\"oldText\":\"one\",\"newText\":\"1\"}]")), "Successfully replaced 2 block(s) in a.txt.");
        is("1\n2\n3\n");
        // Windows line ends stay where nothing changes, and new lines get them too.
        std::fs::write(&file, "\u{feff}a\r\nb\r\nc\nd\r\n").unwrap();
        edit(json!([{ "oldText": "b\nc", "newText": "x\ny\nz" }]));
        is("\u{feff}a\r\nx\r\ny\r\nz\nd\r\n");
        // Quotes and spaces that differ: only the touched line is rewritten.
        std::fs::write(&file, "say \u{201c}hi\u{201d}  \nkeep \u{2014} this  \nlast").unwrap();
        assert_eq!(edit(json!([{ "oldText": "say \"hi\"\nkeep", "newText": "said\nkept" }])), "Successfully replaced 1 block(s) in a.txt.");
        is("said\nkept - this\nlast");
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn shows_changes() {
        let dir = room("view");
        let view = |text: &str, edits: Value| {
            std::fs::write(dir.join("a"), text).unwrap();
            go(&dir, "edit", json!({ "path": "a", "edits": edits })).map(|d| d.view.unwrap()).unwrap()
        };
        let text = "1\n2\n3\n4\n5\n6\n7\n8\n9\n10\n";
        assert_eq!(view(text, json!([{ "oldText": "4\n5", "newText": "4\nfive\nmore" }])), "   3 3\n   4 4\n-  5 5\n+  5 five\n+  6 more\n   7 6\n   8 7");
        assert_eq!(view(text, json!([{ "oldText": "2\n", "newText": "" }, { "oldText": "9", "newText": "nine" }])), "   1 1\n-  2 2\n   2 3\n   3 4\n …\n   6 7\n   7 8\n-  9 9\n+  8 nine\n   9 10\n  10 ");
        assert_eq!(view("ab cd\n", json!([{ "oldText": "ab", "newText": "x" }, { "oldText": "cd", "newText": "y" }])), "- 1 ab cd\n+ 1 x y\n  2 ");
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn finds_places() {
        let cwd = Path::new(if cfg!(windows) { "D:\\work\\here" } else { "/work/here" });
        let place = |cwd, path| place(cwd, &std::env::temp_dir(), path);
        assert_eq!(place(cwd, "./a/../b.c"), cwd.join("b.c"));
        if cfg!(windows) {
            assert_eq!(place(cwd, "/c/x/y.txt"), Path::new("C:\\x\\y.txt"));
            assert_eq!(place(cwd, "/tmp/q"), std::env::temp_dir().join("q"));
            assert_eq!(place(cwd, "src/deep/a.rs").display().to_string(), "D:\\work\\here\\src\\deep\\a.rs");
        }
    }
}
