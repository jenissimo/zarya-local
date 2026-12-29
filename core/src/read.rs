//! Documents on the screen. The crate ../reader shows them and keeps the notes; here it gets the keys and the agent, and
//! what it orders is done.
use super::*;
use reader::{Look, Reader, Step as Word};
use std::cell::RefCell;
use std::path::Path;
use std::rc::Rc;
use std::sync::Arc;

/// More documents than this are not a wiki that somebody reads.
const MOST: usize = 20_000;

pub struct Desk {
    pub reader: Rc<RefCell<Reader>>,
    /// The document is on the screen. A closed desk with an open reader: the agent has made one and still works.
    pub open: bool,
    /// It came up by itself just now, perhaps under the fingers of someone who writes.
    came: Option<Instant>,
    /// The agent works on a note from the margin.
    note: bool,
    /// Reopen the document after feedback, retaining its approval status.
    revision: Option<(PathBuf, bool)>,
    /// The documents in the list are from here: the project, or a folder that the user has named.
    folder: PathBuf,
    /// Where the notes survive a crash. Not in a private chat.
    file: Option<PathBuf>,
}

impl Desk {
    pub fn new(project: &Path, private: bool, ext: &Ext, send: Sender<Event>) -> Desk {
        let mut reader = Reader::new(project.into(), Look::default(), Arc::new(move || drop(send.send(Event::Reader))));
        reader.private(private);
        let file = (!private).then(|| state::home().join("notes").join(format!("{}.json", state::label(project))));
        if let Some(text) = file.as_ref().and_then(|file| std::fs::read_to_string(file).ok()) {
            reader.restore(reader::from_json(&text));
        }
        let reader = Rc::new(RefCell::new(reader));
        ext.desk(reader.clone());
        Desk { reader, open: false, came: None, note: false, revision: None, folder: project.into(), file }
    }

    pub fn full(&self) -> bool {
        self.reader.borrow().is_open()
    }

    pub fn save(&self) {
        let mut reader = self.reader.borrow_mut();
        if let Some(file) = self.file.as_ref().filter(|_| reader.unsaved()) {
            let _ = file.parent().map(std::fs::create_dir_all);
            let _ = std::fs::write(file, reader::to_json(&reader.state()));
        }
    }

    /// What the agent does belongs to the note it works on.
    pub fn hear(&mut self, step: &Step) {
        let word = match step {
            Step::Turn => Word::Turn,
            Step::Call { call, .. } => Word::Act(&call.name),
            Step::Text(text) => Word::Text(text),
            Step::End(end) => Word::End { ok: matches!(end, Ok(false)) },
            // It may have changed the file.
            Step::Result { .. } => return self.reader.borrow_mut().reload(),
            _ => return,
        };
        if self.note {
            self.reader.borrow_mut().step(word);
        }
        if let Word::End { .. } = word {
            self.note = false;
        }
    }
}

impl App {
    /// The document has the whole screen. A question of the agent comes first.
    pub(super) fn reads(&self) -> bool {
        self.desk.open && self.question.is_none() && self.desk.full()
    }

    pub(super) fn page_key(&mut self, key: Key) {
        let calm = std::mem::replace(&mut self.typed, Instant::now()).elapsed() > PAUSE;
        // It lies over the last row, where the reader has its field.
        self.notice = None;
        if let Some(at) = self.desk.came {
            if matches!(key.code, Code::Char(_) | Code::Enter) && !key.ctrl && (!calm || at.elapsed() < PAUSE) {
                // Meant for the field, where it waits.
                if key.code != Code::Enter {
                    self.edit.key(key, self.screen.w.saturating_sub(4).max(1));
                }
                return;
            }
            self.desk.came = None;
        }
        let code = match key.code {
            Code::Char(ch) => reader::Code::Char(ch),
            Code::Enter => reader::Code::Enter,
            Code::Esc => reader::Code::Esc,
            Code::Back => reader::Code::Back,
            Code::Delete => reader::Code::Delete,
            Code::Tab => reader::Code::Tab,
            Code::Left => reader::Code::Left,
            Code::Right => reader::Code::Right,
            Code::Up => reader::Code::Up,
            Code::Down => reader::Code::Down,
            Code::Home => reader::Code::Home,
            Code::End => reader::Code::End,
            Code::PageUp => reader::Code::PageUp,
            Code::PageDown => reader::Code::PageDown,
            Code::F8 => return,
        };
        let orders = self.desk.reader.borrow_mut().key(reader::Key { code, ctrl: key.ctrl, alt: key.alt, shift: key.shift, more: key.more, vk: key.vk });
        self.carry_out(orders);
    }

