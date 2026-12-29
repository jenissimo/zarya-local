//! The screen. The loop sleeps until something happens and draws once after it.
#[path = "read.rs"]
mod read;
#[path = "activity.rs"]
mod activity;
use read::Desk;

use crate::agent::{How, Agent, Order, Setup, Step};
use crate::chat::{Block, Card, Kind, Mark, State, Theme, spent, wrap};
use crate::edit::Edit;
use crate::ext::{self, Ext};
use crate::flow::Letter;
use crate::server::{self, Load, Model};
use crate::clip;
use crate::hooks;
use crate::menu::{Item, Menu};
use crate::search;
use crate::snaps::{Snaps, Way};
use crate::state;
use crate::talk::{self, Old};
use crate::tr;
use crate::wall::{self, Access};
use crate::screen::{Palette, Screen, Style};
use crate::term::{self, Code, Input, Key};
use std::fs::File;
use std::io::Write;
use std::path::PathBuf;
use std::sync::mpsc::{Receiver, RecvTimeoutError, Sender, channel};
use std::time::{Duration, Instant};

const NOTICE: Duration = Duration::from_secs(4);
/// Between two frames while letters or rows are on their way.
const FRAME: Duration = Duration::from_millis(16);
/// The field never takes more of the screen than this many rows.
const FIELD: usize = 10;

/// Keep keys already in flight from accepting a new question or permission.
const PAUSE: Duration = Duration::from_millis(500);

/// What we can do ourselves. The rest comes from the extensions.
const COMMANDS: [(&str, &str); 22] = [
    ("model", "another model, off unloads it"),
    ("effort", "how long the model thinks"),
    ("thoughts", "fold the thoughts when they end, or leave them open"),
    ("new", "start a new conversation"),
    ("private", "start a fresh chat without local history until exit"),
    ("incognito", "same as /private"),
    ("resume", "open an earlier conversation"),
    ("network", "manage downloads with /network session HOST, /network revoke HOST or /network clear"),
    ("compact", "fold the memory now, you can say what matters in it"),
    ("diff", "what the last task has changed"),
    ("undo", "put the files back as they were before the task"),
    ("redo", "take /undo back"),
    ("gloss", "read a document or a whole folder, the agent answers your notes in the margin"),
    ("start", "choose how to start a task"),
    ("build", "build this task directly without the default Intent review"),
    ("interview", "discuss the important choices before drafting SPEC.md"),
    ("cancel-spec", "leave draft mode without approving or deleting SPEC.md"),
    ("access", "where the agent can change files, open one more folder"),
    ("lang", "the language of the interface"),
    ("help", "commands and keys"),
    ("exit", "leave"),
    ("quit", "leave"),
];
const KEYS: &str = "Enter         send, or tell the agent something while it works
Enter twice   say it right now: the agent lets go of its step
Tab           while a subagent works: who hears you
F8            scenes · Tab / Shift+Tab switch · Enter gallery · Space hide panels
Shift+Enter   new line
Esc           cancel the question or stop the agent
Ctrl+C        copy selection or exit Zarya if nothing is selected
↑ ↓           what you wrote before, or what still waits to be heard
PgUp PgDn     scroll the conversation
Ctrl+PgUp/Dn  previous or next user request
Ctrl+O        open and close all cards and thoughts
Ctrl+T        open and close the last thoughts on the screen
/             commands, @ files: Tab completes
!command      run it yourself, the agent sees the output. With !! it does not
Alt+V         paste a picture or files from the clipboard
Alt+1..3      send a suggestion
Mouse click   on thoughts or on the first row of a card opens and closes them
Mouse drag    select text, Ctrl+Shift+C or Ctrl+Insert copies";

/// Chat row positions from the last painted frame. Keep a scrolled view
/// anchored while more output arrives, and resume following at the bottom.
#[derive(Default)]
struct History {
    prompts: Vec<usize>,
    bottom: usize,
}

impl History {
    fn jump(&self, back: usize, up: bool) -> usize {
        let top = self.bottom.saturating_sub(back);
        let target = if up {
            self.prompts.iter().rev().copied().find(|&p| p < top).unwrap_or(0)
        } else {
            self.prompts.iter().copied().find(|&p| p > top).unwrap_or(self.bottom)
        };
        self.bottom.saturating_sub(target)
    }

    fn layout(&mut self, back: usize, bottom: usize) -> usize {
        let top = if back == 0 { bottom } else { self.bottom.saturating_sub(back).min(bottom) };
        self.bottom = bottom;
        self.prompts.clear();
        top
    }
}

/// What a subagent has done so far, for its card.
#[derive(Default)]
struct Crew {
    log: Vec<String>,
    /// What it writes or a command prints right now.
    now: String,
    turns: u32,
}
impl Crew {
    fn body(&self) -> String {
        let now = self.now.trim();
        self.log.iter().map(|line| &line[..]).chain((!now.is_empty()).then_some(now)).collect::<Vec<_>>().join("\n")
    }
}

struct Question {
    text: String,
    /// The first line is the answer, the others say what it leads to.
    options: Vec<String>,
    /// The one that Enter takes.
    at: Option<usize>,
    free: bool,
    /// A permission may only be granted from a frame that showed every row.
    shown: Option<(usize, usize)>,
    asked: Instant,
    answer: Sender<Option<String>>,
    /// The field and the state as they were, they come back afterwards.
    draft: Edit,
    phase: &'static str,
}

/// How the program was started.
pub struct Start {
    pub chat: bool,
    /// Where the conversations of this project are. Nothing for a private chat.
    pub sessions: Option<PathBuf>,
    pub resume: Option<PathBuf>,
    /// Let the user pick one.
    pub pick: bool,
}

