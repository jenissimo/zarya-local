//! The terminal back end: a block becomes rows of cells for a width.
use crate::doc::*;
use crate::look::{BOLD as FAT, Color, ITALIC as LEAN, Ink, Look, STRIKE as STRUCK, Sign, UNDERLINE};
use std::ops::Range;
use unicode_width::UnicodeWidthChar;

#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Cell {
    /// '\0' is the second half of a wide character.
    pub ch: char,
    pub ink: Ink,
    /// Offset in the plain text of the block, doc::NONE for everything that is not its text.
    pub at: u32,
}
pub type Row = Vec<Cell>;

const TAB: usize = 4;
pub(crate) fn alert(kind: u8, look: &Look) -> &'static str {
    match kind {
        0 => look.t("Note"),
        1 => look.t("Tip"),
        2 => look.t("Important"),
        3 => look.t("Warning"),
        _ => look.t("Danger"),
    }
}
const ALERT_COLORS: [Color; 5] = [Color::Info, Color::Tip, Color::Important, Color::Warning, Color::Danger];

pub(crate) fn width(c: char) -> usize {
    c.width().unwrap_or(0)
}

pub(crate) fn wide(s: &str) -> usize {
    s.chars().map(width).sum()
}

pub(crate) fn deco(s: &str, ink: Ink, row: &mut Row) {
    for ch in s.chars() {
        let w = width(ch);
        if w > 0 {
            row.push(Cell { ch, ink, at: NONE });
            row.extend((1..w).map(|_| Cell { ch: '\0', ink, at: NONE }));
        }
    }
}

pub(crate) fn dawn(s: &str, look: &Look) -> Row {
    let mut row = Row::new();
    deco(s, look.ink(Color::Text).with(FAT), &mut row);
    glow(&mut row, look);
    row
}

fn glow(row: &mut Row, look: &Look) {
    let n = row.len().max(2) - 1;
    for (i, c) in row.iter_mut().enumerate() {
        c.ink.fg = look.dawn(i as f32 / n as f32);
    }
}

/// Cuts to a width and shows that something is missing.
pub(crate) fn short(row: &mut Row, room: usize) {
    if row.len() <= room {
        return;
    }
    row.truncate(room.saturating_sub(1));
    if row.last().is_some_and(|c| width(c.ch) == 2) {
        row.pop();
    }
    if let Some(ink) = row.last().map(|c| c.ink) {
        row.push(Cell { ch: '…', ink, at: NONE });
    }
}

struct Stretch {
    from: u32,
    to: u32,
    ink: Ink,
    picture: bool,
}

fn styled(b: &Block, base: Ink, look: &Look) -> Vec<Stretch> {
    let ink = |s: &Span| {
        let mut ink = base;
        if s.style & BOLD != 0 {
            ink = ink.with(FAT);
            if base.fg == look.hue(Color::Text) {
                ink.fg = look.hue(Color::Bold);
            }
        }
        if s.style & ITALIC != 0 {
            ink = ink.with(LEAN);
        }
        if s.style & STRIKE != 0 {
            ink = Ink { fg: look.hue(Color::Muted), ..ink.with(STRUCK) };
        }
        if s.style & CODE != 0 {
            ink.fg = look.hue(Color::Code);
        }
        if s.link > 0 {
            ink = Ink { fg: look.hue(Color::Link), ..ink.with(UNDERLINE) };
        }
        ink
    };
    b.spans.iter().map(|s| Stretch { from: s.from, to: s.to, ink: ink(s), picture: s.style & IMAGE != 0 }).collect()
}

