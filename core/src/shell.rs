//! Commands of the agent. One that falls silent or runs for too long comes back alive: the agent waits for it or stops it.
#[path = "diagnostics.rs"]
mod diagnostics;

use crate::agent::Control;
use crate::checks::{Completion, Evidence};
use crate::direct::{self, Program};
use crate::proc::Child;
use crate::tools::{BYTES, Done, LINES, size};
use crate::wall::{Access, Guard, Wall};
use std::collections::VecDeque;
use std::fs::File;
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant};

/// Seconds a command may take at most, also in the background where nobody asks about it any more.
const FORGOTTEN: f64 = 3600.0;
const FLOOD: u64 = 50 * 1024 * 1024;
/// A server started with & keeps the output open after its shell has ended.
const LINGER: Duration = Duration::from_millis(100);
const TICK: Duration = Duration::from_millis(100);
const SHOWN: usize = 3000;
/// Bound retained output and handles even when the client never polls.
const OBSERVATIONS: usize = 128;
const BUILDS: &[&str] = &[
    "cargo", "rustup", "npm", "pnpm", "yarn", "bun", "pip", "uv", "dotnet", "msbuild", "cmake", "ninja", "make", "gradle", "gradlew", "mvn", "go", "docker", "pytest", "playwright",
];
/// Bash on Windows cuts long arguments without a word, so the command travels in a variable and leaves it before it runs.
/// Windows gives this code when a program could not even load. Behind the wall it happens to one start in a hundred.
const STILLBORN: i32 = 0xC000_0142u32 as i32;
// The shell acknowledges startup before it can execute the user's command.
// A NUL can be removed even if the acknowledgement shares a read with output.
// As in the sandbox probe, never wait indefinitely for a broken launcher.
const STARTUP: Duration = Duration::from_secs(5);
const RUNNER: &str = "eval -- \"unset ZARYA_COMMAND; $ZARYA_COMMAND\"";

pub struct Shell {
    access: Access,
    guard: Option<Guard>,
    /// Makes the first guard while the user still reads the first screen.
    prepares: Option<std::thread::JoinHandle<Guard>>,
    cwd: PathBuf,
    kept: Vec<Arc<Job>>,
    /// Commands that have ended and left something running, like a server.
    left: Vec<Arc<Job>>,
    /// Separate from the model's job list. Waiting for output does not consume
    /// the completion and reading a completion does not consume job output.
    observing: VecDeque<(Arc<Job>, bool)>,
    /// Separate from output, exit codes and the verification journal.
    diagnostic: Option<diagnostics::Hint>,
    count: u32,
    quiet: f64,
    patience: f64,
    build: f64,
}

struct Job {
    id: u32,
    command: String,
    /// A background job keeps its launch policy even if the guard is renewed.
    walled: bool,
    born: Instant,
    child: Child,
    state: Mutex<State>,
    news: Condvar,
}
struct State {
    out: Output,
    heard: Instant,
    starting: bool,
    /// The reader saw EOF before the result was published, with no gaps.
    closed: bool,
    late: bool,
    stopped: bool,
    evidence: Option<Evidence>,
    end: Option<i32>,
}

impl State {
    fn new(command: &str, starting: bool) -> Self {
        Self {
            out: Output::default(), heard: Instant::now(), starting, closed: false, late: false,
            stopped: false, evidence: Evidence::for_command(command), end: None,
        }
    }

    fn payload<'a>(&mut self, data: &'a mut [u8]) -> &'a [u8] {
        if self.starting && let Some(at) = data.iter().position(|&byte| byte == 0) {
            self.starting = false;
            // Keep even a startup warning on stderr before the acknowledgement.
            data.copy_within(..at, 1);
            return &data[1..];
        }
        data
    }

    fn awaiting_start(&self, age: Duration) -> bool {
        self.starting && age < STARTUP
    }

    fn read_eof(&mut self) {
        // After LINGER the reader drains and discards late output. An EOF
        // then cannot rule out a discarded startup acknowledgement.
        if self.end.is_none() { self.closed = true; }
    }

    fn failed_to_start(&self) -> bool {
        self.starting && self.closed && !self.stopped && !self.late
            && self.end == Some(STILLBORN) && self.out.bytes == 0
    }
}

/// The end of what a command has printed. Everything is in a file as soon as it is more than the model gets to see.
#[derive(Default)]
struct Output {
    tail: Vec<u8>,
    clipped: bool,
    bytes: u64,
    breaks: usize,
    line: usize,
    file: Option<(File, PathBuf)>,
}

