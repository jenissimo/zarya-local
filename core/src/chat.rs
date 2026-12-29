//! The conversation as blocks of text. A block is laid out only while it is on the screen.
#[cfg(feature = "blood")]
use crate::blood::Flow;
#[cfg(not(feature = "blood"))]
use crate::flow::Flow;
use crate::flow::Letter;
use crate::screen::{ITALIC, Screen, Style, width};

#[cfg(feature = "blood")]
#[path = "blood_chat.rs"]
mod blood_chat;
#[cfg(feature = "blood")]
use blood_chat::Rows;
#[cfg(not(feature = "blood"))]
type Rows = Vec<Line>;

#[repr(u8)]
#[derive(Clone, Copy, PartialEq)]
pub enum Kind {
    User,
    Think,
    Answer,
    Note,
    Fail,
    Call,
}

#[repr(u8)]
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
    /// The thoughts are unfolded.
    pub thoughts: bool,
}

type Line = Vec<(char, Style)>;

/// Draws the result of a tool for a width, folded or open. Nothing if the card has to show the text itself.
pub type Paint = Box<dyn Fn(&str, usize, bool) -> Option<Vec<Line>>>;

/// Rows of a thought that is still going on. All of it is one key away.
pub const PEEK: usize = 4;
/// An open thought with more rows than this can be folded at its end too.
#[cfg(any(test, not(feature = "blood")))]
const LONG: usize = 10;
/// The last rows may still wait for their turn, so more of them are laid out than are shown.
#[cfg(any(test, not(feature = "blood")))]
const SPARE: usize = 12;
/// How long a block takes to fold, in milliseconds, and how many of its rows take part in it.
#[cfg(not(feature = "blood"))]
const TURN: f64 = 260.0;
const SPAN: usize = 48;

/// What is known of a thought. Nothing is of one from an earlier day.
pub struct Thought {
    since: f64,
    took: Option<f64>,
    /// What the engine had counted before it, and up to its last word.
    base: u64,
    tokens: u64,
    /// A count that came after the last word. It may belong to what follows.
    next: Option<(u64, f64)>,
}

/// On its way to another number of rows.
struct Turn {
    from: usize,
    since: f64,
    /// What it looked like before it began to fold.
    old: Rows,
}

/// Which of its lines a block shows: the ones above `head`, then `from` to `to`, and `cut` letters of the last one.
#[cfg(not(feature = "blood"))]
struct View {
    head: usize,
    from: usize,
    to: usize,
    cut: usize,
}

/// Something that goes on with a block right now, for the look. See lua/motion.lua.
pub struct Mark {
    pub what: &'static str,
    pub y: isize,
    pub rows: usize,
    pub age: f64,
    pub bad: bool,
    /// There is more of it than these rows.
    pub more: bool,
}

pub struct Block {
    pub kind: Kind,
    pub text: String,
    pub card: Option<Box<Card>>,
    paint: Option<Paint>,
    /// What the user wants with this one alone. Without it the theme decides.
    open: Option<bool>,
    thought: Option<Thought>,
    /// When it came, and when the work on it ended. Nothing if nobody has to see that.
    pub born: Option<f64>,
    pub ended: Option<f64>,
    /// Width and theme it was measured for, and the rows it takes.
    height: Option<(usize, usize)>,
    lines: Option<Rows>,
    /// The rows of the last frame.
    shown: usize,
    /// The row that tells how much of a card is hidden.
    note: Option<usize>,
    /// More is still coming.
    grows: bool,
    /// Only the end of a growing thought is laid out.
    peek: bool,
    /// What is known of a growing answer, so that not all of it is laid out again.
    answer: Option<Box<reader::Answer>>,
    flow: Option<Box<Flow>>,
    /// Letters that have come since the last layout, and all of that layout.
    fed: usize,
    cells: usize,
    turn: Option<Turn>,
}

impl Block {
    pub fn new(kind: Kind, text: impl Into<String>) -> Block {
        Block {
            kind, text: text.into(), card: None, paint: None, open: None, thought: None, born: None, ended: None, height: None, lines: None, shown: 0, note: None,
            grows: false, peek: false, answer: None, flow: None, fed: 0, cells: 0, turn: None,
        }
    }

    pub fn call(card: Card) -> Block {
        Block { card: Some(Box::new(card)), ..Block::new(Kind::Call, "") }
    }

