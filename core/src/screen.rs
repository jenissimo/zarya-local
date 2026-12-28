//! A grid of cells. Only what differs from the last frame goes to the terminal.
use std::io::Write;
use unicode_width::UnicodeWidthChar;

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
pub struct Tube {
    shades: Vec<u32>,
    /// This color stays what it is.
    keep: u32,
}
impl Tube {
    /// `stops` go from the darkest to the brightest.
    pub fn new(stops: &[u32], keep: u32) -> Option<Tube> {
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

    pub fn shade(&self, color: u32) -> u32 {
        if color >= NONE || color == self.keep {
            return color;
        }
        let (r, g, b) = (color >> 16 & 255, color >> 8 & 255, color & 255);
        // By the eye alone a strong violet or pink would be too dark.
        self.shades[((54 * r + 105 * g + 20 * b + 77 * r.max(g).max(b)) >> 8).min(255) as usize]
    }
}

pub struct Screen {
    pub w: usize,
    pub h: usize,
    pub cells: Vec<Cell>,
    pub cursor: (usize, usize),
    /// No cursor at all.
    pub bare: bool,
    shown: Vec<Cell>,
    shown_cursor: (usize, usize),
    out: Vec<u8>,
}

impl Screen {
    pub fn new(w: usize, h: usize) -> Screen {
        // The first frame differs from this everywhere.
        let unknown = Cell { ch: 1, ..BLANK };
        Screen { w, h, cells: vec![BLANK; w * h], cursor: (0, 0), bare: false, shown: vec![unknown; w * h], shown_cursor: (usize::MAX, 0), out: Vec::new() }
    }

    pub fn clear(&mut self) {
        self.cells.fill(BLANK);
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

    pub fn through(&mut self, tube: &Tube) {
        for cell in &mut self.cells {
            (cell.fg, cell.bg) = (tube.shade(cell.fg), tube.shade(cell.bg));
        }
    }

    /// What the terminal has to be told. Empty if nothing has changed.
    pub fn frame(&mut self) -> &[u8] {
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