enum Event {
    Workflow(String, &'static str),
    Open(PathBuf),
    /// Nothing frees the card.
    Model(Option<Model>),
    Effort(String),
    Lang(String),
    /// The files of the project.
    Listed(Vec<(String, String)>),
    Input(Input),
    Agent(Step),
    Files,
    /// The reader has news.
    Reader,
    Read(PathBuf),
    /// All documents that the reader can go to.
    Library(Vec<PathBuf>),
}

struct App {
    chat: bool,
    send: Sender<Event>,
    sessions: Option<PathBuf>,
    /// The file of this conversation.
    session: Option<PathBuf>,
    ext: Ext,
    agent: Agent,
    theme: Theme,
    /// Which version of the colors that is.
    looks: u32,
    /// The same for documents and answers.
    look: reader::Look,
    desk: Desk,
    palette: Palette,
    screen: Screen,
    blocks: Vec<Block>,
    edit: Edit,
    /// Rows between the end of the conversation and the bottom of the screen.
    back: usize,
    history: History,
    /// The blocks of the last frame with their first rows, which may lie above the screen.
    seen: Vec<(usize, isize)>,
    /// How many rows of the screen the conversation has.
    view: usize,
    /// A block that is being folded, and the row where it has to stay.
    hold: Option<(usize, isize)>,
    /// All animations are on, and how long a new letter stays fresh in them.
    lively: bool,
    pace: Option<f64>,
    /// Something is on its way, so the next frame comes soon.
    moves: bool,
    letters: Vec<Letter>,
    /// What the engine had counted before its last count, and with it.
    counted: (u64, u64),
    model: Model,
    models: Vec<Model>,
    loading: Option<Load>,
    running: bool,
    /// The subagent at work. It hears what the user says, or with `direct` the agent itself.
    whom: Option<String>,
    direct: bool,
    question: Option<Question>,
    menu: Option<Menu>,
    /// The word whose menu the user has closed.
    shut: Option<String>,
    commands: Vec<Item>,
    files: Vec<(String, String)>,
    listed: Option<Instant>,
    /// What the user may want to say next.
    steps: Vec<String>,
    /// A task runs, and not only a command of the user or the folding.
    task: bool,
    draft_retry: bool,
    crew: Option<Crew>,
    /// What the user runs with `!`, if the model gets to know it.
    told: Option<String>,
    typed: Instant,
    project: PathBuf,
    access: Access,
    /// Folders that stay open in the next conversation.
    stay: Vec<PathBuf>,
    guard: Option<String>,
    snaps: Snaps,
    /// The snapshots know the folder already.
    warm: bool,
    /// Files are being brought back.
    moving: bool,
    /// What the model has to know with the next task.
    aside: Vec<String>,
    phase: &'static str,
    /// What the window is called now.
    title: String,
    asked: Instant,
    took: Duration,
    first: Option<Instant>,
    turn: u32,
    /// Pieces of the answer that is being written, and tokens of the ones before it.
    pieces: u64,
    activity: activity::Activity,
    written: u64,
    rate: f64,
    context: u64,
    notice: Option<(String, bool, Instant)>,
    born: Instant,
    over: bool,
    open_private: bool,
    /// The first key that is not on the screen yet, and the file that gets the time it took. Only for test/budget.py.
    pressed: Option<Instant>,
    trace: Option<File>,
}

pub fn run(mut setup: Setup, ext: Ext, looks: Vec<PathBuf>, trouble: Vec<String>, born: Instant, start: Start) -> i32 {
    if !term::open() {
        eprintln!("{}", tr!("Zarya needs a terminal. Without one: zarya -p \"task\""));
        return 1;
    }
    // A crash must not leave the terminal in our state.
    std::panic::set_hook(Box::new(|info| {
        term::close();
        eprintln!("{}", tr!("Zarya has crashed: {}", info));
    }));
    let (send, receive) = channel();
    let keys = send.clone();
    let listener = term::listen(move |input| keys.send(Event::Input(input)).is_ok());
    for dir in &looks {
        let files = send.clone();
        ext::watch(dir, move || files.send(Event::Files).is_ok());
        let files = send.clone();
        ext::watch(&dir.with_file_name("lang"), move || files.send(Event::Files).is_ok());
    }
    ext.tell("look", looks.last().map(|dir| dir.display().to_string()));
    let steps = send.clone();
    let (project, access) = (setup.cwd.clone(), setup.access.clone());
    // Of a private chat nothing stays.
    let secret = std::env::temp_dir().join(format!("zarya-private-{}", std::process::id()));
    let private = start.sessions.is_none();
    std::thread::spawn(sweep);
    let (model, models) = (setup.model.clone(), setup.models.clone());
    setup.session = start.sessions.as_ref().map(|dir| dir.join(fresh(&ext)));
    let session = start.resume.clone().or(setup.session.clone());
    let shots = send.clone();
    let snaps = Snaps::new(&project, if private { secret.clone() } else { state::home().join("snapshots") }, move |step| {
        let _ = shots.send(Event::Agent(step));
    });
    setup.snaps = Some(snaps.clone());
    let agent = Agent::start(setup, move |step| {
        let _ = steps.send(Event::Agent(step));
    });
    if private {
        let (secret, models, snaps, control) = (secret.clone(), models.clone(), snaps.clone(), agent.control());
        // A closed window ends us without a word, but Windows gives this a few seconds.
        term::on_close(move || {
            control.stop();
            std::thread::scope(|both| {
                both.spawn(|| server::forget(&models));
                snaps.clone().close(Duration::from_secs(2));
                wipe(&secret);
            });
        });
    }
    let (w, h) = term::size();
    ext.tell("cell_aspect", term::cell_aspect());
    let mut app = App {
        chat: start.chat,
        theme: ext.theme(),
        looks: 0,
        look: reader::Look::default(),
        desk: Desk::new(&project, private, &ext, send.clone()),
        palette: Palette::default(),
        screen: Screen::new(w, h),
        blocks: Vec::new(),
        edit: Edit::default(),
        back: 0,
        history: History::default(),
        seen: Vec::new(),
        view: 0,
        hold: None,
        lively: false,
        pace: None,
        moves: false,
        letters: Vec::new(),
        counted: (0, 0),
        agent,
        model,
        models,
        loading: None,
        running: false,
        whom: None,
        direct: false,
        question: None,
        menu: None,
        shut: None,
        commands: Vec::new(),
        files: Vec::new(),
        listed: None,
        steps: Vec::new(),
        task: false,
        draft_retry: false,
        crew: None,
        told: None,
        typed: born,
        project,
        stay: access.open(),
        access,
        guard: None,
        snaps,
        warm: false,
        moving: false,
        aside: Vec::new(),
        phase: "",
        title: String::new(),
        asked: born,
        took: Duration::ZERO,
        first: None,
        turn: 0,
        pieces: 0,
        activity: activity::Activity::default(),
        written: 0,
        rate: 0.0,
        context: 0,
        notice: None,
        born,
        over: false,
        open_private: false,
        pressed: None,
        trace: std::env::var_os("ZARYA_TRACE").filter(|_| !private).and_then(|path| File::create(path).ok()),
        send,
        sessions: start.sessions,
        session,
        ext,
    };
    app.theme.thoughts = state::setting("thoughts") == "open";
    app.dress();
    app.folders();
    // Loads while the user is still typing.
    app.agent.order(Order::Use(None, app.models.clone()));
    for text in trouble {
        app.note(text, true);
    }
    app.ext.tell("branch", state::branch(&app.project));
    app.ext.emit("open", (start.resume.is_none() && !start.pick).into());
    if private {
        app.blocks.push(Block::new(Kind::Note, tr!("Private chat. Local history is off until exit.")));
    }
    match start.resume {
        Some(path) => app.agent.order(Order::Open(path)),
        None if start.pick => app.resume(),
        None => {}
    }
    app.run(receive);
    term::close();
    app.agent.stop();
    app.question = None;
    app.snaps.clone().close(Duration::from_secs(5));
    if app.open_private {
        // Model ownership, the journal, hooks, snapshots and access grants
        // belong to a single process. Keep only the terminal and model choice.
        let model = app.model.id.clone();
        let effort = app.model.effort.clone();
        drop(app);
        if !term::stop_listener(listener) {
            eprintln!("{}", tr!("Could not release the console. Start zarya --chat --private."));
            return 1;
        }
        return match std::env::current_exe().and_then(|exe| {
            std::process::Command::new(exe)
                .args(["--chat", "--private", "--model", &model, "--effort", &effort])
                .env_remove("ZARYA_PROTECT").env_remove("ZARYA_TRACE")
                .status()
        }) {
            Ok(status) => status.code().unwrap_or(1),
            Err(error) => { eprintln!("{error}"); 1 }
        };
    }
    if private {
        wipe(&secret);
        if !server::forget(&app.models) {
            eprintln!("{}", tr!("The private server did not confirm shutdown"));
        }
    }
    0
}

/// Removes what private chats have left that were killed, and outputs that nobody will ask for any more.
fn sweep() {
    const LONG: Duration = Duration::from_secs(3 * 24 * 3600);
    for entry in std::fs::read_dir(std::env::temp_dir().join("zarya")).into_iter().flatten().flatten() {
        if entry.metadata().and_then(|data| data.modified()).is_ok_and(|at| at.elapsed().is_ok_and(|age| age > LONG)) {
            let _ = std::fs::remove_file(entry.path());
        }
    }
    for entry in std::fs::read_dir(std::env::temp_dir()).into_iter().flatten().flatten() {
        let name = entry.file_name();
        if let Some(pid) = name.to_string_lossy().strip_prefix("zarya-private-").and_then(|pid| pid.parse::<u32>().ok()) && !crate::proc::alive(pid) {
            wipe(&entry.path());
        }
    }
}

/// The name for the file of a new conversation.
fn fresh(ext: &Ext) -> String {
    ext.date("%Y-%m-%d %H-%M-%S.jsonl")
}

/// Removes a folder of ours. Git leaves its files read-only.
fn wipe(dir: &std::path::Path) {
    // A program that is just ending may still hold a file.
    for _ in 0..10 {
        clean(dir);
        if !dir.exists() {
            return;
        }
        std::thread::sleep(Duration::from_millis(50));
    }
}
fn clean(dir: &std::path::Path) {
    for entry in std::fs::read_dir(dir).into_iter().flatten().flatten() {
        let path = entry.path();
        if entry.file_type().is_ok_and(|kind| kind.is_dir()) {
            clean(&path);
        } else if let Ok(mut rights) = entry.metadata().map(|meta| meta.permissions()) {
            #[allow(clippy::permissions_set_readonly_false)]
            rights.set_readonly(false);
            let _ = std::fs::set_permissions(&path, rights).and_then(|_| std::fs::remove_file(&path));
        }
    }
    let _ = std::fs::remove_dir(dir);
}

fn mention(path: &str) -> String {
    if path.contains(' ') { format!("@\"{path}\"") } else { format!("@{path}") }
}

impl Question {
    fn rows(&self, w: usize, theme: &Theme) -> Vec<Vec<(char, Style)>> {
        let room = w.saturating_sub(4).max(8);
        let bar = [('▌', Style::new(theme.accent)), (' ', Style::new(theme.accent))];
        let mut out: Vec<Vec<(char, Style)>> = Vec::new();
        let mut add = |lead: &str, text: &str, style: Style| {
            let line: Vec<(char, Style)> = lead.chars().map(|ch| (ch, Style::new(theme.accent).bold())).chain(text.chars().map(|ch| (ch, style))).collect();
            let mut rows = Vec::new();
            wrap(&line, room, lead.chars().count(), true, &mut rows);
            out.extend(rows.into_iter().map(|row| bar.iter().copied().chain(row).collect()));
        };
        for (i, line) in self.text.lines().enumerate() {
            add("", line, if i == 0 { Style::new(theme.head).bold() } else { Style::new(theme.text) });
        }
        for (i, option) in self.options.iter().take(9).enumerate() {
            let here = self.at == Some(i);
            for (k, line) in option.lines().enumerate() {
                let lead = if k > 0 { "     ".into() } else { format!("{} {}  ", if here { '▸' } else { ' ' }, i + 1) };
                add(&lead, line, if k > 0 { Style::new(theme.dim) } else if here { Style::new(theme.head).bold() } else { Style::new(theme.text) });
            }
        }
        out.push(Vec::new());
        out
    }
}

impl App {
    fn run(&mut self, receive: Receiver<Event>) {
        while !self.over {
            self.draw();
            let now = self.born.elapsed().as_secs_f64() * 1000.0;
            let mut wait = None;
            let awake = self.ext.awake() - now;
            if awake > 0.0 {
                wait = Some(Duration::from_secs_f64(self.ext.rest().min(awake).max(1.0) / 1000.0));
            } else if let Some((.., at)) = &self.notice {
                wait = Some(NOTICE.saturating_sub(at.elapsed()));
            }
            if self.reads() && let Some(soon) = self.desk.reader.borrow().wait() {
                wait = Some(wait.map_or(soon, |wait| wait.min(soon)));
            }
            if self.moves {
                wait = Some(wait.map_or(FRAME, |wait| wait.min(FRAME)));
            }
            let event = match wait {
                Some(time) => match receive.recv_timeout(time) {
                    Ok(event) => event,
                    Err(RecvTimeoutError::Timeout) => continue,
                    Err(RecvTimeoutError::Disconnected) => return,
                },
                None => match receive.recv() {
                    Ok(event) => event,
                    Err(_) => return,
                },
            };
            self.take(event);
            // Whatever has come meanwhile goes into the same frame.
            while !self.over && let Ok(event) = receive.try_recv() {
                self.take(event);
            }
            self.notes();
            self.desk.save();
        }
    }

