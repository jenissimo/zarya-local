//! The words of the interface. The source has them in English, `lang/ru.json` in Russian. A file like that for any other
//! language, or a better word, goes to ~/.zarya/lang.
use crate::state;
use serde_json::{Map, Value};
use std::collections::HashMap;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{OnceLock, RwLock};

static HOMES: OnceLock<Vec<PathBuf>> = OnceLock::new();
/// Goes up with every new dictionary.
static ROUND: AtomicU64 = AtomicU64::new(0);
static WORDS: RwLock<Option<(String, Map<String, Value>)>> = RwLock::new(None);

/// A text in the language of the user. The places `{}` or `{1}` take the values. If the first value is a number, forms like
/// "{} file|{} files" are for one and many.
macro_rules! tr {
    ($text:literal) => { $crate::tr::word($text) };
    ($text:literal, $($value:expr),+ $(,)?) => { $crate::tr::fill($text, &[$((&$value as &dyn std::fmt::Display).to_string()),+]) };
}

/// Takes the language that the user has chosen. The folders are those that have a `lang`. Returns what is wrong.
pub fn open(homes: Vec<PathBuf>) -> Option<String> {
    let _ = HOMES.set(homes);
    let chosen = std::env::var("ZARYA_LANG").ok().or(state::setting("lang").as_str().map(String::from));
    speak(&chosen.unwrap_or("en".into()))
}

fn files() -> impl Iterator<Item = PathBuf> {
    let dirs = HOMES.get().into_iter().flatten().flat_map(|home| std::fs::read_dir(home.join("lang")));
    dirs.flatten().flatten().map(|entry| entry.path()).filter(|path| path.extension().is_some_and(|x| x == "json"))
}

/// Reads the words of this language. The files of the user go over ours.
pub fn speak(code: &str) -> Option<String> {
    let (mut all, mut trouble) = (Map::new(), None);
    for path in files().filter(|path| path.file_stem().is_some_and(|name| name == code)) {
        match std::fs::read(&path).map_err(|why| why.to_string()).and_then(|text| serde_json::from_slice(&text).map_err(|why| why.to_string())) {
            Ok(more) => all.extend::<Map<String, Value>>(more),
            Err(why) => trouble = Some(format!("{}: {why}", path.display())),
        }
    }
    *WORDS.write().unwrap() = Some((code.into(), all));
    ROUND.fetch_add(1, Ordering::SeqCst);
    trouble
}

pub fn now() -> String {
    WORDS.read().unwrap().as_ref().map(|(code, _)| code.clone()).unwrap_or_default()
}

/// Every language there is, with what it calls itself: the word for "English" in its file.
pub fn all() -> Vec<(String, String)> {
    let mut all = vec![("en".to_string(), "English".to_string())];
    for path in files() {
        let code = path.file_stem().unwrap_or_default().to_string_lossy().into_owned();
        let own = std::fs::read(&path).ok().and_then(|text| Some(serde_json::from_slice::<Value>(&text).ok()?["English"].as_str()?.to_string()));
        if !all.iter().any(|(known, _)| *known == code) {
            all.push((code.clone(), own.unwrap_or(code)));
        }
    }
    all
}

pub fn word(text: &str) -> String {
    let words = WORDS.read().unwrap();
    words.as_ref().and_then(|(_, all)| all.get(text)?.as_str()).unwrap_or(text).to_string()
}

/// The same for those who want to keep it. Every word stays in memory, once for each dictionary.
pub fn lasting(text: &'static str) -> &'static str {
    static KEPT: RwLock<(u64, Option<HashMap<&'static str, &'static str>>)> = RwLock::new((0, None));
    let round = ROUND.load(Ordering::SeqCst);
    if let (r, Some(all)) = &*KEPT.read().unwrap() && *r == round && let Some(word) = all.get(text) {
        return word;
    }
    let new = word(text);
    let new = if new == text { text } else { Box::leak(new.into_boxed_str()) };
    let mut kept = KEPT.write().unwrap();
    if kept.0 != round || kept.1.is_none() {
        *kept = (round, Some(HashMap::new()));
    }
    kept.1.as_mut().unwrap().insert(text, new);
    new
}

pub fn fill(text: &str, values: &[String]) -> String {
    let whole = word(text);
    let forms: Vec<&str> = whole.split('|').collect();
    let form = match values.first().and_then(|value| value.parse().ok()) {
        Some(n) if forms.len() > 1 => forms[plural(n, forms.len())],
        _ => &whole,
    };
    let (mut out, mut rest, mut next) = (String::new(), form, 0);
    while let Some((before, after)) = rest.split_once('{') {
        out += before;
        let Some((place, after)) = after.split_once('}') else { return out + "{" + after };
        let i = if place.is_empty() { next += 1; Ok(next - 1) } else { place.parse::<usize>() };
        match i.ok().and_then(|i| values.get(i)) {
            Some(value) => out += value,
            None => out += &format!("{{{place}}}"),
        }
        rest = after;
    }
    out + rest
}

/// Two forms are one and many, three are 1, 2 and 5 of the Slavic languages.
fn plural(n: u64, forms: usize) -> usize {
    match (n % 10, n % 100) {
        _ if forms == 2 => (n != 1) as usize,
        (1, end) if end != 11 => 0,
        (2..=4, end) if !(12..=14).contains(&end) => 1,
        _ => forms - 1,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fills_places() {
        assert_eq!(tr!("{} file|{} files", 1), "1 file");
        assert_eq!(tr!("{} file, {}|{} files, {}", 21, "a {} b"), "21 files, a {} b");
        assert_eq!(tr!("{1} before {0}, {5}", "a", "b"), "b before a, {5}");
        assert_eq!([1, 2, 5, 11, 12, 21, 104, 111].map(|n| plural(n, 3)), [0, 1, 2, 2, 2, 0, 1, 2]);
    }
}
