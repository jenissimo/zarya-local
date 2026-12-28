//! The page back end. Every text of a block carries its number and offset, the page adds nothing to it.
use crate::doc::*;
use crate::page::{Change, Lost, Page, first_line};
use crate::look::Look;
use crate::rows::alert;
use std::fmt::Write;
use std::ops::Range;

const KINDS: [&str; 5] = ["info", "tip", "important", "warning", "danger"];

pub fn escape(s: &str, out: &mut String) {
    for c in s.chars() {
        match c {
            '&' => out.push_str("&amp;"),
            '<' => out.push_str("&lt;"),
            '>' => out.push_str("&gt;"),
            '"' => out.push_str("&quot;"),
            _ => out.push(c),
        }
    }
}

/// Addresses that a browser may open by itself. All others go through the program or are only text.
pub fn outside(url: &str) -> bool {
    url.split_once(':').is_some_and(|(scheme, _)| matches!(scheme.to_ascii_lowercase().as_str(), "http" | "https" | "mailto"))
}

struct Writer<'a> {
    doc: &'a Document,
    look: &'a Look,
    /// Links and pictures of the document on the page have numbers. An answer of the agent has only addresses.
    live: bool,
    out: String,
}

impl Writer<'_> {
    fn inline(&mut self, b: &Block, range: Range<u32>) {
        let mut at = range.start;
        for s in b.spans.iter().filter(|s| s.to > range.start && s.from < range.end) {
            let (from, to) = (s.from.max(range.start), s.to.min(range.end));
            escape(&b.text[at as usize..from as usize], &mut self.out);
            let link = (s.link > 0).then(|| self.doc.links[s.link as usize - 1].as_str());
            let text = &b.text[from as usize..to as usize];
            at = to;
            let mut close = "";
            match link {
                Some(url) if outside(url) => {
                    self.out.push_str("<a target=_blank rel=\"noopener noreferrer\" href=\"");
                    escape(url, &mut self.out);
                    self.out.push_str("\">");
                    close = "</a>";
                }
                Some(url) if self.live && s.style & IMAGE != 0 && crate::image(url).is_some() => {
                    // The hidden words keep the offsets right.
                    let _ = write!(self.out, "<img src=\"image/{}\" alt=\"\" loading=lazy><span hidden>", s.link);
                    escape(text, &mut self.out);
                    self.out.push_str("</span>");
                    continue;
                }
                Some(_) if self.live => {
                    let _ = write!(self.out, "<a href=\"#\" data-l={}>", s.link);
                    close = "</a>";
                }
                _ => {}
            }
            let tags = [(s.style & BOLD, "b"), (s.style & ITALIC, "i"), (s.style & STRIKE, "s"), (s.style & CODE, "code")];
            for (_, tag) in tags.iter().filter(|t| t.0 != 0) {
                let _ = write!(self.out, "<{tag}>");
            }
            escape(text, &mut self.out);
            for (_, tag) in tags.iter().rev().filter(|t| t.0 != 0) {
                let _ = write!(self.out, "</{tag}>");
            }
            self.out.push_str(close);
        }
        escape(&b.text[at as usize..range.end as usize], &mut self.out);
    }

    /// `k` is the number of the block in its piece.
    fn block(&mut self, b: &Block, k: usize, change: Change) {
        let all = 0..b.text.len() as u32;
        let mark = match change {
            Change::None => "",
            Change::New => " data-c=new",
            Change::Was(_) => " data-c=was",
        };
        match &b.kind {
            Kind::Head(level) => {
                let _ = write!(self.out, "<h{level} data-b={k}{mark}>");
                self.inline(b, all);
                let _ = write!(self.out, "</h{level}>");
            }
            Kind::Text => {
                let _ = write!(self.out, "<p data-b={k}{mark}>");
                self.inline(b, all);
                self.out.push_str("</p>");
            }
            Kind::Code(_) | Kind::Front => {
                let _ = write!(self.out, "<pre data-b={k}{mark}>\n");
                escape(&b.text, &mut self.out);
                self.out.push_str("</pre>");
            }
            Kind::Diagram | Kind::Wire => {
                let _ = write!(self.out, "<section class={} data-b={k}{mark}><pre>\n", if b.kind == Kind::Wire { "wire" } else { "diagram" });
                escape(&b.text, &mut self.out);
                self.out.push_str("</pre></section>");
            }
            Kind::Rule => {
                let _ = write!(self.out, "<hr data-b={k}{mark}>");
            }
            Kind::Table { columns, cells } => {
                let _ = write!(self.out, "<div class=table data-b={k}{mark}><table>");
                let (mut units, mut seen) = (0, 0);
                for (i, c) in cells.iter().enumerate() {
                    units += b.text[seen..c.start as usize].encode_utf16().count();
                    seen = c.start as usize;
                    let (column, tag) = (i % columns.len(), if i < columns.len() { "th" } else { "td" });
                    if column == 0 {
                        self.out.push_str("<tr>");
                    }
                    let _ = write!(self.out, "<{tag} data-at={units}{}", [">", ">", " class=c>", " class=r>"][columns[column] as usize]);
                    self.inline(b, c.clone());
                    let _ = write!(self.out, "</{tag}>");
                }
                self.out.push_str("</table></div>");
            }
        }
    }

    fn open(&mut self, w: &Wrap) {
        let out = &mut self.out;
        let _ = match w {
            Wrap::Quote => write!(out, "<blockquote>"),
            Wrap::Alert(k) => write!(out, "<blockquote class=\"alert {}\"><b class=name>{}</b>", KINDS[*k as usize], alert(*k, self.look)),
            Wrap::List(Some(n)) => write!(out, "<ol start={n}>"),
            Wrap::List(None) => write!(out, "<ul>"),
            Wrap::Item { task: Some(on), .. } => write!(out, "<li class=\"task{}\">", if *on { " on" } else { "" }),
            Wrap::Item { .. } => write!(out, "<li>"),
            Wrap::Spoiler(name) => {
                out.push_str("<details><summary>");
                escape(if name.is_empty() { self.look.t("Details") } else { name }, out);
                write!(out, "</summary>")
            }
            Wrap::Foot(name) => {
                out.push_str("<aside><b class=name>");
                escape(name, out);
                write!(out, "</b>")
            }
        };
    }

    fn close(&mut self, w: &Wrap) {
        self.out.push_str(match w {
            Wrap::Quote | Wrap::Alert(_) => "</blockquote>",
            Wrap::List(Some(_)) => "</ol>",
            Wrap::List(None) => "</ul>",
            Wrap::Item { .. } => "</li>",
            Wrap::Spoiler(_) => "</details>",
            Wrap::Foot(_) => "</aside>",
        });
    }

    fn lost(&mut self, page: &Page, number: usize) {
        let _ = write!(self.out, "<button class=lost data-lost={number}>");
        escape(&gone(page, &page.lost[number], self.look), &mut self.out);
        self.out.push_str("</button>");
    }

    /// Blocks that stand in the same outermost box make one piece.
    fn write(&mut self, blocks: Range<usize>, change: impl Fn(usize) -> Change, mut before: impl FnMut(&mut Self, usize)) {
        let doc = self.doc;
        let mut now: Vec<u32> = vec![];
        for (k, n) in blocks.enumerate() {
            let b = &doc.blocks[n];
            let same = now.iter().zip(&b.inside).take_while(|(a, b)| a == b).count();
            for w in now.drain(same..).rev() {
                self.close(&doc.wraps[w as usize]);
            }
            before(self, n);
            for &w in &b.inside[same..] {
                self.open(&doc.wraps[w as usize]);
                now.push(w);
            }
            self.block(b, k, change(n));
            self.out.push('\n');
        }
        for w in now.drain(..).rev() {
            self.close(&doc.wraps[w as usize]);
        }
    }
}