    fn take(&mut self, event: Event) {
        match event {
            Event::Workflow(idea, mode) => self.workflow(&idea, mode),
            Event::Open(path) => {
                if self.running {
                    return self.note(tr!("Commands wait for the end of the answer, Esc stops it"), false);
                }
                self.cancel_draft();
                self.session = Some(path.clone());
                self.agent.order(Order::Open(path));
            }
            Event::Model(Some(model)) => {
                state::set("model", model.names[0].clone().into());
                self.ext.uses(&model);
                self.model = model.clone();
                self.agent.order(Order::Use(Some(model), self.models.clone()));
            }
            Event::Model(None) => self.agent.order(Order::Unload),
            Event::Listed(files) => {
                self.files = files;
                self.complete();
            }
            Event::Effort(effort) => {
                let mut all = state::setting("effort");
                if !all.is_object() {
                    all = serde_json::json!({});
                }
                all[&self.model.names[0]] = effort.clone().into();
                state::set("effort", all);
                self.models.iter_mut().filter(|m| m.id == self.model.id).for_each(|m| m.effort = effort.clone());
                self.model.effort = effort;
                self.ext.uses(&self.model);
                self.agent.order(Order::Use(Some(self.model.clone()), self.models.clone()));
            }
            Event::Lang(code) => {
                state::set("lang", code.clone().into());
                let trouble = tr::speak(&code);
                self.looks = 0;
                self.commands.clear();
                self.blocks.iter_mut().for_each(Block::forget);
                self.note(trouble.clone().unwrap_or(tr!("The interface speaks English now")), trouble.is_some());
            }
            Event::Input(Input::Key(key)) => {
                self.pressed.get_or_insert(key.came);
                self.key(key);
            }
            Event::Reader => self.page_news(),
            Event::Read(path) => self.read(path),
            Event::Library(files) => self.desk.reader.borrow_mut().corpus(files),
            Event::Input(Input::Mouse(mouse)) => {
                let reading = self.reads();
                let click = self.screen.mouse(mouse, reading);
                if let reader::Mouse::Release { x, y } = mouse && click && !reading && !self.screen.bare {
                    self.ext.emit("click", serde_json::json!({ "x": x, "y": y }));
                    self.click(y as isize);
                }
                if reading {
                    // Keep links, notes and the reader's exact source selection
                    // within one block. Across blocks use the visible grid.
                    self.page_mouse(mouse);
                    if let reader::Mouse::Release { x, y } = mouse
                        && self.reads() && self.desk.reader.borrow_mut().picked_here(x, y) {
                        self.screen.deselect();
                    }
                }
            }
            Event::Input(Input::Wheel(steps)) => {
                self.screen.deselect();
                if self.reads() {
                    self.page_mouse(reader::Mouse::Wheel(-steps * 3));
                } else {
                    self.scroll(steps as isize * 3);
                }
            }
            Event::Input(Input::Resize) => {
                let (w, h) = term::size();
                self.ext.tell("cell_aspect", term::cell_aspect());
                if (w, h) != (self.screen.w, self.screen.h) {
                    self.screen = Screen::new(w, h);
                    term::write(b"\x1b[0m\x1b[2J");
                }
            }
            Event::Agent(step) => self.step(step),
            Event::Files => {
                self.commands.clear();
                self.looks = 0;
                if let Some(why) = tr::speak(&tr::now()) {
                    self.note(why, true);
                }
                for (text, bad) in self.ext.sync() {
                    self.note(text, bad);
                }
                if self.model.server.is_some() {
                    self.models = server::models(self.ext.servers());
                }
            }
        }
    }

    /// Takes the colors of the extensions when they have changed.
    fn dress(&mut self) {
        let looks = self.ext.looks();
        if std::mem::replace(&mut self.looks, looks) == looks {
            return;
        }
        self.theme = Theme { open: self.theme.open, thoughts: self.theme.thoughts, ..self.ext.theme() };
        let tube = self.ext.tube(self.theme.fail);
        self.palette.change(&self.screen, tube, self.theme.back, self.theme.text, self.theme.accent, self.now());
        self.ext.tell("ground", self.palette.back());
        self.blocks.iter_mut().for_each(Block::forget);
        self.look = self.ext.look();
        self.desk.reader.borrow_mut().look(self.look.clone());
    }

    fn note(&mut self, text: String, bad: bool) {
        self.notice = Some((text.replace('\n', " "), bad, Instant::now()));
    }

    fn copy_selection(&mut self) -> bool {
        let reading = self.reads();
        let text = self.screen.selected_text().or_else(|| {
            if reading { self.desk.reader.borrow().picked_text() } else { None }
        });
        let Some(text) = text else { return false };
        if text.trim().is_empty() {
            self.note(tr!("Select text with the mouse first"), false);
        } else if let Err(why) = crate::clip::copy(&text) {
            self.note(why, true);
        } else {
            self.note(tr!("Copied selection"), false);
        }
        self.screen.deselect();
        if reading { self.desk.reader.borrow_mut().clear_pick(); }
        true
    }

    fn key(&mut self, key: Key) {
        // The last key in a pasted burst has more=false. Record its prefix
        // even if a global shortcut below consumes it before the editor.
        if self.question.is_some() && (key.more || key.code == Code::F8) {
            self.typed = key.came;
        }
        // Global shortcuts stay available over the reader and extension panels.
        if key.ctrl && !key.alt && (key.vk == b'C' as u16 || key.vk == 0x2d) {
            if self.copy_selection() { return; }
            if key.shift || key.vk == 0x2d {
                return self.note(tr!("Select text with the mouse first"), false);
            }
        }
        if self.screen.deselect() && key.code == Code::Esc && self.question.is_none() {
            if self.reads() { self.desk.reader.borrow_mut().clear_pick(); }
            return;
        }
        // Stop before waking a worker so cancellation can't advance its batch.
        if key.ctrl && !key.alt && key.vk == b'C' as u16 {
            self.agent.stop();
            self.over = true;
            return;
        }
        if key.code == Code::Esc && self.question.is_some() {
            self.ext.dismiss();
            if self.running {
                self.agent.stop();
            }
            return self.reply(None);
        }
        if key.code == Code::F8 && (self.question.is_some() || self.reads() || key.ctrl || key.alt || key.shift) {
            return;
        }
        let name = match key.code {
            _ if key.ctrl || key.alt => "other",
            Code::Char(_) => "char",
            Code::Enter => "enter",
            Code::Esc => "esc",
            Code::Tab => "tab",
            Code::Left => "left",
            Code::Right => "right",
            Code::Up => "up",
            Code::Down => "down",
            _ => "rest",
        };
        // A question owns both the display and input, even if a key and the
        // question arrive before a single frame has been drawn.
        if self.question.is_none() && !self.reads() && self.ext.key(name, &if let Code::Char(ch) = key.code { ch.to_string() } else { String::new() }, key.shift) {
            self.says();
            return;
        }
        if key.code == Code::F8 {
            // Bypass the editor and submit path. Keep drafts and queued work.
            self.ext.emit("open_scenes", true.into());
            return;
        }
        if self.reads() {
            return self.page_key(key);
        }
        let room = self.screen.w.saturating_sub(4).max(1);
        let pause = key.came.saturating_duration_since(self.typed) >= PAUSE;
        // A standalone arrow selects an option. It is not the start of a
        // paste and must not disarm Enter for another half second.
        if self.question.is_none() || key.more || !matches!(key.code, Code::Up | Code::Down) {
            self.typed = key.came;
        }
        if !std::mem::replace(&mut self.warm, true) {
            self.snaps.warm(self.access.open());
        }
        if let Some(question) = &mut self.question {
            let early = !pause || key.came.saturating_duration_since(question.asked) < PAUSE;
            // A new written answer can begin as soon as the prompt is on
            // screen. A partially typed draft keeps the typing guard.
            let fresh_text = question.free && question.shown.is_some() && key.came >= question.asked
                && question.draft.is_empty() && matches!(key.code, Code::Char(ch) if !ch.is_ascii_digit() || key.more);
            match key.code {
                // A resize and a key can arrive in the same frame, in either
                // order. Require the displayed size and the live console to agree.
                _ if !question.free && (question.shown != Some((self.screen.w, self.screen.h))
                    || question.shown != Some(term::size()) || key.ctrl || key.alt || key.more) => return,
                Code::Char(ch @ '1'..='9') if !question.options.is_empty() && self.edit.is_empty() && !early && !key.more && ch as usize - '1' as usize != question.options.len() => {
                    if let Some(option) = question.options.get(ch as usize - '1' as usize).cloned() {
                        self.reply(Some(option));
                    }
                    return;
                }
                Code::Up | Code::Down if self.edit.is_empty() && !question.options.is_empty() => {
                    let n = question.options.len().max(1);
                    question.at = Some(question.at.map_or(if key.code == Code::Up { n - 1 } else { 0 }, |at| (at + if key.code == Code::Up { n - 1 } else { 1 }) % n));
                    return;
                }
                Code::Enter if !key.more && self.edit.is_empty() && !early && question.at.is_some() => {
                    let option = question.at.and_then(|at| question.options.get(at)).cloned();
                    return self.reply(option);
                }
                Code::Enter if !key.more && question.free && !self.edit.is_empty() => {
                    let text = self.edit.take();
                    if matches!(text.trim(), "/private" | "/incognito") {
                        return self.note(tr!("Commands wait for the end of the answer, Esc stops it"), false);
                    }
                    return self.reply(Some(text.trim().into()));
                }
                Code::PageUp | Code::PageDown => {}
                _ if question.free && (!early || !self.edit.is_empty() || fresh_text) => return self.edit.key(key, room),
                _ if !question.free => return,
                Code::Char(_) | Code::Enter if early => return question.draft.key(key, room),
                _ => return,
            }
        }
        if let Some(menu) = &mut self.menu {
            match key.code {
                Code::Up | Code::Down => return menu.step(key.code == Code::Down),
                Code::Tab => return self.fill(false),
                Code::Enter if !key.shift && !key.alt && !key.more => return self.fill(true),
                Code::Esc => {
                    self.shut = self.menu.take().map(|menu| menu.word);
                    return;
                }
                _ => {}
            }
        }
        if self.running && key.code == Code::Up && self.edit.is_empty() && let Some(text) = self.agent.take_back(None) {
            return self.edit.put_first(&text);
        }
        match key.code {
            Code::Char(ch @ '1'..='9') if key.alt && self.running => {
                if let Some(text) = self.agent.take_back(Some(ch as usize - '1' as usize)) {
                    self.edit.put_first(&text);
                }
            }
            Code::Tab if self.whom.is_some() => self.direct = !self.direct,
            Code::Char(ch @ '1'..='3') if key.alt && !self.running => {
                if let Some(step) = self.steps.get(ch as usize - '1' as usize).cloned() {
                    self.ordinary(&step);
                }
            }
            Code::Char(_) if (key.alt || key.ctrl) && key.vk == b'V' as u16 => self.paste(),
            Code::Char(_) if key.ctrl && key.vk == b'O' as u16 => {
                let open = !self.theme.open;
                self.unfold(open, open || state::setting("thoughts") == "open");
            }
            Code::Char(_) if key.ctrl && !key.alt && key.vk == b'T' as u16 => {
                // The last ones on the screen, or the nearest ones above it.
                let below = self.seen.last().map_or(self.blocks.len(), |&(i, _)| (i + 1).min(self.blocks.len()));
                match self.blocks[..below].iter().rposition(|block| block.kind == Kind::Think) {
                    Some(i) => self.toggle(i, self.seen.iter().find(|seen| seen.0 == i).map_or(0, |seen| seen.1)),
                    None => self.note(tr!("There are no thoughts here yet"), false),
                }
            }
            Code::Esc if self.running => self.agent.stop(),
            Code::Esc => {}
            Code::PageUp | Code::PageDown if key.ctrl && !key.alt => {
                self.hold = None;
                self.back = self.history.jump(self.back, key.code == Code::PageUp);
            }
            Code::PageUp => self.scroll(self.screen.h as isize / 2),
            Code::PageDown => self.scroll(-(self.screen.h as isize / 2)),
            Code::Enter if !key.shift && !key.alt && !key.more => {
                let now = key.ctrl || self.edit.is_empty();
                self.submit();
                if now && self.running && self.task {
                    self.agent.hurry();
                }
            }
            _ => self.edit.key(key, room),
        }
        if !key.more {
            self.complete();
        }
        if !self.edit.is_empty() {
            self.agent.hush();
        }
    }

