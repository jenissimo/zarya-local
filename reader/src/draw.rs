//! Diagrams with characters. The engine lives in its own thread, and only while there is something to draw.
use crate::look::{BOLD, Color, Ink, Look};
use crate::rows::{Cell, Row, width};
use crate::{Wake, doc, fixes, lzma, qjs};
use std::collections::{HashMap, VecDeque};
use std::hash::{DefaultHasher, Hash, Hasher};
use std::sync::{Arc, Condvar, Mutex};
use std::time::Duration;

include!(concat!(env!("OUT_DIR"), "/pele.rs"));

/// The pinned pele with our fixes. The page runs the same script.
pub fn script() -> String {
    let raw = lzma::unpack(include_bytes!("../vendor/pele/ascii.js.lzma"), SIZE);
    // build.rs has done exactly this once.
    fixes::script(&String::from_utf8_lossy(&raw), include_str!("../page/pele-fixes.js")).unwrap_or_default()
}

const TIME: Duration = Duration::from_secs(3);
const MEMORY: usize = 256 << 20;
/// Loading takes some 80 ms, so the engine waits a moment for more work.
const REST: Duration = Duration::from_secs(2);

pub struct Picture {
    lines: Vec<String>,
    /// One letter for the role of each character.
    roles: Vec<String>,
    pub width: usize,
}

impl Picture {
    pub fn height(&self) -> usize {
        self.lines.len()
    }

    /// A part of the rows, `room` columns from `shift` on.
    pub fn rows(&self, rows: std::ops::Range<usize>, shift: usize, room: usize, look: &Look) -> Vec<Row> {
        let ink = |role: u8| match role {
            b'b' => look.ink(Color::Border),
            b'e' => look.ink(Color::Edge),
            b'l' => look.ink(Color::Label),
            b'h' => look.ink(Color::Head2).with(BOLD),
            b'm' => look.ink(Color::Dim),
            b'a' => look.ink(Color::Mark),
            b'0'..=b'9' => Ink { fg: look.dawn((role - b'0') as f32 * 0.3 % 1.0), ..look.ink(Color::Text) },
            _ => look.ink(Color::Text),
        };
        let mut out = vec![];
        for (line, roles) in self.lines[rows.start..rows.end.min(self.lines.len())].iter().zip(&self.roles[rows.start..]) {
            let mut row = Row::new();
            for (ch, role) in line.chars().zip(roles.bytes().chain(std::iter::repeat(b't'))) {
                for half in 0..width(ch) {
                    row.push(Cell { ch: if half == 0 { ch } else { '\0' }, ink: ink(role), at: doc::NONE });
                }
            }
            let mut row = row.split_off(shift.min(row.len()));
            row.truncate(room);
            // Half of a wide character at an edge would push all others.
            if let Some(first) = row.first_mut().filter(|c| c.ch == '\0') {
                first.ch = ' ';
            }
            if let Some(last) = row.last_mut().filter(|c| width(c.ch) == 2) {
                last.ch = ' ';
            }
            out.push(row);
        }
        out
    }
}

#[derive(Default)]
struct Desk {
    wanted: VecDeque<(u64, String, usize)>,
    done: HashMap<u64, (usize, Result<Arc<Picture>, String>)>,
    working: bool,
    news: bool,
    closed: bool,
}

/// Asks for pictures and keeps them until the document closes.
pub struct Artist {
    desk: Arc<(Mutex<Desk>, Condvar)>,
    wake: Wake,
}

pub fn key(source: &str) -> u64 {
    let mut h = DefaultHasher::new();
    source.hash(&mut h);
    h.finish()
}

impl Artist {
    pub fn new(wake: Wake) -> Artist {
        Artist { desk: Arc::default(), wake }
    }

    /// The picture, why there is none, or None as long as it is being drawn. Another width draws it again, until then the old one stays.
    pub fn picture(&self, source: &str, room: usize) -> Option<Result<Arc<Picture>, String>> {
        let id = key(source);
        let mut desk = self.desk.0.lock().unwrap();
        let ready = desk.done.get(&id).cloned();
        if ready.as_ref().is_none_or(|r| r.0 != room) && !desk.wanted.iter().any(|w| w.0 == id) {
            desk.wanted.push_back((id, source.to_string(), room));
            self.desk.1.notify_one();
            if !desk.working {
                desk.working = true;
                let (own, wake) = (self.desk.clone(), self.wake.clone());
                let made = crate::thread("pele", 8 << 20, move || draw(&own, &wake));
                desk.working = made.is_ok();
            }
        }
        ready.map(|r| r.1)
    }

    /// Something was drawn since the last time.
    pub fn news(&self) -> bool {
        std::mem::take(&mut self.desk.0.lock().unwrap().news)
    }
}

impl Drop for Artist {
    fn drop(&mut self) {
        let mut desk = self.desk.0.lock().unwrap();
        desk.closed = true;
        desk.wanted.clear();
        self.desk.1.notify_one();
    }
}

fn load() -> Result<qjs::Engine, String> {
    let mut engine = qjs::Engine::new(MEMORY, 6 << 20).ok_or("no memory")?;
    engine.eval(script(), Duration::from_secs(10))?;
    Ok(engine)
}

/// For the tests: the raw answer of the engine for some widths.
pub fn drawings(source: &str, widths: &[usize]) -> Result<Vec<Result<String, String>>, String> {
    let mut engine = load()?;
    Ok(widths.iter().map(|w| engine.call(c"cells", &[source, &w.to_string()], TIME * 4)).collect())
}

fn draw(desk: &(Mutex<Desk>, Condvar), wake: &Wake) {
    let mut engine = None;
    loop {
        let mut now = desk.0.lock().unwrap();
        if now.wanted.is_empty() && !now.closed {
            now = desk.1.wait_timeout(now, REST).unwrap().0;
        }
        let Some((id, source, room)) = now.wanted.front().cloned() else {
            // Under the lock, so nobody can ask a thread that is about to end.
            now.working = false;
            return;
        };
        drop(now);
        let engine = engine.get_or_insert_with(load);
        let picture = match engine {
            Ok(engine) => engine.call(c"cells", &[&source, &room.to_string()], TIME).and_then(|text| {
                let (lines, roles) = text.split_once('\x01').ok_or("no picture")?;
                let lines: Vec<String> = lines.lines().map(String::from).collect();
                let width = lines.iter().map(|l| crate::rows::wide(l)).max().unwrap_or(0);
                if width == 0 {
                    return Err("an empty picture".into());
                }
                Ok(Arc::new(Picture { lines, roles: roles.lines().map(String::from).collect(), width }))
            }),
            Err(why) => Err(why.clone()),
        };
        let mut now = desk.0.lock().unwrap();
        now.wanted.pop_front();
        if now.closed {
            return;
        }
        now.done.insert(id, (room, picture));
        now.news = true;
        drop(now);
        wake();
    }
}
