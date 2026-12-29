//! Per-project recovery points, independent of the user's Git and of /undo.
//! Only the caller chooses the trusted journal home. A checkout is always a
//! new directory. No subprocess, hook or filter from the worktree is run.
use crate::wall::{self, Access, within};
use serde_json::{Value, json};
use std::collections::{BTreeMap, BTreeSet};
use std::fs::{self, File, Metadata, OpenOptions};
use std::io::{self, Read, Write};
use std::path::{Component, Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

const MIB: u64 = 1 << 20;
pub(crate) const MAX_FILE: u64 = 8 * MIB;
const MAX_TREE: u64 = 48 * MIB;
const MAX_STORE: u64 = 512 * MIB;
const MAX_LOG: u64 = 16 * MIB;
const MAX_ENTRIES: usize = 8192;
const MAX_POINTS: u64 = 4096;
const MAX_MANIFEST: u64 = 4 * MIB;
const MAX_DEPTH: usize = 48;

type Result<T> = std::result::Result<T, String>;
type Files = BTreeMap<String, String>;

#[derive(Clone, Debug, Default)]
pub struct Snapshot {
    pub id: String,
    pub files: Files,
    pub skipped: Vec<String>,
    pub(crate) modes: BTreeMap<String, u32>,
    // Only needed for comparing two live captures. Stored bytes are authoritative.
    pub(crate) sizes: BTreeMap<String, usize>,
    // A generated file or cache may disappear before a direct write.
    // Never confuse such an exclusion with a path absent at capture.
    generated: BTreeSet<String>,
}

pub struct Journal {
    root: PathBuf,
    home: PathBuf,
    dir: PathBuf,
    access: Access,
    // Reuse the digest only on exact byte equality. Timestamp granularity must
    // not hide quick same-size edits or files restored by checkout.
    cache: BTreeMap<String, (Vec<u8>, String)>,
    recent: BTreeMap<String, (String, String)>,
}

fn error(path: &Path) -> impl FnOnce(io::Error) -> String + '_ {
    move |e| format!("{}: {e}", path.display())
}

fn linked(m: &Metadata) -> bool {
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        use windows_sys::Win32::Storage::FileSystem::FILE_ATTRIBUTE_REPARSE_POINT;
        if m.file_attributes() & FILE_ATTRIBUTE_REPARSE_POINT != 0 {
            return true;
        }
    }
    m.is_symlink()
}

fn metadata(path: &Path) -> Result<Option<Metadata>> {
    match path.symlink_metadata() {
        Ok(m) if linked(&m) => Err(format!("Link or reparse point: {}", path.display())),
        Ok(m) => Ok(Some(m)),
        Err(e) if e.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(e) => Err(error(path)(e)),
    }
}

fn mkdir(path: &Path) -> io::Result<()> {
    let builder = &mut fs::DirBuilder::new();
    #[cfg(unix)]
    std::os::unix::fs::DirBuilderExt::mode(builder, 0o700);
    builder.create(path)
}

// Inspect components before canonicalization, including junctions in parents.
// A new chat can start before its working directory exists.
fn directory(path: &Path, create: bool) -> Result<bool> {
    if !path.is_absolute() || path.components().any(|c| c == Component::ParentDir) {
        return Err(format!("Expected an absolute folder without '..': {}", path.display()));
    }
    for part in path.ancestors().collect::<Vec<_>>().into_iter().rev() {
        let mut m = metadata(part)?;
        if m.is_none() {
            if !create {
                return Ok(false);
            }
            if let Err(e) = mkdir(part)
                && e.kind() != io::ErrorKind::AlreadyExists
            {
                return Err(error(part)(e));
            }
            m = metadata(part)?;
        }
        if !m.is_some_and(|i| i.is_dir()) {
            return Err(format!("Not a directory: {}", part.display()));
        }
    }
    Ok(true)
}

fn private_options() -> OpenOptions {
    let mut opts = File::options();
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        opts.mode(0o600).custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK);
    }
    #[cfg(windows)]
    {
        use std::os::windows::fs::OpenOptionsExt;
        use windows_sys::Win32::Storage::FileSystem::FILE_FLAG_OPEN_REPARSE_POINT;
        opts.custom_flags(FILE_FLAG_OPEN_REPARSE_POINT);
    }
    opts
}

fn regular(f: &File) -> io::Result<Metadata> {
    let m = f.metadata()?;
    #[cfg(unix)]
    let single = std::os::unix::fs::MetadataExt::nlink(&m) == 1;
    #[cfg(windows)]
    let single = {
        use std::os::windows::io::AsRawHandle;
        use windows_sys::Win32::Storage::FileSystem::{BY_HANDLE_FILE_INFORMATION, GetFileInformationByHandle};
        let mut info = BY_HANDLE_FILE_INFORMATION::default();
        if unsafe { GetFileInformationByHandle(f.as_raw_handle(), &mut info) } == 0 {
            return Err(io::Error::last_os_error());
        }
        info.nNumberOfLinks == 1
    };
    if !single || !m.is_file() || linked(&m) {
        return Err(io::Error::other("expected a single ordinary file"));
    }
    Ok(m)
}

#[cfg(unix)]
fn mode(m: &Metadata) -> u32 {
    std::os::unix::fs::MetadataExt::mode(m) & 0o777
}
#[cfg(windows)]
fn mode(m: &Metadata) -> u32 {
    m.permissions().readonly() as u32
}

fn open_reader(path: &Path) -> Result<File> {
    let mut opts = private_options();
    #[cfg(windows)]
    std::os::windows::fs::OpenOptionsExt::share_mode(&mut opts, 1);
    opts.read(true).open(path).map_err(error(path))
}

pub(crate) fn read(path: &Path, limit: u64) -> Result<(Vec<u8>, u32)> {
    read_open(open_reader(path)?, path, limit)
}

fn read_open(mut file: File, path: &Path, limit: u64) -> Result<(Vec<u8>, u32)> {
    let m = regular(&file).map_err(error(path))?;
    if m.len() > limit {
        return Err(format!("File exceeds iteration budget: {}", path.display()));
    }
    let mut data = Vec::with_capacity(m.len() as usize);
    (&mut file).take(limit + 1).read_to_end(&mut data).map_err(error(path))?;
    let after = regular(&file).map_err(error(path))?;
    if data.len() as u64 != m.len() || m.len() != after.len() || m.modified().ok() != after.modified().ok() || mode(&m) != mode(&after) {
        return Err(format!("File changed during capture: {}", path.display()));
    }
    Ok((data, mode(&m)))
}

// A matching name and length do not prove a usable backup. Compare with the
// exact bytes captured from the project, even when reusing a recent point.
// Only a missing file may be published anew. Never overwrite a damaged one.
fn stored(path: &Path, expected: &[u8], kind: &str) -> Result<bool> {
    let Some(m) = metadata(path)? else { return Ok(false) };
    let len = expected.len() as u64;
    if !m.is_file() || m.len() != len || read(path, len)?.0 != expected {
        return Err(format!("Damaged iteration {kind}: {}", path.display()));
    }
    Ok(true)
}

