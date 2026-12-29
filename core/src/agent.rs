//! The loop of the agent: ask the model, do what it calls for, give back the results, until it has nothing more to call.
use crate::model::{self, Call, Piece, Reply, Trouble};
use crate::server::{self, Load, Model};
use crate::shell::Shell;
use crate::protection::{Protection, Ticket};
use crate::snaps::Snaps;
use crate::talk::{Old, Seen, Talk};
use crate::tools::{self, Done};
use crate::wall::{self, Access};
use serde_json::{Value, json};
#[cfg(any(not(feature = "blood"), test))]
use std::collections::HashMap;
use std::collections::HashSet;
#[cfg(feature = "blood")]
#[path = "blood_agent.rs"]
mod blood_agent;
use std::hash::{DefaultHasher, Hash, Hasher};
use std::net::{Shutdown, TcpStream};
use std::path::PathBuf;
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::mpsc::{Receiver, Sender, channel};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

/// A whole big file has to fit into one answer.
#[cfg(any(not(feature = "blood"), test))]
const ANSWER: u64 = 98304;
#[path = "driver.rs"]
mod driver;
/// How long a change waits for the snapshot before it.
const PATIENCE: Duration = Duration::from_secs(20);
/// So many of the last turns have to be old ones before it is a circle, each of them made so many times. In a circle that was
/// cut before that many turns are enough.
#[cfg(any(not(feature = "blood"), test))]
const ROUND: usize = 6;
const OFTEN: usize = 3;
/// The same calls are a circle too when something else comes of them each time, such as another address, but only after so many.
/// In 76 real runs nothing but a circle came five times without another call between.
#[cfg(any(not(feature = "blood"), test))]
const ANYWAY: usize = 5;
/// From so many times in the same circle on the memory is folded.
const STUCK: usize = 3;
/// A server that was there before is waited for, so many seconds and so often without an answer between.
const ABSENCE: u64 = 1200;
const LOSSES: u32 = 5;

// One instance per top-level task. Each increase of effort changes Glimmer's
// system prefix, so never demote and never escalate twice on the same edit.
#[derive(Default)]
struct AdaptiveEffort {
    changes: bool,
    level: i8,
}

impl AdaptiveEffort {
    fn active(setup: &Setup, hired: bool) -> bool {
        !hired && !setup.attended && setup.model.id == "muse-sm86" && setup.model.effort == "medium"
            && std::env::var("ZARYA_ADAPTIVE_EFFORT").as_deref() == Ok("1")
    }

    // Decide once, before the first request. Ambiguous layouts retain the configured effort.
    fn single_source(cwd: &std::path::Path) -> bool {
        let Ok(mut files) = std::fs::read_dir(cwd) else { return false };
        let Some(Ok(file)) = files.next() else { return false };
        files.next().is_none() && file.file_type().is_ok_and(|kind| kind.is_file())
            && file.metadata().is_ok_and(|info| info.len() <= 8192)
            && matches!(file.path().extension().and_then(|s| s.to_str()),
                Some("c" | "cpp" | "cc" | "rs" | "go" | "py" | "js" | "ts" | "lua" | "rb" | "java"))
    }

    fn effort(&self) -> &str {
        match self.level {
            -1 => "low",
            0 => "medium",
            1 => "high",
            _ => "xhigh",
        }
    }

    fn source(path: &str, cwd: &std::path::Path) -> bool {
        let path = std::path::Path::new(path);
        let path = path.strip_prefix(cwd).unwrap_or(path);
        if path.has_root() || path.as_os_str().is_empty() || path.components().any(|c| c == std::path::Component::ParentDir) {
            return false;
        }
        !matches!(path.extension().and_then(|s| s.to_str()), Some("md" | "markdown" | "log" | "txt" | "csv" | "rst" | "tmp"))
    }

    // Intentionally conservative. A failed search, pipeline, background job
    // or inspection of the environment does not warrant re-prefilling a chat.
    fn validation(command: &str) -> bool {
        let command = command.trim();
        if command.contains(['\n', '|', ';', '&', '$', '\x60']) {
            return false;
        }
        let mut words = command.split_whitespace().skip_while(|s| s.split_once('=')
            .is_some_and(|(k, _)| !k.is_empty() && k.chars().all(|c| c.is_ascii_alphanumeric() || c == '_')));
        let Some(exe) = words.next() else { return false };
        let name = exe.rsplit('/').next().unwrap_or(exe);
        let arg = words.next().unwrap_or("");
        if matches!(arg, "-V" | "-v" | "--version" | "-h" | "--help" | "--list" | "--collect-only") {
            return false;
        }
        match name {
            "pytest" | "ctest" | "jest" | "vitest" | "make" | "ninja" | "gcc" | "g++" | "clang" | "clang++" | "cc" | "rustc" => true,
            "cargo" | "npm" | "yarn" | "pnpm" | "go" | "dotnet" => matches!(arg, "test" | "check" | "build"),
            "cmake" => arg == "--build",
            "python" | "python3" | "node" | "ruby" | "bash" | "sh" => match arg {
                "-m" => matches!(words.next(), Some("pytest" | "unittest" | "compileall" | "py_compile")),
                "-c" | "-e" => command.contains("assert"),
                "--test" => true,
                file => file.ends_with(".py") || file.ends_with(".js") || file.ends_with(".rb") || file.ends_with(".sh"),
            },
            _ => exe.starts_with("./") && !exe.starts_with("./../"),
        }
    }

    fn observe(&mut self, seen: &Seen, text: &str, cwd: &std::path::Path) {
        match seen.name.as_str() {
            "edit" | "write" | "fetch" if !seen.bad && seen.args["path"].as_str().is_some_and(|p| Self::source(p, cwd)) => self.changes = true,
            "bash" if self.changes && seen.bad && !text.contains("still runs in the background")
                && text.lines().any(|s| s.starts_with("Command exited with code ") || s.starts_with("Command timed out after "))
                && (seen.args["command"].as_str().is_some_and(Self::validation)
                    || seen.args.get("argv").is_some() && crate::risk::classify_at("bash", &seen.args, Some(cwd)) == crate::risk::Risk::Check) => {
                    self.level = (self.level + 1).min(2);
                    self.changes = false;
                }
            _ => {}
        }
    }
}

/// One answer with calls: a print of what was called and what came of it, one of the calls alone, its place in the conversation,
/// and what it was for the eye.
#[derive(Clone)]
struct Turn {
    print: u64,
    call: u64,
    place: usize,
    what: String,
}
/// The turns since the last fold, to notice when the agent goes round in circles.
#[derive(Default)]
struct Trail {
    turns: Vec<Turn>,
    /// Positions become invalid after a fold. These fingerprints of entire
    /// call/result batches stay valid across folds, retries and unwinding.
    recent: std::collections::VecDeque<(u64, bool)>,
    folds: usize,
    /// The prints of circles that were cut already, and how often in a row the agent came back into one.
    closed: HashSet<u64>,
    again: usize,
    /// Where the last word about it stands.
    word: Option<usize>,
}
impl Trail {
    /// Where the circles begin, and whether the results are the same too.
    fn circle(&self) -> Option<(usize, bool)> {
        #[cfg(feature = "blood")]
        return blood_agent::circle(self);
        #[cfg(not(feature = "blood"))]
        self.rust_circle()
    }
    #[cfg(any(not(feature = "blood"), test))]
    fn rust_circle(&self) -> Option<(usize, bool)> {
        let find = |key: fn(&Turn) -> u64, often: usize| {
            let mut times: HashMap<u64, usize> = HashMap::new();
            self.turns.iter().for_each(|turn| *times.entry(key(turn)).or_default() += 1);
            let last = |old: &dyn Fn(&Turn) -> bool| self.turns.iter().rev().take_while(|turn| old(turn)).count();
            let (round, back) = (last(&|turn| times[&key(turn)] >= often), last(&|turn| self.closed.contains(&key(turn)) && self.word.is_none_or(|word| turn.place > word)));
            (round >= ROUND || back >= OFTEN).then(|| self.turns.len() - round.max(back))
        };
        find(|turn| turn.print, OFTEN).map(|start| (start, true)).or_else(|| find(|turn| turn.call, ANYWAY).map(|start| (start, false)))
    }
    /// After a fold nothing stands where it was.
    fn folded(&mut self) {
        self.turns.clear();
        self.word = None;
        self.folds += 1;
    }

    fn stalled(&mut self, print: u64, inspection: bool) -> bool {
        const PERIOD: usize = 8;
        if self.recent.len() == PERIOD * OFTEN { self.recent.pop_front(); }
        self.recent.push_back((print, inspection));
        #[cfg(feature = "blood")]
        return blood_agent::stalled(self);
        #[cfg(not(feature = "blood"))]
        self.rust_stalled(inspection)
    }
    #[cfg(any(not(feature = "blood"), test))]
    fn rust_stalled(&self, inspection: bool) -> bool {
        const PERIOD: usize = 8;
        // Non-periodic loops mix known reads with searches in changing
        // order. Require several folds, six redundant inspections in ten
        // turns, and two redundant ones at the end. New ranges, changed
        // results and ordinary investigation all get room to continue.
        if inspection && self.folds >= STUCK && self.recent.len() >= 10 {
            let mut seen = HashSet::new();
            let (mut repeats, mut streak) = (0, 0);
            for (i, &(key, lookup)) in self.recent.iter().enumerate() {
                if lookup && !seen.insert(key) && i >= self.recent.len() - 10 {
                    repeats += 1;
                    streak += 1;
                } else {
                    streak = 0;
                }
            }
            if repeats >= ROUND && streak >= 2 { return true; }
        }
        let min = if self.folds >= 2 { ROUND } else { ROUND * 2 };
        (1..=PERIOD).any(|period| {
            let count = (period * OFTEN).max(min);
            self.recent.len() >= count && self.recent.iter().rev().take(count - period)
                .eq(self.recent.iter().rev().skip(period).take(count - period))
        })
    }
}