    /// What a terminal cannot paste: a picture, or files as they are.
    fn paste(&mut self) {
        let temp = if self.sessions.is_some() { self.access.temp() } else { state::scratch() };
        match clip::take(&temp) {
            Ok(paths) if paths.is_empty() => self.note(tr!("There is no picture in the clipboard"), true),
            Ok(paths) => for path in paths {
                let short = path.strip_prefix(self.access.temp()).map(|rest| format!("/tmp/{}", rest.display())).unwrap_or(path.display().to_string());
                self.edit.put(&(mention(&short) + " "));
            },
            Err(why) => self.note(why, true),
        }
    }

    /// Opens the menu if a command or a file is being typed.
    fn complete(&mut self) {
        self.menu = None;
        let (from, word) = self.edit.word_here();
        if self.question.is_some() || self.edit.looks_back() || self.shut.as_ref() == Some(&word) {
            return;
        }
        self.shut = None;
        if word.starts_with('/') && from == 0 && self.edit.at_end() {
            if word == "/" || self.commands.is_empty() {
                self.commands = COMMANDS.iter().map(|(name, about)| Item {
                    name: name.to_string(), about: tr::word(about), more: matches!(*name, "start" | "interview"),
                }).collect();
                self.commands.extend(self.ext.commands());
            }
            self.menu = Menu::commands(&self.commands, word);
        } else if word.starts_with('@') {
            if self.listed.is_none_or(|at| word == "@" && at.elapsed() > Duration::from_secs(5)) {
                self.listed = Some(Instant::now());
                let (send, root) = (self.send.clone(), self.project.clone());
                std::thread::spawn(move || send.send(Event::Listed(search::all(&root, 50_000))));
            }
            self.menu = Menu::files(&self.files, word, from);
        }
    }

    /// Takes what is chosen in the menu. Enter also sends a command that needs nothing more.
    fn fill(&mut self, enter: bool) {
        let Some(menu) = self.menu.take() else { return };
        let item = &menu.items[menu.at];
        let command = menu.word.starts_with('/');
        if command {
            if !(enter && (menu.word == item.name || !item.more)) {
                return self.edit.replace(menu.from, &format!("{} ", item.name));
            }
            self.edit.replace(menu.from, &item.name);
            return self.submit();
        }
        // A folder can be followed further.
        let folder = item.name.ends_with('/');
        self.edit.replace(menu.from, &(mention(&item.name) + if folder { "" } else { " " }));
        if folder {
            self.complete();
        }
    }

    fn reply(&mut self, text: Option<String>) {
        if let Some(question) = self.question.take() {
            self.edit = question.draft;
            self.phase = question.phase;
            let _ = question.answer.send(text);
        }
    }

    /// Lets the user pick one of the earlier conversations.
    fn resume(&mut self) {
        let all: Vec<_> = self.sessions.as_ref().map(|dir| talk::list(dir)).unwrap_or_default().into_iter().filter(|(path, _)| Some(path) != self.session.as_ref()).take(9).collect();
        if all.is_empty() {
            return self.note(tr!("There are no earlier conversations here"), false);
        }
        let options: Vec<String> = all.iter().map(|(path, text)| {
            let name = path.file_stem().unwrap_or_default().to_string_lossy().into_owned();
            let part = |range| name.get(range).unwrap_or("??");
            let text: String = text.split_whitespace().collect::<Vec<_>>().join(" ").chars().take(70).collect();
            format!("{}.{} {}:{}  {text}", part(8..10), part(5..7), part(11..13), part(14..16))
        }).collect();
        self.choose(&tr!("Which conversation?"), options, all.into_iter().map(|(path, _)| Event::Open(path)).collect());
    }

    /// A question of our own: what happens after each of the options.
    fn choose(&mut self, text: &str, options: Vec<String>, then: Vec<Event>) {
        let (answer, wait) = std::sync::mpsc::channel();
        let (send, known) = (self.send.clone(), options.clone());
        std::thread::spawn(move || {
            let picked = wait.recv().ok().flatten().and_then(|said: String| known.iter().position(|option| *option == said));
            if let Some(event) = picked.and_then(|i| then.into_iter().nth(i)) {
                let _ = send.send(event);
            }
        });
        self.step(Step::Ask { text: text.into(), options, free: false, answer });
    }

    /// `/lang`: a list, or the language with this code or name.
    fn langs(&mut self, name: &str) {
        let all = tr::all();
        if let Some((code, _)) = all.iter().find(|(code, own)| code == name || own.to_lowercase() == name.to_lowercase()) {
            return self.take(Event::Lang(code.clone()));
        }
        if !name.is_empty() {
            return self.note(tr!("There is no such language. There are: {}", all.iter().map(|(code, _)| &code[..]).collect::<Vec<_>>().join(", ")), true);
        }
        let now = tr::now();
        let options = all.iter().map(|(code, own)| format!("{own}{}", if *code == now { tr!("  ← now") } else { String::new() })).collect();
        self.choose(&tr!("Which language?"), options, all.into_iter().map(|(code, _)| Event::Lang(code)).collect());
    }

    /// `/model`: a list, or the model with this name, or `off`.
    fn models(&mut self, name: &str) {
        if self.model.server.is_none() {
            return self.note(tr!("The model comes from outside, from ZARYA_URL"), true);
        }
        if name == "off" {
            return self.take(Event::Model(None));
        }
        if !name.is_empty() {
            return match server::find(&self.models, name).cloned() {
                Some(model) => self.take(Event::Model(Some(model))),
                None => self.note(tr!("There is no such model. There are: {}", self.models.iter().map(|m| &m.names[0][..]).collect::<Vec<_>>().join(", ")), true),
            };
        }
        let all: Vec<Model> = self.models.iter().take(8).cloned().collect();
        let mut options: Vec<String> = all.iter().map(|m| format!("{}{}", m.name, if m.id == self.model.id { tr!("  ← now") } else { String::new() })).collect();
        options.push(tr!("unload it and free the card"));
        self.choose(&tr!("Which model?"), options, all.into_iter().map(|m| Event::Model(Some(m))).chain([Event::Model(None)]).collect());
    }