/// Wraps a range of the text at words, or at the edge for code, which keeps its columns.
fn flow(text: &str, range: Range<u32>, room: usize, words: bool, base: Ink, inks: &[Stretch], look: &Look) -> Vec<Row> {
    let room = room.max(2);
    let mut rows = vec![Row::new()];
    let first = inks.partition_point(|s| s.to <= range.start);
    let mut inks = inks[first..].iter().peekable();
    let mut pause = 0; // place in the row where a new word begins
    for (i, ch) in text[range.start as usize..range.end as usize].char_indices() {
        let at = range.start + i as u32;
        while inks.peek().is_some_and(|s| s.to <= at) {
            inks.next();
        }
        let mut ink = base;
        if let Some(s) = inks.peek()
            && s.from <= at
        {
            ink = s.ink;
            if s.picture && s.from == at {
                deco(&format!("{} ", look.mark(Sign::Picture)), Ink { attr: 0, ..ink }, rows.last_mut().unwrap());
            }
        }
        if ch == '\n' {
            rows.push(Row::new());
            pause = 0;
            continue;
        }
        let row = rows.last_mut().unwrap();
        let w = if ch == '\t' { TAB - row.len() % TAB } else { width(ch) };
        if w == 0 {
            continue;
        }
        if row.len() + w > room {
            if ch == ' ' && words {
                rows.push(Row::new());
                pause = 0;
                continue;
            }
            let rest = if words && pause > 0 && pause <= row.len() { row.split_off(pause) } else { Row::new() };
            while words && row.last().is_some_and(|c| c.ch == ' ') {
                row.pop();
            }
            rows.push(rest);
            pause = 0;
        }
        let new = rows.len() > 1;
        let row = rows.last_mut().unwrap();
        if words && new && row.is_empty() && ch == ' ' {
            continue;
        }
        let (ch, half) = if ch == '\t' { (' ', ' ') } else { (ch, '\0') };
        row.push(Cell { ch, ink, at });
        row.extend((1..w.min(room)).map(|_| Cell { ch: half, ink, at }));
        if matches!(ch, ' ' | '/' | '-' | '—') {
            pause = row.len();
        }
    }
    rows
}

/// Each column gets its natural width; if that is too much, the widest ones share what is left.
/// None if then a column has no room for a word.
fn columns(text: &str, cells: &[Range<u32>], n: usize, room: usize) -> Option<Vec<usize>> {
    let mut want = vec![1usize; n];
    for (i, c) in cells.iter().enumerate() {
        let w = text[c.start as usize..c.end as usize].split('\n').map(wide).max().unwrap_or(0);
        want[i % n] = want[i % n].max(w);
    }
    if want.iter().sum::<usize>() <= room {
        return Some(want);
    }
    let mut left = room;
    let mut order: Vec<u32> = (0..n).map(|i| (want[i].min(0xffff) << 16 | i) as u32).collect();
    order.sort_unstable();
    for (k, i) in order.iter().map(|o| (o & 0xffff) as usize).enumerate() {
        let share = left / (n - k);
        if share < want[i].min(6) {
            return None;
        }
        want[i] = want[i].min(share);
        left -= want[i];
    }
    Some(want)
}

/// A table that is too wide for its place: under each other the names of the columns and what stands there.
fn listed(b: &Block, n: usize, cells: &[Range<u32>], room: usize, look: &Look) -> Vec<Row> {
    let (plain, names) = (look.ink(Color::Text), look.ink(Color::Head2).with(FAT));
    let (head, body) = (styled(b, names, look), styled(b, plain, look));
    let mut rows = vec![];
    for line in cells.chunks(n).skip(1.min(cells.len() / n - 1)) {
        if !rows.is_empty() {
            let mut row = Row::new();
            deco(&"─".repeat(room.min(12)), look.ink(Color::Rule), &mut row);
            rows.push(row);
        }
        for (name, cell) in cells[..n].iter().zip(line) {
            let mut first = flow(&b.text, name.clone(), room, true, names, &head, look);
            if name == cell || cell.is_empty() {
                rows.append(&mut first);
                continue;
            }
            let left = first[0].len() + 2;
            let mut value = flow(&b.text, cell.clone(), room.saturating_sub(2).max(2), true, plain, &body, look);
            if first.len() == 1 && value.len() == 1 && left + value[0].len() <= room {
                deco("  ", plain, &mut first[0]);
                first[0].append(&mut value[0]);
                rows.append(&mut first);
                continue;
            }
            rows.append(&mut first);
            for part in value {
                let mut row = Row::new();
                deco("  ", plain, &mut row);
                row.extend(part);
                rows.push(row);
            }
        }
    }
    rows
}

