//! One open document with its notes and with what has changed in it.
use crate::compare::{Fit, compare, locate, print, refit};
use crate::doc::*;
use crate::{Look, wiki};
use serde_json::{Value, json};
use std::collections::{HashMap, HashSet};
use std::ops::Range;
use std::path::{Path, PathBuf};
use std::time::Instant;

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum State {
    /// Only a draft, nothing of it has gone out.
    Kept,
    Waiting,
    Running,
    Stopped,
    Done,
    /// It went out with the closing message, the answer is in the chat.
    Sent,
    /// A remark of the agent without an answer.
    Asked,
}
const STATES: [(State, &str); 7] = [
    (State::Kept, "kept"),
    (State::Waiting, "waiting"),
    (State::Running, "running"),
    (State::Stopped, "stopped"),
    (State::Done, "done"),
    (State::Sent, "sent"),
    (State::Asked, "asked"),
];

impl State {
    pub fn name(self) -> &'static str {
        STATES[self as usize].1
    }
}

#[derive(Clone, Debug, PartialEq)]
pub struct Turn {
    pub own: bool,
    pub text: String,
}

pub struct Note {
    pub id: u32,
    pub block: u32,
    /// A range in the plain text of the block. Empty: the block as a whole.
    pub from: u32,
    pub to: u32,
    /// The words as they were when the note was made.
    pub quote: String,
    /// These words are not in the text any more.
    pub gone: bool,
    /// About the document as a whole.
    pub whole: bool,
    pub turns: Vec<Turn>,
    /// Ready answers for a remark of the agent.
    pub options: Vec<String>,
    pub state: State,
    /// Written, but not sent.
    pub draft: String,
    pub partial: String,
    pub doing: String,
    pub since: Option<Instant>,
    /// The user has been at the last words of the agent.
    pub read: bool,
    /// The last words of the agent about the whole, next to the title.
    pub card: bool,
}

impl Note {
    /// It goes out when the document closes.
    pub fn open(&self) -> bool {
        !self.draft.is_empty() || matches!(self.state, State::Waiting | State::Stopped)
    }
    /// The agent wants to know something, and nobody has answered.
    pub fn asks(&self) -> bool {
        self.state == State::Asked && self.draft.is_empty()
    }
    pub fn unread(&self) -> bool {
        self.state == State::Done && !self.read
    }
}

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Change {
    None,
    New,
    /// This block of the first version stood here.
    Was(u32),
}

/// Blocks of the first version that are gone, and the block before which they stood.
#[derive(Clone, PartialEq, Debug)]
pub struct Lost {
    pub blocks: Range<u32>,
    pub before: u32,
}

/// Where the cursor can stand.
#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Stop {
    Block(u32),
    Lost(u32),
    /// The line at the end with the documents that link here.
    Linked,
}

/// What waits in a document: questions of the agent, new answers, changed places, notes that are not sent.
pub type Waits = [usize; 4];

pub struct Page {
    pub path: PathBuf,
    /// See wiki::key. `real` is that of the file itself, if the path leads through a link.
    pub key: u64,
    pub real: u64,
    /// The agent has shown it, so it can be accepted.
    pub shown: bool,
    pub source: String,
    pub doc: Document,
    /// The text that the changes are measured against. Its document is only there after a change.
    first: Option<(String, Document)>,
    pub change: Vec<Change>,
    pub lost: Vec<Lost>,
    pub stops: Vec<Stop>,
    pub notes: Vec<Note>,
    pub at: usize,
    /// May be less than 0 for a moment: what is under the cursor stays where it is when the text above gets shorter.
    pub top: i64,
    /// Grows with every new text.
    pub rev: u32,
    /// Spoilers and tall diagrams that the user has opened.
    pub unfolded: HashSet<u64>,
    /// Columns of a wide diagram that are out of sight on the left.
    pub shift: HashMap<u64, usize>,
    /// Changed places where the user has been.
    pub seen: HashSet<u64>,
    /// Documents that link here, with their titles.
    pub linked: Vec<(u64, String)>,
    /// Grows with every visit to any document.
    pub visit: u32,
}

/// Bigger files are not read by a human.
pub const BIG: u64 = 8 << 20;

/// Files that open in the reader. A link to any other one goes to the editor.
pub fn readable(path: &Path) -> bool {
    path.extension().is_some_and(|e| ["md", "markdown", "mdx", "txt"].iter().any(|x| e.eq_ignore_ascii_case(x)))
}