    /// `/effort`: how long the model thinks.
    fn efforts(&mut self, name: &str) {
        let all = self.model.efforts.clone();
        if all.is_empty() {
            return self.note(tr!("This model has no such setting"), true);
        }
        if !name.is_empty() {
            return if all.iter().any(|effort| effort == name) { self.take(Event::Effort(name.into())) } else { self.note(tr!("It can be: {}", all.join(", ")), true) };
        }
        let options = all.iter().map(|effort| format!("{effort}{}", if *effort == self.model.effort { tr!("  ← now") } else { String::new() })).collect();
        self.choose(&tr!("How long should {} think?", self.model.name), options, all.into_iter().map(Event::Effort).collect());
    }

    /// A moment on the clock of the frames, in milliseconds.
    fn now(&self) -> f64 {
        self.born.elapsed().as_secs_f64() * 1000.0
    }

    /// A block that the user sees coming.
    fn add(&mut self, mut block: Block) {
        block.born = self.lively.then(|| self.now());
        self.blocks.push(block);
    }

    fn click(&mut self, y: isize) {
        if y >= self.view as isize {
            return;
        }
        let hit = |&&(i, top): &&(usize, isize)| self.blocks.get(i).is_some_and(|block| block.handle(y - top));
        if let Some(&(i, top)) = self.seen.iter().find(hit) {
            // When the head is above the screen, it comes to the mouse: what follows the block stays near.
            self.toggle(i, if top < 0 && self.blocks[i].opened(&self.theme) { y } else { top });
        }
    }

    /// Folds or unfolds one block, whose first row is at `y`. This row stays in its place.
    fn toggle(&mut self, i: usize, y: isize) {
        let now = self.now();
        self.blocks[i].toggle(&self.theme, now, self.lively);
        // Thoughts that still go on are followed to their end.
        self.hold = Some((i, y.max(0))).filter(|_| self.back > 0 || !self.blocks[i].growing());
        self.moves |= self.lively;
    }

    /// Folds or unfolds all of them.
    fn unfold(&mut self, cards: bool, thoughts: bool) {
        (self.theme.open, self.theme.thoughts) = (cards, thoughts);
        self.blocks.iter_mut().for_each(Block::follow);
        self.hold = self.seen.first().copied().filter(|_| self.back > 0);
    }

    /// `/thoughts`: whether they stay open when they end.
    fn thoughts(&mut self, how: &str) {
        let open = match how {
            "" => !self.theme.thoughts,
            "open" => true,
            "fold" => false,
            _ => return self.note(tr!("It can be: {}", "open, fold"), true),
        };
        state::set("thoughts", if open { "open" } else { "fold" }.into());
        self.unfold(self.theme.open, open);
        self.note(if open { tr!("Thoughts stay open") } else { tr!("Thoughts fold when they end") }, false);
    }

    /// The model has gone over to something else.
    fn thought(&mut self) {
        let now = self.now();
        if let Some(last) = self.blocks.last_mut() {
            last.over(&self.theme, now, self.lively);
        }
    }

    fn restored(&mut self, old: Vec<Old>) {
        self.hold = None;
        self.blocks.clear();
        for piece in old {
            let block = match piece {
                Old::User(text) => Block::new(Kind::User, text),
                Old::Think(text) => Block::new(Kind::Think, text),
                Old::Answer(text) => Block::new(Kind::Answer, text),
                Old::Notes(text) => Block::call(Card { title: tr!("memory"), what: tr!("the conversation up to here is folded into notes"), body: text, state: State::Good, side: String::new(), rows: 0 }),
                Old::Call(seen) => {
                    let (title, what, rows) = self.ext.card(&seen.name, &seen.args);
                    let state = if seen.bad { State::Bad } else { State::Good };
                    Block::call(Card { title, what, body: seen.view.unwrap_or_default(), state, side: spent(seen.seconds), rows: rows as isize }).painted(self.ext.paint(&seen.name))
                }
            };
            self.blocks.push(block);
        }
        (self.phase, self.back) = ("", 0);
    }

    fn how(&self, hint: Option<&str>) -> How {
        How { system: self.ext.prompt(), tools: self.ext.tools(), fold: self.ext.fold(hint), thoughts: self.ext.thoughts() }
    }

    /// Tells the look and the model which folders are open.
    fn folders(&mut self) {
        self.ext.tell("folders", self.access.list());
        self.ext.tell("more", self.access.open().len() - 1);
    }

    /// `/access`: the open folders. With a folder it opens it, with -2 it closes the second one.
    fn access(&mut self, args: &str) {
        let open = self.access.open();
        if let Some(number) = args.strip_prefix('-').and_then(|n| n.trim().parse::<usize>().ok()) {
            let Some(folder) = open.get(number.wrapping_sub(1)).filter(|_| number > 1) else {
                return self.note(tr!("Any folder but the first one can be closed"), true);
            };
            self.access.close(folder);
            if self.stay.contains(folder) {
                self.stay.retain(|dir| dir != folder);
                self.save();
            }
        } else if !args.is_empty() {
            let folder = wall::real(&self.project.join(args.trim_matches('"')));
            if !folder.is_dir() || wall::never(&folder) {
                return self.note(tr!("This folder cannot be opened for the agent: {}", folder.display()), true);
            }
            self.access.allow(&folder);
        }
        self.folders();
        let mut text = tr!("The agent reads almost everything and can change files here:\n");
        for (i, dir) in self.access.open().iter().enumerate() {
            let note = if i == 0 { String::new() } else if self.stay.contains(dir) { tr!("  always") } else { tr!("  for this conversation") };
            text += &format!("{}  {}{note}\n", i + 1, dir.display());
        }
        text += &tr!("\nOpen one more: /access FOLDER, close one: /access -2\n");
        text += &match &self.guard {
            None => tr!("The Windows sandbox is on: commands and whatever they start cannot change files anywhere else."),
            Some(why) => tr!("There is no sandbox: {}. File edits are checked, but bash commands can change anything.", why),
        };
        self.blocks.push(Block::new(Kind::Note, text));
    }

    fn save(&mut self) {
        if let Err(why) = state::set_folders(&self.project, &self.stay[1..]) {
            self.note(tr!("The permission was not saved: {}", why), true);
        }
    }

    fn scroll(&mut self, rows: isize) {
        self.hold = None;
        let edge = if rows > 0 { self.back >= self.history.bottom } else { self.back == 0 };
        if edge {
            self.ext.emit("edge", (rows.signum() as i64).into());
        }
        self.back = self.back.saturating_add_signed(rows);
    }

    fn drafting(&self) -> bool {
        self.agent.control().spec.lock().unwrap().active()
    }

    fn cancel_draft(&mut self) {
        self.agent.control().spec.lock().unwrap().cancel();
        self.ext.tell("drafting", false);
    }

    fn workflow(&mut self, idea: &str, mode: &str) {
        if self.running || self.moving || self.drafting() {
            return self.note(tr!("Finish the current task or leave draft mode with /cancel-spec first."), true);
        }
        if idea.is_empty() {
            return self.note(tr!("Add a task after /{}", mode), false);
        }
        match mode {
            "start" => {
                let events = crate::spec::MODES.map(|mode| Event::Workflow(idea.into(), mode));
                self.choose(&tr!("How should we start?"), crate::spec::choices(), events.into());
            }
            "direct" | "build" => {
                self.agent.control().spec.lock().unwrap().direct();
                let command = if mode == "build" { "build" } else { "start" };
                self.begin(format!("The user selected immediate implementation. Build and verify this task directly.\n\n{idea}"), format!("/{command} {idea}"));
            }
            _ => {
                let name = if mode == "intent" { "intent" } else { "spec" };
                let (found, notice) = self.ext.run(name, idea);
                if let Some(message) = notice {
                    return self.note(message, false);
                }
                if found && let Some((prompt, _)) = self.ext.sent() {
                    if mode == "intent" {
                        self.agent.control().spec.lock().unwrap().start_intent();
                    } else {
                        self.agent.control().spec.lock().unwrap().start(mode == "interview");
                    }
                    self.begin(prompt, format!("/{mode} {idea}"));
                } else {
                    self.note(tr!("The /{} prompt is unavailable.", name), true);
                }
            }
        }
    }

