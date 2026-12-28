//! What the page in the browser gets to know and what it may ask for. It has no state of its own: after every change
//! the reader compares what the page shows with what is true now, and sends the difference.
use crate::compare::{difference, locate};
use crate::list::{Goal, LINKED};
use crate::look::COLORS;
use crate::page::{Change, Note, Page, State, Stop};
use crate::serve::{Ask, Reply, Server};
use crate::wiki::Line;
use crate::words::PAGE_WORDS;
use crate::{Look, Order, Reader, doc, html, talk};
use serde_json::{Value, json};
use std::collections::HashMap;
use std::ops::Range;
use std::path::PathBuf;

pub struct Web {
    server: Server,
    shown: Shown,
    /// The page wants to be taken to the cursor of the reader.
    point: bool,
}

/// What stands on the page now.
#[derive(Default)]
struct Shown {
    path: Option<PathBuf>,
    rev: u32,
    pieces: Vec<Range<usize>>,
    html: Vec<String>,
    notes: HashMap<u32, String>,
    facts: String,
    look: String,
    tongue: u64,
    list: String,
    /// What the page looks for in all documents, and how much of the answer it has.
    query: String,
    places: usize,
    done: bool,
}

/// Documents that fit the letters. Whoever wants more of them types another letter.
const FIT: usize = 12;

impl Web {
    pub fn new(server: Server) -> Web {
        Web { server, shown: Shown::default(), point: false }
    }
    pub fn url(&self) -> String {
        self.server.url.clone()
    }
    pub fn end(&mut self) {
        self.server.tell(&json!([{ "ev": "end" }]));
    }
}

/// The page counts in UTF-16 units, as its script does.
fn units(text: &str, bytes: u32) -> usize {
    text[..bytes as usize].encode_utf16().count()
}

fn bytes(text: &str, units: u64) -> Option<u32> {
    let mut n = 0;
    for (i, c) in text.char_indices() {
        if n >= units {
            return (n == units).then_some(i as u32);
        }
        n += c.len_utf16() as u64;
    }
    (n == units).then_some(text.len() as u32)
}

fn spot(pieces: &[Range<usize>], block: u32) -> (usize, usize) {
    let p = pieces.partition_point(|r| r.end <= block as usize).min(pieces.len().saturating_sub(1));
    (p, block as usize - pieces.get(p).map_or(0, |r| r.start))
}

fn card(page: &Page, note: &Note, pieces: &[Range<usize>], look: &Look) -> Value {
    let text = &page.doc.blocks[note.block as usize].text;
    let (p, b) = spot(pieces, note.block);
    let turns: Vec<Value> = note
        .turns
        .iter()
        .map(|t| {
            let mut own = String::new();
            html::escape(&t.text, &mut own);
            json!({ "own": t.own, "html": if t.own { own } else { html::answer(&t.text, look) } })
        })
        .collect();
    json!({
        "ev": "note", "id": note.id, "p": p, "b": b, "from": units(text, note.from), "to": units(text, note.to), "whole": note.whole,
        "quote": if note.gone { note.quote.as_str() } else { "" }, "state": note.state.name(), "turns": turns, "options": if note.asks() { &note.options[..] } else { &[] },
        "draft": note.draft, "partial": note.partial, "doing": note.doing, "unread": note.unread(),
    })
}

