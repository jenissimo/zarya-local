//! Snapshots of the open folders before and after every task, in a git store of their own for each folder.
//! The project's own .git, its index and its settings are never touched.
use crate::agent::Step;
use crate::{shell, state};
use serde_json::{Value, json};
use std::collections::{BTreeSet, HashSet};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::atomic::{AtomicBool, AtomicU32, Ordering};
use std::sync::mpsc::{Receiver, Sender, channel};
use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

/// Bigger files are left out: they would make every snapshot slow.
const MAX_FILE: u64 = 50 << 20;
const MAX_TASKS: usize = 50;
const JUNK: &str = "target/\nnode_modules/\n.venv/\nvenv/\n__pycache__/\n";
/// Files are kept byte for byte, whatever the .gitattributes of the project say about line ends and filters.
const RAW: &str = "* -text -filter -ident !eol !working-tree-encoding\n";
const CONFIG: &str = "[core]\n\trepositoryformatversion = 0\n\tbare = false\n\tautocrlf = false\n\tlongpaths = true\n\tfilemode = false\n\tcompression = 1\n";
/// The tree without files. Git knows it by heart.
const EMPTY: &str = "4b825dc642cb6eb9a060e54bf8d69288fbee4904";

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Way {
    Undo,
    Redo,
}

#[derive(Clone, Copy, PartialEq, Debug)]
enum Kind {
    New,
    Gone,
    Edit,
}

#[derive(Clone, PartialEq, Debug)]
struct Change {
    path: String,
    kind: Kind,
    /// Unknown for what is not text.
    lines: Option<(u64, u64)>,
}

#[derive(Clone)]
struct Task {
    at: u64,
    /// The project it was done from. A folder can be open in several.
    by: String,
    prompt: String,
    /// Git trees.
    before: String,
    after: Option<String>,
    undone: bool,
}

struct Store {
    root: PathBuf,
    dir: PathBuf,
    git: PathBuf,
    /// Our own: two sessions in one folder must not wait for each other's lock.
    index: PathBuf,
    /// Files that the last snapshot left out: too big, or locked by another program.
    skipped: Vec<String>,
}

fn text(data: &[u8]) -> String {
    String::from_utf8_lossy(data).into_owned()
}

fn names(data: &[u8]) -> Vec<String> {
    data.split(|&b| b == 0).filter(|name| !name.is_empty()).map(text).collect()
}

fn joined<'a>(names: impl IntoIterator<Item = &'a String>) -> Vec<u8> {
    names.into_iter().flat_map(|name| name.bytes().chain([0])).collect()
}

fn failed(what: &Path) -> impl Fn(std::io::Error) -> String + '_ {
    move |why| format!("{}: {why}", what.display())
}

impl Store {
    fn new(root: &Path, home: &Path, git: &Path) -> Store {
        let dir = home.join(state::label(root));
        Store { root: root.into(), index: dir.join(format!("index-{}", std::process::id())), dir, git: git.into(), skipped: Vec::new() }
    }