    fn submit(&mut self) {
        if self.running && self.edit.command().is_some_and(|name| name != "thoughts" && !self.ext.always(&name)) {
            return self.note(tr!("Commands wait for the end of the answer, Esc stops it"), false);
        }
        let text = self.edit.take();
        let text = text.trim();
        if text.is_empty() {
            return;
        }
        if self.moving {
            self.edit.put_first(text);
            return self.note(tr!("Wait, the files are still coming back"), false);
        }
        (self.back, self.hold) = (0, None);
        self.steps.clear();
        if let Some(command) = text.strip_prefix('!').filter(|_| !self.running) {
            let secret = command.starts_with('!');
            let command = command.trim_start_matches('!').trim();
            if command.is_empty() {
                return;
            }
            self.told = Some(command.to_string()).filter(|_| !secret);
            self.add(Block::call(Card { title: tr!("you $"), what: command.into(), body: String::new(), state: State::Runs, side: String::new(), rows: -12 }));
            self.agent.order(Order::Shell(command.into()));
            self.works();
            self.phase = "act";
            self.activity.shell();
            return;
        }
        if let Some(command) = text.strip_prefix('/') {
            let (name, args) = command.split_once(' ').unwrap_or((command, ""));
            match name {
                "exit" | "quit" => self.over = true,
                "private" | "incognito" => {
                    if self.running {
                        return self.note(tr!("Commands wait for the end of the answer, Esc stops it"), false);
                    }
                    if !args.trim().is_empty() {
                        return self.note(tr!("Send /private by itself, then type your message in the new chat."), true);
                    }
                    if self.sessions.is_none() {
                        return self.note(tr!("Private chat. Local history is off until exit."), false);
                    }
                    self.open_private = true;
                    self.over = true;
                }
                "help" => {
                    let all: Vec<(String, String)> = COMMANDS.iter().map(|(name, about)| (name.to_string(), tr::word(about))).chain(self.ext.commands().into_iter().map(|item| (item.name, item.about))).collect();
                    let wide = all.iter().map(|(name, _)| name.chars().count()).max().unwrap_or(0).max(12);
                    let list: String = all.iter().map(|(name, about)| format!("/{name:wide$} {about}\n")).collect();
                    self.blocks.push(Block::new(Kind::Note, format!("{list}\n{}", tr::word(KEYS))));
                }
                "access" => self.access(args.trim()),
                "network" => {
                    if self.running {
                        return self.note(tr!("Commands wait for the end of the answer, Esc stops it"), false);
                    }
                    self.agent.order(Order::Network(args.trim().into()));
                }
                "start" | "build" | "spec" | "interview" | "intent" => self.workflow(args.trim(), name),
                "cancel-spec" => {
                    if self.drafting() && !self.running {
                        self.cancel_draft();
                        self.note(tr!("Draft mode ended. Nothing was approved or deleted."), false);
                    } else {
                        self.note(tr!("No idle draft to cancel."), false);
                    }
                }
                "gloss" => self.gloss(args.trim()),
                "resume" => self.resume(),
                "model" => self.models(args.trim()),
                "effort" => self.efforts(args.trim()),
                "thoughts" => self.thoughts(args.trim()),
                "lang" => self.langs(args.trim()),
                "compact" => {
                    let how = self.how(Some(args.trim()).filter(|hint| !hint.is_empty()));
                    self.agent.order(Order::Fold(how));
                    self.works();
                }
                "diff" => self.snaps.diff(args.trim()),
                "undo" | "redo" => {
                    self.moving = true;
                    self.snaps.shift(if name == "undo" { Way::Undo } else { Way::Redo });
                }
                "new" => {
                    self.cancel_draft();
                    self.session = self.sessions.as_ref().map(|dir| dir.join(fresh(&self.ext)));
                    self.agent.order(Order::New(self.session.clone()));
                    self.ext.emit("new", true.into());
                    for folder in self.access.open().iter().filter(|dir| !self.stay.contains(dir)) {
                        self.access.close(folder);
                    }
                    self.folders();
                    self.ext.tell("granted", self.access.list());
                    self.ext.guides();
                    self.blocks.clear();
                    self.context = 0;
                    self.phase = "";
                }
                _ => match self.ext.run(name, args.trim()) {
                    (true, Some(said)) => self.blocks.push(Block::new(Kind::Note, said)),
                    (true, None) => {
                        while let Some((text, shown)) = self.ext.sent() {
                            if name == "goal" && !self.chat {
                                self.agent.control().spec.lock().unwrap().ordinary();
                            }
                            self.begin(text, shown);
                        }
                    }
                    (false, _) => self.note(tr!("There is no command /{}", name), true),
                },
            }
            return;
        }
        if self.running {
            return self.agent.say(text, self.whom.is_none() || self.direct);
        }
        self.ordinary(text);
    }

    fn ordinary(&mut self, text: &str) {
        if !self.chat {
            self.agent.control().spec.lock().unwrap().ordinary();
        }
        self.begin(text.into(), text.into());
    }

    /// `asked` is what the user has said, `text` what the model gets.
    fn begin(&mut self, text: String, asked: String) {
        self.steps.clear();
        self.draft_retry = false;
        let control = self.agent.control();
        {
            let draft = control.spec.lock().unwrap();
            self.ext.tell("drafting", draft.active());
            if draft.active() {
                let mode = if draft.interview() { "Interview" } else { "Autonomous" };
                self.aside.push(format!("[{mode} mode. Work only on SPEC.md until the user approves in the reader. {}]", draft.reminder(&self.project)));
            }
        }
        self.add(Block::new(Kind::User, &asked[..]));
        self.ext.emit("task", asked.as_str().into());
        self.snaps.begin(if self.sessions.is_some() { &asked } else { "" }, self.access.open());
        self.aside.push(text);
        let text = std::mem::take(&mut self.aside).join("\n\n");
        self.agent.order(Order::Task { text, asked, how: self.how(None) });
        self.works();
        self.task = true;
    }

    fn works(&mut self) {
        self.activity = activity::Activity::default();
        self.running = true;
        self.task = false;
        self.asked = Instant::now();
        (self.turn, self.written) = (0, 0);
        self.turns();
    }

    fn turns(&mut self) {
        self.phase = "wait";
        self.turn += 1;
        (self.first, self.pieces, self.rate, self.counted) = (None, 0, 0.0, (0, 0));
    }

    fn says(&mut self) {
        while let Some(text) = self.ext.said() {
            self.blocks.push(Block::new(Kind::Note, text));
        }
    }

    fn step(&mut self, step: Step) {
        self.activity.observe(&step);
        self.desk.hear(&step);
        if matches!(step, Step::Text(_) | Step::Draft(_) | Step::Reply { .. } | Step::Call { .. } | Step::Turn | Step::Cut | Step::Fold | Step::Steered(_) | Step::End(_)) {
            self.thought();
        }
        if self.desk.open && matches!(step, Step::End(_)) {
            // The agent may have written another one.
            self.library();
        }
        match step {
            Step::Turn => self.turns(),
            Step::Inference(_) => {}
            Step::Tokens(n, _) => {
                self.counted = (self.counted.1, n);
                let now = self.now();
                if let Some(last) = self.blocks.last_mut() {
                    last.counted(n, now);
                }
            }
            Step::Loading(load) => self.loading = Some(load),
            Step::Loaded(end) => {
                let load = self.loading.take();
                match end {
                    Ok(seconds) => self.note(tr!("{} is ready after {}", load.map(|load| load.name).unwrap_or_default(), spent(seconds)), false),
                    Err(why) if why.is_empty() => {}
                    Err(why) => self.blocks.push(Block::new(Kind::Fail, why)),
                }
            }
            Step::Model(model) => {
                self.ext.uses(&model);
                self.model = model;
            }
            Step::Think(text) => self.piece(Kind::Think, "think", text),
            Step::Text(text) => self.piece(Kind::Answer, "write", text),
            Step::Draft(progress) => {
                self.ext.tell("draft", progress.name);
                self.count("draft");
            }
            Step::Reply { context, written, .. } => {
                self.context = context;
                self.written += written;
                self.pieces = 0;
            }
            Step::Call { call, args, answer } => {
                self.phase = "act";
                let (title, what, rows) = self.ext.card(&call.name, &args);
                let paint = self.ext.paint(&call.name);
                self.add(Block::call(Card { title, what, body: String::new(), state: State::Runs, side: String::new(), rows: rows as isize }).painted(paint));
                let _ = answer.send(hooks::call(&self.ext, &call, &args));
            }
            Step::Act { name, args, answer } => drop(answer.send(self.ext.act(&name, &args))),
            Step::Did { done, answer } => {
                self.ext.tell("drafting", self.drafting());
                drop(answer.send(self.ext.did(done)));
            }
            Step::Ask { text, options, free, answer } => {
                // A frozen selection must never cover a new permission prompt.
                self.screen.deselect();
                // Esc may already have stopped this turn while the request was in flight.
                if self.running && self.agent.control().stopped() {
                    return drop(answer.send(None));
                }
                let phase = std::mem::replace(&mut self.phase, "ask");
                let draft = std::mem::take(&mut self.edit);
                self.menu = None;
                // Without words of an own it is about a permission or a list: nothing is chosen before the user has looked.
                let at = (free && !options.is_empty()).then_some(0);
                self.question = Some(Question { text, options, at, free, shown: None, asked: Instant::now(), answer, draft, phase });
            }
            Step::Opened { folder, always } => {
                if always {
                    self.stay.push(folder);
                    self.save();
                }
                self.folders();
            }
            Step::Guard(trouble) => {
                self.ext.tell("walled", trouble.is_none());
                self.guard = trouble;
            }
            Step::Notice(text, bad) => self.note(text, bad),
            Step::TestPassed => { self.ext.emit("test_passed", true.into()); }
            Step::NetworkSummary(text) => {
                self.back = 0;
                self.add(Block::new(Kind::Note, text));
            }
            Step::Next(text) => {
                if !self.running && self.edit.is_empty() && self.question.is_none() {
                    self.steps = self.ext.steps(&text);
                }
            }
            Step::Ran(done, seconds) => {
                if let Some(command) = self.told.take() {
                    self.aside.push(format!("[The user ran a command in the project: {command}\n{}]", done.text.trim_end()));
                }
                self.on_card(|card| {
                    card.state = if done.bad { State::Bad } else { State::Good };
                    card.side = spent(seconds);
                    card.body = done.text;
                });
            }
            Step::Hire { role, system, tools, answer } => {
                self.crew = Some(Crew::default());
                (self.whom, self.direct) = (Some(role.clone()), false);
                let _ = answer.send(self.ext.hire(&role, &system, tools));
            }
            Step::Inner(step) => self.inner(*step),
            Step::Fired => {
                self.whom = None;
                self.ext.fired();
            }
            Step::Cut => self.written += std::mem::take(&mut self.pieces),
            Step::Show { title, what, body, rows } => {
                self.add(Block::call(Card { title, what, body, state: State::Good, side: String::new(), rows: rows as isize }));
            }
            Step::Fold => {
                self.phase = "fold";
                self.add(Block::call(Card { title: tr!("memory"), what: tr!("almost full, the model writes down what matters"), body: String::new(), state: State::Runs, side: String::new(), rows: -5 }));
            }
            Step::Folding { asked, changed, notes, answer } => drop(answer.send(self.ext.folded(&asked, &changed, &notes))),
            Step::Folded { before, after, notes } => {
                self.context = after;
                self.on_card(|card| {
                    card.state = if notes.is_empty() { State::Bad } else { State::Good };
                    card.what = tr!("folded: {}k tok before, {}k now", before / 1000, (after / 1000).max(1));
                    card.body = if notes.is_empty() { tr!("No complete notes. History retained, long tool results may be shortened.") } else { notes };
                    card.rows = 5;
                });
            }
            Step::Restored { old, context } => {
                self.context = context;
                self.restored(old);
            }
            Step::Moved(aside) => {
                self.moving = false;
                self.aside.extend(aside.map(|text| format!("[{text}]")));
            }
            Step::Output(text) => self.on_card(|card| card.body = text),
            Step::Download { host, .. } => self.on_card(|card| card.body = format!("GET {host}")),
            Step::Result { done, seconds, answer } => {
                let _ = answer.send(hooks::result(&self.ext, &done, seconds));
                let crew = self.crew.take();
                self.on_card(|card| {
                    card.state = if done.bad { State::Bad } else { State::Good };
                    card.side = spent(seconds);
                    card.body = done.view.unwrap_or(done.text);
                    if done.bad && card.rows == 0 {
                        card.rows = 6;
                    }
                    if let Some(mut crew) = crew {
                        card.side += &tr!(" · {} turn| · {} turns", crew.turns);
                        card.rows = 14;
                        crew.log.pop_if(|line| card.body.starts_with(&line[..]));
                        if !crew.log.is_empty() {
                            card.body += &tr!("\n\nHow the work went:\n{}", crew.log.join("\n"));
                        }
                    }
                });
                self.says();
            }
            Step::Steered(text) => {
                self.add(Block::new(Kind::User, text));
            }
            Step::Circle { steps, times, again, same, answer } => {
                let _ = answer.send(hooks::circle(&self.ext, &steps, times, again, same));
                self.says();
            }
            Step::Finish { reply, running, answer } => {
                let mut more = hooks::finish(&self.ext, &reply, &running);
                if more.is_none() && !self.draft_retry && self.drafting() {
                    let hint = self.agent.control().spec.lock().unwrap().reminder(&self.project);
                    if !hint.is_empty() {
                        self.draft_retry = true;
                        more = Some(hint);
                    }
                }
                let _ = answer.send(more);
                self.says();
            }
            Step::End(end) => {
                self.ext.tell("branch", state::branch(&self.project));
                self.finish(end);
            }
        }
    }

