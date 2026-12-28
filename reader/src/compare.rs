//! What became of each block when the file changed, and which words of it.
use crate::doc::*;
use std::collections::HashMap;
use std::hash::{DefaultHasher, Hash, Hasher};
use std::ops::Range;

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Fit {
    Same(u32),
    /// Another text in the place of this old block.
    Near(u32),
    New,
}

/// Pairs that are compared word by word. More of them would take longer than a reader wants to wait.
const PAIRS: usize = 60_000;

fn hash(value: impl Hash) -> u64 {
    let mut h = DefaultHasher::new();
    value.hash(&mut h);
    h.finish()
}

/// Everything of a block that a reader sees.
pub fn print(doc: &Document, n: usize) -> u64 {
    let b = &doc.blocks[n];
    let spans: Vec<_> = b.spans.iter().map(|s| (s.from, s.to, s.style, if s.link > 0 { doc.links[s.link as usize - 1].as_str() } else { "" })).collect();
    let kind = match &b.kind {
        Kind::Head(l) => *l as u64,
        Kind::Code(lang) => hash(lang),
        other => 100 + hash(std::mem::discriminant(other)) % 1000,
    };
    hash((kind, &b.text, spans, doc.task(n)))
}

fn bag(text: &str) -> Vec<u32> {
    let mut out: Vec<u32> = text.split(|c: char| !c.is_alphanumeric()).filter(|w| !w.is_empty()).map(|w| hash(w) as u32).collect();
    out.sort_unstable();
    out
}

/// 0 for nothing in common, 1 for the same words.
fn alike(a: &[u32], b: &[u32]) -> f32 {
    let (mut i, mut k, mut both) = (0, 0, 0);
    while i < a.len() && k < b.len() {
        match a[i].cmp(&b[k]) {
            std::cmp::Ordering::Less => i += 1,
            std::cmp::Ordering::Greater => k += 1,
            _ => (i, k, both) = (i + 1, k + 1, both + 1),
        }
    }
    2.0 * both as f32 / (a.len() + b.len()).max(1) as f32
}

/// For each block of the new document its old one. The order stays, so a moved block is a lost and a new one.
pub fn compare(old: &Document, new: &Document) -> Vec<Fit> {
    let a: Vec<u64> = (0..old.blocks.len()).map(|n| print(old, n)).collect();
    let b: Vec<u64> = (0..new.blocks.len()).map(|n| print(new, n)).collect();
    let head = a.iter().zip(&b).take_while(|(x, y)| x == y).count();
    let tail = a[head..].iter().rev().zip(b[head..].iter().rev()).take_while(|(x, y)| x == y).count();
    let (rows, cols) = (a.len() - head - tail, b.len() - head - tail);
    let mut out: Vec<Fit> = (0..b.len()).map(|n| if n < head { Fit::Same(n as u32) } else { Fit::Same((n + a.len()).wrapping_sub(b.len()) as u32) }).collect();
    out[head..head + cols].fill(Fit::New);

    if rows * cols <= 40 * PAIRS {
        let bags = |doc: &Document, n: usize| -> Vec<Vec<u32>> { if rows * cols <= PAIRS { doc.blocks[head..head + n].iter().map(|b| bag(&b.text)).collect() } else { vec![] } };
        let (left, right) = (bags(old, rows), bags(new, cols));
        let kinds = |i: usize, k: usize| std::mem::discriminant(&old.blocks[head + i].kind) == std::mem::discriminant(&new.blocks[head + k].kind);
        let worth = |i: usize, k: usize| {
            if a[head + i] == b[head + k] {
                2.0
            } else if left.is_empty() || !kinds(i, k) {
                0.0
            } else {
                Some(alike(&left[i], &right[k])).filter(|w| *w > 0.35).unwrap_or(0.0)
            }
        };
        // The best sum over all pairs in order, from the end to the beginning.
        let wide = cols + 1;
        let mut best = vec![0f32; (rows + 1) * wide];
        let mut pair = vec![0f32; rows * cols];
        for i in (0..rows).rev() {
            for k in (0..cols).rev() {
                let w = worth(i, k);
                pair[i * cols + k] = w;
                let with = if w > 0.0 { w + best[(i + 1) * wide + k + 1] } else { 0.0 };
                best[i * wide + k] = with.max(best[(i + 1) * wide + k]).max(best[i * wide + k + 1]);
            }
        }
        let (mut i, mut k) = (0, 0);
        while i < rows && k < cols {
            let w = pair[i * cols + k];
            if w > 0.0 && best[i * wide + k] == w + best[(i + 1) * wide + k + 1] {
                out[head + k] = if w == 2.0 { Fit::Same((head + i) as u32) } else { Fit::Near((head + i) as u32) };
                (i, k) = (i + 1, k + 1);
            } else if best[(i + 1) * wide + k] >= best[i * wide + k + 1] {
                i += 1;
            } else {
                k += 1;
            }
        }
        // What is left between two pairs stands for each other, if it is of the same kind.
        let (mut i, mut k) = (0, 0);
        while k < cols {
            let end = (k..cols).find(|k| out[head + k] != Fit::New).unwrap_or(cols);
            let until = match out.get(head + end) {
                Some(Fit::Same(o) | Fit::Near(o)) if end < cols => *o as usize - head,
                _ => rows,
            };
            while k < end && i < until {
                if kinds(i, k) {
                    out[head + k] = Fit::Near((head + i) as u32);
                    (i, k) = (i + 1, k + 1);
                } else if until - i > end - k {
                    i += 1;
                } else {
                    k += 1;
                }
            }
            (i, k) = (until + 1, end + 1);
        }
    } else {
        let mut places: HashMap<u64, Vec<u32>> = HashMap::new();
        for i in (head..head + rows).rev() {
            places.entry(a[i]).or_default().push(i as u32);
        }
        let mut from = head as u32;
        for k in head..head + cols {
            if let Some(i) = places.get(&b[k]).and_then(|p| p.iter().rev().find(|i| **i >= from)) {
                out[k] = Fit::Same(*i);
                from = i + 1;
            }
        }
    }
    out
}

