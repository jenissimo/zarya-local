//! The documents that the reader knows besides the open ones. A thread reads their titles and links and ends when it is through,
//! another one looks for words while somebody searches. Of the texts nothing stays.
use crate::doc::{find, parse, skim};
use crate::page::Page;
use crate::{Wake, decode, draw, latin, page, talk};
use std::collections::HashMap;
use std::path::{Component, Path, PathBuf};
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant, SystemTime};

type Stamp = Option<(SystemTime, u64)>;

/// How often a thread tells what it has.
const BEAT: Duration = Duration::from_millis(40);
/// A search ends after so many documents, and shows so many places of each.
const PLACES: usize = 100;
const HITS: usize = 3;

/// So many documents fit into the list with all their folders open.
const FEW: usize = 12;

/// Bits for the place of a document in the order of a filter.
const PLACE: u32 = 17;

pub struct Doc {
    pub path: PathBuf,
    /// As the agent knows it, from the folder where it works.
    pub name: String,
    pub key: u64,
    /// Empty if there is none or nobody has read the file yet.
    title: String,
    /// Another document has the same title.
    twin: bool,
    /// The title, a line break and the name in small letters.
    low: String,
    /// Which letters are in it, see `letters`.
    has: u64,
    /// The documents that it links to.
    links: Vec<u64>,
    stamp: Stamp,
    /// The owner of the reader has named it. Any other one is only there while it is open.
    own: bool,
}

/// The same number for the same file, however its path is written.
pub fn key(path: &Path) -> u64 {
    let text = path.to_string_lossy().replace('\\', "/");
    let mut parts: Vec<&str> = vec![];
    for part in text.trim_start_matches("//?/").split('/') {
        match part {
            "" | "." => {}
            ".." => drop(parts.pop()),
            _ => parts.push(part),
        }
    }
    let whole = parts.join("/");
    draw::key(&if cfg!(windows) { whole.to_lowercase() } else { whole })
}

/// The path without `.` and `..`.
pub fn clean(path: &Path) -> PathBuf {
    let mut out = PathBuf::new();
    for part in path.components() {
        match part {
            Component::CurDir => {}
            Component::ParentDir => drop(out.pop()),
            part => out.push(part),
        }
    }
    out
}

impl Doc {
    fn new(root: &Path, path: PathBuf) -> Doc {
        let name = talk::name(root, &path);
        let low = format!("\n{}", name.to_lowercase());
        Doc { key: key(&path), has: letters(&low), low, path, name, title: String::new(), twin: false, links: vec![], stamp: None, own: true }
    }

    pub fn file(&self) -> &str {
        self.name.rsplit('/').next().unwrap_or("")
    }

    pub fn label(&self) -> &str {
        if self.title.is_empty() { self.file() } else { &self.title }
    }

    /// Where no path stands beside it.
    pub fn short(&self) -> &str {
        if self.twin { self.file() } else { self.label() }
    }

    fn order(&self) -> &str {
        self.low.split('\n').next_back().unwrap_or("")
    }

    fn learn(&mut self, news: News) {
        self.low = format!("{}\n{}", news.title.to_lowercase(), self.order());
        self.has = letters(&self.low);
        (self.title, self.links, self.stamp) = (news.title, news.links, news.stamp);
    }
}

struct News {
    key: u64,
    title: String,
    links: Vec<u64>,
    stamp: Stamp,
}

impl News {
    fn new(key_: u64, path: &Path, source: &str, stamp: Stamp) -> News {
        let (title, urls) = skim(source);
        let folder = path.parent().unwrap_or(path);
        let mut links: Vec<u64> = urls.iter().filter_map(|url| {
            let file = decode(url.split(['#', '?']).next()?);
            page::readable(Path::new(&file)).then(|| key(&folder.join(file)))
        }).collect();
        links.dedup();
        News { key: key_, title, links, stamp }
    }
}

