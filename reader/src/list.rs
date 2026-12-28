//! The documents in the terminal: the left column with them and with the headings, and the list that one key opens.
//! The same field finds a document by its name and, after Tab, words in all of them.
use crate::doc::NONE as NOWHERE;
use crate::look::{BOLD, Color, Do, Sign};
use crate::page::{State, Stop, Waits};
use crate::rows::{Row, deco, short};
use crate::screen::words;
use crate::wiki::{self, Hunt, Line};
use crate::{Code, Key, Mouse, Reader};
use std::path::PathBuf;
use std::rc::Rc;

/// The tree of the documents, and what it was made from.
#[derive(Default)]
pub struct Tree {
    of: (u32, u64, Vec<u64>),
    lines: Rc<Vec<Line>>,
}

#[derive(Default)]
pub struct List {
    pub query: String,
    /// It is looked for in the texts and not in the names.
    pub deep: bool,
    at: usize,
    top: usize,
    lines: Rc<Vec<Line>>,
    rev: u32,
}

/// Where a click leads.
#[derive(Clone, PartialEq, Debug)]
pub enum Goal {
    None,
    Stop(usize),
    Doc(usize),
    Fold(String, bool),
    List,
}

/// What stands behind the title of a document.
#[derive(Clone, Copy, PartialEq)]
enum Tail {
    None,
    File,
    Path,
}

fn goal(line: &Line) -> Goal {
    match line {
        Line::Doc { doc, .. } => Goal::Doc(*doc),
        Line::Folder { path, open, .. } => Goal::Fold(path.clone(), !open),
        _ => Goal::None,
    }
}

impl Reader {
    /// The documents that the agent has shown.
    pub(crate) fn shown(&self) -> Vec<u64> {
        self.pages.iter().filter(|p| p.shown).map(|p| p.key).collect()
    }

    pub(crate) fn tree(&mut self) -> Rc<Vec<Line>> {
        let of = (self.wiki.rev, self.pages[self.now].key, self.shown());
        if self.ui.tree.of != of || self.ui.tree.lines.is_empty() {
            self.ui.tree = Tree { lines: Rc::new(self.wiki.tree(&of.2, of.1)), of };
        }
        self.ui.tree.lines.clone()
    }

    /// Documents where something waits for the user, also closed ones.
    pub(crate) fn marks(&self) -> Vec<(usize, Waits)> {
        let open = self.pages.iter().map(|p| (p.key, p.waits()));
        let closed = self.shelf.iter().map(|s| (wiki::key(&s.0.path), s.0.waits()));
        open.chain(closed).filter(|m| m.1 != [0; 4]).filter_map(|(key, waits)| Some((self.wiki.at(key)?, waits))).collect()
    }

    /// What waits in a line of the list; a folder that is closed speaks for all its documents.
    pub(crate) fn waiting(&self, line: &Line, marks: &[(usize, Waits)]) -> Waits {
        let mut sum = [0; 4];
        for (doc, waits) in marks {
            let here = match line {
                Line::Doc { doc: own, .. } => own == doc,
                Line::Folder { path, open: false, .. } => self.wiki.docs[*doc].name.starts_with(path),
                _ => false,
            };
            if here {
                sum.iter_mut().zip(waits).for_each(|(a, b)| *a += b);
            }
        }
        sum
    }

    /// Each kind with its color, its sign and in words.
    pub(crate) fn needs(&self, waits: &Waits) -> Vec<(Color, String, String)> {
        let look = &self.look;
        let [asks, news, changed, kept] = waits;
        let all = [
            (asks, Color::Agent, Sign::Asks, look.put("{} question|{} questions", &[asks])),
            (news, Color::Done, Sign::News, look.put("{} new answer|{} new answers", &[news])),
            (changed, Color::Fresh, Sign::Changed, look.put("{} change|{} changes", &[changed])),
            (kept, Color::Waiting, Sign::Kept, look.put("{} note not sent|{} notes not sent", &[kept])),
        ];
        all.into_iter().filter(|a| *a.0 > 0).map(|(n, color, sign, words)| (color, format!("{}{n}", look.mark(sign)), words)).collect()
    }

