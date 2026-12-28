//! Reads a markdown document in the terminal and, with one key, in the browser. The user writes notes, an agent answers them.
//! The crate knows neither the agent nor the terminal, and it never writes a file: it gives orders, and whoever owns it carries them out.
//! With no document open there is no thread, no socket and no engine.
mod compare;
mod doc;
mod draw;
mod field;
mod fixes;
mod html;
mod list;
mod look;
mod lzma;
mod page;
mod qjs;
mod rows;
mod screen;
mod serve;
mod talk;
mod web;
mod wiki;
mod words;

pub use look::{BOLD, COLORS, ITALIC, Ink, KEYS, Look, NONE, SIGNS, SIZES, STRIKE, UNDERLINE};
pub use page::{Saved, SavedNote, Turn};
pub use rows::{Answer, Cell, Row, layout};
pub use screen::Paper;
pub use talk::{Left, letter};
pub use words::{Tr, fill};

use page::{Note, Page, State, Stop};
use std::collections::{HashMap, HashSet};
use std::ops::Range;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Condvar, Mutex};
use std::time::{Duration, Instant, SystemTime};

/// Called from other threads when `poll` has something to do. It must not block.
pub type Wake = Arc<dyn Fn() + Send + Sync>;

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Code {
    Char(char),
    Enter,
    Esc,
    Back,
    Delete,
    Tab,
    Left,
    Right,
    Up,
    Down,
    Home,
    End,
    PageUp,
    PageDown,
}

#[derive(Clone, Copy, PartialEq, Debug)]
pub struct Key {
    pub code: Code,
    pub ctrl: bool,
    pub alt: bool,
    pub shift: bool,
    /// More keys are waiting already, so this is a paste.
    pub more: bool,
    /// The virtual key code of Windows, 0 if unknown. With it the letters work in every layout.
    pub vk: u16,
}

impl Key {
    pub fn new(code: Code) -> Key {
        Key { code, ctrl: false, alt: false, shift: false, more: false, vk: 0 }
    }

    /// The small Latin letter or the sign on this key, whatever the layout.
    fn letter(&self) -> char {
        let Code::Char(c) = self.code else { return '\0' };
        if c == '?' || c == '/' {
            return c;
        }
        match self.vk {
            0x41..=0x5a => return (self.vk as u8 + 32) as char,
            0xbf => return if self.shift { '?' } else { '/' },
            _ => {}
        }
        latin(c.to_lowercase().next().unwrap_or(c))
    }
}

/// What the key of a Russian letter gives in the Latin layout.
fn latin(c: char) -> char {
    "йцукенгшщзфывапролдячсмить.,".chars().position(|r| r == c).map_or(c, |i| b"qwertyuiopasdfghjklzxcvbnm/?"[i] as char)
}

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Mouse {
    Press { x: usize, y: usize },
    Drag { x: usize, y: usize },
    Release { x: usize, y: usize },
    /// Rows, down is positive.
    Wheel(i32),
}

enum Exit {
    Close,
    Revise,
    Accept,
}

/// What the owner of the reader has to do.
#[derive(Clone, PartialEq, Debug)]
pub enum Order {
    /// The agent has to stop its work on the note. Then comes `step(End { ok: false })`.
    Stop,
    /// Only http, https and mailto, and the page of the reader.
    Browse { url: String },
    Edit { path: PathBuf, line: u32 },
    /// Put `text` in the place of these lines, if they still are `seen`: see `revert`.
    Revert { path: PathBuf, lines: Range<u32>, seen: String, text: String },
    /// The reader is closed. `letter(&left, accepted)` is the message for the agent.
    Close { left: Left, accepted: bool },
}

