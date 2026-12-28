//! One document for two screens: blocks with plain text, styles as ranges of that text, source lines.
//! `rows` draws a block for the terminal, `html` for the page. A place is always (block, range in its plain text),
//! so a note means the same on both.
use pulldown_cmark::{BlockQuoteKind, CodeBlockKind, Event, Options, Parser, Tag, TagEnd};
use std::collections::HashMap;
use std::ops::Range;

pub const BOLD: u8 = 1;
pub const ITALIC: u8 = 2;
pub const CODE: u8 = 4;
pub const STRIKE: u8 = 8;
pub const IMAGE: u8 = 16;
pub const NONE: u32 = u32::MAX;

#[derive(Clone, Debug, PartialEq)]
pub struct Span {
    pub from: u32,
    pub to: u32,
    pub style: u8,
    /// 0 is none, else 1 + the index in Document::links.
    pub link: u32,
}

#[derive(Clone, Debug, PartialEq)]
pub enum Kind {
    Head(u8),
    Text,
    Code(String),
    Diagram,
    Wire,
    /// Alignment: 0 none, 1 left, 2 centre, 3 right.
    Table { columns: Vec<u8>, cells: Vec<Range<u32>> },
    Rule,
    Front,
}

/// What a block stands in. The same number means the same box, so a tree can be built again.
#[derive(Clone, Debug, PartialEq)]
pub enum Wrap {
    Quote,
    Alert(u8),
    List(Option<u64>),
    Item { number: Option<u64>, task: Option<bool> },
    Spoiler(String),
    Foot(String),
}

#[derive(Clone, Debug)]
pub struct Block {
    pub kind: Kind,
    pub text: String,
    pub spans: Vec<Span>,
    /// Indexes in Document::wraps, the outermost first.
    pub inside: Vec<u32>,
    /// From 1, the end not included.
    pub lines: Range<u32>,
    /// The heading above or the block itself, else NONE.
    pub section: u32,
    pub slug: String,
    /// Text of a list without empty lines between its items.
    pub tight: bool,
}

#[derive(Default, Debug)]
pub struct Document {
    pub blocks: Vec<Block>,
    pub wraps: Vec<Wrap>,
    pub links: Vec<String>,
    /// Where the last two outermost pieces begin: their places in the source and their first blocks.
    last: [(usize, usize); 2],
}

impl Document {
    fn piece(&mut self, at: usize) {
        if self.last[1].0 != at {
            self.last[0] = self.last[1];
        }
        self.last[1] = (at, self.blocks.len());
    }

    /// More text at the end cannot change what is before this place and this block. A line that is not complete
    /// can still become a part of the piece before it: a row of its table, an item of its list.
    pub fn settled(&self, source: &str) -> (usize, usize) {
        self.last[source[self.last[1].0..].contains('\n') as usize]
    }

    pub fn level(&self, n: usize) -> u8 {
        if let Kind::Head(level) = self.blocks[n].kind { level } else { 0 }
    }

    /// Names of the headings above a block, its own included.
    pub fn path(&self, n: usize) -> Vec<&str> {
        let mut out = vec![];
        let (mut at, mut level) = (self.blocks[n].section, 7);
        while at != NONE {
            let l = self.level(at as usize);
            if l < level {
                out.push(self.blocks[at as usize].text.as_str());
                level = l;
            }
            at = if at == 0 { NONE } else { self.blocks[at as usize - 1].section };
        }
        out.reverse();
        out
    }

    /// The box in which the block is the first one, if it is one of the wanted.
    pub fn opens(&self, n: usize, wanted: impl Fn(&Wrap) -> bool) -> Option<u32> {
        let before: &[u32] = if n == 0 { &[] } else { &self.blocks[n - 1].inside };
        self.blocks[n].inside.iter().copied().find(|w| !before.contains(w) && wanted(&self.wraps[*w as usize]))
    }

