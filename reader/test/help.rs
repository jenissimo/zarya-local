//! A reader with a sheet instead of a terminal and an agent that says what the test wants.
#![allow(dead_code)]
use reader::*;
use std::collections::HashMap;
use std::path::PathBuf;
use std::sync::{Arc, OnceLock};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::{Duration, Instant};

/// Keep the test suite usable on Rust 1.88 as well.
pub fn floor_boundary(text: &str, index: usize) -> usize {
    let mut i = index.min(text.len());
    while !text.is_char_boundary(i) {
        i -= 1;
    }
    i
}

pub struct Desk {
    pub reader: Reader,
    pub folder: PathBuf,
    pub size: (usize, usize),
    pub inks: Vec<Vec<Ink>>,
    pub text: Vec<String>,
    pub cursor: Option<(usize, usize)>,
    pub orders: Vec<Order>,
    wakes: Arc<AtomicUsize>,
}

struct Sheet(usize, usize, Vec<Vec<(char, Ink)>>);
impl Paper for Sheet {
    fn size(&self) -> (usize, usize) {
        (self.0, self.1)
    }
    fn put(&mut self, x: usize, y: usize, ch: char, ink: Ink) {
        assert!(x < self.0 && y < self.1, "outside of the sheet: {x} {y}");
        self.2[y][x] = (ch, ink);
    }
}