    fn git_in(&self, cwd: &Path, index: &Path, args: &[&str], input: &[u8]) -> Result<Vec<u8>, String> {
        let mut command = Command::new(&self.git);
        command.args(args).current_dir(cwd);
        command.envs([("GIT_DIR", self.dir.as_path()), ("GIT_WORK_TREE", cwd), ("GIT_INDEX_FILE", index)]);
        command.env("GIT_CONFIG_NOSYSTEM", "1").env("GIT_CONFIG_GLOBAL", if cfg!(windows) { "NUL" } else { "/dev/null" });
        command.stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::piped());
        #[cfg(windows)]
        {
            use windows_sys::Win32::System::Threading::{BELOW_NORMAL_PRIORITY_CLASS, CREATE_NO_WINDOW};
            std::os::windows::process::CommandExt::creation_flags(&mut command, CREATE_NO_WINDOW | BELOW_NORMAL_PRIORITY_CLASS);
        }
        let mut child = command.spawn().map_err(failed(&self.git))?;
        let mut stdin = child.stdin.take();
        let out = std::thread::scope(|scope| {
            scope.spawn(move || stdin.take().map(|mut pipe| pipe.write_all(input)));
            child.wait_with_output()
        });
        let out = out.map_err(failed(&self.git))?;
        if out.status.success() {
            return Ok(out.stdout);
        }
        let said = text(&out.stderr);
        Err(said.trim().lines().last().map(String::from).unwrap_or_else(|| format!("git {}: {}", args[0], out.status)))
    }
    fn git(&self, args: &[&str], input: &[u8]) -> Result<Vec<u8>, String> {
        self.git_in(&self.root, &self.index, args, input)
    }

    fn write(&self, name: &str, data: &str) -> Result<(), String> {
        let path = self.dir.join(name);
        std::fs::create_dir_all(path.parent().unwrap_or(&self.dir)).and_then(|_| std::fs::write(&path, data)).map_err(failed(&path))
    }

    fn open(&self) -> Result<(), String> {
        if self.index.exists() {
            return Ok(());
        }
        if !self.dir.join("root.txt").exists() {
            // What `git init` would make, without starting it.
            std::fs::create_dir_all(self.dir.join("objects")).map_err(failed(&self.dir))?;
            let more = if cfg!(windows) { "\tignorecase = true\n\tsymlinks = false\n" } else { "" };
            let files = [("refs/trees/keep", ""), ("info/exclude", JUNK), ("info/attributes", RAW), ("HEAD", "ref: refs/heads/none\n"), ("config", &format!("{CONFIG}{more}"))];
            for (name, data) in files {
                self.write(name, data)?;
            }
            let _ = std::fs::remove_file(self.dir.join("refs/trees/keep"));
            self.write("root.txt", &self.root.to_string_lossy())?;
        }
        for entry in std::fs::read_dir(&self.dir).into_iter().flatten().flatten() {
            let old = entry.metadata().and_then(|m| m.modified()).is_ok_and(|at| at.elapsed().is_ok_and(|age| age > Duration::from_secs(86400)));
            if old && entry.file_name().to_string_lossy().starts_with("index-") {
                let _ = std::fs::remove_file(entry.path());
            }
        }
        // The file times of the last snapshot save reading every file again.
        let _ = std::fs::copy(self.dir.join("index"), &self.index);
        Ok(())
    }

    /// Files that git would not ignore. It lists a repository inside as one folder, so that gets a pass of its own.
    fn list(&self, folder: &str) -> Result<Vec<String>, String> {
        let found = self.git_in(&self.root.join(folder), &self.dir.join("no-index"), &["ls-files", "-z", "-o", "--exclude-standard"], b"")?;
        let mut all = Vec::new();
        for name in names(&found) {
            let path = format!("{folder}{name}");
            if !name.ends_with('/') {
                all.push(path);
            } else if self.root.join(&path).join(".git").exists() {
                all.extend(self.list(&path)?);
            }
        }
        Ok(all)
    }

    fn snap(&mut self) -> Result<String, String> {
        if !self.root.is_dir() {
            return Ok(EMPTY.into());
        }
        self.open()?;
        self.skipped.clear();
        let (found, stored) = std::thread::scope(|scope| {
            let found = scope.spawn(|| self.list(""));
            (found.join().unwrap_or_else(|_| Err("git ls-files".into())), self.git(&["ls-files", "-z"], b""))
        });
        let mut now: BTreeSet<String> = BTreeSet::new();
        for path in found? {
            match std::fs::symlink_metadata(self.root.join(&path)) {
                Ok(info) if info.is_file() && info.len() <= MAX_FILE => drop(now.insert(path)),
                Ok(info) if info.is_file() => self.skipped.push(path),
                _ => {}
            }
        }
        let old: Vec<String> = names(&stored?).into_iter().filter(|path| !now.contains(path)).collect();
        if !old.is_empty() {
            self.git(&["update-index", "-z", "--force-remove", "--stdin"], &joined(&old))?;
        }
        while !now.is_empty() {
            let Err(why) = self.git(&["update-index", "-z", "--add", "--replace", "--stdin"], &joined(&now)) else { break };
            // One unreadable file must not cost the whole snapshot.
            match why.split_once("Unable to process path ") {
                Some((_, path)) if now.remove(path) => self.skipped.push(path.into()),
                _ => return Err(why),
            }
        }
        let tree = text(&self.git(&["write-tree"], b"")?).trim().to_string();
        // Without a ref it would be garbage one day.
        self.write(&format!("refs/trees/{tree}"), &format!("{tree}\n"))?;
        let fresh = self.index.with_extension("copy");
        if std::fs::copy(&self.index, &fresh).is_ok() {
            let _ = std::fs::rename(fresh, self.dir.join("index"));
        }
        Ok(tree)
    }

    fn tasks(&self) -> Vec<Task> {
        let all: Value = std::fs::read(self.dir.join("tasks.json")).ok().and_then(|data| serde_json::from_slice(&data).ok()).unwrap_or_default();
        let word = |task: &Value, name: &str| task[name].as_str().unwrap_or_default().to_string();
        let task = |t: &Value| Task {
            at: t["at"].as_u64().unwrap_or(0),
            by: word(t, "by"),
            prompt: word(t, "prompt"),
            before: word(t, "before"),
            after: t["after"].as_str().map(String::from),
            undone: t["undone"] == true,
        };
        all.as_array().into_iter().flatten().map(task).collect()
    }
    fn save(&self, tasks: &[Task]) -> Result<(), String> {
        let all: Value = tasks.iter().map(|t| json!({ "at": t.at, "by": t.by, "prompt": t.prompt, "before": t.before, "after": t.after, "undone": t.undone })).collect();
        let fresh = format!("tasks-{}", std::process::id());
        self.write(&fresh, &all.to_string())?;
        std::fs::rename(self.dir.join(fresh), self.dir.join("tasks.json")).map_err(failed(&self.dir))
    }

    /// Before the agent starts.
    fn begin(&mut self, at: u64, by: &str, prompt: &str) -> Result<(), String> {
        let before = self.snap()?;
        let old = self.tasks();
        // An undone task cannot come back after new work.
        let mut tasks: Vec<Task> = old.iter().filter(|task| !task.undone).cloned().collect();
        if let Some(last) = tasks.last_mut() {
            last.after.get_or_insert_with(|| before.clone());
        }
        tasks.retain(|task| task.after.as_ref() != Some(&task.before));
        tasks.drain(..tasks.len().saturating_sub(MAX_TASKS - 1));
        let prompt = prompt.split_whitespace().collect::<Vec<_>>().join(" ").chars().take(80).collect();
        tasks.push(Task { at, by: by.into(), prompt, before, after: None, undone: false });
        self.save(&tasks)?;
        let used: HashSet<&String> = tasks.iter().flat_map(|task| [Some(&task.before), task.after.as_ref()]).flatten().collect();
        for tree in old.iter().flat_map(|task| [Some(&task.before), task.after.as_ref()]).flatten().filter(|tree| !used.contains(tree) && !tree.is_empty()) {
            let _ = std::fs::remove_file(self.dir.join("refs/trees").join(tree));
        }
        Ok(())
    }

    /// After the agent has stopped. Returns what the task has changed. Untouched means that it cannot have changed anything.
    fn end(&mut self, at: u64, touched: bool) -> Result<Vec<Change>, String> {
        let mut tasks = self.tasks();
        let Some(i) = tasks.iter().position(|task| task.at == at && !task.undone) else { return Ok(Vec::new()) };
        let after = if touched { self.snap()? } else { tasks[i].before.clone() };
        tasks[i].after = Some(after.clone());
        self.save(&tasks)?;
        self.compare(&tasks[i].before, &after)
    }

    fn compare(&self, from: &str, to: &str) -> Result<Vec<Change>, String> {
        if from == to {
            return Ok(Vec::new());
        }
        // From the store, the folder itself may be gone.
        let out = self.git_in(&self.dir, &self.index, &["diff-tree", "-r", "-z", "--no-renames", "--raw", "--numstat", from, to], b"")?;
        let mut changes: Vec<Change> = Vec::new();
        let all = names(&out);
        let mut all = all.iter();
        while let Some(part) = all.next() {
            if part.starts_with(':') {
                let kind = if part.ends_with('A') { Kind::New } else if part.ends_with('D') { Kind::Gone } else { Kind::Edit };
                changes.extend(all.next().map(|path| Change { path: path.clone(), kind, lines: None }));
            } else if let [added, removed, path] = part.splitn(3, '\t').collect::<Vec<_>>()[..] {
                if let Some(change) = changes.iter_mut().find(|change| change.path == path) {
                    change.lines = added.parse().ok().zip(removed.parse().ok());
                }
            }
        }
        Ok(changes)
    }

    fn task(&self, at: u64) -> Option<Task> {
        self.tasks().into_iter().find(|task| task.at == at)
    }

    /// The task that /undo or /redo would be about, if only this folder counted.
    fn next(&self, way: Way, by: &str) -> Option<Task> {
        let mut tasks = self.tasks().into_iter().filter(|task| task.by == by);
        match way {
            Way::Undo => tasks.filter(|task| !task.undone && task.after.as_ref() != Some(&task.before)).last(),
            Way::Redo => tasks.find(|task| task.undone),
        }
    }

    /// What it would write, and the files among them that somebody has changed after the task.
    fn plan(&mut self, way: Way, task: &Task) -> Result<(Vec<Change>, Vec<Change>), String> {
        let disk = self.snap()?;
        let after = task.after.as_ref().unwrap_or(&disk);
        let (from, to) = if way == Way::Undo { (after, &task.before) } else { (&task.before, after) };
        let paths = |changes: Vec<Change>| changes.into_iter().map(|change| change.path).collect::<HashSet<_>>();
        let (moved, left) = (paths(self.compare(from, &disk)?), paths(self.compare(to, &disk)?));
        Ok(self.compare(from, to)?.into_iter().filter(|change| left.contains(&change.path)).partition(|change| !moved.contains(&change.path)))
    }

    /// Writes the files of the other state, `later` ones too. Returns those that stayed as they were.
    fn shift(&mut self, way: Way, at: u64, ready: &[Change], later: &[Change]) -> Result<Vec<String>, String> {
        let mut tasks = self.tasks();
        let Some(i) = tasks.iter().position(|task| task.at == at) else { return Ok(Vec::new()) };
        let disk = self.snap()?;
        let task = &mut tasks[i];
        let after = task.after.get_or_insert_with(|| disk.clone()).clone();
        let target = if way == Way::Undo { task.before.clone() } else { after };
        // The way back must bring later edits back as well.
        if !later.is_empty() {
            if way == Way::Undo { task.after = Some(disk) } else { task.before = disk }
        }
        let changes: Vec<&Change> = ready.iter().chain(later).collect();
        let (gone, back): (Vec<&Change>, Vec<&Change>) = changes.iter().partition(|change| change.kind == Kind::Gone);
        if !back.is_empty() {
            for change in &back {
                let _ = std::fs::create_dir_all(self.root.join(&change.path).parent().unwrap_or(&self.root));
            }
            let other = self.dir.join(format!("restore-{}", std::process::id()));
            self.git_in(&self.root, &other, &["read-tree", &target], b"")?;
            // It reports a locked file and goes on with the others. What is left is found below.
            let _ = self.git_in(&self.root, &other, &["checkout-index", "-f", "-q", "-z", "--stdin"], &joined(back.iter().map(|change| &change.path)));
            let _ = std::fs::remove_file(other);
        }
        for change in gone {
            let path = self.root.join(&change.path);
            // Folders that held nothing else go as well.
            if std::fs::remove_file(&path).is_ok() {
                for folder in path.ancestors().skip(1).take_while(|folder| *folder != self.root) {
                    if std::fs::remove_dir(folder).is_err() {
                        break;
                    }
                }
            }
        }
        let now = self.snap()?;
        let left: HashSet<String> = self.compare(&target, &now)?.into_iter().map(|change| change.path).collect();
        let failed: Vec<String> = changes.iter().map(|change| change.path.clone()).filter(|path| left.contains(path)).collect();
        // The same command can be repeated once the file is free.
        if failed.is_empty() {
            tasks[i].undone = way == Way::Undo;
        }
        self.save(&tasks)?;
        Ok(failed)
    }
}