    pub fn task(&self, n: usize) -> Option<bool> {
        let item = *self.blocks[n].inside.iter().rev().find(|w| matches!(self.wraps[**w as usize], Wrap::Item { .. }))?;
        match self.wraps[item as usize] {
            Wrap::Item { task, .. } if n == 0 || !self.blocks[n - 1].inside.contains(&item) => task,
            _ => None,
        }
    }

    /// The block that `#name` means.
    pub fn anchor(&self, name: &str) -> Option<usize> {
        if let Some(foot) = name.strip_prefix("fn-") {
            let at = self.wraps.iter().position(|w| matches!(w, Wrap::Foot(n) if n == foot))? as u32;
            return self.blocks.iter().position(|b| b.inside.contains(&at));
        }
        let wanted = slug(name);
        self.blocks.iter().position(|b| !b.slug.is_empty() && (b.slug == name || b.slug == wanted))
    }
}

struct Build<'a> {
    doc: Document,
    starts: Vec<usize>,
    open: Vec<u32>,
    /// How much was open when each container of markdown began: an unclosed `<details>` must not shift them.
    marks: Vec<usize>,
    now: Option<(Kind, usize)>,
    tight: bool,
    text: String,
    spans: Vec<Span>,
    style: Vec<(u8, u32)>,
    section: u32,
    /// The names of sections so far, each with the last number behind it.
    names: HashMap<String, u32>,
    source: &'a str,
}

pub fn slug(text: &str) -> String {
    let mut out = String::new();
    for c in text.chars() {
        if c.is_alphanumeric() || c == '_' || c == '-' {
            out.extend(c.to_lowercase());
        } else if c.is_whitespace() {
            out.push('-');
        }
    }
    out
}

/// Tags that only change the looks. Unknown ones stay visible: `<name>` is mostly a word of the author.
const TAGS: &str = " a abbr article aside b big blockquote body br caption center cite code col colgroup dd del dfn div dl dt em figcaption \
    figure font footer h1 h2 h3 h4 h5 h6 header hr i ins kbd li link main mark nav nobr ol p picture pre q s samp section small source \
    span strike strong sub summary sup table tbody td tfoot th thead tr tt u ul var video wbr ";

