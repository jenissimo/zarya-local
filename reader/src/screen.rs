//! The reader in the terminal: the text by blocks, notes next to their blocks, keys and mouse.
use crate::compare::difference;
use crate::doc::{Kind, NONE as NOWHERE, Wrap, find};
use crate::field::{Field, Typed};
use crate::look::{BOLD, Color, Do, Ink, NONE, STRIKE, Sign, Size};
use crate::page::{Change, Note, Page, State, Stop};
use crate::list::{Goal, LINKED, List, Tree};
use crate::rows::{self, Cell, Row, dawn, deco, short, wide};
use crate::{Code, Counts, Exit, Key, Mouse, Order, Reader, draw, html, talk};
use std::collections::HashMap;
use std::ops::Range;
use std::rc::Rc;

/// Where the reader draws. It expects an empty sheet and writes no more than it has to.
pub trait Paper {
    /// Columns and rows.
    fn size(&self) -> (usize, usize);
    fn put(&mut self, x: usize, y: usize, ch: char, ink: Ink);
}

/// The name, the line under it, an empty row and the keys.
const FRAME: usize = 4;
const HEADER: usize = 2;
const GUTTER: usize = 3;
/// Rows of an answer that is still being written.
const GROWING: usize = 6;

struct Pick {
    block: u32,
    /// Where the marked range began; without it only the cursor moves.
    from: Option<u32>,
    at: u32,
}

#[derive(Default)]
pub struct View {
    valid: bool,
    /// Width of the left column.
    pub contents: usize,
    /// Document and width of the window for which the place of the contents was chosen.
    chosen: Option<(usize, usize)>,
    left: usize,
    column: usize,
    side: usize,
    room: usize,
    /// For which text and width `body` was measured.
    known: Option<(u32, usize, usize)>,
    /// Rows of each stop without its notes.
    body: Vec<u32>,
    from: Vec<u32>,
    to: Vec<u32>,
    total: u32,
    /// The notes of a stop: in the margin or under it.
    cards: HashMap<usize, Rc<Vec<Row>>>,
    /// Bodies on the screen.
    rows: HashMap<usize, Rc<Vec<Row>>>,
    /// Folded spoilers by the index of their box.
    folded: Vec<bool>,
    /// Stop, row and column of the cursor in the note that is being written.
    pen: Option<(usize, usize, usize)>,
}

/// What a link leads to: an address, or a document that links to this one.
#[derive(Clone)]
enum Link {
    Url(String),
    Back(usize),
}

#[derive(Default)]
pub struct Ui {
    pub size: (usize, usize),
    pub view: View,
    /// The list of all documents, if it is open.
    pub list: Option<List>,
    pub tree: Tree,
    /// The note that is being written.
    pub field: Option<(u32, Field)>,
    /// Enter sends this temporary whole-document note back to the chat.
    pub(crate) revising: bool,
    /// What is being typed after `/`, and where the user was before.
    query: Option<(String, usize, i64)>,
    pub found: String,
    pick: Option<Pick>,
    /// The changed place that shows how it was.
    peek: Option<Stop>,
    added: Vec<Range<u32>>,
    help: bool,
    /// Links of a block to choose from.
    links: Vec<(String, Link)>,
    /// Screen row of the current stop, to keep it still when the text around it changes.
    hold: Option<i64>,
    /// Rows of the cards as they were when the user began to write.
    frozen: Counts,
    press: Option<(u32, u32, bool)>,
    button: usize,
}

impl Ui {
    /// Heights are others.
    pub fn measure(&mut self) {
        self.view.known = None;
        self.view.rows.clear();
        self.view.valid = false;
    }

    /// The text is another one.
    pub fn forget(&mut self) {
        self.measure();
        (self.pick, self.peek) = (None, None);
        self.added.clear();
    }

    /// Another document.
    pub fn turn(&mut self) {
        self.forget();
        (self.hold, self.press) = (None, None);
        self.links.clear();
    }

    pub fn height(&self) -> usize {
        self.size.1.saturating_sub(FRAME).max(1)
    }
}

pub(crate) fn words(text: &str, ink: Ink, room: usize) -> Vec<Row> {
    let mut rows = vec![];
    for line in text.split('\n') {
        let mut row = Row::new();
        deco(line, ink, &mut row);
        rows.extend(wrap(&row, room));
    }
    rows
}

/// Breaks a line at its spaces.
pub(crate) fn wrap(line: &[Cell], room: usize) -> Vec<Row> {
    let mut rows = vec![];
    let mut row = Row::new();
    for mut word in line.split_inclusive(|c| c.ch == ' ') {
        let bare = word.iter().rposition(|c| c.ch != ' ').map_or(0, |i| i + 1);
        if row.len() + bare > room && !row.is_empty() {
            rows.push(std::mem::take(&mut row));
        }
        while word.len() > room.max(1) {
            let (now, rest) = word.split_at(room.max(1));
            row.extend_from_slice(now);
            rows.push(std::mem::take(&mut row));
            word = rest;
        }
        row.extend_from_slice(word);
    }
    rows.push(row);
    rows
}

impl Reader {
    fn page_now(&self) -> &Page {
        &self.pages[self.now]
    }

    /// Before anything around the cursor changes: it stays in its row of the screen.
    pub(crate) fn stale(&mut self) {
        if self.ui.view.valid && self.is_open() {
            let page = &self.pages[self.now];
            self.ui.hold = Some(self.ui.view.from[page.at] as i64 - page.top);
        }
        self.ui.view.valid = false;
    }

    /// Heights have changed: a picture has come, something was folded.
    fn remeasure(&mut self) {
        self.stale();
        self.ui.measure();
    }

    pub(crate) fn pictures(&mut self) {
        if self.artist.as_ref().is_some_and(|a| a.news()) {
            self.remeasure();
        }
    }

    // ------------------------------------------------------------ the text

    /// The box that hides this block, and whether the block is the one that stands for it.
    fn hidden(&self, n: usize) -> Option<(u32, bool)> {
        let doc = &self.page_now().doc;
        let w = *doc.blocks[n].inside.iter().find(|w| self.ui.view.folded.get(**w as usize) == Some(&true))?;
        Some((w, n == 0 || !doc.blocks[n - 1].inside.contains(&w)))
    }

    fn spoiler(&self, w: u32) -> u64 {
        let wraps = &self.page_now().doc.wraps;
        let Wrap::Spoiler(name) = &wraps[w as usize] else { return 0 };
        let before = wraps[..w as usize].iter().filter(|x| matches!(x, Wrap::Spoiler(n) if n == name)).count();
        draw::key(&format!("spoiler {before} {name}"))
    }

    fn tall(&self) -> usize {
        self.ui.height().saturating_sub(2)
    }