impl Shown {
    fn difference(&mut self, reader: &Reader) -> Vec<Value> {
        let mut out = vec![];
        let page = &reader.pages[reader.now];
        // The words of the page that are not English. It has no dictionary of its own.
        let words: HashMap<&str, &str> = PAGE_WORDS.iter().map(|key| (*key, reader.look.t(key))).filter(|(key, text)| key != text).collect();
        let tongue = reader.look.tongue != self.tongue;
        let look = json!({ "ev": "look", "vars": reader.look.css(), "words": serde_json::to_value(words).unwrap_or_default() });
        if self.look != look.to_string() {
            self.look = look.to_string();
            out.push(look);
        }
        let other = self.path.as_ref() != Some(&page.path);
        if other || tongue || self.rev != page.rev {
            let pieces = html::pieces(&page.doc);
            let now = html::page(page, &pieces, &reader.look);
            let old = std::mem::take(&mut self.html);
            let head = if other { 0 } else { old.iter().zip(&now).take_while(|(a, b)| a == b).count() };
            let tail = if other { 0 } else { old[head..].iter().rev().zip(now[head..].iter().rev()).take_while(|(a, b)| a == b).count() };
            out.push(json!({
                "ev": "doc", "new": other, "name": talk::name(&reader.root, &page.path), "rev": page.rev,
                "at": head, "drop": old.len() - head - tail, "put": now[head..now.len() - tail],
            }));
            if other {
                self.notes.clear();
            }
            (self.path, self.rev, self.pieces, self.html, self.tongue) = (Some(page.path.clone()), page.rev, pieces, now, reader.look.tongue);
        }
        let visible = |n: &&Note| n.state != State::Kept || !n.draft.is_empty();
        self.notes.retain(|id, _| {
            let there = page.notes.iter().filter(visible).any(|n| n.id == *id);
            if !there {
                out.push(json!({ "ev": "gone", "id": id }));
            }
            there
        });
        for note in page.notes.iter().filter(visible) {
            let card = card(page, note, &self.pieces, &reader.look);
            let text = card.to_string();
            if self.notes.get(&note.id) != Some(&text) {
                self.notes.insert(note.id, text);
                out.push(card);
            }
        }
        let look = &reader.look;
        let [asks, news, changed, _] = page.waits();
        let mut needs: Vec<String> = reader.needs(&[asks, news, changed, 0]).into_iter().map(|n| n.2).collect();
        if reader.elsewhere() {
            needs.push(look.t("to the other document").into());
        }
        let file: Vec<String> = (reader.wiki.docs.len() > 1).then(|| look.t("Documents").to_string()).into_iter().chain(reader.number()).collect();
        let linked: Vec<_> = page.linked.iter().take(LINKED).filter_map(|(key, title)| Some((&reader.wiki.docs[reader.wiki.at(*key)?].name, title))).collect();
        let kept = reader.pages.iter().flat_map(|p| &p.notes).filter(|n| n.open()).count();
        let facts = json!({
            "ev": "facts", "needs": needs.join(" · "), "shown": reader.shown().len(), "back": !reader.back.is_empty(), "agent": look.agent(),
            "file": file.join(" · "), "linked": linked, "more": if page.linked.len() > LINKED { look.put("and {} more", &[&(page.linked.len() - LINKED)]) } else { String::new() },
            "kept": if kept > 0 { look.put("{} note not sent|{} notes not sent", &[&kept]) } else { String::new() },
        });
        if self.facts != facts.to_string() {
            self.facts = facts.to_string();
            out.push(facts);
        }
        out
    }
}

impl Reader {
    /// Lines of the list as the page needs them.
    fn rows(&self, lines: &[Line], paths: bool) -> Vec<Value> {
        let marks = self.marks();
        let now = self.pages[self.now].key;
        lines.iter().map(|line| {
            let waits: Vec<_> = self.needs(&self.waiting(line, &marks)).into_iter().map(|(color, sign, words)| (COLORS[color as usize].0, sign, words)).collect();
            match line {
                Line::Folder { path, from, depth, open, docs } => json!({ "folder": path, "label": path[*from..].trim_end_matches('/'), "open": open, "depth": depth, "docs": docs, "waits": waits }),
                Line::Doc { doc, depth } => {
                    let d = &self.wiki.docs[*doc];
                    json!({ "name": d.name, "label": if paths { d.label() } else { d.short() }, "depth": depth, "here": d.key == now, "waits": waits })
                }
                _ => json!({}),
            }
        }).collect()
    }

    fn news(&mut self, shown: &mut Shown) -> Vec<Value> {
        let mut out = shown.difference(self);
        if self.wiki.docs.len() > 1 {
            let list = format!("{} {} {:?} {:?}", self.wiki.rev, self.pages[self.now].key, self.shown(), self.marks());
            if shown.list != list {
                shown.list = list;
                let tree = self.tree();
                out.push(json!({ "ev": "list", "rows": self.rows(&tree, false) }));
            }
        }
        if let Some(hunt) = self.hunt.as_ref().filter(|h| h.query == shown.query) {
            let found = hunt.found.lock().unwrap();
            if found.places.len() > shown.places || found.done && !shown.done {
                let places: Vec<Value> = found.places[shown.places..].iter().filter_map(|p| {
                    let d = &self.wiki.docs[self.wiki.at(p.key)?];
                    let hits: Vec<_> = p.hits.iter().map(|h| (h.block, &h.text[..h.from], &h.text[h.from..h.to], &h.text[h.to..])).collect();
                    Some(json!({ "name": d.name, "label": d.label(), "count": self.look.put("{} place|{} places", &[&p.count]), "hits": hits }))
                }).collect();
                out.push(json!({ "ev": "found", "query": shown.query, "places": places, "done": found.done }));
                (shown.places, shown.done) = (found.places.len(), found.done);
            }
        }
        out
    }