    /// A subagent has one card for everything it does. Whatever else it needs it gets like the agent itself.
    fn inner(&mut self, step: Step) {
        // Only the variants consumed here. Others are forwarded to step().
        if matches!(step, Step::Call { .. } | Step::Output(_) | Step::Result { .. }
            | Step::Turn | Step::Cut | Step::Reply { .. }) {
            self.activity.observe(&step);
        }
        let mut crew = self.crew.take().unwrap_or_default();
        match step {
            Step::Turn => {
                crew.turns += 1;
                self.turns();
            }
            Step::Think(_) => self.count("think"),
            Step::Cut => {
                crew.now.clear();
                self.written += std::mem::take(&mut self.pieces);
            }
            Step::Text(text) => {
                crew.now += &text;
                self.count("write");
            }
            Step::Reply { text, written, .. } => {
                self.written += written;
                self.pieces = 0;
                crew.now.clear();
                crew.log.extend(Some(text.trim().to_string()).filter(|text| !text.is_empty()));
            }
            Step::Call { call, args, answer } => {
                self.phase = "act";
                let (title, what, _) = self.ext.card(&call.name, &args);
                crew.log.push(format!("{title} {}", what.lines().next().unwrap_or_default()));
                let _ = answer.send(hooks::call(&self.ext, &call, &args));
            }
            Step::Output(text) => {
                let lines: Vec<&str> = text.trim_end().lines().collect();
                crew.now = lines[lines.len().saturating_sub(3)..].join("\n");
            }
            Step::Result { done, seconds, answer } => {
                let _ = answer.send(hooks::result(&self.ext, &done, seconds));
                crew.now.clear();
                if let Some(line) = crew.log.last_mut() {
                    *line += &format!("  {} {}", if done.bad { '✗' } else { '✓' }, spent(seconds));
                    if done.bad && let Some(why) = done.text.trim().lines().last() {
                        *line += &format!("\n  {why}");
                    }
                }
            }
            Step::Steered(text) => {
                crew.log.push(tr!("you: {}", text));
            }
            Step::Circle { steps, times, again, same, answer } => drop(answer.send(hooks::circle(&self.ext, &steps, times, again, same))),
            Step::Finish { reply, running, answer } => drop(answer.send(hooks::finish(&self.ext, &reply, &running))),
            Step::Fold => {
                self.phase = "fold";
                crew.log.push(tr!("the memory is almost full, writes down what matters"));
            }
            Step::Folded { before, after, .. } => crew.log.push(tr!("the memory is folded: {}k tok before, {}k now", before / 1000, (after / 1000).max(1))),
            other => {
                self.crew = Some(crew);
                return self.step(other);
            }
        }
        while let Some(text) = self.ext.said() {
            crew.log.push(text);
        }
        let body = crew.body();
        self.crew = Some(crew);
        self.on_card(|card| card.body = body);
    }

    fn on_card(&mut self, change: impl FnOnce(&mut Card)) {
        let now = self.lively.then(|| self.now());
        if let Some(block) = self.blocks.iter_mut().rev().find(|b| b.card.as_ref().is_some_and(|card| card.state == State::Runs)) {
            let card = block.card.as_mut().unwrap();
            change(card);
            if card.state != State::Runs {
                block.ended = now;
            }
            block.forget();
        }
    }

    fn piece(&mut self, kind: Kind, phase: &'static str, text: String) {
        self.count(phase);
        if self.blocks.last().is_none_or(|last| !last.takes(kind)) {
            self.blocks.push(if kind == Kind::Think { Block::think(self.now(), self.counted.0, self.counted.1) } else { Block::new(kind, "") });
        }
        let last = self.blocks.last_mut().unwrap();
        if let Some(keep) = self.pace {
            last.paces(keep);
        }
        last.push(&text);
    }

    fn count(&mut self, phase: &'static str) {
        self.phase = phase;
        self.pieces += 1;
        let first = *self.first.get_or_insert_with(Instant::now);
        if first.elapsed().as_millis() > 300 {
            self.rate = self.pieces as f64 / first.elapsed().as_secs_f64();
        }
    }

    fn finish(&mut self, end: Result<bool, String>) {
        self.running = false;
        self.written += std::mem::take(&mut self.pieces);
        self.took = self.asked.elapsed();
        self.phase = match end {
            Ok(false) => "done",
            Ok(true) => "stop",
            Err(_) => "fail",
        };
        self.on_card(|card| {
            if card.state == State::Runs {
                card.state = State::Bad;
            }
        });
        let now = self.lively.then(|| self.now());
        if let Some(last) = self.blocks.last_mut().filter(|last| last.kind == Kind::Answer) {
            last.ended = now;
        }
        if let Err(why) = &end {
            self.blocks.push(Block::new(Kind::Fail, &why[..]));
        }
        self.snaps.end();
        self.ext.emit("settled", self.phase.into());
        self.says();
        let left = self.agent.unheard().join("\n\n");
        if left.is_empty() {
            if self.task && end == Ok(false) && self.drafting() {
                if self.agent.control().spec.lock().unwrap().ready(&self.project) {
                    let opened = self.desk.reader.borrow_mut().open(&["SPEC.md".into()], true);
                    if let Err(reason) = opened {
                        self.note(reason, true);
                    }
                } else {
                    self.note(tr!("SPEC.md still needs review. Continue the draft or use /cancel-spec."), true);
                    return;
                }
            }
            self.present(end == Ok(false));
            if self.task && end == Ok(false) && !self.desk.open && self.edit.is_empty() && self.model.quick.is_some() && let Some(ask) = self.ext.next_ask() {
                self.agent.order(Order::Next(ask));
            }
        } else if end == Ok(false) {
            self.ordinary(&left);
        } else {
            self.edit.put_first(&left);
        }
    }