impl Drop for Store {
    fn drop(&mut self) {
        let _ = std::fs::remove_file(&self.index);
    }
}

enum Job {
    /// The first snapshot of a folder takes the longest, so it is made while the user still writes.
    Warm(Vec<PathBuf>),
    /// The number says which task of this session it is.
    Begin(u32, String, Vec<PathBuf>),
    /// One more folder in the middle of a task.
    Open(PathBuf),
    End,
    Diff(String),
    Move(Way),
    Quit(Sender<()>),
}

/// The snapshots of a session, on a thread of their own. What there is to say goes the same way as the steps of the agent.
#[derive(Clone)]
pub struct Snaps {
    jobs: Sender<Job>,
    /// Snapshots that a change of files has to wait for.
    due: Arc<(Mutex<u32>, Condvar)>,
    /// The agent has done something that can change files.
    touched: Arc<AtomicBool>,
    /// How many tasks have begun.
    count: Arc<AtomicU32>,
}

impl Snaps {
    pub fn new(project: &Path, home: PathBuf, tell: impl Fn(Step) + Send + 'static) -> Snaps {
        let (jobs, receive) = channel();
        let due = Arc::new((Mutex::new(0), Condvar::new()));
        let touched = Arc::new(AtomicBool::new(false));
        let count = Arc::new(AtomicU32::new(0));
        let keeper = Keeper { touched: touched.clone(), count: count.clone(), project: project.into(), home, git: PathBuf::new(), stores: Vec::new(), task: None, tell: Box::new(tell), due: due.clone(), warned: false };
        std::thread::spawn(move || keeper.run(receive));
        Snaps { jobs, due, touched, count }
    }