pub fn plain(raw: &[u8]) -> String {
    let text = String::from_utf8_lossy(raw);
    text.strip_prefix('\u{feff}').unwrap_or(&text).replace("\r\n", "\n")
}

pub fn read(path: &Path, look: &Look) -> Result<String, String> {
    let shut = |e: std::io::Error| look.put("Cannot open {}: {}", &[&path.display(), &e]);
    let size = std::fs::metadata(path).map_err(shut)?.len();
    if size > BIG {
        return Err(look.put("{} is too large for the reader", &[&path.display()]));
    }
    std::fs::read(path).map_err(shut).map(|raw| plain(&raw))
}

/// Whole lines of a text with their ends. From 1, the end not included.
pub fn lines<'a>(source: &'a str, range: &Range<u32>) -> &'a str {
    let at = |line: u32| if line <= 1 { 0 } else { source.match_indices('\n').nth(line as usize - 2).map_or(source.len(), |(i, _)| i + 1) };
    let from = at(range.start);
    &source[from..at(range.end).max(from)]
}

/// An empty document has one empty block, so the cursor always stands somewhere.
fn parsed(source: &str) -> Document {
    let mut doc = parse(source);
    if doc.blocks.is_empty() {
        doc.blocks.push(Block { kind: Kind::Text, text: String::new(), spans: vec![], inside: vec![], lines: 1..2, section: NONE, slug: String::new(), tight: false });
    }
    doc
}

impl Page {
    pub fn new(path: PathBuf, source: String, first: Option<String>) -> Page {
        let key = wiki::key(&path);
        let mut page = Page {
            key,
            real: 0,
            path,
            shown: false,
            doc: parsed(&source),
            source,
            first: None,
            change: vec![],
            lost: vec![],
            stops: vec![],
            notes: vec![],
            at: 0,
            top: 0,
            // So a place that the page in the browser means is never taken for one in another document.
            rev: key as u32 >> 1,
            unfolded: HashSet::new(),
            shift: HashMap::new(),
            seen: HashSet::new(),
            linked: vec![],
            visit: 0,
        };
        if let Some(first) = first.filter(|f| *f != page.source) {
            let doc = parsed(&first);
            page.first = Some((first, doc));
        }
        page.changes();
        // The data in front of the text is not where one begins to read.
        let text = |s: &Stop| matches!(s, Stop::Block(n) if page.doc.blocks[*n as usize].kind != Kind::Front);
        page.at = page.stops.iter().position(text).unwrap_or(0);
        page
    }

    fn changes(&mut self) {
        self.change.clear();
        self.lost.clear();
        if let Some((_, old)) = &self.first {
            let mut from = 0;
            for (n, fit) in compare(old, &self.doc).into_iter().enumerate() {
                self.change.push(match fit {
                    Fit::Same(_) => Change::None,
                    Fit::Near(o) => Change::Was(o),
                    Fit::New => Change::New,
                });
                if let Fit::Same(o) | Fit::Near(o) = fit {
                    if o > from {
                        self.lost.push(Lost { blocks: from..o, before: n as u32 });
                    }
                    from = o + 1;
                }
            }
            let all = old.blocks.len() as u32;
            if from < all {
                self.lost.push(Lost { blocks: from..all, before: self.doc.blocks.len() as u32 });
            }
        } else {
            self.change.resize(self.doc.blocks.len(), Change::None);
        }
        self.stops.clear();
        let mut lost = self.lost.iter().enumerate().peekable();
        for n in 0..=self.doc.blocks.len() as u32 {
            while let Some((i, _)) = lost.next_if(|(_, l)| l.before == n) {
                self.stops.push(Stop::Lost(i as u32));
            }
            if (n as usize) < self.doc.blocks.len() {
                self.stops.push(Stop::Block(n));
            }
        }
        if !self.linked.is_empty() {
            self.stops.push(Stop::Linked);
        }
    }

    pub fn link(&mut self, linked: Vec<(u64, String)>) {
        self.linked = linked;
        self.stops.retain(|s| *s != Stop::Linked);
        if !self.linked.is_empty() {
            self.stops.push(Stop::Linked);
        }
        self.at = self.at.min(self.stops.len() - 1);
    }