#[derive(Clone)]
pub struct Word {
    pub text: String,
    /// For the agent itself, not for the subagent that is at work.
    pub main: bool,
}

/// The way to stop the agent from another thread, whatever it is doing.
#[derive(Default)]
pub struct Control {
    stopped: AtomicBool,
    /// Shared with the interactive reader, which alone may approve a draft.
    pub spec: Mutex<crate::spec::Draft>,
    /// How many times another model was wanted. The newest wish counts.
    wishes: AtomicU64,
    /// The suggestions for the next step are wanted. Anything else is more important.
    aside: AtomicBool,
    /// Said while the agent works and not heard by it yet.
    waiting: Mutex<Vec<Word>>,
    /// That cannot wait for the end of the step.
    hurry: AtomicBool,
    /// The answer that is being written may be cut off for it.
    open: AtomicBool,
    stream: Mutex<Option<TcpStream>>,
}
impl Control {
    pub fn stopped(&self) -> bool {
        self.stopped.load(Ordering::SeqCst)
    }
    pub fn hurried(&self) -> bool {
        self.hurry.load(Ordering::SeqCst)
    }
    pub fn stop(&self) {
        self.stopped.store(true, Ordering::SeqCst);
        self.keep(None);
    }
    /// Cuts the connection before this one, and this one too if the stop came earlier.
    pub fn keep(&self, stream: Option<TcpStream>) {
        let mut slot = self.stream.lock().unwrap();
        if let Some(old) = std::mem::replace(&mut *slot, stream) {
            cut(&old);
        }
        if (self.stopped() || self.open.load(Ordering::SeqCst) && self.hurried()) && let Some(new) = slot.take() {
            cut(&new);
        }
    }
}

/// The end of what the model thought, enough to go on from there.
fn tail(thoughts: &str) -> &str {
    let end = thoughts.trim();
    end.char_indices().rev().nth(2000).map_or(end, |(at, _)| &end[at..])
}

fn cut(stream: &TcpStream) {
    let _ = stream.shutdown(Shutdown::Both);
    // Windows does not wake up a thread that already waits for the next byte.
    #[cfg(windows)]
    unsafe {
        use std::os::windows::io::AsRawSocket;
        windows_sys::Win32::System::IO::CancelIoEx(stream.as_raw_socket() as _, std::ptr::null());
    }
}

pub struct Setup {
    pub model: Model,
    pub models: Vec<Model>,
    /// Nobody has asked for this model, so one that is in memory already is better.
    pub any: bool,
    /// Tokens, if the server is not to be believed.
    pub limit: Option<u64>,
    /// Where the conversation is kept. Nothing means nowhere.
    pub session: Option<PathBuf>,
    pub cwd: PathBuf,
    pub access: Access,
    /// Nothing means that nobody could undo anything.
    pub snaps: Option<Snaps>,
    /// Independent recovery points, including headless and subagent work.
    pub protection: Option<Box<Protection>>,
    /// A task without a screen can opt into automatic effort increases.
    pub attended: bool,
    /// Nobody is here to try again when the server goes away, but somebody may bring it back.
    pub patient: bool,
}

/// What the extensions want of the model.
#[derive(Clone, Default)]
pub struct How {
    pub system: String,
    /// As they go to the server.
    pub tools: String,
    pub fold: Option<Fold>,
    /// So many tokens it may think at a stretch, zero is no limit.
    pub thoughts: u64,
}
/// How to fold a long conversation, in tokens. See lua/fold.lua.
#[derive(Clone)]
pub struct Fold {
    pub ask: String,
    pub reserve: u64,
    pub keep: u64,
    pub notes: u64,
}

pub enum Order {
    /// `asked` is what the user has said, `text` can have more from us.
    Task { text: String, asked: String, how: How },
    Fold(How),
    Open(PathBuf),
    /// Load the model, or this one from now on. With all there are.
    Use(Option<Model>, Vec<Model>),
    /// Free the card.
    Unload,
    /// Ask for the next steps of the user, see lua/next.lua.
    Next(String),
    /// A command that the user has typed.
    Shell(String),
    Network(String),
    /// With the place where it is kept.
    New(Option<PathBuf>),
}

/// What a tool of the extensions wants.
pub enum Next {
    /// One of our own tools. Without arguments it takes those of the call, and its result is that of the call.
    Do { tool: String, args: Option<Value> },
    Done(Done),
}

/// What the agent tells. Where it waits for an answer, nothing means: go on.
pub enum Step {
    Turn,
    Loading(Load),
    /// After `Loading`: the seconds, or why not. Without a reason nobody waits for it any more.
    Loaded(Result<f64, String>),
    /// It is this one now, or its room is another than we thought.
    Model(Model),
    Think(String),
    Text(String),
    /// Capture the arrival time before the UI queue and terminal redraw.
    Tokens(u64, Instant),
    /// A call of this tool is being written.
    Draft(model::Draft),
    /// One attempt, even if no Reply will follow (retry, fold or early disconnect).
    Inference(Value),
    Reply { text: String, finish: String, context: u64, written: u64 },
    /// A reason not to do it.
    Call { call: Call, args: Value, answer: Sender<Option<String>> },
    /// Begin the call, and go on with it after one of our own tools.
    Act { name: String, args: Value, answer: Sender<Next> },
    Did { done: Done, answer: Sender<Next> },
    Output(String),
    /// Counts from the HTTPS transport only, independent of tool output.
    Download { host: String, received: usize, total: Option<usize> },
    NetworkSummary(String),
    /// The user picks one of the options, or with `free` writes something else. Nothing means no answer.
    Ask { text: String, options: Vec<String>, free: bool, answer: Sender<Option<String>> },
    /// A folder was opened for the agent, for good or for this conversation.
    Opened { folder: PathBuf, always: bool },
    /// Whether the commands run behind the wall, and if not, why.
    Guard(Option<String>),
    /// A line for the user that goes away by itself, true if it is bad news.
    Notice(String, bool),
    /// Presentation only. A process finished with both test evidence and exit 0.
    TestPassed,
    /// The answer to `Order::Next`.
    Next(String),
    /// The command of the user is over.
    Ran(Done, f64),
    /// A subagent begins. Only with those tools, if there are any names.
    Hire { role: String, system: String, tools: Option<Vec<String>>, answer: Sender<How> },
    /// What it does. The questions in it want an answer like those of the agent itself.
    Inner(Box<Step>),
    Fired,
    Show { title: String, what: String, body: String, rows: usize },
    /// The memory is full and the model writes its notes.
    Fold,
    /// What is left of the conversation, made of what the user has said, the changed files and the notes.
    Folding { asked: Vec<String>, changed: Vec<String>, notes: String, answer: Sender<Option<String>> },
    Folded { before: u64, after: u64, notes: String },
    /// A conversation from the disk.
    Restored { old: Vec<Old>, context: u64 },
    /// The files are back as they were, or not. What the model has to know about it.
    Moved(Option<String>),
    /// A note for the model under the result.
    Result { done: Done, seconds: f64, answer: Sender<Option<String>> },
    Steered(String),
    /// The answer was cut off because the user has something to say.
    Cut,
    /// These steps came `times` times over, with the `same` results or others, and it is the circle number `again` of the same kind in a row.
    /// With an answer the repeats go, and the agent hears it.
    Circle { steps: Vec<String>, times: usize, again: usize, same: bool, answer: Sender<Option<String>> },
    /// Something to go on with.
    Finish { reply: Reply, running: Vec<(u32, String)>, answer: Sender<Option<String>> },
    /// True if it was stopped.
    End(Result<bool, String>),
}

pub struct Agent {
    control: Arc<Control>,
    orders: Sender<Order>,
}
impl Agent {
    pub fn start(setup: Setup, send: impl Fn(Step) + Send + Sync + 'static) -> Agent {
        let (orders, receive) = channel();
        let control = Arc::new(Control::default());
        let send: Arc<dyn Fn(Step) + Send + Sync> = Arc::new(send);
        let tell = send.clone();
        let shell = Shell::new(&setup.cwd, &setup.access, move |trouble| tell(Step::Guard(trouble)));
        let talk = Talk::new(setup.session.clone(), &setup.cwd);
        let mut work = Work { setup, how: How::default(), talk, shell, network: Default::default(), control: control.clone(), wishes: 0, orders: receive, send, hired: false, read_only: false, service_notes: Vec::new(), answer: String::new(), handed: Vec::new(), print: 0, met: false, losses: 0 };
        std::thread::spawn(move || work.run());
        Agent { control, orders }
    }
    pub fn order(&self, order: Order) {
        match order {
            Order::Next(_) => self.control.aside.store(true, Ordering::SeqCst),
            _ => self.hush(),
        }
        if matches!(order, Order::Task { .. } | Order::Fold(_) | Order::Shell(_)) {
            self.control.stopped.store(false, Ordering::SeqCst);
            self.control.hurry.store(false, Ordering::SeqCst);
        }
        if matches!(order, Order::Use(..) | Order::Unload) {
            self.control.stopped.store(false, Ordering::SeqCst);
            self.control.wishes.fetch_add(1, Ordering::SeqCst);
        }
        let _ = self.orders.send(order);
    }
    /// Said while the agent works. It hears it before its next request.
    pub fn say(&self, text: &str, main: bool) {
        self.control.waiting.lock().unwrap().push(Word { text: text.into(), main });
    }
    pub fn waiting(&self) -> Vec<Word> {
        self.control.waiting.lock().unwrap().clone()
    }
    /// The user wants this one back, or the last one.
    pub fn take_back(&self, i: Option<usize>) -> Option<String> {
        let mut waiting = self.control.waiting.lock().unwrap();
        let i = i.or(waiting.len().checked_sub(1)).filter(|i| *i < waiting.len())?;
        let word = waiting.remove(i);
        if waiting.is_empty() {
            self.control.hurry.store(false, Ordering::SeqCst);
        }
        Some(word.text)
    }
    /// What came too late for this task.
    pub fn unheard(&self) -> Vec<String> {
        std::mem::take(&mut *self.control.waiting.lock().unwrap()).into_iter().map(|word| word.text).collect()
    }
    /// What waits has to be heard now: the answer is cut off, and a command goes on in the background.
    pub fn hurry(&self) {
        let waiting = self.control.waiting.lock().unwrap();
        if !waiting.is_empty() {
            self.control.hurry.store(true, Ordering::SeqCst);
            if self.control.open.load(Ordering::SeqCst) {
                self.control.keep(None);
            }
        }
    }
    /// No suggestions any more.
    pub fn hush(&self) {
        if self.control.aside.swap(false, Ordering::SeqCst) {
            self.control.keep(None);
        }
    }
    pub fn stop(&self) {
        self.control.stop();
    }
    pub fn control(&self) -> Arc<Control> {
        self.control.clone()
    }
}

