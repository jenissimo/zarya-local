//! The small editor for a note.
use crate::Code;
use crate::Key;
use crate::rows::width;

#[derive(Default)]
pub struct Field {
    text: Vec<char>,
    at: usize,
}

pub enum Typed {
    Nothing,
    Changed,
    Send,
}

impl Field {
    pub fn new(text: &str) -> Field {
        let text: Vec<char> = text.chars().collect();
        Field { at: text.len(), text }
    }

    pub fn text(&self) -> String {
        self.text.iter().collect::<String>().trim().to_string()
    }

    pub fn paste(&mut self, text: &str) {
        for c in text.replace("\r\n", "\n").chars().map(|c| if c == '\r' { '\n' } else { c }).filter(|c| *c == '\n' || *c == '\t' || !c.is_control()) {
            self.text.insert(self.at, if c == '\t' { ' ' } else { c });
            self.at += 1;
        }
    }

    fn word(&self, back: bool) -> usize {
        let mut at = self.at;
        let letter = |i: usize| self.text[i].is_alphanumeric() || self.text[i] == '_';
        if back {
            while at > 0 && !letter(at - 1) {
                at -= 1;
            }
            while at > 0 && letter(at - 1) {
                at -= 1;
            }
        } else {
            while at < self.text.len() && !letter(at) {
                at += 1;
            }
            while at < self.text.len() && letter(at) {
                at += 1;
            }
        }
        at
    }

    /// Up and down go by lines of the text as it is wrapped now.
    pub fn key(&mut self, key: Key, room: usize) -> Typed {
        let (len, before) = (self.text.len(), self.at);
        match key.code {
            Code::Enter if key.shift || key.ctrl || key.alt || key.more => self.paste("\n"),
            Code::Enter => return Typed::Send,
            Code::Char(c) if !key.ctrl && !key.alt || key.ctrl && key.alt => self.paste(&c.to_string()),
            Code::Back if key.ctrl || key.alt => {
                let to = self.word(true);
                self.text.drain(to..self.at);
                self.at = to;
            }
            Code::Char(_) if key.ctrl && key.letter() == 'w' => {
                let to = self.word(true);
                self.text.drain(to..self.at);
                self.at = to;
            }
            Code::Back if self.at > 0 => {
                self.at -= 1;
                self.text.remove(self.at);
            }
            Code::Delete if self.at < len => {
                let to = if key.ctrl { self.word(false) } else { self.at + 1 };
                self.text.drain(self.at..to);
            }
            Code::Left => self.at = if key.ctrl { self.word(true) } else { self.at.saturating_sub(1) },
            Code::Right => self.at = if key.ctrl { self.word(false) } else { (self.at + 1).min(len) },
            Code::Home if key.ctrl => self.at = 0,
            Code::End if key.ctrl => self.at = len,
            Code::Up | Code::Down | Code::Home | Code::End => {
                let (rows, (x, y)) = self.rows(room);
                let (x, y) = match key.code {
                    Code::Up => (x, y.wrapping_sub(1)),
                    Code::Down => (x, y + 1),
                    Code::Home => (0, y),
                    _ => (usize::MAX, y),
                };
                if let Some(row) = rows.get(y) {
                    let mut wide = 0;
                    let inside = self.text[row.clone()].iter().take_while(|c| { wide += width(**c); wide <= x }).count();
                    let last = y + 1 < rows.len() && row.start + inside == rows[y + 1].start;
                    self.at = row.start + inside - (last && inside > 0) as usize;
                }
            }
            _ => return Typed::Nothing,
        }
        if self.at != before || self.text.len() != len { Typed::Changed } else { Typed::Nothing }
    }

    /// Ranges of the letters in each row and where the cursor is.
    fn rows(&self, room: usize) -> (Vec<std::ops::Range<usize>>, (usize, usize)) {
        let room = room.max(4) - 1;
        let mut rows = vec![0..0];
        let (mut wide, mut pause) = (0, None);
        for (i, c) in self.text.iter().enumerate() {
            let row = rows.last_mut().unwrap();
            if *c == '\n' {
                row.end = i;
                rows.push(i + 1..i + 1);
                (wide, pause) = (0, None);
                continue;
            }
            let w = width(*c);
            if wide + w > room && *c != ' ' {
                let cut = pause.unwrap_or(i);
                row.end = cut;
                rows.push(cut..i);
                wide = self.text[cut..i].iter().map(|c| width(*c)).sum();
                pause = None;
            }
            wide += w;
            rows.last_mut().unwrap().end = i + 1;
            if *c == ' ' {
                pause = Some(i + 1);
            }
        }
        let y = rows.iter().rposition(|r| r.start <= self.at).unwrap_or(0);
        let x = self.text[rows[y].start..self.at.min(rows[y].end)].iter().map(|c| width(*c)).sum::<usize>().min(room);
        (rows, (x, y))
    }

    pub fn show(&self, room: usize) -> (Vec<String>, (usize, usize)) {
        let (rows, cursor) = self.rows(room);
        (rows.into_iter().map(|r| self.text[r].iter().collect()).collect(), cursor)
    }
}
