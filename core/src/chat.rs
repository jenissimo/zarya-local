//! The conversation as blocks of text. A block is laid out only while it is on the screen.
use crate::screen::{Screen, Style, width};

#[derive(Clone, Copy, PartialEq)]
pub enum Kind {
    User,
    Think,
    Answer,
    Note,
    Fail,
    Call,
}

#[derive(Clone, Copy, PartialEq)]
pub enum State {
    Runs,
    Good,
    Bad,
}

/// What a tool does and what came of it.
pub struct Card {
    pub title: String,
    pub what: String,
    pub body: String,
    pub state: State,
    /// Shown at the right: the time it took.
    pub side: String,
    /// Rows of the body while the card is folded. Below zero they are the last ones.
    pub rows: isize,
}

/// Colors that the look decides, see lua/look.lua.
#[derive(Clone, Copy, PartialEq)]
pub struct Theme {
    pub text: u32,
    pub dim: u32,
    pub head: u32,
    pub code: u32,
    pub user: u32,
    pub think: u32,
    pub fail: u32,
    pub accent: u32,
    pub rule: u32,
    /// Of the whole window. `NONE` leaves the one of the terminal.
    pub back: u32,
    /// The cards are unfolded.
    pub open: bool,
}

type Line = Vec<(char, Style)>;

pub struct Block {
    pub kind: Kind,
    pub text: String,
    pub card: Option<Box<Card>>,
    /// Width and theme it was measured for, and the rows it takes.
    height: Option<(usize, usize)>,
    lines: Option<Vec<Line>>,
    /// More is still coming.
    grows: bool,
    /// What is known of a growing answer, so that not all of it is laid out again.
    answer: Option<Box<reader::Answer>>,
}

impl Block {
    pub fn new(kind: Kind, text: impl Into<String>) -> Block {
        Block { kind, text: text.into(), card: None, height: None, lines: None, grows: false, answer: None }
    }

    pub fn call(card: Card) -> Block {
        Block { card: Some(Box::new(card)), ..Block::new(Kind::Call, "") }
    }

    pub fn push(&mut self, text: &str) {
        self.text.push_str(text);
        self.forget();
    }

    pub fn forget(&mut self) {
        self.height = None;
        self.lines = None;
    }

    pub fn grows(&mut self, on: bool) {
        if self.kind == Kind::Answer && std::mem::replace(&mut self.grows, on) != on {
            self.forget();
        }
    }

    pub fn height(&mut self, room: usize, theme: &Theme, look: &reader::Look) -> usize {
        match self.height {
            Some((w, rows)) if w == room => rows,
            _ => {
                let lines = self.layout(room, theme, look);
                self.height = Some((room, lines.len()));
                self.lines = Some(lines);
                self.lines.as_ref().unwrap().len()
            }
        }
    }

    pub fn hide(&mut self) {
        self.lines = None;
        if !self.grows {
            self.answer = None;
        }
    }

    /// Draws the rows from `skip` on, starting at `y`, until `end`.
    pub fn draw(&mut self, screen: &mut Screen, theme: &Theme, look: &reader::Look, skip: usize, y: usize, end: usize) {
        if self.lines.is_none() {
            self.lines = Some(self.layout(screen.w, theme, look));
        }
        for (line, y) in self.lines.as_ref().unwrap().iter().skip(skip).zip(y..end) {
            let mut x = 0;
            for &(ch, style) in line {
                x += screen.put(x, y, ch, style);
            }
        }
    }

    fn layout(&mut self, w: usize, theme: &Theme, look: &reader::Look) -> Vec<Line> {
        if let Some(card) = &self.card {
            return card.layout(w, theme);
        }
        let base = Style::new(match self.kind {
            Kind::User | Kind::Answer => theme.text,
            Kind::Think => theme.think,
            Kind::Note | Kind::Call => theme.dim,
            Kind::Fail => theme.fail,
        });
        let room = w.saturating_sub(2).max(1);
        let mut lines = Vec::new();
        let text = self.text.trim_matches('\n');
        if self.kind == Kind::Answer {
            let rows = self.answer.get_or_insert_default().rows(text, room, look, !self.grows);
            lines.extend(rows.iter().map(|row| row.iter().filter(|cell| cell.ch != '\0').map(|cell| (cell.ch, Style { fg: cell.ink.fg, bg: cell.ink.bg, attr: cell.ink.attr })).collect::<Line>()));
        } else {
            for raw in text.split('\n') {
                let line: Line = raw.trim_end_matches('\r').chars().map(|c| (if c == '\t' { ' ' } else { c }, base)).collect();
                wrap(&line, room, 0, true, &mut lines);
            }
        }
        if self.kind == Kind::User {
            let bare = Style::new(theme.text).on(theme.user);
            for line in &mut lines {
                for cell in line.iter_mut() {
                    cell.1 = cell.1.on(theme.user);
                }
                let used: usize = line.iter().map(|&(c, _)| width(c)).sum();
                line.insert(0, (' ', bare));
                line.extend(std::iter::repeat_n((' ', bare), w.saturating_sub(used + 1)));
            }
            let empty: Line = vec![(' ', bare); w];
            lines.insert(0, empty.clone());
            lines.push(empty);
        } else {
            for line in &mut lines {
                line.insert(0, (' ', base));
            }
        }
        // Space to the next block.
        lines.push(Vec::new());
        lines
    }
}