struct Work {
    network: crate::network::Permissions,
    setup: Setup,
    how: How,
    talk: Talk,
    shell: Shell,
    control: Arc<Control>,
    /// How many of them we know.
    wishes: u64,
    orders: Receiver<Order>,
    send: Arc<dyn Fn(Step) + Send + Sync>,
    /// A subagent is at work.
    hired: bool,
    read_only: bool,
    service_notes: Vec<String>,
    /// The last answer that was not only a call.
    answer: String,
    /// The files that a subagent has changed during the call.
    handed: Vec<String>,
    /// Of the last call and its result.
    print: u64,
    /// The server has answered before, and so often it has gone away since.
    met: bool,
    losses: u32,
}

fn effective_context(requested: Option<u64>, server: u64) -> u64 {
    requested.unwrap_or(server).min(server)
}

/// Leave space for the chat template and rounding in the prompt estimate.
/// A positive request lets the server adjudicate a nearly full prompt.
fn turn_budget(limit: u64, prompt: u64, thoughts: u64) -> (u64, u64) {
    #[cfg(feature = "blood")]
    return blood_agent::budget(limit, prompt, thoughts);
    #[cfg(not(feature = "blood"))]
    rust_budget(limit, prompt, thoughts)
}

#[cfg(any(not(feature = "blood"), test))]
fn rust_budget(limit: u64, prompt: u64, thoughts: u64) -> (u64, u64) {
    let margin = (limit / 16).min(1024);
    let answer = limit.saturating_sub(prompt).saturating_sub(margin).clamp(1, ANSWER);
    // Zero disables the local reasoning cutoff. Preserve that explicit choice.
    let before_text = answer.saturating_sub((answer / 4).min(1024)).max(1);
    (answer, thoughts.min(before_text))
}

impl Work {
    fn run(&mut self) {
        while let Ok(order) = self.orders.recv() {
            match order {
                Order::Network(arg) => match self.network.manage(&self.setup.cwd, &arg) {
                    Ok(text) => (self.send)(Step::NetworkSummary(text)),
                    Err(text) => (self.send)(Step::Notice(text, true)),
                },
                Order::Task { text, asked, how } => {
                    self.network.reset_task();
                    self.control.spec.lock().unwrap().task();
                    self.account_jobs();
                    if let Some(safety) = self.setup.protection.as_mut()
                        && let Err(reason) = self.shell.ready().and_then(|_| safety.start()).and_then(|_| safety.boundary(self.shell.walled()))
                    {
                        self.control.spec.lock().unwrap().end_intent();
                        (self.send)(Step::End(Err(format!("Cannot start project protection: {reason}"))));
                        continue;
                    }
                    self.talk.system(&how.system);
                    self.how = how;
                    let text = match self.setup.protection.as_mut().and_then(|p| p.handover()) {
                        Some(note) => format!("{text}\n[zarya: {note}]"),
                        None => text,
                    };
                    self.hear(text, Some(asked));
                    let end = self.task();
                    self.control.spec.lock().unwrap().end_intent();
                    self.network.reset_task();
                    if let Some(safety) = self.setup.protection.as_mut() {
                        safety.seal();
                    }
                    if self.control.stopped() {
                        self.shell.stop_all();
                    }
                    self.account_jobs();
                    if let Some(safety) = self.setup.protection.as_mut()
                        && (self.control.stopped() || end.is_err())
                        && let Err(reason) = safety.finish()
                    {
                        (self.send)(Step::Notice(reason, true));
                    }
                    (self.send)(Step::End(end));
                }
                Order::Fold(how) => {
                    self.talk.system(&how.system);
                    self.how = how;
                    let end = self.ready().map(|_| {
                        if !self.control.stopped() {
                            self.fold(None);
                        }
                        self.control.stopped()
                    });
                    (self.send)(Step::End(end));
                }
                Order::Use(model, all) => {
                    self.wishes += 1;
                    self.setup.models = all;
                    if let Some(model) = model {
                        (self.setup.model, self.setup.any) = (model, false);
                    }
                    if let Err(why) = self.ready() {
                        (self.send)(Step::Loaded(Err(why)));
                    }
                }
                Order::Unload => {
                    self.wishes += 1;
                    let (text, bad) = match server::clear(&self.setup.models, None) {
                        Ok(()) => (tr!("The card is free. The model loads with the next task"), false),
                        Err(why) => (why, true),
                    };
                    (self.send)(Step::Notice(text, bad));
                }
                Order::Next(ask) => self.next_steps(&ask),
                Order::Shell(command) => {
                    let began = Instant::now();
                    let _ = std::fs::create_dir_all(&self.setup.cwd);
                    let send = &self.send;
                    let done = self.shell.bash(&command, None, true, &self.control, &|text| send(Step::Output(text))).unwrap_or_else(Done::bad);
                    (self.send)(Step::Ran(done, began.elapsed().as_secs_f64()));
                    (self.send)(Step::End(Ok(self.control.stopped())));
                }
                Order::Open(path) => match Talk::open(&path) {
                    Ok((talk, old)) => {
                        self.network = Default::default();
                        self.shell.stop_all();
                        tools::forget_reads();
                        self.talk = talk;
                        (self.send)(Step::Restored { old, context: self.talk.tokens() });
                    }
                    Err(why) => (self.send)(Step::Notice(why, true)),
                },
                Order::New(session) => {
                    self.network = Default::default();
                    self.shell.stop_all();
                    tools::forget_reads();
                    self.talk = Talk::new(session, &self.setup.cwd);
                }
            }
        }
    }

    fn infer(&self, kind: &str, body: &str, thoughts: u64, piece: &mut dyn FnMut(Piece)) -> Reply {
        // Keep a managed server in place even between the health check and the first response byte.
        #[cfg(windows)]
        let _lease = match self.setup.model.lease() {
            Ok(lock) => lock,
            Err(why) => return Reply { trouble: Some(Trouble::Refused(why)), ..Reply::default() },
        };
        let (mut reply, metrics) = model::ask(&self.setup.model.address, body, thoughts, &self.control, piece);
        let cancelled = self.control.stopped() || kind == "turn" && self.control.hurried();
        // For a single call keep detailed errors in its tool result. A bad batch must be rejected as a unit.
        if kind == "turn" && reply.calls.len() > 1 && !cancelled && reply.trouble.is_none()
            && matches!(reply.finish.as_str(), "stop" | "tool_calls") {
            reply.trouble = model::validate_batch(&reply.calls, &self.how.tools).err();
        }
        (self.send)(Step::Inference(metrics.event(kind, &reply, cancelled)));
        reply
    }

    /// The conversation goes to the server as it is, so it has little to read. Without an answer everything is as before.
    fn next_steps(&mut self, ask: &str) {
        let wanted = |control: &Control| control.aside.load(Ordering::SeqCst);
        let Some(quick) = self.setup.model.quick.clone().filter(|_| wanted(&self.control)) else { return };
        let body = self.body(&self.talk.wire(self.talk.len(), Some(ask)), 200, &quick, &self.setup.model.effort, &self.how.tools);
        let reply = self.infer("next", &body, 0, &mut |_| {});
        if self.control.aside.swap(false, Ordering::SeqCst) && reply.trouble.is_none() && reply.finish != "length" {
            (self.send)(Step::Next(reply.text));
        }
    }

    /// Waits until the model can be asked. Another window may have loaded another one since the last time.
    fn ready(&mut self) -> Result<(), String> {
        if std::mem::take(&mut self.setup.any) && let Some(model) = server::loaded(&self.setup.model, &self.setup.models) {
            self.setup.model = model.clone();
            (self.send)(Step::Model(model));
        }
        let (begun, loads) = (Instant::now(), std::cell::Cell::new(false));
        let go = || !self.control.stopped() && self.control.wishes.load(Ordering::SeqCst) == self.wishes;
        let end = server::ready(&self.setup.model, &self.setup.models, &go, &|load| {
            loads.set(true);
            (self.send)(Step::Loading(load));
        });
        if loads.get() {
            (self.send)(Step::Loaded(end.as_ref().map(|_| begun.elapsed().as_secs_f64()).map_err(|_| String::new())));
        }
        if !go() {
            return Ok(());
        }
        let limit = effective_context(self.setup.limit, end?);
        if limit != self.setup.model.limit {
            self.setup.model.limit = limit;
            (self.send)(Step::Model(self.setup.model.clone()));
        }
        Ok(())
    }