    pub fn warm(&self, folders: Vec<PathBuf>) {
        let _ = self.jobs.send(Job::Warm(folders));
    }
    pub fn begin(&self, prompt: &str, folders: Vec<PathBuf>) {
        *self.due.0.lock().unwrap() += 1;
        let number = self.count.fetch_add(1, Ordering::SeqCst) + 1;
        let _ = self.jobs.send(Job::Begin(number, prompt.into(), folders));
    }
    pub fn open(&self, folder: &Path) {
        *self.due.0.lock().unwrap() += 1;
        let _ = self.jobs.send(Job::Open(folder.into()));
    }
    pub fn end(&self) {
        let _ = self.jobs.send(Job::End);
    }
    pub fn diff(&self, path: &str) {
        let _ = self.jobs.send(Job::Diff(path.into()));
    }
    /// Ends with `Step::Moved`.
    pub fn shift(&self, way: Way) {
        let _ = self.jobs.send(Job::Move(way));
    }

    /// Before a change: whether everything is stored that has to be.
    pub fn wait(&self, limit: Duration) -> bool {
        self.touched.store(true, Ordering::SeqCst);
        let count = self.due.0.lock().unwrap();
        self.due.1.wait_timeout_while(count, limit, |count| *count > 0).is_ok_and(|(count, _)| *count == 0)
    }
    /// The task goes on without.
    pub fn waive(&self) {
        *self.due.0.lock().unwrap() = 0;
    }

