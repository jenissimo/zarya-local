// SPDX-License-Identifier: Apache-2.0
//! Blood decides the edit. Rust owns the buffers and supplies the same
//! Unicode properties as the terminal, once per inserted scalar.
use crate::blood::check_trap;
use crate::screen::width;
use crate::term::{Code, Key};

#[repr(C)]
#[derive(Default)]
struct Step {
    at: u64,
    history: u64,
    place: u64,
    from: u64,
    to: u64,
    added: u64,
    ctrl: bool,
    alt: bool,
    same: bool,
    gap: bool,
}

#[repr(C)]
#[derive(Default)]
struct Cursor {
    row: u64,
    column: u64,
}

const _: () = assert!(size_of::<Step>() == 56 && align_of::<Step>() == 8);
const _: () = assert!(size_of::<Cursor>() == 16 && align_of::<Cursor>() == 8);

#[repr(u8)]
enum Input {
    Type, Enter, Left, Right, Home, End, Up, Down, Back, Delete,
    Replace, Prepend, Take, Word, Command,
}

// EditorEffect in the generated header. Read its tag only after check_trap.
const STAY: u8 = 0;
const SPLICE: u8 = 1;
const RECALL: u8 = 2;
const RESTORE: u8 = 3;
const REMEMBER: u8 = 4;
const CLEAR: u8 = 5;
const SELECT: u8 = 6;

unsafe extern "C" {
    fn zarya_editor(step: &mut Step, input: Input, cells: *const u8, len: usize,
                    rows: *const u64, n: usize) -> u8;
    fn zarya_editor_rows(cells: *const u8, len: usize, room: u64, rows: *mut u64, n: usize) -> u64;
    fn zarya_editor_cursor(cells: *const u8, len: usize, rows: *const u64, n: usize,
                           at: u64, pos: &mut Cursor);
}

fn cell(ch: char) -> u8 {
    width(ch) as u8 | (ch.is_whitespace() as u8) << 4 | (ch.is_alphanumeric() as u8) << 5
        | ((ch == '\n') as u8) << 6 | ((ch == '/') as u8) << 7
}

#[derive(Default)]
struct Field {
    text: Vec<char>,
    cells: Vec<u8>,
}

#[derive(Default)]
pub struct Edit {
    field: Field,
    at: usize,
    past: Vec<String>,
    look: Option<(usize, Field)>,
}

impl Edit {
    pub fn is_empty(&self) -> bool {
        self.field.text.is_empty()
    }
    pub fn len(&self) -> usize {
        self.field.text.len()
    }
    pub fn at_end(&self) -> bool {
        self.at == self.len()
    }
    pub fn looks_back(&self) -> bool {
        self.look.is_some()
    }

    fn plan(&self, input: Input, mut step: Step, rows: &[[u64; 2]]) -> (u8, Step) {
        step.at = self.at as u64;
        step.history = self.past.len() as u64;
        step.place = self.look.as_ref().map_or(step.history, |(i, _)| *i as u64);
        let cells = &self.field.cells;
        let rows = rows.as_flattened();
        // SAFETY: the inputs are read-only slices and step is exclusively
        // borrowed for this call. No pointers are retained.
        let effect = unsafe {
            zarya_editor(&mut step, input, cells.as_ptr(), cells.len(), rows.as_ptr(), rows.len())
        };
        check_trap();
        (effect, step)
    }

    pub fn command(&self) -> Option<String> {
        match self.plan(Input::Command, Step::default(), &[]) {
            (SELECT, s) => Some(self.slice([s.from, s.to]).iter().collect()),
            (STAY, _) => None,
            _ => unreachable!("Blood command"),
        }
    }

    pub fn word_here(&self) -> (usize, String) {
        let (effect, s) = self.plan(Input::Word, Step::default(), &[]);
        assert_eq!(effect, SELECT);
        (s.from as usize, self.slice([s.from, s.to]).iter().collect())
    }

