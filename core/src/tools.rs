//! Files for the model. The answers are the ones Muse knows from Pi, word for word.
use crate::agent::Control;
use crate::search;
use crate::wall::Access;
use serde_json::Value;
use std::cell::RefCell;
use std::collections::HashMap;
use std::fs::{File, OpenOptions};
use std::hash::{DefaultHasher, Hasher};
use std::io::{BufRead, BufReader, Read, Write};
use std::path::{Component, Path, PathBuf};

#[cfg(feature = "blood")]
#[path = "blood_read.rs"]
mod blood_read;
#[cfg(feature = "blood")]
#[path = "blood_edit.rs"]
mod blood_edit;

/// What one answer may hold.
pub const LINES: usize = 2000;
pub const BYTES: usize = 50 * 1024;
const PICTURE: u64 = 8 * 1024 * 1024;

#[derive(Default)]
pub struct Done {
    pub text: String,
    pub bad: bool,
    /// Shell state comes from the process, never from matching output.
    pub running: Option<u32>,
    pub exit: Option<i32>,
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
#[derive(Clone, Copy)]
struct Version {
    hash: u64,
    bytes: u64,
    whole: bool,
}

thread_local! {
    static READS: RefCell<HashMap<PathBuf, Version>> = RefCell::new(HashMap::new());
}

pub(crate) struct ReadScope(HashMap<PathBuf, Version>);

/// Subagents share a thread, but never a permission to overwrite a file.
pub(crate) fn isolated_reads() -> ReadScope {
    ReadScope(READS.take())
}
impl Drop for ReadScope {
    fn drop(&mut self) {
        READS.set(std::mem::take(&mut self.0));
    }
}

pub(crate) fn forget_reads() {
    READS.with_borrow_mut(HashMap::clear);
}

/// A result shortened by the context budget is sufficient for a precise edit,
/// but cannot authorize replacing the entire file.
pub(crate) fn partial_read(path: &Path) {
    READS.with_borrow_mut(|reads| {
        if let Some(version) = reads.get_mut(&crate::wall::real(path)) {
            version.whole = false;
        }
    });
}

fn fingerprint(data: &[u8]) -> u64 {
    let mut hash = DefaultHasher::new();
    // Use the same write boundaries as the active streaming reader.
    #[cfg(feature = "blood")]
    for block in data.chunks(blood_read::BLOCK) {
        hash.write(block);
    }
    #[cfg(not(feature = "blood"))]
    for line in data.split_inclusive(|b| *b == b'\n') {
        hash.write(line);
    }
    hash.finish()
}

fn known(path: &Path) -> Option<Version> {
    READS.with_borrow(|reads| reads.get(&crate::wall::real(path)).copied())
}

pub(crate) fn saw_current(path: &Path) -> bool {
    let Some(version) = known(path) else { return false };
    std::fs::read(path).is_ok_and(|now| version.hash == fingerprint(&now))
}

fn remember(path: &Path, hash: u64, bytes: u64, whole: bool) {
    READS.with_borrow_mut(|reads| reads.insert(crate::wall::real(path), Version { hash, bytes, whole }));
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
    #[cfg(feature = "blood")]
    let page = blood_read::scan(reader, from, to);
    #[cfg(not(feature = "blood"))]
    let page = scan(reader, from, to);
    let page = page.map_err(|e| why(e, path, "read"))?;
    if from >= page.total {
        return Err(format!("Offset {} is beyond end of file ({} lines total)", from + 1, page.total));
    }
    remember(path, page.hash, bytes, from == 0 && page.taken == page.total && !page.clipped);
    Ok(answer(page, name, from))
}

struct Page {
    total: usize,
    taken: usize,
    first: usize,
    clipped: bool,
    hash: u64,
    shown: String,
}

#[cfg(any(not(feature = "blood"), test))]
fn scan(mut reader: impl BufRead, from: usize, to: usize) -> std::io::Result<Page> {
    // Lines as text.split("\n") counts them: a line break at the end begins one more, empty line.
    let (mut total, mut taken, mut held, mut ends_empty) = (0, 0, 0, false);
    let mut first = 0;
    let mut shown = String::new();
    let mut line = Vec::new();
    let mut hash = DefaultHasher::new();
    loop {
        line.clear();
        let n = reader.read_until(b'\n', &mut line)?;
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
            if held + end <= BYTES && taken <= LINES {
                if taken > 0 { shown.push('\n'); }
                shown.push_str(&String::from_utf8_lossy(&line[..end]));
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
    let clipped = taken - (ends_empty as usize) > LINES || held.saturating_sub(1) > BYTES;
    Ok(Page { total, taken, first, clipped, hash: hash.finish(), shown })
}

fn answer(page: Page, name: &str, from: usize) -> Done {
    let Page { total, taken, first, clipped, shown, .. } = page;
    if first > BYTES {
        let at = from + 1;
        return Done::text(format!("[Line {at} is {}, exceeds 50.0KB limit. Use bash: sed -n '{at}p' {name} | head -c {BYTES}]", size(first)));
    }
    if clipped {
        // Lossy UTF-8 conversion can expand a line after the raw byte check.
        let (mut fit, mut room) = (0, 0);
        for line in shown.split('\n').take(LINES) {
            let next = room + line.len() + (fit > 0) as usize;
            if next > BYTES { break; }
            room = next;
            fit += 1;
        }
        let limit = if fit < LINES { " (50.0KB limit)" } else { "" };
        return Done::text(format!("{}\n\n[Showing lines {}-{} of {total}{limit}. Use offset={} to continue.]", &shown[..room], from + 1, from + fit, from + fit + 1));
    }
    let mut out = shown;
    if from + taken < total {
        out += &format!("\n\n[{} more lines in file. Use offset={} to continue.]", total - from - taken, from + taken + 1);
    }
    Done::text(out)
}

fn write(path: &Path, name: &str, content: &str, check: BeforeReplace<'_>) -> Result<Done, String> {
    if let Some(verify) = check { verify(path)?; }
    if let Some(folder) = path.parent() {
        std::fs::create_dir_all(folder).map_err(|e| why(e, folder, "mkdir"))?;
    }
    let seen = known(path);
    let old = match std::fs::metadata(path) {
        Ok(meta) => {
            if content.is_empty() && meta.len() > 0 {
                return Err(format!("Refusing to empty {name} with write. To remove text, use edit with the exact oldText."));
            }
            let Some(version) = seen.filter(|v| v.whole) else {
                return Err(format!("{name} already exists. Read the whole file before overwriting it or use edit for a precise change."));
            };
            if !meta.is_file() || meta.len() != version.bytes { return Err(conflict(name)); }
            let old = std::fs::read(path).map_err(|e| why(e, path, "read"))?;
            if version.hash != fingerprint(&old) { return Err(conflict(name)); }
            Some(old)
        }
        Err(e) if e.kind() == std::io::ErrorKind::NotFound && seen.is_none() => None,
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Err(conflict(name)),
        Err(e) => return Err(why(e, path, "stat")),
    };
    if let Some(verify) = check { verify(path)?; }
    publish(path, name, old.as_deref(), content.as_bytes())?;
    remember(path, fingerprint(content.as_bytes()), content.len() as u64, true);
    let action = if old.is_some_and(|bytes| !bytes.is_empty()) { "overwrote" } else { "wrote to" };
    Ok(Done { view: Some(content.into()), ..Done::text(format!("Successfully {action} {name}")) })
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
#[derive(Debug, PartialEq)]
struct Swap<'a> {
    from: usize,
    to: usize,
    new: &'a str,
}

type Plan<'a> = Result<(Vec<Swap<'a>>, String), EditError>;

#[derive(Debug, PartialEq)]
enum EditError {
    Empty(usize),
    Missing(usize),
    Ambiguous(usize, usize),
    Overlap(usize, usize),
    Unchanged,
    #[cfg(feature = "blood")]
    Invalid,
}

impl EditError {
    fn message(self, name: &str, many: bool) -> String {
        match self {
            Self::Empty(i) if many => format!("edits[{i}].oldText must not be empty in {name}."),
            Self::Empty(_) => format!("oldText must not be empty in {name}."),
            Self::Missing(i) if many => format!("Could not find edits[{i}] in {name}. The oldText must match exactly including all whitespace and newlines."),
            Self::Missing(_) => format!("Could not find the exact text in {name}. The old text must match exactly including all whitespace and newlines."),
            Self::Ambiguous(i, found) if many => format!("Found {found} occurrences of edits[{i}] in {name}. Each oldText must be unique. Please provide more context to make it unique."),
            Self::Ambiguous(_, found) => format!("Found {found} occurrences of the text in {name}. The text must be unique. Please provide more context to make it unique."),
            Self::Overlap(i, j) => format!("edits[{i}] and edits[{j}] overlap in {name}. Merge them into one edit or target disjoint regions."),
            Self::Unchanged if many => format!("No changes made to {name}. The replacements produced identical content."),
            Self::Unchanged => format!("No changes made to {name}. The replacement produced identical content. This might indicate an issue with special characters or the text not existing as expected."),
            #[cfg(feature = "blood")]
            Self::Invalid => format!("Could not edit file: {name}. Invalid replacement plan."),
        }
    }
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
#[cfg(any(not(feature = "blood"), test))]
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

fn conflict(name: &str) -> String {
    format!("{name} changed since it was read. No edit was applied. Read the affected lines again before retrying.")
}

/// Keep the previous version intact until all new bytes have been written.
struct Staged(PathBuf);

impl Drop for Staged {
    fn drop(&mut self) {
        let _ = std::fs::remove_file(&self.0);
    }
}

pub(crate) fn save_download(path: &Path, name: &str, data: &[u8], cancelled: impl FnOnce() -> bool) -> Result<Done, String> {
    if path.symlink_metadata().is_ok() { return Err(conflict(name)); }
    publish_checked(path, name, None, data, cancelled)?;
    let large = if data.len() as u64 > crate::iterations::MAX_FILE { " Too large for the recovery journal." } else { "" };
    Ok(Done::text(format!("Downloaded {} bytes to {name}.{large} Verify the source and checksum before using it.", data.len())))
}

fn publish(path: &Path, name: &str, old: Option<&[u8]>, new: &[u8]) -> Result<(), String> {
    publish_checked(path, name, old, new, || false)
}

fn publish_checked(path: &Path, name: &str, old: Option<&[u8]>, new: &[u8], cancelled: impl FnOnce() -> bool) -> Result<(), String> {
    use std::sync::atomic::{AtomicU64, Ordering};
    static SERIAL: AtomicU64 = AtomicU64::new(0);
    // Keep links themselves in place. A dangling link is an existing name,
    // so atomic creation below will fail rather than following it.
    let resolve = || path.canonicalize().unwrap_or_else(|_| path.to_owned());
    let target = resolve();
    let serial = SERIAL.fetch_add(1, Ordering::Relaxed);
    let stamp = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap_or_default();
    let temp = target.with_file_name(format!(".zarya-{}-{}-{serial}.tmp", std::process::id(), stamp.as_nanos()));
    if temp == target { return Err(conflict(name)); }
    let mut options = OpenOptions::new();
    options.write(true).create_new(true);
    #[cfg(unix)]
    if old.is_some() {
        use std::os::unix::fs::OpenOptionsExt;
        options.mode(0o600);
    }
    let pending;
    let mut staged = options.open(&temp).map_err(|e| why(e, &temp, "create"))?;
    pending = Staged(temp);
    staged.write_all(new).map_err(|e| why(e, &pending.0, "write"))?;
    staged.sync_all().map_err(|e| why(e, &pending.0, "sync"))?;
    // Hold the old file across publication. Verify after staging, as late
    // as possible, and never truncate whichever file is at the path now.
    let _lock = if let Some(bytes) = old {
        Some(check_original(&target, name, bytes, &staged)?)
    } else { None };
    drop(staged);
    if resolve() != target { return Err(conflict(name)); }
    if cancelled() { return Err("Download cancelled".into()); }
    install(&pending.0, &target, old.is_some()).map_err(|e| why(e, path, "publish"))
}

fn check_original(path: &Path, name: &str, old: &[u8], staged: &File) -> Result<File, String> {
    let mut options = OpenOptions::new();
    options.read(true).write(true);
    #[cfg(windows)]
    {
        use std::os::windows::fs::OpenOptionsExt;
        use windows_sys::Win32::Storage::FileSystem::{FILE_SHARE_READ, FILE_SHARE_DELETE};
        options.share_mode(FILE_SHARE_READ | FILE_SHARE_DELETE);
        let _ = staged;
    }
    let mut file = options.open(path).map_err(|e| why(e, path, "open"))?;
    #[cfg(unix)]
    {
        use std::os::fd::AsRawFd;
        use std::os::unix::fs::{MetadataExt, fchown};
        // Advisory on Unix. Never wait on a different editor's lock.
        if unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) } != 0 {
            return Err(why(std::io::Error::last_os_error(), path, "lock"));
        }
        let meta = file.metadata().map_err(|e| why(e, path, "stat"))?;
        if meta.nlink() != 1 || meta.mode() & 0o6000 != 0 {
            return Err(format!("Refusing to replace a hard-linked or privileged file: {name}."));
        }
        let fresh = staged.metadata().map_err(|e| why(e, path, "stat"))?;
        if fresh.uid() != meta.uid() || fresh.gid() != meta.gid() {
            fchown(staged, Some(meta.uid()), Some(meta.gid())).map_err(|e| why(e, path, "preserve owner"))?;
        }
        staged.set_permissions(meta.permissions()).map_err(|e| why(e, path, "preserve permissions"))?;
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
    // An editor can atomically save a different file at this name while
    // we still hold the original handle. Check the identity, too.
    if !same_file(&file, path).map_err(|e| why(e, path, "stat"))? {
        return Err(conflict(name));
    }
    Ok(file)
}

#[cfg(unix)]
fn same_file(file: &File, path: &Path) -> std::io::Result<bool> {
    use std::os::unix::fs::MetadataExt;
    let (seen, now) = (file.metadata()?, std::fs::symlink_metadata(path)?);
    Ok((seen.dev(), seen.ino()) == (now.dev(), now.ino()))
}

#[cfg(windows)]
fn same_file(file: &File, path: &Path) -> std::io::Result<bool> {
    use std::os::windows::io::AsRawHandle;
    use windows_sys::Win32::Storage::FileSystem::{BY_HANDLE_FILE_INFORMATION, GetFileInformationByHandle};
    let identity = |file: &File| {
        let mut info = BY_HANDLE_FILE_INFORMATION::default();
        if unsafe { GetFileInformationByHandle(file.as_raw_handle(), &mut info) } == 0 {
            return Err(std::io::Error::last_os_error());
        }
        Ok((info.dwVolumeSerialNumber, info.nFileIndexHigh, info.nFileIndexLow, info.nNumberOfLinks))
    };
    let seen = identity(file)?;
    Ok(seen.3 == 1 && seen == identity(&File::open(path)?)?)
}

#[cfg(unix)]
fn install(staged: &Path, target: &Path, replace: bool) -> std::io::Result<()> {
    if replace {
        std::fs::rename(staged, target)
    } else {
        // An intervening creation must win, even after our last check.
        std::fs::hard_link(staged, target)
    }
}

#[cfg(windows)]
fn install(staged: &Path, target: &Path, replace: bool) -> std::io::Result<()> {
    use std::os::windows::ffi::OsStrExt;
    use windows_sys::Win32::Storage::FileSystem::{MoveFileExW, ReplaceFileW};
    let wide = |path: &Path| path.as_os_str().encode_wide().chain([0]).collect::<Vec<_>>();
    let (src, dst) = (wide(staged), wide(target));
    // ReplaceFile preserves the destination ACL and alternate streams.
    // MoveFileEx without REPLACE_EXISTING cannot overwrite a new arrival.
    let ok = unsafe {
        if replace {
            ReplaceFileW(dst.as_ptr(), src.as_ptr(), std::ptr::null(), 0, std::ptr::null(), std::ptr::null())
        } else {
            MoveFileExW(src.as_ptr(), dst.as_ptr(), 0)
        }
    };
    if ok == 0 { Err(std::io::Error::last_os_error()) } else { Ok(()) }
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
    let seen = known(path);
    if seen.is_some_and(|last| last.hash != fingerprint(&raw)) {
        return Err(conflict(name));
    }
    let Ok(raw) = String::from_utf8(raw) else {
        return Err(format!("Could not edit file: {name}. It is not UTF-8 text; change it with bash."));
    };
    let (mark, old) = raw.strip_prefix('\u{feff}').map_or(("", &raw[..]), |rest| ("\u{feff}", rest));
    let normalized = old.contains("\r\n").then(|| old.replace("\r\n", "\n"));
    let text = normalized.as_deref().unwrap_or(old);
    #[cfg(feature = "blood")]
    let plan = blood_edit::plan(old, text, &edits);
    #[cfg(not(feature = "blood"))]
    let plan = rust_edit(old, text, &edits);
    let (swaps, mut whole) = plan.map_err(|e| e.message(name, edits.len() > 1))?;
    let view = changes(text, &swaps);
    if !mark.is_empty() { whole.insert_str(0, mark); }
    if let Some(verify) = check { verify(path)?; }
    publish(path, name, Some(raw.as_bytes()), whole.as_bytes())?;
    remember(path, fingerprint(whole.as_bytes()), whole.len() as u64, seen.is_some_and(|v| v.whole));
    Ok(Done { view: Some(view), ..Done::text(format!("Successfully replaced {} block(s) in {name}.", edits.len())) })
}

#[cfg(any(not(feature = "blood"), test))]
fn rust_edit<'a>(old: &str, text: &str, edits: &'a [(String, String)]) -> Plan<'a> {
    let mut normalized = None;
    let mut swaps: Vec<(usize, Swap)> = Vec::new();
    for (i, (wanted, new)) in edits.iter().enumerate() {
        if wanted.is_empty() {
            return Err(EditError::Empty(i));
        }
        let fuzzy = !text.contains(wanted);
        let (base, needle) = if fuzzy {
            (normalized.get_or_insert_with(|| plain(text)).as_str(), plain(wanted))
        } else {
            (text, wanted.clone())
        };
        let Some(mut from) = base.find(&needle).filter(|_| !needle.is_empty()) else {
            return Err(EditError::Missing(i));
        };
        // Even overlapping occurrences ("aaa" in "aaaa") are ambiguous.
        let next = from + needle.chars().next().unwrap().len_utf8();
        let found = 1 + base[next..].matches(&needle).count();
        if found > 1 {
            return Err(EditError::Ambiguous(i, found));
        }
        let mut to = from + needle.len();
        if fuzzy {
            from = original_offset(text, base, from, true);
            to = original_offset(text, base, to, false);
        }
        swaps.push((i, Swap { from, to, new }));
    }
    swaps.sort_by_key(|(_, swap)| swap.from);
    if let Some(two) = swaps.windows(2).find(|two| two[0].1.to > two[1].1.from) {
        return Err(EditError::Overlap(two[0].0, two[1].0));
    }
    let swaps: Vec<Swap> = swaps.into_iter().map(|(_, swap)| swap).collect();
    let mut new = String::with_capacity(text.len());
    let mut at = 0;
    for swap in &swaps {
        new += &text[at..swap.from];
        new += swap.new;
        at = swap.to;
    }
    new += &text[at..];
    if new == text {
        return Err(EditError::Unchanged);
    }
    let whole = if old.len() != text.len() { spliced(old, &swaps) } else { new };
    Ok((swaps, whole))
}