/// The text of a file that is not the `known` one. Nobody has asked for it by its name, so never through a link: that
/// could lead to another machine.
fn quiet(path: &Path, known: Stamp) -> Option<(String, Stamp)> {
    let data = std::fs::symlink_metadata(path).ok().filter(|d| d.is_file() && d.len() <= page::BIG)?;
    let now = Some((data.modified().unwrap_or(SystemTime::UNIX_EPOCH), data.len()));
    (now != known).then(|| std::fs::read(path).ok().map(|raw| (page::plain(&raw), now))).flatten()
}

fn read(files: Vec<(u64, PathBuf, Stamp)>, out: Arc<Mutex<Vec<News>>>, wake: Wake) {
    let (mut some, mut told) = (vec![], Instant::now());
    let tell = |some: &mut Vec<News>| {
        if !some.is_empty() {
            out.lock().unwrap().append(some);
            wake();
        }
    };
    for (key, path, known) in files {
        // Nobody waits for it any more.
        if Arc::strong_count(&out) == 1 {
            return;
        }
        if let Some((text, stamp)) = quiet(&path, known) {
            some.push(News::new(key, &path, &text, stamp));
        }
        if told.elapsed() > BEAT {
            tell(&mut some);
            told = Instant::now();
        }
    }
    tell(&mut some);
}

/// A line of the list. Numbers are places in `Wiki::docs`.
#[derive(Clone, PartialEq, Debug)]
pub enum Line {
    Gap,
    Doc { doc: usize, depth: usize },
    /// All documents whose names begin with `path`. The label begins at `from`.
    Folder { path: String, from: usize, depth: usize, open: bool, docs: usize },
    /// A document of a search, and one of its places. Numbers are places in `Found::places` and in `Place::hits`.
    Place(usize),
    Hit(usize, usize),
}

#[derive(Default)]
pub struct Wiki {
    /// By their names, so a folder is one piece of the list.
    pub docs: Vec<Doc>,
    scan: Option<Arc<Mutex<Vec<News>>>>,
    /// Folders that the user has opened or closed.
    folds: Vec<(String, bool)>,
    /// Another number when the list looks different.
    pub rev: u32,
}

impl Wiki {
    pub fn set(&mut self, root: &Path, files: Vec<PathBuf>) {
        let mut old: Vec<Option<Doc>> = std::mem::take(&mut self.docs).into_iter().map(Some).collect();
        let mut known: HashMap<u64, usize> = old.iter().flatten().enumerate().map(|(i, d)| (d.key, i)).collect();
        for path in files {
            let new = Doc::new(root, root.join(path));
            match known.insert(new.key, usize::MAX) {
                Some(usize::MAX) => {}
                Some(i) => self.docs.extend(old[i].take().map(|d| Doc { own: true, ..d })),
                None => self.docs.push(new),
            }
        }
        self.docs.sort_unstable_by(|a, b| a.order().cmp(b.order()));
        self.rev += 1;
    }

    pub fn at(&self, key: u64) -> Option<usize> {
        self.docs.iter().position(|d| d.key == key)
    }

    /// The text of an open document.
    pub fn learn(&mut self, root: &Path, page: &Page) {
        let (key, path) = (page.key, &page.path);
        let at = self.at(key).unwrap_or_else(|| {
            let new = Doc { own: false, ..Doc::new(root, path.clone()) };
            let at = self.docs.partition_point(|d| d.order() < new.order());
            self.docs.insert(at, new);
            at
        });
        let doc = &mut self.docs[at];
        doc.learn(News::new(key, path, &page.source, doc.stamp));
        self.twins();
    }

    fn twins(&mut self) {
        let mut seen: HashMap<u64, usize> = HashMap::new();
        for i in 0..self.docs.len() {
            let title = &self.docs[i].title;
            let other = if title.is_empty() { None } else { seen.insert(draw::key(title), i) };
            self.docs[i].twin = other.is_some();
            if let Some(other) = other {
                self.docs[other].twin = true;
            }
        }
        self.rev += 1;
    }