    fn line(&self, line: &Line, room: usize, marks: &[(usize, Waits)], tail: Tail) -> Row {
        let look = &self.look;
        let (text, muted, dim) = (look.ink(Color::Text), look.ink(Color::Muted), look.ink(Color::Dim));
        let mut signs = Row::new();
        for (color, sign, _) in self.needs(&self.waiting(line, marks)) {
            deco(&format!(" {sign}"), look.ink(color), &mut signs);
        }
        let mut row = Row::new();
        let mut rest = String::new();
        match line {
            Line::Gap => {}
            Line::Folder { path, from, depth, open, docs } => {
                deco(&format!("{}{} ", "  ".repeat(*depth), look.mark(if *open { Sign::Open } else { Sign::Closed })), dim, &mut row);
                deco(path[*from..].trim_end_matches('/'), muted, &mut row);
                deco(&format!(" {docs}"), dim, &mut row);
            }
            Line::Doc { doc, depth } => {
                let d = &self.wiki.docs[*doc];
                let here = d.key == self.pages[self.now].key;
                deco(&"  ".repeat(*depth), dim, &mut row);
                deco(&format!("{} ", if here { look.mark(Sign::Bar) } else { " " }), look.ink(Color::Mark), &mut row);
                let name = if tail == Tail::Path { d.label() } else { d.short() };
                deco(name, if here { look.ink(Color::Mark).with(BOLD) } else { text }, &mut row);
                match tail {
                    Tail::Path => rest = d.name.clone(),
                    Tail::File if name != d.file() => rest = d.file().to_string(),
                    Tail::File if name != d.label() => rest = d.label().to_string(),
                    _ => {}
                }
            }
            Line::Place(_) | Line::Hit(..) => {
                let Some(hunt) = &self.hunt else { return row };
                let found = hunt.found.lock().unwrap();
                let place = |i: usize| found.places.get(i);
                if let Line::Hit(i, k) = line {
                    let Some(hit) = place(*i).and_then(|p| p.hits.get(*k)) else { return row };
                    deco("    ", text, &mut row);
                    deco(&hit.text[..hit.from], muted, &mut row);
                    deco(&hit.text[hit.from..hit.to], text.on(look.hue(Color::Found)), &mut row);
                    deco(&hit.text[hit.to..], muted, &mut row);
                } else if let Line::Place(i) = line
                    && let Some(place) = place(*i)
                    && let Some(doc) = self.wiki.at(place.key)
                {
                    let d = &self.wiki.docs[doc];
                    deco(&format!("  {}", d.label()), text.with(BOLD), &mut row);
                    rest = format!("{} · {}", d.name, look.put("{} place|{} places", &[&place.count]));
                }
            }
        }
        short(&mut row, room.saturating_sub(signs.len()));
        row.extend(signs);
        if !rest.is_empty() {
            deco(&format!("  {rest}"), dim, &mut row);
            short(&mut row, room);
        }
        row
    }

    // ------------------------------------------------------------ the left column

    /// The headings with their stops, blocks and levels.
    fn heads(&self) -> Vec<(usize, u32, u8)> {
        let page = &self.pages[self.now];
        let level = |(i, s): (usize, &Stop)| if let Stop::Block(n) = s { Some((i, *n, page.doc.level(*n as usize))) } else { None };
        page.stops.iter().enumerate().filter_map(level).filter(|h| (1..=3).contains(&h.2)).collect()
    }