    /// Lets the last snapshot come to its end.
    pub fn close(self, limit: Duration) {
        let (done, wait) = channel();
        let _ = self.jobs.send(Job::Quit(done));
        let _ = wait.recv_timeout(limit);
    }
}

fn listed(changes: &[(String, &Change)], most: usize) -> String {
    let mut lines: Vec<String> = changes.iter().take(most).map(|(path, change)| {
        let mark = match change.kind {
            Kind::New => '+',
            Kind::Gone => '-',
            Kind::Edit => ' ',
        };
        let count = match change.lines {
            Some((added, 0)) => format!("  +{added}"),
            Some((0, removed)) => format!("  −{removed}"),
            Some((added, removed)) => format!("  +{added} −{removed}"),
            None => String::new(),
        };
        format!("{mark} {path}{count}")
    }).collect();
    if changes.len() > most {
        lines.push(tr!("  and {} more", changes.len() - most));
    }
    lines.join("\n")
}

struct Keeper {
    project: PathBuf,
    home: PathBuf,
    git: PathBuf,
    stores: Vec<Store>,
    /// The task that runs, and its text.
    task: Option<(u64, String)>,
    tell: Box<dyn Fn(Step) + Send>,
    due: Arc<(Mutex<u32>, Condvar)>,
    touched: Arc<AtomicBool>,
    count: Arc<AtomicU32>,
    warned: bool,
}