    /// The pictures that a message names with @. The model sees them at once and does not have to read them first.
    fn pictures(&mut self, text: &str) -> Vec<String> {
        let mut found = Vec::new();
        for (at, _) in text.match_indices('@').filter(|(at, _)| text[..*at].chars().next_back().is_none_or(char::is_whitespace)) {
            let rest = &text[at + 1..];
            let path = match rest.strip_prefix('"') {
                Some(rest) => rest.split('"').next(),
                None => rest.split(char::is_whitespace).next(),
            };
            let path = path.unwrap_or_default();
            let kind = path.rsplit('.').next().unwrap_or_default().to_lowercase();
            // Only then it is known what /tmp is.
            if found.len() < 8 && ["png", "jpg", "jpeg", "gif", "webp", "bmp"].contains(&&kind[..]) && self.shell.ready().is_ok() {
                found.extend(tools::run("read", &json!({ "path": path }), &self.setup.cwd, &self.setup.access, &self.control).ok().and_then(|done| done.image));
            }
        }
        found
    }

    fn hear(&mut self, text: String, asked: Option<String>) {
        let pictures = self.pictures(&text);
        let mut content = json!(text);
        if !pictures.is_empty() {
            content = [json!({ "type": "text", "text": text })].into_iter().chain(pictures.into_iter().map(|url| json!({ "type": "image_url", "image_url": { "url": url } }))).collect();
        }
        self.talk.push(json!({ "role": "user", "content": content }), asked, None);
    }

    /// By hand, because the order of the fields of a tool is part of what the model reads.
    fn body(&self, messages: &str, most: u64, more: &str, effort: &str, tools: &str) -> String {
        let tools = if tools == "[]" { String::new() } else { format!("\"tools\":{tools},") };
        format!(
            "{{\"model\":{},\"messages\":[{messages}],\"stream\":true,\"stream_options\":{{\"include_usage\":true}},\"max_tokens\":{most},{tools}\"reasoning_effort\":{}{}{more}}}",
            json!(self.setup.model.id),
            json!(effort),
            self.setup.model.more
        )
    }

    /// Puts the notes of the model in the place of everything but the end.
    /// `keep` are the tokens of the end that stay as they are, if it is not as usual.
    fn fold(&mut self, keep: Option<u64>) -> bool {
        let Some(how) = self.how.fold.clone() else { return false };
        let limit = self.setup.model.limit;
        let tools = &self.how.tools;
        // A small model has less room for everything.
        let (keep, most) = (keep.unwrap_or(how.keep).min(limit / 8), how.notes.min(limit / 8));
        let (before, cut) = (self.talk.prompt_tokens(tools), self.talk.cut(keep));
        if cut == 0 {
            (self.send)(Step::Notice(tr!("There is nothing to fold yet"), false));
            return false;
        }
        (self.send)(Step::Fold);
        let mut notes = String::new();
        // If the whole does not fit any more, what is about to go still may.
        let full = self.talk.len();
        for end in std::iter::once(full).chain((cut < full).then_some(cut)) {
            // Keep the cached prefix whenever it leaves enough room. On
            // very short windows, spend the tool schema budget on notes.
            let cached = self.talk.summary_wire(end, &how.ask, Some(tools), limit, most)
                .map(|(wire, n)| (wire, n, tools.as_str()));
            let brief = cached.as_ref().is_none_or(|(_, n, _)| *n < most.min(256));
            let fresh = if brief {
                self.talk.summary_wire(end, &how.ask, None, limit, most).map(|(wire, n)| (wire, n, "[]"))
            } else { None };
            let Some((messages, budget, schema)) = fresh.or(cached) else { continue };
            let model = &self.setup.model;
            let effort = if model.efforts.is_empty() || model.efforts.iter().any(|s| s == "low") { "low" } else { &model.effort };
            let body = self.body(&messages, budget, "", effort, schema);
            let (send, mut shown, mut thoughts, mut text) = (&self.send, Instant::now(), 0, String::new());
            let mut piece = |piece: Piece| {
                match piece {
                    Piece::Text(more) => text += more,
                    Piece::Tokens(_) => return,
                    _ => thoughts += 1,
                }
                if shown.elapsed() > Duration::from_millis(100) {
                    shown = Instant::now();
                    send(Step::Output(if text.is_empty() { tr!("recalls what matters: {} tok", thoughts) } else { text.clone() }));
                }
            };
            // A brief disconnect is recoverable even on servers without a
            // /models health endpoint. Never mix fragments from two replies.
            let cutoff = (budget / 4).max(1);
            let mut reply = self.infer("fold", &body, cutoff, &mut piece);
            if let Some(Trouble::Link(why)) = &reply.trouble && !self.control.stopped() && !self.control.hurried() {
                send(Step::Notice(tr!("{}, I ask again", why), false));
                std::thread::sleep(Duration::from_millis(250));
                if !self.control.stopped() && !self.control.hurried() {
                    reply = self.infer("fold", &body, cutoff, &mut |_| {});
                }
            }
            if self.control.stopped() { return false; }
            if reply.trouble.is_none() && reply.finish == "stop" && reply.calls.is_empty() && !reply.text.trim().is_empty() {
                notes = reply.text.trim().into();
            }
            break;
        }
        let ceiling = limit.saturating_sub((limit / 16).min(1024) + 64);
        if !notes.is_empty() {
            let (asked, changed) = self.talk.facts(cut);
            let text = self.ask(|answer| Step::Folding { asked, changed, notes: notes.clone(), answer });
            if let Some(text) = text && !self.control.stopped() && self.talk.fits_fold(&text, cut, tools, ceiling) {
                self.talk.fold(&text, cut);
                (self.send)(Step::Folded { before, after: self.talk.prompt_tokens(tools), notes });
                return true;
            }
        }
        if !self.control.stopped() {
            let target = limit.saturating_sub(self.talk.reserve(tools, limit, how.reserve)).min(ceiling);
            self.talk.shorten_results(tools, target);
            (self.send)(Step::Folded { before, after: self.talk.prompt_tokens(tools), notes: String::new() });
        }
        false
    }

    /// Asks whoever listens and waits. Nobody there means: go on.
    fn ask(&self, step: impl FnOnce(Sender<Option<String>>) -> Step) -> Option<String> {
        let (answer, wait) = channel();
        (self.send)(step(answer));
        wait.recv().ok().flatten()
    }

    /// Hears what the user has said meanwhile. `thoughts` are those that it has cut off.
    fn steered(&mut self, thoughts: &str) -> bool {
        let control = self.control.clone();
        let mut waiting = control.waiting.lock().unwrap();
        let words: Vec<Word> = waiting.extract_if(.., |word| !(self.hired && word.main)).collect();
        if waiting.is_empty() {
            control.hurry.store(false, Ordering::SeqCst);
        }
        drop(waiting);
        let end = tail(thoughts);
        for (i, Word { text, .. }) in words.iter().enumerate() {
            (self.send)(Step::Steered(text.clone()));
            let more = if i > 0 || end.is_empty() { String::new() } else { format!("\n\n[This has interrupted your thinking, which ended with: {end}]") };
            self.hear(format!("{text}{more}"), Some(text.clone()));
        }
        !words.is_empty()
    }

    /// Esc, or the user has something for the agent itself that cannot wait for its subagent.
    fn over(&self) -> bool {
        self.control.stopped() || self.hired && self.control.hurried() && self.control.waiting.lock().unwrap().iter().any(|word| word.main)
    }

    // A model message, a tool result or typed feedback cannot grant approval.
    // Only the operator's selection in the non-editable menu can do that.
    fn review_intent(&mut self) -> bool {
        let approve = tr!("Approve and build");
        let revise = tr!("Revise before building");
        let selected = self.ask(|answer| Step::Ask {
            text: tr!("Intent · proceed with this proposal?"),
            options: vec![approve.clone(), revise.clone()], free: false, answer,
        });
        if self.over() { return false; }
        if selected.as_ref() == Some(&approve) && self.control.spec.lock().unwrap().approve_intent() {
            (self.send)(Step::Steered(approve.clone()));
            self.hear("The user approved the latest Intent proposal. Implement and verify it now, keeping all original requirements and corrections. Skip further workflow menus.".into(), Some(approve));
            return true;
        }
        if selected.as_ref() == Some(&revise)
            && let Some(changes) = self.ask(|answer| Step::Ask {
                text: tr!("What should change in the proposal?"), options: vec![], free: true, answer,
            })
            && !changes.trim().is_empty() && !self.over()
        {
            (self.send)(Step::Steered(changes.clone()));
            self.hear(format!("User feedback on Intent:\n{changes}\n\nStill in read-only Intent review. Return the complete revised proposal with an example and end the turn. Wait for approval."), Some(changes));
            return true;
        }
        false
    }