impl Card {
    fn layout(&self, w: usize, theme: &Theme) -> Vec<Line> {
        let color = match self.state {
            State::Runs => theme.head,
            State::Good => theme.rule,
            State::Bad => theme.fail,
        };
        let bar = [('▌', Style::new(color)), (' ', Style::new(color))];
        let room = w.saturating_sub(3).max(1);
        let plain = |text: &str, style: Style| -> Line { text.chars().filter(|&c| c != '\r').flat_map(|c| if c == '\t' { vec![' '; 4] } else { vec![c] }).map(|c| (c, style)).collect() };

        let mut head: Vec<Line> = Vec::new();
        for (i, raw) in self.what.lines().enumerate() {
            let mut line = plain(raw, Style::new(theme.text));
            if i == 0 {
                line.splice(0..0, plain(&format!("{} ", self.title), Style::new(theme.head).bold()));
            }
            wrap(&line, room.saturating_sub(self.side.chars().count() + 2), 2, false, &mut head);
        }
        if head.is_empty() {
            head.push(plain(&self.title, Style::new(theme.head).bold()));
        }
        if !theme.open && head.len() > 4 {
            head.truncate(4);
            head.push(plain("…", Style::new(theme.dim)));
        }
        if !self.side.is_empty() {
            let used: usize = head[0].iter().map(|&(c, _)| width(c)).sum();
            head[0].extend(std::iter::repeat_n((' ', Style::new(theme.dim)), room.saturating_sub(used + self.side.chars().count())));
            head[0].extend(plain(&self.side, Style::new(theme.dim)));
        }

        let style = |raw: &str| {
            Style::new(match raw.as_bytes().first() {
                _ if self.state == State::Bad => theme.fail,
                Some(b'+') if self.rows > 0 => theme.code,
                Some(b'-') if self.rows > 0 => theme.fail,
                _ => theme.dim,
            })
        };
        let body = self.body.trim_end();
        let most = if theme.open { usize::MAX } else { self.rows.unsigned_abs() };
        let mut rows: Vec<Line> = Vec::new();
        let mut left = 0;
        if !body.is_empty() && most > 0 {
            let total = body.split('\n').count();
            let mut used = 0;
            let mut add = |raw: &str, rows: &mut Vec<Line>| {
                let mut some = Vec::new();
                // One endless line must not push out all the others.
                let short: String = if theme.open { raw.into() } else { raw.chars().take(room * 3).collect() };
                wrap(&plain(&short, style(raw)), room, 0, false, &mut some);
                let fits = rows.len() + some.len() <= most || rows.is_empty();
                if fits {
                    used += 1;
                    rows.extend(some);
                }
                fits
            };
            if self.rows < 0 && !theme.open {
                let mut parts = Vec::new();
                for raw in body.rsplit('\n') {
                    let mut some = vec![Vec::new(); parts.iter().map(Vec::len).sum()];
                    let known = some.len();
                    if !add(raw, &mut some) {
                        break;
                    }
                    parts.push(some.split_off(known));
                }
                rows = parts.into_iter().rev().flatten().collect();
            } else {
                for raw in body.split('\n') {
                    if !add(raw, &mut rows) {
                        break;
                    }
                }
            }
            left = total - used;
        }
        if left > 0 {
            let note = plain(&tr!("… {} more line, Ctrl+O shows all|… {} more lines, Ctrl+O shows all", left), Style::new(theme.think));
            rows.insert(if self.rows < 0 { 0 } else { rows.len() }, note);
        }
        let mut lines: Vec<Line> = head.into_iter().chain(rows).map(|line| bar.iter().copied().chain(line).collect()).collect();
        lines.push(Vec::new());
        lines
    }
}

pub fn wrap(line: &[(char, Style)], room: usize, indent: usize, words: bool, out: &mut Vec<Line>) {
    let indent = if indent * 2 > room { 0 } else { indent };
    let mut start = 0;
    let mut lead = 0;
    loop {
        let (mut used, mut end, mut space) = (lead, start, None);
        while end < line.len() {
            let w = width(line[end].0);
            if used + w > room {
                break;
            }
            used += w;
            if line[end].0 == ' ' {
                space = Some(end);
            }
            end += 1;
        }
        let mut row: Line = vec![(' ', Style::new(crate::screen::NONE)); lead];
        if end == line.len() {
            row.extend_from_slice(&line[start..]);
            out.push(row);
            return;
        }
        // The word that does not fit goes down as a whole, unless it fills the row alone.
        let mut next = end.max(start + 1);
        if words && line[end].0 != ' ' && let Some(space) = space.filter(|&s| s > start + lead) {
            next = space + 1;
        }
        row.extend_from_slice(&line[start..next]);
        out.push(row);
        while words && next < line.len() && line[next].0 == ' ' {
            next += 1;
        }
        if next >= line.len() {
            return;
        }
        (start, lead) = (next, indent);
    }
}