    /// Sends the page what is new for it.
    pub(crate) fn publish(&mut self) {
        let Some(mut web) = self.web.take() else { return };
        if !web.server.alone() && self.is_open() {
            let mut news = self.news(&mut web.shown);
            if std::mem::take(&mut web.point) {
                let page = &self.pages[self.now];
                let block = match page.stops[page.at] {
                    Stop::Block(n) => n,
                    Stop::Lost(l) => page.lost[l as usize].before.min(page.doc.blocks.len() as u32 - 1),
                    Stop::Linked => page.doc.blocks.len() as u32 - 1,
                };
                let (p, b) = spot(&web.shown.pieces, block);
                let text = &page.doc.blocks[block as usize].text;
                let words = if self.ui.found.is_empty() { None } else { doc::find(text, &self.ui.found).into_iter().next() }.unwrap_or(0..0);
                news.push(json!({ "ev": "at", "p": p, "b": b, "from": units(text, words.start), "to": units(text, words.end) }));
            }
            if let Some((text, _)) = self.said.as_ref().filter(|s| s.1.elapsed().as_millis() < 20) {
                news.push(json!({ "ev": "say", "text": text }));
            }
            if !news.is_empty() {
                web.server.tell(&Value::Array(news));
            }
        }
        self.web = Some(web);
    }

    /// Answers everybody who has asked something since the last time.
    pub(crate) fn guests(&mut self) {
        while let Some(request) = self.web.as_ref().and_then(|w| w.server.requests.try_recv().ok()) {
            let answer = match request.ask {
                Ask::Listen(listener) => {
                    self.publish();
                    let mut web = self.web.take().unwrap();
                    web.shown = Shown::default();
                    let first = self.news(&mut web.shown);
                    web.server.listen(listener, first);
                    self.web = Some(web);
                    continue;
                }
                Ask::Image(n) => {
                    let url = self.pages[self.now].doc.links.get((n as usize).wrapping_sub(1)).cloned();
                    // Only what the document itself shows as a picture.
                    let named = self.pages[self.now].doc.blocks.iter().flat_map(|b| &b.spans).any(|s| s.link == n && s.style & doc::IMAGE != 0);
                    url.filter(|_| named)
                        .and_then(|url| Some((self.beside(&crate::decode(url.split(['?', '#']).next()?))?, crate::image(&url)?)))
                        .map_or(Reply::No(String::new()), |(path, kind)| Reply::File(path, kind))
                }
                Ask::Post(what, v) => match self.post(&what, &v) {
                    Ok(v) => Reply::Json(v),
                    Err(why) => Reply::No(why),
                },
            };
            let _ = request.reply.try_send(answer);
        }
    }

    /// The place that the page means, and its document: another one may have come while the user was writing. If the text has
    /// changed meanwhile, its words say where it is.
    fn meant(&self, v: &Value) -> Result<(usize, Stop), String> {
        let old = self.look.t("The document has changed, choose the place again");
        let Some((at, page)) = self.pages.iter().enumerate().find(|(_, p)| v["rev"] == p.rev) else {
            let words = v["words"].as_str().unwrap_or("");
            return locate(&self.pages[self.now].doc, words, 0).filter(|_| !words.is_empty()).map(|(n, _)| (self.now, Stop::Block(n as u32))).ok_or(old.into());
        };
        if let Some(l) = v["lost"].as_u64() {
            return if (l as usize) < page.lost.len() { Ok((at, Stop::Lost(l as u32))) } else { Err(old.into()) };
        }
        let (p, b) = (v["p"].as_u64().ok_or("?")? as usize, v["b"].as_u64().ok_or("?")? as usize);
        let piece = html::pieces(&page.doc).get(p).cloned().filter(|r| b < r.len()).ok_or("?")?;
        Ok((at, Stop::Block((piece.start + b) as u32)))
    }

