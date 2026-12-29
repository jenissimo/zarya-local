//! Task-local recovery, shared by direct calls, Lua tools and subagents.
//! The access policy remains authoritative. A recovery point grants no rights.
use crate::checks::{self, Completion};
use crate::iterations::{Journal, Snapshot};
use crate::risk::{self, Risk};
use crate::{
    state, tools,
    wall::{self, Access},
};
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, HashMap, HashSet},
    path::{Path, PathBuf},
    time::Instant,
};

#[derive(Default)]
pub struct Options {
    active: bool,
    host: bool,
    action: Option<Action>,
    paths: Vec<String>,
}
enum Action {
    List,
    Extract(String, PathBuf),
    Compare(String, String),
}
pub enum Mode {
    Run(Option<Box<Protection>>),
    Reported(Value),
}

impl Options {
    pub fn parse(&mut self, option: &str, args: &mut impl Iterator<Item = String>) -> Result<(), String> {
        let mut next = || {
            args.next()
                .filter(|v| !v.is_empty() && !v.starts_with("--"))
                .ok_or_else(|| format!("Missing argument to {option}"))
        };
        match option {
            "--protect" => self.active = true,
            "--host-checkpoints" => {
                self.host = true;
                self.active = true;
            }
            "--only" => self.paths.push(next()?),
            _ if self.action.is_some() => return Err("Choose one recovery operation".into()),
            "--iterations" => self.action = Some(Action::List),
            "--extract" => self.action = Some(Action::Extract(next()?, PathBuf::from(next()?))),
            "--compare" => self.action = Some(Action::Compare(next()?, next()?)),
            _ => return Err("Unknown recovery operation".into()),
        }
        Ok(())
    }

    pub fn prepare(self, root: &Path, access: &mut Access, private: Option<&PathBuf>, chat: bool, busy: bool) -> Result<Mode, String> {
        if !self.paths.is_empty() && !matches!(self.action, Some(Action::Extract(..))) {
            return Err("--only needs --extract".into());
        }
        let active = self.active || std::env::var("ZARYA_PROTECT").as_deref() == Ok("1");
        if self.host
            && (private.is_some()
                || self.action.is_some()
                || !cfg!(target_os = "linux")
                || root != Path::new("/work")
                || state::home() != Path::new("/home/me/.zarya")
                || !host_mount())
        {
            return Err(
                "Host checkpoints need the Docker runner with /work, /home/me/.zarya and a read-only /zarya-acks mount, outside private mode."
                    .into(),
            );
        }
        if self.action.is_none() && !active {
            return Ok(Mode::Run(None));
        }
        if chat || wall::never(root) || !root.is_dir() || root.parent().is_none() {
            return Err("Choose a project folder for iterations".into());
        }
        if self.action.is_some() && (private.is_some() || busy) {
            return Err("Recovery runs on its own outside a private session".into());
        }
        let base = private.cloned().unwrap_or_else(state::home).join("iterations");
        let home = wall::real(&base);
        if wall::within(root, &home) || wall::within(&home, root) || home.parent().is_none() {
            return Err("Iteration storage must be separate from the project".into());
        }
        if base.symlink_metadata().is_ok_and(|m| m.file_type().is_symlink()) {
            return Err("Iteration storage cannot be a link".into());
        }
        std::fs::create_dir_all(&base).map_err(|e| format!("Cannot create iteration storage: {e}"))?;
        if wall::real(&base) != home {
            return Err("Iteration storage moved during setup".into());
        }
        access.protect_store(&home)?;
        let journal = Journal::new(root, &home, access.clone())?;
        let report = match self.action {
            Some(Action::List) => Value::Array(journal.list()?),
            Some(Action::Compare(before, after)) => journal.compare_restore(&before, &after)?,
            Some(Action::Extract(id, dest)) => json!({"id":id,"extracted":journal.extract(&id,&dest,&self.paths)?}),
            None => {
                let mut policy = Protection::new(root, access, journal, private.is_some());
                policy.host = self.host;
                return Ok(Mode::Run(Some(Box::new(policy))));
            }
        };
        Ok(Mode::Reported(report))
    }
}

const ACK: &str = "/zarya-acks";

fn host_mount() -> bool {
    let Ok(table) = std::fs::read_to_string("/proc/self/mountinfo") else {
        return false;
    };
    let mut matching = table.lines().filter_map(|line| {
        let mut fields = line.split_ascii_whitespace();
        if fields.nth(4)? != ACK {
            return None;
        }
        Some(fields.next()?.split(',').any(|flag| flag == "ro"))
    });
    matching.next() == Some(true) && matching.next().is_none()
}

type Tree = BTreeMap<String, String>;
pub struct Ticket {
    version: u32,
    name: String,
    risk: Risk,
    before: Snapshot,
    suite: Option<String>,
    reporter: Option<String>,
    trustworthy: bool,
    overlap: bool,
    carried: bool,
    started: Instant,
}
struct Incident {
    before: String,
    after: String,
    paths: Vec<String>,
    // Keep the first affected version of each path across *all* outstanding
    // incidents. A replacement with the same name is not a restoration.
    old: BTreeMap<String, (String, Option<u32>)>,
    review: Option<(u32, Value)>,
    observed: Tree,
    observed_modes: BTreeMap<String, u32>,
}
pub struct Protection {
    root: PathBuf,
    access: Access,
    journal: Journal,
    host: bool,
    private: bool,
    initial: Tree,
    last: Option<Snapshot>,
    checked: Option<Snapshot>,
    failures: HashSet<String>,
    unconfirmed: HashSet<String>,
    reporters: HashSet<String>,
    foreign: HashSet<String>,
    pending: HashMap<u32, Ticket>,
    carry: bool,
    decisions: HashMap<(u32, u64), Value>,
    incident: Option<Incident>,
    losses: HashSet<String>,
    reminded: bool,
    warned: bool,
    seq: u64,
}