    /// The documents, but no more than half of the column if there are headings, and under them the headings. What is open now
    /// stays in sight in both.
    pub(crate) fn column(&mut self) -> Vec<(Goal, Row)> {
        let heads = self.heads();
        let (height, width) = (self.ui.height(), self.ui.view.contents.saturating_sub(2));
        let mut out: Vec<(Goal, Row)> = vec![];
        if self.wiki.docs.len() > 1 {
            let (tree, marks) = (self.tree(), self.marks());
            let most = if heads.is_empty() { height } else { (height / 2).max(height.saturating_sub(heads.len() + 1)) };
            let room = most.saturating_sub(1);
            // Those that the agent has shown stay at the top.
            let first = if tree.len() <= room { tree.len() } else { tree.iter().position(|l| *l == Line::Gap).map_or(0, |i| i + 1).min(room / 2) };
            let here = tree.iter().position(|l| matches!(l, Line::Doc { doc, .. } if self.wiki.docs[*doc].key == self.pages[self.now].key)).unwrap_or(0);
            let rest = room - first.min(room);
            let from = here.saturating_sub(first + rest / 2).min((tree.len() - first).saturating_sub(rest));
            let look = &self.look;
            for line in tree[..first].iter().chain(tree[first..].iter().skip(from).take(rest)) {
                let mut row = Row::new();
                deco(" ", look.ink(Color::Dim), &mut row);
                row.extend(self.line(line, width.saturating_sub(1), &marks, Tail::None));
                out.push((goal(line), row));
            }
            let mut row = Row::new();
            deco(&format!(" {} ", look.letter(Do::File)), look.ink(Color::Key).with(BOLD), &mut row);
            deco(&look.put("{} document|{} documents", &[&self.wiki.docs.len()]), look.ink(Color::Dim), &mut row);
            short(&mut row, width);
            out.push((Goal::List, row));
            if !heads.is_empty() {
                let mut row = Row::new();
                deco(&format!(" {}", look.mark(Sign::Line).repeat(width.saturating_sub(1))), look.ink(Color::Rule), &mut row);
                out.push((Goal::None, row));
            }
        }
        let (look, page, height) = (&self.look, &self.pages[self.now], height.saturating_sub(out.len()));
        let now = heads.iter().rposition(|h| h.0 <= page.at);
        let start = now.unwrap_or(0).saturating_sub(height / 2).min(heads.len().saturating_sub(height));
        out.extend(heads.iter().enumerate().skip(start).take(height).map(|(k, (i, n, level))| {
            let until = heads.get(k + 1).map_or(u32::MAX, |h| h.1);
            let mut notes = page.notes.iter().filter(|x| !x.card && x.block >= *n && x.block < until).peekable();
            let mut row = Row::new();
            let here = now == Some(k);
            let ink = if here { look.ink(Color::Mark).with(BOLD) } else { look.ink(Color::Dim) };
            deco(&format!(" {}{}{}", if here { look.mark(Sign::Closed) } else { " " }, "  ".repeat(*level as usize - 1), page.doc.blocks[*n as usize].text), ink, &mut row);
            short(&mut row, width.saturating_sub(2));
            if notes.peek().is_some() {
                let notes: Vec<_> = notes.collect();
                let color = if notes.iter().any(|x| x.asks()) { Color::Agent } else if notes.iter().any(|x| x.state == State::Running) { Color::Running } else if notes.iter().all(|x| x.state == State::Done) { Color::Done } else { Color::Waiting };
                deco(" ●", look.ink(color), &mut row);
            }
            (Goal::Stop(*i), row)
        }));
        out
    }

    pub(crate) fn go_to(&mut self, goal: Goal) {
        match goal {
            Goal::None => {}
            Goal::Stop(at) => {
                self.pages[self.now].at = at;
                self.top();
            }
            Goal::Doc(doc) => self.visit_doc(doc),
            Goal::Fold(path, open) => self.wiki.fold(&path, open),
            Goal::List => self.open_list(),
        }
    }

    fn visit_doc(&mut self, doc: usize) {
        self.visit(&self.wiki.docs[doc].path.clone());
    }