    /// Reads in a thread what is new. The texts of the open documents are known already.
    pub fn scan(&mut self, wake: Wake) {
        let files = self.docs.iter().map(|d| (d.key, d.path.clone(), d.stamp)).collect();
        let out = Arc::default();
        self.scan = Some(Arc::clone(&out));
        let _ = crate::thread("titles", 1 << 20, move || read(files, out, wake));
    }

    pub fn rest(&mut self) {
        self.scan = None;
        self.docs.retain(|d| d.own);
        self.rev += 1;
    }

    pub fn busy(&self) -> bool {
        self.scan.as_ref().is_some_and(|s| Arc::strong_count(s) > 1)
    }

    /// What the thread has found since the last time.
    pub fn news(&mut self) -> bool {
        let Some(scan) = &self.scan else { return false };
        let done = Arc::strong_count(scan) == 1;
        let news = std::mem::take(&mut *scan.lock().unwrap());
        if done {
            self.scan = None;
        }
        let any = !news.is_empty();
        let places: HashMap<u64, usize> = if any { self.docs.iter().enumerate().map(|(i, d)| (d.key, i)).collect() } else { HashMap::new() };
        for one in news {
            if let Some(at) = places.get(&one.key) {
                self.docs[*at].learn(one);
            }
        }
        if any {
            self.twins();
        }
        any
    }

    /// The documents that link to this one.
    pub fn linking(&self, key: u64) -> Vec<(u64, String)> {
        self.docs.iter().filter(|d| d.key != key && d.links.contains(&key)).map(|d| (d.key, d.short().to_string())).collect()
    }

    pub fn fold(&mut self, path: &str, open: bool) {
        self.folds.retain(|f| f.0 != path);
        if self.docs.iter().any(|d| d.name.starts_with(path)) {
            self.folds.push((path.to_string(), open));
        }
        self.rev += 1;
    }

    /// The folders of this document open, also those that the user has closed.
    pub fn unfold(&mut self, name: &str) {
        self.folds.retain(|f| f.1 || !name.starts_with(&f.0));
    }

    /// Those that the agent has shown, then all others in their folders. Only the folders of the open one are open, or all
    /// if there are few documents.
    pub fn tree(&self, shown: &[u64], now: u64) -> Vec<Line> {
        let mut out: Vec<Line> = shown.iter().filter_map(|k| self.at(*k)).map(|doc| Line::Doc { doc, depth: 0 }).collect();
        let rest: Vec<usize> = (0..self.docs.len()).filter(|i| !shown.contains(&self.docs[*i].key)).collect();
        if !out.is_empty() && !rest.is_empty() {
            out.push(Line::Gap);
        }
        let now = self.at(now).filter(|_| !shown.contains(&now)).map_or("", |i| self.docs[i].name.as_str());
        self.branch(&rest, 0, 0, now, &mut out);
        out
    }

    fn branch(&self, all: &[usize], from: usize, depth: usize, now: &str, out: &mut Vec<Line>) {
        let name = |i: usize| self.docs[all[i]].name.as_str();
        let (mut i, mut files) = (0, vec![]);
        while i < all.len() {
            let Some(end) = name(i)[from..].find('/') else {
                files.push(Line::Doc { doc: all[i], depth });
                i += 1;
                continue;
            };
            let folder = &name(i)[..from + end + 1];
            let count = (i..all.len()).take_while(|k| name(*k).starts_with(folder)).count();
            // A folder with nothing but another folder in it is one row with that one. The names are sorted, so the first
            // and the last have in common what all have.
            let same = name(i).bytes().zip(name(i + count - 1).bytes()).take_while(|(a, b)| a == b).count();
            let path = &name(i)[..name(i).as_bytes()[..same].iter().rposition(|b| *b == b'/').unwrap_or(0) + 1];
            let open = self.folds.iter().find(|f| f.0 == path).map_or(now.starts_with(path) || self.docs.len() <= FEW, |f| f.1);
            out.push(Line::Folder { path: path.to_string(), from, depth, open, docs: count });
            if open {
                self.branch(&all[i..i + count], path.len(), depth + 1, now, out);
            }
            i += count;
        }
        out.append(&mut files);
    }