impl Build<'_> {
    fn line(&self, at: usize) -> u32 {
        self.starts.partition_point(|&s| s <= at) as u32
    }

    fn begin(&mut self, kind: Kind, at: usize) {
        self.end(at);
        if self.open.is_empty() {
            // The columns before the first word belong to it: with them a line is code.
            self.doc.piece(self.source[..at].trim_end_matches([' ', '\t']).len());
        }
        self.now = Some((kind, at));
        self.tight = false;
    }

    fn end(&mut self, at: usize) {
        let Some((kind, from)) = self.now.take() else { return };
        let mut text = std::mem::take(&mut self.text);
        let mut spans = std::mem::take(&mut self.spans);
        let table = matches!(kind, Kind::Table { .. });
        while text.ends_with(['\n', ' ']) && !table {
            text.pop();
        }
        let wide = text.len() as u32;
        spans.retain_mut(|s| {
            s.to = s.to.min(wide);
            s.from < s.to
        });
        let item = self.open.last().is_some_and(|&w| matches!(self.doc.wraps[w as usize], Wrap::Item { .. }));
        // An item without words still has its mark.
        let bare = item && !self.doc.blocks.last().is_some_and(|b| b.inside.contains(self.open.last().unwrap()));
        if text.is_empty() && kind == Kind::Text && !bare {
            return;
        }
        if matches!(kind, Kind::Text | Kind::Head(_)) || table {
            addresses(&text, &mut spans, &mut self.doc.links);
        }
        let end = self.source[..at].trim_end().len().max(from + 1);
        let lines = self.line(from)..self.line(end - 1) + 1;
        let mut name = String::new();
        if let Kind::Head(_) = kind {
            name = slug(&text);
            if let Some(&(mut n)) = self.names.get(&name) {
                let first = name.clone();
                while self.names.contains_key(&name) {
                    n += 1;
                    name = format!("{first}-{n}");
                }
                self.names.insert(first, n);
            }
            self.names.insert(name.clone(), 0);
            self.section = self.doc.blocks.len() as u32;
        }
        self.doc.blocks.push(Block { kind, text, spans, inside: self.open.clone(), lines, section: self.section, slug: name, tight: self.tight });
    }

    fn wrap(&mut self, w: Wrap, at: usize) {
        self.end(at);
        if self.open.is_empty() {
            // The columns before the first word belong to it: with them a line is code.
            self.doc.piece(self.source[..at].trim_end_matches([' ', '\t']).len());
        }
        self.doc.wraps.push(w);
        self.open.push(self.doc.wraps.len() as u32 - 1);
    }

    fn container(&mut self, w: Wrap, at: usize) {
        self.end(at);
        self.marks.push(self.open.len());
        self.wrap(w, at);
    }

    fn close(&mut self, at: usize) {
        self.end(at);
        let left = self.marks.pop().unwrap_or(0);
        self.open.truncate(left);
    }

    fn put(&mut self, s: &str, extra: u8, at: usize) {
        if self.now.is_none() {
            self.begin(Kind::Text, at);
            self.tight = true;
        }
        let from = self.text.len() as u32;
        self.text.push_str(s);
        let (style, link) = self.style.last().copied().unwrap_or((0, 0));
        if style | extra != 0 || link != 0 {
            let to = self.text.len() as u32;
            match self.spans.last_mut() {
                Some(l) if l.to == from && l.style == style | extra && l.link == link => l.to = to,
                _ => self.spans.push(Span { from, to, style: style | extra, link }),
            }
        }
    }

    fn styled(&mut self, add: u8, link: Option<&str>) {
        let (style, old) = self.style.last().copied().unwrap_or((0, 0));
        let link = match link {
            Some(url) => {
                self.doc.links.push(url.to_string());
                self.doc.links.len() as u32
            }
            None => old,
        };
        self.style.push((style | add, link));
    }

    fn image(&mut self, url: &str, name: &str, at: usize) {
        self.styled(IMAGE, Some(url));
        self.put(if name.is_empty() { url.rsplit(['/', '\\']).next().unwrap_or(url) } else { name }, 0, at);
        self.style.pop();
    }

    /// Raw HTML: spoilers, line breaks and pictures mean something, comments and tags of the looks vanish, the rest stays visible.
    fn raw(&mut self, html: &str, at: usize, inline: bool) {
        let mut rest = html;
        while !rest.is_empty() {
            let cut = rest.find('<').unwrap_or(rest.len());
            if cut > 0 {
                let (part, after) = rest.split_at(cut);
                rest = after;
                if inline {
                    self.put(part, 0, at);
                    continue;
                }
                for (i, line) in part.split('\n').enumerate() {
                    if i > 0 && !self.text.is_empty() && !self.text.ends_with('\n') {
                        self.put("\n", 0, at);
                    }
                    let fresh = self.text.is_empty() || self.text.ends_with('\n');
                    let line = if fresh { line.trim() } else { line.trim_end() };
                    if !line.is_empty() {
                        self.put(line, 0, at);
                    }
                }
                continue;
            }
            if rest.starts_with("<!--") {
                rest = rest.find("-->").map_or("", |e| &rest[e + 3..]);
                continue;
            }
            let (tag, after) = rest.split_at(rest.find('>').map_or(rest.len(), |e| e + 1));
            rest = after;
            let name: String = tag[1..].trim_start_matches('/').chars().take_while(|c| c.is_ascii_alphanumeric()).collect::<String>().to_ascii_lowercase();
            let closing = tag.starts_with("</");
            match name.as_str() {
                "details" if !closing => self.wrap(Wrap::Spoiler(String::new()), at),
                "details" => {
                    self.end(at);
                    let own = self.open.len() > self.marks.last().copied().unwrap_or(0);
                    if own && self.open.last().is_some_and(|&w| matches!(self.doc.wraps[w as usize], Wrap::Spoiler(_))) {
                        self.open.pop();
                    }
                }
                "summary" if !closing => {
                    let to = rest.find("</summary>").unwrap_or(rest.len());
                    if let Some(&w) = self.open.last()
                        && let Wrap::Spoiler(name) = &mut self.doc.wraps[w as usize]
                    {
                        *name = plain(&rest[..to]);
                    }
                    rest = rest.get(to + 10..).unwrap_or("");
                }
                "br" => self.put("\n", 0, at),
                "img" => {
                    if let Some(url) = attribute(tag, "src") {
                        self.image(url, attribute(tag, "alt").unwrap_or(""), at);
                    }
                }
                _ if !name.is_empty() && TAGS.contains(&format!(" {name} ")) => {}
                _ => self.put(tag, 0, at),
            }
        }
    }
}