fn table(b: &Block, align: &[u8], cells: &[Range<u32>], room: usize, look: &Look) -> Vec<Row> {
    let n = align.len();
    let Some(widths) = columns(&b.text, cells, n, room.saturating_sub(3 * n + 1)) else { return listed(b, n, cells, room, look) };
    let rule = look.ink(Color::Rule);
    let line = |l: &str, m: &str, r: &str| {
        let mut row = Row::new();
        for (i, w) in widths.iter().enumerate() {
            deco(if i == 0 { l } else { m }, rule, &mut row);
            deco(&"─".repeat(w + 2), rule, &mut row);
        }
        deco(r, rule, &mut row);
        row
    };
    let plain = look.ink(Color::Text);
    let names = look.ink(Color::Head2).with(FAT);
    let (head, body) = (styled(b, names, look), styled(b, plain, look));
    let mut rows = vec![line("┌", "┬", "┐")];
    let mut tall = false;
    for (r, line_cells) in cells.chunks(n).enumerate() {
        let (base, inks) = if r == 0 { (names, &head) } else { (plain, &body) };
        let parts: Vec<Vec<Row>> = line_cells.iter().zip(&widths).map(|(c, w)| flow(&b.text, c.clone(), *w, true, base, inks, look)).collect();
        let high = parts.iter().map(Vec::len).max().unwrap_or(1);
        if r == 1 || r > 1 && (tall || high > 1) {
            rows.push(line("├", "┼", "┤"));
        }
        tall = r > 0 && high > 1;
        for y in 0..high {
            let mut row = Row::new();
            for (i, w) in widths.iter().enumerate() {
                deco(if i == 0 { "│ " } else { " │ " }, rule, &mut row);
                let part = parts.get(i).and_then(|p| p.get(y)).map_or(&[][..], |p| p);
                let gap = w.saturating_sub(part.len());
                let before = match align[i] {
                    2 => gap / 2,
                    3 => gap,
                    _ => 0,
                };
                deco(&" ".repeat(before), plain, &mut row);
                row.extend_from_slice(part);
                deco(&" ".repeat(gap - before), plain, &mut row);
            }
            deco(" │", rule, &mut row);
            rows.push(row);
        }
    }
    rows.push(line("└", "┴", "┘"));
    rows
}

const WORDS: &str = " abstract and as async await begin break case catch class const constexpr continue def default defer del delete do elif else elseif end \
    enum except export extends extern false False final finally fn for foreach from func function global go goto if impl implements import in \
    include inline instanceof interface is lambda let local loop match mod module mut namespace new nil none None not null nullptr operator or \
    override package param pass private protected pub public raise readonly ref repeat require return select self sizeof static struct super \
    switch template then this throw trait true True try type typedef typename typeof union unsafe until use using var virtual void when where \
    while with yield int float double bool string char long uint byte ";

/// Colors that fit most languages: comments, strings, numbers and the common words.
fn lex(lang: &str, text: &str, base: Ink, look: &Look) -> Vec<Stretch> {
    let mut out = vec![];
    let mut put = |from: usize, to: usize, color| out.push(Stretch { from: from as u32, to: to as u32, ink: Ink { fg: look.hue(color), ..base }, picture: false });
    let lang = lang.to_ascii_lowercase();
    let is = |list: &str| list.split(' ').any(|l| l == lang);
    if is("diff patch") {
        let mut at = 0;
        for line in text.split_inclusive('\n') {
            match line.as_bytes()[0] {
                b'+' => put(at, at + line.len(), Color::Tip),
                b'-' => put(at, at + line.len(), Color::Danger),
                b'@' => put(at, at + line.len(), Color::Link),
                _ => {}
            }
            at += line.len();
        }
        return out;
    }
    let hash = is("py python sh bash zsh shell console ps1 powershell pwsh toml yaml yml rb ruby make makefile dockerfile ini conf gd gdscript r perl nix");
    let dash = is("lua sql hs haskell ada");
    let slash = !hash && !dash;
    if lang.is_empty() || is("text txt plain plaintext md markdown html xml csv log ascii tree") {
        return out;
    }
    let raw = text.as_bytes();
    let line_end = |at: usize| text[at..].find('\n').map_or(text.len(), |e| at + e);
    let mut at = 0;
    while at < raw.len() {
        let c = raw[at];
        let before = if at == 0 { b' ' } else { raw[at - 1] };
        let alone = !(before.is_ascii_alphanumeric() || before == b'_' || before >= 128);
        let from = at;
        let rest = &raw[at..];
        if hash && c == b'#' && before.is_ascii_whitespace() || dash && rest.starts_with(b"--") || slash && rest.starts_with(b"//") && before != b':' {
            at = line_end(at);
            put(from, at, Color::Comment);
        } else if slash && rest.starts_with(b"/*") {
            at = text[at + 2..].find("*/").map_or(text.len(), |e| at + e + 4);
            put(from, at, Color::Comment);
        } else if c == b'"' || c == b'`' || c == b'\'' && alone {
            let end = if c == b'`' { text.len() } else { line_end(at) };
            at += 1;
            while at < end && raw[at] != c {
                at += if raw[at] == b'\\' { 2 } else { 1 };
            }
            // A lone apostrophe is a lifetime or a word, not a string.
            if at < end {
                at += 1;
                put(from, at, Color::Str);
            } else {
                at = from + 1;
            }
        } else if c.is_ascii_digit() && alone {
            while at < raw.len() && (raw[at].is_ascii_alphanumeric() || raw[at] == b'_' || raw[at] == b'.' && raw.get(at + 1).is_some_and(u8::is_ascii_digit)) {
                at += 1;
            }
            put(from, at, Color::Number);
        } else if c.is_ascii_alphabetic() || c == b'_' {
            while at < raw.len() && (raw[at].is_ascii_alphanumeric() || raw[at] == b'_') {
                at += 1;
            }
            let word = &text[from..at];
            if alone && word.len() < 12 && (WORDS.contains(&format!(" {word} ")) || lang == "sql" && WORDS.contains(&format!(" {} ", word.to_lowercase()))) {
                put(from, at, Color::Word);
            }
        } else {
            at += 1;
        }
    }
    out
}

