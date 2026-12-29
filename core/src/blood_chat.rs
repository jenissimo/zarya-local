// SPDX-License-Identifier: Apache-2.0
//! One flat cache for text, reader Markdown and Lua-painted tool cards.
//! Translations, callbacks and storage belong to the host. Blood projects
//! and draws a visible block without any per-row or per-glyph callbacks.
use super::{Block, Kind, Letter, SPAN, Screen, State, Style, Theme};
use crate::blood::check_trap;
use crate::screen::{Cell, glyph_widths};

#[repr(C)]
#[derive(Default)]
struct Layout {
    width: u64, limit: u64, used: u64, count: u64, left: u64, note: u64,
    text: u32, dim: u32, head: u32, code: u32, user: u32, think: u32, fail: u32, rule: u32,
    kind: u8, state: u8, open: bool, grows: bool, peek: bool, tail: bool, diff: bool, fold: bool,
}

#[repr(C)]
#[derive(Default)]
struct Window {
    hidden: u64, goal: u64, previous: u64, elapsed: f64,
    head: u64, first: u64, end: u64, cut: u64, shown: u64,
    skip: u64, y: i64, width: u64, height: u64, pen: u64, count: u64,
    thought: bool, peek: bool, dynamic: bool, turning: bool, old: bool, expire: bool, clear: bool,
}

const _: () = assert!(size_of::<Layout>() == 88 && align_of::<Layout>() == 8);
const _: () = assert!(size_of::<Window>() == 128 && align_of::<Window>() == 8);
const _: () = assert!(size_of::<Letter>() == 12 && align_of::<Letter>() == 4);
const _: () = assert!(Kind::Call as u8 == 5 && State::Bad as u8 == 2);

unsafe extern "C" {
    fn zarya_chat_layout(l: &mut Layout, text: *const u8, n: usize, title: *const u8, a: usize,
                         what: *const u8, b: usize, side: *const u8, c: usize, widths: *const u8, m: usize,
                         out: *mut Cell, cap: usize, ends: *mut u64, rows: usize);
    fn zarya_chat_view(v: &mut Window, ends: *const u64, rows: usize);
    fn zarya_chat_draw(v: &mut Window, glyphs: *const Cell, len: usize, ends: *const u64, rows: usize,
                       headline: *const Cell, n: usize, widths: *const u8, m: usize, out: *mut Cell, cap: usize);
    fn zarya_chat_fresh(v: &mut Window, glyphs: *const Cell, len: usize, ends: *const u64, rows: usize,
                        widths: *const u8, m: usize, letters: *mut Letter, count: usize);
}

fn cell((ch, style): (char, Style)) -> Cell {
    Cell { ch: ch as u32, fg: style.fg, bg: style.bg, attr: style.attr }
}

#[derive(Default)]
pub(super) struct Rows {
    pub(super) glyphs: Vec<Cell>,
    ends: Vec<u64>,
}

impl Rows {
    pub(super) fn len(&self) -> usize { self.ends.len() }
    pub(super) fn is_empty(&self) -> bool { self.ends.is_empty() }
    fn finish(&mut self) { self.ends.push(self.glyphs.len() as u64); }
    fn start(&self, row: usize) -> usize { if row == 0 { 0 } else { self.ends[row - 1] as usize } }