fn attribute<'a>(tag: &'a str, name: &str) -> Option<&'a str> {
    let at = tag.find(&format!(" {name}="))? + name.len() + 2;
    let rest = &tag[at..];
    match rest.chars().next()? {
        q @ ('"' | '\'') => rest[1..].split(q).next(),
        _ => rest.split([' ', '>', '/']).next(),
    }
}

fn plain(s: &str) -> String {
    let mut out = String::new();
    let mut tag = false;
    for c in s.chars() {
        match c {
            '<' => tag = true,
            '>' if tag => tag = false,
            _ if !tag => out.push(c),
            _ => {}
        }
    }
    out.split_whitespace().collect::<Vec<_>>().join(" ")
}

/// Addresses that stand in the text without any marks.
fn addresses(text: &str, spans: &mut Vec<Span>, links: &mut Vec<String>) {
    let mut from = 0;
    while let Some(at) = text[from..].find("://").map(|i| i + from) {
        from = at + 3;
        let start = ["https", "http"].iter().find(|s| text[..at].ends_with(**s)).map(|s| at - s.len());
        let Some(start) = start.filter(|s| !text[..*s].ends_with(char::is_alphanumeric)) else { continue };
        let mut url = text[start..].split(|c: char| c.is_whitespace() || "<>\"`|«»".contains(c)).next().unwrap_or("");
        while let Some(c) = url.chars().last() {
            let pair = matches!(c, ')' | ']') && url.matches(if c == ')' { '(' } else { '[' }).count() >= url.matches(c).count();
            if pair || !".,;:!?'*_~)]}…".contains(c) {
                break;
            }
            url = &url[..url.len() - c.len_utf8()];
        }
        let to = start + url.len();
        if to <= at + 3 {
            continue;
        }
        from = to;
        let (a, b) = (start as u32, to as u32);
        if spans.iter().any(|s| s.from < b && s.to > a && (s.link > 0 || s.style & CODE != 0)) {
            continue;
        }
        links.push(url.to_string());
        let link = links.len() as u32;
        let mut out = Vec::with_capacity(spans.len() + 2);
        let mut done = a;
        for s in spans.drain(..) {
            if s.to <= a || s.from >= b {
                if s.from >= b && done < b {
                    out.push(Span { from: done, to: b, style: 0, link });
                    done = b;
                }
                out.push(s);
                continue;
            }
            if s.from < a {
                out.push(Span { to: a, ..s.clone() });
            }
            let (f, t) = (s.from.max(a), s.to.min(b));
            if done < f {
                out.push(Span { from: done, to: f, style: 0, link });
            }
            out.push(Span { from: f, to: t, style: s.style, link });
            done = t;
            if s.to > b {
                out.push(Span { from: b, ..s });
            }
        }
        if done < b {
            out.push(Span { from: done, to: b, style: 0, link });
        }
        debug_assert!(out.is_sorted_by_key(|s| s.from));
        *spans = out;
    }
}

pub fn parse(source: &str) -> Document {
    read(source, Options::ENABLE_YAML_STYLE_METADATA_BLOCKS)
}