/// What stands around a block: rows above it, marks before its first row and before the others.
pub(crate) struct Frame {
    pub top: Vec<Row>,
    pub head: Row,
    pub rest: Row,
}

/// The folded spoiler, if there is one, ends the frame with its own row.
pub(crate) fn frame(doc: &Document, n: usize, room: usize, look: &Look, folded: Option<u32>) -> Frame {
    let b = &doc.blocks[n];
    let before: &[u32] = if n == 0 { &[] } else { &doc.blocks[n - 1].inside };
    let (mut top, mut head, mut rest) = (vec![], Row::new(), Row::new());
    for &w in &b.inside {
        let new = !before.contains(&w);
        let mut both = |s: &str, ink: Ink, head: &mut Row| {
            deco(s, ink, head);
            deco(s, ink, &mut rest);
        };
        let bar = format!("{} ", look.mark(Sign::Bar));
        match &doc.wraps[w as usize] {
            Wrap::Quote => both(&bar, look.ink(Color::Quote), &mut head),
            Wrap::Alert(kind) => {
                let ink = look.ink(ALERT_COLORS[*kind as usize]);
                if new {
                    let mut row = head.clone();
                    deco(&bar, ink, &mut row);
                    deco(alert(*kind, look), ink.with(FAT), &mut row);
                    top.push(row);
                }
                both(&bar, ink, &mut head);
            }
            Wrap::List(_) => {}
            Wrap::Item { number, task } => {
                let mark = match (task, number) {
                    (Some(true), _) => format!("{} ", look.mark(Sign::Ticked)),
                    (Some(false), _) => format!("{} ", look.mark(Sign::Unticked)),
                    (_, Some(n)) => format!("{n}. "),
                    _ => format!("{} ", look.mark(Sign::Bullet)),
                };
                let blank = " ".repeat(wide(&mark));
                let ink = look.ink(if *task == Some(true) { Color::Tip } else { Color::Mark });
                deco(if new { &mark } else { &blank }, ink, &mut head);
                deco(&blank, ink, &mut rest);
            }
            Wrap::Spoiler(name) => {
                let shut = folded == Some(w);
                if new {
                    let mut row = head.clone();
                    deco(&format!("{} ", look.mark(if shut { Sign::Closed } else { Sign::Open })), look.ink(Color::Mark), &mut row);
                    deco(if name.is_empty() { look.t("Details") } else { name }, look.ink(Color::Bold).with(FAT), &mut row);
                    top.push(row);
                }
                if shut {
                    break;
                }
                both("  ", look.ink(Color::Text), &mut head);
            }
            Wrap::Foot(name) => {
                let mark = format!("[{name}] ");
                let blank = " ".repeat(wide(&mark));
                deco(if new { &mark } else { &blank }, look.ink(Color::Dim), &mut head);
                deco(&blank, look.ink(Color::Dim), &mut rest);
            }
        }
    }
    top.iter_mut().for_each(|row| short(row, room));
    Frame { top, head, rest }
}

impl Frame {
    pub fn dress(self, body: Vec<Row>) -> Vec<Row> {
        let mut out = self.top;
        for (i, line) in body.into_iter().enumerate() {
            let mut row = if i == 0 { self.head.clone() } else { self.rest.clone() };
            row.extend(line);
            out.push(row);
        }
        out
    }
}