    /// The documents whose title or path the letters fit, the best first.
    pub fn filter(&self, query: &str, shown: &[u64]) -> Vec<usize> {
        let query = query.to_lowercase();
        let fit = self.fitting(&query, shown);
        // The names are mostly Latin, and the user may still have the Russian layout.
        let other: String = query.chars().map(latin).collect();
        if fit.is_empty() && other != query { self.fitting(&other, shown) } else { fit }
    }

    fn fitting(&self, query: &str, shown: &[u64]) -> Vec<usize> {
        let all = letters(&query.replace(char::is_whitespace, ""));
        // How well it fits, shown or not, how long it is, and last the place of the document: one number is quick to sort.
        let mut fit: Vec<u32> = self.docs.iter().take(1 << PLACE).enumerate().filter(|(_, d)| d.has & all == all).filter_map(|(i, d)| {
            let fits = query.split_whitespace().try_fold(0, |sum, word| Some(sum + fits(&d.low, word)?))?;
            // Among equals those that were shown, then the short ones.
            let rank = (63 - fits.min(63)) << 9 | (!shown.contains(&d.key) as u32) << 8 | (d.low.len() as u32 >> 1).min(255);
            Some(rank << PLACE | i as u32)
        }).collect();
        fit.sort_unstable();
        fit.into_iter().map(|f| f as usize % (1 << PLACE)).collect()
    }
}

/// Whether a piece of the query is in a title or a path, and how well: at the start of a word, inside of one, or made of
/// the first letters of some words. The title and the name of the file count more than the folders.
fn fits(low: &str, wanted: &str) -> Option<u32> {
    let title = low.find('\n').unwrap_or(0);
    let file = low.rfind('/').unwrap_or(title);
    let mut best = None;
    // For a few letters this is twice as fast as the search of the standard library.
    let (first, last, size) = (wanted.as_bytes()[0], wanted.as_bytes()[wanted.len() - 1], wanted.len());
    let same = |w: &[u8]| w[size - 1] == last && w[0] == first && w == wanted.as_bytes();
    for at in low.as_bytes().windows(size).enumerate().filter(|(_, w)| same(w)).map(|(at, _)| at) {
        best = best.max(Some((if begins(low, at) { 8 } else { 4 }) + (at < title || at > file) as u32 * 2));
        if best == Some(10) {
            break;
        }
    }
    // The "md" at the end is no word that anybody means.
    let stem = &low[..low.rfind('.').unwrap_or(low.len())];
    best.or_else(|| (wanted.chars().nth(1).is_some() && wanted.chars().all(char::is_alphanumeric) && hops(stem, wanted, &mut 60)).then_some(1))
}

/// A word begins here.
fn begins(text: &str, at: usize) -> bool {
    !text[..at].chars().next_back().is_some_and(char::is_alphanumeric)
}

/// One bit for each letter, some have to share theirs. Most documents are out of the question at one glance.
fn letters(text: &str) -> u64 {
    text.chars().fold(0, |all, c| all | 1 << (c as u32 % 64))
}

/// The letters are the beginnings of some words, in their order: "arpl" is "ARchitecture and PLan".
fn hops(low: &str, wanted: &str, tries: &mut u32) -> bool {
    let Some(first) = wanted.chars().next() else { return true };
    for (at, _) in low.match_indices(first).filter(|(at, _)| begins(low, *at)) {
        let same: usize = low[at..].chars().zip(wanted.chars()).take_while(|(a, b)| a == b).map(|(a, _)| a.len_utf8()).sum();
        for (end, c) in wanted[..same].char_indices().rev() {
            *tries = tries.saturating_sub(1);
            let end = end + c.len_utf8();
            if *tries == 0 || hops(low[at + end..].trim_start_matches(char::is_alphanumeric), &wanted[end..], tries) {
                return *tries > 0;
            }
        }
    }
    false
}

