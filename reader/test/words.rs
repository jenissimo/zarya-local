//! Every word that the user reads goes through one lookup, and the layout measures what comes back.
mod help;
use help::*;
use reader::inner::PAGE_WORDS;
use reader::*;
use std::collections::{BTreeSet, HashMap};
use std::sync::Mutex;

const DOC: &str = include_str!("sample.md");

fn sources() -> Vec<(String, String)> {
    let mut out = vec![];
    for folder in ["src", "page"] {
        for file in std::fs::read_dir(folder).unwrap() {
            let path = file.unwrap().path();
            out.push((path.display().to_string(), std::fs::read_to_string(&path).unwrap().replace("\r\n", "\n")));
        }
    }
    out
}

/// The keys as they stand in the code.
fn keys() -> BTreeSet<String> {
    let mut all: BTreeSet<String> = PAGE_WORDS.iter().map(|k| k.to_string()).collect();
    for (_, text) in sources().iter().filter(|f| f.0.ends_with(".rs")) {
        for call in ["look.t(\"", "look.put(\"", ".tr)(\""] {
            all.extend(text.match_indices(call).map(|(at, _)| text[at + call.len()..].split('"').next().unwrap().to_string()));
        }
    }
    all
}

fn holes(text: &str) -> Vec<usize> {
    let mut next = 0;
    let mut out: Vec<usize> = text.split('{').skip(1).map(|p| p.split('}').next().unwrap().parse().unwrap_or_else(|_| { next += 1; next - 1 })).collect();
    out.sort();
    out
}

#[test]
fn every_key_has_its_russian_words() {
    let ru: HashMap<String, String> = serde_json::from_str(include_str!("ru.json")).unwrap();
    let keys = keys();
    println!("{} keys", keys.len());
    let missing: Vec<_> = keys.iter().filter(|k| !ru.contains_key(*k)).collect();
    let unused: Vec<_> = ru.keys().filter(|k| !keys.contains(*k)).collect();
    assert!(missing.is_empty() && unused.is_empty(), "missing {missing:#?} unused {unused:#?}");
    for (key, text) in &ru {
        let (from, to): (Vec<_>, Vec<_>) = (key.split('|').collect(), text.split('|').collect());
        assert_eq!((from.len() == 2, from.len() < 3), (to.len() == 3, true), "{key}");
        assert!(from.iter().chain(&to).all(|form| holes(form) == holes(from[0])), "{key}");
    }
}

#[test]
fn no_other_russian_in_the_program() {
    for (name, text) in sources() {
        for line in text.lines().filter(|l| l.chars().any(|c| ('А'..='я').contains(&c))) {
            // The keyboard, and the comments of the wireframe plugin of gloss.
            let fine = line.contains("йцукен") || line.contains("'с') if key.ctrl") || name.contains("wireframe");
            assert!(fine, "{name}: {line}");
        }
    }
}

#[test]
fn numbers_choose_a_form() {
    let ru = "{} заметка|{} заметки|{} заметок";
    let of = |n: usize| fill(ru, &[&n]);
    assert_eq!([0, 1, 2, 5, 11, 12, 14, 21, 22, 25, 101, 111, 112].map(of).join(", "), "0 заметок, 1 заметка, 2 заметки, 5 заметок, 11 заметок, 12 заметок, 14 заметок, 21 заметка, 22 заметки, 25 заметок, 101 заметка, 111 заметок, 112 заметок");
    assert_eq!([0, 1, 2].map(|n| fill("{} note|{} notes", &[&n])).join(", "), "0 notes, 1 note, 2 notes");
    assert_eq!(fill("{1} before {0}, {2} {x}", &[&"a", &"b"]), "b before a, {2} {x}");
    assert_eq!(fill("{} is {}", &[&"{1}|{0}", &2]), "{1}|{0} is 2");
}