    pub fn take(&mut self) -> String {
        let text: String = self.field.text.iter().collect();
        let step = Step { same: self.past.last() == Some(&text), ..Step::default() };
        let (effect, s) = self.plan(Input::Take, step, &[]);
        match effect {
            REMEMBER => self.past.push(text.clone()),
            CLEAR => {}
            _ => unreachable!("Blood take"),
        }
        self.at = s.at as usize;
        self.field.text.clear();
        self.field.cells.clear();
        self.look = None;
        text
    }

    fn update(&mut self, input: Input, step: Step, rows: &[[u64; 2]], chars: impl Iterator<Item = char> + Clone) {
        let (effect, s) = self.plan(input, step, rows);
        self.at = s.at as usize;
        match effect {
            STAY => {}
            SPLICE => {
                let range = s.from as usize..s.to as usize;
                let chars = chars.chain(if s.gap { "\n\n" } else { "" }.chars());
                self.field.cells.splice(range.clone(), chars.clone().map(cell));
                self.field.text.splice(range, chars);
            }
            RECALL => {
                let i = s.place as usize;
                let draft = self.look.take().map_or_else(|| std::mem::take(&mut self.field), |(_, draft)| draft);
                self.look = Some((i, draft));
                let text = &self.past[i];
                self.field = Field { text: text.chars().collect(), cells: text.chars().map(cell).collect() };
                self.at = self.len();
            }
            RESTORE => {
                self.field = self.look.take().expect("Blood draft").1;
                self.at = self.len();
            }
            _ => unreachable!("Blood editor effect"),
        }
        debug_assert!(self.at <= self.len() && self.field.cells.len() == self.len());
    }

    pub fn put_first(&mut self, text: &str) {
        let step = Step { added: text.chars().count() as u64, ..Step::default() };
        self.update(Input::Prepend, step, &[], text.chars());
    }
    pub fn put(&mut self, text: &str) {
        self.replace(self.at, text);
    }
    pub fn replace(&mut self, from: usize, text: &str) {
        let step = Step { from: from as u64, added: text.chars().count() as u64, ..Step::default() };
        self.update(Input::Replace, step, &[], text.chars());
    }

    pub fn rows(&self, room: usize) -> Vec<[u64; 2]> {
        let cells = &self.field.cells;
        let mut rows = vec![[0; 2]; cells.len() / room.max(1) + 1];
        loop {
            let out = rows.as_flattened_mut();
            // SAFETY: disjoint borrowed storage. n counts u64 elements, not pairs.
            let count = unsafe {
                zarya_editor_rows(cells.as_ptr(), cells.len(), room as u64, out.as_mut_ptr(), out.len())
            };
            check_trap();
            assert!(count > 0 && count <= cells.len() as u64 + 1);
            if count as usize <= rows.len() {
                rows.truncate(count as usize);
                return rows;
            }
            rows.resize(count as usize, [0; 2]);
        }
    }

    pub fn slice(&self, [from, to]: [u64; 2]) -> &[char] {
        &self.field.text[from as usize..to as usize]
    }

    pub fn cursor(&self, rows: &[[u64; 2]]) -> (usize, usize) {
        let mut pos = Cursor::default();
        let cells = &self.field.cells;
        let rows = rows.as_flattened();
        // SAFETY: read-only slices and exclusive output matching EditorCursor.
        unsafe {
            zarya_editor_cursor(cells.as_ptr(), cells.len(), rows.as_ptr(), rows.len(), self.at as u64, &mut pos)
        };
        check_trap();
        (pos.row as usize, pos.column as usize)
    }