    fn picture(&self, text: &str, room: usize) -> Result<Vec<Row>, &'static str> {
        let look = &self.look;
        let page = self.page_now();
        let id = draw::key(text);
        let picture = match self.artist.as_ref().and_then(|a| a.picture(text, self.ui.view.column)) {
            None => return Err(look.t("drawing the diagram…")),
            Some(Err(_)) => return Err(look.t("only the browser can draw this diagram")),
            Some(Ok(p)) => p,
        };
        let shift = page.shift.get(&id).map_or(0, |s| (*s).min(picture.width.saturating_sub(room)));
        let folded = picture.height() > self.tall() && !page.unfolded.contains(&id);
        let mut out = picture.rows(0..if folded { look.number(Size::Fold) } else { picture.height() }, shift, room, look);
        let mut hint = Row::new();
        if folded {
            let all = look.put("{} line in all|{} lines in all", &[&picture.height()]);
            deco(&format!("{} {all}   ", look.mark(Sign::Closed)), look.ink(Color::Dim), &mut hint);
            deco(look.letter(Do::Unfold), look.ink(Color::Key).with(BOLD), &mut hint);
            deco(&format!(" {}   ", look.t("unfold")), look.ink(Color::Dim), &mut hint);
        }
        if picture.width > room {
            deco(&look.put("← → move the diagram: {} of {}", &[&(shift + room), &picture.width]), look.ink(Color::Dim), &mut hint);
        }
        if !hint.is_empty() {
            short(&mut hint, room);
            out.push(hint);
        }
        Ok(out)
    }

    /// The rows of a stop as it stands in the text, `free` columns are there for a wide picture.
    fn body(&self, stop: Stop) -> Vec<Row> {
        let (page, look, view) = (self.page_now(), &self.look, &self.ui.view);
        let peek = self.ui.peek == Some(stop);
        let old_rows = |blocks: Range<usize>, gone: Option<&[Range<u32>]>| {
            let mut out = vec![];
            let Some(old) = page.old() else { return out };
            for o in blocks {
                let frame = rows::frame(old, o, view.column, look, None);
                let room = view.column.saturating_sub(frame.head.len()).max(8);
                let mut part = frame.dress(rows::body(&old.blocks[o], room, look, None));
                for cell in part.iter_mut().flatten() {
                    let struck = cell.at != NOWHERE && gone.is_none_or(|g| g.iter().any(|r| r.contains(&cell.at)));
                    cell.ink = Ink { fg: look.hue(if gone.is_some() && struck { Color::Danger } else { Color::Dim }), bg: NONE, attr: if struck { STRIKE } else { 0 } };
                    cell.at = NOWHERE;
                }
                out.extend(part);
            }
            out
        };
        match stop {
            Stop::Linked => self.linked(view.column),
            Stop::Lost(l) => {
                let lost = &page.lost[l as usize];
                let mut row = Row::new();
                deco(&format!("{} ", look.mark(if peek { Sign::Open } else { Sign::Closed })), look.ink(Color::Danger), &mut row);
                deco(&html::gone(page, lost, look), look.ink(Color::Dim), &mut row);
                short(&mut row, view.column);
                let mut out = vec![row];
                if peek {
                    out.extend(old_rows(lost.blocks.start as usize..lost.blocks.end as usize, None));
                }
                out
            }
            Stop::Block(n) => {
                let n = n as usize;
                let b = &page.doc.blocks[n];
                match self.hidden(n) {
                    Some((w, true)) => return rows::frame(&page.doc, n, view.column, look, Some(w)).top,
                    Some(_) => return vec![],
                    None => {}
                }
                let frame = rows::frame(&page.doc, n, view.column, look, None);
                let room = view.column.saturating_sub(frame.head.len()).max(8);
                let noted = view.side > 0 && page.notes.iter().any(|x| x.block as usize == n);
                let body = match b.kind {
                    Kind::Diagram => self.picture(&b.text, if noted { room } else { view.room.saturating_sub(view.left + frame.head.len()).max(room) }).unwrap_or_else(|why| rows::body(b, room, look, Some(why))),
                    Kind::Wire => rows::body(b, room, look, Some(look.t("a mock-up of a screen, the browser draws it"))),
                    _ => rows::body(b, room, look, None),
                };
                let mut out = vec![];
                if peek {
                    match page.change[n] {
                        Change::Was(o) => {
                            let words = page.old().map(|d| difference(&d.blocks[o as usize].text, &b.text));
                            out = old_rows(o as usize..o as usize + 1, words.as_ref().filter(|w| w.readable).map(|w| &w.gone[..]));
                        }
                        _ => {
                            let mut row = Row::new();
                            deco(look.t("there was nothing here before"), look.ink(Color::Dim), &mut row);
                            out.push(row);
                        }
                    }
                }
                out.extend(frame.dress(body));
                out
            }
        }
    }

    /// One note with everything that was said. `pen` is where the user writes.
    fn card(&self, note: &Note, room: usize, pen: &mut Option<(usize, usize)>) -> Vec<Row> {
        let look = &self.look;
        let room = room.saturating_sub(2).max(8);
        let (dim, text) = (look.ink(Color::Dim), look.ink(Color::Text));
        let writing = self.ui.field.as_ref().filter(|f| f.0 == note.id);
        let color = match note.state {
            _ if writing.is_some() => Color::Cursor,
            _ if !note.draft.is_empty() => Color::Waiting,
            State::Waiting | State::Kept => Color::Waiting,
            State::Running => Color::Running,
            State::Done => Color::Done,
            State::Asked => Color::Agent,
            State::Stopped | State::Sent => Color::Dim,
        };
        let mut out: Vec<Row> = vec![];
        if note.whole && !note.card {
            let title = if writing.is_some() && self.ui.revising {
                look.t("revision request for the whole document")
            } else {
                look.t("about the whole document")
            };
            out.extend(words(title, dim, room));
        }
        if note.gone && !note.quote.is_empty() {
            let mut row = Row::new();
            deco(&note.quote.replace('\n', " "), dim.with(STRIKE), &mut row);
            short(&mut row, room);
            out.push(row);
        }
        for (i, turn) in note.turns.iter().enumerate() {
            if turn.own {
                out.extend(words(&turn.text, text, room));
                continue;
            }
            let mut name = dawn(look.agent(), look);
            if note.unread() && i + 1 == note.turns.len() {
                deco(&format!("  {}", look.t("new answer")), look.ink(Color::Done), &mut name);
            }
            out.push(name);
            let mut said = rows::layout(&turn.text, room, look);
            if note.card && said.len() > look.number(Size::Card) {
                said.truncate(look.number(Size::Card));
                said.extend(words(look.t("… more in the chat"), dim, room));
            }
            out.extend(said);
        }
        if note.asks() {
            for (i, option) in note.options.iter().enumerate() {
                let mut lines = words(option, text, room.saturating_sub(3)).into_iter();
                let mut first = Row::new();
                deco(&format!("{}  ", i + 1), look.ink(Color::Key).with(BOLD), &mut first);
                first.extend(lines.next().unwrap_or_default());
                out.push(first);
                out.extend(lines.map(|l| {
                    let mut row = Row::new();
                    deco("   ", text, &mut row);
                    row.extend(l);
                    row
                }));
            }
        }
        match note.state {
            State::Running => {
                let mut row = Row::new();
                deco(look.agent(), look.ink(Color::Running).with(BOLD), &mut row);
                deco(&format!(" {}", look.put("{} · {} s", &[&note.doing, &note.since.map_or(0, |s| s.elapsed().as_secs())])), look.ink(Color::Muted), &mut row);
                out.push(row);
                if !note.partial.trim().is_empty() {
                    let lines = words(note.partial.trim(), look.ink(Color::Muted), room);
                    out.extend(lines[lines.len().saturating_sub(GROWING)..].iter().cloned());
                }
            }
            State::Waiting => out.extend(words(look.t("queued"), dim, room)),
            State::Stopped => out.extend(words(look.t("stopped, goes to the agent when you close"), dim, room)),
            State::Sent => out.extend(words(look.t("sent to the agent, the answer comes in the chat"), dim, room)),
            _ => {}
        }
        if let Some((_, field)) = writing {
            let (lines, (x, y)) = field.show(room);
            *pen = Some((out.len() + y, x + 2));
            for line in lines {
                let mut row = Row::new();
                deco(&line, text, &mut row);
                out.push(row);
            }
        } else if !note.draft.is_empty() {
            out.extend(words(&note.draft, text, room));
            out.extend(words(look.t("not sent"), look.ink(Color::Waiting), room));
        }
        // While the user writes, the other cards keep their height.
        if self.ui.field.is_some()
            && writing.is_none()
            && let Some(high) = self.ui.frozen.get(&note.id)
        {
            out.resize(*high, Row::new());
        }
        let mut bar = Row::new();
        deco(&format!("{} ", look.mark(Sign::NoteBar)), look.ink(color), &mut bar);
        out.into_iter().map(|line| [&bar[..], &line].concat()).collect()
    }

    // ------------------------------------------------------------ the layout

    /// As wide as the longest heading, but narrower if that leaves place for notes in the margin.
    fn place_of_contents(&self, width: usize) -> usize {
        let (look, doc) = (&self.look, &self.page_now().doc);
        let heads = doc.blocks.iter().enumerate().filter_map(|(n, b)| match doc.level(n) {
            level @ 1..=3 => Some(wide(&b.text) + level as usize * 2 + 4),
            _ => None,
        });
        // With a list of documents it is the same for each of them.
        let list = self.wiki.docs.len() > 1;
        if width < look.number(Size::ContentsFrom) || !list && heads.clone().count() < 2 {
            return 0;
        }
        let least = look.number(Size::ContentsMin);
        let natural = if list { look.number(Size::List).max(least) } else { heads.max().unwrap_or(0).clamp(least, look.number(Size::ContentsMax).max(least)) };
        let beside = width.saturating_sub(GUTTER + 1 + look.number(Size::Column) + look.number(Size::MarginMin));
        if beside >= least { natural.min(beside) } else { natural }
    }

    pub(crate) fn layout(&mut self) {
        if self.ui.view.valid {
            return;
        }
        if self.ui.size == (0, 0) {
            self.ui.size = (100, 30);
        }
        let (width, look) = (self.ui.size.0, &self.look);
        let mut view = std::mem::take(&mut self.ui.view);
        // Once chosen it stays, so that the text does not move sideways when a heading changes.
        if view.contents == 0 || view.chosen != Some((self.now, width)) {
            view.contents = self.place_of_contents(width);
            view.chosen = Some((self.now, width));
        }
        view.room = width.saturating_sub(view.contents + GUTTER + 1).max(8);
        view.column = look.number(Size::Column).clamp(20, 400).min(view.room);
        let free = view.room - view.column;
        view.side = if free >= look.number(Size::MarginMin) { (free - 3).min(look.number(Size::MarginMax)) } else { 0 };
        view.left = if view.side > 0 { 0 } else { free / 2 };
        let page = &self.pages[self.now];
        view.cards.clear();
        view.pen = None;
        let known = Some((page.rev, view.column, view.room));
        let measure = view.known != known;
        if measure {
            view.rows.clear();
            view.known = known;
        }
        self.ui.view = view;
        if measure {
            self.ui.view.folded = (0..self.page_now().doc.wraps.len() as u32).map(|w| matches!(self.page_now().doc.wraps[w as usize], Wrap::Spoiler(_)) && !self.page_now().unfolded.contains(&self.spoiler(w))).collect();
            self.ui.view.body = self.page_now().stops.iter().map(|s| self.body(*s).len() as u32).collect();
        }

        let page = self.page_now();
        // The notes of a folded place stand at the row that is left of it.
        let mut cards: HashMap<usize, Vec<Row>> = HashMap::new();
        let mut pen = None;
        for note in &page.notes {
            let mut n = note.block as usize;
            if let Some((w, false)) = self.hidden(n) {
                n = (0..n).rev().take_while(|n| page.doc.blocks[*n].inside.contains(&w)).last().unwrap_or(n);
            }
            let at = page.stop(Stop::Block(n as u32));
            let mut spot = None;
            let rows = self.card(note, if self.ui.view.side > 0 { self.ui.view.side } else { self.ui.view.column - 2 }, &mut spot);
            let all = cards.entry(at).or_default();
            if !all.is_empty() {
                all.push(Row::new());
            }
            if let Some((y, x)) = spot {
                pen = Some((at, all.len() + y, x));
            }
            all.extend(rows);
        }
        let (mut from, mut to) = (vec![], vec![]);
        let side = self.ui.view.side > 0;
        // A long note in the margin goes on next to the blocks below, until one of them needs the place.
        let (mut row, mut beside) = (0u32, 0u32);
        for (i, stop) in page.stops.iter().enumerate() {
            let body = self.ui.view.body[i];
            let notes = cards.get(&i).map_or(0, |c| c.len() as u32);
            let (broad, gap) = match stop {
                Stop::Lost(l) => (false, (i > 0 && (page.lost[*l as usize].before as usize >= page.doc.blocks.len() || rows::gap(&page.doc, page.lost[*l as usize].before as usize) > 0)) as u32),
                Stop::Linked => (false, 2),
                Stop::Block(n) => (page.doc.blocks[*n as usize].kind == Kind::Diagram, if body == 0 { 0 } else { rows::gap(&page.doc, *n as usize) as u32 }),
            };
            if notes > 0 || broad && beside > 0 {
                row += beside;
                beside = 0;
            }
            row += gap;
            beside = beside.saturating_sub(gap);
            from.push(row);
            if side && notes > 0 {
                beside = notes + 1;
            }
            row += body;
            beside = beside.saturating_sub(body);
            if !side {
                row += notes;
            }
            to.push(row + if notes > 0 { beside } else { 0 });
        }
        let view = &mut self.ui.view;
        (view.from, view.to, view.total) = (from, to, row + beside);
        view.cards = cards.into_iter().map(|(i, c)| (i, Rc::new(c))).collect();
        view.pen = pen;
        view.valid = true;
        let page = &mut self.pages[self.now];
        page.at = page.at.min(page.stops.len() - 1);
        if let Some(hold) = self.ui.hold.take() {
            page.top = self.ui.view.from[page.at] as i64 - hold;
        }
    }

    fn within(&self, top: i64) -> i64 {
        top.min(self.ui.view.total as i64 - self.ui.height() as i64).max(0)
    }

    fn rows_of(&mut self, i: usize) -> Rc<Vec<Row>> {
        if let Some(rows) = self.ui.view.rows.get(&i) {
            return rows.clone();
        }
        if self.ui.view.rows.len() > 200 {
            self.ui.view.rows.clear();
        }
        let rows = Rc::new(self.body(self.page_now().stops[i]));
        self.ui.view.rows.insert(i, rows.clone());
        rows
    }

    /// The stop in a row of the whole text, and the row inside of it.
    fn at_row(&self, row: i64) -> Option<(usize, usize)> {
        let view = &self.ui.view;
        let row = u32::try_from(row).ok().filter(|r| *r < view.total)?;
        let i = view.from.partition_point(|f| *f <= row).checked_sub(1)?;
        // Hidden blocks have no rows, the one before them owns the place.
        let i = (0..=i).rev().find(|i| view.body[*i] > 0)?;
        Some((i, (row - view.from[i]) as usize))
    }

    // ------------------------------------------------------------ the screen

    /// Draws everything. The result is the place for the cursor of the terminal, if the user is writing something.
    pub fn draw(&mut self, paper: &mut dyn Paper) -> Option<(usize, usize)> {
        if !self.is_open() {
            return None;
        }
        let size = paper.size();
        if self.ui.size != size {
            self.stale();
            self.ui.size = size;
        }
        self.pictures();
        if self.said.as_ref().is_some_and(|s| s.1.elapsed() >= crate::SAYING) {
            self.said = None;
        }
        // Only the clock of the agent moves here, so its card is laid out again.
        if self.running.is_some() {
            self.stale();
        }
        self.layout();
        let (width, high) = size;
        let mut put = |x: usize, y: usize, row: &[rows::Cell], until: usize| {
            for (i, cell) in row.iter().enumerate() {
                if y < high && x + i < until.min(width) && cell.ch != '\0' && x + i + rows::width(cell.ch) <= until.min(width) {
                    paper.put(x + i, y, cell.ch, cell.ink);
                }
            }
        };
        let height = self.ui.height();
        let top = self.page_now().top;
        for (y, row) in self.header(width).into_iter().enumerate() {
            put(0, y, &row, width);
        }
        let mut cursor = None;
        if self.ui.help {
            for (y, row) in self.help().into_iter().take(height).enumerate() {
                put(2, y + HEADER, &row, width);
            }
        } else if self.ui.list.is_some() {
            for (y, row) in self.list_rows().into_iter().take(height).enumerate() {
                put(0, y + HEADER, &row, width);
            }
        } else {
            if self.ui.view.contents > 0 {
                for (y, (_, row)) in self.column().into_iter().enumerate() {
                    put(0, y + HEADER, &row, self.ui.view.contents);
                }
            }
            let (contents, left, column, side) = (self.ui.view.contents, self.ui.view.left, self.ui.view.column, self.ui.view.side);
            let (bars, text) = (contents + left, contents + left + GUTTER);
            for y in 0..height {
                let Some((i, inside)) = self.at_row(top + y as i64) else { continue };
                let body = self.rows_of(i);
                let page = self.page_now();
                let stop = page.stops[i];
                let mut row = Row::new();
                let own = inside < body.len() || side == 0 && inside < body.len() + self.ui.view.cards.get(&i).map_or(0, |c| c.len());
                if own {
                    deco(if i == page.at { self.look.mark(Sign::CursorBar) } else { " " }, self.look.ink(Color::Cursor), &mut row);
                    let fresh = matches!(stop, Stop::Block(n) if page.change[n as usize] != Change::None);
                    deco(if fresh { self.look.mark(Sign::FreshBar) } else { " " }, self.look.ink(Color::Fresh), &mut row);
                    put(bars, y + HEADER, &row, bars + 2);
                }
                if let Some(line) = body.get(inside) {
                    let line = self.marked(stop, line);
                    let edge = if side > 0 && self.ui.view.cards.contains_key(&i) { text + column } else { width };
                    put(text, y + HEADER, &line, edge);
                } else if side == 0
                    && let Some(line) = self.ui.view.cards.get(&i).and_then(|c| c.get(inside - body.len()))
                {
                    put(text + 2, y + HEADER, line, width);
                }
            }
            if side > 0 {
                for (i, card) in &self.ui.view.cards {
                    let from = self.ui.view.from[*i] as i64 - top;
                    for (k, line) in card.iter().enumerate() {
                        let y = from + k as i64;
                        if (0..height as i64).contains(&y) {
                            put(text + column + 3, y as usize + HEADER, line, width);
                        }
                    }
                }
            }
            if let Some((i, y, x)) = self.ui.view.pen {
                let below = if side > 0 { 0 } else { self.ui.view.body[i] as i64 };
                let y = self.ui.view.from[i] as i64 + below + y as i64 - top;
                if (0..height as i64).contains(&y) {
                    cursor = Some((if side > 0 { text + column + 3 } else { text + 2 } + x, y as usize + HEADER));
                }
            }
        }
        if high > FRAME {
            let (keys, pen) = self.keys(width);
            put(0, high - 1, &keys, width);
            cursor = cursor.or(pen.map(|x| (x, high - 1)));
        }
        cursor.filter(|c| c.0 < width && c.1 < high)
    }

    /// Notes, matches and what is marked right now get another ground.
    fn marked(&self, stop: Stop, line: &Row) -> Row {
        let mut line = line.clone();
        let Stop::Block(n) = stop else { return line };
        let page = self.page_now();
        let text = &page.doc.blocks[n as usize].text;
        let mut ranges: Vec<(Range<u32>, Color)> = page.notes.iter().filter(|x| x.block == n && x.from < x.to).map(|x| (x.from..x.to, Color::Noted)).collect();
        if !self.ui.found.is_empty() {
            ranges.extend(find(text, &self.ui.found).into_iter().map(|r| (r, Color::Found)));
        }
        if let Some(p) = self.ui.pick.as_ref().filter(|p| p.block == n) {
            ranges.push((picked(text, p), Color::Chosen));
        }
        let caret = self.ui.pick.as_ref().filter(|p| p.block == n).map(|p| p.at);
        let peek = self.ui.peek == Some(stop);
        if ranges.is_empty() && caret.is_none() && !peek {
            return line;
        }
        for cell in line.iter_mut().filter(|c| c.at != NOWHERE) {
            if peek && self.ui.added.iter().any(|r| r.contains(&cell.at)) {
                cell.ink = Ink { fg: self.look.hue(Color::Fresh), ..cell.ink.with(BOLD) };
            }
            if let Some((_, color)) = ranges.iter().rev().find(|r| r.0.contains(&cell.at)) {
                cell.ink.bg = self.look.hue(*color);
            }
            if caret == Some(cell.at) {
                cell.ink = Ink { fg: self.look.hue(Color::ButtonText), bg: self.look.hue(Color::Cursor), attr: BOLD };
            }
        }
        line
    }

    fn header(&mut self, width: usize) -> Vec<Row> {
        let (look, page) = (&self.look, &self.pages[self.now]);
        let total = self.ui.view.total.max(1) as f32;
        let share = ((page.top + self.ui.height() as i64) as f32 / total).clamp(0.0, 1.0);
        let mut row = Row::new();
        deco(" ", look.ink(Color::Text), &mut row);
        let name = talk::name(&self.root, &page.path);
        let (folder, file) = name.rsplit_once('/').map_or(("", name.as_str()), |(a, b)| (a, b));
        // Many a project has several files with the same name.
        if !folder.is_empty() && width > 60 + folder.len() + file.len() {
            deco(&format!("{folder}/"), look.ink(Color::Dim), &mut row);
        }
        row.extend(dawn(file, look));
        let [asks, news, changed, _] = page.waits();
        let mut facts: Vec<(Color, String)> = self.number().map(|n| (Color::Dim, n)).into_iter().collect();
        facts.extend(self.needs(&[asks, news, changed, 0]).into_iter().map(|n| (n.0, n.2)));
        facts.push((Color::Dim, format!("{}%", (share * 100.0).round())));
        for (i, (color, text)) in facts.iter().enumerate() {
            deco(if i == 0 { "  " } else { " · " }, look.ink(Color::Dim), &mut row);
            deco(text, look.ink(*color), &mut row);
        }
        let mut button = Row::new();
        deco(&format!(" {} · {} ", look.letter(Do::Browser), look.t("open in the browser")), Ink { fg: look.hue(Color::ButtonText), bg: look.hue(Color::Button), attr: BOLD }, &mut button);
        if width < button.len() + 20 {
            button.clear();
        }
        let room = width - button.len();
        short(&mut row, room.saturating_sub(1));
        row.resize(room, rows::Cell { ch: ' ', ink: look.ink(Color::Text), at: NOWHERE });
        self.ui.button = room;
        row.extend(button);
        let read = (width as f32 * share).round() as usize;
        let mut line = Row::new();
        for x in 0..width {
            let ink = if x < read { Ink { fg: look.dawn(x as f32 / width.max(2) as f32), ..look.ink(Color::Text) } } else { look.ink(Color::Rule) };
            deco(look.mark(if x < read { Sign::HeadLine } else { Sign::Line }), ink, &mut line);
        }
        vec![row, line]
    }

    /// Only keys that do something now, at most six, the rest is behind `?`.
    fn keys(&self, width: usize) -> (Row, Option<usize>) {
        let (look, page) = (&self.look, self.page_now());
        let (name, what) = (look.ink(Color::Key).with(BOLD), look.ink(Color::Muted));
        let mut row = Row::new();
        let one = |key: &str, text: &str, row: &mut Row| {
            deco(if row.is_empty() { " " } else { "   " }, what, row);
            deco(key, name, row);
            deco(&format!(" {text}"), what, row);
        };
        if let Some((query, ..)) = &self.ui.query {
            deco(" /", name, &mut row);
            deco(query, look.ink(Color::Text), &mut row);
            let pen = row.len();
            deco("  ", what, &mut row);
            if let Some((text, _)) = self.said.as_ref().filter(|_| !query.is_empty()) {
                deco(text, look.ink(Color::Warning), &mut row);
            } else {
                one("Enter", look.t("stay here"), &mut row);
            }
            if self.wiki.docs.len() > 1 {
                one("Tab", look.t("search in all documents"), &mut row);
            }
            one("Esc", look.t("cancel"), &mut row);
            short(&mut row, width);
            return (row, Some(pen));
        }
        if let Some((text, _)) = &self.said {
            deco(&format!(" {text}"), look.ink(Color::Warning), &mut row);
            short(&mut row, width);
            return (row, None);
        }
        if let Some(list) = &self.ui.list {
            deco(&format!(" {} ", look.letter(if list.deep { Do::Search } else { Do::File })), name, &mut row);
            deco(&list.query, look.ink(Color::Text), &mut row);
            let pen = row.len();
            deco("  ", what, &mut row);
            let mut keys = row.clone();
            for (key, text) in self.list_keys(list) {
                one(key, text, &mut keys);
            }
            let hint = look.t("type a few letters of a title or a path");
            if list.query.is_empty() && !list.deep && keys.len() + wide(hint) <= width {
                deco(hint, look.ink(Color::Dim), &mut row);
            }
            row.extend_from_slice(&keys[pen + 2..]);
            short(&mut row, width);
            return (row, Some(pen));
        }
        if !self.ui.links.is_empty() {
            for (i, (text, _)) in self.ui.links.iter().enumerate() {
                one(&(i + 1).to_string(), text, &mut row);
            }
            short(&mut row, width);
            return (row, None);
        }
        let key = |d: Do| look.letter(d).to_string();
        let here = page.here();
        let mut left: Vec<(String, &str)> = vec![];
        let last = if self.ui.field.is_some() {
            left.push(("Enter".into(), if self.ui.revising { look.t("send to chat") } else { look.t("send") }));
            left.push(("Shift+Enter".into(), look.t("new line")));
            if self.ui.revising { look.t("cancel") } else { look.t("keep for later") }
        } else if let Some(pick) = &self.ui.pick {
            left.push(("Enter".into(), if pick.from.is_some() { look.t("note on the selection") } else { look.t("note on the word") }));
            left.push((if pick.from.is_some() { "← → ↑ ↓".into() } else { format!("Shift+→, {}", key(Do::Select)) }, look.t("select")));
            look.t("cancel")
        } else if self.ui.help {
            look.t("back")
        } else if self.ui.peek.is_some() && self.ui.peek == page.stops.get(page.at).copied() {
            left.push((key(Do::Revert), look.t("put it back")));
            left.push((key(Do::Old), look.t("hide")));
            look.t("hide")
        } else {
            let notes: Vec<&Note> = page.notes.iter().filter(|n| Some(n.block) == here && !n.whole).collect();
            if let Some(n) = notes.iter().rev().find(|n| n.asks() && !n.options.is_empty()) {
                left.push((if n.options.len() > 1 { format!("1–{}", n.options.len()) } else { "1".into() }, look.t("answer")));
            }
            if let Some(n) = here {
                let what = match notes.last() {
                    Some(n) if !n.draft.is_empty() => look.t("open the note"),
                    Some(n) if n.asks() => look.t("own answer"),
                    Some(n) if n.state == State::Done => look.t("answer"),
                    _ if page.doc.level(n as usize) > 0 => look.t("note on the section"),
                    _ => look.t("note"),
                };
                left.push(("Enter".into(), what));
            }
            if page.stops.get(page.at).is_some_and(|s| page.stamp(*s).is_some()) {
                left.push((key(Do::Old), look.t("how it was")));
            }
            if !self.ui.found.is_empty() {
                left.push((key(Do::Next), look.t("next")));
            } else if page.notes.iter().any(|n| n.asks()) {
                left.push((key(Do::Next), look.t("to the question")));
            } else if page.notes.iter().any(|n| n.unread()) {
                left.push((key(Do::Next), look.t("to the new answer")));
            } else if page.unseen() > 0 {
                left.push((key(Do::Next), look.t("to the change")));
            } else if self.elsewhere() {
                left.push((key(Do::Next), look.t("to the other document")));
            }
            if self.running.is_some() {
                left.push((key(Do::Stop), look.t("stop")));
            }
            if here.is_some_and(|n| self.foldable(n as usize).is_some()) {
                left.push((key(Do::Unfold), look.t("unfold")));
            }
            if here.is_some_and(|n| page.doc.blocks[n as usize].spans.iter().any(|s| s.link > 0)) || page.stops.get(page.at) == Some(&Stop::Linked) {
                left.push((key(Do::Follow), look.t("follow the link")));
            }
            if !self.back.is_empty() {
                left.push(("Backspace".into(), look.t("back")));
            }
            if self.wiki.docs.len() > 1 && self.ui.view.contents == 0 {
                left.push((key(Do::File), look.t("documents")));
            }
            left.push(("Tab".into(), look.t("section")));
            left.push((key(Do::Search), look.t("find")));
            let shown = self.pages.iter().filter(|p| p.shown).count();
            left.truncate(if shown > 0 { 2 } else { 3 });
            left.push((key(Do::Revise), look.t("revise")));
            if shown > 0 {
                left.push((key(Do::Accept), if shown > 1 { look.t("accept all, do it") } else { look.t("accept, do it") }));
            }
            left.push((key(Do::Help), look.t("all keys")));
            if self.ui.found.is_empty() { look.t("close") } else { look.t("end the search") }
        };
        let mut right = Row::new();
        one("Esc", last, &mut right);
        for (k, text) in left {
            let mut next = row.clone();
            one(&k, text, &mut next);
            if next.len() + right.len() + 1 > width {
                break;
            }
            row = next;
        }
        row.resize(width.saturating_sub(right.len() + 1).max(row.len()), rows::Cell { ch: ' ', ink: what, at: NOWHERE });
        row.extend(right);
        (row, None)
    }

    fn help(&self) -> Vec<Row> {
        let look = &self.look;
        let k = |d: Do| look.letter(d).to_string();
        let all = [
            (look.put("↑ ↓ or {} {}", &[&k(Do::Up), &k(Do::Down)]), look.t("by paragraphs; Space, PgUp and PgDn turn pages, Home and End go to the start and the end")),
            ("Tab, Shift+Tab".into(), look.t("to the next and the previous section")),
            ("Enter".into(), look.t("note on the paragraph or section, answer to the agent; Enter sends, Esc keeps it until you close")),
            (k(Do::Select), look.t("select words: arrows move, Shift extends, Ctrl jumps by words; the mouse works too")),
            (k(Do::Whole), look.t("note on the whole document")),
            (k(Do::Revise), look.t("request changes to the whole document and return to chat without accepting")),
            (k(Do::Drop), look.t("remove the note")),
            ("1 – 4".into(), look.t("answer a question of the agent with one of its options")),
            (k(Do::Next), look.t("what waits for you: questions, then new answers, then changes; the next match while you search")),
            (look.put("{}, then {}", &[&k(Do::Old), &k(Do::Revert)]), look.t("how it was before the change, then put the old text back")),
            (k(Do::Stop), look.t("stop the agent")),
            (k(Do::Accept), look.t("accept the document: the agent starts to work by it, kept notes go along")),
            (k(Do::Search), look.t("find, then Tab: the same words in all documents")),
            (k(Do::Follow), look.t("open a link; Backspace goes back")),
            (k(Do::File), look.t("all documents: type letters of a title or a path, Enter opens")),
            (format!("{} {} {} {}", look.mark(Sign::Asks), look.mark(Sign::News), look.mark(Sign::Changed), look.mark(Sign::Kept)), look.t("next to a document: questions, new answers, changes, notes not sent")),
            (k(Do::Unfold), look.t("unfold or fold a diagram and a spoiler; ← → move a wide diagram")),
            (k(Do::Edit), look.t("open this place in the editor")),
            (k(Do::Browser), look.t("open in the browser")),
            (look.put("Esc or {}", &[&k(Do::Close)]), look.t("close, kept notes go to the agent as one message")),
        ];
        let column = all.iter().map(|(a, _)| wide(a)).max().unwrap_or(0);
        let mut out = vec![Row::new()];
        let room = self.ui.size.0.saturating_sub(column + 7).max(20);
        for (key, what) in all {
            for (i, line) in words(what, look.ink(Color::Text), room).into_iter().enumerate() {
                let mut row = Row::new();
                let name = if i == 0 { key.as_str() } else { "" };
                deco(&format!("{}{name}   ", " ".repeat(column - wide(name))), look.ink(Color::Key).with(BOLD), &mut row);
                row.extend(line);
                out.push(row);
            }
        }
        out
    }

    // ------------------------------------------------------------ moving

    fn reveal(&mut self, end: bool) {
        self.layout();
        let (at, height) = (self.page_now().at, self.ui.height() as i64);
        let (start, stop) = (self.ui.view.from[at] as i64, self.ui.view.to[at] as i64);
        let mut top = self.page_now().top.max(stop + 2 - height);
        if !end || stop - start < height {
            top = top.min(start - 2);
        }
        self.pages[self.now].top = self.within(top);
    }

    /// The current stop goes to the top of the screen, as after a jump.
    pub(crate) fn top(&mut self) {
        self.open_here();
        self.ui.hold = None;
        self.layout();
        self.pages[self.now].top = self.within(self.ui.view.from[self.page_now().at] as i64 - 2);
    }

    /// A document that comes back from the shelf knows its place, but not how the screen looked.
    pub(crate) fn appear(&mut self) {
        let page = self.page_now();
        if page.top == 0 && page.at > 2 {
            self.layout();
            if self.ui.view.from[self.page_now().at] as usize >= self.ui.height() {
                self.top();
            }
        }
    }

    /// A folded spoiler opens when somebody has to go into it.
    fn open_here(&mut self) {
        self.layout();
        while let Some(n) = self.page_now().here()
            && let Some((w, false)) = self.hidden(n as usize)
        {
            let key = self.spoiler(w);
            self.pages[self.now].unfolded.insert(key);
            self.remeasure();
            self.layout();
        }
    }

    fn go(&mut self, at: usize) {
        let page = &mut self.pages[self.now];
        page.at = at.min(page.stops.len() - 1);
        self.open_here();
        self.reveal(false);
    }

    /// The next stop that can be seen.
    fn neighbour(&self, from: usize, by: i64) -> Option<usize> {
        let mut at = from as i64 + by;
        while (0..self.ui.view.body.len() as i64).contains(&at) {
            if self.ui.view.body[at as usize] > 0 {
                return Some(at as usize);
            }
            at += by;
        }
        None
    }

    /// A block that is higher than the screen gets scrolled first.
    fn step_by(&mut self, by: i64) {
        self.layout();
        let (at, top, height) = (self.page_now().at, self.page_now().top, self.ui.height() as i64);
        let hidden = if by > 0 { self.ui.view.to[at] as i64 > top + height } else { (self.ui.view.from[at] as i64) < top };
        if hidden {
            self.pages[self.now].top = self.within(top + by * (height + 2) / 3);
        } else if let Some(next) = self.neighbour(at, by) {
            self.go(next);
        }
    }

    fn scroll(&mut self, by: i64) {
        self.layout();
        let height = self.ui.height() as i64;
        let top = self.within(self.page_now().top + by);
        let view = &self.ui.view;
        let mut at = self.page_now().at;
        let seen = |i: &usize| view.body[*i] > 0 && (view.from[*i] as i64) < top + height && view.to[*i] as i64 > top;
        if !seen(&at) {
            at = if view.from[at] as i64 >= top + height { (0..view.body.len()).rev().find(seen) } else { (0..view.body.len()).find(seen) }.unwrap_or(at);
        }
        let page = &mut self.pages[self.now];
        (page.top, page.at) = (top, at);
    }

    fn turn_page(&mut self, by: i64) {
        self.layout();
        let before = self.page_now().top;
        self.scroll(by * (self.ui.height() as i64 - 2).max(1));
        let (page, view, height) = (&self.pages[self.now], &self.ui.view, self.ui.height() as i64);
        let at = if page.top == before {
            if by > 0 { (0..view.body.len()).rev().find(|i| view.body[*i] > 0) } else { Some(0) }
        } else {
            (0..view.body.len()).find(|i| view.body[*i] > 0 && view.from[*i] as i64 >= page.top).filter(|i| (view.from[*i] as i64) < page.top + height)
        };
        if let Some(at) = at {
            self.pages[self.now].at = at;
        }
    }

    fn seek(&mut self, by: i64, from: usize, fits: impl Fn(&Page, Stop) -> bool) -> bool {
        let page = self.page_now();
        let all = page.stops.len() as i64;
        let next = (0..all).map(|i| (from as i64 + i * by).rem_euclid(all) as usize).find(|i| fits(page, page.stops[*i]));
        next.map(|at| self.go(at)).is_some()
    }

    pub(crate) fn matching(&mut self, by: i64, from: usize, wanted: &str) -> bool {
        if !self.seek(by, from, |p, s| matches!(s, Stop::Block(n) if !find(&p.doc.blocks[n as usize].text, wanted).is_empty())) {
            return false;
        }
        // In a long block the words themselves have to be seen.
        let Some(n) = self.page_now().here() else { return true };
        let place = find(&self.page_now().doc.blocks[n as usize].text, wanted)[0].start;
        let at = self.page_now().at;
        let rows = self.rows_of(at);
        if let Some(y) = rows.iter().position(|r| r.iter().any(|c| c.at == place)) {
            let (row, height) = (self.ui.view.from[at] as i64 + y as i64, self.ui.height() as i64);
            let top = self.page_now().top;
            if row < top || row + 2 > top + height {
                self.pages[self.now].top = self.within(row - height / 3);
            }
        }
        true
    }

    /// Goes to what waits for the user: questions of the agent, then new answers, then changed places.
    pub(crate) fn need(&mut self) {
        for again in [false, true] {
            for k in 0..self.pages.len() {
                let i = (self.now + k) % self.pages.len();
                let page = &self.pages[i];
                let from = if k == 0 { page.at + 1 } else { 0 };
                let visited = &self.visited;
                let all = page.stops.len();
                let next = |fits: &dyn Fn(Stop) -> bool| (0..all).map(|s| (from + s) % all).find(|s| fits(page.stops[*s]));
                let note = |s: Stop, wanted: &dyn Fn(&Note) -> bool| matches!(s, Stop::Block(n) if page.notes.iter().any(|x| x.block == n && wanted(x)));
                let at = next(&|s| note(s, &|x| x.asks() && !visited.contains(&x.id)))
                    .or_else(|| next(&|s| note(s, &Note::unread)))
                    .or_else(|| next(&|s| page.stamp(s).is_some_and(|h| !page.seen.contains(&h))));
                if let Some(at) = at {
                    if i != self.now {
                        self.turn(i);
                    }
                    self.go(at);
                    self.arrive();
                    return;
                }
            }
            if self.visited.is_empty() || again {
                break;
            }
            self.visited.clear();
        }
        self.say(self.look.t("Nothing else waits for you"));
    }

    /// The user is at a place: its answer is read, its change is seen.
    fn arrive(&mut self) {
        if !self.is_open() {
            return;
        }
        let page = &mut self.pages[self.now];
        let Some(stop) = page.stops.get(page.at).copied() else { return };
        if let Some(stamp) = page.stamp(stop) {
            page.seen.insert(stamp);
        }
        if let Stop::Block(n) = stop {
            for note in page.notes.iter_mut().filter(|x| x.block == n) {
                if note.unread() {
                    note.read = true;
                    self.unsaved = true;
                    self.ui.view.cards.clear();
                    self.ui.view.known = None;
                    self.ui.view.valid = false;
                }
                if note.asks() {
                    self.visited.insert(note.id);
                }
            }
        }
    }

    /// Something waits, but only in another open document.
    pub(crate) fn elsewhere(&self) -> bool {
        let waits = |p: &Page| p.waits()[..3] != [0; 3];
        !waits(self.page_now()) && self.pages.iter().any(waits)
    }

    /// The place among the documents that the agent has shown.
    pub(crate) fn number(&self) -> Option<String> {
        let all = self.shown();
        let at = all.iter().position(|k| *k == self.page_now().key).filter(|_| all.len() > 1)?;
        Some(self.look.put("{} of {}", &[&(at + 1), &all.len()]))
    }

    // ------------------------------------------------------------ writing

    fn open_field(&mut self, id: u32) {
        self.stale();
        let room = if self.ui.view.side > 0 { self.ui.view.side } else { self.ui.view.column.saturating_sub(2) };
        self.ui.frozen = self.page_now().notes.iter().map(|n| (n.id, self.card(n, room, &mut None).len())).collect();
        let draft = self.pages[self.now].note(id).map(|n| std::mem::take(&mut n.draft)).unwrap_or_default();
        self.ui.field = Some((id, Field::new(&draft)));
        self.ui.pick = None;
        self.reveal(true);
    }

    /// Enter: a kept note opens again, words of the agent get an answer, anything else begins a new note.
    fn write_here(&mut self) {
        let Some(n) = self.page_now().here() else { return };
        self.layout();
        if let Some(p) = self.ui.pick.take().filter(|p| p.block == n) {
            let range = picked(&self.page_now().doc.blocks[n as usize].text, &p);
            let id = self.add(self.now, n, range.start, range.end, false);
            return self.open_field(id);
        }
        let last = self.page_now().notes.iter().rev().find(|x| x.block == n && !x.whole);
        let id = match last {
            Some(x) if self.running == Some(x.id) => return self.say(self.look.t("The agent is answering this note right now")),
            Some(x) if !x.draft.is_empty() || matches!(x.state, State::Asked | State::Done) => x.id,
            _ => self.add(self.now, n, 0, 0, false),
        };
        self.open_field(id);
    }

    pub(crate) fn close_field(&mut self, send: bool) {
        if self.ui.revising && send && self.ui.field.as_ref().is_some_and(|(_, field)| field.text().is_empty()) {
            return;
        }
        let Some((id, field)) = self.ui.field.take() else { return };
        self.stale();
        self.ui.frozen.clear();
        if std::mem::take(&mut self.ui.revising) {
            if send {
                // Keep this note with any pending margin drafts. Closing
                // collects them all in one letter before next() can run.
                self.write(id, &field.text(), false);
                return self.end(Exit::Revise);
            }
            self.discard(id);
        } else {
            self.write(id, &field.text(), send);
        }
        if self.late {
            self.reload();
        }
    }

    fn foldable(&self, n: usize) -> Option<u64> {
        if let Some((w, _)) = self.hidden(n) {
            return Some(self.spoiler(w));
        }
        let page = self.page_now();
        let b = &page.doc.blocks[n];
        if b.kind == Kind::Diagram
            && let Some(Ok(p)) = self.artist.as_ref().and_then(|a| a.picture(&b.text, self.ui.view.column))
            && p.height() > self.tall()
        {
            return Some(draw::key(&b.text));
        }
        b.inside.iter().rev().find(|w| matches!(page.doc.wraps[**w as usize], Wrap::Spoiler(_))).map(|w| self.spoiler(*w))
    }

    fn fold(&mut self) {
        let Some(key) = self.page_now().here().and_then(|n| self.foldable(n as usize)) else { return };
        self.stale();
        let page = &mut self.pages[self.now];
        if !page.unfolded.remove(&key) {
            page.unfolded.insert(key);
        }
        self.remeasure();
        self.layout();
        // The block may have vanished into its spoiler.
        if let Some(n) = self.page_now().here()
            && let Some((w, false)) = self.hidden(n as usize)
        {
            let page = self.page_now();
            let first = (0..n as usize).rev().take_while(|k| page.doc.blocks[*k].inside.contains(&w)).last().unwrap_or(n as usize);
            let at = page.stop(Stop::Block(first as u32));
            self.go(at);
        }
    }

    fn peek(&mut self) {
        let page = self.page_now();
        let stop = page.stops[page.at];
        self.remeasure();
        if self.ui.peek.take() == Some(stop) {
            return;
        }
        let page = self.page_now();
        if page.stamp(stop).is_none() {
            return self.say(self.look.t("Nothing has changed here"));
        }
        self.ui.added = match (stop, page.old()) {
            (Stop::Block(n), Some(old)) => match page.change[n as usize] {
                Change::Was(o) => Some(difference(&old.blocks[o as usize].text, &page.doc.blocks[n as usize].text)).filter(|w| w.readable).map_or(vec![], |w| w.added),
                _ => vec![],
            },
            _ => vec![],
        };
        self.ui.peek = Some(stop);
        self.reveal(false);
    }

    fn follow_here(&mut self) {
        let page = self.page_now();
        let mut links: Vec<(String, Link)> = vec![];
        let short = |s: &str| s.chars().take(24).collect::<String>();
        if let Some(n) = page.here() {
            let b = &page.doc.blocks[n as usize];
            for s in b.spans.iter().filter(|s| s.link > 0) {
                let url = &page.doc.links[s.link as usize - 1];
                if !links.iter().any(|l| matches!(&l.1, Link::Url(u) if u == url)) {
                    let name = short(&b.text[s.from as usize..s.to as usize]);
                    links.push((if name.is_empty() { url.clone() } else { name }, Link::Url(url.clone())));
                }
            }
        } else if page.stops[page.at] == Stop::Linked {
            links = page.linked.iter().enumerate().map(|(i, l)| (short(&l.1), Link::Back(i))).collect();
        }
        links.truncate(LINKED);
        match links.len() {
            0 => self.say(self.look.t("No links here")),
            1 => self.jump(&links[0].1),
            _ => self.ui.links = links,
        }
    }

    fn jump(&mut self, link: &Link) {
        match link {
            Link::Url(url) => self.follow(url),
            Link::Back(i) => {
                if let Some(doc) = self.page_now().linked.get(*i).and_then(|l| self.wiki.at(l.0)) {
                    self.go_to(Goal::Doc(doc));
                }
            }
        }
    }

    // ------------------------------------------------------------ keys

    pub fn key(&mut self, key: Key) -> Vec<Order> {
        if self.is_open() {
            self.said = None;
            self.layout();
            self.press_key(key);
            self.arrive();
            self.publish();
        }
        std::mem::take(&mut self.orders)
    }

    pub fn paste(&mut self, text: &str) -> Vec<Order> {
        if let Some((_, field)) = &mut self.ui.field {
            field.paste(text);
            self.stale();
            self.reveal(true);
        } else if let Some((query, ..)) = &mut self.ui.query {
            query.push_str(text.lines().next().unwrap_or(""));
            self.look_up();
        } else {
            self.type_in_list(text.lines().next().unwrap_or(""));
        }
        std::mem::take(&mut self.orders)
    }

    fn press_key(&mut self, key: Key) {
        if self.ui.field.is_some() {
            return self.write_key(key);
        }
        if self.ui.query.is_some() {
            return self.search_key(key);
        }
        if self.ui.list.is_some() {
            return self.list_key(key);
        }
        if std::mem::take(&mut self.ui.help) {
            return;
        }
        let letter = if key.ctrl || key.alt { '\0' } else { key.letter() };
        if !self.ui.links.is_empty() {
            let links = std::mem::take(&mut self.ui.links);
            if let Some((_, link)) = letter.to_digit(10).and_then(|d| links.get((d as usize).wrapping_sub(1))) {
                self.jump(link);
            }
            return;
        }
        if self.ui.pick.is_some() && self.pick_key(key) {
            return;
        }
        let is = |d: Do| letter != '\0' && self.look.letter(d).starts_with(letter);
        match key.code {
            Code::Char('c' | 'с') if key.ctrl => self.end(Exit::Close),
            Code::Esc => {
                if self.ui.peek.is_some() {
                    self.remeasure();
                    self.ui.peek = None;
                } else if !self.ui.found.is_empty() {
                    self.ui.found.clear();
                } else {
                    self.end(Exit::Close);
                }
            }
            Code::Enter if self.page_now().stops[self.page_now().at] == Stop::Linked => self.follow_here(),
            Code::Enter => self.write_here(),
            Code::Down => self.step_by(1),
            Code::Up => self.step_by(-1),
            Code::PageDown => self.turn_page(1),
            Code::PageUp => self.turn_page(-1),
            Code::Char(' ') => self.turn_page(if key.shift { -1 } else { 1 }),
            Code::Home => self.go(0),
            Code::End => {
                let last = self.page_now().stops.len();
                if let Some(at) = self.neighbour(last, -1) {
                    self.go(at);
                }
            }
            Code::Tab => {
                let (by, at) = (if key.shift { -1 } else { 1 }, self.page_now().at as i64);
                let all = self.page_now().stops.len() as i64;
                self.seek(by, (at + by).rem_euclid(all) as usize, |p, s| matches!(s, Stop::Block(n) if p.doc.level(n as usize) > 0));
            }
            Code::Left | Code::Right => self.slide(if key.code == Code::Left { -16 } else { 16 }),
            Code::Delete => self.drop_here(),
            Code::Back => self.go_back(),
            Code::Char(_) if letter.is_ascii_digit() => {
                let here = self.page_now().here();
                let id = self.page_now().notes.iter().rev().find(|n| Some(n.block) == here && n.asks() && !n.options.is_empty()).map(|n| n.id);
                if let Some(id) = id {
                    self.stale();
                    self.pick(id, (letter as usize).wrapping_sub('1' as usize));
                }
            }
            _ if is(Do::Down) => self.step_by(1),
            _ if is(Do::Up) => self.step_by(-1),
            _ if is(Do::Close) => self.end(Exit::Close),
            _ if is(Do::Search) => self.ui.query = Some((String::new(), self.page_now().at, self.page_now().top)),
            _ if is(Do::Help) => self.ui.help = true,
            _ if is(Do::Next) => {
                if self.ui.found.is_empty() {
                    return self.need();
                }
                let (by, found) = (if key.shift { -1 } else { 1 }, self.ui.found.clone());
                let (at, all) = (self.page_now().at as i64 + by, self.page_now().stops.len() as i64);
                self.matching(by, at.rem_euclid(all) as usize, &found);
            }
            _ if is(Do::Accept) => {
                if self.pages.iter().any(|p| p.shown) {
                    self.end(Exit::Accept);
                }
            }
            _ if is(Do::Old) => self.peek(),
            _ if is(Do::Revert) => {
                let page = self.page_now();
                let stop = page.stops[page.at];
                if self.ui.peek == Some(stop) {
                    self.undo(self.now, stop);
                }
            }
            _ if is(Do::Browser) => self.browse(),
            _ if is(Do::Stop) => self.halt(),
            _ if is(Do::File) => self.open_list(),
            _ if is(Do::Select) => self.start_pick(),
            _ if is(Do::Follow) => self.follow_here(),
            _ if is(Do::Edit) => {
                let page = self.page_now();
                let line = page.here().map_or(1, |n| page.doc.blocks[n as usize].lines.start);
                self.orders.push(Order::Edit { path: page.path.clone(), line });
            }
            _ if is(Do::Unfold) => self.fold(),
            _ if is(Do::Revise) => {
                // A dedicated note leaves any previously kept whole note
                // untouched. Stay by the paragraph the user was reading.
                let block = self.page_now().here().unwrap_or(0);
                let id = self.add(self.now, block, 0, 0, true);
                self.pages[self.now].at = self.page_now().stop(Stop::Block(block));
                self.ui.revising = true;
                self.open_field(id);
            }
            _ if is(Do::Whole) => {
                let kept = self.page_now().notes.iter().rev().find(|n| n.whole && !n.card && !n.draft.is_empty()).map(|n| n.id);
                let id = kept.unwrap_or_else(|| self.add(self.now, 0, 0, 0, true));
                self.pages[self.now].at = self.page_now().stop(Stop::Block(0));
                self.reveal(false);
                self.open_field(id);
            }
            _ if is(Do::Drop) => self.drop_here(),
            _ => {}
        }
    }

    fn drop_here(&mut self) {
        let here = self.page_now().here();
        if let Some(id) = self.page_now().notes.iter().rev().find(|n| Some(n.block) == here).map(|n| n.id) {
            self.stale();
            self.discard(id);
        }
    }

    fn slide(&mut self, by: i64) {
        let Some(n) = self.page_now().here() else { return };
        let b = &self.page_now().doc.blocks[n as usize];
        let Some(Ok(p)) = (b.kind == Kind::Diagram).then(|| self.artist.as_ref()?.picture(&b.text, self.ui.view.column)).flatten() else { return };
        let (key, most) = (draw::key(&b.text), p.width.saturating_sub(self.ui.view.column));
        let shift = self.pages[self.now].shift.entry(key).or_default();
        *shift = (*shift as i64 + by).clamp(0, most as i64) as usize;
        self.ui.view.rows.clear();
    }

    fn write_key(&mut self, key: Key) {
        if key.code == Code::Esc || key.ctrl && key.letter() == 'c' {
            return self.close_field(false);
        }
        let room = if self.ui.view.side > 0 { self.ui.view.side } else { self.ui.view.column - 2 }.saturating_sub(2);
        match self.ui.field.as_mut().unwrap().1.key(key, room) {
            Typed::Nothing => {}
            Typed::Changed => {
                self.stale();
                self.reveal(true);
            }
            Typed::Send => self.close_field(true),
        }
    }

    fn search_key(&mut self, key: Key) {
        let Some((query, ..)) = &mut self.ui.query else { return };
        match key.code {
            Code::Enter => self.ui.query = None,
            Code::Tab if self.wiki.docs.len() > 1 => {
                let (query, at, top) = self.ui.query.take().unwrap();
                self.ui.found.clear();
                (self.pages[self.now].at, self.pages[self.now].top) = (at, top);
                self.widen(query);
            }
            Code::Back if !query.is_empty() => {
                query.pop();
                self.look_up();
            }
            Code::Esc | Code::Back => {
                query.clear();
                self.look_up();
                self.ui.query = None;
            }
            Code::Char(c) if !key.ctrl && !key.alt => {
                query.push(c);
                self.look_up();
            }
            _ => {}
        }
    }

    /// Always from where the search began, and back there when nothing is left of it.
    fn look_up(&mut self) {
        let Some((query, at, top)) = &self.ui.query else { return };
        let (found, at, top) = (query.to_lowercase(), *at, *top);
        self.ui.found = found.clone();
        self.layout();
        let page = &mut self.pages[self.now];
        (page.at, page.top) = (at.min(page.stops.len() - 1), top);
        if !found.is_empty() && !self.matching(1, at, &found) {
            self.say(self.look.put("Not found: “{}”", &[&found]));
        }
    }

    // ------------------------------------------------------------ marking words

    /// Copy exactly the source words that Enter would attach to a note,
    /// without the cursor bar, annotation cards or visual line wrapping.
    pub fn picked_text(&self) -> Option<String> {
        let pick = self.ui.pick.as_ref()?;
        let page = self.pages.get(self.now)?;
        if page.here() != Some(pick.block) {
            return None;
        }
        let text = &page.doc.blocks.get(pick.block as usize)?.text;
        if !text.is_char_boundary(pick.at as usize) || pick.from.is_some_and(|at| !text.is_char_boundary(at as usize)) {
            return None;
        }
        let range = picked(text, pick);
        text.get(range.start as usize..range.end as usize).filter(|s| !s.is_empty()).map(String::from)
    }

    pub fn clear_pick(&mut self) {
        self.ui.press = None;
        self.ui.pick = None;
    }

    /// A drag can cross a paragraph boundary even though a note belongs
    /// to just one block. The host can then copy the visible range instead.
    pub fn picked_here(&mut self, x: usize, y: usize) -> bool {
        let Some(block) = self.ui.pick.as_ref().map(|p| p.block) else { return false };
        self.layout();
        let left = self.ui.view.contents + self.ui.view.left + GUTTER;
        (left..left + self.ui.view.column).contains(&x)
            && matches!(self.hit(x, y), Some((_, Some((n, _)))) if n == block)
    }

    fn start_pick(&mut self) {
        let page = self.page_now();
        let Some(n) = page.here() else { return };
        let at = page.at;
        let first = self.rows_of(at).iter().flatten().find(|c| c.at != NOWHERE).map(|c| c.at);
        match first {
            Some(at) => self.ui.pick = Some(Pick { block: n, from: None, at }),
            None => self.say(self.look.t("Only the whole place can be marked here: Enter")),
        }
    }

    /// False if the key is not one for marking.
    fn pick_key(&mut self, key: Key) -> bool {
        let at = self.page_now().at;
        let rows = self.rows_of(at);
        let page = &self.pages[self.now];
        let Some(pick) = self.ui.pick.as_mut().filter(|p| Some(p.block) == page.here()) else {
            self.ui.pick = None;
            return false;
        };
        let text = &page.doc.blocks[pick.block as usize].text;
        let now = pick.at as usize;
        let spot = rows.iter().enumerate().find_map(|(y, r)| r.iter().position(|c| c.at == pick.at).map(|x| (x, y))).unwrap_or((0, 0));
        let near = |y: usize, x: usize| rows.get(y).and_then(|r| r.iter().enumerate().filter(|(_, c)| c.at != NOWHERE).min_by_key(|(i, _)| i.abs_diff(x)).map(|(_, c)| c.at));
        let letter = |i: usize| text[i..].chars().next().is_some_and(char::is_alphanumeric);
        let starts: &dyn Fn(usize) -> bool = &|i| letter(i) && !text[..i].chars().next_back().is_some_and(char::is_alphanumeric);
        let mut places = text.char_indices().map(|(i, _)| i);
        let to = match key.code {
            Code::Left if key.ctrl => text[..now].char_indices().rev().map(|(i, _)| i).find(|i| starts(*i)),
            Code::Right if key.ctrl => places.find(|i| *i > now && starts(*i)),
            Code::Left => text[..now].char_indices().next_back().map(|(i, _)| i),
            Code::Right => places.find(|i| *i > now),
            Code::Up => (0..spot.1).rev().find_map(|y| near(y, spot.0)).map(|a| a as usize),
            Code::Down => (spot.1 + 1..rows.len()).find_map(|y| near(y, spot.0)).map(|a| a as usize),
            Code::Home => near(spot.1, 0).map(|a| a as usize),
            Code::End => near(spot.1, usize::MAX).map(|a| a as usize),
            Code::Esc => {
                self.ui.pick = None;
                return true;
            }
            Code::Char(_) if self.look.letter(Do::Select).starts_with(key.letter()) => {
                pick.from = if pick.from.is_none() { Some(pick.at) } else { None };
                return true;
            }
            _ => return false,
        };
        if key.shift && pick.from.is_none() {
            pick.from = Some(pick.at);
        }
        if let Some(to) = to.filter(|t| *t < text.len()) {
            pick.at = to as u32;
        }
        // The cursor may stand in a row of a long block that is out of sight.
        let wanted = pick.at;
        if let Some(y) = rows.iter().position(|r| r.iter().any(|c| c.at == wanted)) {
            let (row, height, top) = (self.ui.view.from[at] as i64 + y as i64, self.ui.height() as i64, self.page_now().top);
            self.pages[self.now].top = self.within(top.clamp((row + 2 - height).max(0), row.max((row + 2 - height).max(0))));
        }
        true
    }

    // ------------------------------------------------------------ mouse

    pub fn mouse(&mut self, mouse: Mouse) -> Vec<Order> {
        if self.is_open() {
            self.layout();
            match mouse {
                Mouse::Press { x, y: 0 } if x >= self.ui.button => self.browse(),
                _ if self.ui.list.is_some() => self.list_mouse(mouse, HEADER),
                Mouse::Wheel(by) => self.scroll(by as i64),
                Mouse::Press { x, y } => self.press(x, y),
                Mouse::Drag { x, y } => {
                    if let Some((block, from, _)) = self.ui.press
                        && let Some((_, Some((over, at)))) = self.hit(x, y)
                        && self.ui.field.is_none()
                    {
                        let len = self.page_now().doc.blocks[block as usize].text.len() as u32;
                        let at = if over == block { at } else if over > block { last_letter(&self.page_now().doc.blocks[block as usize].text).min(len) } else { 0 };
                        if at != from || self.ui.pick.is_some() {
                            self.ui.press = Some((block, from, true));
                            self.ui.pick = Some(Pick { block, from: Some(from), at });
                        }
                    }
                }
                Mouse::Release { x, y } => {
                    if let Some((block, _, false)) = self.ui.press.take()
                        && let Some((_, Some((over, at)))) = self.hit(x, y)
                        && over == block
                        && self.ui.field.is_none()
                    {
                        let page = self.page_now();
                        let link = page.doc.blocks[block as usize].spans.iter().find(|s| s.link > 0 && (s.from..s.to).contains(&at)).map(|s| page.doc.links[s.link as usize - 1].clone());
                        // Not the empty place behind the words.
                        if let Some(url) = link.filter(|_| self.at_letter(x, y)) {
                            self.follow(&url);
                        }
                    }
                }
            }
            self.arrive();
            self.publish();
        }
        std::mem::take(&mut self.orders)
    }

    /// The stop at a place of the screen and, if there is text, the nearest letter.
    fn hit(&mut self, x: usize, y: usize) -> Option<(usize, Option<(u32, u32)>)> {
        let (i, inside) = self.at_row(self.page_now().top + y.checked_sub(HEADER).filter(|y| *y < self.ui.height())? as i64)?;
        let rows = self.rows_of(i);
        let x = x.saturating_sub(self.ui.view.contents + self.ui.view.left + GUTTER);
        let at = rows.get(inside).and_then(|r| r.iter().enumerate().filter(|(_, c)| c.at != NOWHERE).min_by_key(|(k, _)| k.abs_diff(x)).map(|(_, c)| c.at));
        let block = match self.page_now().stops[i] {
            Stop::Block(n) => at.map(|a| (n, a)),
            _ => None,
        };
        Some((i, block))
    }

    fn at_letter(&mut self, x: usize, y: usize) -> bool {
        let Some((i, inside)) = self.at_row(self.page_now().top + y.saturating_sub(HEADER) as i64) else { return false };
        let x = x.wrapping_sub(self.ui.view.contents + self.ui.view.left + GUTTER);
        self.rows_of(i).get(inside).and_then(|r| r.get(x)).is_some_and(|c| c.at != NOWHERE)
    }

    fn press(&mut self, x: usize, y: usize) {
        self.ui.press = None;
        if self.ui.field.is_some() {
            return;
        }
        self.ui.pick = None;
        self.ui.help = false;
        if x < self.ui.view.contents {
            if let Some((goal, _)) = y.checked_sub(HEADER).and_then(|y| self.column().into_iter().nth(y)) {
                self.go_to(goal);
            }
            return;
        }
        let mut hit = self.hit(x, y);
        if self.ui.view.side > 0 && x >= self.ui.view.contents + GUTTER + self.ui.view.column {
            // A note in the margin can be longer than its block.
            let row = self.page_now().top + y.saturating_sub(HEADER) as i64;
            let view = &self.ui.view;
            let beside = view.cards.iter().find(|(i, c)| (0..c.len() as i64).contains(&(row - view.from[**i] as i64)));
            hit = beside.map(|(i, _)| (*i, None));
        }
        let Some((i, text)) = hit else { return };
        // The place is on the screen already, so the text stays where it is.
        self.pages[self.now].at = i;
        if self.ui.view.from[i] as i64 + self.ui.view.body[i] as i64 <= self.page_now().top {
            // Only its note was on the screen.
            self.reveal(false);
        }
        match (self.page_now().stops[i], text) {
            (Stop::Lost(_), _) => self.peek(),
            (Stop::Linked, _) => {
                let inside = (self.page_now().top + (y - HEADER) as i64 - self.ui.view.from[i] as i64) as usize;
                let x = x.wrapping_sub(self.ui.view.contents + self.ui.view.left + GUTTER);
                if let Some(cell) = self.rows_of(i).get(inside).and_then(|r| r.get(x)).filter(|c| c.at != NOWHERE) {
                    self.jump(&Link::Back(cell.at as usize));
                }
            }
            (Stop::Block(n), None) if self.hidden(n as usize).is_some() => self.fold(),
            (_, Some((block, at))) => self.ui.press = Some((block, at, false)),
            _ => {}
        }
    }

    // ------------------------------------------------------------ the last words of the agent

    /// What the agent has said at the end of its turn stands next to the title, because the reader hides the chat.
    pub fn card_words(&mut self, text: &str) {
        if !self.is_open() {
            return;
        }
        self.stale();
        self.pages[self.now].notes.retain(|n| !n.card);
        if !text.trim().is_empty() {
            let id = self.add(self.now, 0, 0, 0, true);
            let page = &mut self.pages[self.now];
            let mut note = page.notes.pop().unwrap();
            debug_assert_eq!(note.id, id);
            (note.card, note.state) = (true, State::Done);
            note.turns.push(crate::Turn { own: false, text: text.trim().to_string() });
            page.notes.insert(0, note);
        }
        self.publish();
    }

    /// The name of the open document as the agent knows it, for a line in the chat.
    pub fn name(&self) -> Option<String> {
        self.pages.get(self.now).map(|p| talk::name(&self.root, &p.path))
    }
}