    fn layout(l: &mut Layout, text: &str, title: &str, what: &str, side: &str) -> Rows {
        let widths = glyph_widths();
        let w = l.width as usize;
        // A folded card or live thought may be backed by many megabytes.
        // Size the first allocation for its preview, never the entire source.
        let estimate = if l.kind == Kind::Think as u8 && !l.open && !l.peek {
            0
        } else if l.peek || l.kind == Kind::Call as u8 && !l.open {
            let limit = if l.peek { 16 } else { l.limit as usize };
            text.len().min(w.saturating_mul(limit)) + w * 6
        } else { text.len() + w * 3 };
        let mut out = vec![Cell::default(); estimate + 16];
        // The average source row rarely fills a complete terminal row.
        // Room for a half-width average avoids repeating a multi-line layout.
        let mut ends = vec![0; estimate / (w / 2).max(1) + 32];
        loop {
            // SAFETY: separate initialized outputs and immutable UTF-8 inputs.
            // The returned counts include any rows that did not fit.
            unsafe {
                zarya_chat_layout(l, text.as_ptr(), text.len(), title.as_ptr(), title.len(),
                                  what.as_ptr(), what.len(), side.as_ptr(), side.len(), widths.as_ptr(), widths.len(),
                                  out.as_mut_ptr(), out.len(), ends.as_mut_ptr(), ends.len())
            };
            check_trap();
            let (n, rows) = (l.used as usize, l.count as usize);
            if n <= out.len() && rows <= ends.len() {
                out.truncate(n);
                ends.truncate(rows);
                return Rows { glyphs: out, ends };
            }
            out.resize(n, Cell::default());
            ends.resize(rows + 1, 0);
        }
    }

    fn note(&mut self, at: usize, text: &str, style: Style) {
        let start = self.start(at);
        let mut note = self.glyphs[..2].to_vec(); // The bar belongs to this card's state.
        note.extend(text.chars().map(|ch| cell((ch, style))));
        let n = note.len() as u64;
        self.glyphs.splice(start..start, note);
        for end in &mut self.ends[at..] { *end += n; }
        self.ends.insert(at, start as u64 + n);
    }
}

impl Block {
    pub(super) fn layout(&mut self, w: usize, theme: &Theme, look: &reader::Look) -> Rows {
        let open = self.opened(theme);
        self.peek = self.kind == Kind::Think && self.grows && !open;
        let mut l = Layout {
            width: w as u64, kind: self.kind as u8, open, grows: self.grows, peek: self.peek,
            text: theme.text, dim: theme.dim, head: theme.head, code: theme.code,
            user: theme.user, think: theme.think, fail: theme.fail, rule: theme.rule,
            ..Layout::default()
        };
        let mut rows = if let Some(card) = &self.card {
            let picture = self.paint.as_ref().filter(|_| self.picture())
                .and_then(|paint| paint(&card.body, w.saturating_sub(3).max(1), open));
            l.kind = Kind::Call as u8;
            l.state = card.state as u8;
            l.limit = card.rows.unsigned_abs() as u64;
            (l.tail, l.diff) = (card.rows < 0, card.rows > 0);
            let body = if picture.is_some() { "" } else { card.body.trim_end() };
            let mut rows = Rows::layout(&mut l, body, &card.title, &card.what, &card.side);
            self.note = (l.left != 0).then_some(l.note as usize);
            if let Some(at) = self.note {
                let note = tr!("… {} more line, Ctrl+O shows all|… {} more lines, Ctrl+O shows all", l.left);
                rows.note(at, &note, Style::new(theme.think));
            }
            if let Some(lines) = picture {
                for line in lines {
                    rows.glyphs.extend_from_within(..2);
                    rows.glyphs.extend(line.into_iter().map(cell));
                    rows.finish();
                }
            }
            rows
        } else if self.kind == Kind::Answer {
            // Keep reader::Answer's incremental Markdown cache. Reader rows
            // have an explicit continuation for wide glyphs, cached chat rows do not.
            let text = self.text.trim_matches('\n');
            let answer = self.answer.get_or_insert_default().rows(text, w.saturating_sub(2).max(1), look, !self.grows);
            let mut rows = Rows::default();
            rows.glyphs.reserve(answer.iter().map(|row| row.len() + 1).sum());
            rows.ends.reserve(answer.len() + 1);
            for row in answer {
                rows.glyphs.push(cell((' ', Style::new(theme.text))));
                rows.glyphs.extend(row.iter().filter(|c| c.ch != '\0').map(|c| Cell {
                    ch: c.ch as u32, fg: c.ink.fg, bg: c.ink.bg, attr: c.ink.attr,
                }));
                rows.finish();
            }
            rows
        } else {
            if self.kind == Kind::Call { l.kind = Kind::Note as u8; }
            Rows::layout(&mut l, self.text.trim_matches('\n'), "", "", "")
        };
        if l.fold {
            rows.glyphs.extend(format!(" ▴ {}", tr!("fold")).chars().map(|ch| cell((ch, Style::new(theme.think)))));
            rows.finish();
        }
        rows.finish(); // space to the next block
        rows
    }