    fn task(&mut self) -> Result<bool, String> {
        use driver::{Action::*, Driver, Outcome};
        let mut trail = Trail::default();
        let mut compact = crate::compact::Compact::configured();
        let mut adaptive = AdaptiveEffort::active(&self.setup, self.hired).then(|| {
            let single = std::env::var("ZARYA_SINGLE_SOURCE").as_deref() == Ok("1")
                && AdaptiveEffort::single_source(&self.setup.cwd);
            AdaptiveEffort { changes: false, level: if single { -1 } else { 0 } }
        });
        let (mut reply, mut trouble) = (Reply::default(), None);
        let (mut reserve, mut place) = (0, 0);
        driver::run(&mut |action, state| {
            let mut yes = false;
            match action {
                Infer => {
                    let Some(turn) = self.request_turn(&mut trail, adaptive.as_ref())? else { return Ok(Outcome::End(true)) };
                    (reply, reserve) = turn;
                    trouble = reply.trouble.take();
                    *state = Driver {
                        tries: state.tries,
                        stopped: self.over(),
                        hurried: self.control.hurried(),
                        link: matches!(trouble, Some(Trouble::Link(_))),
                        unread: matches!(trouble, Some(Trouble::Unread(_))),
                        refused: matches!(trouble, Some(Trouble::Refused(_))),
                        patient: self.setup.patient && self.met,
                        length: reply.finish == "length",
                        looped: reply.finish == model::LOOP,
                        proposal: reply.finish == "stop" && !reply.text.trim().is_empty(),
                        calls: !reply.calls.is_empty(),
                        ..Driver::default()
                    };
                }
                Probe => yes = self.pause(state.tries),
                Reconnect => {
                    let Some(Trouble::Link(why)) = &trouble else { unreachable!() };
                    yes = self.back(why);
                }
                Retry => {
                    if state.tries != 0 {
                        let Some(Trouble::Link(why)) = &trouble else { unreachable!() };
                        (self.send)(Step::Notice(tr!("{}, I ask again", why), false));
                    }
                    (self.send)(Step::Cut);
                }
                Record => {
                    if state.discard {
                        // Half a call is no call, and it takes no room in the memory.
                        let kept = if reply.text.trim().is_empty() { 0 } else { (reply.think.len() + reply.text.len()) as u64 / 4 };
                        reply.context = reply.context.saturating_sub(reply.written.saturating_sub(kept));
                        reply.calls.clear();
                    }
                    place = self.talk.len();
                    self.remember(&reply);
                    self.talk.counted(reply.context);
                }
                Interrupt => {
                    (self.send)(Step::Cut);
                    if !self.steered(if reply.text.trim().is_empty() { &reply.think } else { "" }) {
                        self.hear("Go on.".into(), None);
                    }
                }
                Rewrite => {
                    let Some(Trouble::Unread(why)) = &trouble else { unreachable!() };
                    (self.send)(Step::Notice(tr!("The server could not read a call of the agent, the agent writes it again"), false));
                    (self.send)(Step::Cut);
                    self.unread(why, &reply);
                }
                Fail => {
                    let Some(Trouble::Unread(why) | Trouble::Link(why) | Trouble::Refused(why)) = trouble.take() else { unreachable!() };
                    return Err(why);
                }
                Publish => {
                    (self.met, self.losses) = (true, 0);
                    (self.send)(Step::Reply { text: reply.text.clone(), finish: reply.finish.clone(), context: reply.context, written: reply.written });
                }
                Tools => {
                    // Independently reject an out-of-sequence or damaged host response.
                    if state.discard || trouble.is_some() || reply.calls.is_empty() {
                        return Err("Cannot run tools from an incomplete turn".into());
                    }
                    if self.run_calls(std::mem::take(&mut reply), reserve, place, &mut trail, &mut adaptive, compact.as_mut())? {
                        return Ok(Outcome::End(true));
                    }
                }
                Answer => {
                    self.answer = reply.text.clone();
                    yes = self.steered("");
                    state.intent = !yes && !self.hired && self.control.spec.lock().unwrap().intent();
                }
                Incomplete => return Err(tr!("Intent ended without a complete proposal. No changes approved.")),
                Review => {
                    yes = self.review_intent();
                    if yes { trail = Trail::default(); }
                }
                Decline => {
                    self.control.stop();
                    return Ok(Outcome::End(true));
                }
                Finish => {
                    yes = self.finish_reply(std::mem::take(&mut reply));
                    state.stopped = self.control.stopped();
                }
                Truncated => return Err(tr!("The final answer was cut off by the token limit (max_tokens).")),
                Done => return Ok(Outcome::End(false)),
                Stop => return Ok(Outcome::End(true)),
            }
            Ok(Outcome::Resume(yes))
        })
    }

    fn request_turn(&mut self, trail: &mut Trail, adaptive: Option<&AdaptiveEffort>) -> Result<Option<(Reply, u64)>, String> {
        self.ready()?;
        if self.control.stopped() {
            return Ok(None);
        }
        let limit = self.setup.model.limit;
        let reserve = self.how.fold.as_ref().map_or(0, |fold| self.talk.reserve(&self.how.tools, limit, fold.reserve));
        let prompt = self.talk.prompt_tokens(&self.how.tools);
        if reserve > 0 && prompt > limit.saturating_sub(reserve) && self.talk.len() > 1 {
            if self.fold(None) { trail.folded(); }
            if self.control.stopped() {
                return Ok(None);
            }
        }
        // Thoughts that run into the end of the context would be lost, and the notes need room after them.
        let mut thoughts = self.how.thoughts;
        if let Some(fold) = self.how.fold.as_ref().filter(|_| reserve > 0 && thoughts > 0) {
            thoughts = thoughts.min(limit.saturating_sub(self.talk.tokens() + fold.notes + 1000)).max(8000);
        }
        let (answer, thoughts) = turn_budget(limit, self.talk.prompt_tokens(&self.how.tools), thoughts);
        if answer <= 1 {
            return Err(tr!("The conversation cannot fit in this context. History was retained. Use a larger context or start a shorter task."));
        }
        (self.send)(Step::Turn);
        let effort = adaptive.map_or(self.setup.model.effort.as_str(), AdaptiveEffort::effort);
        let body = self.body(&self.talk.wire(self.talk.len(), None), answer, "", effort, &self.how.tools);
        let send = &self.send;
        let attended = self.setup.attended;
        let mut piece = |piece: Piece| {
            send(match piece {
                Piece::Think(text) => Step::Think(text.into()),
                Piece::Text(text) => Step::Text(text.into()),
                Piece::Tokens(n) if attended => Step::Tokens(n, Instant::now()),
                Piece::Tokens(_) => return,
                Piece::Call(progress) => Step::Draft(progress),
            })
        };
        self.control.open.store(true, Ordering::SeqCst);
        let reply = self.infer("turn", &body, thoughts, &mut piece);
        self.control.open.store(false, Ordering::SeqCst);
        Ok(Some((reply, reserve)))
    }

    fn finish_reply(&mut self, reply: Reply) -> bool {
        let running = self.shell.running();
        self.account_jobs();
        let gap = if !self.hired && let Some(safety) = self.setup.protection.as_mut() {
            safety.finish().unwrap_or_else(|reason| {
                (self.send)(Step::Notice(reason, true));
                None
            })
        } else { None };
        match (self.ask(|answer| Step::Finish { reply, running, answer }), gap) {
            (Some(more), Some(reason)) => self.hear(format!("{more}\n{reason}"), None),
            (Some(more), None) => self.hear(more, None),
            (None, Some(reason)) => {
                (self.send)(Step::Notice(reason.clone(), true));
                self.hear(reason, None)
            }
            (None, None) => return false,
        }
        true
    }

    fn run_calls(&mut self, reply: Reply, reserve: u64, place: usize, trail: &mut Trail,
                 adaptive: &mut Option<AdaptiveEffort>, mut compact: Option<&mut crate::compact::Compact>) -> Result<bool, String> {
        let limit = self.setup.model.limit;
        let (mut pictures, mut turn) = (Vec::new(), DefaultHasher::new());
        let mut asked = DefaultHasher::new();
        reply.calls.iter().for_each(|call| (&call.name, &call.args).hash(&mut asked));
        let what = reply.calls.iter().map(|call| format!("{} {}", call.name, call.args)).collect::<Vec<_>>().join(" + ").chars().take(300).collect();
        let batch_checked = reply.calls.len() > 1;
        let inspection = reply.calls.iter().all(|call| matches!(call.name.as_str(), "read" | "grep" | "find" | "ls"));
        let budget = self.talk.result_budget(&self.how.tools, limit, reserve, reply.calls.iter().map(|call| call.id.as_str()));
        let mut changed = false;
        for (index, call) in reply.calls.into_iter().enumerate() {
            let id = call.id.clone();
            let (text, picture, seen) = if self.over() {
                ("Operation aborted".into(), None, None)
            } else if self.control.hurried() {
                ("Not run: the user has said something first. Call it again if it is still needed.".into(), None, None)
            } else {
                let made = self.call(call, compact.as_deref_mut(), batch_checked.then_some(index + 1), budget);
                self.print.hash(&mut turn);
                made
            };
            if let (Some(adaptive), Some(seen)) = (adaptive.as_mut(), &seen) {
                adaptive.observe(seen, &text, &self.setup.cwd);
            }
            changed |= seen.as_ref().is_some_and(|s| !s.bad && (matches!(s.name.as_str(), "write" | "edit" | "job")
                || s.name == "fetch" && s.args["path"].is_string()));
            pictures.extend(picture.map(|url| json!({ "type": "image_url", "image_url": { "url": url } })));
            self.talk.push(json!({ "role": "tool", "content": text, "tool_call_id": id }), None, seen);
        }
        self.deliver_notes();
        if !pictures.is_empty() {
            pictures.insert(0, json!({ "type": "text", "text": "Attached image(s) from tool result:" }));
            self.talk.push(json!({ "role": "user", "content": pictures }), None, None);
        }
        if self.over() {
            return Ok(true);
        }
        if changed || self.control.hurried() || !self.shell.running().is_empty() {
            trail.recent.clear();
            trail.folds = 0;
        }
        if !self.control.hurried() {
            let print = turn.finish();
            if trail.stalled(print, inspection) {
                return Err(tr!("Repeated tool calls returned identical results without progress. Stopped to preserve context. Try a narrower range or a different approach."));
            }
            trail.turns.push(Turn { print, call: asked.finish(), place, what });
        }
        if let Some((start, same)) = trail.circle() {
            self.unwind(trail, start, same);
        }
        if self.steered("") { *trail = Trail::default(); }
        Ok(false)
    }