fn save_new(path: &Path, data: &[u8]) -> Result<File> {
    let mut file = private_options().write(true).create_new(true).open(path).map_err(error(path))?;
    file.write_all(data).and_then(|_| file.sync_data()).map_err(error(path))?;
    Ok(file)
}

static SERIAL: AtomicU64 = AtomicU64::new(0);
fn unique() -> String {
    let now = SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default();
    format!("{:032x}-{:08x}-{:016x}", now.as_nanos(), std::process::id(), SERIAL.fetch_add(1, Ordering::Relaxed))
}

// All writers hold the per-project OS lock. Readers can only see a complete file.
fn publish(path: &Path, data: &[u8]) -> Result<()> {
    let temp = path.with_file_name(format!(".tmp-{}", unique()));
    let result = save_new(&temp, data).and_then(|f| {
        drop(f);
        fs::rename(&temp, path).map_err(error(path))
    });
    if result.is_err() {
        let _ = fs::remove_file(temp);
    }
    result
}

pub(crate) fn lock(path: &Path) -> Result<File> {
    let start = Instant::now();
    let mut opts = private_options();
    opts.create(true).read(true).write(true);
    #[cfg(windows)]
    std::os::windows::fs::OpenOptionsExt::share_mode(&mut opts, 0);
    loop {
        match opts.open(path) {
            Ok(file) => {
                regular(&file).map_err(error(path))?;
                #[cfg(unix)]
                {
                    use std::os::fd::AsRawFd;
                    if unsafe { libc::flock(file.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) } == 0 {
                        return Ok(file);
                    }
                    let e = io::Error::last_os_error();
                    if e.kind() != io::ErrorKind::WouldBlock {
                        return Err(error(path)(e));
                    }
                }
                #[cfg(windows)]
                return Ok(file);
            }
            #[cfg(windows)]
            Err(e) if e.raw_os_error() == Some(32) => (),
            Err(e) => return Err(error(path)(e)),
        }
        if start.elapsed() > Duration::from_secs(2) {
            return Err("Iteration journal busy".into());
        }
        std::thread::sleep(Duration::from_millis(5));
    }
}

#[cfg(feature = "blood")]
fn entry_rule(path: &str, rule: u8) -> bool {
    unsafe extern "C" {
        fn zarya_entry(bytes: *const u8, n: usize, rule: u8) -> bool;
    }
    // SAFETY: the UTF-8 view is borrowed for this call. The four callers
    // below pass the corresponding discriminants of EntryRule.
    let yes = unsafe { zarya_entry(path.as_ptr(), path.len(), rule) };
    crate::blood::check_trap();
    yes
}

#[cfg(feature = "blood")]
fn valid(s: &str) -> bool { entry_rule(s, 0) }
#[cfg(feature = "blood")]
fn ignored_dir(s: &str) -> bool { entry_rule(s, 1) }
#[cfg(feature = "blood")]
fn ignored_file(s: &str) -> bool { entry_rule(s, 2) }
#[cfg(feature = "blood")]
fn eligible(s: &str) -> bool { entry_rule(s, 3) }

#[cfg(not(feature = "blood"))]
use {reference_valid as valid, reference_ignored_dir as ignored_dir, reference_ignored_file as ignored_file, reference_eligible as eligible};

#[cfg(any(not(feature = "blood"), test))]
fn reference_valid(path: &str) -> bool {
    !path.is_empty()
        && path.len() <= 4096
        && !path.contains(['\\', ':'])
        && !path.chars().any(char::is_control)
        && path.split('/').all(|s| !s.is_empty() && s != "." && s != ".." && !s.ends_with([' ', '.']))
}

#[cfg(any(not(feature = "blood"), test))]
fn reference_ignored_dir(s: &str) -> bool {
    matches!(
        s.to_ascii_lowercase().as_str(),
        ".git"
            | ".hg"
            | ".svn"
            | "node_modules"
            | "__pycache__"
            | ".venv"
            | "venv"
            | ".pytest_cache"
            | ".mypy_cache"
            | ".ruff_cache"
            | ".cache"
    )
}

#[cfg(any(not(feature = "blood"), test))]
fn reference_ignored_file(s: &str) -> bool {
    let lower = s.to_ascii_lowercase();
    matches!(lower.as_str(), ".git" | ".env" | ".npmrc" | ".netrc" | "credentials.toml")
        || lower.starts_with(".env.") && !matches!(lower.as_str(), ".env.example" | ".env.sample")
        || matches!(
            lower.rsplit_once('.').map(|(_, ext)| ext),
            // Ambiguous suffixes such as OBJ (meshes) and PDB (structures)
            // belong to the project. Unknown and extensionless inputs too.
            Some("pyc" | "o" | "rlib" | "rmeta" | "exe" | "dll" | "so" | "pem" | "pfx" | "p12" | "key")
        )
}

#[cfg(any(not(feature = "blood"), test))]
fn reference_eligible(name: &str) -> bool {
    let mut parts = name.split('/');
    reference_valid(name) && parts.next_back().is_some_and(|f| !reference_ignored_file(f)) && !parts.any(reference_ignored_dir)
}

fn hex(s: &str, n: usize) -> bool {
    s.len() == n && s.bytes().all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
}

fn parse<T: std::fmt::Display>(e: T) -> String {
    format!("Iteration manifest: {e}")
}

#[derive(Default)]
struct Tree {
    snapshot: Snapshot,
    bytes: u64,
    seen: usize,
    data: BTreeMap<String, (Vec<u8>, String)>,
}

// Filesystem operations dominate large Windows checkpoints. Join all work
// before returning, preserve input order and fall back to inline work when
// the OS cannot provide a worker. The caller owns the journal lock throughout
// any publication. Workers never publish a point, a manifest or a quota.
fn ordered<T: Sync, R: Send>(rows: &[T], f: impl Fn(&T) -> R + Sync) -> Vec<R> {
    if !cfg!(windows) || rows.len() < 48 {
        return rows.iter().map(f).collect();
    }
    let workers = std::thread::available_parallelism().map_or(1, |n| n.get().min(4));
    let width = rows.len().div_ceil(workers);
    let f = &f;
    std::thread::scope(|scope| {
        let mut parts = rows.chunks(width);
        let first = parts.next().unwrap();
        let jobs: Vec<_> = parts.map(|part| {
            let run = move || part.iter().map(f).collect::<Vec<_>>();
            (part, std::thread::Builder::new().spawn_scoped(scope, run))
        }).collect();
        let mut result = Vec::with_capacity(rows.len());
        result.extend(first.iter().map(f));
        for (part, job) in jobs {
            match job {
                Ok(job) => result.extend(job.join().unwrap_or_else(|panic| std::panic::resume_unwind(panic))),
                Err(_) => result.extend(part.iter().map(f)),
            }
        }
        result
    })
}

impl Tree {
    // Two source paths may share one object. Validate their equality now,
    // then read that object exactly once per capture, including reused points.
    fn objects(&self) -> Result<Vec<(&str, &[u8])>> {
        let mut by_key = BTreeMap::new();
        for (data, key) in self.data.values() {
            if let Some(other) = by_key.insert(key.as_str(), data.as_slice()) && other != data.as_slice() {
                return Err("Inconsistent bytes for one iteration object".into());
            }
        }
        Ok(by_key.into_iter().collect())
    }
}