    pub fn key(&mut self, key: Key, room: usize) {
        let (input, ch) = match key.code {
            Code::Char(ch) => (Input::Type, Some(ch)),
            Code::Enter => (Input::Enter, Some('\n')),
            Code::Left => (Input::Left, None),
            Code::Right => (Input::Right, None),
            Code::Home => (Input::Home, None),
            Code::End => (Input::End, None),
            Code::Up => (Input::Up, None),
            Code::Down => (Input::Down, None),
            Code::Back => (Input::Back, None),
            Code::Delete => (Input::Delete, None),
            _ => return,
        };
        let rows = if matches!(input, Input::Up | Input::Down) { self.rows(room) } else { Vec::new() };
        let step = Step { ctrl: key.ctrl, alt: key.alt, ..Step::default() };
        self.update(input, step, &rows, ch.into_iter());
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use super::super::RustEdit;
    use std::time::Instant;

    fn same(a: &RustEdit, b: &Edit) {
        assert_eq!((a.at, &a.text, &a.past), (b.at, &b.field.text, &b.past));
        assert_eq!(a.look.as_ref().map(|(i, text)| (i, text)),
                   b.look.as_ref().map(|(i, field)| (i, &field.text)));
        assert_eq!(a.is_empty(), b.is_empty());
        assert_eq!(a.len(), b.len());
        assert_eq!(a.looks_back(), b.looks_back());
        assert_eq!(a.at_end(), b.at_end());
        assert_eq!(a.command(), b.command());
        assert_eq!(a.word_here(), b.word_here());
        for room in [0, 1, 2, 3, 8, 80, usize::MAX] {
            let (left, right) = (a.rows(room), b.rows(room));
            assert_eq!(left.len(), right.len(), "room {room} {:?}", a.text);
            for (&range, &pair) in left.iter().zip(&right) {
                assert_eq!([range.0 as u64, range.1 as u64], pair);
                assert_eq!(a.slice(range), b.slice(pair));
            }
            assert_eq!(a.cursor(&left), b.cursor(&right), "room {room} {:?}", a.text);
        }
    }

    fn press(a: &mut RustEdit, b: &mut Edit, code: Code, flags: usize, room: usize) {
        let key = Key {
            code, ctrl: flags & 1 != 0, alt: flags & 2 != 0, shift: flags & 4 != 0,
            more: flags & 8 != 0, vk: 0, came: Instant::now(),
        };
        a.key(key, room);
        b.key(key, room);
        same(a, b);
    }

    #[test]
    fn recall_edit_and_restore_the_original_draft() {
        use Code::*;
        let (mut a, mut b) = (RustEdit::default(), Edit::default());
        for text in ["", "\t\u{a0}\n", "история", "история", "甲\n乙", "甲\n乙"] {
            a.put(text);
            b.put(text);
            assert_eq!(a.take(), b.take());
            same(&a, &b);
        }
        assert_eq!(b.past, ["история", "甲\n乙"]);
        a.put("e\u{301}🔎");
        b.put("e\u{301}🔎");
        for code in [Left, Up, Up, Up, Up, Char('!'), Down, Down, Down] {
            press(&mut a, &mut b, code, 0, 80);
        }
        assert!(!b.looks_back() && b.at_end());
        assert_eq!(b.take(), "e\u{301}🔎");
    }

    #[test]
    fn mixed_unicode_edit_trace_matches_rust_after_every_action() {
        use Code::*;
        let (mut a, mut b) = (RustEdit::default(), Edit::default());
        let texts = ["", "/", "\u{a0} /cmd\t界", "\r\n", "\n\n", "👩\u{200d}🚀", "e\u{301}",
                     "שלום", "१२", "й_ц123", "\t", "\u{0}", "测试", "𐐀", " / "];
        let keys = [Left, Right, Up, Down, Back, Delete, Home, End, Enter, Esc, F8, PageUp,
                    PageDown, Tab, Char('Я'), Char('/'), Char(' '), Char('界'), Char('\n')];
        let mut state = 0xa0174b8du32;
        let mut next = || {
            state = state.wrapping_mul(1664525).wrapping_add(1013904223);
            (state >> 8) as usize
        };
        for _ in 0..4096 {
            let text = texts[next() % texts.len()];
            match next() % 24 {
                0 => assert_eq!(a.take(), b.take()),
                1 => { a.put_first(text); b.put_first(text); }
                2..=5 => { a.put(text); b.put(text); }
                6 => {
                    let from = next() % (a.at + 1);
                    a.replace(from, text);
                    b.replace(from, text);
                }
                _ => {
                    press(&mut a, &mut b, keys[next() % keys.len()], next() % 16, next() % 9);
                    continue;
                }
            }
            same(&a, &b);
        }
    }
}