/// The one line that stands for lost blocks.
pub fn gone(page: &Page, lost: &Lost, look: &Look) -> String {
    let words = page.old().map_or("", |d| first_line(&d.blocks[lost.blocks.start as usize].text));
    let mut short: String = words.chars().take(60).collect();
    if short.len() < words.len() {
        short.push('…');
    }
    match lost.blocks.len() {
        1 => look.put("removed: “{}”", &[&short]),
        n => look.put("removed: “{}” and {} more", &[&short, &(n - 1)]),
    }
}

/// The blocks of each piece of the page.
pub fn pieces(doc: &Document) -> Vec<Range<usize>> {
    let mut out: Vec<Range<usize>> = vec![];
    for (n, b) in doc.blocks.iter().enumerate() {
        let joined = n > 0 && b.inside.first().is_some_and(|w| doc.blocks[n - 1].inside.first() == Some(w));
        match out.last_mut() {
            Some(last) if joined => last.end = n + 1,
            _ => out.push(n..n + 1),
        }
    }
    out
}

pub fn page(page: &Page, pieces: &[Range<usize>], look: &Look) -> Vec<String> {
    let all = page.doc.blocks.len();
    let mut w = Writer { doc: &page.doc, look, live: true, out: String::new() };
    let lost = |w: &mut Writer, n: usize| {
        for (i, _) in page.lost.iter().enumerate().filter(|(_, l)| l.before as usize == n) {
            w.lost(page, i);
        }
    };
    pieces
        .iter()
        .map(|p| {
            w.write(p.clone(), |n| page.change[n], lost);
            if p.end == all {
                lost(&mut w, all);
            }
            std::mem::take(&mut w.out)
        })
        .collect()
}

/// Blocks of the first version, for the look at how it was. Their numbers count from 0.
pub fn old(doc: &Document, blocks: Range<usize>, look: &Look) -> String {
    let mut w = Writer { doc, look, live: false, out: String::new() };
    w.write(blocks, |_| Change::None, |_, _| {});
    w.out
}

/// An answer of the agent.
pub fn answer(text: &str, look: &Look) -> String {
    let doc = part(text);
    old(&doc, 0..doc.blocks.len(), look)
}
