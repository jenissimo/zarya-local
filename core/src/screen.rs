//! A grid of cells. Only what differs from the last frame goes to the terminal.
#[cfg(any(test, not(feature = "blood")))]
use std::io::Write;
use unicode_width::UnicodeWidthChar;

#[cfg(any(test, not(feature = "blood")))]
#[path = "cascade.rs"]
mod cascade;
#[cfg(not(feature = "blood"))]
pub use cascade::Palette;
#[cfg(feature = "blood")]
#[path = "blood_cascade.rs"]
mod blood_cascade;
#[cfg(feature = "blood")]
pub use blood_cascade::Palette;
#[cfg(feature = "blood")]
#[path = "blood_screen.rs"]
mod blood_screen;
#[cfg(feature = "blood")]
pub(crate) use blood_screen::glyph_widths;
#[cfg(all(feature = "blood", windows))]
pub(crate) use blood_screen::osc;

/// The terminal's own color.
pub const NONE: u32 = 0xff00_0000;
pub use reader::{BOLD, ITALIC, STRIKE, UNDERLINE};

/// Extensions write these directly, see core.lua.
#[repr(C)]
#[derive(Clone, Copy, PartialEq)]
pub struct Cell {
    /// Zero in the second half of a wide character.
    pub ch: u32,
    pub fg: u32,
    pub bg: u32,
    pub attr: u32,
}
const BLANK: Cell = Cell { ch: 32, fg: NONE, bg: NONE, attr: 0 };
impl Default for Cell {
    fn default() -> Cell {
        BLANK
    }
}

#[derive(Clone, Copy, PartialEq)]
pub struct Style {
    pub fg: u32,
    pub bg: u32,
    pub attr: u32,
}
impl Style {
    pub fn new(fg: u32) -> Style {
        Style { fg, bg: NONE, attr: 0 }
    }
    pub fn bold(self) -> Style {
        Style { attr: self.attr | BOLD, ..self }
    }
    pub fn on(self, bg: u32) -> Style {
        Style { bg, ..self }
    }
}

pub fn width(ch: char) -> usize {
    ch.width().unwrap_or(0)
}

/// Shows everything in one color, by brightness, like an old tube.
#[derive(PartialEq)]
pub struct Tube {
    shades: Vec<u32>,
    /// This color stays what it is.
    keep: u32,
}
impl Tube {
    /// `stops` go from the darkest to the brightest.
    pub fn new(stops: &[u32], keep: u32) -> Option<Tube> {
        #[cfg(feature = "blood")]
        { blood_cascade::tube(stops, keep) }
        #[cfg(not(feature = "blood"))]
        { Self::rust_new(stops, keep) }
    }

    #[cfg(any(test, not(feature = "blood")))]
    fn rust_new(stops: &[u32], keep: u32) -> Option<Tube> {
        let last = stops.len().checked_sub(1).filter(|&n| n > 0)?;
        let shades = (0..256).map(|v| {
            let at = v * last;
            let (i, part) = ((at / 255).min(last - 1), at);
            let part = part - i * 255;
            let channel = |shift: u32| ((stops[i] >> shift & 255) as usize * (255 - part) + (stops[i + 1] >> shift & 255) as usize * part) / 255;
            ((channel(16) << 16) + (channel(8) << 8) + channel(0)) as u32
        });
        Some(Tube { shades: shades.collect(), keep })
    }

    #[cfg(any(test, not(feature = "blood")))]
    fn shade(&self, color: u32) -> u32 {
        if color >= NONE || color == self.keep {
            return color;
        }
        let (r, g, b) = (color >> 16 & 255, color >> 8 & 255, color & 255);
        // By the eye alone a strong violet or pink would be too dark.
        self.shades[((54 * r + 105 * g + 20 * b + 77 * r.max(g).max(b)) >> 8).min(255) as usize]
    }
}

/// A click alone is not a selection. Keep the frame under the mouse on
/// button-down so newly streamed lines cannot change the copied text.
struct Drag {
    cells: Vec<Cell>,
    origin: usize,
    tip: usize,
    held: bool,
    moved: bool,
    reader: bool,
    /// It only takes an older selection away.
    closes: bool,
}