/// Only what a list of documents needs: the title and the addresses of the links. A heading below the first level is a
/// title if the document begins with it.
pub fn skim(source: &str) -> (String, Vec<String>) {
    let (mut title, mut links) = (String::new(), vec![]);
    let (mut inside, mut begun) = (false, false);
    for event in Parser::new_ext(source, OPTIONS | Options::ENABLE_YAML_STYLE_METADATA_BLOCKS) {
        match event {
            Event::Start(Tag::Heading { level, .. }) => {
                inside = title.is_empty() && (level as u8 == 1 || !begun);
                begun = true;
            }
            Event::End(TagEnd::Heading(_)) => inside = false,
            Event::Start(Tag::Link { dest_url, .. }) if !dest_url.starts_with('#') => links.push(dest_url.to_string()),
            Event::Start(tag) => begun |= !matches!(tag, Tag::MetadataBlock(_)),
            Event::Text(s) | Event::Code(s) if inside => title.push_str(&s),
            Event::SoftBreak | Event::HardBreak if inside => title.push(' '),
            _ => {}
        }
    }
    (title.replace('\n', " ").trim().chars().take(120).collect(), links)
}

const OPTIONS: Options = Options::ENABLE_TABLES
    .union(Options::ENABLE_FOOTNOTES)
    .union(Options::ENABLE_STRIKETHROUGH)
    .union(Options::ENABLE_TASKLISTS)
    .union(Options::ENABLE_GFM);

/// An answer in the chat has no data in front of it, a line `---` is only a line.
pub fn part(source: &str) -> Document {
    read(source, Options::empty())
}