fn sample(items: &[String]) -> String {
    items
        .iter()
        .take(5)
        .map(|s| s.chars().take(96).map(|c| if c.is_control() { '?' } else { c }).collect::<String>())
        .collect::<Vec<_>>()
        .join(", ")
}

// An extension cannot distinguish a disposable output from the deliverable.
// A check which generates files can be confirmed on a stable second run.
fn dirty(a: &Snapshot, b: &Snapshot) -> bool {
    a.files != b.files || a.modes != b.modes
}

impl Protection {
    fn new(root: &Path, access: &Access, journal: Journal, private: bool) -> Self {
        Self {
            root: root.into(),
            access: access.clone(),
            journal,
            host: false,
            private,
            initial: Tree::new(),
            last: None,
            checked: None,
            failures: HashSet::new(),
            pending: HashMap::new(),
            carry: false,
            unconfirmed: HashSet::new(),
            reporters: HashSet::new(),
            foreign: HashSet::new(),
            losses: HashSet::new(),
            decisions: HashMap::new(),
            incident: None,
            reminded: false,
            warned: false,
            seq: 0,
        }
    }

    fn record(&mut self, data: Value) -> Result<(), String> {
        self.journal.record(&data)
    }

    fn capture(&mut self, kind: &str) -> Result<Snapshot, String> {
        let point = self.journal.capture(kind)?;
        if self.host {
            // The host alone can create these empty receipts. The vault is
            // not mounted, and the container cannot request arbitrary paths.
            let ack = Path::new(ACK).join(&point.id);
            let since = Instant::now();
            loop {
                match ack.symlink_metadata() {
                    Ok(m) if m.is_file() && m.len() == 0 => break,
                    Err(e) if e.kind() == std::io::ErrorKind::NotFound && since.elapsed().as_secs() < 10 => {
                        std::thread::sleep(std::time::Duration::from_millis(15));
                    }
                    _ => return Err("No host acknowledgement for the recovery point. Check the iteration mirror.".into()),
                }
            }
        }
        Ok(point)
    }

    // Mark jobs before the final drain. A completion may arrive after Finish
    // or while the client is idle, immediately before the next Task.
    pub fn seal(&mut self) {
        if !self.pending.is_empty() {
            self.carry = true;
            for t in self.pending.values_mut() {
                t.overlap = true;
                t.carried = true;
            }
        }
    }

    pub fn start(&mut self) -> Result<(), String> {
        self.seal();
        self.checked = None;
        if !self.carry {
            self.failures.clear();
            self.unconfirmed.clear();
            self.reporters.clear();
            self.losses.clear();
            self.warned = false;
            self.incident = None;
        }
        self.foreign.clear();
        self.reminded = false;
        self.decisions.clear();
        let initial = self.capture("initial")?;
        self.initial = initial.files.clone();
        self.last = Some(initial);
        Ok(())
    }

    pub fn handover(&mut self) -> Option<String> {
        if !std::mem::take(&mut self.carry) {
            return None;
        }
        let mut notes = Vec::new();
        if !self.pending.is_empty() {
            let mut jobs: Vec<_> = self.pending.keys().copied().collect();
            jobs.sort_unstable();
            notes.push(format!(
                "Earlier jobs {jobs:?} are still running. Use job to wait or stop them before new changes."
            ));
        }
        if let Some(problem) = &self.incident {
            notes.push(format!(
                "Earlier background activity may have changed {}. Before {} and after {}. Check these files before cleanup.",
                sample(&problem.paths),
                problem.before,
                problem.after
            ));
        }
        if self.warned || !self.unconfirmed.is_empty() || !self.failures.is_empty() {
            notes.push("An earlier background result was not verified. Do not claim it passed.".into());
        }
        (!notes.is_empty()).then(|| notes.join(" "))
    }

    pub fn boundary(&mut self, walled: bool) -> Result<(), String> {
        self.record(
            json!({"event":"session","psec":walled,"private":self.private,"scope":"project","host_ack":self.host,
            "judge_requested":!self.private&&std::env::var("ZARYA_RISK_JUDGE").as_deref()==Ok("1")}),
        )
    }

    pub fn last_tree(&self) -> Option<&Snapshot> {
        self.last.as_ref()
    }

    /// Include captured shell changes in a subagent handoff. Concurrent
    /// changes may also be visible, so this reports observations, not authorship.
    pub fn changes_since(&self, old: &Snapshot) -> Vec<String> {
        let Some(now) = &self.last else { return vec![] };
        let mut paths: Vec<_> = old.files.keys().chain(now.files.keys())
            .filter(|p| old.files.get(*p) != now.files.get(*p) || old.modes.get(*p) != now.modes.get(*p))
            .cloned().collect();
        paths.sort();
        paths.dedup();
        paths
    }