    pub fn old(&self) -> Option<&Document> {
        self.first.as_ref().map(|f| &f.1)
    }

    /// The file has another text. Notes, cursor and marks stay with their places.
    pub fn load(&mut self, source: String) -> bool {
        if source == self.source {
            return false;
        }
        let new = parsed(&source);
        let mut to: Vec<Option<(u32, bool)>> = vec![None; self.doc.blocks.len()];
        for (n, fit) in compare(&self.doc, &new).into_iter().enumerate() {
            match fit {
                Fit::Same(o) => to[o as usize] = Some((n as u32, true)),
                Fit::Near(o) => to[o as usize] = Some((n as u32, false)),
                Fit::New => {}
            }
        }
        let old = std::mem::replace(&mut self.doc, new);
        self.rev += 1;
        for note in &mut self.notes {
            if note.whole {
                note.block = 0;
                continue;
            }
            // Words that were gone may have come back.
            let again = if note.gone && !note.quote.is_empty() { self.doc.blocks.iter().position(|b| b.text.contains(&note.quote)) } else { None };
            if let Some(n) = again {
                let from = self.doc.blocks[n].text.find(&note.quote).unwrap() as u32;
                (note.block, note.from, note.to, note.gone) = (n as u32, from, from + note.quote.len() as u32, false);
                continue;
            }
            let was = &old.blocks[note.block as usize];
            match to[note.block as usize] {
                Some((n, true)) => note.block = n,
                Some((n, false)) => {
                    note.block = n;
                    let text = &self.doc.blocks[n as usize].text;
                    let found;
                    (note.from, note.to, found) = refit(&was.text, text, note.from, note.to, &note.quote);
                    note.gone = !found;
                }
                None => {
                    // The block is gone: its words may stand elsewhere, else the note goes to the heading of the section.
                    let elsewhere = (!note.quote.is_empty()).then(|| self.doc.blocks.iter().position(|b| b.text.contains(&note.quote))).flatten();
                    if let Some(n) = elsewhere {
                        note.block = n as u32;
                        note.from = self.doc.blocks[n].text.find(&note.quote).unwrap() as u32;
                        note.to = note.from + note.quote.len() as u32;
                        continue;
                    }
                    let head = (was.section != NONE).then(|| to[was.section as usize]).flatten().map(|t| t.0);
                    let before = to[..note.block as usize].iter().rev().flatten().next().map_or(0, |t| t.0);
                    note.block = head.unwrap_or(before);
                    (note.from, note.to) = (0, 0);
                    note.gone = true;
                    if note.quote.is_empty() {
                        note.quote = first_line(&was.text).to_string();
                    }
                }
            }
        }
        let here = self.stops.get(self.at).copied();
        let was_lost = std::mem::take(&mut self.lost);
        let old_source = std::mem::replace(&mut self.source, source);
        let new_first = self.first.is_none();
        let doc_first = if new_first { Some(old) } else { None };
        if let Some(doc) = doc_first {
            self.first = Some((old_source, doc));
        } else if self.first.as_ref().is_some_and(|f| f.0 == self.source) {
            self.first = None;
        }
        self.changes();
        self.at = match here {
            Some(Stop::Block(n)) => match to[n as usize] {
                Some((n, _)) => self.stop(Stop::Block(n)),
                None => {
                    let after = to[n as usize..].iter().flatten().next().map_or(self.doc.blocks.len() as u32, |t| t.0);
                    let lost = self.lost.iter().rposition(|l| l.before <= after);
                    lost.map_or_else(|| self.stop(Stop::Block(after)), |l| self.stop(Stop::Lost(l as u32)))
                }
            },
            Some(Stop::Lost(l)) => {
                let blocks = was_lost.get(l as usize).map_or(0, |l| l.blocks.start);
                self.lost.iter().position(|l| l.blocks.contains(&blocks)).map_or(self.at, |l| self.stop(Stop::Lost(l as u32)))
            }
            Some(Stop::Linked) => self.stops.len(),
            None => 0,
        }
        .min(self.stops.len().saturating_sub(1));
        true
    }

    pub fn stop(&self, wanted: Stop) -> usize {
        self.stops.iter().position(|s| *s == wanted).unwrap_or(self.stops.len().saturating_sub(1))
    }

    /// The block under the cursor, if it is not a mark of lost ones.
    pub fn here(&self) -> Option<u32> {
        match self.stops.get(self.at) {
            Some(Stop::Block(n)) => Some(*n),
            _ => None,
        }
    }