impl Keeper {
    fn run(mut self, jobs: Receiver<Job>) {
        self.git = shell::git();
        while let Ok(job) = jobs.recv() {
            match job {
                Job::Warm(folders) => {
                    self.folders(&folders);
                    self.stores.iter_mut().for_each(|store| drop(store.snap()));
                }
                // The next task has begun already, so this one is over and has touched nothing: it would have waited.
                Job::Begin(number, ..) if number < self.count.load(Ordering::SeqCst) => {
                    self.task = None;
                    self.ready();
                }
                Job::Begin(_, prompt, folders) => {
                    self.folders(&folders);
                    let at = SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_millis() as u64;
                    self.task = Some((at, prompt));
                    // The agent cannot have touched anything yet: it waits for this.
                    self.touched.store(false, Ordering::SeqCst);
                    self.begin(0);
                    self.ready();
                }
                Job::Open(folder) => {
                    let known = self.stores.len();
                    let mut all: Vec<PathBuf> = self.stores.iter().map(|store| store.root.clone()).collect();
                    all.push(folder);
                    self.folders(&all);
                    self.begin(known);
                    self.ready();
                }
                Job::End => self.end(),
                Job::Diff(path) => {
                    if let Err(why) = self.diff(&path) {
                        self.note(tr!("It did not work: {}", why), true);
                    }
                }
                Job::Move(way) => {
                    let aside = self.shift(way).unwrap_or_else(|why| {
                        self.note(tr!("It did not work: {}", why), true);
                        None
                    });
                    (self.tell)(Step::Moved(aside));
                }
                Job::Quit(done) => {
                    self.stores.clear();
                    let _ = done.send(());
                    return;
                }
            }
        }
    }

    fn note(&self, text: String, bad: bool) {
        (self.tell)(Step::Notice(text, bad));
    }

    fn ready(&self) {
        let mut due = self.due.0.lock().unwrap();
        *due = due.saturating_sub(1);
        self.due.1.notify_all();
    }

    /// One store for each folder that does not lie in another one.
    fn folders(&mut self, folders: &[PathBuf]) {
        self.stores.retain(|store| folders.contains(&store.root));
        for folder in folders {
            let inside = folders.iter().any(|other| other != folder && folder.starts_with(other));
            if !inside && !self.stores.iter().any(|store| store.root == *folder) {
                self.stores.push(Store::new(folder, &self.home, &self.git));
            }
        }
    }

    fn begin(&mut self, from: usize) {
        let Some((at, prompt)) = self.task.clone() else { return };
        let by = self.project.to_string_lossy().into_owned();
        let mut skipped = Vec::new();
        for i in from..self.stores.len() {
            match self.stores[i].begin(at, &by, &prompt) {
                Ok(()) => skipped.extend(self.stores[i].skipped.iter().cloned()),
                Err(why) => self.note(tr!("There is no snapshot, /undo cannot take this task back: {}", why), true),
            }
        }
        if !skipped.is_empty() && !std::mem::replace(&mut self.warned, true) {
            let more = if skipped.len() > 3 { tr!(" and {} more", skipped.len() - 3) } else { String::new() };
            self.note(tr!("Not in the snapshot (over 50 MB or in use): {}{}", skipped[..skipped.len().min(3)].join(", "), more), true);
        }
    }

    /// The path as the user knows it.
    fn shown(&self, store: &Store, path: &str) -> String {
        if store.root == self.project { path.into() } else { store.root.join(path).display().to_string() }
    }

    fn show(&self, title: &str, changes: &[(String, &Change)], hint: &str, rows: usize) {
        let (added, removed) = changes.iter().filter_map(|(_, change)| change.lines).fold((0, 0), |(a, r), (more, less)| (a + more, r + less));
        let what = tr!("{} file, lines +{} −{}{}|{} files, lines +{} −{}{}", changes.len(), added, removed, hint);
        (self.tell)(Step::Show { title: title.into(), what, body: listed(changes, 200), rows });
    }

    fn end(&mut self) {
        let Some((at, _)) = self.task.take() else { return };
        let touched = self.touched.load(Ordering::SeqCst);
        let mut all = Vec::new();
        for i in 0..self.stores.len() {
            match self.stores[i].end(at, touched) {
                Ok(changes) => all.extend(changes.into_iter().map(|change| (self.shown(&self.stores[i], &change.path), change))),
                Err(why) => self.note(tr!("There is no snapshot after the task: {}", why), true),
            }
        }
        if !all.is_empty() {
            let all: Vec<(String, &Change)> = all.iter().map(|(path, change)| (path.clone(), change)).collect();
            self.show(&tr!("changed"), &all, &tr!(" · /diff FILE shows it, /undo takes it back"), 6);
        }
        for store in self.stores.iter().filter(|_| touched) {
            // Packs once thousands of loose objects have piled up, otherwise it does nothing.
            let _ = store.git(&["gc", "--auto", "-q"], b"");
        }
    }

