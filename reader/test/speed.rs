//! Times. The limits hold for `cargo test --release`; without it only the answers are compared.
mod help;
use help::*;
use reader::*;
use std::time::{Duration, Instant};

/// A document like those that agents write.
fn long(bytes: usize) -> String {
    let mut out = String::from("# Большой документ\n\n");
    let mut i = 0;
    while out.len() < bytes {
        i += 1;
        out += &format!("## Раздел {i}\n\nПервый абзац раздела с **жирными** словами, `кодом` и [ссылкой](#раздел-{i}). Он длиннее одной строки, чтобы было что переносить на следующую строку в узком окне.\n\n");
        out += &format!("- пункт с текстом {i}\n- ещё пункт, а в нём вложенные\n  - раз\n  - два\n- третий\n\n");
        if i % 3 == 0 {
            out += "| Имя | Число | Что это |\n|:--|--:|---|\n| раз | 10 | первая строка таблицы |\n| два | 200 | вторая, она заметно длиннее первой |\n\n";
        }
        if i % 4 == 0 {
            out += "```rust\nfn main() {\n    // считает до трёх\n    for i in 0..3 {\n        println!(\"{i}\");\n    }\n}\n```\n\n";
        }
        if i % 5 == 0 {
            out += "> [!NOTE]\n> Замечание к разделу, которое стоит прочитать.\n\n";
        }
    }
    out
}

fn limit(name: &str, took: Duration, most: f64) {
    let ms = took.as_secs_f64() * 1000.0;
    println!("{name}: {ms:.3} ms (at most {most})");
    if !cfg!(debug_assertions) {
        assert!(ms <= most, "{name}: {ms:.3} ms");
    }
}

fn worst(name: &str, most: f64, times: &mut Vec<Duration>) {
    times.sort();
    println!("{name}: middle {:.3} ms", times[times.len() / 2].as_secs_f64() * 1000.0);
    // One in fifty may be the scheduler of the machine.
    limit(name, times[times.len() - 1 - times.len() / 50], most);
}

#[test]
fn a_long_document() {
    let text = long(200_000);
    let files = [("big.md", text.as_str())];
    let mut opened = vec![];
    for _ in 0..5 {
        let mut d = Desk::empty(&files, (120, 40));
        let t = Instant::now();
        d.reader.open(&["big.md".into()], true).unwrap();
        d.draw();
        opened.push(t.elapsed());
    }
    opened.sort();
    limit("open 200 KB and draw it", opened[2], 100.0);

    let mut d = Desk::new(&files, (120, 40), true);
    let time = |d: &mut Desk, name: &str, keys: &str, times: usize| {
        let mut all = vec![];
        for _ in 0..times {
            let t = Instant::now();
            d.keys(keys);
            all.push(t.elapsed());
        }
        worst(name, 5.0, &mut all);
    };
    time(&mut d, "down", "j", 300);
    time(&mut d, "a page", "<pgdn>", 50);
    time(&mut d, "to the end and back", "<end>", 1);
    time(&mut d, "home", "<home>", 1);
    d.keys("/");
    time(&mut d, "a letter of a search", "ы", 1);
    time(&mut d, "a letter that is found", "<back>", 1);
    d.keys("<esc><down><down><enter>");
    time(&mut d, "a letter of a note", "ы", 200);
    d.keys("<esc>");
    let mut all = vec![];
    for i in 0..40 {
        let t = Instant::now();
        d.reader.draw(&mut Nothing);
        if i > 0 {
            all.push(t.elapsed());
        }
    }
    worst("draw again", 2.0, &mut all);

    let mut all = vec![];
    for i in 0..5 {
        d.write("big.md", &text.replacen("Первый абзац раздела", &format!("Абзац {i} раздела"), 3 + i));
        let t = Instant::now();
        d.reader.reload();
        d.draw();
        all.push(t.elapsed());
    }
    worst("the file has changed", 100.0, &mut all);
    d.size = (90, 30);
    let t = Instant::now();
    d.draw();
    limit("another size of the window", t.elapsed(), 50.0);
    let t = Instant::now();
    let state = d.reader.state();
    limit("state", t.elapsed(), 5.0);
    let t = Instant::now();
    let json = to_json(&state);
    limit("as json", t.elapsed(), 20.0);
    println!("{} bytes of state", json.len());
}