fn last_letter(text: &str) -> u32 {
    text.char_indices().next_back().map_or(0, |(i, _)| i as u32)
}

/// The marked range: both ends are inside. Without a beginning it is the word under the cursor.
fn picked(text: &str, pick: &Pick) -> Range<u32> {
    let after = |at: u32| at + text[at as usize..].chars().next().map_or(0, |c| c.len_utf8() as u32);
    match pick.from {
        Some(from) => from.min(pick.at)..after(from.max(pick.at)),
        None => {
            let at = pick.at as usize;
            let letter = |c: &char| c.is_alphanumeric() || *c == '_';
            let from = at - text[..at].chars().rev().take_while(letter).map(char::len_utf8).sum::<usize>();
            let to = at + text[at..].chars().take_while(letter).map(char::len_utf8).sum::<usize>();
            from as u32..(to as u32).max(after(pick.at))
        }
    }
}

/// For tests: a sheet that is only text.
impl Paper for Vec<Vec<char>> {
    fn size(&self) -> (usize, usize) {
        (self.first().map_or(0, Vec::len), self.len())
    }
    fn put(&mut self, x: usize, y: usize, ch: char, _: Ink) {
        self[y][x] = ch;
        if rows::width(ch) == 2 {
            self[y][x + 1] = '\0';
        }
    }
}