    fn window(&self) -> Window {
        Window {
            hidden: self.flow.as_ref().map_or(0, |flow| flow.hidden() as u64),
            thought: self.kind == Kind::Think, peek: self.peek, shown: self.shown as u64,
            dynamic: self.flow.is_some() || self.peek, ..Window::default()
        }
    }

    fn project(&self, now: f64) -> Window {
        let mut v = self.window();
        v.goal = self.height.map_or(0, |(_, h)| h as u64);
        if let Some(turn) = &self.turn {
            v.turning = true;
            v.previous = turn.from as u64;
            v.elapsed = now - turn.since;
        }
        let ends = self.lines.as_ref().map_or(&[][..], |rows| rows.ends.as_slice());
        // SAFETY: a read-only row index and disjoint, exclusive output.
        unsafe { zarya_chat_view(&mut v, ends.as_ptr(), ends.len()) };
        check_trap();
        v
    }

    pub(super) fn visible_height(&mut self, now: f64) -> usize {
        // A stationary history block needs no ABI call or resident rows.
        if self.turn.is_none() && self.flow.is_none() && !self.peek {
            self.shown = self.height.unwrap().1;
            return self.shown;
        }
        let v = self.project(now);
        if v.expire { self.turn = None; }
        if v.clear && let Some(turn) = &mut self.turn { turn.old = Rows::default(); }
        self.shown = v.shown as usize;
        self.shown
    }

    pub(super) fn snapshot(&self) -> Rows {
        let v = self.project(0.0);
        let mut old = Rows::default();
        for row in 0..self.shown.min(SPAN) {
            let i = if row < v.head as usize { row } else { (v.first - v.head) as usize + row };
            if let Some(lines) = &self.lines && i < v.end as usize {
                let start = lines.start(i);
                let stop = if i >= v.head as usize && i + 1 == v.end as usize {
                    start + v.cut as usize
                } else { lines.ends[i] as usize };
                old.glyphs.extend_from_slice(&lines.glyphs[start..stop]);
            }
            old.finish();
        }
        old
    }

    #[allow(clippy::too_many_arguments)]
    pub fn draw(&mut self, screen: &mut Screen, theme: &Theme, look: &reader::Look, skip: usize, y: usize, end: usize, now: f64) {
        if self.lines.is_none() { self.lines = Some(self.layout(screen.w, theme, look)); }
        let mut v = self.window();
        let head: Vec<_> = if v.thought {
            self.headline(screen.w, theme, now).into_iter().map(cell).collect()
        } else { Vec::new() };
        let old = self.turn.as_ref().map(|turn| &turn.old).filter(|rows| rows.len() != 0);
        let rows = old.unwrap_or_else(|| self.lines.as_ref().unwrap());
        v.old = old.is_some();
        (v.skip, v.y, v.width, v.height) = (skip as u64, y as i64, screen.w as u64, end.min(screen.h) as u64);
        let widths = glyph_widths();
        // SAFETY: borrowed immutable cache and header. The target is the
        // exclusive Screen cell slice, with its height clipped to the viewport.
        unsafe {
            zarya_chat_draw(&mut v, rows.glyphs.as_ptr(), rows.glyphs.len(), rows.ends.as_ptr(), rows.len(),
                            head.as_ptr(), head.len(), widths.as_ptr(), widths.len(),
                            screen.cells.as_mut_ptr(), screen.cells.len())
        };
        check_trap();
    }

