//! What the user reads. The English text is the key, whoever owns the reader can give another language.
use std::fmt::Display;

/// Gives the text in the language of the user, or the key itself. One function for the whole time that reads the
/// dictionary of the moment: the thread of the page keeps it.
pub type Tr = fn(&'static str) -> &'static str;

include!(concat!(env!("OUT_DIR"), "/page_words.rs"));

/// Puts values into `{}` in their order, or into `{0}` and `{1}`. Forms for a number stand between `|`, the first value
/// chooses: two are for one and many, three follow the rule of the Slavic languages.
pub fn fill(text: &str, values: &[&dyn Display]) -> String {
    let values: Vec<String> = values.iter().map(|v| v.to_string()).collect();
    let mut rest = match values.first().and_then(|v| v.parse::<u64>().ok()) {
        Some(n) => {
            let forms: Vec<&str> = text.split('|').collect();
            let few = (2..=4).contains(&(n % 10)) && !(12..=14).contains(&(n % 100));
            forms[match forms.len() {
                1 => 0,
                2 => (n != 1) as usize,
                _ if n % 10 == 1 && n % 100 != 11 => 0,
                _ => if few { 1 } else { 2 },
            }]
        }
        None => text,
    };
    let (mut out, mut next) = (String::with_capacity(text.len()), 0);
    while let Some((before, after)) = rest.split_once('{') {
        let Some((name, after)) = after.split_once('}') else { break };
        out.push_str(before);
        let at = if name.is_empty() { next } else { name.parse().unwrap_or(usize::MAX) };
        next += name.is_empty() as usize;
        match values.get(at) {
            Some(value) => out.push_str(value),
            None => out.extend(["{", name, "}"]),
        }
        rest = after;
    }
    out + rest
}