    fn diff(&mut self, path: &str) -> Result<(), String> {
        let by = self.project.to_string_lossy().into_owned();
        let mut all = Vec::new();
        for i in 0..self.stores.len() {
            let Some(task) = self.stores[i].tasks().into_iter().rfind(|task| task.by == by && !task.undone) else { continue };
            let disk = self.stores[i].snap()?;
            let store = &self.stores[i];
            if path.is_empty() {
                all.extend(store.compare(&task.before, &disk)?.into_iter().map(|change| (self.shown(store, &change.path), change)));
                continue;
            }
            let full = crate::wall::real(&self.project.join(path));
            let Ok(inner) = full.strip_prefix(&store.root) else { continue };
            let inner = inner.to_string_lossy().replace('\\', "/");
            let patch = text(&store.git(&["--literal-pathspecs", "diff", "--no-color", "--no-renames", &task.before, &disk, "--", &inner], b"")?);
            if !patch.is_empty() {
                let body: Vec<&str> = patch.lines().filter(|line| !["diff --git", "index ", "--- ", "+++ ", "new file mode", "deleted file mode"].iter().any(|head| line.starts_with(head))).collect();
                (self.tell)(Step::Show { title: tr!("difference"), what: path.into(), body: body.join("\n"), rows: 60 });
                return Ok(());
            }
        }
        if all.is_empty() {
            self.note(if path.is_empty() { tr!("Nothing has changed since the last task began") } else { tr!("It has not changed since the task began: {}", path) }, false);
        } else {
            let all: Vec<(String, &Change)> = all.iter().map(|(path, change)| (path.clone(), change)).collect();
            self.show(&tr!("changed"), &all, &tr!(" since the last task began"), 60);
        }
        Ok(())
    }

    fn ask(&self, text: String, options: Vec<String>) -> Option<String> {
        let (answer, wait) = channel();
        (self.tell)(Step::Ask { text, options, free: false, answer });
        wait.recv().ok().flatten()
    }

