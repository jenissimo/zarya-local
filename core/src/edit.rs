//! The field the user types into.
#[cfg(feature = "blood")]
#[path = "blood_editor.rs"]
mod blood_editor;
#[cfg(feature = "blood")]
pub use blood_editor::Edit;
#[cfg(not(feature = "blood"))]
pub use RustEdit as Edit;

// Keep the original editor as the reference only in tests and Rust builds.
#[cfg(any(not(feature = "blood"), test))]
use crate::screen::width;
#[cfg(any(not(feature = "blood"), test))]
use crate::term::{Code, Key};

#[cfg(any(not(feature = "blood"), test))]
#[derive(Default)]
pub struct RustEdit {
    text: Vec<char>,
    at: usize,
    past: Vec<String>,
    /// Place in `past` while the user looks through it, and what was in the field before.
    look: Option<(usize, Vec<char>)>,
}

#[cfg(any(not(feature = "blood"), test))]
impl RustEdit {
    pub fn is_empty(&self) -> bool {
        self.text.is_empty()
    }
    pub fn len(&self) -> usize {
        self.text.len()
    }

    /// The name of the command in the field.
    pub fn command(&self) -> Option<String> {
        // submit() trims the field before dispatch. Match the same command
        // here so leading whitespace cannot skip the running-task guard.
        let mut chars = self.text.iter().skip_while(|ch| ch.is_whitespace());
        (chars.next() == Some(&'/')).then(|| chars.take_while(|ch| !ch.is_whitespace()).collect())
    }

    /// Gives back what was sent too late, before whatever is in the field by now.
    pub fn put_first(&mut self, text: &str) {
        let gap = if self.text.is_empty() { "" } else { "\n\n" };
        self.text.splice(0..0, text.chars().chain(gap.chars()));
        self.at = self.text.len();
    }

    pub fn take(&mut self) -> String {
        let text: String = self.text.drain(..).collect();
        self.at = 0;
        self.look = None;
        if !text.trim().is_empty() && self.past.last() != Some(&text) {
            self.past.push(text.clone());
        }
        text
    }

    pub fn insert(&mut self, ch: char) {
        self.text.insert(self.at, ch);
        self.at += 1;
    }

    /// The word before the cursor and where it begins.
    pub fn word_here(&self) -> (usize, String) {
        let from = self.text[..self.at].iter().rposition(|ch| ch.is_whitespace()).map_or(0, |at| at + 1);
        (from, self.text[from..self.at].iter().collect())
    }
    pub fn at_end(&self) -> bool {
        self.at == self.text.len()
    }
    /// What the user has sent before is in the field.
    pub fn looks_back(&self) -> bool {
        self.look.is_some()
    }
    pub fn put(&mut self, text: &str) {
        self.replace(self.at, text);
    }
    /// Puts something else in the place of everything from there to the cursor.
    pub fn replace(&mut self, from: usize, text: &str) {
        self.text.splice(from..self.at, text.chars());
        self.at = from + text.chars().count();
    }

    /// Rows of the field as ranges of characters.
    pub fn rows(&self, room: usize) -> Vec<(usize, usize)> {
        let (mut rows, mut start, mut used) = (Vec::new(), 0, 0);
        for (i, &ch) in self.text.iter().enumerate() {
            if ch == '\n' {
                rows.push((start, i));
                (start, used) = (i + 1, 0);
                continue;
            }
            if used + width(ch) > room {
                rows.push((start, i));
                (start, used) = (i, 0);
            }
            used += width(ch);
        }
        rows.push((start, self.text.len()));
        rows
    }

    pub fn slice(&self, (from, to): (usize, usize)) -> &[char] {
        &self.text[from..to]
    }

    /// Row and column of the cursor.
    pub fn cursor(&self, rows: &[(usize, usize)]) -> (usize, usize) {
        let row = rows.iter().rposition(|&(from, _)| from <= self.at).unwrap_or(0);
        (row, self.text[rows[row].0..self.at].iter().map(|&c| width(c)).sum())
    }

    fn word(&self, forward: bool) -> usize {
        let mut at = self.at;
        let is = |i: usize| self.text[i].is_alphanumeric();
        if forward {
            while at < self.text.len() && !is(at) {
                at += 1;
            }
            while at < self.text.len() && is(at) {
                at += 1;
            }
        } else {
            while at > 0 && !is(at - 1) {
                at -= 1;
            }
            while at > 0 && is(at - 1) {
                at -= 1;
            }
        }
        at
    }

    /// Up or down: by rows first, then through what was sent before.
    fn step(&mut self, up: bool, room: usize) {
        let rows = self.rows(room);
        let (row, column) = self.cursor(&rows);
        if let Some(&(from, to)) = if up { row.checked_sub(1).and_then(|r| rows.get(r)) } else { rows.get(row + 1) } {
            let mut used = 0;
            self.at = (from..to).find(|&i| { used += width(self.text[i]); used > column }).unwrap_or(to);
            return;
        }
        let place = self.look.as_ref().map_or(self.past.len(), |(place, _)| *place);
        let next = if up { place.checked_sub(1) } else { Some(place + 1) };
        match next {
            Some(i) if i < self.past.len() => {
                let draft = self.look.take().map_or_else(|| self.text.clone(), |(_, draft)| draft);
                self.look = Some((i, draft));
                self.text = self.past[i].chars().collect();
            }
            Some(_) => match self.look.take() {
                Some((_, draft)) => self.text = draft,
                None => return,
            },
            None => return,
        }
        self.at = self.text.len();
    }

    pub fn key(&mut self, key: Key, room: usize) {
        match key.code {
            Code::Char(ch) if !key.ctrl && !key.alt => self.insert(ch),
            Code::Enter => self.insert('\n'),
            Code::Left => self.at = if key.ctrl { self.word(false) } else { self.at.saturating_sub(1) },
            Code::Right => self.at = if key.ctrl { self.word(true) } else { (self.at + 1).min(self.text.len()) },
            Code::Home => while self.at > 0 && self.text[self.at - 1] != '\n' { self.at -= 1 },
            Code::End => while self.at < self.text.len() && self.text[self.at] != '\n' { self.at += 1 },
            Code::Up => self.step(true, room),
            Code::Down => self.step(false, room),
            Code::Back | Code::Delete => {
                let other = match (key.code, key.ctrl) {
                    (Code::Back, true) => self.word(false),
                    (Code::Back, false) => self.at.saturating_sub(1),
                    (_, true) => self.word(true),
                    _ => (self.at + 1).min(self.text.len()),
                };
                let (from, to) = (self.at.min(other), self.at.max(other));
                self.text.drain(from..to);
                self.at = from;
            }
            _ => {}
        }
    }
}

#[cfg(test)]
#[test]
fn commands_and_requeued_messages() {
    let mut field = Edit::default();
    field.put("\u{a0}\t/пример\t界");
    assert_eq!(field.command().as_deref(), Some("пример"));
    assert_eq!(field.word_here(), (10, "界".into()));
    field.replace(10, "問");
    field.put_first("сначала");
    assert!(field.at_end());
    assert_eq!(field.command(), None);
    assert_eq!(field.take(), "сначала\n\n\u{a0}\t/пример\t問");
    assert!(field.is_empty() && !field.looks_back());
}