    pub(super) fn page_mouse(&mut self, mouse: reader::Mouse) {
        let orders = self.desk.reader.borrow_mut().mouse(mouse);
        self.carry_out(orders);
    }

    pub(super) fn page_news(&mut self) {
        let orders = self.desk.reader.borrow_mut().poll();
        self.carry_out(orders);
    }

    fn carry_out(&mut self, orders: Vec<reader::Order>) {
        for order in orders {
            match order {
                reader::Order::Stop => self.agent.stop(),
                reader::Order::Browse { url } => start(&url),
                reader::Order::Edit { path, line } => editor(&path, line),
                reader::Order::Revert { path, lines, seen, text } => {
                    let new = std::fs::read_to_string(&path).ok().and_then(|now| reader::revert(&now, &lines, &seen, &text));
                    if !new.is_some_and(|new| std::fs::write(&path, new).is_ok()) {
                        self.note(tr!("This place has changed since, it stays as it is"), true);
                    }
                    self.desk.reader.borrow_mut().reload();
                }
                reader::Order::Close { left, accepted } => {
                    self.desk.open = false;
                    let draft = self.drafting();
                    if draft && accepted {
                        if self.running || self.moving || !left.files.iter().any(|name| name == "SPEC.md")
                            || !self.agent.control().spec.lock().unwrap().approve(&self.project) {
                            self.note(tr!("SPEC.md changed or still needs review. Ask for a revision before accepting."), true);
                            continue;
                        }
                        self.ext.tell("drafting", false);
                    }
                    let Some(mut letter) = reader::letter(&left, accepted) else {
                        if draft {
                            self.note(tr!("Draft paused. Use /gloss SPEC.md to review or /cancel-spec to leave."), false);
                        }
                        continue
                    };
                    if draft && accepted {
                        letter.push_str("\nThe user approved the specification in the reader. The draft phase is over. Read SPEC.md, apply the user's notes first, implement and verify the result. Do not ask for a workflow again.");
                    }
                    let names = left.files.join(", ");
                    let mut shown = if let Some(revision) = left.revision {
                        if draft {
                            // The host already reopens SPEC.md after a fresh read.
                            self.agent.control().spec.lock().unwrap().request_review();
                        } else {
                            self.desk.revision = Some(revision);
                        }
                        tr!("Revise {}", names)
                    } else if accepted { tr!("Accepted: {}", names) } else { tr!("Notes on {}", names) };
                    for (place, text) in &left.notes {
                        shown += &format!("\n✎ {}\n{text}", short(place));
                    }
                    if self.running {
                        self.agent.say(&letter, true);
                    } else {
                        self.begin(letter, shown);
                    }
                }
            }
        }
    }

    /// The agent has nothing to do, so it gets the next note.
    pub(super) fn notes(&mut self) {
        if self.running || self.moving || !self.reads() {
            return;
        }
        let next = self.desk.reader.borrow_mut().next();
        if let Some(message) = next {
            self.desk.note = true;
            // The user knows the rules that the model gets with it.
            let (place, rest) = message.split_once("\n\n").unwrap_or(("", &message));
            let place = place.split_once(": ").map_or(place, |(_, place)| place).trim_end_matches('.');
            let shown = format!("✎ {}\n{}", short(place), rest.split("\n\nA wish is a change").next().unwrap_or(rest));
            self.begin(message, shown);
        }
    }

    /// The task is over. The document that it has made comes up, unless the user is busy with something else.
    pub(super) fn present(&mut self, good: bool) {
        if let Some((path, shown)) = self.desk.revision.take()
            && good && !self.desk.open && !self.drafting() {
            let opened = self.desk.reader.borrow_mut().open(&[path], shown);
            if let Err(why) = opened {
                self.note(why, true);
            }
        }
        if self.desk.open || !self.desk.full() {
            return;
        }
        if !good || self.running || !self.edit.is_empty() {
            return self.note(tr!("A document waits for you: /gloss"), false);
        }
        let from = self.blocks.iter().rposition(|block| block.kind == Kind::User).unwrap_or(0);
        if let Some(last) = self.blocks[from..].iter().rfind(|block| block.kind == Kind::Answer) {
            self.desk.reader.borrow_mut().card_words(&last.text);
        }
        self.desk.open = true;
        self.desk.came = Some(Instant::now());
        self.desk.folder = self.project.clone();
        self.library();
    }