    /// Returns what the model has to know.
    fn shift(&mut self, way: Way) -> Result<Option<String>, String> {
        let undo = way == Way::Undo;
        let by = self.project.to_string_lossy().into_owned();
        let known: Vec<Task> = self.stores.iter().filter_map(|store| store.next(way, &by)).collect();
        let Some(task) = (if undo { known.iter().max_by_key(|task| task.at) } else { known.iter().min_by_key(|task| task.at) }).cloned() else {
            self.note(if undo { tr!("There is nothing to undo") } else { tr!("Nothing was undone") }, false);
            return Ok(None);
        };
        let mut plans = Vec::new();
        for i in 0..self.stores.len() {
            if let Some(task) = self.stores[i].task(task.at).filter(|task| task.undone != undo) {
                plans.push((i, self.stores[i].plan(way, &task)?));
            }
        }
        let pick = |late: bool| -> Vec<(String, &Change)> {
            plans.iter().flat_map(|(i, (ready, clash))| if late { clash } else { ready }.iter().map(|change| (self.shown(&self.stores[*i], &change.path), change))).collect()
        };
        let (ready, clash) = (pick(false), pick(true));
        let name = if task.prompt.is_empty() { tr!("without a text") } else { format!("«{}»", task.prompt) };
        let mut late = false;
        if !clash.is_empty() {
            let (others, all) = (tr!("only the other files ({})", ready.len()), tr!("all: later changes in these files go too, /redo brings them back"));
            let mut options = if ready.is_empty() { Vec::new() } else { vec![others.clone()] };
            options.extend([all.clone(), tr!("touch nothing")]);
            let files = listed(&clash, 10);
            let text = if undo { tr!("These files have changed since the task {}:\n{}", name, files) } else { tr!("These files have changed since the task {} was undone:\n{}", name, files) };
            match self.ask(text, options) {
                Some(said) if said == all => late = true,
                Some(said) if said == others => {}
                _ => return Ok(None),
            }
        } else if !ready.is_empty() {
            let (files, yes) = (listed(&ready, 10), tr!("yes"));
            let text = if undo { tr!("Undo the task {}?\n{}", name, files) } else { tr!("Bring the task {} back?\n{}", name, files) };
            if self.ask(text, vec![yes.clone(), tr!("no")]) != Some(yes) {
                return Ok(None);
            }
        }
        let files: Vec<(String, Change)> = ready.iter().chain(if late { &clash[..] } else { &[] }).map(|(path, change)| (path.clone(), (*change).clone())).collect();
        let mut stuck = Vec::new();
        for (i, (ready, clash)) in &plans {
            stuck.extend(self.stores[*i].shift(way, task.at, ready, if late { clash } else { &[] })?);
        }
        if !stuck.is_empty() {
            self.note(tr!("Not written, another program may be using them: {}. Close it and try again", stuck[..stuck.len().min(5)].join(", ")), true);
        }
        let all: Vec<(String, &Change)> = files.iter().map(|(path, change)| (path.clone(), change)).collect();
        let (title, hint) = if undo { (tr!("undone"), tr!(" · /redo brings it back")) } else { (tr!("brought back"), String::new()) };
        self.show(&title, &all, &hint, 6);
        if files.is_empty() {
            return Ok(None);
        }
        let paths: Vec<&str> = files.iter().take(40).map(|(path, _)| &path[..]).collect();
        Ok(Some(format!("The user {} the changes of the task {name}. Files on disk changed: {}. Read them again before editing.", if undo { "rolled back" } else { "restored" }, paths.join(", "))))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn read(path: PathBuf) -> String {
        std::fs::read_to_string(path).unwrap_or("gone".into())
    }

    #[test]
    fn there_and_back() {
        let base = std::env::temp_dir().join(format!("zarya-snaps-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&base);
        let root = base.join("проект");
        std::fs::create_dir_all(root.join("src")).unwrap();
        let put = |name: &str, data: &str| {
            std::fs::create_dir_all(root.join(name).parent().unwrap()).unwrap();
            std::fs::write(root.join(name), data).unwrap();
        };
        put("src/a.txt", "one\r\ntwo\n");
        put("старый файл.txt", "old");
        put("node_modules/x.js", "junk");
        let mut store = Store::new(&root, &base.join("home"), &shell::git());
        let by = "me";
        store.begin(1, by, "first\n task").unwrap();
        put("src/a.txt", "one\r\nthree\nfour\n");
        put("new/deep/b.txt", "b\n");
        std::fs::remove_file(root.join("старый файл.txt")).unwrap();
        let mut changes = store.end(1, true).unwrap();
        changes.sort_by(|a, b| a.path.cmp(&b.path));
        let change = |path: &str, kind, lines| Change { path: path.into(), kind, lines: Some(lines) };
        assert_eq!(changes, [change("new/deep/b.txt", Kind::New, (1, 0)), change("src/a.txt", Kind::Edit, (2, 1)), change("старый файл.txt", Kind::Gone, (0, 1))]);

        let task = store.next(Way::Undo, by).unwrap();
        assert!(task.prompt == "first task" && store.next(Way::Redo, by).is_none() && store.next(Way::Undo, "other").is_none());
        let (ready, clash) = store.plan(Way::Undo, &task).unwrap();
        assert!(ready.len() == 3 && clash.is_empty());
        assert!(store.shift(Way::Undo, 1, &ready, &clash).unwrap().is_empty());
        assert_eq!((&read(root.join("src/a.txt"))[..], &read(root.join("старый файл.txt"))[..]), ("one\r\ntwo\n", "old"));
        assert!(!root.join("new").exists() && root.join("node_modules/x.js").exists());

        // A later edit is found, and comes back with redo and undo.
        let task = store.next(Way::Redo, by).unwrap();
        put("src/a.txt", "mine");
        let (ready, clash) = store.plan(Way::Redo, &task).unwrap();
        assert!(ready.len() == 2 && clash.len() == 1 && clash[0].path == "src/a.txt");
        assert!(store.shift(Way::Redo, 1, &ready, &clash).unwrap().is_empty());
        assert_eq!((&read(root.join("src/a.txt"))[..], &read(root.join("new/deep/b.txt"))[..]), ("one\r\nthree\nfour\n", "b\n"));
        let task = store.next(Way::Undo, by).unwrap();
        let (ready, _) = store.plan(Way::Undo, &task).unwrap();
        store.shift(Way::Undo, 1, &ready, &[]).unwrap();
        assert_eq!(read(root.join("src/a.txt")), "mine");
        drop(store);
        std::fs::remove_dir_all(&base).unwrap();
    }
}