impl Output {
    fn push(&mut self, data: &[u8]) {
        self.bytes += data.len() as u64;
        #[cfg(feature = "blood")]
        { (self.breaks, self.line) = blood_output::printed(self.breaks, self.line, data); }
        #[cfg(not(feature = "blood"))]
        {
            self.breaks += data.iter().filter(|&&b| b == b'\n').count();
            self.line = match data.iter().rposition(|&b| b == b'\n') {
                Some(at) => data.len() - at - 1,
                None => self.line + data.len(),
            };
        }
        if self.file.is_none() && (self.bytes > BYTES as u64 || self.lines() > LINES) {
            let path = crate::state::scratch().join(format!("{:x}.log", std::time::UNIX_EPOCH.elapsed().unwrap_or_default().as_nanos()));
            self.file = File::create(&path).ok().map(|mut file| {
                let _ = file.write_all(&self.tail);
                (file, path)
            });
        }
        if let Some((file, _)) = &mut self.file {
            let _ = file.write_all(data);
        }
        self.tail.extend_from_slice(data);
        if self.tail.len() > BYTES * 4 {
            self.tail.drain(..self.tail.len() - BYTES * 2);
            self.clipped = true;
        }
    }

    fn lines(&self) -> usize {
        self.breaks + (self.line > 0) as usize
    }

    /// The last lines that fit, and a note when there was more.
    fn text(&self) -> (String, String) {
        let mut raw = &self.tail[..];
        if self.clipped && let Some(at) = raw.iter().position(|&b| b == b'\n').filter(|&at| at + 1 < raw.len()) {
            raw = &raw[at + 1..];
        }
        let limited = self.bytes > BYTES as u64 || self.lines() > LINES;
        let (text, from, taken) = visible(raw, BYTES, if limited { LINES } else { 0 });
        if !limited { return (text, String::new()); }
        let full = match &self.file {
            Some((_, path)) => format!("Full output: {}", path.display()),
            None => "Could not save the full output".into(),
        };
        let body = &text;
        let total = self.lines();
        if taken == 0 {
            return (body[from..].to_string(), format!("[Showing last {} of line {total} (line is {}). {full}]", size(body.len() - from), size(self.line)));
        }
        let limit = if taken < LINES { format!(" ({} limit)", size(BYTES)) } else { String::new() };
        (body[from..].to_string(), format!("[Showing lines {}-{total} of {total}{limit}. {full}]", total + 1 - taken.min(total)))
    }

    /// Text and note together, the way the model gets them.
    fn whole(&self) -> String {
        let (text, note) = self.text();
        if note.is_empty() { text } else { format!("{text}\n\n{note}") }
    }

    fn short(&self) -> String {
        let (text, _) = self.text();
        let text = text.trim_end();
        if text.is_empty() {
            return String::new();
        }
        match text.char_indices().rev().nth(SHOWN - 1) {
            Some((at, _)) if at > 0 => format!("[only the end of the output]\n{}\n\n", &text[at..]),
            _ => format!("{text}\n\n"),
        }
    }
}

/// Programs on Windows print in UTF-8 or in one of the two old code pages, and nothing tells in which.
fn decode(raw: &[u8]) -> String {
    let mut out = String::with_capacity(raw.len());
    for line in raw.split_inclusive(|&b| b == b'\n') {
        match std::str::from_utf8(line) {
            Ok(text) => out.push_str(text),
            Err(_) => out.push_str(&foreign(line)),
        }
    }
    out
}

#[cfg(windows)]
fn foreign(line: &[u8]) -> String {
    use windows_sys::Win32::Globalization::{CP_ACP, CP_OEMCP, MultiByteToWideChar};
    let read = |page: u32| {
        let mut wide = vec![0u16; line.len()];
        let n = unsafe { MultiByteToWideChar(page, 0, line.as_ptr(), line.len() as i32, wide.as_mut_ptr(), wide.len() as i32) };
        String::from_utf16_lossy(&wide[..n.max(0) as usize])
    };
    // In the wrong page letters turn into signs and frames, or their case jumps inside the words.
    let sense = |text: &str| {
        let chars: Vec<char> = text.chars().collect();
        let letters = chars.iter().filter(|c| !c.is_ascii() && c.is_alphabetic()).count() as i32;
        let signs = chars.iter().filter(|c| !c.is_ascii() && !c.is_alphabetic()).count() as i32;
        let jumps = chars.windows(2).filter(|w| w[0].is_lowercase() && w[1].is_uppercase()).count() as i32;
        letters - signs - 2 * jumps
    };
    let lossy = String::from_utf8_lossy(line);
    let broken = lossy.chars().filter(|&c| c == '\u{fffd}').count();
    let right = lossy.chars().filter(|&c| !c.is_ascii() && c != '\u{fffd}').count();
    // Mostly UTF-8 with a character cut in half.
    if right > broken * 4 {
        return lossy.into_owned();
    }
    let (ansi, oem) = (read(CP_ACP), read(CP_OEMCP));
    if sense(&oem) > sense(&ansi) { oem } else { ansi }
}
#[cfg(unix)]
fn foreign(line: &[u8]) -> String {
    String::from_utf8_lossy(line).into_owned()
}

/// Without colors, Windows line ends and all but the last state of a progress bar.
pub(crate) fn clean(text: &str) -> String {
    #[cfg(feature = "blood")]
    return blood_output::render(text, 0, 0).0;
    #[cfg(not(feature = "blood"))]
    clean_rust(text)
}