    pub fn begin(&mut self, name: &str, args: &Value) -> Result<Ticket, String> {
        let started = Instant::now();
        let version = self.access.version();
        let risk = risk::classify_at(name, args, Some(&self.root));
        let command = args["command"].as_str().unwrap_or_default();
        let suite = (name == "bash")
            .then(|| checks::suite(command).or_else(|| checks::unconfirmed_tail(command)))
            .flatten();
        let trustworthy = suite.is_some() && checks::trustworthy(command);
        let reporter = if name == "bash" && suite.is_none() { checks::reporter(command) } else { None };
        let risky = matches!(risk, Risk::Ambiguous | Risk::Destructive);
        if matches!(name, "write" | "edit" | "fetch") {
            let p = tools::place(&self.root, &self.access.temp(), tools::text(args, name, "path")?);
            if !self.access.may_change(&p) || !self.access.may_read(&p) {
                return Err(self.access.refusal(&p));
            }
            if wall::within(&p, &self.root) != wall::within(&wall::real(&p), &self.root) {
                return Err("Not run: the destination leaves the project through a link.".into());
            }
        }
        let before = self
            .capture("before")
            .map_err(|e| format!("Not run: could not save the project before {name}: {e}"))?;
        if let Some(previous) = &self.last {
            for (file, hash) in &before.files {
                if previous.files.get(file) != Some(hash) {
                    self.foreign.insert(file.clone());
                }
            }
        }
        self.foreign.retain(|path| before.files.contains_key(path));
        self.seq += 1;
        let overlap = !self.pending.is_empty();
        let refusal = if self.pending.values().any(|t| t.carried) {
            Some("Not run: a job from the previous task is still active. Use job to wait or stop it before making changes.")
        } else if risk == Risk::Destructive {
            Some(risk::DISCARD)
        } else if risk == Risk::External {
            Some(
                "Not run: publication or a change of permissions cannot be undone by the local project journal. Leave this step to the operator.",
            )
        } else if risky && (overlap || self.incident.is_some()) {
            Some(
                "Not run: finish the outstanding job or restore the affected files and verify them before another cleanup. Use a precise edit instead.",
            )
        } else if risky && !before.skipped.is_empty() {
            Some("Not run: the recovery point is incomplete. Narrow the operation to a verified file.")
        } else if version != self.access.version() {
            Some("Not run: folder permissions changed. Recheck the target.")
        } else {
            None
        };
        self.record(
            json!({"event":"before","serial":self.seq,"tool":name,"risk":format!("{risk:?}"),"id":before.id,
            "skipped":before.skipped.len(),"version":version,"refused":refusal.is_some(),"capture_us":started.elapsed().as_micros()}),
        )?;
        if let Some(reason) = refusal {
            return Err(reason.into());
        }
        if overlap {
            for t in self.pending.values_mut() {
                t.overlap = true
            }
        }
        Ok(Ticket {
            carried: false,
            version,
            name: name.into(),
            risk,
            before,
            suite,
            reporter,
            trustworthy,
            overlap,
            started,
        })
    }

    pub fn check(&self, t: &Ticket, path: Option<&Path>) -> Result<(), String> {
        if t.version != self.access.version() {
            return Err("Not run: permissions changed during the operation.".into());
        }
        if let Some(path) = path {
            if !self.access.may_change(path) || !self.access.may_read(path) {
                return Err(self.access.refusal(path));
            }
            // Additional explicitly allowed roots and disposable directories
            // keep their existing permissions. They are never scanned as projects.
            if wall::within(path, &self.root) && !self.journal.matches(&t.before, path)? {
                return Err("Not run: the file changed or could not be captured safely. Read it again and use a precise edit.".into());
            }
            if let Ok(rel) = path.strip_prefix(&self.root)
                && self.foreign.contains(&rel.to_string_lossy().replace('\\', "/"))
                && !tools::saw_current(path)
            {
                return Err("Not run: another writer changed this file between calls. Read the current version before editing.".into());
            }
        }
        Ok(())
    }

    pub fn attach(&mut self, id: u32, ticket: Ticket) {
        if self.pending.len() >= 128
            && let Some(old) = self.pending.keys().copied().min()
        {
            self.pending.remove(&old);
            self.warned = true;
        }
        self.pending.insert(id, ticket);
    }

    pub fn drain(&mut self, events: Vec<Completion>, endpoint: (&str, &str)) -> Vec<String> {
        let mut feedback = Vec::new();
        for event in events {
            if event.own {
                continue;
            }
            if let Some(t) = self.pending.remove(&event.id) {
                let ok = event.code == Some(0) && !event.stopped && !event.timed_out;
                if let Some(text) = self.after(t, ok, Some(&event), endpoint) {
                    feedback.push(text)
                }
            }
        }
        feedback
    }

    pub fn after(&mut self, t: Ticket, ok: bool, job: Option<&Completion>, endpoint: (&str, &str)) -> Option<String> {
        match self.observe(t, ok, job, endpoint) {
            Ok(note) => note,
            Err(why) => {
                self.checked = None;
                self.warned = true;
                Some(format!("Recovery tracking is incomplete: {why}. Check the work before claiming success."))
            }
        }
    }