/// `label` stands above code instead of its language.
pub(crate) fn body(b: &Block, room: usize, look: &Look, label: Option<&str>) -> Vec<Row> {
    let all = 0..b.text.len() as u32;
    let plain = look.ink(Color::Text);
    match &b.kind {
        Kind::Head(level) => {
            let ink = look.ink(match level {
                1 => Color::Text,
                2 => Color::Head2,
                3 => Color::Head3,
                4 => Color::Head4,
                _ => Color::Bold,
            });
            let mut rows = flow(&b.text, all, room, true, ink.with(FAT), &styled(b, ink.with(FAT), look), look);
            if *level == 1 {
                let long = rows.iter().map(Vec::len).max().unwrap_or(0);
                rows.iter_mut().for_each(|r| glow(r, look));
                rows.push(dawn(&look.mark(Sign::HeadLine).repeat(long), look));
                rows.last_mut().unwrap().iter_mut().for_each(|c| c.ink.attr = 0);
            }
            rows
        }
        Kind::Text => flow(&b.text, all, room, true, plain, &styled(b, plain, look), look),
        Kind::Code(_) | Kind::Diagram | Kind::Wire | Kind::Front => {
            let lang = match &b.kind {
                Kind::Code(l) => l.as_str(),
                Kind::Front => "yaml",
                _ => "",
            };
            let rule = look.ink(Color::Rule);
            let mut rows = vec![];
            let name = label.unwrap_or(lang);
            if !name.is_empty() {
                let mut row = Row::new();
                deco(&format!("{} ", look.mark(Sign::CodeTop)), rule, &mut row);
                deco(name, look.ink(Color::Dim), &mut row);
                short(&mut row, room);
                rows.push(row);
            }
            let mut bar = Row::new();
            deco(&format!("{} ", look.mark(Sign::CodeBar)), rule, &mut bar);
            for line in flow(&b.text, all, room.saturating_sub(bar.len()), false, plain, &lex(lang, &b.text, plain, look), look) {
                rows.push([&bar[..], &line].concat());
            }
            rows
        }
        Kind::Rule => {
            let mut row = Row::new();
            deco(&look.mark(Sign::Line).repeat(room), look.ink(Color::Rule), &mut row);
            vec![row]
        }
        Kind::Table { columns, cells } => table(b, columns, cells, room, look),
    }
}

/// Empty rows before a block.
pub(crate) fn gap(doc: &Document, n: usize) -> usize {
    if n == 0 {
        return 0;
    }
    let (a, b) = (&doc.blocks[n - 1], &doc.blocks[n]);
    let list = a.inside.iter().zip(&b.inside).take_while(|(x, y)| x == y).any(|(w, _)| matches!(doc.wraps[*w as usize], Wrap::List(_)));
    if list && (a.tight || b.tight) {
        return 0;
    }
    if b.inside.is_empty() && matches!(b.kind, Kind::Head(1 | 2)) { 2 } else { 1 }
}

/// A whole small text, for example an answer next to its note.
pub fn layout(text: &str, room: usize, look: &Look) -> Vec<Row> {
    let mut answer = Answer::default();
    answer.rows(text, room, look, true);
    answer.rows
}

/// Markdown that is still growing. Only its last piece is laid out again, all before it stays.
#[derive(Default)]
pub struct Answer {
    rows: Vec<Row>,
    /// The part of the text and of the rows that more text at the end cannot change.
    text: String,
    fixed: usize,
    room: usize,
    stamp: u64,
    done: bool,
}

impl Answer {
    /// The rows of the text for a width. `done` says that nothing will follow; then references at the end of the text count as well.
    pub fn rows(&mut self, text: &str, room: usize, look: &Look, done: bool) -> &[Row] {
        if self.room != room || self.stamp != look.stamp || self.done != done || !text.starts_with(&self.text) {
            *self = Answer { room, stamp: look.stamp, done, ..Answer::default() };
        }
        self.rows.truncate(self.fixed);
        let source = &text[self.text.len()..];
        let doc = part(source);
        let (cut, last) = doc.settled(source);
        for n in 0..=doc.blocks.len() {
            if n == last {
                self.fixed = self.rows.len();
            }
            if n == doc.blocks.len() {
                break;
            }
            if !self.rows.is_empty() && (n == 0 || gap(&doc, n) > 0) {
                self.rows.push(Row::new());
            }
            let frame = frame(&doc, n, room, look, None);
            let left = room.saturating_sub(frame.head.len()).max(8);
            self.rows.extend(frame.dress(body(&doc.blocks[n], left, look, None)));
        }
        self.text.push_str(&source[..cut]);
        &self.rows
    }
}