    // ------------------------------------------------------------ the list

    /// The cursor stands at the next document that the agent has shown, so one more key changes between two of them.
    pub(crate) fn open_list(&mut self) {
        let (now, all) = (self.pages[self.now].key, self.shown());
        let next = all.iter().position(|k| *k == now).map_or(0, |i| i + 1);
        let wanted = all.get(next % all.len().max(1)).copied().unwrap_or(now);
        self.ui.list = Some(List::default());
        self.refill();
        if let Some(list) = &mut self.ui.list {
            list.at = list.lines.iter().position(|l| matches!(l, Line::Doc { doc, .. } if self.wiki.docs[*doc].key == wanted)).unwrap_or(0);
        }
    }

    /// The words of a search in this document go on in all of them. Without words the last search comes back.
    pub(crate) fn widen(&mut self, query: String) {
        let last = self.hunt.as_ref().filter(|h| query.is_empty() || h.query == query).map(|h| (h.query.clone(), h.at));
        let (query, at) = last.unwrap_or((query, 0));
        self.search_all(&query);
        self.ui.list = Some(List { query, deep: true, at, ..List::default() });
    }

    /// Looks for the words in a thread, first in the documents that are open.
    pub(crate) fn search_all(&mut self, query: &str) {
        if self.hunt.as_ref().is_some_and(|h| h.query == query) {
            return;
        }
        self.hunt = None;
        if query.trim().chars().count() < 2 {
            return;
        }
        let mut open: Vec<usize> = vec![];
        for rank in 0..3 {
            let of = |(i, p): (usize, &crate::page::Page)| if i == self.now { 0 } else { 2 - p.shown as usize };
            open.extend(self.pages.iter().enumerate().filter(|p| of(*p) == rank).filter_map(|(_, p)| self.wiki.at(p.key)));
        }
        let file = |i: usize| (self.wiki.docs[i].key, self.wiki.docs[i].path.clone());
        let files: Vec<(u64, PathBuf)> = open.iter().copied().chain((0..self.wiki.docs.len()).filter(|i| !open.contains(i))).map(file).collect();
        self.hunt = Some(Hunt::new(query, files, self.wake.clone()));
    }

    /// The lines anew. The cursor stays at its document while titles come in.
    fn refill(&mut self) {
        let Some(mut list) = self.ui.list.take() else { return };
        let here = list.lines.get(list.at).cloned();
        list.lines = if list.deep {
            let mut lines = vec![];
            if let Some(hunt) = self.hunt.as_ref().filter(|h| h.query == list.query) {
                for (i, place) in hunt.found.lock().unwrap().places.iter().enumerate() {
                    lines.push(Line::Place(i));
                    lines.extend((0..place.hits.len()).map(|k| Line::Hit(i, k)));
                }
            }
            Rc::new(lines)
        } else if list.query.trim().is_empty() {
            self.tree()
        } else {
            Rc::new(self.wiki.filter(&list.query, &self.shown()).into_iter().map(|doc| Line::Doc { doc, depth: 0 }).collect())
        };
        let same = here.filter(|l| !list.deep && list.lines.get(list.at) != Some(l)).and_then(|l| list.lines.iter().position(|x| *x == l));
        list.at = same.unwrap_or(list.at).min(list.lines.len().saturating_sub(1));
        list.rev = self.wiki.rev;
        self.ui.list = Some(list);
    }

    /// Titles, folders or places are new.
    pub(crate) fn renew(&mut self) {
        if self.ui.list.as_ref().is_some_and(|l| l.deep || l.rev != self.wiki.rev) {
            self.refill();
        }
    }

    /// The words in the field are others.
    fn asked(&mut self) {
        let Some(list) = &mut self.ui.list else { return };
        (list.at, list.top, list.lines) = (0, 0, Default::default());
        if list.deep {
            let query = list.query.clone();
            self.search_all(&query);
        }
        self.refill();
    }