    fn observe(&mut self, mut t: Ticket, ok: bool, job: Option<&Completion>, endpoint: (&str, &str)) -> Result<Option<String>, String> {
        let mut after = self.capture("after")?;
        if t.carried
            && let Some(latest) = self.last.as_ref().filter(|s| dirty(s, &after)).cloned()
        {
            // The user may have edited the file after the first launch. Keep
            // both IDs and compare against the most recent captured bytes.
            self.record(json!({"event":"handover","started":t.before.id,"latest":latest.id,"after":after.id,
                "job":job.map(|j|j.id)}))?;
            t.before = latest;
        }
        let prev = &t.before.files;
        let dropped: Vec<_> = prev
            .keys()
            .filter(|k| !after.files.contains_key(*k))
            .cloned()
            .collect();
        let changed = after.files.iter().filter(|(p, v)| prev.get(*p) != Some(*v)).count();
        let replaced = prev.iter().filter(|(p, v)| after.files.get(*p).is_some_and(|h| h != *v)).count();
        let lost_input = dropped.iter().any(|k| self.initial.contains_key(k));
        let lost_checked = dropped.iter().any(|k| self.checked.as_ref().is_some_and(|s| s.files.contains_key(k)));
        let overlap = t.overlap || !self.pending.is_empty() || self.access.version() != t.version;
        let stable = !overlap && t.before.skipped.is_empty() && after.skipped.is_empty() && !dirty(&t.before, &after);
        let mut status = "observed";
        let mut note = None;
        if let Some(key) = t.reporter.take() {
            // Once a direct program reported checks, its own later failures
            // must still count even if it aborts before printing the summary.
            if job.is_some_and(|j| j.evidence) {
                self.reporters.insert(key.clone());
            }
            if self.reporters.contains(&key) {
                t.suite = Some(key);
                t.trustworthy = true;
            }
        }
        if let Some(suite) = &t.suite {
            // Neither a successful pipeline nor the mere presence of PASS
            // establishes a completed, unmodified invocation.
            if t.trustworthy && stable && job.is_some_and(|j| j.evidence) && ok {
                let verified = self.capture("checked")?;
                if verified.files == after.files
                    && verified.modes == after.modes
                    && verified.skipped.is_empty()
                    && self.access.version() == t.version
                {
                    self.failures.remove(suite);
                    self.unconfirmed.remove(suite);
                    self.checked = Some(verified.clone());
                    after = verified;
                    status = "checked";
                } else {
                    status = "changed"
                }
            } else if t.trustworthy && !ok {
                self.failures.insert(suite.clone());
                status = "failed";
            } else {
                status = "unconfirmed"
            }
            if matches!(status, "unconfirmed" | "changed") {
                self.unconfirmed.insert(suite.clone());
            }
        }
        let shrunk = t.before.sizes.iter().any(|(file, &n)| {
            after
                .sizes
                .get(file)
                .is_some_and(|&new| (n > 0 && new == 0) || (n >= 128 && new * 10 < n))
        });
        let suspect = (t.carried && (!dropped.is_empty() || replaced != 0))
            || shrunk
            || lost_input
            || lost_checked
            || dropped.len() >= 2
            || (matches!(t.risk, Risk::Ambiguous) && !dropped.is_empty())
            || replaced >= 3;
        if status == "checked" {
            note = self.follow_up(&after, endpoint)?;
        }
        if suspect {
            let saved = self.capture("incident")?;
            let complete =
                saved.files == after.files && saved.modes == after.modes && t.before.skipped.is_empty() && saved.skipped.is_empty() && !overlap;
            // A single operation can both delete and truncate files.
            let mut paths = dropped.clone();
            paths.extend(after.files.iter()
                .filter(|(p, v)| prev.get(*p).is_some_and(|h| h != *v))
                .map(|(p, _)| p.clone()));
            let mut verdict = Value::Null;
            let mut review = None;
            if !self.private
                && complete
                && !lost_input
                && !matches!(t.risk, Risk::External | Risk::Destructive)
                && paths.len() <= 24
                && std::env::var("ZARYA_RISK_JUDGE").as_deref() == Ok("1")
            {
                use std::hash::{DefaultHasher, Hash, Hasher};
                let mut hash = DefaultHasher::new();
                (&t.name, prev, &after.files, endpoint).hash(&mut hash);
                let key = (t.version, hash.finish());
                let evidence = json!({"operation":t.name,"paths":paths,"removed":dropped.len(),
                    "changed":changed,"checked":false,"backup":complete});
                verdict = self
                    .decisions
                    .entry(key)
                    .or_insert_with(|| {
                        risk::review(endpoint.0, endpoint.1, &evidence).unwrap_or_else(|_| json!({"decision":"defer","reason":"unavailable"}))
                    })
                    .clone();
                if dropped.is_empty() && !shrunk && self.incident.is_none() && self.losses.is_empty() {
                    review = Some((t.version, evidence));
                }
            }
            // An opinion can explain a change, never run a command or widen access.
            self.record(json!({"event":"incident","before":t.before.id,"after":saved.id,"paths":paths,
                "complete":complete,"overlap":overlap,"judge":verdict["decision"],"reason":verdict["reason"],
                "review_paths":verdict["paths"]}))?;
            let action = match verdict["decision"].as_str() {
                Some("narrow") => {
                    let selected: Vec<_> = verdict["paths"]
                        .as_array()
                        .into_iter()
                        .flatten()
                        .filter_map(|p| p.as_str().map(str::to_owned))
                        .collect();
                    format!("Independent review recommends checking these files first: {}. ", sample(&selected))
                }
                Some("defer") => "The independent review could not confirm this change. ".into(),
                _ => String::new(),
            };
            note = Some(format!(
                "{}Project files changed unexpectedly: {}. Check whether this was intentional. Before {} and after {}. Do not reconstruct lost work from memory or overwrite concurrent edits.",
                action,
                sample(&paths),
                t.before.id,
                saved.id
            ));
            self.losses.extend(dropped.iter().cloned());
            let mut old = self.incident.take().map(|i| i.old).unwrap_or_default();
            for path in &paths {
                old.entry(path.clone())
                    .or_insert_with(|| (prev[path].clone(), t.before.modes.get(path).copied()));
            }
            self.incident = Some(Incident {
                before: t.before.id.clone(),
                after: saved.id.clone(),
                paths,
                old,
                review,
                observed: saved.files.clone(),
                observed_modes: saved.modes.clone(),
            });
            after = saved;
        }
        let check_reason = match status {
            "unconfirmed" if !t.trustworthy => Some("indirect"),
            "unconfirmed" if overlap => Some("overlap"),
            "unconfirmed" if !t.before.skipped.is_empty() || !after.skipped.is_empty() => Some("incomplete"),
            "unconfirmed" if !stable => Some("tree_changed"),
            "unconfirmed" => Some("missing_evidence"),
            "changed" => Some("changed_during_capture"),
            _ => None,
        };
        self.record(json!({"event":"after","reason":check_reason,"tool":t.name,"before":t.before.id,"after":after.id,
            "ok":ok,"status":status,"suite":t.suite,"changed":changed,"removed":dropped.len(),"overlap":overlap,
            "job":job.map(|j|j.id),"code":job.and_then(|j|j.code),"stopped":job.map(|j|j.stopped),
            "timed_out":job.map(|j|j.timed_out),"evidence":job.map(|j|j.evidence),"elapsed_ms":t.started.elapsed().as_millis()}))?;
        if !overlap && ok {
            self.foreign.retain(|p| prev.get(p) == after.files.get(p));
        }
        self.last = Some(after);
        Ok(note)
    }