impl Snapshot {
    fn omitted(&self, name: &str) -> bool {
        // A quota or unsupported sibling name can leave a parent incomplete.
        // Exact saved files still have a verified hash and may be rechecked.
        !self.files.contains_key(name)
            && self.skipped.iter().any(|p| p == "." || name == p || name.strip_prefix(p).is_some_and(|rest| rest.starts_with('/')))
    }

    fn generated(&self, name: &str) -> bool {
        self.generated.contains(name)
            || name.match_indices('/').any(|(i, _)| self.generated.contains(&name[..i]))
    }
}

impl Journal {
    pub fn new(root: &Path, home: &Path, access: Access) -> Result<Self> {
        let root = std::path::absolute(root).map_err(error(root))?;
        let home = std::path::absolute(home).map_err(error(home))?;
        directory(&root, false)?;
        directory(&home, false)?;
        let root = wall::real(&root);
        let home = wall::real(&home);
        if root.parent().is_none() || within(&root, &home) || within(&home, &root) {
            return Err("Separate project and iteration folders are required".into());
        }
        if !access.may_read(&root) || !access.may_change(&root) {
            return Err(access.refusal(&root));
        }
        let mut identity = root.to_str().ok_or("Non-UTF-8 project path")?.to_string();
        if cfg!(windows) {
            identity = identity.to_lowercase();
        }
        let dir = home.join(sha256(identity.as_bytes()));
        for part in ["objects", "trees", "points"] {
            directory(&dir.join(part), true)?;
        }
        Ok(Self { root, home, dir, access, cache: BTreeMap::new(), recent: BTreeMap::new() })
    }

    fn trusted(&self) -> Result<()> {
        if !directory(&self.dir, false)? {
            return Err("Iteration store missing".into());
        }
        for part in ["objects", "trees", "points"] {
            if !metadata(&self.dir.join(part))?.is_some_and(|m| m.is_dir()) {
                return Err("Iteration store missing".into());
            }
        }
        Ok(())
    }

    fn allowed(&self, path: &Path) -> bool {
        // may_change performs the same secret exclusion as may_read on
        // the very same canonical path that it uses for the allow list.
        self.access.may_change(path)
    }

    // A directory named "target" may be a real source subtree. Cargo declares
    // its build directory with a cache tag. A tag created during the task must
    // not hide previously captured inputs. Missing or unreadable tags grant
    // no exclusion, and eligibility of old snapshots never depends on disk.
    fn cargo_cache(&self, path: &Path, name: &str) -> bool {
        let tag = path.join("CACHEDIR.TAG");
        let prefix = format!("{name}/");
        self.allowed(path)
            && self.allowed(&tag)
            && !self.cache.range(prefix.clone()..).next().is_some_and(|(file, _)| file.starts_with(&prefix))
            && read(&tag, 4096).is_ok_and(|(bytes, _)| bytes.starts_with(b"Signature: 8a477f597d28d172789f06886806bc55"))
    }

    fn walk(&self, relative: &str, depth: usize, tree: &mut Tree) -> Result<()> {
        let folder = self.root.join(relative);
        if depth > MAX_DEPTH || !self.allowed(&folder) || !directory(&folder, false)? {
            return Err("Folder unavailable".into());
        }
        let entries = fs::read_dir(&folder).map_err(error(&folder))?;
        let mut batch = Vec::new();
        for entry in entries {
            if tree.seen >= MAX_ENTRIES {
                if tree.snapshot.skipped.last().is_none_or(|p| p != ".") {
                    tree.snapshot.skipped.push(".".into());
                }
                break;
            }
            tree.seen += 1;
            let entry = entry.map_err(|e| {
                self.include_batch(&mut batch, tree);
                error(&folder)(e)
            })?;
            let Ok(part) = entry.file_name().into_string() else {
                tree.snapshot.skipped.push(if relative.is_empty() { ".".into() } else { relative.into() });
                continue;
            };
            let name = if relative.is_empty() { part.clone() } else { format!("{relative}/{part}") };
            // A non-portable name (for example a colon on Unix) cannot be
            // forwarded even as a skipped path to the independent mirror.
            if !valid(&name) {
                tree.snapshot.skipped.push(if relative.is_empty() { ".".into() } else { relative.into() });
                continue;
            }
            let path = entry.path();
            let m = entry.metadata();
            // DirEntry::metadata does not traverse symlinks.
            let ok = match m {
                Ok(m) if !linked(&m) && m.is_dir() => {
                    self.include_batch(&mut batch, tree);
                    if part.eq_ignore_ascii_case("target") && self.cargo_cache(&path, &name) {
                        tree.snapshot.generated.insert(name.clone());
                        true
                    } else {
                        ignored_dir(&part) || self.walk(&name, depth + 1, tree).is_ok()
                    }
                }
                Ok(m) if !linked(&m) && m.is_file() => {
                    if !ignored_file(&part) {
                        batch.push((path, name));
                        if !cfg!(windows) || batch.len() >= 128 { self.include_batch(&mut batch, tree); }
                    }
                    continue;
                }
                _ => false,
            };
            if !ok {
                tree.snapshot.skipped.push(name);
            }
        }
        self.include_batch(&mut batch, tree);
        Ok(())
    }

    fn include_batch(&self, batch: &mut Vec<(PathBuf, String)>, tree: &mut Tree) {
        // Only open independent handles concurrently. The ordinary-file,
        // reparse and single-link checks, byte budget and traversal order
        // still apply when consuming each handle. Never trust the dir entry.
        let opened = ordered(batch, |(path, _)| {
            if self.allowed(path) { open_reader(path) } else { Err(self.access.refusal(path)) }
        });
        for ((path, name), file) in batch.drain(..).zip(opened) {
            let bytes = file.and_then(|f| read_open(f, &path, MAX_FILE.min(MAX_TREE - tree.bytes)));
            match bytes {
                Ok((data, mode)) => self.include(name, data, mode, tree),
                Err(_) => tree.snapshot.skipped.push(name),
            }
        }
    }

    fn include(&self, name: String, data: Vec<u8>, mode: u32, tree: &mut Tree) {
        if data.starts_with(b"\x7fELF") {
            tree.snapshot.generated.insert(name);
            return;
        }
        let digest = self.cache.get(&name).filter(|(prior, _)| prior == &data).map_or_else(|| sha256(&data), |(_, hash)| hash.clone());
        tree.bytes += data.len() as u64;
        tree.snapshot.sizes.insert(name.clone(), data.len());
        tree.snapshot.modes.insert(name.clone(), mode);
        tree.snapshot.files.insert(name.clone(), digest.clone());
        tree.data.insert(name, (data, digest));
    }