    fn post(&mut self, what: &str, v: &Value) -> Result<Value, String> {
        let id = v["id"].as_u64().unwrap_or(0) as u32;
        let text = v["text"].as_str().unwrap_or("").trim();
        let mut answer = json!({});
        // What the user writes in the terminal at this moment belongs to the terminal.
        if self.ui.field.as_ref().is_some_and(|f| f.0 == id) && matches!(what, "write" | "drop" | "pick")
            || self.ui.revising && matches!(what, "go" | "back" | "open" | "next" | "accept")
        {
            return Err(self.look.t("This note is open in the terminal").into());
        }
        self.stale();
        if matches!(what, "go" | "back" | "open" | "next") {
            self.close_field(false);
        }
        match what {
            "note" if v["whole"] == true && !text.is_empty() => {
                let at = self.pages.iter().position(|p| v["rev"] == p.rev).unwrap_or(self.now);
                let id = self.add(at, 0, 0, 0, true);
                self.write(id, text, v["send"] == true);
            }
            "note" if !text.is_empty() => {
                let (at, Stop::Block(n)) = self.meant(v)? else { return Err("?".into()) };
                let words = &self.pages[at].doc.blocks[n as usize].text;
                let quote = v["quote"].as_str().unwrap_or("");
                let same = v["rev"] == self.pages[at].rev;
                let range = if same {
                    v["from"].as_u64().and_then(|a| bytes(words, a)).zip(v["to"].as_u64().and_then(|b| bytes(words, b))).filter(|(a, b)| a <= b).ok_or("?")?
                } else {
                    words.find(quote).map_or((0, 0), |at| (at as u32, (at + quote.len()) as u32))
                };
                let id = self.add(at, n, range.0, range.1, false);
                self.write(id, text, v["send"] == true);
                answer = json!({ "id": id });
            }
            "write" => self.write(id, text, v["send"] == true),
            "pick" => {
                if !self.pick(id, v["n"].as_u64().unwrap_or(9) as usize) {
                    return Err(self.look.t("This has been answered already").into());
                }
            }
            "drop" => self.discard(id),
            "read" => {
                if let Some(note) = self.find(id) {
                    note.read = true;
                }
            }
            "stop" => self.halt(),
            "go" => {
                let link = v["link"].as_u64().unwrap_or(0) as usize;
                let url = self.pages[self.now].doc.links.get(link.wrapping_sub(1)).cloned().ok_or("?")?;
                self.follow(&url);
                // A document without a place in it stays where the user has left it. The page knows that better.
                if url.contains('#') {
                    self.point();
                }
            }
            "back" => {
                let before = self.pages[self.now].key;
                self.go_back();
                if self.pages[self.now].key == before {
                    self.point();
                }
            }
            // Only what stands in the list.
            "open" => {
                let at = self.wiki.docs.iter().position(|d| v["name"] == d.name).ok_or_else(|| self.look.t("There is no such document in the list"))?;
                match v["block"].as_u64() {
                    Some(block) => {
                        self.go_to_words(self.wiki.docs[at].key, block as u32, text);
                        self.point();
                    }
                    None => self.go_to(Goal::Doc(at)),
                }
            }
            "fold" => self.go_to(Goal::Fold(v["folder"].as_str().unwrap_or("").into(), v["open"] == true)),
            "find" => {
                self.search_all(text);
                let fit = if text.is_empty() { vec![] } else { self.wiki.filter(text, &self.shown()) };
                let lines: Vec<Line> = fit.into_iter().take(FIT).map(|doc| Line::Doc { doc, depth: 0 }).collect();
                answer = json!({ "rows": self.rows(&lines, true) });
                if let Some(web) = &mut self.web {
                    (web.shown.query, web.shown.places, web.shown.done) = (text.into(), 0, false);
                }
            }
            "next" => {
                self.need();
                self.point();
            }
            "old" => {
                let (at, stop) = self.meant(v)?;
                let page = &mut self.pages[at];
                if let Some(stamp) = page.stamp(stop) {
                    page.seen.insert(stamp);
                }
                let Some(old) = page.old() else { return Err(self.look.t("Nothing has changed here").into()) };
                answer = match stop {
                    Stop::Linked => return Err("?".into()),
                    Stop::Lost(l) => {
                        let blocks = page.lost[l as usize].blocks.clone();
                        json!({ "html": html::old(old, blocks.start as usize..blocks.end as usize, &self.look), "all": true })
                    }
                    Stop::Block(n) => match page.change[n as usize] {
                        Change::Was(o) => {
                            let (was, now) = (&old.blocks[o as usize].text, &page.doc.blocks[n as usize].text);
                            let words = difference(was, now);
                            let ranges = |text: &str, all: &[Range<u32>]| -> Vec<[usize; 2]> { all.iter().map(|r| [units(text, r.start), units(text, r.end)]).collect() };
                            json!({ "html": html::old(old, o as usize..o as usize + 1, &self.look), "all": !words.readable, "gone": ranges(was, &words.gone), "added": ranges(now, if words.readable { &words.added } else { &[] }) })
                        }
                        Change::New => json!({ "html": "" }),
                        Change::None => return Err(self.look.t("Nothing has changed here").into()),
                    },
                };
            }
            "revert" => {
                let (at, stop) = self.meant(v)?;
                self.undo(at, stop);
            }
            "accept" => {
                if !self.pages.iter().any(|p| p.shown) {
                    return Err("?".into());
                }
                self.end(crate::Exit::Accept);
            }
            "edit" => {
                let (at, Stop::Block(n)) = self.meant(v)? else { return Err("?".into()) };
                let page = &self.pages[at];
                self.orders.push(Order::Edit { path: page.path.clone(), line: page.doc.blocks[n as usize].lines.start });
            }
            _ => return Err("?".into()),
        }
        Ok(answer)
    }

    fn point(&mut self) {
        if let Some(web) = &mut self.web {
            web.point = true;
        }
    }
}