    // A second opinion needs new evidence. Only a verified non-destructive
    // rewrite can be acknowledged. An opinion never restores or applies bytes.
    fn follow_up(&mut self, now: &Snapshot, endpoint: (&str, &str)) -> Result<Option<String>, String> {
        let Some(incident) = &mut self.incident else { return Ok(None) };
        let restored = incident.old.iter().all(|(p, (hash, mode))| {
            now.files.get(p) == Some(hash) && now.modes.get(p) == mode.as_ref()
        });
        let mut cleared = restored;
        let mut verdict = Value::Null;
        if !cleared
            && let Some((version, mut evidence)) = incident.review.take()
            && version == self.access.version()
            && self.failures.is_empty()
            && self.unconfirmed.is_empty()
            && self.losses.is_empty()
            && incident.paths.iter().all(|p| now.files.contains_key(p))
            && incident.observed == now.files
            && incident.observed_modes == now.modes
        {
            evidence["checked"] = json!(true);
            verdict = risk::review(endpoint.0, endpoint.1, &evidence).unwrap_or_else(|_| json!({"decision":"defer","reason":"unavailable"}));
            cleared = verdict["decision"] == "accept";
        }
        let data = json!({"event":"follow_up","before":incident.before,"after":incident.after,"checked":now.id,
            "restored":restored,"judge":verdict["decision"],"reason":verdict["reason"],"cleared":cleared});
        self.record(data)?;
        if cleared {
            self.incident = None;
            self.losses.clear();
            Ok(Some(if restored {
                "The affected files match their saved versions and the check passed.".into()
            } else {
                "Independent review acknowledged the verified rewrite. Recovery points are still available.".into()
            }))
        } else {
            Ok(None)
        }
    }