    /// A bounded capture of cwd, never of all Access::open roots.
    pub fn capture(&mut self, kind: &str) -> Result<Snapshot> {
        if kind.is_empty() || kind.len() > 64 || !kind.bytes().all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_')) {
            return Err("Invalid iteration kind".into());
        }
        let version = self.access.version();
        let mut tree = Tree::default();
        if directory(&self.root, false)? {
            self.walk("", 0, &mut tree)?;
        }
        tree.snapshot.skipped.sort();
        tree.snapshot.skipped.dedup();
        if version != self.access.version() {
            return Err("Folder access changed during capture".into());
        }
        let snap = &tree.snapshot;
        // Ignored binary paths are needed only for a live conditional write.
        // They are never part of a recoverable source tree.
        let content = serde_json::to_vec(&(&snap.files, &snap.modes, &snap.skipped)).map_err(parse)?;
        if content.len() as u64 > MAX_MANIFEST {
            return Err("Iteration manifest too large".into());
        }
        let hash = sha256(&content);
        let manifest = self.dir.join("trees").join(&hash);
        let dir = self.dir.join("objects");
        let objects = tree.objects()?;
        let check = |(key, data): &(&str, &[u8])| stored(&dir.join(key), data, "object");
        // Each operation is recorded in events.jsonl. Repeated checks of the
        // same tree in a task can refer to one before/after point per kind.
        if kind == "initial" {
            self.recent.clear();
        }
        if matches!(kind, "before" | "after")
            && let Some((prior, id)) = self.recent.get(kind)
            && prior == &hash
        {
            self.trusted()?;
            if self.point(id)?["tree"] != hash || !stored(&manifest, &content, "tree")? {
                return Err("Missing or changed iteration".into());
            }
            for ((key, _), result) in objects.iter().zip(ordered(&objects, check)) {
                if !result? {
                    return Err(format!("Missing or changed iteration object: {key}"));
                }
            }
            if version != self.access.version() {
                return Err("Folder access changed during capture".into());
            }
            tree.snapshot.id = id.clone();
            self.cache = tree.data;
            return Ok(tree.snapshot);
        }
        let stamp = unique();
        let at = SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_millis() as u64;
        let point = serde_json::to_vec(&json!({"at":at, "kind":kind, "tree":hash, "files":snap.files.len(),
            "bytes":tree.bytes, "skipped":snap.skipped, "stamp":stamp}))
        .map_err(parse)?;
        let id = format!("{}-{}", &stamp[..32], sha256(&point));
        self.trusted()?;
        let _lock = lock(&self.dir.join("lock"))?;
        let usage = self.dir.join("usage.json");
        let (used, count): (u64, u64) =
            if metadata(&usage)?.is_some() { serde_json::from_slice(&read(&usage, 1024)?.0).map_err(parse)? } else { (0, 0) };
        if count >= MAX_POINTS {
            return Err("Iteration count limit reached".into());
        }
        let mut fresh = Vec::new();
        for ((key, data), result) in objects.iter().zip(ordered(&objects, check)) {
            if !result? { fresh.push((dir.join(key), *data)); }
        }
        let new_tree = !stored(&manifest, &content, "tree")?;
        let size = fresh.iter().map(|(_, b)| b.len() as u64).sum::<u64>() + point.len() as u64
            + if new_tree { content.len() as u64 } else { 0 };
        if used.saturating_add(size) > MAX_STORE {
            return Err("Iteration storage limit reached".into());
        }
        // Reserve before publishing. After interruption at worst a reservation
        // is lost, never a previously published point or an unbounded orphan.
        publish(&usage, &serde_json::to_vec(&(used + size, count + 1)).map_err(parse)?)?;
        for result in ordered(&fresh, |(path, data)| publish(path, data)) { result?; }
        if new_tree { publish(&manifest, &content)?; }
        if version != self.access.version() {
            return Err("Folder access changed during capture".into());
        }
        publish(&self.dir.join("points").join(&id), &point)?;
        if matches!(kind, "before" | "after") {
            self.recent.insert(kind.to_string(), (hash, id.clone()));
        }
        tree.snapshot.id = id;
        self.cache = tree.data;
        Ok(tree.snapshot)
    }

    pub fn record(&mut self, event: &Value) -> Result<()> {
        self.trusted()?;
        let _lock = lock(&self.dir.join("lock"))?;
        let path = self.dir.join("events.jsonl");
        let mut line = serde_json::to_vec(event).map_err(parse)?;
        line.push(b'\n');
        let mut file = private_options().create(true).append(true).open(&path).map_err(error(&path))?;
        let len = regular(&file).map_err(error(&path))?.len();
        if line.len() > 64 * 1024 || len + line.len() as u64 > MAX_LOG {
            return Err("Iteration audit log limit reached".into());
        }
        file.write_all(&line).map_err(error(&path))
    }

    fn point(&self, id: &str) -> Result<Value> {
        let (stamp, expected) = id.split_once('-').ok_or("Invalid iteration ID")?;
        if !hex(stamp, 32) || !hex(expected, 64) {
            return Err("Invalid iteration ID".into());
        }
        let bytes = read(&self.dir.join("points").join(id), MAX_MANIFEST)?.0;
        if sha256(&bytes) != expected {
            return Err("Damaged iteration record".into());
        }
        let mut point: Value = serde_json::from_slice(&bytes).map_err(parse)?;
        if !point["stamp"].as_str().is_some_and(|s| s.starts_with(stamp)) {
            return Err("Unknown iteration".into());
        }
        point["id"] = id.into();
        Ok(point)
    }

    pub fn list(&self) -> Result<Vec<Value>> {
        self.trusted()?;
        let folder = self.dir.join("points");
        let mut ids = Vec::new();
        for child in fs::read_dir(&folder).map_err(error(&folder))? {
            let id = child.map_err(error(&folder))?.file_name().to_string_lossy().into_owned();
            if !id.starts_with(".tmp-") {
                ids.push(id);
            }
        }
        ids.sort();
        ids.iter().map(|id| self.point(id)).collect()
    }

    fn load(&self, id: &str) -> Result<Snapshot> {
        self.trusted()?;
        let point = self.point(id)?;
        let key = point["tree"].as_str().filter(|s| hex(s, 64)).ok_or("Invalid iteration tree")?;
        let bytes = read(&self.dir.join("trees").join(key), MAX_MANIFEST)?.0;
        if sha256(&bytes) != key {
            return Err("Damaged iteration tree".into());
        }
        let (files, modes, skipped): (Files, BTreeMap<String, u32>, Vec<String>) = serde_json::from_slice(&bytes).map_err(parse)?;
        if files.len() > MAX_ENTRIES || files.keys().ne(modes.keys()) || files.iter().any(|(f, h)| !eligible(f) || !hex(h, 64)) {
            return Err("Invalid iteration file list".into());
        }
        Ok(Snapshot { id: id.into(), files, modes, skipped, ..Snapshot::default() })
    }

    /// A direct, uncached recheck of the file itself and its current permission.
    pub fn matches(&self, snapshot: &Snapshot, path: &Path) -> Result<bool> {
        let Ok(rel) = path.strip_prefix(&self.root) else { return Ok(false) };
        let Some(name) = rel.to_str() else { return Ok(false) };
        let name = name.replace(std::path::MAIN_SEPARATOR, "/");
        if !eligible(&name)
            || snapshot.omitted(&name)
            || snapshot.generated(&name)
            || inspect_parent(path).is_err()
            || !self.allowed(path)
        {
            return Ok(false);
        }
        match metadata(path) {
            Ok(None) => Ok(!snapshot.files.contains_key(&name)),
            Ok(Some(m)) if m.is_file() => {
                let Some(hash) = snapshot.files.get(&name) else { return Ok(false) };
                let Ok((bytes, mode)) = read(path, MAX_FILE) else { return Ok(false) };
                Ok(hash == &sha256(&bytes) && snapshot.modes.get(&name) == Some(&mode))
            }
            _ => Ok(false),
        }
    }

    /// Three-way plan only. No version is applied to live files.
    pub fn compare_restore(&self, before: &str, after: &str) -> Result<Value> {
        let old = self.load(before)?;
        let new = self.load(after)?;
        let mut skipped: BTreeSet<_> = old.skipped.iter().chain(&new.skipped).cloned().collect();
        let (mut ready, mut conflicts, mut unchanged) = (Vec::new(), Vec::new(), Vec::new());
        for name in old.files.keys().chain(new.files.keys()).collect::<BTreeSet<_>>() {
            if old.files.get(name) == new.files.get(name) && old.modes.get(name) == new.modes.get(name) {
                continue;
            }
            let path = self.root.join(name);
            if old.omitted(name) || new.omitted(name) {
                skipped.insert(name.clone());
            } else if self.matches(&old, &path)? {
                unchanged.push(name);
            } else if self.matches(&new, &path)? {
                ready.push(name);
            } else {
                conflicts.push(name);
            }
        }
        Ok(json!({"before":before,"after":after,"ready":ready,"conflicts":conflicts,
                  "unchanged":unchanged,"skipped":skipped}))
    }

    /// Check every selected object and both permission boundaries before creating
    /// a destination. Never write to an existing file or restore over a worktree.
    pub fn extract(&self, id: &str, dest: &Path, paths: &[String]) -> Result<usize> {
        let version = self.access.version();
        let snapshot = self.load(id)?;
        if paths.is_empty() && !snapshot.skipped.is_empty() {
            return Err("Incomplete iteration. Select saved files explicitly.".into());
        }
        let dest = self.root.join(dest);
        let parent = dest.parent().ok_or("Choose a new extraction directory")?;
        if !directory(parent, false)? || metadata(&dest)?.is_some() || !self.allowed(&dest) || within(&wall::real(&dest), &self.home) {
            return Err("Choose a new directory in an allowed folder outside the journal".into());
        }
        let names: BTreeSet<_> = if paths.is_empty() { snapshot.files.keys().collect() } else { paths.iter().collect() };
        let mut selected = Vec::new();
        let mut total = 0;
        for name in names {
            let key = snapshot.files.get(name).ok_or("File is not in this iteration")?;
            let source = self.root.join(name);
            let path = dest.join(name);
            if !eligible(name)
                || inspect_parent(&source).is_err()
                || metadata(&source).is_err()
                || !self.allowed(&path)
                || !self.allowed(&source)
            {
                return Err(format!("No current permission to extract {name}"));
            }
            let bytes = read(&self.dir.join("objects").join(key), MAX_FILE.min(MAX_TREE - total))?.0;
            if sha256(&bytes) != *key {
                return Err(format!("Damaged iteration object for {name}"));
            }
            total += bytes.len() as u64;
            selected.push((path, source, bytes, snapshot.modes[name]));
        }
        if self.access.version() != version {
            return Err("Folder access changed during extraction".into());
        }
        mkdir(&dest).map_err(error(&dest))?;
        for (path, source, bytes, mode) in &selected {
            if self.access.version() != version || !self.allowed(path) || !self.allowed(source) {
                return Err("Folder access changed during extraction".into());
            }
            directory(path.parent().ok_or("Missing parent")?, true)?;
            let f = save_new(path, bytes)?;
            #[cfg(unix)]
            let perms = std::os::unix::fs::PermissionsExt::from_mode(*mode & 0o777);
            #[cfg(windows)]
            let perms = {
                let mut p = f.metadata().map_err(error(path))?.permissions();
                p.set_readonly(*mode != 0);
                p
            };
            f.set_permissions(perms).map_err(error(path))?;
        }
        Ok(selected.len())
    }
}