    pub(crate) fn type_in_list(&mut self, text: &str) {
        if let Some(list) = &mut self.ui.list {
            list.query.push_str(text);
            self.asked();
        }
    }

    pub(crate) fn list_rows(&mut self) -> Vec<Row> {
        self.renew();
        let (height, width) = (self.ui.height(), self.ui.size.0);
        let marks = self.marks();
        let Some(list) = &mut self.ui.list else { return vec![] };
        list.top = list.top.clamp((list.at + 1).saturating_sub(height), list.at);
        let (list, look) = (self.ui.list.as_ref().unwrap(), &self.look);
        if list.lines.is_empty() {
            let hunt = self.hunt.as_ref().filter(|h| h.query == list.query);
            let text = match hunt {
                Some(h) if list.deep && h.busy() => look.t("searching…").into(),
                None if list.deep => look.t("Type what to look for in the texts of all documents").into(),
                _ => look.put("Nothing found: “{}”", &[&list.query]),
            };
            return words(&format!("  {text}"), look.ink(Color::Muted), width.max(1));
        }
        let tail = if list.query.trim().is_empty() { Tail::File } else { Tail::Path };
        list.lines.iter().enumerate().skip(list.top).take(height).map(|(i, line)| {
            let mut row = Row::new();
            let here = i == list.at;
            deco(if here { look.mark(Sign::CursorBar) } else { " " }, look.ink(Color::Cursor), &mut row);
            deco(" ", look.ink(Color::Text), &mut row);
            row.extend(self.line(line, width.saturating_sub(3), &marks, tail));
            if here {
                for cell in row.iter_mut().skip(2).filter(|c| c.ink.fg == look.hue(Color::Text) || c.ink.fg == look.hue(Color::Muted)) {
                    cell.ink = look.ink(Color::Bold).with(BOLD).on(cell.ink.bg);
                }
            }
            row
        }).collect()
    }

    /// What the footer offers in the list, after the words of the user.
    pub(crate) fn list_keys(&self, list: &List) -> Vec<(&str, &str)> {
        let look = &self.look;
        let mut keys = vec![];
        match list.lines.get(list.at) {
            Some(Line::Folder { open, .. }) => keys.push(("Enter", if *open { look.t("close the folder") } else { look.t("open the folder") })),
            Some(_) => keys.push(("Enter", look.t("open"))),
            None => {}
        }
        keys.push(("Tab", if list.deep { look.t("search in names") } else { look.t("search in texts") }));
        keys.push(("Esc", look.t("back")));
        keys
    }

    fn move_to(&mut self, by: i64) {
        let Some(list) = &mut self.ui.list else { return };
        let last = list.lines.len().saturating_sub(1) as i64;
        let mut at = (list.at as i64 + by).clamp(0, last);
        if list.lines.get(at as usize) == Some(&Line::Gap) {
            at = (at + by.signum()).clamp(0, last);
        }
        list.at = at as usize;
    }

    pub(crate) fn list_key(&mut self, key: Key) {
        self.renew();
        let page = self.ui.height().saturating_sub(1) as i64;
        let Some(list) = &mut self.ui.list else { return };
        let line = list.lines.get(list.at).cloned();
        match key.code {
            Code::Esc => self.ui.list = None,
            Code::Char('c' | 'с') if key.ctrl => self.ui.list = None,
            Code::Back if list.query.is_empty() => self.ui.list = None,
            Code::Back => {
                list.query.pop();
                self.asked();
            }
            Code::Tab => {
                list.deep = !list.deep;
                self.asked();
            }
            Code::Enter => self.choose(),
            Code::Up => self.move_to(-1),
            Code::Down => self.move_to(1),
            Code::PageUp => self.move_to(-page),
            Code::PageDown => self.move_to(page),
            Code::Home => self.move_to(i64::from(i32::MIN)),
            Code::End => self.move_to(i64::from(i32::MAX)),
            Code::Left | Code::Right => match line {
                Some(Line::Folder { path, open, .. }) if open == (key.code == Code::Left) => self.wiki.fold(&path, !open),
                Some(Line::Folder { depth, .. } | Line::Doc { depth, .. }) if key.code == Code::Left && depth > 0 => {
                    let above = |l: &Line| matches!(l, Line::Folder { depth: d, .. } if *d < depth);
                    list.at = list.lines[..list.at].iter().rposition(above).unwrap_or(list.at);
                }
                _ => {}
            },
            Code::Char(c) if key.ctrl == key.alt => self.type_in_list(c.encode_utf8(&mut [0; 4])),
            _ => {}
        }
    }