impl Drag {
    fn range(&self) -> std::ops::Range<usize> {
        let mut from = self.origin.min(self.tip);
        let mut end = self.origin.max(self.tip) + 1;
        // A double-width character belongs to both its cells.
        if self.cells[from].ch == 0 { from = from.saturating_sub(1); }
        if self.cells.get(end).is_some_and(|cell| cell.ch == 0) { end += 1; }
        from..end
    }
}

pub struct Screen {
    pub w: usize,
    pub h: usize,
    pub cells: Vec<Cell>,
    pub cursor: (usize, usize),
    /// No cursor at all.
    pub bare: bool,
    /// The letters that an effect has replaced for a moment, `NONE` where there is none.
    plain: Vec<u32>,
    shown: Vec<Cell>,
    drag: Option<Drag>,
    shown_cursor: (usize, usize),
    out: Vec<u8>,
}

impl Screen {
    pub fn new(w: usize, h: usize) -> Screen {
        // The first frame differs from this everywhere.
        let unknown = Cell { ch: 1, ..BLANK };
        Screen { w, h, cells: vec![BLANK; w * h], cursor: (0, 0), bare: false, plain: Vec::new(), shown: vec![unknown; w * h], drag: None, shown_cursor: (usize::MAX, 0), out: Vec::new() }
    }

    /// Returns whether it was a click: down and up again in one place.
    pub fn mouse(&mut self, mouse: reader::Mouse, reader: bool) -> bool {
        use reader::Mouse;
        if self.w == 0 || self.h == 0 { return false; }
        let at = |x: usize, y: usize| y.min(self.h - 1) * self.w + x.min(self.w - 1);
        match mouse {
            Mouse::Press { x, y } => {
                let origin = at(x, y);
                let mut cells = self.shown.clone();
                // What gets copied is the text and not the effect over it.
                for (cell, &ch) in cells.iter_mut().zip(&self.plain).filter(|&(_, &ch)| ch != NONE) {
                    cell.ch = ch;
                }
                let closes = self.drag.as_ref().is_some_and(|drag| drag.moved);
                self.drag = Some(Drag { cells, origin, tip: origin, held: true, moved: false, reader, closes });
            }
            Mouse::Drag { x, y } | Mouse::Release { x, y } => {
                if let Some(drag) = self.drag.as_mut().filter(|d| d.held && d.reader == reader) {
                    drag.tip = at(x, y);
                    drag.moved |= drag.tip != drag.origin;
                    drag.held = !matches!(mouse, Mouse::Release { .. });
                    if !drag.held && !drag.moved { return self.drag.take().is_some_and(|drag| !drag.closes); }
                }
            }
            Mouse::Wheel(_) => self.drag = None,
        }
        false
    }

    /// Remembers the letters before an effect plays with them. `effect` draws it. Of several ones in a frame the first one
    /// has seen the text.
    pub fn over(&mut self, effect: impl FnOnce(&mut Screen)) {
        let mut plain = std::mem::take(&mut self.plain);
        plain.resize(self.cells.len(), NONE);
        for (ch, cell) in plain.iter_mut().zip(&self.cells) {
            if *ch == NONE { *ch = cell.ch; }
        }
        effect(self);
        for (ch, cell) in plain.iter_mut().zip(&self.cells) {
            if *ch == cell.ch { *ch = NONE; }
        }
        self.plain = plain;
    }

    pub fn deselect(&mut self) -> bool {
        self.drag.take().is_some_and(|drag| drag.moved)
    }

    pub fn selected_text(&self) -> Option<String> {
        let drag = self.drag.as_ref().filter(|d| d.moved)?;
        let range = drag.range();
        let mut text = String::new();
        for y in range.start / self.w..=(range.end - 1) / self.w {
            let start = range.start.max(y * self.w);
            if start != range.start { text.push('\n'); }
            let row = &drag.cells[start..range.end.min((y + 1) * self.w)];
            let end = row.iter().rposition(|cell| cell.ch > 32).map_or(0, |i| i + 1);
            text.extend(row[..end].iter().filter_map(|c| char::from_u32(c.ch)).filter(|ch| !ch.is_control()));
        }
        Some(text)
    }