#[cfg(feature = "blood")]
#[path = "blood_output.rs"]
mod blood_output;

fn visible(raw: &[u8], bytes: usize, lines: usize) -> (String, usize, usize) {
    #[cfg(feature = "blood")]
    {
        // A single validation pass handles ordinary UTF-8 logs. Decode
        // legacy console output line-by-line with the platform code pages.
        let decoded;
        let text = match std::str::from_utf8(raw) {
            Ok(text) => text,
            Err(_) => { decoded = decode(raw); &decoded }
        };
        return blood_output::render(text, bytes, lines);
    }
    #[cfg(not(feature = "blood"))]
    visible_rust(raw, bytes, lines)
}

#[cfg(any(not(feature = "blood"), test))]
fn visible_rust(raw: &[u8], bytes: usize, lines: usize) -> (String, usize, usize) {
    let mut text = clean_rust(&decode(raw));
    if lines == 0 { return (text, 0, 0); }
    let body = text.strip_suffix('\n').unwrap_or(&text);
    let (mut from, mut taken) = (body.len(), 0);
    for line in body.rsplit('\n').take(lines) {
        let room = body.len() - from + line.len() + (taken > 0) as usize;
        if room > bytes {
            break;
        }
        from = body.len() - room;
        taken += 1;
    }
    if taken == 0 {
        from = body.len() - bytes;
        while !body.is_char_boundary(from) { from += 1; }
    }
    text.truncate(body.len());
    (text, from, taken)
}

#[cfg(any(not(feature = "blood"), test))]
fn clean_rust(text: &str) -> String {
    if !text.contains(['\x1b', '\r']) {
        return text.to_string();
    }
    let mut out = String::with_capacity(text.len());
    for line in text.split_inclusive('\n') {
        let end = if line.ends_with('\n') { "\n" } else { "" };
        let mut line = line.trim_end_matches(['\n', '\r']);
        if line.matches('\r').count() > 3 {
            line = line.rsplit('\r').find(|part| !part.trim().is_empty()).unwrap_or("");
        }
        let mut chars = line.chars().peekable();
        while let Some(ch) = chars.next() {
            if ch != '\x1b' {
                out.push(ch);
                continue;
            }
            match chars.next() {
                Some('[') => while chars.next().is_some_and(|c| !('@'..='~').contains(&c)) {},
                Some(']') => while let Some(c) = chars.next() {
                    if c == '\x07' || c == '\x1b' && chars.next_if_eq(&'\\').is_some() {
                        break;
                    }
                },
                Some('(' | ')') => drop(chars.next()),
                _ => {}
            }
        }
        out.push_str(end);
    }
    out
}

fn is_build(command: &str) -> bool {
    command.contains("git clone") || command.split(|c: char| !c.is_ascii_alphanumeric()).any(|word| BUILDS.contains(&word))
}