    /// `/gloss`: this document, the one that waits, or a list of the newest ones.
    pub(super) fn gloss(&mut self, name: &str) {
        match name {
            "auto" => {
                let hand = state::setting("gloss") != "hand";
                state::set("gloss", if hand { "hand" } else { "auto" }.into());
                self.note(if hand { tr!("Documents of the agent open only with /gloss now") } else { tr!("Documents of the agent open by themselves now") }, false);
            }
            "" if self.desk.full() => {
                self.desk.open = true;
                self.library();
            }
            "" => {
                let old = |path: &Path| std::fs::metadata(path).and_then(|data| data.modified()).ok()?.elapsed().ok();
                let mut all: Vec<_> = search::documents(&self.project, MOST).into_iter().filter_map(|path| Some((old(&path)?, path))).collect();
                all.sort_by_key(|(old, _)| *old);
                all.truncate(9);
                if all.is_empty() {
                    return self.note(tr!("There are no Markdown documents here"), false);
                }
                let names: Vec<String> = all.iter().map(|(_, path)| path.strip_prefix(&self.project).unwrap_or(path).to_string_lossy().replace('\\', "/")).collect();
                self.choose(&tr!("Which document?"), names.clone(), names.into_iter().map(|path| Event::Read(path.into())).collect());
            }
            _ => self.read(name.trim_start_matches('@').trim_matches('"').into()),
        }
    }

    /// A document, or a folder: then the page that explains it, or its first one.
    pub(super) fn read(&mut self, path: PathBuf) {
        let mut path = self.project.join(path);
        let mut folder = if path.starts_with(&self.desk.folder) { self.desk.folder.clone() } else { self.project.clone() };
        if path.is_dir() {
            folder = path;
            let first = ["README.md", "index.md"].iter().map(|name| folder.join(name)).find(|file| file.is_file());
            let Some(first) = first.or_else(|| search::documents(&folder, 1).pop()) else {
                return self.note(tr!("There are no Markdown documents here"), false);
            };
            path = first;
        }
        let review = path == self.project.join("SPEC.md") && self.agent.control().spec.lock().unwrap().ready(&self.project);
        let opened = self.desk.reader.borrow_mut().open(&[path], review);
        match opened {
            Ok(()) => {
                self.desk.open = true;
                self.desk.folder = folder;
                self.notice = None;
                self.library();
            }
            Err(why) => self.note(why, true),
        }
    }

    /// Finds all documents of the folder, for the list, the search in all of them and the links between them.
    pub(super) fn library(&self) {
        let (send, folder) = (self.send.clone(), self.desk.folder.clone());
        std::thread::spawn(move || send.send(Event::Library(search::documents(&folder, MOST))));
    }
}

/// A place without the words that are there for the model.
fn short(place: &str) -> String {
    place.replacen(", section «", " · «", 1).replacen(", at the words «", " · «", 1)
}

/// An address, in the program that Windows has for it.
fn start(url: &str) {
    use windows_sys::Win32::UI::Shell::ShellExecuteW;
    let wide = |text: &str| text.encode_utf16().chain([0]).collect::<Vec<u16>>();
    unsafe { ShellExecuteW(std::ptr::null_mut(), wide("open").as_ptr(), wide(url).as_ptr(), std::ptr::null(), std::ptr::null(), 1) };
}

/// VS Code at this line, else the editor that every Windows has. Never the program that the kind of the file would start.
fn editor(path: &Path, line: u32) {
    use std::os::windows::process::CommandExt;
    let code = std::env::split_paths(&std::env::var_os("PATH").unwrap_or_default()).map(|dir| dir.join("code.cmd")).find(|file| file.is_file());
    let mut command = match code {
        Some(code) => {
            let mut command = std::process::Command::new(code);
            command.arg("-g").arg(format!("{}:{line}", path.display()));
            command
        }
        None => {
            let mut command = std::process::Command::new("notepad.exe");
            command.arg(path);
            command
        }
    };
    // Without a console window of its own.
    let _ = command.creation_flags(0x0800_0000).stdin(std::process::Stdio::null()).stdout(std::process::Stdio::null()).stderr(std::process::Stdio::null()).spawn();
}
