//! Colors, sizes, signs, keys and the language. Everything has a name, so that a table of an extension can change it.

use crate::words::{PAGE_WORDS, Tr, fill};
use std::fmt::Display;
use std::hash::{DefaultHasher, Hash, Hasher};

/// The terminal's own color.
pub const NONE: u32 = 0xff00_0000;
pub const BOLD: u32 = 1;
pub const ITALIC: u32 = 2;
pub const UNDERLINE: u32 = 4;
pub const STRIKE: u32 = 8;

#[derive(Clone, Copy, PartialEq, Debug)]
pub struct Ink {
    pub fg: u32,
    pub bg: u32,
    pub attr: u32,
}

impl Ink {
    pub fn with(self, attr: u32) -> Ink {
        Ink { attr: self.attr | attr, ..self }
    }
    pub fn on(self, bg: u32) -> Ink {
        Ink { bg, ..self }
    }
}

macro_rules! names {
    ($kind:ident $list:ident $type:ty: $($id:ident $name:literal $value:expr,)*) => {
        #[derive(Clone, Copy, PartialEq, Debug)]
        #[allow(dead_code)]
        pub enum $kind { $($id),* }
        pub const $list: &[(&str, $type)] = &[$(($name, $value)),*];
    };
}

names! { Color COLORS u32:
    Text "text" 0xf2e8dc,
    Muted "muted" 0x9c90b8,
    Dim "dim" 0x6f6390,
    Rule "rule" 0x3a3060,
    Dawn1 "dawn1" 0x9a5cff,
    Dawn2 "dawn2" 0xff3d8b,
    Dawn3 "dawn3" 0xff6b57,
    Dawn4 "dawn4" 0xffa53d,
    Dawn5 "dawn5" 0xffd45e,
    Head2 "head2" 0xffa53d,
    Head3 "head3" 0xff6b57,
    Head4 "head4" 0x9a5cff,
    Bold "bold" 0xfff1d6,
    Code "code" 0x5ef2b8,
    Link "link" 0x6fd8ff,
    Mark "mark" 0xffa53d,
    Quote "quote" 0x9a5cff,
    Info "info" 0x6fd8ff,
    Tip "tip" 0x5ef2b8,
    Important "important" 0x9a5cff,
    Warning "warning" 0xffa53d,
    Danger "danger" 0xff3b4f,
    Word "word" 0xc79bff,
    Str "string" 0x5ef2b8,
    Number "number" 0xffd45e,
    Comment "comment" 0x6f6390,
    Border "border" 0x9a5cff,
    Edge "edge" 0x8d7fc0,
    Label "label" 0xffd45e,
    Cursor "cursor" 0xff3d8b,
    Fresh "fresh" 0x5ef2b8,
    Waiting "waiting" 0xffa53d,
    Running "running" 0xff3d8b,
    Done "done" 0x5ef2b8,
    Agent "agent" 0x6fd8ff,
    Key "key" 0xff6b57,
    Button "button" 0xffa53d,
    ButtonText "button_text" 0x1a1030,
    Noted "noted" 0x3d2a14,
    Found "found" 0x5c3a12,
    Chosen "chosen" 0x4a2a6e,
}

names! { Size SIZES usize:
    Column "column" 92,
    ContentsFrom "contents_from" 124,
    ContentsMin "contents_min" 24,
    ContentsMax "contents_max" 44,
    // The left column when there is a list of documents in it.
    List "list" 36,
    MarginMin "margin_min" 38,
    MarginMax "margin_max" 60,
    Fold "fold" 12,
    Card "card" 7,
}

names! { Sign SIGNS &str:
    Bullet "bullet" "•",
    Ticked "ticked" "☑",
    Unticked "unticked" "☐",
    Bar "bar" "▎",
    CodeBar "code_bar" "│",
    CodeTop "code_top" "╭",
    HeadLine "head_line" "━",
    Line "line" "─",
    CursorBar "cursor" "▌",
    FreshBar "fresh" "▎",
    NoteBar "note" "┃",
    Open "open" "▾",
    Closed "closed" "▸",
    Picture "picture" "▣",
    Asks "asks" "?",
    News "news" "●",
    Changed "changed" "±",
    Kept "kept" "✎",
    AgentName "agent" "Zarya",
}

names! { Do KEYS &str:
    Down "down" "j",
    Up "up" "k",
    Close "close" "q",
    Search "search" "/",
    Next "next" "n",
    Accept "accept" "a",
    Revise "revise" "d",
    Old "old" "o",
    Revert "revert" "r",
    Browser "browser" "b",
    Stop "stop" "s",
    File "file" "f",
    Select "select" "v",
    Follow "follow" "g",
    Edit "edit" "e",
    Unfold "fold" "u",
    Whole "whole" "w",
    Drop "drop" "x",
    Help "help" "?",
}