    /// Waits a little before the next try. False: nobody is there any more, so the model was stopped on purpose or has died.
    fn pause(&self, tries: u32) -> bool {
        for _ in 0..10 * 3u32.pow(tries) {
            if self.control.stopped() || self.control.hurried() {
                break;
            }
            std::thread::sleep(Duration::from_millis(100));
        }
        let host = self.setup.model.address.split('/').next().unwrap_or_default();
        model::call(host, "v1/models", None, PATIENCE).is_some()
    }

    /// Waits for a server that was there before.
    fn back(&mut self, why: &str) -> bool {
        self.losses += 1;
        if self.losses > LOSSES {
            return false;
        }
        (self.send)(Step::Notice(tr!("{}, I wait for the server of the model", why), true));
        let most = std::env::var("ZARYA_ABSENCE").ok().and_then(|n| n.parse().ok()).unwrap_or(ABSENCE);
        let (since, host) = (Instant::now(), self.setup.model.address.split('/').next().unwrap_or_default().to_string());
        let ask = |route| model::call(&host, route, None, PATIENCE).unwrap_or_default();
        while since.elapsed() < Duration::from_secs(most) && !self.control.stopped() {
            std::thread::sleep(Duration::from_millis(500));
            if ask("v1/models")["data"].is_array() && ask("health")["loaded"] != false {
                return true;
            }
        }
        false
    }

    /// Of the turns that came again and again only one of each stays in the memory, the newest if the results differ: the model goes on with what it sees,
    /// and seeing itself do the same it does it once more, whatever it is told. Back in the same circle, what it was told and
    /// has answered then goes too, or that would come round as well.
    fn unwind(&mut self, trail: &mut Trail, start: usize, same: bool) {
        let key = |turn: &Turn| if same { turn.print } else { turn.call };
        let (mut had, mut steps, mut stay) = (HashSet::new(), Vec::new(), Vec::new());
        let round = trail.turns[start..].to_vec();
        for turn in &round {
            if had.insert(key(turn)) {
                steps.push(turn.what.clone());
            }
        }
        let back = had.is_subset(&trail.closed);
        trail.again = if back { trail.again + 1 } else { 1 };
        let (times, again) = (round.len().div_ceil(had.len()), trail.again);
        let Some(text) = self.ask(|answer| Step::Circle { steps, times, again, same, answer }) else { return trail.turns.clear() };
        let word = trail.word.filter(|_| back);
        let from = word.unwrap_or(round[0].place);
        let (mut one, mut keep) = (had.clone(), HashSet::new());
        let mut choose = |turn: &Turn| if one.remove(&key(turn)) { keep.insert(turn.place); };
        if same { round.iter().for_each(&mut choose) } else { round.iter().rev().for_each(&mut choose) }
        for (i, turn) in trail.turns.iter().enumerate().filter(|(_, turn)| turn.place >= from) {
            // One copy of each stands above the last word already.
            if !had.contains(&key(turn)) || word.is_none() && keep.contains(&turn.place) {
                stay.extend(turn.place..trail.turns.get(i + 1).map_or(self.talk.len(), |next| next.place));
            }
        }
        let left = self.talk.thin(from, &stay);
        trail.turns.retain_mut(|turn| {
            let at = if turn.place < from { Some(turn.place) } else { left.iter().position(|old| *old == turn.place).map(|at| from + at) };
            turn.place = at.unwrap_or_default();
            at.is_some()
        });
        trail.closed.extend(had);
        if again >= STUCK && self.fold(Some(0)) { trail.folded(); }
        trail.word = Some(self.talk.len());
        self.hear(text, None);
    }

    /// The model does not see what the server has thrown away, so it has to be told.
    fn unread(&mut self, why: &str, reply: &Reply) {
        let tools: Vec<Value> = serde_json::from_str(&self.how.tools).unwrap_or_default();
        let names: Vec<&str> = tools.iter().filter_map(|tool| tool["function"]["name"].as_str()).collect();
        let mut text = format!("Your last answer ended in a tool call that could not be read ({why}), so it was not run. ");
        if names.is_empty() {
            text += "There are no tools here: give the answer as plain text.";
        } else {
            text += &format!("The tools are: {}. Make the call again with one of these names and its parameters, or give the final answer as plain text.", names.join(", "));
        }
        let end = tail(&reply.think);
        if !end.is_empty() {
            text += &format!("\n\n[Your thinking before that ended with: {end}]");
        }
        self.hear(text, None);
    }

    fn remember(&mut self, reply: &Reply) {
        let has_text = !reply.text.trim().is_empty();
        if !has_text && reply.calls.is_empty() {
            return;
        }
        let mut message = json!({ "role": "assistant", "content": if has_text { json!(reply.text) } else { Value::Null } });
        if !reply.think.trim().is_empty() {
            message["reasoning_content"] = json!(reply.think);
        }
        if !reply.calls.is_empty() {
            let calls = reply.calls.iter().map(|call| {
                // The server takes the arguments apart again and refuses the whole conversation if it cannot.
                let args = if serde_json::from_str::<Value>(&call.args).is_ok_and(|v| v.is_object()) { &call.args } else { "{}" };
                json!({ "id": call.id, "type": "function", "function": { "name": call.name, "arguments": args } })
            });
            message["tool_calls"] = calls.collect();
        }
        self.talk.push(message, None, None);
    }

    /// Does it and returns what the model gets to read.
    fn call(&mut self, call: Call, compact: Option<&mut crate::compact::Compact>, batch_result: Option<usize>, budget: usize) -> (String, Option<String>, Option<Seen>) {
        let name = call.name.clone();
        let args = if call.args.trim().is_empty() { Ok(json!({})) } else { serde_json::from_str::<Value>(&call.args) };
        let mut shown = args.as_ref().ok().cloned().unwrap_or(Value::Null);
        if name == "bash" && shown.get("argv").is_some() && crate::direct::validate(&shown).is_ok() {
            crate::direct::describe(&mut shown);
        }
        let mut print = DefaultHasher::new();
        (&name, &shown).hash(&mut print);
        let mut seen = Seen { name: name.clone(), args: shown.clone(), view: None, bad: false, seconds: 0.0 };
        let invalid = if batch_result.is_none() && let Err(Trouble::Unread(why)) =
            model::validate_batch(std::slice::from_ref(&call), &self.how.tools) { Some(why) } else { None };
        let refused = self.ask(|answer| Step::Call { call, args: shown, answer }).or(invalid);
        let began = Instant::now();
        let result = match (args, refused) {
            (Err(why), _) => Err(format!("The arguments of {name} are not valid JSON, so it was not run: {why}")),
            (_, Some(why)) => Err(why),
            (Ok(_), None) => self.act(&name, &seen.args, batch_result),
        };
        let seconds = began.elapsed().as_secs_f64();
        let mut done = result.unwrap_or_else(Done::bad);
        let picture = done.image.take();
        // The file with the whole of a long output has another name every time.
        let output = if matches!(name.as_str(), "bash" | "job") {
            done.text.split("Full output: ").next().unwrap_or_default()
        } else { &done.text };
        (done.bad, output).hash(&mut print);
        self.print = print.finish();
        (seen.view, seen.bad, seen.seconds) = (done.view.clone(), done.bad, seconds);
        if !self.handed.is_empty() {
            seen.args["changed"] = json!(std::mem::take(&mut self.handed));
        }
        let mut text = if done.text.trim().is_empty() { "(no tool output)".to_string() } else { done.text.clone() };
        if !self.setup.attended && name == "bash" && picture.is_none()
            && std::env::var("ZARYA_STABLE_OUTPUT").as_deref() == Ok("1") {
            text = crate::stable::stable_shell(&text);
        }
        if let Some(compact) = compact && picture.is_none() && compact.accepts(&name, done.bad, &text) {
            text = compact.present(&name, &seen.args, text);
        }
        if picture.is_none() {
            let read = name == "read" && !done.bad;
            let start = read.then(|| tools::number(&seen.args, "offset").unwrap_or(1.0).max(1.0) as usize);
            if let Some(short) = crate::compact::bounded(&text, budget, start) {
                text = short;
            }
            if text != done.text {
                if read && !done.text.trim().is_empty() && let Some(path) = seen.args["path"].as_str() {
                    tools::partial_read(&tools::place(&self.setup.cwd, &self.setup.access.temp(), path));
                }
                // Keep the original in the UI, journal and hooks.
                seen.view.get_or_insert_with(|| done.text.clone());
            }
        }
        if name == "read" && !done.bad && picture.is_none() && text == done.text
            && let Some(path) = seen.args["path"].as_str()
        {
            let mut draft = self.control.spec.lock().unwrap();
            if draft.active() {
                draft.review(&self.setup.cwd, &tools::place(&self.setup.cwd, &self.setup.access.temp(), path), &text);
            }
        }
        if let Some(note) = self.ask(|answer| Step::Result { done, seconds, answer }) {
            self.service_notes.push(note);
        }
        (text, picture, Some(seen))
    }

    /// The extensions decide what a tool does. The work itself is done here, so that the screen never waits for it.
    fn act(&mut self, name: &str, args: &Value, batch_result: Option<usize>) -> Result<Done, String> {
        self.control.spec.lock().unwrap().inspect_only(name)?;
        let mut next = self.next(|answer| Step::Act { name: name.into(), args: args.clone(), answer })?;
        loop {
            let (tool, own) = match next {
                Next::Do { tool, args } => (tool, args),
                Next::Done(done) => return Ok(done),
            };
            // A tool that never ends has to notice Esc too.
            if self.control.stopped() {
                return Err("Operation aborted".into());
            }
            if self.control.hurried() {
                return Err("Interrupted: the user has something to say.".into());
            }
            let given = own.as_ref().unwrap_or(args);
            let permit = self.control.spec.lock().unwrap().permit(&tool, given, &self.setup.cwd, &self.setup.access.temp());
            let result = permit.and_then(|()| if tool == "agent" { self.hire(given) } else { self.native(&tool, given, batch_result) });
            if result.as_ref().is_ok_and(|d| !d.bad) {
                self.control.spec.lock().unwrap().completed(&tool, given, &self.setup.cwd, &self.setup.access.temp());
            }
            if own.is_none() {
                return result;
            }
            let done = result.unwrap_or_else(Done::bad);
            next = self.next(|answer| Step::Did { done, answer })?;
        }
    }