    pub fn fresh(&self, y: isize, (w, h): (usize, usize), now: f64, out: &mut Vec<Letter>) -> Option<(usize, usize)> {
        let flow = self.flow.as_ref().filter(|_| self.turn.is_none())?;
        let rows = self.lines.as_ref()?;
        let mut v = self.window();
        (v.y, v.width, v.height) = (y as i64, w as u64, h as u64);
        let start = out.len();
        out.extend(flow.fresh(now).take(rows.glyphs.len()).map(|(n, age)| Letter { at: 0, n, age }));
        let fresh = &mut out[start..];
        let widths = glyph_widths();
        // SAFETY: only the new suffix is writable; Blood compacts it in place.
        unsafe {
            zarya_chat_fresh(&mut v, rows.glyphs.as_ptr(), rows.glyphs.len(), rows.ends.as_ptr(), rows.len(),
                             widths.as_ptr(), widths.len(), fresh.as_mut_ptr(), fresh.len())
        };
        check_trap();
        out.truncate(start + v.count as usize);
        (flow.live && v.pen != u64::MAX).then(|| (v.pen as usize % w, v.pen as usize / w))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::chat::{Card, Line};
    use crate::screen::NONE;
    use std::hint::black_box;
    use std::time::Instant;

    const THEME: Theme = Theme {
        text: 1, dim: 2, head: 3, code: 4, user: 5, think: 6, fail: 7, accent: 8,
        rule: 9, back: NONE, open: false, thoughts: false,
    };

    fn card(state: State, rows: isize, body: &str) -> Block {
        Block::call(Card {
            title: "тест\t📂".into(), what: "a\t空中\r\n#\n\n☃\nc\nd\n".into(),
            body: body.into(), side: "2.3 s".into(), state, rows,
        })
    }

    fn compare(block: &mut Block, w: usize, theme: &Theme) {
        let look = reader::Look::default();
        let expected = block.rust_layout(w, theme, &look);
        let note = block.note;
        let actual = block.layout(w, theme, &look);
        assert_eq!(block.note, note);
        assert_eq!(expected.len(), actual.len(), "kind {} w {w}", block.kind as u8);
        for (i, line) in expected.iter().enumerate() {
            let row = &actual.glyphs[actual.start(i)..actual.ends[i] as usize];
            assert!(row.iter().copied().eq(line.iter().copied().map(cell)),
                    "kind {} w {w} row {i} {:?}", block.kind as u8, line.iter().map(|x| x.0).collect::<String>());
        }
        let mut v = block.window();
        for hidden in [0, 1, 2, 3, 5, 10, 50, 200, 100_000] {
            let head = usize::from(block.kind == Kind::Think);
            let mut to = expected.len().saturating_sub(1).max(head);
            let mut n = hidden;
            while to > head + 1 && n >= expected[to - 1].len() { to -= 1; n -= expected[to].len(); }
            let cut = if to > head { expected[to - 1].len().saturating_sub(n) } else { 0 };
            let from = if block.peek { to.saturating_sub(4).max(head) } else { head };
            v.hidden = hidden as u64;
            v.dynamic = true;
            // SAFETY: actual holds the complete, immutable index for the cache.
            unsafe { zarya_chat_view(&mut v, actual.ends.as_ptr(), actual.len()) };
            check_trap();
            assert_eq!((v.head, v.first, v.end, v.cut, v.shown),
                       (head as u64, from as u64, to as u64, cut as u64, (head + to - from + 1) as u64));
        }
        block.lines = Some(actual);
        block.height = Some((w, expected.len()));
        let shown = block.visible_height(4000.0);
        for skip in [0, 1, 4, 10] {
            let (mut a, mut b) = (Screen::new(w, 8), Screen::new(w, 8));
            let start = if block.peek { expected.len().saturating_sub(5).max(1) - 1 } else { 0 };
            for (i, y) in (skip..shown.saturating_sub(1)).zip(1..7) {
                let head;
                let line = if block.kind == Kind::Think && i == 0 {
                    head = block.headline(w, theme, 4000.0);
                    &head
                } else { &expected[i + start] };
                let mut x = 0;
                for &(ch, style) in line { x += a.put(x, y, ch, style); }
            }
            block.draw(&mut b, theme, &look, skip, 1, 7, 4000.0);
            assert!(a.cells == b.cells, "draw kind {} w {w} skip {skip}", block.kind as u8);
        }
    }

    #[test]
    fn history_cards_and_unicode_match_rust_at_every_row() {
        let text = "\n  Здравствуйте!\t界 e\u{301}\r\n\n \u{a0}\n🐝\u{200d}🌒\n+ok\n-bad\nאבג\n".repeat(4);
        for w in [0, 1, 2, 3, 4, 5, 8, 12, 29, 81, 132] {
            for open in [false, true] {
                let theme = Theme { open, thoughts: open, ..THEME };
                for kind in [Kind::User, Kind::Note, Kind::Fail, Kind::Think, Kind::Call] {
                    for s in ["", "\n\n", "  hello         there", text.as_str()] {
                        compare(&mut Block::new(kind, s), w, &theme);
                    }
                }
                let mut thought = Block::think(0.0, 13, 28);
                thought.push(&text);
                compare(&mut thought, w, &theme);
                for state in [State::Good, State::Bad, State::Runs] {
                    for limit in [-12, -2, 0, 1, 5, 32] { compare(&mut card(state, limit, &text), w, &theme); }
                }
                let mut painted = card(State::Good, 3, &text).painted(Some(Box::new(|_, _, _| {
                    Some(vec![vec![('界', Style::new(0x123456).bold())], vec![]])
                })));
                compare(&mut painted, w, &theme);
                if w >= 8 {
                    compare(&mut Block::new(Kind::Answer, "## Привет 界\n\n- **one**\n- two\n\n~~~rust\nfn a() {}\n~~~"), w, &theme);
                }
            }
        }
    }

    fn measure(block: &mut Block, blood: bool, cached: bool, iterations: usize) -> (u128, usize) {
        let look = reader::Look::default();
        let mut screen = Screen::new(112, 36);
        let mut total = 0;
        let mut lines: Vec<Line> = Vec::new();
        if cached {
            if blood { block.height(112, &THEME, &look, 0.0); }
            else { lines = block.rust_layout(112, &THEME, &look); }
        }
        let start = Instant::now();
        for i in 0..iterations {
            if cached {
                let skip = i % 40;
                if blood { block.draw(&mut screen, &THEME, &look, skip, 0, 36, 1.0); }
                else {
                    for (y, line) in lines.iter().skip(skip).take(36).enumerate() {
                        let mut x = 0;
                        for &(ch, style) in line { x += screen.put(x, y, ch, style); }
                    }
                }
                total += black_box(&screen.cells)[0].ch as usize;
            } else if blood { total += black_box(block.layout(112, &THEME, &look)).len(); }
            else { total += black_box(block.rust_layout(112, &THEME, &look)).len(); }
        }
        (start.elapsed().as_nanos() / iterations as u128, total)
    }

    #[test]
    #[ignore = "release chat layout and cached viewport; excludes terminal I/O"]
    fn chat_speed() {
        let text = "  Читаю файл src/chat.rs — 空中 e\u{301} 🐝 0123456789 and a few more words.\n".repeat(200);
        let mut thought = Block::think(0.0, 15, 25);
        thought.push(&text);
        for (name, mut block, n) in [
            ("note", Block::new(Kind::Note, &text), 100),
            ("peek", thought, 700),
            ("tail", card(State::Good, -10, &text), 1000),
            ("card", card(State::Good, 1000, &text), 80),
            ("cached", Block::new(Kind::Note, &text), 1200),
        ] {
            let (mut rust, mut blood) = ([0; 5], [0; 5]);
            for i in 0..5 {
                let old = measure(&mut block, false, name == "cached", n);
                let new = measure(&mut block, true, name == "cached", n);
                assert_eq!(old.1, new.1);
                (rust[i], blood[i]) = (old.0, new.0);
            }
            rust.sort_unstable();
            blood.sort_unstable();
            eprintln!("{name} ns/block: Rust {}, Blood {}", rust[2], blood[2]);
        }
    }
}