    pub fn highlight(&mut self, reader: bool) {
        self.drag.take_if(|d| d.reader != reader);
        if let Some(drag) = self.drag.as_ref().filter(|d| d.moved) {
            self.cells.copy_from_slice(&drag.cells);
            for cell in &mut self.cells[drag.range()] {
                cell.fg = 0x101824;
                cell.bg = 0x9fe3ff;
            }
            self.bare = true;
        }
    }

    pub fn clear(&mut self) {
        self.cells.fill(BLANK);
        self.plain.clear();
    }

    pub fn put(&mut self, x: usize, y: usize, ch: char, style: Style) -> usize {
        let wide = width(ch);
        if wide == 0 || y >= self.h || x + wide > self.w {
            return 0;
        }
        let at = y * self.w + x;
        self.cells[at] = Cell { ch: ch as u32, fg: style.fg, bg: style.bg, attr: style.attr };
        if wide == 2 {
            self.cells[at + 1] = Cell { ch: 0, ..self.cells[at] };
        }
        wide
    }

    pub fn text(&mut self, mut x: usize, y: usize, text: &str, style: Style) -> usize {
        for ch in text.chars() {
            x += self.put(x, y, ch, style);
        }
        x
    }

    #[cfg(any(test, not(feature = "blood")))]
    fn through(&mut self, tube: &Tube) {
        for cell in &mut self.cells {
            (cell.fg, cell.bg) = (tube.shade(cell.fg), tube.shade(cell.bg));
        }
    }

    /// What the terminal has to be told. Empty if nothing has changed.
    pub fn frame(&mut self) -> &[u8] {
        #[cfg(feature = "blood")]
        { blood_screen::frame(self) }
        #[cfg(not(feature = "blood"))]
        { self.rust_frame() }
    }

    #[cfg(any(test, not(feature = "blood")))]
    fn rust_frame(&mut self) -> &[u8] {
        let out = &mut self.out;
        out.clear();
        let mut style = None;
        let mut pen = None;
        for y in 0..self.h {
            for x in 0..self.w {
                let at = y * self.w + x;
                let cell = self.cells[at];
                if cell == self.shown[at] {
                    continue;
                }
                self.shown[at] = cell;
                if cell.ch == 0 {
                    continue;
                }
                if out.is_empty() {
                    out.extend_from_slice(b"\x1b[?2026h\x1b[?25l");
                }
                if pen != Some((x, y)) {
                    let _ = write!(out, "\x1b[{};{}H", y + 1, x + 1);
                }
                let wanted = Style { fg: cell.fg, bg: cell.bg, attr: cell.attr };
                if style != Some(wanted) {
                    out.extend_from_slice(b"\x1b[0");
                    for (bit, code) in [(BOLD, b";1"), (ITALIC, b";3"), (UNDERLINE, b";4"), (STRIKE, b";9")] {
                        if wanted.attr & bit != 0 {
                            out.extend_from_slice(code);
                        }
                    }
                    for (kind, color) in [(38, wanted.fg), (48, wanted.bg)] {
                        if color < NONE {
                            let _ = write!(out, ";{kind};2;{};{};{}", color >> 16, color >> 8 & 255, color & 255);
                        }
                    }
                    out.push(b'm');
                    style = Some(wanted);
                }
                let ch = char::from_u32(cell.ch).filter(|c| !c.is_control()).unwrap_or(' ');
                out.extend_from_slice(ch.encode_utf8(&mut [0; 4]).as_bytes());
                // At the edge every terminal has its own idea of where the pen is.
                pen = Some((x + width(ch), y)).filter(|&(x, _)| x < self.w);
            }
        }
        let cursor = if self.bare { (usize::MAX, 1) } else { self.cursor };
        if !out.is_empty() || cursor != self.shown_cursor {
            self.shown_cursor = cursor;
            let closing = !out.is_empty();
            if self.bare {
                out.extend_from_slice(b"\x1b[?25l");
            } else {
                let _ = write!(out, "\x1b[{};{}H\x1b[?25h", cursor.1 + 1, cursor.0 + 1);
            }
            if closing {
                out.extend_from_slice(b"\x1b[?2026l");
            }
        }
        out
    }
}