impl Job {
    /// Two threads: one reads until nobody can write any more, one waits for the end.
    fn start(id: u32, command: &str, program: &Program, argv: Option<&[&str]>, wall: Option<&Wall>, caches: &[(&'static str, String)], cwd: &Path, limit: Duration) -> std::io::Result<Arc<Job>> {
        let mut vars: Vec<_> = program.vars.iter().map(|(name, value)| (*name, value.as_str())).collect();
        let starting = cfg!(windows) && argv.is_none() && wall.is_some();
        let runner;
        let args = match argv {
            Some(words) => &words[1..],
            None => {
                vars.push(("ZARYA_COMMAND", command));
                let script = if starting {
                    runner = format!(r"builtin printf '\0' && {RUNNER}");
                    runner.as_str()
                } else { RUNNER };
                &["-c", script][..]
            }
        };
        if wall.is_some() {
            vars.extend(caches.iter().map(|(name, value)| (*name, &value[..])));
        }
        // Without it Git Bash counts bytes instead of letters. A terminal gets it from the profile.
        if ["LANG", "LC_ALL", "LC_CTYPE"].iter().all(|name| std::env::var_os(name).is_none_or(|v| v.is_empty())) {
            vars.push(("LANG", "C.UTF-8"));
        }
        let (child, mut pipe) = Child::start(&program.path, args, cwd, &vars, wall)?;
        let state = State::new(command, starting);
        let job = Arc::new(Job { id, command: command.into(), walled: wall.is_some(), born: Instant::now(), child, state: Mutex::new(state), news: Condvar::new() });
        let reads = job.clone();
        std::thread::spawn(move || {
            let mut room = vec![0; 32 * 1024];
            loop {
                let n = match pipe.read(&mut room) {
                    Ok(0) => {
                        reads.state.lock().unwrap().read_eof();
                        break;
                    }
                    Ok(n) => n,
                    Err(e) if e.kind() == std::io::ErrorKind::Interrupted => continue,
                    Err(_) => break, // Missing output can never prove a failed launch.
                };
                let mut state = reads.state.lock().unwrap();
                // What a server prints later belongs to nobody, but somebody has to read it.
                if state.end.is_some() || state.out.bytes > FLOOD {
                    continue;
                }
                let data = state.payload(&mut room[..n]);
                if data.is_empty() {
                    reads.news.notify_all();
                    continue;
                }
                state.heard = Instant::now();
                if let Some(evidence) = &mut state.evidence {
                    evidence.push(data);
                }
                state.out.push(data);
                if state.out.bytes > FLOOD {
                    state.stopped = true;
                    reads.child.kill();
                }
                reads.news.notify_all();
            }
            reads.news.notify_all();
        });
        let waits = job.clone();
        std::thread::spawn(move || {
            let code = waits.child.wait(limit).unwrap_or_else(|| {
                waits.state.lock().unwrap().late = true;
                waits.child.kill();
                waits.child.wait(Duration::from_secs(5)).unwrap_or(1)
            });
            let over = Instant::now();
            let mut state = waits.state.lock().unwrap();
            while !state.closed && (over.elapsed() < LINGER || state.heard.elapsed() < LINGER) {
                state = waits.news.wait_timeout(state, LINGER / 4).unwrap().0;
            }
            // A process left behind can still write files and the status of
            // the original shell cannot attest to that process's success.
            if !state.closed || state.stopped || state.late {
                state.evidence = None;
            }
            // Windows accounting can still list a just-exited program or its
            // console host. Use the remainder of the pipe grace period before
            // publishing any foreground result, or a fast subagent can finish
            // before its parent's recovery journal sees the changed files.
            let mut pause = Duration::from_millis(1);
            while (state.evidence.is_some() || cfg!(windows) && state.closed) && waits.child.active_group() {
                let Some(left) = LINGER.checked_sub(over.elapsed()) else {
                    state.evidence = None;
                    break;
                };
                state = waits.news.wait_timeout(state, pause.min(left)).unwrap().0;
                pause = (pause * 2).min(Duration::from_millis(10));
            }
            if !state.late {
                waits.child.release();
            }
            state.end = Some(code);
            waits.news.notify_all();
        });
        Ok(job)
    }

    fn cancel(&self) {
        let mut state = self.state.lock().unwrap();
        if state.end.is_none() || self.child.active_group() {
            state.stopped = true;
        }
        drop(state);
        self.child.kill();
    }

    fn stop(&self) {
        self.cancel();
        let state = self.state.lock().unwrap();
        let _ = self.news.wait_timeout_while(state, Duration::from_secs(3), |s| s.end.is_none());
    }

    fn age(&self) -> u64 {
        self.born.elapsed().as_secs_f64().round() as u64
    }

    fn name(&self) -> String {
        self.command.lines().next().unwrap_or("").chars().take(80).collect()
    }
}

impl Shell {
    /// `tell` hears whether there is a wall, and if not, why.
    pub fn new(cwd: &Path, access: &Access, tell: impl Fn(Option<String>) + Send + 'static) -> Shell {
        let rules = access.clone();
        let prepares = std::thread::spawn(move || {
            let guard = Guard::new(&rules);
            tell(guard.trouble.clone());
            guard
        });
        let seconds = |name: &str, usual: f64| std::env::var(name).ok().and_then(|v| v.parse().ok()).unwrap_or(usual);
        Shell { access: access.clone(), guard: None, prepares: Some(prepares), cwd: cwd.into(), kept: Vec::new(), left: Vec::new(), observing: VecDeque::new(), diagnostic: None, count: 0, quiet: seconds("ZARYA_QUIET", 60.0), patience: seconds("ZARYA_PATIENCE", 180.0), build: 900.0 }
    }

    /// Host feedback for the last native call, delivered at most once.
    pub fn take_diagnostic(&mut self) -> Option<(&'static str, &'static str)> {
        self.diagnostic.take()
    }

    /// The job number stays unchanged across waits, stops and launch retries.
    pub fn started(&self) -> u32 {
        self.count
    }

    /// Nonblocking poll. No action by the agent is required to reap a result.
    pub fn completions(&mut self) -> Vec<Completion> {
        let mut results = Vec::new();
        self.observing.retain(|(job, own)| {
            let Ok(mut state) = job.state.try_lock() else { return true };
            let Some(code) = state.end else { return true };
            if job.child.active_group() {
                return true;
            }
            results.push(Completion {
                id: job.id, own: *own,
                code: (!state.late).then_some(code),
                timed_out: state.late,
                stopped: state.stopped,
                evidence: !state.late && !state.stopped && state.evidence.take().is_some_and(Evidence::finish),
            });
            false
        });
        results
    }

    /// Waits until it is known what /tmp is and what the commands may do.
    pub fn walled(&self) -> bool {
        self.guard.as_ref().is_some_and(|g| g.wall.is_some())
    }

    pub fn ready(&mut self) -> Result<(), String> {
        if let Some(prepares) = self.prepares.take() {
            self.guard = prepares.join().ok();
        }
        let guard = self.guard.as_mut().ok_or("The sandbox has failed, no command can run.")?;
        guard.renew(&self.access)
    }

    /// Commands that go on behind the agent's back.
    pub fn running(&mut self) -> Vec<(u32, String)> {
        self.left.retain(|job| !job.child.left().is_empty());
        self.kept.iter().filter(|job| job.state.lock().unwrap().end.is_none()).chain(&self.left).map(|job| (job.id, job.name())).collect()
    }

    pub fn stop_all(&mut self) {
        for job in self.kept.drain(..) {
            job.cancel();
        }
    }

    /// `own` means that the user has typed it: no wall, and nobody has to be asked how long it may take.
    pub fn bash(&mut self, command: &str, timeout: Option<f64>, own: bool, control: &Control, tell: &dyn Fn(String)) -> Result<Done, String> {
        self.run(command, None, timeout, own, control, tell)
    }

    pub fn tool(&mut self, args: &serde_json::Value, control: &Control, tell: &dyn Fn(String)) -> Result<Done, String> {
        let command = crate::tools::text(args, "bash", "command")?;
        let timeout = crate::tools::number(args, "timeout");
        self.run(command, direct::words(args).as_deref(), timeout, false, control, tell)
    }

    fn run(&mut self, command: &str, argv: Option<&[&str]>, timeout: Option<f64>, own: bool, control: &Control, tell: &dyn Fn(String)) -> Result<Done, String> {
        self.diagnostic = None;
        if timeout.is_some_and(|t| !(t > 0.0 && t < 2e6)) {
            return Err("Invalid timeout: must be a positive number of seconds".into());
        }
        if !own && crate::risk::destructive(command, argv) {
            return Err(crate::risk::DISCARD.into());
        }
        self.ready()?;
        if !own && !self.walled() && std::env::var("ZARYA_REQUIRE_SANDBOX").as_deref() == Ok("1") {
            return Err("Not run: ZARYA_REQUIRE_SANDBOX=1 requires Windows PSEC for agent commands. Use native file tools or ask the user.".into());
        }
        // A rejected path or failed probe in the new policy encoder must
        // never silently turn a protected tool into an unrestricted process.
        #[cfg(all(windows, zarya_host))]
        if !own && !self.walled() && std::env::var("ZARYA_WALL").as_deref() != Ok("0") {
            return Err("Not run: Windows PSEC did not initialize. Use native file tools or ask the user.".into());
        }
        let id = self.count + 1;
        let limit = timeout.unwrap_or(FORGOTTEN);
        let (quiet, patience) = if own { (f64::MAX, f64::MAX) } else { (self.quiet, if is_build(command) { self.build } else { self.patience }) };
        let guard = self.guard.as_ref().ok_or("There is no bash.")?;
        let program = match argv {
            Some(words) => direct::resolve(words[0], &self.cwd)?,
            None => Program { path: guard.bash.clone(), vars: vec![] },
        };
        let mut tries = 3;
        loop {
            let guard = self.guard.as_ref().ok_or("There is no bash.")?;
            let wall = guard.wall.as_ref().filter(|_| !own);
            let job = Job::start(id, command, &program, argv, wall, &self.access.caches(), &self.cwd, Duration::from_secs_f64(limit))
                .map_err(|e| {
                    self.diagnostic = diagnostics::launch(wall.is_some(), e.kind());
                    format!("Could not start {}: {e}", program.path.display())
                })?;
            let result = self.follow(job.clone(), limit, control, tell, |job, state| {
                // A zero quiet interval used to expose a failed launch as a
                // background job before we could observe the loader status.
                if state.awaiting_start(job.born.elapsed()) {
                    return None;
                }
                if state.heard.elapsed().as_secs_f64() >= quiet {
                    return Some(format!("no output for the last {:.0} s", state.heard.elapsed().as_secs_f64()));
                }
                (job.born.elapsed().as_secs_f64() >= patience).then(|| "and it still prints".into())
            });
            // Never replay a native program, a command the shell could have
            // started, or a job already returned to the background.
            let state = job.state.lock().unwrap();
            tries -= 1;
            if tries == 0 || result.is_ok() || control.stopped() || control.hurried() || !state.failed_to_start() {
                drop(state);
                self.count = id;
                // A long-lived service can outlive many tasks. Forgetting an
                // old observation never publishes a speculative completion.
                if self.observing.len() == OBSERVATIONS {
                    self.observing.pop_front();
                }
                self.observing.push_back((job, own));
                return result;
            }
            // The unacknowledged shell never started the command. Do not
            // attach a loader hint from this attempt to a later running job.
            self.diagnostic = None;
        }
    }

    pub fn job(&mut self, action: &str, id: Option<u32>, seconds: Option<f64>, control: &Control, tell: &dyn Fn(String)) -> Result<Done, String> {
        self.diagnostic = None;
        let found = match id {
            Some(id) => self.kept.iter().find(|job| job.id == id),
            None => self.kept.last(),
        };
        if found.is_none() && let Some(at) = self.left.iter().rposition(|job| id.is_none_or(|id| job.id == id)) {
            return Ok(Done::text(self.leftover(at, action == "stop")));
        }
        let Some(job) = found.cloned() else {
            return Err("There is no such job: it has ended and its result was already given, or it was stopped.".into());
        };
        if action == "stop" && job.state.lock().unwrap().end.is_none() {
            job.stop();
            self.kept.retain(|kept| kept.id != job.id);
            let tail = job.state.lock().unwrap().out.short();
            return Ok(Done::text(format!("{tail}[Job {} was stopped after {} s, with everything it had started.]", job.id, job.age())));
        }
        let began = Instant::now();
        let enough = seconds.unwrap_or(self.quiet).clamp(1.0, self.build);
        self.follow(job, FORGOTTEN, control, tell, |_, state| {
            if began.elapsed().as_secs_f64() < enough {
                return None;
            }
            let silent = state.heard.elapsed().as_secs_f64();
            Some(if silent >= enough { format!("no output for the last {silent:.0} s") } else { "and it still prints".into() })
        })
    }

    /// About a command that is over while something it has started goes on.
    fn leftover(&mut self, at: usize, stop: bool) -> String {
        let job = if stop { self.left.remove(at) } else { self.left[at].clone() };
        let names = job.child.left().join(", ");
        match (names.is_empty(), stop) {
            (true, _) => format!("[Nothing of job {} runs any more.]", job.id),
            (_, true) => {
                job.cancel();
                format!("[{names} of job {} was stopped.]", job.id)
            }
            _ => format!("[{names} of job {} still runs. There is no more output to wait for: such a program has to write into a file.]", job.id),
        }
    }

    /// Watches a job until it ends or `tired` says why it is time to ask the agent.
    fn follow(&mut self, job: Arc<Job>, limit: f64, control: &Control, tell: &dyn Fn(String), tired: impl Fn(&Job, &State) -> Option<String>) -> Result<Done, String> {
        let forget = |kept: &mut Vec<Arc<Job>>| kept.retain(|other| other.id != job.id);
        let mut told = (0, Instant::now());
        let mut state = job.state.lock().unwrap();
        loop {
            if let Some(code) = state.end {
                let out = &state.out;
                forget(&mut self.kept);
                if out.bytes > FLOOD {
                    return Err(format!("{}[Stopped after 50 MB of output: this looks like an endless loop. Send a long output to a file.]", out.short()));
                }
                let (mut text, note) = out.text();
                if !state.late && !state.stopped {
                    self.diagnostic = diagnostics::finished(job.walled, &job.command, code, &text);
                }
                if !note.is_empty() {
                    text.push_str("\n\n");
                    text.push_str(&note);
                }
                if text.is_empty() {
                    text = "(no output)".into();
                }
                if !state.late && !job.child.left().is_empty() {
                    // Some only need a moment to end.
                    std::thread::sleep(LINGER);
                    let names = job.child.left().join(", ");
                    if !names.is_empty() {
                        text += &format!("\n\n[{names} still runs in the background. This is job {}: stop it with the job tool when nobody needs it any more.]", job.id);
                        self.left.push(job.clone());
                    }
                }
                if state.late {
                    let text = if out.bytes == 0 { String::new() } else { text + "\n\n" };
                    return Err(format!("{text}Command timed out after {limit} seconds"));
                }
                return if code == 0 { Ok(Done { exit: Some(code), ..Done::text(text) }) } else { Err(format!("{text}\n\nCommand exited with code {code}")) };
            }
            if control.stopped() {
                drop(state);
                job.stop();
                forget(&mut self.kept);
                let text = job.state.lock().unwrap().out.whole();
                return Err(format!("{text}{}Command aborted", if text.is_empty() { "" } else { "\n\n" }));
            }
            if control.hurried() {
                let tail = state.out.short();
                drop(state);
                forget(&mut self.kept);
                let (id, age) = (job.id, job.age());
                self.kept.push(job);
                return Ok(Done { running: Some(id), ..Done::text(format!("{tail}[Nobody waits for it after {age} s, because the user has said something. This is job {id}: it goes on in the background, and the job tool waits for it or stops it.]")) });
            }
            if let Some(why) = tired(&job, &state) {
                let tail = state.out.short();
                drop(state);
                forget(&mut self.kept);
                let (id, age) = (job.id, job.age());
                self.kept.push(job);
                return Ok(Done { running: Some(id), ..Done::text(format!(
                    "{tail}[Still running after {age} s, {why}. This is job {id}: it goes on in the background, and its files stay locked. Decide with the job tool:\n\
                    - \"stop\" if it hangs: an endless loop, a program that waits for input;\n\
                    - \"wait\" if this is expected: a long build or test, or output held back by a pipe into tail, head or grep.\n\
                    A window opened for the user may stay open: then just go on.]"
                )) });
            }
            if state.out.bytes > told.0 && told.1.elapsed() >= TICK {
                told = (state.out.bytes, Instant::now());
                let last = &state.out.tail[state.out.tail.len().saturating_sub(4000)..];
                tell(clean(&decode(last)));
            }
            state = job.news.wait_timeout(state, TICK).unwrap().0;
        }
    }
}

impl Drop for Shell {
    fn drop(&mut self) {
        self.stop_all();
    }
}

/// Every bash there is, the best first: ours beside the program, then the installed one.
#[cfg(windows)]
pub fn bashes() -> Vec<PathBuf> {
    if let Some(path) = std::env::var_os("ZARYA_BASH") {
        return vec![path.into()];
    }
    let exe = std::env::current_exe().unwrap_or_default();
    let mut all: Vec<PathBuf> = exe.ancestors().skip(1).take(4).map(|dir| dir.join("git/bin/bash.exe")).collect();
    all.extend(std::env::home_dir().map(|home| home.join(".zarya/git/bin/bash.exe")));
    for root in ["ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"] {
        if let Some(root) = std::env::var_os(root).map(PathBuf::from) {
            all.extend([root.join("Git/bin/bash.exe"), root.join("Programs/Git/bin/bash.exe")]);
        }
    }
    // Beside git, wherever it is. The bash.exe of System32 is WSL, another machine.
    let path = std::env::var_os("PATH").unwrap_or_default();
    all.extend(std::env::split_paths(&path).filter(|dir| dir.join("git.exe").is_file()).filter_map(|dir| Some(dir.parent()?.join("bin/bash.exe"))));
    all.retain(|path| path.is_file());
    all.dedup();
    all
}
#[cfg(unix)]
pub fn bashes() -> Vec<PathBuf> {
    if let Some(path) = std::env::var_os("ZARYA_BASH").filter(|p| !p.is_empty()) {
        return vec![path.into()];
    }
    vec![if Path::new("/bin/bash").exists() { "/bin/bash".into() } else { "sh".into() }]
}

/// The git beside the best bash. Its own program, because the one on PATH only starts it, and that takes longer.
pub fn git() -> PathBuf {
    let places = ["mingw64/bin/git.exe", "ucrt64/bin/git.exe", "clangarm64/bin/git.exe"];
    let found = bashes().iter().flat_map(|bash| bash.ancestors().skip(2).take(2).flat_map(|root| places.map(|place| root.join(place))).collect::<Vec<_>>()).find(|git| git.is_file());
    found.unwrap_or("git".into())
}

#[cfg(test)]
mod completion_tests {
    use super::*;

    struct Fixture(PathBuf);

    impl Fixture {
        fn new(script: &str) -> (Self, Shell) {
            let unique = std::time::UNIX_EPOCH.elapsed().unwrap().as_nanos();
            let cwd = std::env::temp_dir().join(format!("zarya-check-{}-{unique}", std::process::id()));
            std::fs::create_dir(&cwd).unwrap();
            std::fs::write(cwd.join("check.sh"), script).unwrap();
            let access = Access::new(&cwd, &[], &[], None, false);
            let shell = Shell::new(&cwd, &access, |_| {});
            (Self(cwd), shell)
        }
    }

    impl Drop for Fixture {
        fn drop(&mut self) {
            let _ = std::fs::remove_file(self.0.join("check.sh"));
            let _ = std::fs::remove_dir(&self.0);
        }
    }

    fn await_completion(shell: &mut Shell) -> Completion {
        let deadline = Instant::now() + Duration::from_secs(8);
        loop {
            let events = shell.completions();
            if !events.is_empty() {
                assert_eq!(events.len(), 1);
                assert!(shell.completions().is_empty());
                return events[0];
            }
            assert!(Instant::now() < deadline, "no completion after the group exited");
            std::thread::sleep(Duration::from_millis(10));
        }
    }

    #[test]
    fn foreground_test_is_visible_before_the_next_command() {
        let (_files, mut shell) = Fixture::new("echo '3 tests passed'\n");
        for i in 1..=4 {
            shell.bash("bash check.sh", None, false, &Control::default(), &|_| {}).unwrap();
            assert_eq!(shell.completions(), vec![Completion {
                id: i, code: Some(0), stopped: false, timed_out: false, own: false, evidence: true,
            }]);
            assert!(shell.completions().is_empty());
        }
        assert!(shell.bash("bash check.sh", Some(-1.0), false, &Control::default(), &|_| {}).is_err());
        assert_eq!(shell.started(), 4);
    }

    #[test]
    fn exit_status_is_the_childs_not_a_summary() {
        let (_files, mut shell) = Fixture::new("echo '3 passed'\nexit 9\n");
        let control = Control::default();
        assert_eq!(shell.started(), 0);
        assert!(shell.bash("bash check.sh", None, false, &control, &|_| {}).is_err());
        assert_eq!(shell.started(), 1);
        let event = await_completion(&mut shell);
        assert_eq!((event.id, event.code, event.stopped, event.timed_out, event.own), (1, Some(9), false, false, false));
        shell.bash("bash check.sh | tail -1", None, false, &control, &|_| {}).unwrap();
        let event = await_completion(&mut shell);
        assert_eq!((event.id, event.code, event.evidence), (2, Some(0), false));
    }

    #[test]
    fn only_an_unacknowledged_loader_failure_can_be_retried() {
        let mut state = State::new("bash check.sh", true);
        assert!(state.awaiting_start(Duration::ZERO));
        assert!(!state.awaiting_start(STARTUP));
        state.end = Some(STILLBORN);
        // A delayed reader may still have the acknowledgement in its pipe.
        assert!(!state.failed_to_start());
        state.read_eof();
        assert!(!state.failed_to_start());
        let mut state = State::new("bash check.sh", true);
        state.read_eof();
        state.end = Some(STILLBORN);
        assert!(state.failed_to_start());
        state.stopped = true;
        assert!(!state.failed_to_start());
        state.stopped = false;
        state.late = true;
        assert!(!state.failed_to_start());
        state.late = false;
        state.end = Some(2);
        assert!(!state.failed_to_start());
        state.end = Some(STILLBORN);
        // Even a completely silent command can already have done work.
        assert!(state.payload(&mut [0]).is_empty());
        assert!(!state.awaiting_start(Duration::ZERO));
        assert!(!state.failed_to_start());
        let mut direct = State::new("tool", false);
        direct.closed = true;
        direct.end = Some(STILLBORN);
        assert!(!direct.failed_to_start());
    }

    #[test]
    fn startup_acknowledgement_is_not_output_or_evidence() {
        let mut state = State::new("bash check.sh", true);
        assert_eq!(state.payload(&mut b"warning\n\0first\0line".to_vec()), b"warning\nfirst\0line");
        assert_eq!(state.payload(&mut b"\0second".to_vec()), b"\0second");
        let mut state = State::new("bash check.sh", true);
        assert_eq!(state.payload(&mut b"\0first".to_vec()), b"first");
        let mut direct = State::new("tool", false);
        assert_eq!(direct.payload(&mut b"\0first".to_vec()), b"\0first");
    }

    #[test]
    fn permission_advice_is_separate_from_jobs_and_evidence() {
        let (_files, mut shell) = Fixture::new("sleep 0.25\necho 'cannot stage file (errno 13)'\nexit 2\n");
        let control = Control::default();
        shell.quiet = 0.0;
        let started = shell.bash("bash check.sh", None, false, &control, &|_| {}).unwrap();
        assert_eq!(started.running, Some(1));
        assert_eq!(shell.take_diagnostic(), None);
        let result = shell.job("wait", Some(1), Some(5.0), &control, &|_| {}).err().unwrap();
        assert!(result.contains("cannot stage file (errno 13)"), "{result:?}");
        assert!(result.ends_with("Command exited with code 2"));
        assert!(!result.contains("sandbox"));
        let expected = shell.walled().then_some("permission");
        assert_eq!(shell.take_diagnostic().map(|h| h.0), expected);
        assert_eq!(shell.take_diagnostic(), None);
        let event = await_completion(&mut shell);
        assert_eq!((event.code, event.evidence), (Some(2), false));
        assert!(shell.bash("bash check.sh", None, true, &control, &|_| {}).is_err());
        assert_eq!(shell.take_diagnostic(), None);
    }

    #[test]
    fn finished_background_check_is_reported_once_even_before_wait() {
        let (_files, mut shell) = Fixture::new("sleep 0.25\necho '2 tests passed'\n");
        shell.quiet = 0.0;
        let control = Control::default();
        shell.bash("bash check.sh", None, false, &control, &|_| {}).unwrap();
        let observed = await_completion(&mut shell);
        assert_eq!((observed.id, observed.code, observed.evidence), (1, Some(0), true));
        shell.job("wait", Some(1), None, &control, &|_| {}).unwrap();
        assert!(shell.completions().is_empty());
        assert_eq!(shell.started(), 1);
    }

    #[test]
    fn stop_and_timeout_are_distinct() {
        let (_files, mut shell) = Fixture::new("echo '1 passed'\nsleep 3\n");
        let control = Control::default();
        assert!(shell.bash("bash check.sh", Some(0.1), true, &control, &|_| {}).is_err());
        let event = await_completion(&mut shell);
        assert!(event.own && event.timed_out && !event.stopped && !event.evidence);
        shell.quiet = 0.0;
        shell.bash("bash check.sh", None, false, &control, &|_| {}).unwrap();
        shell.job("stop", Some(2), None, &control, &|_| {}).unwrap();
        let event = await_completion(&mut shell);
        assert!(event.stopped && !event.timed_out && !event.evidence && !event.own);
    }

    #[test]
    fn shell_exit_is_not_group_exit() {
        let (_files, mut shell) = Fixture::new("sleep 1.25 >/dev/null 2>&1 &\necho '4 passed'\n");
        shell.bash("bash check.sh", None, false, &Control::default(), &|_| {}).unwrap();
        assert!(shell.completions().is_empty());
        let event = await_completion(&mut shell);
        assert_eq!((event.id, event.code, event.evidence), (1, Some(0), false));
    }
}
