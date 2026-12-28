//! The list that completes what is being typed: commands after `/`, files after `@`.
use crate::chat::Theme;
use crate::screen::Style;

const ROWS: usize = 8;

#[derive(Clone)]
pub struct Item {
    pub name: String,
    pub about: String,
    /// Makes no sense without words after it.
    pub more: bool,
}

pub struct Menu {
    pub items: Vec<Item>,
    pub at: usize,
    /// What it completes, and where that begins.
    pub word: String,
    pub from: usize,
}

/// The smaller the better, nothing if it does not fit. Both in lower case.
fn rank(text: &str, query: &str) -> Option<usize> {
    if let Some(at) = text.find(query) {
        let word = at == 0 || !text[..at].ends_with(char::is_alphanumeric);
        return Some(if at == 0 { 0 } else if word { 1000 } else { 2000 });
    }
    let (mut wanted, mut spread) = (query.chars().peekable(), 0);
    for ch in text.chars() {
        if wanted.next_if_eq(&ch).is_none() {
            spread += 1;
        }
        if wanted.peek().is_none() {
            return Some(3000 + spread);
        }
    }
    None
}

impl Menu {
    pub fn commands(known: &[Item], word: String) -> Option<Menu> {
        let query = word[1..].to_lowercase();
        let mut fits: Vec<(usize, &Item)> = known.iter().filter_map(|item| Some((rank(&item.name.to_lowercase(), &query)?, item))).collect();
        fits.sort_by_key(|(rank, _)| *rank);
        let items: Vec<Item> = fits.into_iter().map(|(_, item)| Item { name: format!("/{}", item.name), ..item.clone() }).collect();
        (!items.is_empty()).then_some(Menu { items, at: 0, word, from: 0 })
    }

    /// `known` has every path as it is and in lower case.
    pub fn files(known: &[(String, String)], word: String, from: usize) -> Option<Menu> {
        let query = word[1..].trim_start_matches('"').to_lowercase();
        let mut fits: Vec<(usize, usize, &str)> = known.iter().filter(|(_, low)| *low != query).filter_map(|(path, low)| {
            let name = &low[low.trim_end_matches('/').rfind('/').map_or(0, |at| at + 1)..];
            // A hit in the name of the file counts more than one in its folders.
            let rank = rank(name, &query).filter(|rank| *rank < 3000).or_else(|| Some(rank(low, &query)? + 2500))?;
            Some((rank, path.len(), &path[..]))
        }).collect();
        let most = (ROWS * 4).min(fits.len());
        if most < fits.len() {
            fits.select_nth_unstable(most);
            fits.truncate(most);
        }
        fits.sort_unstable();
        let items: Vec<Item> = fits.into_iter().map(|(_, _, path)| Item { name: path.into(), about: String::new(), more: false }).collect();
        (!items.is_empty()).then_some(Menu { items, at: 0, word, from })
    }

    pub fn step(&mut self, down: bool) {
        let n = self.items.len();
        self.at = (self.at + if down { 1 } else { n - 1 }) % n;
    }

    pub fn rows(&self, w: usize, theme: &Theme) -> Vec<Vec<(char, Style)>> {
        let start = (self.at + 1).saturating_sub(ROWS);
        let shown = &self.items[start..self.items.len().min(start + ROWS)];
        let wide = shown.iter().map(|item| item.name.chars().count()).max().unwrap_or(0);
        shown.iter().enumerate().map(|(i, item)| {
            let here = start + i == self.at;
            let name = Style::new(if here { theme.head } else { theme.text });
            let mut row: Vec<(char, Style)> = format!(" {} ", if here { '▸' } else { ' ' }).chars().map(|ch| (ch, Style::new(theme.accent))).collect();
            row.extend(item.name.chars().map(|ch| (ch, if here { name.bold() } else { name })));
            if !item.about.is_empty() {
                row.extend(format!("{}{}", " ".repeat(wide - item.name.chars().count() + 3), item.about).chars().map(|ch| (ch, Style::new(theme.dim))));
            }
            row.truncate(w.saturating_sub(1));
            row
        }).collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn finds_the_likely_one() {
        let known: Vec<(String, String)> = ["src/main.rs", "src/term.rs", "doc/Terminal.md", "tests/", "a/long/path/to/term"].iter().map(|p| (p.to_string(), p.to_lowercase())).collect();
        let first = |word: &str| Menu::files(&known, word.into(), 0).map(|menu| menu.items[0].name.clone());
        assert_eq!(first("@term").unwrap(), "src/term.rs");
        assert_eq!(first("@terminal").unwrap(), "doc/Terminal.md");
        assert_eq!(first("@src/m").unwrap(), "src/main.rs");
        assert_eq!(first("@smn").unwrap(), "src/main.rs");
        assert_eq!(first("@zzz"), None);
        assert_eq!(first("@tests/"), None);
        let items: Vec<Item> = ["model", "compact", "resume"].iter().map(|name| Item { name: name.to_string(), about: String::new(), more: false }).collect();
        assert_eq!(Menu::commands(&items, "/m".into()).unwrap().items.iter().map(|item| &item.name[..]).collect::<Vec<_>>(), ["/model", "/compact", "/resume"]);
    }
}