/// What happens to the note that `next` has given out.
#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Step<'a> {
    /// The model begins a new message. Only the last one is the answer.
    Turn,
    /// The name of a tool.
    Act(&'a str),
    /// A piece of the message.
    Text(&'a str),
    End { ok: bool },
}

struct Watched {
    path: PathBuf,
    known: Option<(SystemTime, u64)>,
    /// A new stamp that has been seen once. The file may still be half written.
    fresh: Option<(SystemTime, u64)>,
}

#[derive(Default)]
struct Files {
    list: Mutex<(Vec<Watched>, bool)>,
    end: Condvar,
    news: AtomicBool,
}

/// All threads begin here, so the program has the code for it once.
fn thread(name: &str, stack: usize, run: impl FnOnce() + Send + 'static) -> std::io::Result<()> {
    let run: Box<dyn FnOnce() + Send> = Box::new(run);
    std::thread::Builder::new().name(name.into()).stack_size(stack).spawn(run).map(drop)
}

struct Watch(Arc<Files>);

impl Drop for Watch {
    fn drop(&mut self) {
        self.0.list.lock().unwrap().1 = true;
        self.0.end.notify_one();
    }
}

fn stamp(path: &Path) -> Option<(SystemTime, u64)> {
    std::fs::metadata(path).ok().map(|m| (m.modified().unwrap_or(SystemTime::UNIX_EPOCH), m.len()))
}

impl Watch {
    fn new(wake: Wake) -> Watch {
        let files = Arc::new(Files::default());
        let own = files.clone();
        let _ = thread("files", 64 << 10, move || {
            let mut list = own.list.lock().unwrap();
            loop {
                list = own.end.wait_timeout(list, Duration::from_millis(150)).unwrap().0;
                if list.1 {
                    return;
                }
                let mut news = vec![];
                for f in &mut list.0 {
                    let now = stamp(&f.path);
                    if now.is_none() || now == f.known {
                        f.fresh = None;
                    } else if now == f.fresh {
                        f.known = now;
                        news.push(f.path.clone());
                    } else {
                        f.fresh = now;
                    }
                }
                if !news.is_empty() {
                    drop(list);
                    // The scanner of Windows can hold the first reader of a new file for 100 ms and more. Better here than in front of the user.
                    news.iter().for_each(|path| drop(std::fs::read(path)));
                    own.news.store(true, Ordering::SeqCst);
                    wake();
                    list = own.list.lock().unwrap();
                }
            }
        });
        Watch(files)
    }

    fn add(&self, path: &Path) {
        self.0.list.lock().unwrap().0.push(Watched { path: path.to_path_buf(), known: stamp(path), fresh: None });
    }

    fn remove(&self, path: &Path) {
        self.0.list.lock().unwrap().0.retain(|w| w.path != path);
    }
}

pub struct Reader {
    root: PathBuf,
    look: Look,
    wake: Wake,
    private: bool,
    pages: Vec<Page>,
    now: usize,
    back: Vec<(PathBuf, usize, i64)>,
    /// Closed documents: their notes, and the text as the user has seen it last.
    shelf: Vec<(Saved, String)>,
    /// All documents that can be opened by their names.
    wiki: wiki::Wiki,
    /// The last search in all of them.
    hunt: Option<wiki::Hunt>,
    visits: u32,
    id: u32,
    /// The agent knows the rules already.
    told: bool,
    running: Option<u32>,
    orders: Vec<Order>,
    unsaved: bool,
    /// The files are new, but the user is writing.
    late: bool,
    said: Option<(String, Instant)>,
    visited: HashSet<u32>,
    artist: Option<draw::Artist>,
    watch: Option<Watch>,
    web: Option<web::Web>,
    ui: screen::Ui,
}

/// Closed documents that are remembered with their text.
const SHELF: usize = 12;
/// Closed documents whose place is known.
const KNOWN: usize = 500;
/// Documents that stay open. Beyond it those go to the shelf that were only read.
const PAGES: usize = 24;
/// What the agent may say in one go. Each remark stands in the text, more of them would hide it.
const REMARKS: usize = 7;
const SAYING: Duration = Duration::from_secs(5);

impl Reader {
    /// `root` is the folder of the agent: files are named from there.
    pub fn new(root: PathBuf, look: Look, wake: Wake) -> Reader {
        Reader {
            root,
            look,
            wake,
            private: false,
            pages: vec![],
            now: 0,
            back: vec![],
            shelf: vec![],
            wiki: Default::default(),
            hunt: None,
            visits: 0,
            id: 0,
            told: false,
            running: None,
            orders: vec![],
            unsaved: false,
            late: false,
            said: None,
            visited: HashSet::new(),
            artist: None,
            watch: None,
            web: None,
            ui: Default::default(),
        }
    }

    pub fn is_open(&self) -> bool {
        !self.pages.is_empty()
    }

    /// All documents of the project, from its folder or with whole paths. They stand in a list, the user can open and search
    /// them. It can be called again at any time. The titles are read in a thread while the reader is open, nothing else.
    pub fn corpus(&mut self, files: Vec<PathBuf>) {
        self.wiki.set(&self.root, files);
        for page in &self.pages {
            self.wiki.learn(&self.root, page);
        }
        if self.is_open() {
            self.wiki.scan(self.wake.clone());
            self.relink();
            self.publish();
        }
    }

    /// `shown`: the agent has made it and wants to hear what the user thinks, so it can be accepted.
    /// Documents that are open already stay with all their notes.
    pub fn open(&mut self, files: &[PathBuf], shown: bool) -> Result<(), String> {
        let texts: Vec<(PathBuf, String)> = files.iter().map(|f| {
            let path = self.root.join(f);
            page::read(&path, &self.look).map(|text| (path, text))
        }).collect::<Result<_, _>>()?;
        if texts.is_empty() {
            return Err(self.look.t("Nothing to open").into());
        }
        let new = !self.is_open();
        if new {
            (self.told, self.running, self.now) = (false, None, 0);
            self.ui = Default::default();
            self.artist = Some(draw::Artist::new(self.wake.clone()));
            self.watch = Some(Watch::new(self.wake.clone()));
        }
        self.stale();
        let mut first = None;
        for (path, text) in texts {
            let at = self.page(path, text);
            self.pages[at].shown |= shown;
            first.get_or_insert(at);
        }
        if new {
            self.wiki.scan(self.wake.clone());
            self.now = first.unwrap_or(0);
            self.turned();
        } else if self.ui.field.is_none() {
            // Whoever is writing goes on, the new document waits in the list.
            self.turn(first.unwrap_or(0));
        }
        self.publish();
        Ok(())
    }

    /// Goes to an open document and remembers the place in this one.
    fn turn(&mut self, at: usize) {
        self.stale();
        if at != self.now {
            self.leave();
            self.now = at;
        }
        self.turned();
    }

    fn leave(&mut self) {
        let page = &self.pages[self.now];
        self.back.push((page.path.clone(), page.at, page.top));
        let old = self.back.len().saturating_sub(100);
        self.back.drain(..old);
    }

    /// Another document is in front.
    fn turned(&mut self) {
        self.visits += 1;
        self.pages[self.now].visit = self.visits;
        while self.pages.len() > PAGES {
            let idle = |p: &(usize, &Page)| p.0 != self.now && !p.1.shown && p.1.notes.is_empty() && p.1.old().is_none();
            let Some((at, _)) = self.pages.iter().enumerate().filter(idle).min_by_key(|p| p.1.visit) else { break };
            let page = self.pages.remove(at);
            self.now -= (at < self.now) as usize;
            if let Some(watch) = &self.watch {
                watch.remove(&page.path);
            }
            self.shelve(page);
        }
        let name = talk::name(&self.root, &self.pages[self.now].path);
        self.wiki.unfold(&name);
        self.ui.turn();
        self.relink();
        self.appear();
    }

    fn shelve(&mut self, page: Page) {
        self.shelf.push((page.saved(), page.source));
        // One with notes is worth more than one that was only read.
        let full = |s: &&(Saved, String)| !s.1.is_empty();
        if self.shelf.iter().filter(full).count() > SHELF {
            let first = |plain: bool| self.shelf.iter().position(|s| !s.1.is_empty() && (!plain || s.0.notes.is_empty()));
            if let Some(at) = first(true).or_else(|| first(false)) {
                self.shelf[at].1 = String::new();
            }
        }
        if self.shelf.len() > KNOWN {
            let at = self.shelf.iter().position(|s| s.0.notes.is_empty()).unwrap_or(0);
            self.shelf.remove(at);
        }
    }

    /// The line at the end with the documents that link to this one.
    fn relink(&mut self) {
        let linked = self.wiki.linking(self.pages[self.now].key);
        if linked != self.pages[self.now].linked {
            self.stale();
            self.pages[self.now].link(linked);
            self.ui.measure();
        }
    }

    /// Opens a document of the list, or goes to it.
    fn visit(&mut self, path: &Path) -> bool {
        let key = wiki::key(path);
        let at = match self.pages.iter().position(|p| p.key == key) {
            Some(at) => at,
            None => match page::read(path, &self.look) {
                Ok(text) => self.page(path.to_path_buf(), text),
                Err(why) => {
                    self.say(why);
                    return false;
                }
            },
        };
        self.turn(at);
        true
    }

    fn page(&mut self, path: PathBuf, text: String) -> usize {
        // One file can have several names, the list knows the best one.
        let real = path.canonicalize().map_or(0, |p| wiki::key(&p));
        let path = self.wiki.at(real).map_or_else(|| wiki::clean(&path), |i| self.wiki.docs[i].path.clone());
        let key = wiki::key(&path);
        if let Some(at) = self.pages.iter().position(|p| p.key == key || p.real == real) {
            self.pages[at].load(text);
            return at;
        }
        let known = self.shelf.iter().position(|s| [key, real].contains(&wiki::key(&s.0.path))).map(|i| self.shelf.remove(i));
        if let Some(watch) = &self.watch {
            watch.add(&path);
        }
        let (saved, first) = known.map_or((None, None), |(saved, first)| (Some(saved), Some(first).filter(|f| !f.is_empty())));
        let mut page = Page::new(path, text, first);
        if let Some(saved) = saved {
            page.take(&saved, &mut self.id);
        }
        (page.real, page.visit) = (real, self.visits);
        self.wiki.learn(&self.root, &page);
        self.pages.push(page);
        self.pages.len() - 1
    }

    /// Colors, sizes, signs and keys are new.
    pub fn look(&mut self, look: Look) {
        self.stale();
        self.look = look;
        self.ui.forget();
        self.publish();
    }

    /// In a private chat no browser opens, because it would remember the document. There is nothing to save either.
    pub fn private(&mut self, on: bool) {
        self.private = on;
    }

    /// Draw again after this time, though nothing has happened.
    pub fn wait(&self) -> Option<Duration> {
        let soon = self.said.as_ref().map(|s| SAYING.saturating_sub(s.1.elapsed()));
        let clock = self.running.filter(|_| self.is_open()).map(|_| Duration::from_secs(1));
        soon.into_iter().chain(clock).min()
    }

    /// After `wake`: the files, the page in the browser or a diagram have news.
    pub fn poll(&mut self) -> Vec<Order> {
        if self.watch.as_ref().is_some_and(|w| w.0.news.swap(false, Ordering::SeqCst)) {
            self.reload();
        }
        if self.wiki.news() && self.is_open() {
            self.relink();
        }
        self.guests();
        self.pictures();
        self.publish();
        std::mem::take(&mut self.orders)
    }

    /// Reads the files again. The reader notices changes by itself after some 0.3 s; after a tool has written a file this is faster.
    pub fn reload(&mut self) {
        if self.ui.field.is_some() {
            self.late = true;
            return;
        }
        self.late = false;
        self.stale();
        for page in &mut self.pages {
            // An empty file is one that is being written.
            if let Ok(text) = page::read(&page.path, &self.look)
                && (!text.is_empty() || page.source.is_empty())
                && page.load(text)
            {
                self.ui.forget();
                self.unsaved |= !page.notes.is_empty();
                self.wiki.learn(&self.root, page);
            }
        }
        if self.is_open() {
            self.relink();
        }
        self.publish();
    }

    /// A thread still reads titles or searches.
    #[doc(hidden)]
    pub fn busy(&self) -> bool {
        self.wiki.busy() || self.hunt.as_ref().is_some_and(|h| h.busy())
    }

    // ------------------------------------------------------------ the agent

    /// The next note for an agent that has nothing to do. All steps until `End` belong to it.
    pub fn next(&mut self) -> Option<String> {
        if self.running.is_some() {
            return None;
        }
        let (at, id) = self.pages.iter().enumerate().flat_map(|(i, p)| p.notes.iter().map(move |n| (i, n))).filter(|(_, n)| n.state == State::Waiting).min_by_key(|(_, n)| n.since).map(|(i, n)| (i, n.id))?;
        let page = &self.pages[at];
        let note = page.notes.iter().find(|n| n.id == id)?;
        let place = talk::place(&talk::name(&self.root, &page.path), page, note);
        let text = own_words(note);
        let message = if self.told { talk::next(&place, &text) } else { talk::first(&place, &text) };
        self.told = true;
        self.running = Some(id);
        self.stale();
        let note = self.pages[at].note(id)?;
        (note.state, note.since) = (State::Running, Some(Instant::now()));
        note.doing = self.look.t("is thinking").into();
        note.partial.clear();
        self.publish();
        Some(message)
    }

    pub fn step(&mut self, step: Step) {
        let Some(id) = self.running else { return };
        self.stale();
        let here = self.pages.get(self.now).and_then(Page::here);
        let now = self.now;
        let Some((at, note)) = self.pages.iter_mut().enumerate().find_map(|(i, p)| p.note(id).map(|n| (i, n))) else {
            if let Step::End { .. } = step {
                self.running = None;
            }
            return;
        };
        match step {
            Step::Turn => {
                note.partial.clear();
                note.doing = self.look.t("is thinking").into();
            }
            Step::Act(tool) => note.doing = doing(tool, &self.look),
            Step::Text(piece) => {
                note.doing = self.look.t("is answering").into();
                note.partial.push_str(piece);
            }
            Step::End { ok } => {
                self.running = None;
                let said = std::mem::take(&mut note.partial);
                note.since = None;
                note.state = if ok { State::Done } else { State::Stopped };
                if ok {
                    note.read = at == now && here == Some(note.block);
                    note.options.clear();
                    note.turns.push(Turn { own: false, text: if said.trim().is_empty() { self.look.t("Done.").into() } else { said.trim().to_string() } });
                }
                self.unsaved = true;
            }
        }
        self.publish();
    }

    /// Words of the agent next to a place of an open document, with up to four short answers to choose from.
    /// False if there is no such place or there are too many remarks already.
    pub fn remark(&mut self, quote: &str, text: &str, options: &[String]) -> bool {
        let found = (0..self.pages.len()).map(|i| (self.now + i) % self.pages.len()).find_map(|i| self.pages[i].find(quote).map(|f| (i, f)));
        let Some((at, (block, from, to))) = found else { return false };
        let page = &self.pages[at];
        if page.notes.iter().any(|n| n.block == block && n.turns.first().is_some_and(|t| !t.own && t.text == text)) {
            return true;
        }
        if text.trim().is_empty() || page.notes.iter().filter(|n| n.asks()).count() >= REMARKS {
            return false;
        }
        self.stale();
        let id = self.add(at, block, from, to, false);
        let note = self.pages[at].note(id).unwrap();
        note.state = State::Asked;
        note.turns.push(Turn { own: false, text: text.trim().to_string() });
        note.options = options.iter().filter(|o| !o.trim().is_empty()).take(4).map(|o| o.trim().to_string()).collect();
        self.unsaved = true;
        self.publish();
        true
    }

    // ------------------------------------------------------------ notes, for the keys and for the page

    fn add(&mut self, page: usize, block: u32, from: u32, to: u32, whole: bool) -> u32 {
        self.id += 1;
        let quote = self.pages[page].doc.blocks[block as usize].text[from as usize..to as usize].to_string();
        self.pages[page].notes.push(Note {
            id: self.id,
            block,
            from,
            to,
            quote,
            gone: false,
            whole,
            turns: vec![],
            options: vec![],
            state: State::Kept,
            draft: String::new(),
            partial: String::new(),
            doing: String::new(),
            since: None,
            read: true,
            card: false,
        });
        self.id
    }

    fn find(&mut self, id: u32) -> Option<&mut Note> {
        self.pages.iter_mut().find_map(|p| p.note(id))
    }

    /// The text of a note: it goes out now or is kept until the document closes. Without any words there is no note.
    fn write(&mut self, id: u32, text: &str, send: bool) {
        let running = self.running == Some(id);
        let Some(note) = self.find(id) else { return };
        let text = text.trim();
        if send && !text.is_empty() && !running {
            note.draft.clear();
            note.turns.push(Turn { own: true, text: text.to_string() });
            (note.state, note.since, note.read) = (State::Waiting, Some(Instant::now()), true);
        } else {
            note.draft = text.to_string();
        }
        if note.turns.is_empty() && note.draft.is_empty() {
            self.pages.iter_mut().for_each(|p| p.notes.retain(|n| n.id != id));
        }
        self.unsaved = true;
    }

    /// One of the ready answers, from 0.
    fn pick(&mut self, id: u32, option: usize) -> bool {
        let Some(text) = self.find(id).filter(|n| n.asks()).and_then(|n| n.options.get(option).cloned()) else { return false };
        self.write(id, &text, true);
        true
    }

    fn discard(&mut self, id: u32) {
        if self.running == Some(id) {
            return self.say(self.look.t("The agent is working on this note. Stop it first."));
        }
        self.pages.iter_mut().for_each(|p| p.notes.retain(|n| n.id != id));
        self.unsaved = true;
    }

    fn halt(&mut self) {
        if self.running.is_some() {
            self.orders.push(Order::Stop);
        }
    }

    fn undo(&mut self, page: usize, stop: Stop) {
        if let Some((lines, seen, text)) = self.pages[page].undo(stop) {
            self.orders.push(Order::Revert { path: self.pages[page].path.clone(), lines, seen, text });
        }
    }

    fn say(&mut self, text: impl Into<String>) {
        self.said = Some((text.into(), Instant::now()));
    }

    // ------------------------------------------------------------ files and links

    /// A link of the document: a place in it, another document, a file for the editor or an address for the browser.
    fn follow(&mut self, url: &str) {
        if html::outside(url) {
            return self.orders.push(Order::Browse { url: url.to_string() });
        }
        let (file, anchor) = url.split_once('#').unwrap_or((url, ""));
        let (file, anchor) = (decode(file.split('?').next().unwrap_or("")), decode(anchor));
        let mut at = self.now;
        if !file.is_empty() {
            let Some(path) = self.beside(&file) else { return self.say(self.look.put("Cannot open this link: {}", &[&url])) };
            if !path.is_file() {
                return self.say(self.look.put("No file {}", &[&file]));
            }
            if !page::readable(&path) {
                let line = anchor.trim_start_matches(['L', 'l']).split('-').next().and_then(|n| n.parse().ok()).unwrap_or(1);
                return self.orders.push(Order::Edit { path, line });
            }
            match page::read(&path, &self.look) {
                Ok(text) => {
                    self.stale();
                    at = self.page(path, text);
                }
                Err(why) => return self.say(why),
            }
        }
        if at == self.now {
            self.leave();
        } else {
            self.turn(at);
        }
        if !anchor.is_empty() {
            match self.pages[self.now].doc.anchor(&anchor) {
                Some(n) => {
                    let page = &mut self.pages[self.now];
                    page.at = page.stop(Stop::Block(n as u32));
                    self.top();
                }
                None => self.say(self.look.put("No section “{}”", &[&anchor])),
            }
        }
    }

    fn go_back(&mut self) {
        let Some((path, at, top)) = self.back.pop() else { return self.say(self.look.t("Nowhere to go back to")) };
        let rest = self.back.len();
        if self.visit(&path) {
            self.back.truncate(rest);
            self.ui.turn();
            let page = &mut self.pages[self.now];
            (page.at, page.top) = (at.min(page.stops.len() - 1), top);
        }
    }

    /// A file that a document names, from its own folder. Never one on another machine.
    fn beside(&self, name: &str) -> Option<PathBuf> {
        let name = name.replace('\\', "/");
        let drive = name.as_bytes().get(1) == Some(&b':') && cfg!(windows);
        if name.starts_with("//") || name.contains('\0') || name.find(':').is_some_and(|at| at != 1 || !drive) || drive && name[2..].contains(':') {
            return None;
        }
        let path = self.pages[self.now].path.parent()?.join(name.as_str());
        let real = path.canonicalize().map(|p| p.to_string_lossy().into_owned());
        // A link in the folder may lead to another machine as well.
        if real.is_ok_and(|r| r.starts_with(r"\\?\UNC\") || r.starts_with(r"\\.\")) { None } else { Some(path) }
    }

    fn browse(&mut self) {
        if self.private {
            return self.say(self.look.t("A private chat opens no browser: it would remember the document"));
        }
        if self.web.is_none() {
            match serve::start(self.wake.clone(), self.look.tr()) {
                Ok(server) => self.web = Some(web::Web::new(server)),
                Err(e) => return self.say(self.look.put("The page did not open: {}", &[&e])),
            }
        }
        let url = self.web.as_ref().unwrap().url();
        self.orders.push(Order::Browse { url });
    }

    // ------------------------------------------------------------ the end

    /// Closes the reader as Esc does. The last of the orders is `Close`.
    pub fn close(&mut self) -> Vec<Order> {
        self.end(Exit::Close);
        std::mem::take(&mut self.orders)
    }

    fn end(&mut self, exit: Exit) {
        if !self.is_open() {
            return;
        }
        let accepted = matches!(exit, Exit::Accept);
        let mut left = Left::default();
        if matches!(exit, Exit::Revise) {
            let page = &self.pages[self.now];
            left.revision = Some((page.path.clone(), page.shown));
        }
        let any = self.pages.iter().any(|p| p.shown);
        for (i, page) in self.pages.iter_mut().enumerate() {
            let name = talk::name(&self.root, &page.path);
            let mut open = false;
            for at in 0..page.notes.len() {
                let note = &page.notes[at];
                if !note.open() {
                    continue;
                }
                open = true;
                let own = if note.draft.is_empty() || matches!(note.state, State::Waiting | State::Stopped) { own_words(note) } else { String::new() };
                let text = [own.as_str(), note.draft.as_str()].iter().filter(|t| !t.is_empty()).copied().collect::<Vec<_>>().join("\n\n");
                left.notes.push((talk::place(&name, page, note), text));
                let note = &mut page.notes[at];
                note.state = State::Sent;
                let draft = std::mem::take(&mut note.draft);
                if !draft.is_empty() {
                    note.turns.push(Turn { own: true, text: draft });
                }
            }
            if open || if any { page.shown } else { i == self.now } {
                left.files.push(name);
            }
        }
        if let Some(web) = &mut self.web {
            web.end();
        }
        (self.web, self.watch, self.artist, self.hunt) = (None, None, None, None);
        for page in std::mem::take(&mut self.pages) {
            self.shelve(page);
        }
        self.wiki.rest();
        self.back.clear();
        self.visited.clear();
        self.ui = Default::default();
        (self.running, self.late, self.said, self.unsaved) = (None, false, None, true);
        self.orders.push(Order::Close { left, accepted });
    }

    // ------------------------------------------------------------ for another day

    /// The notes, the kept ones and the places of all documents of this session, as plain data. Nothing in a private chat.
    pub fn state(&mut self) -> Vec<Saved> {
        self.unsaved = false;
        if self.private {
            return vec![];
        }
        let late = self.shelf.len().saturating_sub(SHELF);
        let closed = self.shelf.iter().enumerate().filter(|(i, s)| *i >= late || !s.0.notes.is_empty()).map(|(_, s)| s.0.clone());
        self.pages.iter().map(Page::saved).chain(closed).filter(|s| !s.notes.is_empty() || s.line > 1).collect()
    }

    /// The notes have changed since the last `state`.
    pub fn unsaved(&self) -> bool {
        self.unsaved && !self.private
    }

    /// Takes back what `state` gave. The notes appear when their documents open.
    pub fn restore(&mut self, state: Vec<Saved>) {
        for saved in state {
            if let Some(page) = self.pages.iter_mut().find(|p| p.path == saved.path) {
                page.take(&saved, &mut self.id);
            } else {
                self.shelf.retain(|s| s.0.path != saved.path);
                self.shelf.push((saved, String::new()));
            }
        }
        self.stale();
        self.publish();
    }
}

/// What the user has said last and the agent has not answered.
fn own_words(note: &Note) -> String {
    let from = note.turns.iter().rposition(|t| !t.own).map_or(0, |i| i + 1);
    note.turns[from..].iter().map(|t| t.text.as_str()).collect::<Vec<_>>().join("\n\n")
}

fn doing(tool: &str, look: &Look) -> String {
    let words = match tool {
        "read" => look.t("is reading"),
        "edit" => look.t("is editing"),
        "write" => look.t("is writing"),
        "bash" | "shell" | "powershell" => look.t("is running a command"),
        "grep" | "find" | "search" => look.t("is searching"),
        "ls" => look.t("is looking into a folder"),
        "" => look.t("is thinking"),
        other => return look.put("is using {}", &[&other]),
    };
    words.into()
}

fn decode(url: &str) -> String {
    let raw = url.as_bytes();
    let mut out = Vec::with_capacity(raw.len());
    let mut at = 0;
    while at < raw.len() {
        let code = (raw[at] == b'%').then(|| url.get(at + 1..at + 3).and_then(|h| u8::from_str_radix(h, 16).ok())).flatten();
        out.push(code.unwrap_or(raw[at]));
        at += if code.is_some() { 3 } else { 1 };
    }
    String::from_utf8(out).unwrap_or_else(|_| url.to_string())
}

/// The kind of a picture that lies on this machine.
fn image(url: &str) -> Option<&'static str> {
    let name = decode(url.split(['?', '#']).next()?).replace('\\', "/");
    if name.contains("://") || name.starts_with("//") || name.starts_with("data:") {
        return None;
    }
    Some(match name.rsplit_once('.')?.1.to_ascii_lowercase().as_str() {
        "png" => "image/png",
        "jpg" | "jpeg" => "image/jpeg",
        "gif" => "image/gif",
        "webp" => "image/webp",
        "avif" => "image/avif",
        "bmp" => "image/bmp",
        "ico" => "image/x-icon",
        "svg" => "image/svg+xml",
        _ => return None,
    })
}

/// Carries out `Order::Revert` on the text of a file: the whole new text, or None if these lines are not what the user has seen.
/// Line ends stay as they are in the file.
pub fn revert(source: &str, lines: &Range<u32>, seen: &str, text: &str) -> Option<String> {
    let place = |line: u32| if line <= 1 { 0 } else { source.match_indices('\n').nth(line as usize - 2).map_or(source.len(), |(i, _)| i + 1) };
    let mut from = place(lines.start);
    let to = place(lines.end).max(from);
    if from == 0 && source.starts_with('\u{feff}') {
        from = '\u{feff}'.len_utf8().min(to.max(3));
    }
    let to = to.max(from);
    if source[from..to].replace("\r\n", "\n").trim_end_matches('\n') != seen.trim_end_matches('\n') {
        return None;
    }
    let ends = if source.contains("\r\n") { "\r\n" } else { "\n" };
    let mut new = String::new();
    if from == source.len() && from > 0 && !source.ends_with('\n') && !text.is_empty() {
        new.push('\n');
    }
    new.push_str(text);
    if !new.is_empty() && !new.ends_with('\n') && to < source.len() {
        new.push('\n');
    }
    Some(format!("{}{}{}", &source[..from], new.replace('\n', ends), &source[to..]))
}

/// The state as text for a file, and back. What cannot be read is skipped.
pub fn to_json(state: &[Saved]) -> String {
    serde_json::Value::Array(state.iter().map(Saved::json).collect()).to_string()
}
pub fn from_json(text: &str) -> Vec<Saved> {
    serde_json::from_str::<Vec<serde_json::Value>>(text).unwrap_or_default().iter().map(Saved::from_json).filter(|s| !s.path.as_os_str().is_empty()).collect()
}

/// The documents of the crate for tests and measurements, not a part of its interface.
#[doc(hidden)]
pub mod inner {
    pub use crate::compare::{Fit, compare, difference};
    pub use crate::doc::{Block, Document, Kind, Wrap, parse};
    pub use crate::draw::{drawings, script};
    pub use crate::words::PAGE_WORDS;
    pub fn html(doc: &crate::doc::Document) -> String {
        crate::html::old(doc, 0..doc.blocks.len(), &crate::Look::default())
    }
}

type Counts = HashMap<u32, usize>;