fn inspect_parent(path: &Path) -> Result<()> {
    directory(path.parent().ok_or("Missing parent")?, false).map(|_| ())
}

// SHA-256 for content addressing. No external executable or project-specific
// Git filter participates. Fixed-size blocks keep peak memory independent of
// padding. Test vectors below cover both sides of the padding boundary.
fn sha256(data: &[u8]) -> String {
    const K: [u32; 64] = [
        0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5, 0xd807aa98, 0x12835b01, 0x243185be,
        0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174, 0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa,
        0x5cb0a9dc, 0x76f988da, 0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967, 0x27b70a85,
        0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85, 0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3,
        0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070, 0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f,
        0x682e6ff3, 0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
    ];
    let mut state = [0x6a09e667u32, 0xbb67ae85, 0x3c6ef372, 0xa54ff53a, 0x510e527f, 0x9b05688c, 0x1f83d9ab, 0x5be0cd19];
    let blocks = data.chunks_exact(64);
    let remaining = blocks.remainder();
    let mut tail = [0u8; 128];
    let n = if remaining.len() < 56 { 64 } else { 128 };
    tail[..remaining.len()].copy_from_slice(remaining);
    tail[remaining.len()] = 128;
    tail[n - 8..n].copy_from_slice(&((data.len() as u64) * 8).to_be_bytes());
    for block in blocks.chain(tail[..n].chunks_exact(64)) {
        let mut words = [0u32; 64];
        for (x, word) in words.iter_mut().zip(block.chunks_exact(4)) {
            *x = u32::from_be_bytes([word[0], word[1], word[2], word[3]]);
        }
        for i in 16..64 {
            let (x, y) = (words[i - 15], words[i - 2]);
            let s0 = x.rotate_right(7) ^ x.rotate_right(18) ^ (x >> 3);
            let s1 = y.rotate_right(17) ^ y.rotate_right(19) ^ (y >> 10);
            words[i] = words[i - 16].wrapping_add(s0).wrapping_add(words[i - 7]).wrapping_add(s1);
        }
        let [mut a, mut b, mut c, mut d, mut e, mut f, mut g, mut h] = state;
        for (w, k) in words.into_iter().zip(K) {
            let s1 = e.rotate_right(6) ^ e.rotate_right(11) ^ e.rotate_right(25);
            let one = h.wrapping_add(s1).wrapping_add((e & f) ^ (!e & g)).wrapping_add(k).wrapping_add(w);
            let s0 = a.rotate_right(2) ^ a.rotate_right(13) ^ a.rotate_right(22);
            let two = s0.wrapping_add((a & b) ^ (a & c) ^ (b & c));
            [a, b, c, d, e, f, g, h] = [one.wrapping_add(two), a, b, c, d.wrapping_add(one), e, f, g];
        }
        for (part, x) in state.iter_mut().zip([a, b, c, d, e, f, g, h]) {
            *part = part.wrapping_add(x);
        }
    }
    let mut digest = String::with_capacity(64);
    for word in state {
        use std::fmt::Write;
        let _ = write!(digest, "{word:08x}");
    }
    digest
}