/// For the documents.
impl reader::Paper for Screen {
    fn size(&self) -> (usize, usize) {
        (self.w, self.h)
    }
    fn put(&mut self, x: usize, y: usize, ch: char, ink: reader::Ink) {
        if x < self.w && y < self.h {
            self.cells[y * self.w + x] = Cell { ch: ch as u32, fg: ink.fg, bg: ink.bg, attr: ink.attr };
        }
    }
}

#[cfg(test)]
mod tests {
    use super::{Screen, Style, NONE};
    use reader::Mouse::*;

    #[test]
    fn drag_in_both_directions_keeps_the_screen_that_was_read() {
        let mut s = Screen::new(10, 3);
        let style = Style::new(5);
        s.text(0, 0, "1 Привет", style);
        s.text(0, 1, "  мир", style);
        s.text(0, 2, "ещё...", style);
        s.frame();
        s.mouse(Press { x: 2, y: 2 }, false);
        assert_eq!(s.selected_text(), None);
        s.mouse(Drag { x: 0, y: 1 }, false);
        s.mouse(Release { x: 2, y: 0 }, false);
        s.clear();
        s.text(0, 1, "next", style);
        s.highlight(false);
        assert_eq!(s.cells[2].bg, 0x9fe3ff);
        assert_eq!(s.cells[1].bg, NONE);
        assert_eq!(s.selected_text().as_deref(), Some("Привет\n  мир\nещё"));
        assert!(s.deselect());
        s.mouse(Press { x: 2, y: 0 }, false);
        s.mouse(Release { x: 2, y: 2 }, false);
        assert_eq!(s.selected_text().as_deref(), Some("Привет\n  мир\nещё"));
        s.highlight(true);
        assert_eq!(s.selected_text(), None);
    }

    #[test]
    fn an_effect_is_seen_but_not_copied_and_a_click_is_told_from_a_drag() {
        let mut s = Screen::new(6, 1);
        s.text(0, 0, "привет", Style::new(1));
        s.over(|s| s.cells[1].ch = 'Ξ' as u32);
        // Another one moves what it finds, also the sign of the first one.
        s.over(|s| s.cells.copy_within(0..5, 1));
        assert_eq!(s.cells[2].ch, 'Ξ' as u32);
        s.frame();
        assert!(!s.mouse(Press { x: 0, y: 0 }, false));
        assert!(!s.mouse(Release { x: 5, y: 0 }, false));
        assert_eq!(s.selected_text().as_deref(), Some("привет"));
        // This click takes the selection away and does nothing else.
        s.mouse(Press { x: 2, y: 0 }, false);
        assert!(!s.mouse(Release { x: 2, y: 0 }, false));
        s.mouse(Press { x: 2, y: 0 }, false);
        assert!(s.mouse(Release { x: 2, y: 0 }, false));
    }

    #[test]
    fn click_keeps_reader_actions_and_wide_glyphs_copy_once() {
        let mut s = Screen::new(8, 1);
        s.text(0, 0, "я空中x", Style::new(1));
        s.frame();
        s.mouse(Press { x: 1, y: 0 }, true);
        s.mouse(Release { x: 1, y: 0 }, true);
        assert_eq!(s.selected_text(), None);
        s.mouse(Press { x: 2, y: 0 }, true);
        s.mouse(Release { x: 3, y: 0 }, true);
        assert_eq!(s.selected_text().as_deref(), Some("空中"));
        s.mouse(Wheel(-1), true);
        assert_eq!(s.selected_text(), None);
    }
}