    pub fn note(&mut self, id: u32) -> Option<&mut Note> {
        self.notes.iter_mut().find(|n| n.id == id)
    }

    /// Something to come back to: a changed place where the user has not been.
    pub fn stamp(&self, stop: Stop) -> Option<u64> {
        match stop {
            Stop::Block(n) if self.change[n as usize] != Change::None => Some(print(&self.doc, n as usize)),
            Stop::Lost(l) => Some(u64::MAX - self.lost[l as usize].blocks.start as u64),
            _ => None,
        }
    }

    pub fn waits(&self) -> Waits {
        let count = |wanted: fn(&&Note) -> bool| self.notes.iter().filter(wanted).count();
        [count(|n| n.asks()), count(|n| n.unread()), self.unseen(), count(|n| !n.draft.is_empty())]
    }

    pub fn unseen(&self) -> usize {
        if self.first.is_none() {
            return 0;
        }
        self.stops.iter().filter(|s| self.stamp(**s).is_some_and(|h| !self.seen.contains(&h))).count()
    }

    /// What has to stand in the file so that a changed place is as it was: lines, what they are now, the old text.
    pub fn undo(&self, stop: Stop) -> Option<(Range<u32>, String, String)> {
        let (first, old) = self.first.as_ref()?;
        let (now, then) = match stop {
            Stop::Block(n) => {
                let now = self.doc.blocks[n as usize].lines.clone();
                match self.change[n as usize] {
                    Change::None => return None,
                    Change::New => (now, 0..0),
                    Change::Was(o) => (now, old.blocks[o as usize].lines.clone()),
                }
            }
            Stop::Linked => return None,
            Stop::Lost(l) => {
                let Lost { blocks, before } = self.lost[l as usize].clone();
                let (a, b) = (blocks.start as usize, blocks.end as usize);
                match self.doc.blocks.get(before as usize) {
                    Some(next) => (next.lines.start..next.lines.start, old.blocks[a].lines.start..old.blocks.get(b).map_or(u32::MAX, |b| b.lines.start)),
                    None => {
                        let end = self.doc.blocks.last().map_or(1, |b| b.lines.end);
                        (end..end, if a == 0 { 1 } else { old.blocks[a - 1].lines.end }..u32::MAX)
                    }
                }
            }
        };
        let text = if then.is_empty() { "" } else { lines(first, &then) };
        Some((now.clone(), lines(&self.source, &now).to_string(), text.to_string()))
    }

    /// Pins words of the agent to a place. None if there is no such place.
    pub fn find(&self, quote: &str) -> Option<(u32, u32, u32)> {
        for (n, b) in self.doc.blocks.iter().enumerate() {
            if let Some(at) = b.text.find(quote.trim()).filter(|_| !quote.trim().is_empty()) {
                return Some((n as u32, at as u32, (at + quote.trim().len()) as u32));
            }
        }
        // With marks of markdown, other line breaks, other letters: the block at least.
        let bare = |s: &str| s.chars().filter(|c| !"*_`\\#>".contains(*c)).collect::<String>().split_whitespace().collect::<Vec<_>>().join(" ").to_lowercase();
        [quote, first_line(quote)].iter().map(|q| bare(q)).filter(|q| !q.is_empty()).find_map(|q| self.doc.blocks.iter().position(|b| bare(&b.text).contains(&q))).map(|n| (n as u32, 0, 0))
    }

    // ------------------------------------------------------------ for another day

    pub fn saved(&self) -> Saved {
        let line = |n: u32| self.doc.blocks.get(n as usize).map_or((0, String::new()), |b| (b.lines.start, b.text.clone()));
        let near = self.stops[..=self.at].iter().rev().find_map(|s| if let Stop::Block(n) = s { Some(*n) } else { None });
        let (at, words) = line(near.unwrap_or(0));
        Saved {
            path: self.path.clone(),
            line: at,
            words,
            notes: self
                .notes
                .iter()
                .filter(|n| !n.card)
                .map(|n| {
                    let (line, words) = line(n.block);
                    SavedNote { line, words, from: n.from, to: n.to, quote: n.quote.clone(), gone: n.gone, whole: n.whole, turns: n.turns.clone(), options: n.options.clone(), state: n.state.name().to_string(), draft: n.draft.clone(), read: n.read }
                })
                .collect(),
        }
    }