#[derive(Clone, Debug)]
pub struct Look {
    colors: Vec<u32>,
    sizes: Vec<usize>,
    signs: Vec<String>,
    keys: Vec<String>,
    tr: Tr,
    /// Another number for another language.
    pub(crate) tongue: u64,
    /// Another number for other looks, so that nothing old is shown.
    pub(crate) stamp: u64,
}

impl Default for Look {
    fn default() -> Look {
        Look {
            colors: COLORS.iter().map(|c| c.1).collect(),
            sizes: SIZES.iter().map(|c| c.1).collect(),
            signs: SIGNS.iter().map(|c| c.1.to_string()).collect(),
            keys: KEYS.iter().map(|c| c.1.to_string()).collect(),
            tr: |key| key,
            tongue: 0,
            stamp: 0,
        }
    }
}

fn hash(value: impl Hash) -> u64 {
    let mut h = DefaultHasher::new();
    value.hash(&mut h);
    h.finish()
}

/// The stamp is a sum over all fields, so the order of the changes does not matter.
fn set<T: Hash, D>(names: &[(&str, D)], all: &mut [T], stamp: &mut u64, name: &str, value: T) -> bool {
    let Some(at) = names.iter().position(|n| n.0 == name) else { return false };
    *stamp = stamp.wrapping_sub(hash((name, &all[at]))).wrapping_add(hash((name, &value)));
    all[at] = value;
    true
}

/// Each of the first four returns false for a name that does not exist.
impl Look {
    pub fn color(&mut self, name: &str, value: u32) -> bool {
        set(COLORS, &mut self.colors, &mut self.stamp, name, value)
    }
    pub fn size(&mut self, name: &str, value: usize) -> bool {
        set(SIZES, &mut self.sizes, &mut self.stamp, name, value)
    }
    pub fn sign(&mut self, name: &str, value: &str) -> bool {
        set(SIGNS, &mut self.signs, &mut self.stamp, name, value.to_string())
    }
    pub fn key(&mut self, name: &str, value: &str) -> bool {
        set(KEYS, &mut self.keys, &mut self.stamp, name, value.to_lowercase())
    }

    /// The language, English if this is never called. It has to be called again when the dictionary behind `tr` changes.
    pub fn language(&mut self, tr: Tr) {
        let now = hash(PAGE_WORDS.iter().map(|key| tr(key)).collect::<Vec<_>>());
        self.stamp = self.stamp.wrapping_sub(self.tongue).wrapping_add(now);
        (self.tr, self.tongue) = (tr, now);
    }
    pub(crate) fn tr(&self) -> Tr {
        self.tr
    }
    /// What the user reads, in the language of the user.
    pub(crate) fn t(&self, key: &'static str) -> &'static str {
        (self.tr)(key)
    }
    pub(crate) fn put(&self, key: &'static str, values: &[&dyn Display]) -> String {
        fill(self.t(key), values)
    }
    /// The name of the agent, unless somebody has given it another one.
    pub(crate) fn agent(&self) -> &str {
        let name = self.mark(Sign::AgentName);
        if name == SIGNS[Sign::AgentName as usize].1 { (self.tr)("Zarya") } else { name }
    }

    pub(crate) fn hue(&self, c: Color) -> u32 {
        self.colors[c as usize]
    }
    pub(crate) fn ink(&self, c: Color) -> Ink {
        Ink { fg: self.colors[c as usize], bg: NONE, attr: 0 }
    }
    pub(crate) fn number(&self, s: Size) -> usize {
        self.sizes[s as usize]
    }
    pub(crate) fn mark(&self, s: Sign) -> &str {
        &self.signs[s as usize]
    }
    pub(crate) fn letter(&self, d: Do) -> &str {
        &self.keys[d as usize]
    }

    /// The colors of the dawn from 0 to 1.
    pub(crate) fn dawn(&self, at: f32) -> u32 {
        let place = at.clamp(0.0, 1.0) * 4.0;
        let i = (place as usize).min(3);
        let (a, b, t) = (self.colors[Color::Dawn1 as usize + i], self.colors[Color::Dawn1 as usize + i + 1], place - i as f32);
        [16, 8, 0].iter().fold(0, |out, s| {
            let (x, y) = ((a >> s & 255) as f32, (b >> s & 255) as f32);
            out | ((x + (y - x) * t) as u32) << s
        })
    }

    /// For the page: the changed colors as CSS variables.
    pub(crate) fn css(&self) -> Vec<(String, String)> {
        COLORS.iter().zip(&self.colors).filter(|(c, now)| c.1 != **now && **now < NONE).map(|(c, now)| (format!("--z-{}", c.0.replace('_', "-")), format!("#{now:06x}"))).collect()
    }
}