/// Goes through everything that has words of its own.
fn tour(look: Look, size: (usize, usize)) -> String {
    let mut d = Desk::empty(&[("a.md", DOC), ("b.md", "# Other\n\nText.\n"), ("c.md", "one\n\ntwo\n\n<details>\n\nin it\n\n</details>\n\n> [!TIP]\n> tip\n")], size);
    d.reader.look(look);
    let mut all = String::new();
    d.reader.open(&["a.md".into(), "b.md".into(), "c.md".into()], true).unwrap();
    d.draw();
    assert!(d.reader.remark("Первый", "Which one?", &["This".into(), "That".into()]));
    let mut shot = |d: &mut Desk, keys: &str| {
        d.keys(keys);
        all += &d.screen();
    };
    for keys in ["", "?", "<esc>", "n", "g", "u", "/zzz", "<esc>", "/раздел", "<enter>", "n", "<esc>", "v", "<right>", "<shift+right>", "<esc>", "wAll<esc>", "o", "x", "<back>", "n", "<enter>One<enter>", "<down><enter>Two<enter>"] {
        shot(&mut d, keys);
    }
    let _ = d.reader.next();
    for step in [Step::Turn, Step::Act("read"), Step::Act("bash"), Step::Text("answer")] {
        d.reader.step(step);
        d.draw();
        shot(&mut d, "");
    }
    shot(&mut d, "x");
    d.reader.step(Step::End { ok: false });
    d.edit("a.md", &DOC.replace("Второй", "Первый").replace("Абзац второго пункта.", ""));
    for keys in ["n", "n", "n", "o", "o", "f", "<enter>", "f", "<tab>", "zz", "<back><back>text", "<enter>", "<esc>/<tab>", "<esc>fzz", "<esc>", "fc.md", "<enter>", "<tab>", "<down><down><down>", "<end>", "<home>"] {
        shot(&mut d, keys);
    }
    all
}

#[test]
fn english_without_a_lookup() {
    let screens = tour(Look::default(), (170, 45));
    for words in ["Zarya", "1 of 3", "1 question", "open in the browser", "accept all, do it", "3 documents", "search in texts", "Nothing found: “zz”", "find, then Tab", "all keys", "Esc close", "select words: arrows move", "Not found: “zzz”", "queued", "Tip", "Details", "1 change", "how it was"] {
        assert!(screens.contains(words), "no «{words}»");
    }
    // Only what stands in the document is Russian.
    let own: BTreeSet<&str> = DOC.split(|c: char| !c.is_alphabetic()).collect();
    let foreign: BTreeSet<&str> = screens.split(|c: char| !c.is_alphabetic()).filter(|w| w.chars().any(|c| ('А'..='я').contains(&c)) && !own.iter().any(|o| o.contains(w))).collect();
    assert!(foreign.is_empty(), "{foreign:?}");
}

/// Three times as long and with wide letters.
fn wordy(key: &'static str) -> &'static str {
    static WORDS: Mutex<Option<HashMap<&'static str, &'static str>>> = Mutex::new(None);
    let mut words = WORDS.lock().unwrap();
    words.get_or_insert_default().entry(key).or_insert_with(|| Box::leak(key.split('|').map(|k| format!("漢字 {k} 漢字漢字 Donaudampfschifffahrt")).collect::<Vec<_>>().join("|").into_boxed_str()))
}

#[test]
fn a_wordy_language_fits_as_well() {
    // The sheet of the test fails when anything is put outside of it.
    for size in [(170, 45), (124, 30), (80, 25), (40, 12), (20, 6), (8, 3)] {
        let mut look = Look::default();
        look.language(wordy);
        let screens = tour(look, size);
        assert!(size.0 < 80 || screens.contains("Donaudampfschifffahrt"), "{size:?}");
    }
}

#[test]
fn the_language_changes_on_the_fly() {
    let mut d = Desk::new(&[("a.md", "> [!NOTE]\n> x\n\ntext\n")], (100, 20), true);
    d.see("Заметка");
    d.see("принять, делай");
    d.reader.look(Look::default());
    d.draw();
    d.see("Note");
    d.see("accept, do it");
    let mut chat = Answer::default();
    let (english, mut russian) = (Look::default(), Look::default());
    russian.language(ru);
    let words = |rows: &[Row]| rows.iter().flatten().map(|c| c.ch).collect::<String>();
    assert!(words(chat.rows("> [!TIP]\n> x", 40, &english, true)).contains("Tip"));
    assert!(words(chat.rows("> [!TIP]\n> x", 40, &russian, true)).contains("Совет"));
}