    /// The tool draws its result itself.
    pub fn painted(self, paint: Option<Paint>) -> Block {
        Block { paint, ..self }
    }

    /// Whether what it shows is a picture.
    fn picture(&self) -> bool {
        self.paint.is_some() && self.card.as_ref().is_some_and(|card| card.state == State::Good && !card.body.is_empty())
    }

    /// A thought begins. `base` and `tokens` are what the engine had counted before its first word and with it.
    pub fn think(now: f64, base: u64, tokens: u64) -> Block {
        Block { grows: true, thought: Some(Thought { since: now, took: None, base, tokens, next: None }), ..Block::new(Kind::Think, "") }
    }

    /// Whether more text of this kind belongs to it.
    pub fn takes(&self, kind: Kind) -> bool {
        self.kind == kind && (kind != Kind::Think || self.grows)
    }

    pub fn push(&mut self, text: &str) {
        self.text.push_str(text);
        self.fed += text.chars().filter(|&c| c >= ' ').count();
        if let Some(thought) = &mut self.thought {
            thought.tokens = thought.next.take().map_or(thought.tokens, |(n, _)| n);
        }
        // The lines stay until the next frame: it may have to show how they fold.
        self.height = None;
    }

    pub fn counted(&mut self, tokens: u64, now: f64) {
        if let Some(thought) = self.thought.as_mut().filter(|thought| thought.took.is_none()) {
            thought.tokens = thought.next.replace((tokens, now)).map_or(thought.tokens, |(n, _)| n);
        }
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

    /// Its letters get a steady pace, and are fresh for `keep` milliseconds.
    pub fn paces(&mut self, keep: f64) {
        self.flow.get_or_insert_default().keep = keep;
    }

    /// Whether more letters come. What waits is shown at once when they do not.
    pub fn flows(&mut self, on: bool) {
        if let Some(flow) = &mut self.flow {
            flow.live = on;
        }
    }

    /// Whether the next frame differs from this one even if nothing happens.
    pub fn moves(&self) -> bool {
        self.turn.is_some() || self.flow.as_ref().is_some_and(|flow| flow.hidden() > 0)
    }

    pub fn growing(&self) -> bool {
        self.grows
    }

    pub fn opened(&self, theme: &Theme) -> bool {
        self.open.unwrap_or(if self.kind == Kind::Think { theme.thoughts } else { theme.open })
    }

    /// Unfolds it or folds it, whatever the theme says.
    pub fn toggle(&mut self, theme: &Theme, now: f64, lively: bool) {
        self.turn(now, lively);
        self.open = Some(!self.opened(theme));
    }

    /// From now on it does what the theme says.
    pub fn follow(&mut self) {
        (self.open, self.turn) = (None, None);
        self.forget();
    }

    fn turn(&mut self, now: f64, lively: bool) {
        self.turn = (lively && self.shown > 0).then(|| {
            #[cfg(feature = "blood")]
            let old = self.snapshot();
            #[cfg(not(feature = "blood"))]
            let old = {
                let view = self.view();
                (0..self.shown.min(SPAN)).map(|row| self.row(row, &view).to_vec()).collect()
            };
            Turn { from: self.shown, since: now, old }
        });
        self.forget();
    }

    /// The thought has come to its end. It folds, unless it has to stay open.
    pub fn over(&mut self, theme: &Theme, now: f64, lively: bool) {
        if self.kind != Kind::Think || !self.grows {
            return;
        }
        if let Some(thought) = &mut self.thought {
            thought.took = Some(now - thought.since);
            thought.tokens = thought.next.take().filter(|&(_, at)| now - at > 20.0).map_or(thought.tokens, |(n, _)| n);
        }
        if self.opened(theme) {
            self.flows(false);
            // Its last row comes now.
            self.forget();
        } else {
            self.turn(now, lively);
            self.flow = None;
        }
        self.grows = false;
    }

    /// Whether a click on this row of it folds and unfolds it. Any row of a thought does: its head may be far above the screen.
    pub fn handle(&self, row: isize) -> bool {
        if self.kind == Kind::Think {
            return (0..self.shown as isize - 1).contains(&row);
        }
        let folds = self.card.as_ref().is_some_and(|card| !card.body.trim().is_empty() || card.what.lines().count() > 4);
        folds && (row == 0 || self.note.is_some_and(|note| note as isize == row))
    }

    /// Its rows in this frame.
    pub fn height(&mut self, room: usize, theme: &Theme, look: &reader::Look, now: f64) -> usize {
        let busy = self.turn.is_some() || self.flow.is_some() || self.peek;
        if self.height.is_none_or(|(w, _)| w != room) || busy && self.lines.is_none() {
            let lines = self.layout(room, theme, look);
            self.height = Some((room, lines.len()));
            let fed = std::mem::take(&mut self.fed);
            if let Some(flow) = &mut self.flow {
                // Signs of Markdown go away, and a table can get wider at once: only what is new in both counts.
                let cells = if self.kind == Kind::Answer {
                    #[cfg(feature = "blood")]
                    { lines.glyphs.len() }
                    #[cfg(not(feature = "blood"))]
                    { lines.iter().map(Vec::len).sum() }
                } else { self.cells + fed };
                flow.feed(fed.min(cells.saturating_sub(self.cells)), now);
                self.cells = cells;
            }
            self.lines = Some(lines);
        }
        if let Some(flow) = &mut self.flow {
            flow.step(now);
            if flow.over() {
                self.flow = None;
            }
        }
        self.visible_height(now)
    }

    #[cfg(not(feature = "blood"))]
    fn visible_height(&mut self, now: f64) -> usize {
        let goal = if self.flow.is_some() || self.peek {
            let view = self.view();
            view.head + view.to - view.from + 1
        } else {
            self.height.unwrap().1
        };
        self.turn.take_if(|turn| now - turn.since >= TURN);
        self.shown = match &mut self.turn {
            Some(turn) => {
                let left = (1.0 - (now - turn.since) / TURN).clamp(0.0, 1.0).powi(3);
                if goal >= turn.from {
                    turn.old.clear();
                    let far = goal.min(turn.from + SPAN);
                    far - ((far - turn.from) as f64 * left).round() as usize
                } else {
                    goal + ((turn.from.min(goal + SPAN) - goal) as f64 * left).round() as usize
                }
            }
            None => goal,
        };
        self.shown
    }

    pub fn hide(&mut self) {
        if self.turn.is_some() || self.flow.is_some() || self.peek {
            return;
        }
        self.lines = None;
        if !self.grows {
            self.answer = None;
        }
    }

    #[cfg(not(feature = "blood"))]
    fn view(&self) -> View {
        let lines = self.lines.as_deref().unwrap_or_default();
        let head = (self.kind == Kind::Think && !lines.is_empty()) as usize;
        // The last one is the space to the next block.
        let mut to = lines.len().saturating_sub(1).max(head);
        let mut hidden = self.flow.as_ref().map_or(0, |flow| flow.hidden());
        while to > head + 1 && hidden >= lines[to - 1].len() {
            to -= 1;
            hidden -= lines[to].len();
        }
        let cut = if to > head { lines[to - 1].len().saturating_sub(hidden) } else { 0 };
        View { head, from: if self.peek { to.saturating_sub(PEEK).max(head) } else { head }, to, cut }
    }

    #[cfg(not(feature = "blood"))]
    fn row(&self, row: usize, view: &View) -> &[(char, Style)] {
        let lines = self.lines.as_deref().unwrap_or_default();
        if row < view.head {
            return &lines[row];
        }
        match view.from + row - view.head {
            n if n + 1 == view.to => &lines[n][..view.cut],
            n if n < view.to => &lines[n],
            _ => &[],
        }
    }

    /// Draws the rows from `skip` on, starting at `y`, until `end`. The height is known already.
    #[allow(clippy::too_many_arguments)]
    #[cfg(not(feature = "blood"))]
    pub fn draw(&mut self, screen: &mut Screen, theme: &Theme, look: &reader::Look, skip: usize, y: usize, end: usize, now: f64) {
        if self.lines.is_none() {
            self.lines = Some(self.layout(screen.w, theme, look));
        }
        let head = (self.kind == Kind::Think).then(|| self.headline(screen.w, theme, now));
        let view = self.view();
        let old = self.turn.as_ref().map(|turn| &turn.old).filter(|old| !old.is_empty());
        for (row, y) in (skip..self.shown.saturating_sub(1)).zip(y..end) {
            let line = match (&head, old) {
                (Some(head), _) if row == 0 => &head[..],
                (_, Some(old)) => old.get(row).map_or(&[][..], |line| &line[..]),
                _ => self.row(row, &view),
            };
            let mut x = 0;
            for &(ch, style) in line {
                x += screen.put(x, y, ch, style);
            }
        }
    }

    /// The letters that have just come, from the newest one back, in a view of `w` columns and `h` rows. `y` is the first row of
    /// the block there. Returns the place for the next letter.
    #[cfg(not(feature = "blood"))]
    pub fn fresh(&self, y: isize, (w, h): (usize, usize), now: f64, out: &mut Vec<Letter>) -> Option<(usize, usize)> {
        let flow = self.flow.as_ref().filter(|_| self.turn.is_none())?;
        let (view, lines) = (self.view(), self.lines.as_deref()?);
        let mut pen = None;
        let mut letters = flow.fresh(now);
        'all: for n in (view.from..view.to).rev() {
            let line = &lines[n][..if n + 1 == view.to { view.cut } else { lines[n].len() }];
            let row = y + (view.head + n - view.from) as isize;
            let mut x: usize = line.iter().map(|&(ch, _)| width(ch)).sum();
            if n + 1 == view.to && (0..h as isize).contains(&row) && x < w {
                pen = Some((x, row as usize));
            }
            // The margin has letters of its own, but nothing new in them.
            let margin = line.iter().position(|&(ch, _)| ch != ' ').unwrap_or(line.len());
            for (i, &(ch, _)) in line.iter().enumerate().rev() {
                let Some((n, age)) = letters.next() else { break 'all };
                x -= width(ch);
                if i >= margin && width(ch) > 0 && x < w && (0..h as isize).contains(&row) {
                    out.push(Letter { at: (row as usize * w + x) as u32, n, age });
                }
            }
        }
        pen.filter(|_| flow.live)
    }

    /// What goes on with it, for the look. `y` is its first row on the screen.
    pub fn marks(&self, y: isize, now: f64, out: &mut Vec<Mark>) {
        let mut mark = |what, since: f64, bad| out.push(Mark { what, y, rows: self.shown.saturating_sub(1), age: now - since, bad, more: self.lines.as_ref().is_some_and(|lines| lines.len() > PEEK + 2) });
        let state = self.card.as_ref().map(|card| card.state);
        if let Some(thought) = self.thought.as_ref().filter(|_| self.grows) {
            mark(if self.peek { "peek" } else { "think" }, thought.since, false);
        }
        if state == Some(State::Runs) {
            mark("run", 0.0, false);
        }
        if let Some(turn) = &self.turn {
            mark(if turn.old.is_empty() { "unfold" } else { "fold" }, turn.since, false);
        }
        if let Some(born) = self.born.filter(|born| now - born < 900.0) {
            mark(if state.is_some() { "card" } else { "said" }, born, false);
        }
        if let Some(ended) = self.ended.filter(|ended| now - ended < 1200.0) {
            mark(if self.picture() { "picture" } else if state.is_some() { "done" } else { "answered" }, ended, state == Some(State::Bad));
        }
    }

    /// The row above a thought: what it took, and its last words while it is folded.
    fn headline(&self, w: usize, theme: &Theme, now: f64) -> Line {
        let (open, faint) = (self.opened(theme), Style::new(theme.think));
        let put = |line: &mut Line, text: &str, style: Style| line.extend(text.chars().map(|ch| (ch, style)));
        let used = |line: &Line| line.iter().map(|&(ch, _)| width(ch)).sum::<usize>();
        let mut line = Line::new();
        put(&mut line, if open { " ▾ " } else { " ▸ " }, faint);
        let mut name = match &self.thought {
            Some(Thought { took: Some(ms), .. }) => tr!("Thought for {}", spent(ms / 1000.0)),
            Some(thought) => {
                let seconds = ((now - thought.since) / 1000.0).max(0.0) as u64;
                format!("{} · {}", tr!("Thinking"), if seconds < 60 { tr!("{} s", seconds) } else { tr!("{} min {} s", seconds / 60, seconds % 60) })
            }
            None => tr!("Thoughts"),
        };
        // Only what the engine has counted. Pieces of the stream are not tokens.
        let tokens = self.thought.as_ref().map_or(0, |thought| thought.next.map_or(thought.tokens, |(n, _)| n).saturating_sub(thought.base));
        if tokens > 0 {
            name += &format!(" · {}", tr!("{} tok", tokens));
        }
        put(&mut line, &name, Style::new(theme.dim));
        let left = w.saturating_sub(used(&line));
        if self.grows || open {
            let hint = if self.grows { "Ctrl+T ".into() } else { tr!("fold: click or Ctrl+T") + " " };
            let long: usize = hint.chars().map(width).sum();
            if left > long + 2 {
                put(&mut line, &" ".repeat(left - long), faint);
                put(&mut line, &hint, faint);
            }
        } else if left > 16 {
            let (words, mut room) = (last_words(&self.text), left - 4);
            put(&mut line, "  ", faint);
            for ch in words.chars() {
                if width(ch) > room {
                    put(&mut line, "…", faint);
                    break;
                }
                room -= width(ch);
                line.push((ch, Style { attr: ITALIC, ..faint }));
            }
        }
        line
    }

    #[cfg(not(feature = "blood"))]
    fn layout(&mut self, w: usize, theme: &Theme, look: &reader::Look) -> Rows {
        self.rust_layout(w, theme, look)
    }

    #[cfg(any(test, not(feature = "blood")))]
    fn rust_layout(&mut self, w: usize, theme: &Theme, look: &reader::Look) -> Vec<Line> {
        let open = self.opened(theme);
        self.peek = self.kind == Kind::Think && self.grows && !open;
        if let Some(card) = &self.card {
            let picture = self.paint.as_ref().filter(|_| self.picture()).and_then(|paint| paint(&card.body, w.saturating_sub(3).max(1), open));
            let (lines, note) = card.layout(w, theme, open, picture);
            self.note = note;
            return lines;
        }
        if self.kind == Kind::Think {
            return self.thinking(w, theme, open);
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
                wrap(&letters(raw, base), room, 0, true, &mut lines);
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

    /// A thought: its head, which every frame makes anew, then all of it, or its last rows while it goes on.
    #[cfg(any(test, not(feature = "blood")))]
    fn thinking(&self, w: usize, theme: &Theme, open: bool) -> Vec<Line> {
        let (style, room) = (Style::new(theme.think), w.saturating_sub(4).max(1));
        let text = self.text.trim_matches('\n');
        let mut lines = vec![Line::new()];
        if open {
            for raw in text.split('\n') {
                wrap(&letters(raw, style), room, 0, true, &mut lines);
            }
        } else if self.peek {
            let (mut parts, mut rows) = (Vec::new(), 0);
            // Empty rows would take the place of words.
            for raw in text.rsplit('\n').filter(|raw| !raw.trim().is_empty()) {
                let mut some = Vec::new();
                wrap(&letters(raw, style), room, 0, true, &mut some);
                rows += some.len();
                parts.push(some);
                if rows >= PEEK + SPARE {
                    break;
                }
            }
            lines.extend(parts.into_iter().rev().flatten());
        }
        for line in &mut lines[1..] {
            line.splice(0..0, [(' ', style); 3]);
        }
        // Who has read a long one to its end does not see the head any more.
        if open && !self.grows && lines.len() > LONG {
            lines.push(format!(" ▴ {}", tr!("fold")).chars().map(|ch| (ch, style)).collect());
        }
        lines.push(Line::new());
        lines
    }
}

#[cfg(any(test, not(feature = "blood")))]
fn letters(raw: &str, style: Style) -> Line {
    raw.trim_end_matches('\r').chars().map(|c| (if c == '\t' { ' ' } else { c }, style)).collect()
}

/// The last sentence of a text.
fn last_words(text: &str) -> &str {
    let marks = |c: char| c.is_whitespace() || "*#>-_`".contains(c);
    let line = text.lines().rev().map(|line| line.trim_matches(marks)).find(|line| !line.is_empty()).unwrap_or("");
    let body = line.trim_end_matches(['.', '!', '?', '…', ':']);
    let from = body.char_indices().filter(|&(i, c)| matches!(c, '.' | '!' | '?') && body[i + 1..].starts_with(' ')).last().map_or(0, |(i, _)| i + 2);
    if line[from..].chars().count() < 12 { line } else { &line[from..] }
}

pub fn spent(seconds: f64) -> String {
    match seconds {
        ..1.0 => tr!("{} ms", format!("{:.0}", (seconds * 1000.0).max(1.0))),
        1.0..60.0 => tr!("{} s", format!("{seconds:.1}")),
        _ => tr!("{} min {} s", seconds as u64 / 60, seconds as u64 % 60),
    }
}

#[cfg(any(test, not(feature = "blood")))]
impl Card {
    /// Its lines, and which of them tells how much is hidden.
    fn layout(&self, w: usize, theme: &Theme, open: bool, picture: Option<Vec<Line>>) -> (Vec<Line>, Option<usize>) {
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
        if !open && head.len() > 4 {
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
        let most = if open { usize::MAX } else { self.rows.unsigned_abs() };
        let mut rows: Vec<Line> = Vec::new();
        let mut left = 0;
        if let Some(picture) = picture {
            rows = picture;
        } else if !body.is_empty() && most > 0 {
            let total = body.split('\n').count();
            let mut used = 0;
            let mut add = |raw: &str, rows: &mut Vec<Line>| {
                let mut some = Vec::new();
                // One endless line must not push out all the others.
                let short: String = if open { raw.into() } else { raw.chars().take(room * 3).collect() };
                wrap(&plain(&short, style(raw)), room, 0, false, &mut some);
                let fits = rows.len() + some.len() <= most || rows.is_empty();
                if fits {
                    used += 1;
                    rows.extend(some);
                }
                fits
            };
            if self.rows < 0 && !open {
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
        let mut place = None;
        if left > 0 {
            let note = plain(&tr!("… {} more line, Ctrl+O shows all|… {} more lines, Ctrl+O shows all", left), Style::new(theme.think));
            let at = if self.rows < 0 { 0 } else { rows.len() };
            rows.insert(at, note);
            place = Some(head.len() + at);
        }
        let mut lines: Vec<Line> = head.into_iter().chain(rows).map(|line| bar.iter().copied().chain(line).collect()).collect();
        lines.push(Vec::new());
        (lines, place)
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

#[cfg(test)]
mod tests {
    use super::*;

    const THEME: Theme = Theme { text: 1, dim: 2, head: 3, code: 4, user: 5, think: 6, fail: 7, accent: 8, rule: 9, back: 10, open: false, thoughts: false };

    fn rows(block: &mut Block, theme: &Theme, w: usize, now: f64) -> Vec<String> {
        let mut screen = Screen::new(w, 60);
        let look = reader::Look::default();
        let height = block.height(w, theme, &look, now);
        block.draw(&mut screen, theme, &look, 0, 0, 60, now);
        let row = |y: usize| screen.cells[y * w..(y + 1) * w].iter().filter(|cell| cell.ch != 0).filter_map(|cell| char::from_u32(cell.ch)).collect::<String>();
        (0..height).map(|y| row(y).trim_end().to_string()).collect()
    }

    fn thinking(words: &str) -> Block {
        let mut block = Block::think(1000.0, 10, 10);
        block.push(words);
        block
    }

    #[test]
    fn a_thought_shows_its_end_and_folds_to_a_line() {
        let mut block = thinking("one\n\ntwo\nthree\nfour\nfive\nFirst this. Мы берём 空中 второй путь.");
        block.counted(52, 3000.0);
        let live = rows(&mut block, &THEME, 70, 3400.0);
        assert!(live[0].starts_with(" ▸ Thinking · 2 s · 42 tok") && live[0].ends_with("Ctrl+T"), "{live:?}");
        assert_eq!(live[1..], ["   three", "   four", "   five", "   First this. Мы берём 空中 второй путь.", ""]);
        block.over(&THEME, 4500.0, false);
        assert_eq!(rows(&mut block, &THEME, 70, 9000.0), [" ▸ Thought for 3.5 s · 42 tok  Мы берём 空中 второй путь.", ""]);
        assert_eq!(rows(&mut block, &THEME, 48, 9000.0)[0], " ▸ Thought for 3.5 s · 42 tok  Мы берём 空中 в…");
        // One alone, whatever the others do.
        block.toggle(&THEME, 9000.0, false);
        let open = rows(&mut block, &THEME, 70, 9000.0);
        assert!(open[0].starts_with(" ▾ Thought for 3.5 s · 42 tok  ") && open[0].ends_with("  fold: click or Ctrl+T"), "{open:?}");
        assert_eq!(open[1..4], ["   one", "", "   two"]);
        // Any row folds it again, but not the space below it.
        assert!(block.handle(0) && block.handle(3) && block.handle(7) && !block.handle(8) && !block.handle(-1));
        assert_eq!(rows(&mut block, &THEME, 40, 9000.0)[0], " ▾ Thought for 3.5 s · 42 tok");
        block.follow();
        assert_eq!(rows(&mut block, &THEME, 70, 9000.0).len(), 2);
        block.follow();
        assert_eq!(rows(&mut block, &Theme { thoughts: true, ..THEME }, 70, 9000.0).len(), 9);
    }

    #[test]
    fn an_old_thought_invents_no_numbers() {
        let mut block = Block::new(Kind::Think, "**Plan**\nRead it, then write.\n");
        assert_eq!(rows(&mut block, &THEME, 60, 0.0), [" ▸ Thoughts  Read it, then write.", ""]);
        assert!(!block.takes(Kind::Think) && thinking("x").takes(Kind::Think));
    }

    #[test]
    fn a_count_after_the_last_word_belongs_to_the_answer() {
        let mut block = thinking("word");
        block.counted(30, 2000.0);
        block.push(" word");
        block.counted(34, 2100.0);
        block.over(&THEME, 2101.0, false);
        assert!(rows(&mut block, &THEME, 60, 2200.0)[0].contains("1.1 s · 20 tok"));
    }

    #[test]
    fn folding_goes_row_by_row_and_then_stands_still() {
        let mut block = thinking(&(0..30).map(|i| format!("row {i}\n")).collect::<String>());
        assert_eq!(rows(&mut block, &THEME, 40, 1100.0).len(), PEEK + 2);
        block.over(&THEME, 2000.0, true);
        let steps: Vec<usize> = (0..30).map(|i| rows(&mut block, &THEME, 40, 2000.0 + i as f64 * 10.0).len()).collect();
        assert!(steps[0] == PEEK + 2 && steps[29] == 2 && steps.windows(2).all(|two| two[0] >= two[1]), "{steps:?}");
        assert!(!block.moves());
        block.toggle(&THEME, 3000.0, true);
        let steps: Vec<usize> = (0..30).map(|i| rows(&mut block, &THEME, 40, 3000.0 + i as f64 * 10.0).len()).collect();
        assert!(steps[0] == 2 && steps[29] == 33 && steps.windows(2).all(|two| two[0] <= two[1]), "{steps:?}");
        assert_eq!(rows(&mut block, &THEME, 40, 4000.0)[30..], ["   row 29", " ▴ fold", ""]);
    }

    #[test]
    fn a_long_thought_that_stays_open_gets_its_last_row_at_the_end() {
        let theme = Theme { thoughts: true, ..THEME };
        let mut block = thinking(&(0..20).map(|i| format!("row {i}\n")).collect::<String>());
        assert_eq!(rows(&mut block, &theme, 40, 1100.0)[20..], ["   row 19", ""]);
        block.over(&theme, 2000.0, true);
        assert_eq!(rows(&mut block, &theme, 40, 2001.0)[20..], ["   row 19", " ▴ fold", ""]);
    }

    #[test]
    fn fresh_letters_know_their_cells() {
        let mut block = Block::new(Kind::Answer, "");
        block.grows(true);
        block.paces(1000.0);
        block.flows(true);
        block.push("空中 мир");
        rows(&mut block, &THEME, 20, 0.0);
        // Nothing is seen in the first moment, and everything at the end.
        let mut letters = Vec::new();
        assert_eq!(block.fresh(5, (20, 9), 0.0, &mut letters), Some((1, 5)));
        assert!(letters.is_empty());
        rows(&mut block, &THEME, 20, 400.0);
        assert_eq!(block.fresh(5, (20, 9), 450.0, &mut letters), Some((9, 5)));
        assert_eq!(letters.iter().map(|letter| letter.at as usize - 100).collect::<Vec<_>>(), [8, 7, 6, 5, 3, 1]);
        assert!(letters.iter().all(|letter| letter.age == 50.0));
        block.flows(false);
        assert_eq!(rows(&mut block, &THEME, 20, 500.0), [" 空中 мир", ""]);
        assert_eq!(block.fresh(5, (20, 9), 500.0, &mut letters), None);
    }

    #[test]
    fn one_card_unfolds_alone() {
        let card = Card { title: "read".into(), what: "a.txt".into(), body: "1\n2\n3\n4\n5".into(), state: State::Good, side: String::new(), rows: 2 };
        let mut block = Block::call(card);
        assert_eq!(rows(&mut block, &THEME, 60, 0.0).len(), 5);
        assert!(block.handle(0) && !block.handle(1) && block.handle(3) && !block.handle(4));
        block.toggle(&THEME, 0.0, false);
        assert_eq!(rows(&mut block, &THEME, 60, 0.0).len(), 7);
        assert!(block.handle(0) && !block.handle(3));
    }
}