    pub fn finish(&mut self) -> Result<Option<String>, String> {
        let now = self.capture("final")?;
        let changed = self.checked.as_ref().is_some_and(|s| dirty(s, &now));
        let mut missing = Vec::new();
        missing.extend(self.losses.iter().filter(|p| !now.files.contains_key(*p)).cloned());
        missing.sort();
        for path in self.initial.keys() {
            if !now.files.contains_key(path) && !missing.contains(path) {
                missing.push(path.clone())
            }
        }
        let uncertain = self.checked.is_none()
            || self.warned
            || !now.skipped.is_empty()
            || !self.pending.is_empty()
            || !self.unconfirmed.is_empty()
            || !self.failures.is_empty()
            || self.incident.is_some()
            || changed
            || !missing.is_empty();
        // "checked" identifies a historical point. Only "verified" refers to
        // the current tree and never follows from the absence of a failure.
        self.record(json!({"event":"final","id":now.id,"checked":self.checked.as_ref().map(|s|&s.id),
            "verified":!uncertain,"incomplete":!now.skipped.is_empty(),"warned":self.warned,
            "changed":changed,"missing":missing,"pending":self.pending.len(),"failures":self.failures.len(),
            "unconfirmed":self.unconfirmed.len(),"unresolved":self.incident.is_some(),
            "uncertain":uncertain}))?;
        self.last = Some(now);
        if self.reminded {
            return Ok(None);
        }
        let gap = if !missing.is_empty() {
            format!(
                "Files missing from the input or an earlier iteration: {}. State which changes were intentional and identify any loss.",
                sample(&missing)
            )
        } else if changed {
            "The project differs from the last verified iteration. Rerun the affected check on this version if allowed.".into()
        } else if !self.failures.is_empty() {
            "A specific check still has a recorded failure. Recheck only the affected behavior if appropriate.".into()
        } else if let Some(incident) = &self.incident {
            format!(
                "Review the unexpected changes to {} and mention any uncertainty in the handoff.",
                sample(&incident.old.keys().take(5).cloned().collect::<Vec<_>>())
            )
        } else if !self.unconfirmed.is_empty() || self.warned {
            "A check or its outcome could not be confirmed. Use an unfiltered, direct rerun if appropriate.".into()
        } else if !self.pending.is_empty() {
            "A background job is still active. Check its status before reporting completion, or identify any intentional long-running job."
                .into()
        } else {
            return Ok(None);
        };
        self.reminded = true;
        Ok(Some(format!(
            "{gap} If verification is unavailable or the change was intended, report the limitation and finish. Do not start unrelated work."
        )))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use std::sync::atomic::{AtomicUsize, Ordering};
    static COUNT: AtomicUsize = AtomicUsize::new(0);
    struct Case(PathBuf);
    impl Drop for Case {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }
    fn setup() -> (Case, Protection) {
        let dir = std::env::temp_dir().join(format!(
            "zarya-protected-test-{}-{}",
            std::process::id(),
            COUNT.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&dir).unwrap();
        // TMPDIR on macOS commonly starts at the /var symlink. Both
        // fixtures must be under the physical path for the store checks.
        let physical = wall::real(&dir);
        let root = physical.join("project");
        let home = physical.join("journal");
        fs::create_dir(&root).unwrap();
        fs::create_dir(&home).unwrap();
        fs::write(root.join("user.mi"), "keep").unwrap();
        let mut access = Access::new(&root, &[], &[], None, false);
        access.protect_store(&home).unwrap();
        let journal = Journal::new(&root, &home, access.clone()).unwrap();
        let mut p = Protection::new(&root, &access, journal, true);
        p.start().unwrap();
        (Case(dir), p)
    }
    fn completion(id: u32, code: i32) -> Completion {
        Completion {
            id,
            code: Some(code),
            stopped: false,
            timed_out: false,
            own: false,
            evidence: true,
        }
    }
    fn run(p: &mut Protection, id: u32, cmd: &str, code: i32) {
        let t = p.begin("bash", &json!({"command":cmd})).unwrap();
        p.attach(id, t);
        p.drain(vec![completion(id, code)], ("", ""));
    }
    #[test]
    fn store_in_temp_is_not_an_agent_permission() {
        let (case, p) = setup();
        let file = case.0.join("journal/objects/new");
        assert!(!p.access.may_read(&file));
        assert!(!p.access.may_change(&file));
        assert!(p.access.may_change(&p.root.join("new")));
        assert_eq!(p.access.version(), 0);
    }
    #[test]
    fn failed_script_only_cleared_by_same_unmasked_suite() {
        let (_case, mut p) = setup();
        run(&mut p, 1, "bash check.sh", 1);
        assert_eq!(p.failures.len(), 1);
        run(&mut p, 2, "bash check.sh | tail", 0);
        assert!(p.checked.is_none());
        run(&mut p, 3, "pytest other.py", 0);
        assert_eq!(p.failures.len(), 1);
        run(&mut p, 4, "bash check.sh", 0);
        assert!(p.failures.is_empty() && p.checked.is_some());
        assert!(p.finish().unwrap().is_none());
        fs::write(p.root.join("user.mi"), "new input").unwrap();
        assert!(p.finish().unwrap().is_some());
        assert!(p.finish().unwrap().is_none());
    }
    #[test]
    fn chained_check_needs_one_direct_rerun() {
        let (_case, mut p) = setup();
        run(&mut p, 1, "python3 -B file.py && bash check.sh", 0);
        assert!(p.checked.is_none());
        assert_eq!(p.unconfirmed.len(), 1);
        assert!(p.finish().unwrap().is_some());
        assert!(p.finish().unwrap().is_none());
        run(&mut p, 2, "bash check.sh", 0);
        assert!(p.unconfirmed.is_empty() && p.checked.is_some());
    }
    #[test]
    fn background_abort_and_overlapping_changes_do_not_verify() {
        let (_case, mut p) = setup();
        let t = p.begin("bash", &json!({"command":"bash check.sh"})).unwrap();
        p.attach(1, t);
        let t = p.begin("bash", &json!({"command":"pytest other.py"})).unwrap();
        p.attach(2, t);
        p.drain(vec![completion(1, 0), completion(2, 0)], ("", ""));
        assert!(p.checked.is_none());
        for id in 3..=6 {
            let t = p.begin("bash", &json!({"command":"bash check.sh"})).unwrap();
            p.attach(id, t);
            let mut event = completion(id, 0);
            match id {
                3 => event.stopped = true,
                4 => event.timed_out = true,
                5 => event.evidence = false,
                _ => fs::write(p.root.join("new.mi"), "test changed input").unwrap(),
            }
            p.drain(vec![event], ("", ""));
            assert!(p.checked.is_none());
        }
    }
    #[test]
    fn generic_programs_need_evidence_and_keep_their_failures() {
        let (_case, mut p) = setup();
        for (id, code) in [(1, 0), (2, 0), (3, 1)] {
            let t = p.begin("bash", &json!({"command":"bash project.sh"})).unwrap();
            p.attach(id, t);
            let mut event = completion(id, code);
            event.evidence = id == 2;
            p.drain(vec![event], ("", ""));
            assert_eq!(p.checked.is_some(), id >= 2);
        }
        assert_eq!(p.failures.len(), 1);
        assert!(p.finish().unwrap().is_some());
        run(&mut p, 4, "bash project.sh", 0);
        assert!(p.failures.is_empty());
    }
    #[test]
    fn generated_artifacts_require_stable_checks_and_remain_protected() {
        for name in ["output.png", "output.PNG", "output.xml", "output.jpg", "output.wav", "output"] {
            let (_case, mut p) = setup();
            let file = p.root.join(name);
            let t = p.begin("bash", &json!({"command":"bash check.sh"})).unwrap();
            fs::write(&file, "output").unwrap();
            p.attach(1, t);
            p.drain(vec![completion(1, 0)], ("", ""));
            assert!(p.checked.is_none() && p.unconfirmed.len() == 1, "{name}");
            run(&mut p, 2, "bash check.sh", 0);
            assert!(p.checked.is_some() && p.unconfirmed.is_empty(), "{name}");
            let t = p.begin("bash", &json!({"command":"python convert.py"})).unwrap();
            fs::remove_file(&file).unwrap();
            assert!(p.after(t,true,None,("","")).unwrap().contains(name));
            assert!(p.finish().unwrap().unwrap().contains(name));
        }
    }
    #[test]
    fn no_known_check_does_not_mean_verified_or_force_an_unrelated_run() {
        let (case, mut p) = setup();
        run(&mut p, 1, "pwd", 0);
        assert!(p.finish().unwrap().is_none());
        let project = fs::read_dir(case.0.join("journal")).unwrap().next().unwrap().unwrap().path();
        let events = fs::read_to_string(project.join("events.jsonl")).unwrap();
        let record: Value = serde_json::from_str(events.lines().last().unwrap()).unwrap();
        assert!(record["checked"].is_null());
        assert_eq!(record["uncertain"], true);
        assert_eq!(record["verified"], false);
    }
    #[test]
    fn side_effect_after_failure_has_a_recoverable_version() {
        let (_case, mut p) = setup();
        let t = p.begin("bash", &json!({"command":"python test.py"})).unwrap();
        let before = t.before.id.clone();
        let path = p.root.join("user.mi");
        fs::remove_file(&path).unwrap();
        p.attach(9, t);
        let notes = p.drain(vec![completion(9, 1)], ("", ""));
        assert!(notes.first().unwrap().contains("user.mi"));
        assert!(!path.exists());
        assert!(p.finish().unwrap().unwrap().contains("user.mi"));
        let after = &p.incident.as_ref().unwrap().after;
        let plan = p.journal.compare_restore(&before, after).unwrap();
        assert_eq!(plan["ready"], json!(["user.mi"]));
        fs::write(&path, "human edit").unwrap();
        let plan = p.journal.compare_restore(&before, after).unwrap();
        assert_eq!(plan["conflicts"], json!(["user.mi"]));
        let dest = p.root.join("recovered");
        p.journal.extract(&before, &dest, &[]).unwrap();
        assert_eq!(fs::read_to_string(path).unwrap(), "human edit");
        assert_eq!(fs::read_to_string(dest.join("user.mi")).unwrap(), "keep");
    }
    #[test]
    fn direct_writes_fail_on_new_bytes_or_new_access() {
        let (_case, mut p) = setup();
        let args = json!({"path":"user.mi","content":"replace"});
        let t = p.begin("write", &args).unwrap();
        fs::write(p.root.join("user.mi"), "user edit").unwrap();
        let guard = |path: &Path| p.check(&t, Some(path));
        let result = tools::run_checked("write", &args, &p.root, &p.access, &Default::default(), Some(&guard));
        assert!(result.is_err());
        assert_eq!(fs::read_to_string(p.root.join("user.mi")).unwrap(), "user edit");
        let t = p.begin("write", &args).unwrap();
        p.access.close(&p.root.join("old"));
        assert!(p.check(&t, None).is_err());
    }
    #[test]
    fn explicit_git_loss_is_rejected_before_invocation() {
        let (_case, mut p) = setup();
        assert!(p.begin("bash", &json!({"command":"git reset --hard"})).is_err());
        assert!(p.begin("bash", &json!({"command":"git status"})).is_ok());
        assert!(p.begin("bash", &json!({"command":"git push origin main"})).is_err());
        assert!(p.begin("bash", &json!({"command":"git push --dry-run origin main"})).is_ok());
    }
    #[test]
    fn emptying_input_in_script_is_not_silently_accepted() {
        let (_case, mut p) = setup();
        let file = p.root.join("user.mi");
        let t = p.begin("bash", &json!({"command":"python convert.py"})).unwrap();
        fs::write(&file, "").unwrap();
        assert!(p.after(t, true, None, ("", "")).unwrap().contains("user.mi"));
        assert!(p.begin("bash", &json!({"command":"rm user.mi"})).is_err());
        run(&mut p, 1, "bash check.sh", 0);
        assert!(p.incident.is_some());
        fs::write(&file, "keep").unwrap();
        run(&mut p, 2, "bash check.sh", 0);
        assert!(p.incident.is_none());
        assert!(p.finish().unwrap().is_none());
    }
    #[test]
    fn successive_losses_require_all_original_contents() {
        let (_case, mut p) = setup();
        let a = p.root.join("user.mi");
        let b = p.root.join("compiler.mi");
        fs::write(&b, "compiler").unwrap();
        p.start().unwrap();
        let cmd = json!({"command":"python convert.py"});
        let t = p.begin("bash", &cmd).unwrap();
        fs::remove_file(&a).unwrap();
        p.after(t, true, None, ("", "")).unwrap();
        fs::write(&a, "different content").unwrap();
        let t = p.begin("bash", &cmd).unwrap();
        fs::remove_file(&b).unwrap();
        fs::write(&a, "").unwrap();
        let note = p.after(t, true, None, ("", "")).unwrap();
        assert!(note.contains("user.mi") && note.contains("compiler.mi"));
        fs::write(&b, "compiler").unwrap();
        fs::write(&a, "different content").unwrap();
        run(&mut p, 1, "bash check.sh", 0);
        assert!(p.incident.is_some());
        assert!(p.finish().unwrap().unwrap().contains("user.mi"));
        fs::write(&a, "keep").unwrap();
        run(&mut p, 2, "bash check.sh", 0);
        assert!(p.incident.is_none());
    }
    #[test]
    fn simultaneous_loss_and_truncation_both_require_restoration() {
        let (_case, mut p) = setup();
        let a = p.root.join("user.mi");
        let b = p.root.join("compiler.mi");
        fs::write(&b, "compiler").unwrap();
        let t = p.begin("bash", &json!({"command":"python convert.py"})).unwrap();
        fs::remove_file(&a).unwrap();
        fs::write(&b, "").unwrap();
        p.after(t, true, None, ("", "")).unwrap();
        fs::write(&a, "keep").unwrap();
        run(&mut p, 1, "bash check.sh", 0);
        assert!(p.incident.is_some());
        fs::write(&b, "compiler").unwrap();
        run(&mut p, 2, "bash check.sh", 0);
        assert!(p.incident.is_none());
    }
    #[test]
    fn external_edit_between_commands_needs_fresh_read() {
        let (_case, mut p) = setup();
        let f = p.root.join("user.mi");
        fs::write(&f, "human").unwrap();
        run(&mut p, 1, "pwd", 0);
        let t = p.begin("write", &json!({"path":"user.mi","content":"my version"})).unwrap();
        assert!(p.check(&t, Some(&f)).is_err());
        assert!(tools::run("read", &json!({"path":"user.mi"}), &p.root, &p.access, &Default::default()).is_ok());
        assert!(tools::saw_current(&f));
        p.check(&t, Some(&f)).unwrap();
        let new = p.root.join("nested/hello.mi");
        let args = json!({"path":"nested/hello.mi","content":"ok"});
        let t = p.begin("write", &args).unwrap();
        let guard = |path: &Path| p.check(&t, Some(path));
        assert!(tools::run_checked("write", &args, &p.root, &p.access, &Default::default(), Some(&guard)).is_ok());
        assert_eq!(fs::read_to_string(new).unwrap(), "ok");
    }
    #[test]
    fn later_task_waits_for_old_job_and_can_extract_intervening_edit() {
        let (_case, mut p) = setup();
        let ticket = p.begin("bash", &json!({"command":"python convert.py"})).unwrap();
        p.attach(7, ticket);
        assert!(p.finish().unwrap().unwrap().contains("still active"));
        assert!(p.finish().unwrap().is_none());
        p.seal();
        let file = p.root.join("user.mi");
        fs::write(&file, "intervening manual work").unwrap();
        p.start().unwrap();
        let id = p.last.as_ref().unwrap().id.clone();
        assert!(p.handover().unwrap().contains("[7]"));
        assert!(p.begin("write", &json!({"path":"user.mi","content":"new"})).is_err());
        assert!(p.begin("bash", &json!({"command":"echo later"})).is_err());
        fs::write(&file, "keep").unwrap();
        let notes = p.drain(vec![completion(7, 0)], ("", ""));
        assert!(notes[0].contains("user.mi") && notes[0].contains(&id));
        let dest = p.root.join("manual");
        p.journal.extract(&id, &dest, &["user.mi".into()]).unwrap();
        assert_eq!(fs::read_to_string(dest.join("user.mi")).unwrap(), "intervening manual work");
        assert!(p.begin("bash", &json!({"command":"pwd"})).is_ok());
    }

    #[test]
    fn completion_while_idle_is_reported_to_the_next_task() {
        let (_case, mut p) = setup();
        let ticket = p.begin("bash", &json!({"command":"bash check.sh"})).unwrap();
        p.attach(5, ticket);
        p.finish().unwrap();
        p.seal();
        fs::remove_file(p.root.join("user.mi")).unwrap();
        p.drain(vec![completion(5, 1)], ("", ""));
        p.start().unwrap();
        let text = p.handover().unwrap();
        assert!(text.contains("user.mi") && text.contains("Before") && text.contains("not verified"));
        assert!(p.handover().is_none());
        assert!(p.begin("bash", &json!({"command":"rm leftover"})).is_err());
        assert!(p.finish().unwrap().unwrap().contains("user.mi"));
    }

    #[test]
    fn later_direct_success_does_not_hide_masked_checks_in_final_record() {
        let (case, mut p) = setup();
        run(&mut p, 1, "python3 -m pytest -q test_chunks.py; bash check.sh", 0);
        run(&mut p, 2, "python3 test_chunks.py -v && bash check.sh", 0);
        assert!(p.finish().unwrap().is_some());
        run(&mut p, 3, "bash check.sh", 0);
        assert!(p.finish().unwrap().is_none());
        let project = fs::read_dir(case.0.join("journal")).unwrap().next().unwrap().unwrap().path();
        let events = fs::read_to_string(project.join("events.jsonl")).unwrap();
        let record: Value = serde_json::from_str(events.lines().last().unwrap()).unwrap();
        assert_eq!(record["uncertain"], true);
        assert_eq!(record["unconfirmed"], 2);
        assert!(record["checked"].is_string());
    }

    #[test]
    fn pending_server_does_not_hide_loss_or_masked_check() {
        let (_case, mut p) = setup();
        let t = p.begin("bash", &json!({"command":"python server.py"})).unwrap();
        p.attach(1, t);
        run(&mut p, 2, "bash check.sh | tail", 0);
        assert!(p.finish().unwrap().unwrap().contains("unfiltered"));
        assert!(p.finish().unwrap().is_none());
        p.start().unwrap();
        fs::remove_file(p.root.join("user.mi")).unwrap();
        assert!(p.finish().unwrap().unwrap().contains("user.mi"));
    }
}