    pub(crate) fn list_mouse(&mut self, mouse: Mouse, header: usize) {
        self.renew();
        match mouse {
            Mouse::Wheel(by) => self.move_to(by as i64),
            Mouse::Press { y, .. } if (header..header + self.ui.height()).contains(&y) => {
                let Some(list) = self.ui.list.as_mut().filter(|l| l.top + y - header < l.lines.len()) else { return };
                list.at = list.top + y - header;
                self.choose();
            }
            _ => {}
        }
    }

    fn choose(&mut self) {
        let Some(list) = &self.ui.list else { return };
        let (at, line) = (list.at, list.lines.get(list.at).cloned());
        let (i, k) = match line {
            Some(Line::Place(i)) => (i, 0),
            Some(Line::Hit(i, k)) => (i, k),
            Some(Line::Doc { doc, .. }) => {
                self.ui.list = None;
                return self.visit_doc(doc);
            }
            Some(line) => return self.go_to(goal(&line)),
            None => return,
        };
        let Some(hunt) = &mut self.hunt else { return };
        hunt.at = at;
        let query = hunt.query.clone();
        let place = hunt.found.lock().unwrap().places.get(i).and_then(|p| Some((p.key, p.hits.get(k)?.block)));
        if let Some((key, block)) = place {
            self.ui.list = None;
            self.go_to_words(key, block, &query);
        }
    }

    /// A place that a search in all documents has found. `n` goes on from there.
    pub(crate) fn go_to_words(&mut self, key: u64, block: u32, words: &str) {
        let Some(path) = self.wiki.at(key).map(|i| self.wiki.docs[i].path.clone()) else { return };
        if key == self.pages[self.now].key {
            self.leave();
        } else if !self.visit(&path) {
            return;
        }
        let page = &mut self.pages[self.now];
        page.at = page.stop(Stop::Block(block.min((page.doc.blocks.len() as u32).saturating_sub(1))));
        self.top();
        let words = words.to_lowercase();
        let at = self.pages[self.now].at;
        self.matching(1, at, &words);
        self.ui.found = words;
    }

    // ------------------------------------------------------------ the documents that link here

    /// One quiet line. The cells of a title know its number.
    pub(crate) fn linked(&self, room: usize) -> Vec<Row> {
        let (look, all) = (&self.look, &self.pages[self.now].linked);
        let mut line = Row::new();
        deco(look.t("linked from:"), look.ink(Color::Dim), &mut line);
        for (i, (_, title)) in all.iter().enumerate().take(LINKED) {
            deco(if i == 0 { " " } else { " · " }, look.ink(Color::Dim), &mut line);
            let from = line.len();
            deco(title, look.ink(Color::Link), &mut line);
            line[from..].iter_mut().for_each(|c| c.at = i as u32);
        }
        if all.len() > LINKED {
            deco(&format!(" {}", look.put("and {} more", &[&(all.len() - LINKED)])), look.ink(Color::Dim), &mut line);
        }
        debug_assert!(NOWHERE as usize > LINKED);
        crate::screen::wrap(&line, room)
    }
}

/// So many that a digit can choose them.
pub const LINKED: usize = 9;