    /// The same work with another role and an empty memory. Afterwards everything is as it was, and only the report is left.
    fn hire(&mut self, args: &Value) -> Result<Done, String> {
        if self.hired {
            return Err("A subagent cannot start another one.".into());
        }
        let text = |name: &str| args[name].as_str().unwrap_or_default().to_string();
        let tools: Option<Vec<String>> = args["tools"].as_array().map(|all| all.iter().filter_map(|tool| tool.as_str()).map(String::from).collect());
        let (answer, wait) = channel();
        let role = text("role");
        let read_only = matches!(role.as_str(), "judge" | "reviewer" | "scout" | "planner");
        let tools = if read_only {
            Some(["read", "grep", "find", "ls"].into_iter()
                .filter(|name| tools.as_ref().is_none_or(|list| list.iter().any(|s| s == name)))
                .map(String::from).collect())
        } else { tools };
        (self.send)(Step::Hire { role, system: text("system"), tools, answer });
        let how = wait.recv().map_err(|_| "Operation aborted")?;
        let mut talk = Talk::new(None, &self.setup.cwd);
        talk.system(&how.system);
        let (talk, how) = (std::mem::replace(&mut self.talk, talk), std::mem::replace(&mut self.how, how));
        let send = self.send.clone();
        let outer = send.clone();
        self.send = Arc::new(move |step| outer(Step::Inner(Box::new(step))));
        let before = self.setup.protection.as_deref().and_then(Protection::last_tree).cloned();
        let _reads = tools::isolated_reads();
        let parent_notes = std::mem::take(&mut self.service_notes);
        self.read_only = read_only;
        self.hired = true;
        self.answer.clear();
        self.hear(text("task"), None);
        let end = self.task();
        self.read_only = false;
        self.service_notes = parent_notes;
        (self.hired, self.send, self.how) = (false, send, how);
        let talk = std::mem::replace(&mut self.talk, talk);
        (self.send)(Step::Fired);

        let (heard, mut changed) = talk.facts(talk.len());
        if let (Some(safety), Some(before)) = (&self.setup.protection, before) {
            changed.extend(safety.changes_since(&before));
            changed.sort();
            changed.dedup();
        }
        let files = if changed.is_empty() { String::new() } else { format!(" Observed file changes: {}.", json!(changed)) };
        self.handed = changed;
        match end {
            Err(why) => return Err(format!("The subagent did not finish: {why}.{files}")),
            Ok(true) if self.control.stopped() => return Err(format!("Operation aborted: the user has stopped the subagent.{files}")),
            Ok(true) => return Err(format!("The user has interrupted the subagent because they have something to say to you.{files}")),
            Ok(false) => {}
        }
        let mut done = Done::text(std::mem::take(&mut self.answer));
        if !files.is_empty() {
            done.text += &format!("\n\n[Recorded file changes: {}]", json!(self.handed));
        }
        if !heard.is_empty() {
            done.view = Some(done.text.clone());
            done.text += &format!("\n\n[While it worked the user told it: {}]", heard.join(" / "));
        }
        Ok(done)
    }

    fn next(&self, step: impl FnOnce(Sender<Next>) -> Step) -> Result<Next, String> {
        let (answer, wait) = channel();
        (self.send)(step(answer));
        wait.recv().map_err(|_| "Operation aborted".into())
    }

    fn finished_jobs(&mut self) -> Vec<crate::checks::Completion> {
        let events = self.shell.completions();
        if self.setup.attended && events.iter().any(crate::checks::Completion::passed) {
            (self.send)(Step::TestPassed);
        }
        events
    }

    fn account_jobs(&mut self) -> Vec<String> {
        let events = self.finished_jobs();
        if let Some(safety) = self.setup.protection.as_mut() {
            let notes = safety.drain(events, (&self.setup.model.address, &self.setup.model.id));
            for note in &notes {
                (self.send)(Step::Notice(note.clone(), true));
            }
            return notes;
        }
        Vec::new()
    }

    // A tool cannot produce a user-role message. Keep call/result batches intact
    // and deliver host diagnostics only when the last tool in the batch returns.
    fn deliver_notes(&mut self) {
        if !self.service_notes.is_empty() {
            let notes = std::mem::take(&mut self.service_notes);
            self.talk.push(json!({"role": "user", "content": format!("[Zarya host feedback]\n{}", notes.join("\n"))}), None, None);
        }
    }

    fn native(&mut self, name: &str, args: &Value, batch_result: Option<usize>) -> Result<Done, String> {
        // Lua can also call the native tool directly. Recheck the actual
        // vector and derive its label here before approval or journaling.
        let mut invocation;
        let args = if name == "bash" {
            crate::direct::validate(args)?;
            if args.get("argv").is_some() {
                invocation = args.clone();
                crate::direct::describe(&mut invocation);
                &invocation
            } else { args }
        } else { args };
        let mut notes = self.account_jobs();
        let prior = notes.len();
        // Operator shell commands and unrelated jobs must not leave advice
        // for this call. Only the actual native launch can produce a hint.
        let _ = self.shell.take_diagnostic();
        let result = self.protected_call(name, args, &mut notes);
        for (index, note) in notes.into_iter().enumerate() {
            if index >= prior {
                (self.send)(Step::Notice(note.clone(), true));
            }
            self.service_notes.push(note);
        }
        if matches!(name, "bash" | "job") && let Some((kind, hint)) = self.shell.take_diagnostic() {
            // Keep host guidance out of raw tool output, exit codes and evidence.
            self.service_notes.push(match batch_result {
                Some(n) => format!("Result #{n} · {name} · {hint}"),
                None => format!("{name} · {hint}"),
            });
            let caption = if kind == "network" {
                tr!("Sandbox · external network restricted. Check the address and DNS too.")
            } else {
                tr!("Sandbox · access error. Policy, file permissions or a lock may be involved.")
            };
            let mut done = result.unwrap_or_else(Done::bad);
            let view = done.view.get_or_insert_with(|| done.text.clone());
            view.push_str(&format!("\n{caption}"));
            return Ok(done);
        }
        result
    }

    fn protected_call(&mut self, name: &str, args: &Value, notes: &mut Vec<String>) -> Result<Done, String> {
        if self.read_only && !matches!(name, "read" | "grep" | "find" | "ls") {
            return Err("This role only has read, grep, find and ls.".into());
        }
        if self.hired && name == "allow" {
            return Err("Only the lead agent can request changes to shared folder access.".into());
        }
        if name == "workflow" {
            if !self.setup.attended || self.hired {
                return Err("Only the interactive lead agent may request a workflow.".into());
            }
            if args["intent"] == true {
                self.control.spec.lock().unwrap().start_intent();
                return Ok(Done::text("intent"));
            }
            let options = crate::spec::choices();
            let choice = self.ask(|answer| Step::Ask {
                text: tr!("How should we start?"), options: options.clone(), free: false, answer,
            });
            let Some(i) = options.iter().position(|s| Some(s) == choice.as_ref()).filter(|_| !self.control.stopped()) else {
                self.control.stop();
                return Err("No workflow selected. Stop here.".into());
            };
            let mode = crate::spec::MODES[i];
            if mode == "intent" {
                self.control.spec.lock().unwrap().start_intent();
            } else if i > 0 {
                self.control.spec.lock().unwrap().selected(i == 2);
            }
            return Ok(Done::text(mode));
        }
        // Only the operator may allow an ambiguous command, once and before
        // capturing its recovery point. A refusal cannot override a denial.
        if name == "bash" && self.setup.attended && self.setup.protection.is_some()
            && crate::risk::classify_at(name, args, Some(&self.setup.cwd)) == crate::risk::Risk::Ambiguous
        {
            let command = args["command"].as_str().unwrap_or_default();
            let allow = tr!("Run once");
            // Escape control characters. Never request approval of a truncated command.
            let shown = command.escape_debug().to_string();
            if shown.chars().count() > 240 {
                return Err("Not run: this command is too long for approval. Submit a shorter, inspectable command.".into());
            }
            let accepted = !self.hired && self.ask(|answer| Step::Ask {
                text: tr!("This command may change or remove files. Run once? {}", shown),
                options: vec![tr!("Decline"), allow.clone()], free: false, answer,
            }).as_deref() == Some(&allow);
            if !accepted { return Err("Not run: a protected command needs explicit operator approval. Do not retry or route around this refusal.".into()); }
        }
        if name == "fetch" {
            if self.hired || !self.setup.attended || crate::state::private() {
                return Err("Downloads require the interactive lead agent in a non-private session.".into());
            }
            crate::network::validate(args)?;
            if let Some(file) = args["path"].as_str() {
                crate::network::destination(&self.setup.cwd, &self.setup.access, file)?;
            }
        }
        let ticket = if (matches!(name, "bash" | "write" | "edit") || name == "fetch" && args["path"].is_string())
            && let Some(safety) = self.setup.protection.as_mut()
        {
            Some(safety.begin(name, args).inspect_err(|_| {
                notes.push("Zarya project protection stopped the operation before launch. No program result was observed. Respect the guard and report the blocked step separately.".into());
            })?)
        } else {
            None
        };
        let last = self.shell.started();
        let result = self.execute(name, args, ticket.as_ref());
        let finished = self.finished_jobs();
        if let Some(safety) = self.setup.protection.as_mut() {
            let endpoint = (&self.setup.model.address[..], &self.setup.model.id[..]);
            if let Some(ticket) = ticket {
                if name == "bash" && self.shell.started() != last {
                    safety.attach(self.shell.started(), ticket);
                } else if let Some(note) = safety.after(ticket, result.as_ref().is_ok_and(|d| !d.bad), None, endpoint) {
                    notes.push(note);
                }
            }
            notes.extend(safety.drain(finished, endpoint));
        }
        result
    }