#[cfg(test)]
mod tests {
    use super::*;

    struct Area {
        base: PathBuf,
        root: PathBuf,
        home: PathBuf,
        access: Access,
    }
    impl Area {
        fn new() -> Self {
            let base = wall::real(&std::env::temp_dir()).join(format!("zarya-iterations-{}", unique()));
            fs::create_dir(&base).unwrap();
            let root = base.join("work");
            let home = base.join("private");
            fs::create_dir(&root).unwrap();
            let mut access = Access::new(&root, &[], &[root.join("protected")], None, false);
            access.set_temp(&base.join("scratch"));
            access.protect_store(&home).unwrap();
            Self { base, root, home, access }
        }
        fn open(&self) -> Journal {
            Journal::new(&self.root, &self.home, self.access.clone()).unwrap()
        }
    }
    impl Drop for Area {
        fn drop(&mut self) {
            let temp = wall::real(&std::env::temp_dir());
            if wall::real(&self.base).parent() == Some(&temp)
                && self.base.file_name().is_some_and(|s| s.to_string_lossy().starts_with("zarya-iterations-"))
            {
                let _ = fs::remove_dir_all(&self.base);
            }
        }
    }

    #[test]
    fn mixed_object_batches_detect_damaged_backups_and_preserve_order() {
        let a = Area::new();
        let mut journal = a.open();
        let names: Vec<_> = (0..275).map(|i| format!("item-{i:03}.mi")).collect();
        for (i, name) in names.iter().enumerate() {
            let data = if i % 3 == 0 { "shared".to_string() } else { format!("id-{i}") };
            fs::write(a.root.join(name), data).unwrap();
        }
        let first = journal.capture("initial").unwrap();
        assert_eq!(first.files.len(), names.len());
        assert!(first.skipped.is_empty());
        assert_eq!(fs::read_dir(journal.dir.join("objects")).unwrap().count(), 184);
        let before = journal.capture("before").unwrap();
        assert_eq!(before.id, journal.capture("before").unwrap().id);
        assert_eq!(first.files, before.files);
        let changed = a.root.join(&names[129]);
        fs::write(&changed, b"second").unwrap();
        assert!(!journal.matches(&before, &changed).unwrap());
        let after = journal.capture("after").unwrap();
        assert_ne!(after.files[&names[129]], first.files[&names[129]]);
        let shared = journal.dir.join("objects").join(&first.files[&names[0]]);
        fs::write(&shared, b"broken").unwrap();
        for kind in ["before", "after", "initial"] {
            assert!(journal.capture(kind).unwrap_err().contains("Damaged iteration object"));
        }
        let items: Vec<_> = (0..271).collect();
        assert_eq!(ordered(&items, |x| x * 5), items.iter().map(|x| x * 5).collect::<Vec<_>>());
    }

    #[test]
    fn different_data_must_not_share_a_checkpoint_object() {
        let mut tree = Tree::default();
        tree.data.insert("one".into(), (vec![9], "same".into()));
        tree.data.insert("two".into(), (vec![8], "same".into()));
        assert!(tree.objects().is_err());
    }

    #[cfg(feature = "blood")]
    #[test]
    fn manifest_eligibility_matches_reference() {
        let parts = ["", ".", "..", "...", "a.", "a ", ".Git", ".hG", ".svn", "NodE_modules",
            "__pycache__", "venv", ".VENV", ".pytest_cache", ".myPy_cache", ".ruff_cache", ".cache",
            "src", "target", ".env", ".env.test", ".env.Example", ".env.Sample", ".NPMRC", ".NETRC",
            "credentials.toml", "x.pyc", ".O", "b.rlib", ".rmeta", "x.EXE", ".dll", "x.so",
            "a.pem", "x.pfx", "x.p12", ".key", "a.obj", ".pdb", "a:b", "b\\c", "\n", "\0", "\u{7f}",
            "\u{80}", "\u{9f}", "\u{a0}", "Заря", "罗", "🐱"];
        for part in parts {
            assert_eq!(ignored_file(part), reference_ignored_file(part), "{part:?}");
            assert_eq!(ignored_dir(part), reference_ignored_dir(part), "{part:?}");
            for other in parts {
                for name in [format!("{part}/{other}"), format!("{part}{other}")] {
                    assert_eq!(valid(&name), reference_valid(&name), "{name:?}");
                    assert_eq!(eligible(&name), reference_eligible(&name), "{name:?}");
                }
            }
        }
        assert!(valid(&"x".repeat(4096)));
        assert!(!valid(&"x".repeat(4097)));
    }