/// Normalization changes byte widths, but preserves line and character numbers
/// up to trailing whitespace. A match ending at a newline should leave those
/// spaces intact. A match starting there should begin at the actual newline.
#[cfg(any(not(feature = "blood"), test))]
fn original_offset(text: &str, bare: &str, at: usize, start: bool) -> usize {
    let prefix = &bare[..at];
    let lines = prefix.matches('\n').count();
    let from = if lines == 0 { 0 } else { text.match_indices('\n').nth(lines - 1).unwrap().0 + 1 };
    let rest = &text[from..];
    if start && bare[at..].starts_with('\n') {
        return from + rest.find('\n').unwrap();
    }
    let column = prefix.rsplit('\n').next().unwrap().chars().count();
    from + rest.char_indices().nth(column).map_or(rest.len(), |(n, _)| n)
}

/// The same swaps in a file with Windows line ends. Untouched lines keep theirs, new ones get that of the place.
#[cfg(any(not(feature = "blood"), test))]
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
        if windows { out += &swap.new.replace('\n', "\r\n"); } else { out += swap.new; }
        at = real(swap.to);
    }
    out + &old[at..]
}

/// The changed lines with their numbers and a little around them.
fn changes(text: &str, swaps: &[Swap]) -> String {
    const AROUND: usize = 2;
    let mut out: Vec<String> = Vec::new();
    let (mut shift, mut told) = (0isize, 0);
    // Index the original once for the whole batch, including an empty final
    // line. The display width follows str::lines(), which omits that line.
    let starts: Vec<_> = std::iter::once(0).chain(text.match_indices('\n').map(|(at, _)| at + 1)).collect();
    let number = |at| starts.partition_point(|&start| start <= at) - 1;
    let end_of = |n| starts.get(n + 1).map_or(text.len(), |&next| next - 1);
    let line = |n| &text[starts[n]..end_of(n)];
    // The last byte of a nonempty match identifies its last line, even for LF.
    let last = |swap: &Swap| end_of(number(swap.to - 1));
    let width = (starts.len() + usize::from(!text.is_empty() && !text.ends_with('\n'))).to_string().len();
    let mut i = 0;
    while i < swaps.len() {
        // Swaps in the same line belong together.
        let first_line = number(swaps[i].from);
        let (from, mut to) = (starts[first_line], last(&swaps[i]));
        let (mut fresh, mut at) = (String::new(), from);
        while let Some(swap) = swaps.get(i).filter(|swap| swap.from <= to) {
            fresh += &text[at..swap.from];
            fresh += swap.new;
            at = swap.to;
            to = to.max(last(swap));
            i += 1;
        }
        fresh += &text[at.min(to)..to];
        let old: Vec<&str> = text[from..to].split('\n').collect();
        let fresh = if at > to { fresh.strip_suffix('\n').unwrap_or(&fresh) } else { &fresh };
        let new: Vec<&str> = if fresh.is_empty() && old != [""] { Vec::new() } else { fresh.split('\n').collect() };
        let same = old.iter().zip(&new).take_while(|(a, b)| a == b).count();
        let tail = old[same..].iter().rev().zip(new[same..].iter().rev()).take_while(|(a, b)| a == b).count();
        let first = first_line + same;
        let (begin, end) = (first, first + old.len() - same - tail);
        if told > 0 && begin.saturating_sub(AROUND) > told {
            out.push(" …".into());
        }
        for n in begin.saturating_sub(AROUND).max(told)..begin {
            out.push(format!("  {:>width$} {}", (n + 1) as isize + shift, line(n)));
        }
        for n in begin..end {
            out.push(format!("- {:>width$} {}", n + 1, line(n)));
        }
        for (n, line) in new[same..new.len() - tail].iter().enumerate() {
            out.push(format!("+ {:>width$} {line}", (begin + n + 1) as isize + shift));
        }
        shift += new.len() as isize - old.len() as isize;
        let next = swaps.get(i).map_or(usize::MAX, |swap| number(swap.from));
        told = (end + AROUND).min(starts.len()).min(next);
        for n in end..told.max(end) {
            out.push(format!("  {:>width$} {}", (n + 1) as isize + shift, line(n)));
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
    fn downloads_create_new_files_and_preserve_their_bytes() {
        let dir = room("download");
        let file = dir.join("a file.bin");
        let data = b"binary\0\xff\r\n";
        assert!(save_download(&file, "a file.bin", data, || true).is_err());
        assert!(!file.exists());
        assert!(save_download(&file, "a file.bin", data, || false).is_ok());
        assert!(save_download(&file, "a file.bin", b"second", || false).is_err());
        assert_eq!(std::fs::read(file).unwrap(), data);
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
        assert_eq!(write("replacement\n"), "Successfully overwrote a");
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
        assert!(said(&dir, "write", json!({ "path": "a", "content": "final" })).starts_with("ERR"));
        said(&dir, "read", json!({ "path": "a" }));
        assert_eq!(said(&dir, "write", json!({ "path": "a", "content": "final" })), "Successfully overwrote a");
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
            assert_eq!(publish(&path, "a", Some(b"original!"), b"replacement"), Err(conflict("a")));
            assert!(publish(&path, "a", None, b"new").is_err());
            assert_eq!(std::fs::read_dir(&dir).unwrap().count(), 1);
            assert_eq!(std::fs::read_to_string(&path).unwrap(), newer);
        }
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn overwrite_needs_current_complete_read_with_or_without_protection() {
        let dir = room("read-before-write");
        let path = dir.join("a");
        let verify = |_: &Path| Ok(());
        for check in [None, Some(&verify as &dyn Fn(&Path) -> Result<(), String>)] {
            forget_reads();
            std::fs::write(&path, "mine\nkeep").unwrap();
            let replace = || write(&path, "a", "replacement", check);
            assert!(replace().is_err());
            read(&path, "a", None, Some(1.0)).unwrap();
            assert!(replace().is_err());
            read(&path, "a", None, None).unwrap();
            partial_read(&path);
            assert!(replace().is_err());
            read(&path, "a", None, None).unwrap();
            forget_reads();
            assert!(replace().is_err());
            assert_eq!(std::fs::read_to_string(&path).unwrap(), "mine\nkeep");
            read(&path, "a", None, None).unwrap();
            std::fs::write(&path, "mine\nedit").unwrap();
            assert!(matches!(replace(), Err(msg) if msg.contains("changed since")));
            assert_eq!(std::fs::read_to_string(&path).unwrap(), "mine\nedit");
            read(&path, "a", None, None).unwrap();
            assert_eq!(replace().unwrap().text, "Successfully overwrote a");
            assert_eq!(std::fs::read_to_string(&path).unwrap(), "replacement");
        }
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn hard_links_are_never_silently_split() {
        let dir = room("hard-links");
        let path = dir.join("a");
        std::fs::write(&path, "before").unwrap();
        if std::fs::hard_link(&path, dir.join("alias")).is_ok() {
            assert!(publish(&path, "a", Some(b"before"), b"after").is_err());
            assert_eq!(std::fs::read_to_string(&path).unwrap(), "before");
            assert_eq!(std::fs::read_to_string(dir.join("alias")).unwrap(), "before");
        }
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn atomic_replacement_keeps_existing_readers_and_file_modes() {
        let dir = room("publish");
        let path = dir.join("a");
        std::fs::write(&path, "before").unwrap();
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o750)).unwrap();
        }
        let mut before = File::open(&path).unwrap();
        publish(&path, "a", Some(b"before"), b"after").unwrap();
        let mut bytes = String::new();
        before.read_to_string(&mut bytes).unwrap();
        assert_eq!(bytes, "before");
        drop(before);
        assert_eq!(std::fs::read_to_string(&path).unwrap(), "after");
        assert_eq!(std::fs::read_dir(&dir).unwrap().count(), 1);
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            assert_eq!(std::fs::metadata(&path).unwrap().permissions().mode() & 0o777, 0o750);
        }
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn fuzzy_edits_preserve_unmatched_typography_and_line_endings() {
        let dir = room("fuzzy-spans");
        let path = dir.join("a");
        let check = |source: &str, edits: Value, expected: &str| {
            forget_reads();
            std::fs::write(&path, source).unwrap();
            go(&dir, "edit", json!({"path":"a","edits":edits})).unwrap();
            assert_eq!(std::fs::read_to_string(&path).unwrap(), expected);
        };
        check("“First” part — second\u{a0}part  \n",
              json!([{"oldText":"second part","newText":"third part"}]), "“First” part — third part  \n");
        check("\u{feff}“a”\r\nб — в  \r\n",
              json!([{"oldText":"\"a\"\n","newText":"A\n"}]), "\u{feff}A\r\nб — в  \r\n");
        check("“a”  \n‘b’ — c\n",
              json!([{"oldText":"\n'b'","newText":"\nB"}]), "“a”  \nB — c\n");
        // One fuzzy match cannot make a different, exact match ambiguous.
        check("“Q” \"Q\" 中 — Ω\u{a0}π  ",
              json!([{"oldText":"\"Q\"","newText":"Z"},{"oldText":"Ω π","newText":"A"}]), "“Q” Z 中 — A  ");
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
        forget_reads();
        std::fs::write(&file, "\u{feff}a\r\nb\r\nc\nd\r\n").unwrap();
        edit(json!([{ "oldText": "b\nc", "newText": "x\ny\nz" }]));
        is("\u{feff}a\r\nx\r\ny\r\nz\nd\r\n");
        // Quotes and spaces that differ: only the matched span is rewritten.
        forget_reads();
        std::fs::write(&file, "say \u{201c}hi\u{201d}  \nkeep \u{2014} this  \nlast").unwrap();
        assert_eq!(edit(json!([{ "oldText": "say \"hi\"\nkeep", "newText": "said\nkept" }])), "Successfully replaced 1 block(s) in a.txt.");
        is("said\nkept \u{2014} this  \nlast");
        std::fs::remove_dir_all(dir).unwrap();
    }

    #[test]
    fn shows_changes() {
        let dir = room("view");
        let view = |text: &str, edits: Value| {
            forget_reads();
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