/// The tests read Russian, so every word has to go through the lookup.
pub fn ru(key: &'static str) -> &'static str {
    static WORDS: OnceLock<HashMap<String, String>> = OnceLock::new();
    let words = WORDS.get_or_init(|| serde_json::from_str(include_str!("ru.json")).unwrap());
    words.get(key).unwrap_or_else(|| panic!("no Russian words for {key:?}"))
}

/// A project with many documents that link to each other: their names and texts.
pub fn project(count: usize) -> Vec<(String, String)> {
    let words = ["Архитектура", "План", "Проверка", "Запуск", "Сборка", "Заметки", "Reader", "Budget", "Память", "Стенд", "Очередь", "Модель"];
    let name = |i: usize| format!("{}/part-{:02}/{:04}-{}.md", ["core", "docs", "notes", "plans"][i % 4], i / 40, i, ["overview", "report", "spec", "readme", "results"][i % 5]);
    (0..count).map(|i| {
        let (a, b, c) = (words[i % 12], words[i / 12 % 12], words[i / 144 % 12]);
        let mut text = format!("# {a} и {} {c} {i}\n\nСм. [соседа](../../{}) и [начало](../../{}).\n\n", b.to_lowercase(), name((i + 1) % count), name(0));
        for k in 0..12 {
            text += &format!("## Раздел {k}\n\nТекст раздела {k} документа {i}, в нём **слова** и `код`, чтобы было что читать и искать.\n\n- раз\n- два\n\n");
        }
        (name(i), text)
    }).collect()
}

static FOLDERS: AtomicUsize = AtomicUsize::new(0);

impl Desk {
    /// Files with their texts in a new folder; the first one opens.
    pub fn new(files: &[(&str, &str)], size: (usize, usize), shown: bool) -> Desk {
        let mut desk = Desk::empty(files, size);
        desk.reader.open(&[PathBuf::from(files[0].0)], shown).unwrap();
        desk.draw();
        desk
    }

    pub fn empty(files: &[(&str, &str)], size: (usize, usize)) -> Desk {
        let folder = std::env::temp_dir().join(format!("reader-test-{}-{}", std::process::id(), FOLDERS.fetch_add(1, Ordering::SeqCst)));
        for (name, text) in files {
            let path = folder.join(name);
            std::fs::create_dir_all(path.parent().unwrap()).unwrap();
            std::fs::write(path, text).unwrap();
        }
        let wakes = Arc::new(AtomicUsize::new(0));
        let count = wakes.clone();
        let mut look = Look::default();
        look.language(ru);
        let reader = Reader::new(folder.clone(), look, Arc::new(move || { count.fetch_add(1, Ordering::SeqCst); }));
        Desk { reader, folder, size, inks: vec![], text: vec![], cursor: None, orders: vec![], wakes }
    }

    pub fn draw(&mut self) {
        let blank = (' ', Ink { fg: NONE, bg: NONE, attr: 0 });
        let mut sheet = Sheet(self.size.0, self.size.1, vec![vec![blank; self.size.0]; self.size.1]);
        self.cursor = self.reader.draw(&mut sheet);
        self.text = sheet.2.iter().map(|r| r.iter().map(|c| c.0).collect::<String>().trim_end().to_string()).collect();
        self.inks = sheet.2.iter().map(|r| r.iter().map(|c| c.1).collect()).collect();
    }

    pub fn screen(&self) -> String {
        self.text.join("\n")
    }

    /// Letters, and names in angle brackets: `jj<enter>`, `<shift+right>`, `<ctrl+c>`.
    pub fn keys(&mut self, keys: &str) -> &mut Desk {
        let mut rest = keys;
        while let Some(c) = rest.chars().next() {
            let mut key = Key::new(Code::Char(c));
            if c == '<' {
                let end = rest.find('>').unwrap();
                let mut name = &rest[1..end];
                rest = &rest[end + 1..];
                while let Some((with, after)) = name.split_once('+') {
                    match with {
                        "shift" => key.shift = true,
                        "ctrl" => key.ctrl = true,
                        _ => panic!("{with}"),
                    }
                    name = after;
                }
                key.code = match name {
                    "enter" => Code::Enter,
                    "esc" => Code::Esc,
                    "back" => Code::Back,
                    "del" => Code::Delete,
                    "tab" => Code::Tab,
                    "left" => Code::Left,
                    "right" => Code::Right,
                    "up" => Code::Up,
                    "down" => Code::Down,
                    "home" => Code::Home,
                    "end" => Code::End,
                    "pgup" => Code::PageUp,
                    "pgdn" => Code::PageDown,
                    one => Code::Char(one.chars().next().unwrap()),
                };
            } else {
                rest = &rest[c.len_utf8()..];
                key.shift = c.is_uppercase();
            }
            let orders = self.reader.key(key);
            self.orders.extend(orders);
            self.draw();
        }
        self
    }

    pub fn mouse(&mut self, mouse: Mouse) -> &mut Desk {
        let orders = self.reader.mouse(mouse);
        self.orders.extend(orders);
        self.draw();
        self
    }

    pub fn write(&self, name: &str, text: &str) {
        std::fs::write(self.folder.join(name), text).unwrap();
    }

    /// Writes the file and lets the reader see it, as core does after a tool.
    pub fn edit(&mut self, name: &str, text: &str) {
        self.write(name, text);
        self.reader.reload();
        self.draw();
    }

    /// Where these words are on the screen.
    pub fn find(&self, words: &str) -> Option<(usize, usize)> {
        self.text.iter().enumerate().find_map(|(y, row)| row.find(words).map(|at| (row[..at].chars().count(), y)))
    }
    pub fn see(&self, words: &str) -> (usize, usize) {
        self.find(words).unwrap_or_else(|| panic!("«{words}» is not on the screen:\n{}", self.screen()))
    }
    pub fn miss(&self, words: &str) {
        assert!(self.find(words).is_none(), "«{words}» is on the screen:\n{}", self.screen());
    }
    pub fn ink(&self, words: &str) -> Ink {
        let (x, y) = self.see(words);
        self.inks[y][x]
    }

    /// Until the threads of the reader have done something that shows.
    pub fn until(&mut self, words: &str) {
        let start = Instant::now();
        loop {
            let orders = self.reader.poll();
            self.orders.extend(orders);
            self.draw();
            if self.find(words).is_some() {
                return;
            }
            assert!(start.elapsed() < Duration::from_secs(10), "«{words}» did not come:\n{}", self.screen());
            std::thread::sleep(Duration::from_millis(10));
        }
    }

    /// The agent works on the next note and says this.
    pub fn answer(&mut self, text: &str) -> String {
        let message = self.reader.next().expect("no note for the agent");
        self.reader.step(Step::Turn);
        self.reader.step(Step::Text(text));
        self.reader.step(Step::End { ok: true });
        self.draw();
        message
    }
}

impl Drop for Desk {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.folder);
    }
}