    fn execute(&mut self, name: &str, args: &Value, ticket: Option<&Ticket>) -> Result<Done, String> {
        // The folder of a chat is made when there is something to do in it.
        let _ = std::fs::create_dir_all(&self.setup.cwd);
        self.shell.ready()?;
        let send = &self.send;
        let tell = |text: String| send(Step::Output(text));
        if let Some(snaps) = self.setup.snaps.as_ref().filter(|_| matches!(name, "write" | "edit" | "bash") || name == "fetch" && args["path"].is_string())
            && !snaps.wait(Duration::from_millis(300))
        {
            tell(tr!("waiting for the snapshot of the project, so that /undo can bring everything back…"));
            if !snaps.wait(PATIENCE) {
                snaps.waive();
                send(Step::Notice(
                    tr!("The folder is big and its snapshot is not ready. /undo may not bring back all of this task"),
                    true,
                ));
            }
            tell(String::new());
        }
        if let (Some(safety), Some(t)) = (&self.setup.protection, ticket) {
            safety.check(t, None)?;
        }
        if matches!(name, "write" | "edit") {
            let check = |path: &std::path::Path| {
                self.control.spec.lock().unwrap().target(&self.setup.cwd, path)?;
                if let (Some(safety), Some(t)) = (&self.setup.protection, ticket) {
                    safety.check(t, Some(path))?;
                }
                Ok(())
            };
            return tools::run_checked(name, args, &self.setup.cwd, &self.setup.access, &self.control, Some(&check));
        }
        match name {
            "fetch" => {
                let control = &self.control;
                let bytes = self.network.download(&self.setup.cwd, args, |text, options| {
                    if control.stopped() || control.hurried() { return None; }
                    let (answer, wait) = channel();
                    send(Step::Ask { text, options: options.clone(), free: false, answer });
                    let picked = wait.recv().ok().flatten()?;
                    options.iter().position(|s| *s == picked).filter(|_| !control.stopped() && !control.hurried())
                }, |url, limit| crate::https::get(url, limit, control, &|received, total| {
                    send(Step::Download { host: url.host.clone(), received, total });
                }))?;
                if control.stopped() || control.hurried() { return Err("Download cancelled".into()); }
                let Some(file) = args["path"].as_str() else { return crate::network::preview(&bytes) };
                let path = crate::network::destination(&self.setup.cwd, &self.setup.access, file)?;
                if let (Some(safety), Some(t)) = (&self.setup.protection, ticket) {
                    safety.check(t, Some(&path))?;
                }
                tools::save_download(&path, file, &bytes, || control.stopped() || control.hurried())
            }
            "facts" => {
                let (asked, changed) = self.talk.facts(self.talk.len());
                Ok(Done { view: Some(changed.join("\n")), ..Done::text(asked.join("\0")) })
            }
            "ask" => {
                let options = args["options"].as_array().into_iter().flatten().filter_map(|o| o.as_str()).map(String::from).collect();
                let question = tools::text(args, name, "text")?.to_string();
                let answer = self.ask(|answer| Step::Ask { text: question, options, free: tools::flag(args, "free"), answer })
                    .filter(|text| !text.trim().is_empty() && !self.control.stopped());
                if answer.is_none() && self.control.spec.lock().unwrap().interview() {
                    self.control.stop();
                }
                answer.map(Done::text).ok_or("no answer".into())
            }
            "reach" | "allow" => {
                let access = &self.setup.access;
                let path = wall::real(&tools::place(&self.setup.cwd, &access.temp(), tools::text(args, name, "path")?));
                let folder = if path.is_file() { path.parent().map(PathBuf::from).unwrap_or(path) } else { path };
                let state = match () {
                    _ if access.may_change(&folder) => "open",
                    _ if wall::never(&folder) || !access.may_read(&folder) => "never",
                    _ if name == "reach" => "closed",
                    _ => {
                        access.allow(&folder);
                        self.shell.ready()?;
                        if let Some(snaps) = &self.setup.snaps {
                            snaps.open(&folder);
                        }
                        send(Step::Opened { folder: folder.clone(), always: tools::flag(args, "always") });
                        "open"
                    }
                };
                Ok(Done { view: Some(folder.display().to_string()), ..Done::text(state) })
            }
            "bash" => self.shell.tool(args, &self.control, &tell),
            "job" => self.shell.job(args["action"].as_str().unwrap_or("wait"), tools::number(args, "id").map(|n| n as u32), tools::number(args, "seconds"), &self.control, &tell),
            _ => tools::run(name, args, &self.setup.cwd, &self.setup.access, &self.control),
        }
    }
}

#[cfg(test)]
mod adaptive_tests {
    use super::*;

    #[test]
    fn context_never_exceeds_server_capacity() {
        assert_eq!(effective_context(None, 262144), 262144);
        assert_eq!(effective_context(Some(524288), 262144), 262144);
        assert_eq!(effective_context(Some(8192), 262144), 8192);
    }

    #[test]
    fn response_and_reasoning_fit_the_remaining_window() {
        assert_eq!(turn_budget(262144, 10000, 48000), (ANSWER, 48000));
        assert_eq!(turn_budget(8192, 4608, 8000), (3072, 2304));
        assert_eq!(turn_budget(16384, 3000, 0), (12360, 0));
        assert_eq!(turn_budget(8192, 10000, 8000), (1, 1));
    }

    #[test]
    fn standalone_layout() {
        let root = std::env::temp_dir().join(format!("zarya-layout-{}", std::process::id()));
        std::fs::create_dir(&root).unwrap();
        assert!(!AdaptiveEffort::single_source(&root));
        std::fs::write(root.join("main.rs"), "").unwrap();
        assert!(AdaptiveEffort::single_source(&root));
        std::fs::write(root.join("main.rs"), [0u8; 8193]).unwrap();
        assert!(!AdaptiveEffort::single_source(&root));
        std::fs::write(root.join("main.rs"), [0u8; 8192]).unwrap();
        assert!(AdaptiveEffort::single_source(&root));
        std::fs::create_dir(root.join(".git")).unwrap();
        assert!(!AdaptiveEffort::single_source(&root));
        std::fs::remove_dir(root.join(".git")).unwrap();
        std::fs::rename(root.join("main.rs"), root.join("notes.md")).unwrap();
        assert!(!AdaptiveEffort::single_source(&root));
        std::fs::remove_file(root.join("notes.md")).unwrap();
        std::fs::remove_dir(root).unwrap();
    }

    #[test]
    fn foreground_validation() {
        for cmd in ["pytest -q", "RUST_BACKTRACE=1 cargo test", "python3 -m unittest", "python -c 'assert 0'",
                    "cmake --build .", "gcc -O2 main.c", "./check", "bash check.sh"] {
            assert!(AdaptiveEffort::validation(cmd), "{cmd}");
        }
        for cmd in ["grep foo tests.py", "which pytest", "echo 'pytest'", "cargo --version", "python -c 'print(1)'",
                    "python -m pip list", "cat tests.py", "git diff", "rg abc || pytest", "pytest &", "python3 -V",
                    "npm list", "pytest | tail", "pytest; false", "bash -c false", "make && grep notfound"] {
            assert!(!AdaptiveEffort::validation(cmd), "{cmd}");
        }
    }

    #[test]
    fn armed_per_edit() {
        let cwd = std::env::current_dir().unwrap();
        let edit = |path: &str, bad| Seen {
            name: "edit".into(), args: json!({"path": path}), view: None, bad, seconds: 0.,
        };
        let failed = Seen {
            name: "bash".into(), args: json!({"command": "python3 -m pytest"}), view: None, bad: true, seconds: 0.,
        };
        let error = "failed\n\nCommand exited with code 1";
        let mut single = AdaptiveEffort { changes: false, level: -1 };
        assert_eq!(single.effort(), "low");
        single.observe(&edit("a.py", false), "", &cwd);
        single.observe(&failed, error, &cwd);
        assert_eq!(single.effort(), "medium");
        let mut state = AdaptiveEffort::default();
        state.observe(&edit("src/a.rs", true), "", &cwd);
        state.observe(&edit("report.md", false), "", &cwd);
        state.observe(&edit("../elsewhere.py", false), "", &cwd);
        state.observe(&edit("/tmp/temp.py", false), "", &cwd);
        state.observe(&failed, error, &cwd);
        assert_eq!(state.effort(), "medium");
        state.observe(&edit("src/a.rs", false), "", &cwd);
        state.observe(&failed, "Permission denied", &cwd);
        state.observe(&failed, "[other still runs in the background.]\n\nCommand exited with code 1", &cwd);
        assert_eq!(state.effort(), "medium");
        state.observe(&failed, error, &cwd);
        state.observe(&failed, error, &cwd);
        assert_eq!(state.effort(), "high");
        state.observe(&edit("src/a.rs", false), "", &cwd);
        state.observe(&failed, "Command timed out after 30 seconds", &cwd);
        assert_eq!(state.effort(), "xhigh");
        assert_eq!(AdaptiveEffort::default().effort(), "medium");
    }
}