// ------------------------------------------------------------ words in all documents

pub struct Hit {
    pub block: u32,
    /// The words around the place, and where in them it is.
    pub text: String,
    pub from: usize,
    pub to: usize,
}

pub struct Place {
    pub key: u64,
    /// Blocks with these words. Only the first of them are in `hits`.
    pub count: usize,
    pub hits: Vec<Hit>,
}

#[derive(Default)]
pub struct Found {
    pub places: Vec<Place>,
    pub done: bool,
}

/// It stops when it is dropped.
pub struct Hunt {
    pub query: String,
    /// The line of the list where the user was.
    pub at: usize,
    pub found: Arc<Mutex<Found>>,
}

impl Hunt {
    pub fn new(query: &str, files: Vec<(u64, PathBuf)>, wake: Wake) -> Hunt {
        let found = Arc::<Mutex<Found>>::default();
        let (out, wanted) = (found.clone(), query.to_lowercase());
        let _ = crate::thread("search", 1 << 20, move || look(files, &wanted, out, wake));
        Hunt { query: query.to_string(), at: 0, found }
    }
}

impl Hunt {
    pub fn busy(&self) -> bool {
        Arc::strong_count(&self.found) > 1
    }
}

fn look(files: Vec<(u64, PathBuf)>, wanted: &str, out: Arc<Mutex<Found>>, wake: Wake) {
    // The marks of Markdown can stand between words and in them, so first only the words of the search without any marks.
    let words: Vec<&str> = wanted.split(|c: char| !c.is_alphanumeric()).filter(|w| !w.is_empty()).collect();
    let mut told = Instant::now();
    let mut some = vec![];
    for (key, path) in files {
        if Arc::strong_count(&out) == 1 {
            return;
        }
        let Some((text, _)) = quiet(&path, None) else { continue };
        let mut low = text.to_lowercase();
        low.retain(|c| !matches!(c, '*' | '_' | '`' | '~' | '\\'));
        if words.iter().all(|w| low.contains(w)) {
            let mut place = Place { key, count: 0, hits: vec![] };
            for (n, b) in parse(&text).blocks.iter().enumerate() {
                if let Some(range) = find(&b.text, wanted).first() {
                    place.count += 1;
                    if place.hits.len() < HITS {
                        place.hits.push(around(&b.text, range.start as usize, range.end as usize, n as u32));
                    }
                }
            }
            if place.count > 0 {
                some.push(place);
            }
        }
        if !some.is_empty() && told.elapsed() > BEAT {
            let mut found = out.lock().unwrap();
            found.places.append(&mut some);
            let enough = found.places.len() >= PLACES;
            drop(found);
            if enough {
                break;
            }
            wake();
            told = Instant::now();
        }
    }
    let mut found = out.lock().unwrap();
    found.places.append(&mut some);
    found.places.truncate(PLACES);
    found.done = true;
    drop(found);
    wake();
}

fn around(text: &str, from: usize, to: usize, block: u32) -> Hit {
    let line = text[..from].rfind('\n').map_or(0, |i| i + 1);
    let near = text[line..from].char_indices().rev().take(30).last().map_or(from, |(i, _)| line + i);
    // From the beginning of a word on.
    let start = if near == line { line } else { text[near..from].find(' ').map_or(near, |i| near + i + 1) };
    let end = text[to..].char_indices().take(200).take_while(|(_, c)| *c != '\n').last().map_or(to, |(i, c)| to + i + c.len_utf8());
    let mut out = String::from(if start > line { "…" } else { "" });
    let shift = out.len();
    out.push_str(&text[start..end].replace(['\n', '\t'], " "));
    Hit { block, text: out, from: shift + from - start, to: shift + to - start }
}