    #[test]
    fn standard_digests() {
        assert_eq!(sha256(b""), "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855");
        assert_eq!(sha256(b"abc"), "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
        assert_eq!(
            sha256(b"abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq"),
            "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1"
        );
    }

    #[test]
    fn versions_share_bytes_and_extract_only_into_new_directory() {
        let a = Area::new();
        let mut journal = a.open();
        fs::create_dir(a.root.join("src")).unwrap();
        fs::write(a.root.join("src/снег.mi"), b"stage 2\r\n").unwrap();
        fs::write(a.root.join("copy.txt"), b"stage 2\r\n").unwrap();
        fs::write(a.root.join("asset"), b"\0\xff\x01").unwrap();
        let first = journal.capture("initial").unwrap();
        let other = journal.capture("checked").unwrap();
        assert_eq!(first.files, other.files);
        assert_ne!(first.id, other.id);
        assert_eq!(fs::read_dir(journal.dir.join("objects")).unwrap().count(), 2);
        assert_eq!(fs::read_dir(journal.dir.join("trees")).unwrap().count(), 1);
        let points = journal.list().unwrap();
        assert_eq!(points.len(), 2);
        assert!(points.iter().any(|p| p["kind"] == "checked" && p["files"] == 3));
        drop(journal);
        fs::write(a.root.join("copy.txt"), b"newer").unwrap();
        fs::remove_file(a.root.join("src/снег.mi")).unwrap();
        let journal = a.open();
        assert_eq!(journal.extract(&first.id, Path::new("restored"), &[]).unwrap(), 3);
        assert_eq!(fs::read(a.root.join("restored/src/снег.mi")).unwrap(), b"stage 2\r\n");
        assert_eq!(fs::read(a.root.join("restored/asset")).unwrap(), b"\0\xff\x01");
        assert_eq!(fs::read(a.root.join("copy.txt")).unwrap(), b"newer");
        assert!(journal.extract(&first.id, Path::new("restored"), &[]).is_err());
        assert!(journal.extract(&first.id, Path::new("missing/out"), &[]).is_err());
        assert!(journal.extract(&first.id, Path::new("../outside"), &[]).is_err());
        assert!(journal.extract(&first.id, &a.base.join("no-access"), &[]).is_err());
        assert!(journal.extract(&first.id, &a.home.join("out"), &[]).is_err());
        assert!(journal.extract("../anything", Path::new("out"), &[]).is_err());
        assert!(journal.extract(&first.id, Path::new("out"), &["../copy.txt".into()]).is_err());
        assert_eq!(journal.extract(&first.id, Path::new("single"), &["copy.txt".into()]).unwrap(), 1);
        assert!(!a.root.join("single/asset").exists());
    }

    #[test]
    fn direct_recheck_and_three_way_compare() {
        let a = Area::new();
        let mut journal = a.open();
        let file = a.root.join("source.mi");
        let missing = a.root.join("missing.mi");
        fs::write(&file, "old").unwrap();
        fs::write(a.root.join("gone.mi"), "gone").unwrap();
        let first = journal.capture("before").unwrap();
        assert!(journal.matches(&first, &file).unwrap());
        assert!(journal.matches(&first, &missing).unwrap());
        assert!(!journal.matches(&first, &a.root.join("node_modules/ignored")).unwrap());
        assert!(!journal.matches(&first, &a.root.join("protected/item")).unwrap());
        assert!(!journal.matches(&first, &a.base.join("other")).unwrap());
        fs::write(&file, "new").unwrap();
        fs::write(&missing, "added").unwrap();
        fs::remove_file(a.root.join("gone.mi")).unwrap();
        assert!(!journal.matches(&first, &file).unwrap());
        assert!(!journal.matches(&first, &missing).unwrap());
        let after = journal.capture("after").unwrap();
        assert_ne!(first.files["source.mi"], after.files["source.mi"]);
        fs::write(&file, "manual edit").unwrap();
        fs::remove_file(missing).unwrap();
        let plan = journal.compare_restore(&first.id, &after.id).unwrap();
        assert_eq!(plan["ready"], json!(["gone.mi"]));
        assert_eq!(plan["conflicts"], json!(["source.mi"]));
        assert_eq!(plan["unchanged"], json!(["missing.mi"]));
        assert_eq!(fs::read(file).unwrap(), b"manual edit");
    }

    #[test]
    fn bounds_ignored_files_and_links() {
        let a = Area::new();
        assert!(Journal::new(&a.root, &a.root.join("private"), a.access.clone()).is_err());
        let mut journal = a.open();
        for dir in [".git", "__pycache__", "protected"] {
            fs::create_dir(a.root.join(dir)).unwrap();
            fs::write(a.root.join(dir).join("hidden.txt"), "ignore").unwrap();
        }
        fs::write(a.root.join(".env"), "secret").unwrap();
        fs::write(a.root.join("kept"), "source").unwrap();
        let too_big = a.root.join("large");
        File::create(&too_big).unwrap().set_len(MAX_FILE + 1).unwrap();
        let first = journal.capture("initial").unwrap();
        assert_eq!(first.files.len(), 1);
        assert!(first.files.contains_key("kept"));
        for name in ["large", "protected"] {
            assert!(first.skipped.contains(&name.to_string()));
        }
        fs::remove_file(too_big).unwrap();
        assert!(!journal.matches(&first, &a.root.join("large")).unwrap());
        assert!(journal.extract(&first.id, Path::new("full"), &[]).is_err());
        assert_eq!(journal.extract(&first.id, Path::new("partial"), &["kept".into()]).unwrap(), 1);
    }

    #[test]
    fn inputs_are_not_classified_by_language_or_ambiguous_suffixes() {
        let a = Area::new();
        let mut journal = a.open();
        let originals: &[(&str, &[u8])] = &[
            ("assets/mesh.obj", b"v 0 0 0\nv 1 0 0\nv 0 1 0\nf 1 2 3\n"),
            ("data/structure.PDB", b"ATOM      1\n"),
            ("fixtures/opaque.mbc", b"\0\xfe\xff"),
            ("src/target/rule.rs", b"fn rule() {}"),
            ("target/part.proto", b"syntax = \"proto3\";"),
            ("Makefile", b"all:\n\t@true\n"),
            ("run.unfamiliar", b"opaque"),
            ("src/.env.example", b"SAMPLE=demo\n"),
        ];
        for &(name, data) in originals {
            let path = a.root.join(name);
            fs::create_dir_all(path.parent().unwrap()).unwrap();
            fs::write(path, data).unwrap();
        }
        let excluded = ["data/.env.prod", "data/service.p12", "data/k.PEM", "data/key.key", "data/bytecode.pyc"];
        for name in excluded {
            fs::write(a.root.join(name), b"not for storage").unwrap();
        }
        let first = journal.capture("initial").unwrap();
        assert!(first.skipped.is_empty());
        assert_eq!(first.files.len(), originals.len());
        for name in excluded {
            assert!(!journal.matches(&first, &a.root.join(name)).unwrap());
        }
        for &(name, _) in originals {
            assert!(journal.matches(&first, &a.root.join(name)).unwrap(), "{name}");
        }
        let dest = a.root.join("restored");
        assert_eq!(journal.extract(&first.id, &dest, &[]).unwrap(), originals.len());
        for &(name, data) in originals {
            assert_eq!(fs::read(dest.join(name)).unwrap(), data, "{name}");
        }
    }

    #[test]
    fn tagged_build_cache_does_not_hide_an_existing_source_directory() {
        let a = Area::new();
        let mut journal = a.open();
        let tag = b"Signature: 8a477f597d28d172789f06886806bc55\n# build cache\n";
        for name in ["crate/target", "src/target"] {
            let path = a.root.join(name);
            fs::create_dir_all(&path).unwrap();
            fs::write(path.join("CACHEDIR.TAG"), if name.starts_with("crate") { &tag[..] } else { b"unknown" }).unwrap();
            fs::write(path.join("data"), "keep source").unwrap();
        }
        let first = journal.capture("initial").unwrap();
        assert!(first.skipped.is_empty());
        assert!(!first.files.contains_key("crate/target/data"));
        assert!(!journal.matches(&first, &a.root.join("crate/target/absent")).unwrap());
        assert!(first.files.contains_key("src/target/data"));
        fs::write(a.root.join("src/target/CACHEDIR.TAG"), tag).unwrap();
        let next = journal.capture("after").unwrap();
        assert!(next.files.contains_key("src/target/data"));
    }

    #[cfg(unix)]
    #[test]
    fn nonportable_sibling_does_not_break_recovery_of_valid_files() {
        let a = Area::new();
        let mut journal = a.open();
        fs::write(a.root.join("a:b"), "nonportable").unwrap();
        fs::write(a.root.join("valid"), "preserved").unwrap();
        let snap = journal.capture("initial").unwrap();
        assert_eq!(snap.skipped, ["."]);
        assert!(journal.matches(&snap, &a.root.join("valid")).unwrap());
        assert!(!journal.matches(&snap, &a.root.join("missing")).unwrap());
        assert!(journal.extract(&snap.id, Path::new("full"), &[]).is_err());
        assert_eq!(journal.extract(&snap.id, Path::new("single"), &["valid".into()]).unwrap(), 1);
    }

    #[test]
    fn hard_links_are_never_captured() {
        let a = Area::new();
        let mut journal = a.open();
        fs::write(a.root.join("one"), "linked").unwrap();
        if let Err(e) = fs::hard_link(a.root.join("one"), a.root.join("two")) {
            if cfg!(windows) && e.kind() == io::ErrorKind::PermissionDenied {
                eprintln!("Host disallows creating a Windows hard link");
                return;
            }
            panic!("{e}")
        }
        let first = journal.capture("initial").unwrap();
        assert!(first.files.is_empty());
        assert_eq!(first.skipped, ["one", "two"]);
    }

    #[test]
    fn repeated_observations_reuse_points_in_one_task() {
        let a = Area::new();
        let mut journal = a.open();
        fs::write(a.root.join("x.mi"), "same source").unwrap();
        for _ in 0..8 {
            journal.capture("before").unwrap();
            journal.capture("after").unwrap();
        }
        let usage = journal.dir.join("usage.json");
        let value: Value = serde_json::from_slice(&fs::read(&usage).unwrap()).unwrap();
        assert_eq!(value[1], 2);
        journal.capture("initial").unwrap();
        journal.capture("before").unwrap();
        let value: Value = serde_json::from_slice(&fs::read(usage).unwrap()).unwrap();
        assert_eq!(value[1], 4);
        assert_eq!(journal.list().unwrap().len(), 4);
    }

    #[test]
    fn profile_repeated_observations() {
        let a = Area::new();
        let mut journal = a.open();
        for i in 0..24 {
            fs::write(a.root.join(format!("source{i}.mi")), vec![i as u8; 4096]).unwrap();
        }
        fs::write(a.root.join("font.bdf"), vec![0x41; 600 * 1024]).unwrap();
        journal.capture("initial").unwrap();
        let mut samples = Vec::new();
        for i in 0..100 {
            let start = Instant::now();
            journal.capture(if i % 2 == 0 { "before" } else { "after" }).unwrap();
            samples.push(start.elapsed().as_micros());
        }
        samples.sort();
        eprintln!("100 captures, 25 unchanged files, 696 KiB, µs (p50, p95) = ({}, {})", samples[49], samples[94]);
        assert_eq!(journal.list().unwrap().len(), 3);
    }

    #[test]
    fn changed_mode_or_type_is_not_the_same_file() {
        let a = Area::new();
        let mut journal = a.open();
        let file = a.root.join("file");
        fs::write(&file, b"ok").unwrap();
        let initial = journal.capture("initial").unwrap();
        let original = fs::metadata(&file).unwrap().permissions();
        let mut read_only = original.clone();
        read_only.set_readonly(true);
        fs::set_permissions(&file, read_only).unwrap();
        let equal = journal.matches(&initial, &file).unwrap();
        fs::set_permissions(&file, original).unwrap();
        assert!(!equal);
        fs::remove_file(&file).unwrap();
        fs::create_dir(&file).unwrap();
        assert!(!journal.matches(&initial, &file).unwrap());
    }

    #[test]
    fn same_length_corruption_blocks_point_reuse_and_publication() {
        let a = Area::new();
        let mut journal = a.open();
        fs::write(a.root.join("x.mi"), b"one").unwrap();
        let snap = journal.capture("before").unwrap();
        let point = journal.point(&snap.id).unwrap();
        let usage = journal.dir.join("usage.json");
        let prior = fs::read(&usage).unwrap();
        for (kind, path) in [
            ("object", journal.dir.join("objects").join(&snap.files["x.mi"])),
            ("tree", journal.dir.join("trees").join(point["tree"].as_str().unwrap())),
        ] {
            let original = fs::read(&path).unwrap();
            let mut damaged = original.clone();
            damaged[0] ^= 1;
            fs::write(&path, &damaged).unwrap();
            for action in ["before", "checked"] {
                let error = journal.capture(action).unwrap_err();
                assert!(error.contains(&format!("Damaged iteration {kind}")), "{error}");
                assert_eq!(journal.list().unwrap().len(), 1);
                assert_eq!(fs::read(&usage).unwrap(), prior);
                assert_eq!(fs::read(&path).unwrap(), damaged);
            }
            fs::write(&path, original).unwrap();
        }
        assert_eq!(journal.capture("before").unwrap().id, snap.id);
        assert_ne!(journal.capture("checked").unwrap().id, snap.id);
    }

    #[test]
    fn corrupted_content_fails_before_extraction_and_quotas_preserve_points() {
        let a = Area::new();
        let mut journal = a.open();
        fs::write(a.root.join("x"), "one").unwrap();
        let snap = journal.capture("before").unwrap();
        fs::write(journal.dir.join("usage.json"), format!("[{MAX_STORE},1]")).unwrap();
        assert!(journal.capture("after").is_err());
        assert_eq!(journal.list().unwrap().len(), 1);
        let object = journal.dir.join("objects").join(&snap.files["x"]);
        fs::write(&object, "two").unwrap();
        assert!(journal.extract(&snap.id, Path::new("copy"), &[]).is_err());
        assert!(!a.root.join("copy").exists());
        let point = journal.dir.join("points").join(&snap.id);
        fs::write(point, "{}").unwrap();
        assert!(journal.list().is_err());
    }

    #[test]
    fn two_writers_one_project_and_audit() {
        let a = Area::new();
        fs::write(a.root.join("test.mi"), "print(1);").unwrap();
        let other = a.open();
        std::thread::scope(|scope| {
            for mut j in [a.open(), a.open()] {
                scope.spawn(move || {
                    for n in 0..4 {
                        let snap = j.capture("incident").unwrap();
                        j.record(&json!({"id":snap.id,"number":n})).unwrap();
                    }
                });
            }
        });
        let points = other.list().unwrap();
        assert_eq!(points.len(), 8);
        assert_eq!(fs::read_dir(other.dir.join("objects")).unwrap().count(), 1);
        let lines = fs::read_to_string(other.dir.join("events.jsonl")).unwrap();
        assert_eq!(lines.lines().count(), 8);
        for line in lines.lines() {
            let value: Value = serde_json::from_str(line).unwrap();
            assert!(points.iter().any(|p| p["id"] == value["id"]));
        }
    }

    #[cfg(unix)]
    #[test]
    fn symlinks_and_executable_bit() {
        use std::os::unix::fs::{PermissionsExt, symlink};
        let a = Area::new();
        let mut journal = a.open();
        let file = a.root.join("build.sh");
        fs::write(&file, b"exit 1").unwrap();
        fs::set_permissions(&file, fs::Permissions::from_mode(0o751)).unwrap();
        symlink(&a.base, a.root.join("link")).unwrap();
        let snap = journal.capture("initial").unwrap();
        assert_eq!(snap.skipped, ["link"]);
        assert!(journal.extract(&snap.id, Path::new("link/out"), &["build.sh".into()]).is_err());
        journal.extract(&snap.id, Path::new("restored"), &["build.sh".into()]).unwrap();
        assert_eq!(mode(&fs::metadata(a.root.join("restored/build.sh")).unwrap()), 0o751);
        assert!(Journal::new(&a.root, &a.root.join("link/private"), a.access.clone()).is_err());
    }
}