#[test]
fn two_thousand_documents() {
    let files = project(2000);
    let files: Vec<(&str, &str)> = files.iter().map(|f| (f.0.as_str(), f.1.as_str())).collect();
    let mut d = Desk::empty(&files, (170, 45));
    let t = Instant::now();
    d.reader.corpus(files.iter().map(|f| f.0.into()).collect());
    limit("2000 names", t.elapsed(), 10.0);
    let t = Instant::now();
    d.reader.open(&[files[0].0.into(), files[5].0.into(), files[1234].0.into()], true).unwrap();
    d.draw();
    limit("open three of them", t.elapsed(), 20.0);
    let mut polls = vec![];
    while d.reader.busy() {
        let t = Instant::now();
        d.reader.poll();
        d.reader.draw(&mut Wide);
        polls.push(t.elapsed());
        std::thread::sleep(Duration::from_millis(5));
    }
    println!("all titles after {:.0} ms", t.elapsed().as_secs_f64() * 1000.0);
    worst("a frame while titles come in", 5.0, &mut polls);

    // Only what the reader itself does: the sheet of the test takes longer.
    let time = |d: &mut Desk, name: &str, code: &[Code], times: usize| {
        let (mut keys, mut all) = (vec![], vec![]);
        for i in 0..times {
            let t = Instant::now();
            d.reader.key(Key::new(code[i % code.len()]));
            keys.push(t.elapsed());
            d.reader.draw(&mut Wide);
            all.push(t.elapsed());
        }
        worst(name, 1.0, &mut keys);
        worst(&format!("{name}, with the frame"), 2.0, &mut all);
    };
    time(&mut d, "down, the list beside it", &[Code::Down], 30);
    time(&mut d, "the list opens and closes", &[Code::Char('f'), Code::Esc], 40);
    d.keys("f");
    time(&mut d, "down in the list", &[Code::Down], 60);
    time(&mut d, "a folder", &[Code::Home, Code::Down, Code::Down, Code::Down, Code::Enter], 50);
    let mut letters = vec![];
    for word in ["архит сборка", "readme 1234", "арсб", "qwxz", "ы", "part-07 spec"] {
        letters.extend(word.chars().map(Code::Char));
        letters.extend(word.chars().map(|_| Code::Back));
    }
    // The last letter that goes leaves the field empty, one more would close the list.
    time(&mut d, "a letter of a name", &letters, letters.len());
    d.keys("<esc>");
    time(&mut d, "to the other document", &[Code::Char('f'), Code::Enter], 40);
    d.keys("/<tab>");
    for word in ["документа 77", "нет таких слов"] {
        let mut keys = vec![];
        for c in word.chars() {
            let t = Instant::now();
            d.reader.key(Key::new(Code::Char(c)));
            keys.push(t.elapsed());
        }
        let t = Instant::now();
        while d.reader.busy() {
            std::thread::sleep(Duration::from_millis(1));
        }
        println!("«{word}» in 2000 documents: {:.0} ms", t.elapsed().as_secs_f64() * 1000.0);
        worst("a letter of a search in all documents", 1.0, &mut keys);
        d.reader.poll();
        d.draw();
        d.see(if word.contains("нет") { "Ничего не найдено" } else { "документа 77" });
        for _ in word.chars() {
            d.keys("<back>");
        }
    }
}

/// The answer of a chat while it is being written: the same rows as from the whole text, but fast.
#[test]
fn a_growing_answer() {
    let look = Look::default();
    let sample = include_str!("sample.md").replace("\r\n", "\n");
    // References to notes at the end count only when the answer is complete.
    let sample = sample.replace("[^", "[");
    let mut answer = Answer::default();
    let mut at = 0;
    while at < sample.len() {
        at = (at + 7..).find(|i| sample.is_char_boundary((*i).min(sample.len()))).unwrap().min(sample.len());
        let whole = layout_now(&sample[..at], 70, &look);
        assert_eq!(text_of(answer.rows(&sample[..at], 70, &look, false)), text_of(&whole), "after {at} bytes: …{:?}", &sample[floor_boundary(&sample, at.saturating_sub(120))..at]);
    }
    assert_eq!(answer.rows(&sample, 70, &look, true), layout(&sample, 70, &look));

    let text = long(20_000);
    let mut answer = Answer::default();
    let mut all = vec![];
    let ends: Vec<usize> = text.char_indices().map(|c| c.0).step_by(4).collect();
    for end in ends {
        let t = Instant::now();
        std::hint::black_box(answer.rows(&text[..end], 100, &look, false).len());
        all.push(t.elapsed());
    }
    worst("a piece of an answer of 20 KB", 0.5, &mut all);
    let t = Instant::now();
    let rows = layout(&text, 100, &look).len();
    limit("the whole answer", t.elapsed(), 10.0);
    println!("{rows} rows");

    let code = format!("Вот:\n\n```rust\n{}", "    let value = compute(\"text\", 12); // comment\n".repeat(420));
    let mut answer = Answer::default();
    let mut all = vec![];
    for end in (100..code.len()).step_by(200) {
        let end = floor_boundary(&code, end);
        let t = Instant::now();
        std::hint::black_box(answer.rows(&code[..end], 100, &look, false).len());
        all.push(t.elapsed());
    }
    worst("20 KB in one piece of code", 5.0, &mut all);
}

fn layout_now(text: &str, room: usize, look: &Look) -> Vec<reader::Row> {
    Answer::default().rows(text, room, look, false).to_vec()
}

fn text_of(rows: &[reader::Row]) -> String {
    rows.iter().map(|r| r.iter().map(|c| c.ch).collect::<String>() + "\n").collect()
}

struct Wide;
impl Paper for Wide {
    fn size(&self) -> (usize, usize) {
        (170, 45)
    }
    fn put(&mut self, _: usize, _: usize, _: char, _: Ink) {}
}

struct Nothing;
impl Paper for Nothing {
    fn size(&self) -> (usize, usize) {
        (120, 40)
    }
    fn put(&mut self, _: usize, _: usize, _: char, _: Ink) {}
}