/// The old block that a text from another day was, by its words and its line.
pub fn locate(doc: &Document, text: &str, line: u32) -> Option<(usize, bool)> {
    let far = |n: &usize| doc.blocks[*n].lines.start.abs_diff(line);
    if let Some(n) = (0..doc.blocks.len()).filter(|n| doc.blocks[*n].text == text).min_by_key(far) {
        return Some((n, true));
    }
    let wanted = bag(text);
    let near = (0..doc.blocks.len()).map(|n| (n, alike(&wanted, &bag(&doc.blocks[n].text)))).max_by(|x, y| x.1.total_cmp(&y.1))?;
    if near.1 > 0.35 { Some((near.0, false)) } else { (0..doc.blocks.len()).min_by_key(far).map(|n| (n, false)) }
}

fn words(text: &str) -> Vec<Range<u32>> {
    let mut out: Vec<Range<u32>> = vec![];
    let mut inside = false;
    for (i, c) in text.char_indices() {
        let (from, to) = (i as u32, (i + c.len_utf8()) as u32);
        let letter = c.is_alphanumeric() || c == '_';
        match out.last_mut() {
            Some(last) if letter && inside => last.end = to,
            _ if !c.is_whitespace() => out.push(from..to),
            _ => {}
        }
        inside = letter;
    }
    out
}

#[derive(Default, Debug, PartialEq)]
pub struct Words {
    pub gone: Vec<Range<u32>>,
    pub added: Vec<Range<u32>>,
    /// Enough is common to see the change word by word.
    pub readable: bool,
}

pub fn difference(old: &str, new: &str) -> Words {
    let (a, b) = (words(old), words(new));
    let same = |i: usize, k: usize| old[a[i].start as usize..a[i].end as usize] == new[b[k].start as usize..b[k].end as usize];
    let most = a.len().min(b.len());
    let head = (0..most).take_while(|&i| same(i, i)).count();
    let tail = (0..most - head).take_while(|&i| same(a.len() - 1 - i, b.len() - 1 - i)).count();
    let (rows, cols) = (a.len() - head - tail, b.len() - head - tail);
    let (mut keep_a, mut keep_b) = (vec![false; rows], vec![false; cols]);
    let mut common = head + tail;
    if rows * cols <= 1_000_000 {
        let wide = cols + 1;
        let mut best = vec![0u16; (rows + 1) * wide];
        for i in (0..rows).rev() {
            for k in (0..cols).rev() {
                best[i * wide + k] = if same(head + i, head + k) { 1 + best[(i + 1) * wide + k + 1] } else { best[(i + 1) * wide + k].max(best[i * wide + k + 1]) };
            }
        }
        let (mut i, mut k) = (0, 0);
        while i < rows && k < cols {
            if same(head + i, head + k) {
                (keep_a[i], keep_b[k]) = (true, true);
                (i, k, common) = (i + 1, k + 1, common + 1);
            } else if best[(i + 1) * wide + k] >= best[i * wide + k + 1] {
                i += 1;
            } else {
                k += 1;
            }
        }
    }
    let ranges = |text: &str, all: &[Range<u32>], keep: &[bool]| {
        let mut out: Vec<Range<u32>> = vec![];
        for (w, _) in all[head..].iter().zip(keep).filter(|(_, k)| !**k) {
            match out.last_mut() {
                Some(last) if text[last.end as usize..w.start as usize].trim().is_empty() => last.end = w.end,
                _ => out.push(w.clone()),
            }
        }
        out
    };
    Words { gone: ranges(old, &a, &keep_a), added: ranges(new, &b, &keep_b), readable: common * 5 >= a.len().max(b.len()) * 2 }
}

/// Where a marked place is now, and whether its words are still there.
pub fn refit(old: &str, new: &str, from: u32, to: u32, quote: &str) -> (u32, u32, bool) {
    if from == to {
        return (0, 0, true);
    }
    let head = old.char_indices().zip(new.chars()).take_while(|((_, x), y)| x == y).last().map_or(0, |((i, c), _)| i + c.len_utf8());
    let room = old.len().min(new.len()) - head;
    let tail: usize = old.chars().rev().zip(new.chars().rev()).take_while(|(x, y)| x == y).map(|(c, _)| c.len_utf8()).scan(0, |sum, n| { *sum += n; (*sum <= room).then_some(n) }).sum();
    let (from, to) = (from as usize, to as usize);
    let start = if from <= head { from } else { (from + new.len()).saturating_sub(old.len()).max(head) };
    if let Some(at) = new.match_indices(quote).map(|(i, _)| i).min_by_key(|i| i.abs_diff(start)) {
        return (at as u32, (at + quote.len()) as u32, true);
    }
    // The words are gone. What stands between the unchanged ends is in their place.
    let shift = |at: usize| at + new.len() - old.len();
    let start = if from <= head { from } else if from + tail >= old.len() { shift(from) } else { head };
    let end = if to + tail >= old.len() { shift(to) } else if to <= head { to } else { new.len() - tail };
    (start as u32, end.max(start) as u32, false)
}