    pub fn take(&mut self, saved: &Saved, id: &mut u32) {
        for s in &saved.notes {
            let Some((n, same)) = locate(&self.doc, &s.words, s.line) else { continue };
            let (from, to, found) = if same && s.words.get(s.from as usize..s.to as usize).is_some() { (s.from, s.to, true) } else if s.words.get(s.from as usize..s.to as usize).is_some() { refit(&s.words, &self.doc.blocks[n].text, s.from, s.to, &s.quote) } else { (0, 0, false) };
            let state = STATES.iter().find(|x| x.1 == s.state).map_or(State::Stopped, |x| x.0);
            *id += 1;
            self.notes.push(Note {
                id: *id,
                block: n as u32,
                from,
                to,
                quote: s.quote.clone(),
                gone: s.gone || !found,
                whole: s.whole,
                turns: s.turns.clone(),
                options: s.options.clone(),
                // The agent that worked on it is no longer there.
                state: if matches!(state, State::Waiting | State::Running) { State::Stopped } else { state },
                draft: s.draft.clone(),
                partial: String::new(),
                doing: String::new(),
                since: None,
                read: s.read,
                card: false,
            });
        }
        if let Some((n, _)) = locate(&self.doc, &saved.words, saved.line) {
            self.at = self.stop(Stop::Block(n as u32));
        }
    }
}

pub fn first_line(text: &str) -> &str {
    text.trim().lines().next().unwrap_or("")
}

/// The notes of a document as plain data, to keep them over a crash.
#[derive(Clone, Debug, PartialEq, Default)]
pub struct Saved {
    pub path: PathBuf,
    pub line: u32,
    pub words: String,
    pub notes: Vec<SavedNote>,
}

#[derive(Clone, Debug, PartialEq, Default)]
pub struct SavedNote {
    pub line: u32,
    /// The text of its block.
    pub words: String,
    pub from: u32,
    pub to: u32,
    pub quote: String,
    pub gone: bool,
    pub whole: bool,
    pub turns: Vec<Turn>,
    pub options: Vec<String>,
    pub state: String,
    pub draft: String,
    pub read: bool,
}

impl Saved {
    /// The same as Page::waits for a document that is not open.
    pub(crate) fn waits(&self) -> Waits {
        let count = |wanted: fn(&&SavedNote) -> bool| self.notes.iter().filter(wanted).count();
        [count(|n| n.state == "asked" && n.draft.is_empty()), count(|n| n.state == "done" && !n.read), 0, count(|n| !n.draft.is_empty())]
    }

    pub fn json(&self) -> Value {
        let notes: Vec<Value> = self
            .notes
            .iter()
            .map(|n| {
                let turns: Vec<Value> = n.turns.iter().map(|t| json!([t.own, t.text])).collect();
                json!({ "line": n.line, "words": n.words, "from": n.from, "to": n.to, "quote": n.quote, "gone": n.gone, "whole": n.whole,
                        "turns": turns, "options": n.options, "state": n.state, "draft": n.draft, "read": n.read })
            })
            .collect();
        json!({ "path": self.path.to_string_lossy(), "line": self.line, "words": self.words, "notes": notes })
    }

    /// Forgives what is missing.
    pub fn from_json(v: &Value) -> Saved {
        let text = |v: &Value| v.as_str().unwrap_or("").to_string();
        let number = |v: &Value| v.as_u64().unwrap_or(0) as u32;
        let list = |v: &Value| v.as_array().cloned().unwrap_or_default();
        Saved {
            path: text(&v["path"]).into(),
            line: number(&v["line"]),
            words: text(&v["words"]),
            notes: list(&v["notes"])
                .iter()
                .map(|n| SavedNote {
                    line: number(&n["line"]),
                    words: text(&n["words"]),
                    from: number(&n["from"]),
                    to: number(&n["to"]),
                    quote: text(&n["quote"]),
                    gone: n["gone"] == true,
                    whole: n["whole"] == true,
                    turns: list(&n["turns"]).iter().map(|t| Turn { own: t[0] == true, text: text(&t[1]) }).collect(),
                    options: list(&n["options"]).iter().map(text).collect(),
                    state: text(&n["state"]),
                    draft: text(&n["draft"]),
                    read: n["read"] == true,
                })
                .collect(),
        }
    }
}