    fn draw(&mut self) {
        self.dress();
        self.notice.take_if(|(.., at)| at.elapsed() >= NOTICE);
        let now = self.born.elapsed().as_secs_f64() * 1000.0;
        let active = self.running;
        let ext = &self.ext;
        ext.now(now);
        ext.tell("now", now);
        ext.tell("age", now);
        ext.tell("phase", self.phase);
        ext.tell("active", active);
        ext.tell("elapsed", if active { self.asked.elapsed() } else { self.took }.as_millis() as f64);
        self.activity.publish(ext, self.written, self.pieces);
        ext.tell("turn", self.turn);
        let waiting = self.agent.waiting();
        ext.tell("queued", waiting.len());
        ext.tell("rate", self.rate);
        ext.tell("context", self.context);
        ext.tell("limit", self.model.limit);
        ext.tell("back", self.back);
        ext.load(self.loading.as_ref());
        ext.tell("reading", self.desk.open);
        self.lively = ext.told::<String>("fx").is_some_and(|fx| fx == "full");
        self.pace = ext.told::<f64>("flow").filter(|&keep| self.lively && keep > 0.0);
        self.moves = false;
        self.seen.clear();
        if self.reads() {
            ext.place(None);
            self.screen.clear();
            let cursor = self.desk.reader.borrow_mut().draw(&mut self.screen);
            if active && self.notice.is_none() && self.screen.h > 1
                && cursor.is_none_or(|(_, y)| y < self.screen.h - 1) {
                let (h, w) = (self.screen.h, self.screen.w);
                self.screen.text(0, h - 1, &" ".repeat(w), Style::new(self.theme.text));
                ext.draw("status", &mut self.screen, h as isize - 1, 1, h);
            }
            if let Some((text, bad, _)) = &self.notice {
                let (low, room) = (self.screen.h - 1, self.screen.w);
                self.screen.text(0, low, &format!(" {text:room$}"), Style::new(if *bad { self.theme.fail } else { self.theme.code }));
            }
            self.screen.cursor = cursor.unwrap_or_default();
            return self.put_out(cursor.is_none());
        }

        let (screen, theme) = (&mut self.screen, &self.theme);
        let (w, h) = (screen.w, screen.h);
        screen.clear();
        let rows = self.edit.rows(w.saturating_sub(4).max(1));
        let field = rows.len().min(FIELD).min(h.saturating_sub(4)).max(1);
        let low = h.saturating_sub(field + 4);
        let ask = match (&mut self.question, &self.menu) {
            (Some(question), _) => {
                let rows = question.rows(w, theme);
                if question.free {
                    if question.shown.is_none() {
                        question.shown = Some((w, h));
                        question.asked = Instant::now();
                    }
                    rows
                } else if w < 12 || rows.len() > low {
                    question.shown = None;
                    question.at = None;
                    let warning = tr!("Resize window or Esc to cancel");
                    vec![warning.chars().map(|ch| (ch, Style::new(theme.fail).bold())).collect()]
                } else {
                    if question.shown.replace((w, h)) != Some((w, h)) {
                        question.asked = Instant::now();
                        question.at = None;
                    }
                    rows
                }
            }
            (_, Some(menu)) => menu.rows(w, theme),
            _ if !waiting.is_empty() => {
                let said = waiting.iter().enumerate().skip(waiting.len().saturating_sub(4)).map(|(i, word)| {
                    let to = self.whom.as_ref().map(|role| format!("{} ← ", if word.main { tr!("agent") } else { role.clone() })).unwrap_or_default();
                    [(format!(" alt+{}  ", i + 1), theme.think), (to, theme.accent), (word.text.replace('\n', " "), theme.text)]
                });
                let hint = if self.agent.control().hurried() { tr!("the agent lets go of its step…") } else { tr!("Enter again: say it right now · ↑ takes the last one back") };
                said.chain([[(" ".into(), theme.dim), (hint, theme.dim), (String::new(), theme.dim)]])
                    .map(|parts| parts.iter().flat_map(|(text, color)| text.chars().map(|ch| (ch, Style::new(*color)))).take(w.saturating_sub(1)).collect())
                    .collect()
            }
            _ => self.steps.iter().enumerate().map(|(i, step)| {
                let mark = format!(" alt+{}  ", i + 1);
                let row = mark.chars().map(|ch| (ch, Style::new(theme.think))).chain(step.chars().map(|ch| (ch, Style::new(theme.dim))));
                row.take(w.saturating_sub(1)).collect()
            }).collect(),
        };
        // The conversation, a question, the status, a line, the field, a line, the footer.
        let view = low.saturating_sub(ask.len());
        self.view = view;
        for (y, row) in ask.iter().enumerate() {
            let mut x = 0;
            for &(ch, style) in row {
                x += screen.put(x, view + y, ch, style);
            }
        }

        if let Some((last, others)) = self.blocks.split_last_mut() {
            last.grows(active);
            last.flows(active);
            others.iter_mut().for_each(|block| block.flows(false));
        }
        let head = ext.height("header", w) + 1;
        let total = head + self.blocks.iter_mut().map(|b| b.height(w, theme, &self.look, now)).sum::<usize>();
        let bottom = total.saturating_sub(view);
        if let Some((i, y)) = self.hold.filter(|&(i, _)| i < self.blocks.len()) {
            let at = head + self.blocks[..i].iter_mut().map(|b| b.height(w, theme, &self.look, now)).sum::<usize>();
            let rows = self.blocks[i].height(w, theme, &self.look, now);
            let top = (at as isize - y.max(1 - rows as isize)).clamp(0, bottom as isize) as usize;
            (self.back, self.history.bottom) = (bottom - top, bottom);
            if !self.blocks[i].moves() {
                self.hold = None;
            }
        }
        let top = self.history.layout(self.back, bottom);
        self.back = self.history.bottom - top;
        if top < head {
            ext.draw("header", screen, -(top as isize), head - 1, view);
        }
        let mut at = head;
        let (mut pen, mut marks) = (None, Vec::<Mark>::new());
        self.letters.clear();
        for (i, block) in self.blocks.iter_mut().enumerate() {
            if block.kind == Kind::User {
                self.history.prompts.push(at);
            }
            let rows = block.height(w, theme, &self.look, now);
            self.moves |= block.moves();
            if at + rows > top && at < top + view {
                let y = at as isize - top as isize;
                block.draw(screen, theme, &self.look, top.saturating_sub(at), at.saturating_sub(top), view, now);
                pen = block.fresh(y, (w, view), now, &mut self.letters).or(pen);
                block.marks(y, now, &mut marks);
                self.seen.push((i, y));
            } else {
                block.hide();
            }
            at += rows;
        }
        screen.over(|screen| ext.overlay(screen, view, &self.letters, pen, &marks));

        ext.draw("status", screen, low as isize, 1, h);
        let rule = Style::new(theme.rule);
        for x in 0..w {
            screen.put(x, low + 1, '─', rule);
            screen.put(x, low + 2 + field, '─', rule);
        }
        ext.draw("rule", screen, low as isize + 1, 1, h);
        if let Some((text, bad, _)) = &self.notice {
            screen.text(3, low + 1, &format!(" {text} "), Style::new(if *bad { theme.fail } else { theme.code }));
        } else if let Some(role) = self.whom.as_ref().filter(|_| active) {
            let (now, other) = if self.direct { (tr!("agent"), role.clone()) } else { (role.clone(), tr!("agent")) };
            screen.text(3, low + 1, &format!(" {} ", tr!("to: {} · Tab: {}", now, other)), Style::new(theme.accent));
        }
        let (row, column) = self.edit.cursor(&rows);
        let from = (row + 1).saturating_sub(field);
        for (i, &range) in rows.iter().skip(from).take(field).enumerate() {
            let mut x = 2;
            for &ch in self.edit.slice(range) {
                x += screen.put(x, low + 2 + i, ch, Style::new(theme.text));
            }
        }
        if self.edit.is_empty() {
            let hint = match &self.question {
                None => match &self.whom {
                    Some(role) if !self.direct => tr!("say something to {}", role),
                    _ if active && self.task => tr!("say something to the agent"),
                    _ => tr!("describe the task"),
                },
                Some(question) if question.free && question.options.is_empty() => tr!("Type your changes, Enter to send, Esc to cancel"),
                Some(question) if question.free => tr!("↑↓ Enter or 1–{} to choose, or write your own answer, Esc to cancel", question.options.len()),
                Some(question) if question.shown.is_none() => tr!("Esc to cancel"),
                Some(question) => tr!("↑↓ Enter or 1–{} to choose, Esc to cancel", question.options.len()),
            };
            screen.text(2, low + 2, &hint, Style::new(theme.dim));
        }
        screen.cursor = ((2 + column).min(w - 1), (low + 2 + row - from).min(h - 1));
        ext.draw("footer", screen, low as isize + 3 + field as isize, 1, h);
        let (asks, menu) = (self.question.is_some(), self.menu.is_some());
        ext.place(Some(&[
            ("view", view), ("low", low), ("field", field), ("x", screen.cursor.0), ("y", screen.cursor.1), ("length", self.edit.len()),
            ("question", asks as usize), ("menu", (menu && !asks) as usize),
        ]));
        self.put_out(false);
    }

    /// What lies over everything, and off it goes. `bare` means that nobody writes anything.
    fn put_out(&mut self, bare: bool) {
        let reading = self.reads();
        let (screen, ext) = (&mut self.screen, &self.ext);
        // Suspend the show without calling its frame or key handler. A
        // normal answer resumes it, while Esc leaves the stopped task visible.
        screen.bare = self.question.is_none() && !reading && ext.show(screen);
        if !screen.bare {
            let h = screen.h;
            screen.over(|screen| ext.draw("screen", screen, 0, h, h));
        }
        if screen.bare && let Some((.., at)) = &mut self.notice {
            // Nobody can read it yet.
            *at = Instant::now();
        }
        screen.bare |= bare;
        if let Some(title) = ext.title().filter(|title| *title != self.title) {
            term::title(&title);
            self.title = title;
        }
        let now = self.born.elapsed().as_secs_f64() * 1000.0;
        self.moves |= self.palette.draw(screen, self.lively, now, term::paint);
        let h = screen.h;
        ext.draw("last", screen, 0, h, h);
        screen.highlight(reading);
        term::write(screen.frame());
        if let (Some(pressed), Some(trace)) = (self.pressed.take(), &mut self.trace) {
            let _ = writeln!(trace, "{:.3}", pressed.elapsed().as_secs_f64() * 1000.0);
        }
        while let Some(text) = self.ext.report() {
            self.note(text, true);
        }
    }
}