fn read(source: &str, more: Options) -> Document {
    let mut b = Build {
        doc: Document::default(),
        starts: std::iter::once(0).chain(source.bytes().enumerate().filter(|(_, c)| *c == b'\n').map(|(i, _)| i + 1)).collect(),
        open: vec![],
        marks: vec![],
        now: None,
        tight: false,
        text: String::new(),
        spans: vec![],
        style: vec![],
        section: NONE,
        names: HashMap::new(),
        source,
    };
    let mut lists: Vec<Option<u64>> = vec![];
    let mut cell = 0;
    let mut image = 0;
    let mut html = String::new();
    for (event, range) in Parser::new_ext(source, OPTIONS | more).into_offset_iter() {
        let (at, to) = (range.start, range.end);
        match event {
            Event::Start(tag) => match tag {
                Tag::Paragraph => b.begin(Kind::Text, at),
                Tag::HtmlBlock => {
                    b.begin(Kind::Text, at);
                    html.clear();
                }
                Tag::Heading { level, .. } => b.begin(Kind::Head(level as u8), at),
                Tag::BlockQuote(kind) => b.container(
                    match kind {
                        None => Wrap::Quote,
                        Some(BlockQuoteKind::Note) => Wrap::Alert(0),
                        Some(BlockQuoteKind::Tip) => Wrap::Alert(1),
                        Some(BlockQuoteKind::Important) => Wrap::Alert(2),
                        Some(BlockQuoteKind::Warning) => Wrap::Alert(3),
                        Some(BlockQuoteKind::Caution) => Wrap::Alert(4),
                    },
                    at,
                ),
                Tag::CodeBlock(kind) => {
                    let lang = match &kind {
                        CodeBlockKind::Fenced(l) => l.split([' ', ',', '{', '\t']).next().unwrap_or(""),
                        CodeBlockKind::Indented => "",
                    };
                    let kind = match lang.to_ascii_lowercase().as_str() {
                        "mermaid" => Kind::Diagram,
                        "wireframe" => Kind::Wire,
                        _ => Kind::Code(lang.to_string()),
                    };
                    b.begin(kind, at);
                }
                Tag::List(first) => {
                    lists.push(first);
                    b.container(Wrap::List(first), at);
                }
                Tag::Item => {
                    let number = lists.last_mut().and_then(|n| n.as_mut()).map(|n| {
                        *n += 1;
                        *n - 1
                    });
                    b.container(Wrap::Item { number, task: None }, at);
                }
                Tag::FootnoteDefinition(name) => b.container(Wrap::Foot(name.to_string()), at),
                Tag::Table(columns) => b.begin(Kind::Table { columns: columns.iter().map(|a| *a as u8).collect(), cells: vec![] }, at),
                Tag::TableCell => cell = b.text.len() as u32,
                Tag::Emphasis => b.styled(ITALIC, None),
                Tag::Strong => b.styled(BOLD, None),
                Tag::Strikethrough => b.styled(STRIKE, None),
                Tag::Link { dest_url, .. } => b.styled(0, Some(&dest_url)),
                Tag::Image { dest_url, .. } => {
                    b.styled(IMAGE, Some(&dest_url));
                    image = b.text.len();
                }
                Tag::MetadataBlock(_) => b.begin(Kind::Front, at),
                _ => {}
            },
            Event::End(tag) => match tag {
                TagEnd::Paragraph | TagEnd::Heading(_) | TagEnd::CodeBlock | TagEnd::Table | TagEnd::MetadataBlock(_) => b.end(to),
                TagEnd::HtmlBlock => {
                    b.raw(&std::mem::take(&mut html), at, false);
                    b.end(to);
                }
                TagEnd::Item => {
                    // An item without any text still is an item.
                    if b.now.is_none() && !b.doc.blocks.last().is_some_and(|l| l.inside.contains(&b.open[*b.marks.last().unwrap_or(&0)])) {
                        b.begin(Kind::Text, at);
                        b.tight = true;
                    }
                    b.close(to);
                }
                TagEnd::BlockQuote(_) | TagEnd::FootnoteDefinition => b.close(to),
                TagEnd::List(_) => {
                    lists.pop();
                    b.close(to);
                }
                TagEnd::TableCell => {
                    let end = b.text.len() as u32;
                    if let Some((Kind::Table { cells, .. }, _)) = &mut b.now {
                        cells.push(cell..end);
                    }
                    b.text.push('\n');
                }
                TagEnd::Image => {
                    if b.text.len() == image
                        && let Some(&(_, link)) = b.style.last()
                    {
                        let url = b.doc.links[link as usize - 1].clone();
                        b.put(url.rsplit(['/', '\\']).next().unwrap_or(&url), 0, at);
                    }
                    b.style.pop();
                }
                TagEnd::Emphasis | TagEnd::Strong | TagEnd::Strikethrough | TagEnd::Link => {
                    b.style.pop();
                }
                _ => {}
            },
            Event::Text(s) => b.put(&s, 0, at),
            Event::Code(s) => b.put(&s, CODE, at),
            Event::InlineHtml(s) => b.raw(&s, at, true),
            Event::Html(s) => html.push_str(&s),
            Event::SoftBreak => b.put(" ", 0, at),
            Event::HardBreak => b.put("\n", 0, at),
            Event::Rule => {
                b.begin(Kind::Rule, at);
                b.end(to);
            }
            Event::FootnoteReference(name) => {
                b.styled(0, Some(&format!("#fn-{name}")));
                b.put(&format!("[{name}]"), 0, at);
                b.style.pop();
            }
            Event::TaskListMarker(on) => {
                if let Some(&w) = b.open.last()
                    && let Wrap::Item { task, .. } = &mut b.doc.wraps[w as usize]
                {
                    *task = Some(on);
                }
            }
            _ => {}
        }
    }
    b.end(source.len());
    b.doc
}

/// Where words stand in a text, whatever the case of their letters. `wanted` is in small letters.
pub fn find(text: &str, wanted: &str) -> Vec<Range<u32>> {
    let mut out = vec![];
    let Some(first) = wanted.chars().next() else { return out };
    let mut skip = 0;
    for (i, c) in text.char_indices() {
        if i < skip || !c.to_lowercase().next().is_some_and(|c| c == first) {
            continue;
        }
        let mut rest = text[i..].char_indices().peekable();
        let mut left = wanted.chars();
        let mut same = true;
        let mut w = left.next();
        while let Some(wanted) = w {
            let Some((_, c)) = rest.next() else {
                same = false;
                break;
            };
            let mut low = c.to_lowercase();
            if low.next() != Some(wanted) || !low.all(|c| left.next() == Some(c)) {
                same = false;
                break;
            }
            w = left.next();
        }
        if same {
            let end = rest.peek().map_or(text.len(), |(k, _)| i + k);
            out.push(i as u32..end as u32);
            skip = end;
        }
    }
    out
}
