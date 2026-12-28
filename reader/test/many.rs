//! Every document of a list goes through the reader: READER_LIST=list.txt cargo test --release --test many -- --ignored --nocapture
mod help;
use help::*;
use reader::*;
use std::path::PathBuf;
use std::time::{Duration, Instant};

#[test]
#[ignore]
fn nothing_breaks() {
    let list = std::fs::read_to_string(std::env::var("READER_LIST").unwrap()).unwrap();
    let end = Instant::now() + Duration::from_secs(80);
    let look = Look::default();
    let (mut count, mut bytes, mut slow) = (0, 0, vec![]);
    let (mut late, mut broad) = (0, 0);
    for path in list.lines() {
        let Ok(text) = std::fs::read_to_string(path.trim()) else { continue };
        if Instant::now() > end {
            break;
        }
        count += 1;
        bytes += text.len();
        println!("{count}"); // the last number names the document that broke
        let size = [(100, 40), (40, 12), (170, 50)][count % 3];
        let mut d = Desk::empty(&[("a.md", text.as_str())], size);
        std::fs::read(d.folder.join("a.md")).unwrap(); // the scanner of Windows looks at a new file
        let t = Instant::now();
        d.reader.open(&["a.md".into()], true).unwrap();
        d.draw();
        slow.push((t.elapsed(), text.len(), path));
        d.keys("jjj<pgdn><pgdn>v<ctrl+right><shift+ctrl+right><enter>Слово<esc>n<tab><tab>u/the<enter>nn<esc><end>k");
        // A paragraph goes, another one comes.
        let mut parts: Vec<&str> = text.split("\n\n").collect();
        parts.remove(parts.len() / 2);
        parts.insert(parts.len() / 3, "Новый абзац.");
        d.edit("a.md", &parts.join("\n\n"));
        d.keys("nnno<esc><home>");
        let state = d.reader.state();
        assert_eq!(from_json(&to_json(&state)), state);
        inner::html(&inner::parse(&text));
        // The same rows while it grows, at a few places. A reference that is defined later may change what is above.
        if text.len() < 30_000 && !text.contains("]:") {
            let room = size.0 - 10;
            let mut answer = Answer::default();
            for i in 1..40 {
                let now = &text[..floor_boundary(&text, text.len() * i / 40)];
                let rows: Vec<Row> = answer.rows(now, room, &look, false).to_vec();
                if rows != *Answer::default().rows(now, room, &look, false) {
                    late += 1;
                    println!("differs: {path} {}", now.len());
                    break;
                }
                if let Some(row) = rows.iter().find(|r| r.len() > room) {
                    broad += 1;
                    println!("wide: {path} {} of {room}: {}", row.len(), row.iter().map(|c| c.ch).collect::<String>());
                    break;
                }
            }
        }
    }
    slow.sort();
    println!("{count} documents, {} MB, the slowest: {:?}, {late} grow in another way", bytes >> 20, &slow[slow.len().saturating_sub(3)..]);
    assert_eq!((late, broad), (0, 0));
}

/// The whole list is one corpus.
#[test]
#[ignore]
fn all_at_once() {
    let list = std::fs::read_to_string(std::env::var("READER_LIST").unwrap()).unwrap();
    let files: Vec<PathBuf> = list.lines().map(|l| PathBuf::from(l.trim())).collect();
    let mut d = Desk::empty(&[("a.md", "# Начало\n\nТекст.\n")], (170, 45));
    let ms = |t: Instant| t.elapsed().as_secs_f64() * 1000.0;
    let t = Instant::now();
    d.reader.corpus(files);
    println!("corpus {:.1} ms", ms(t));
    d.reader.open(&["a.md".into()], true).unwrap();
    let (t, mut worst) = (Instant::now(), 0.0f64);
    while d.reader.busy() {
        std::thread::sleep(Duration::from_millis(5));
        let t = Instant::now();
        d.reader.poll();
        d.draw();
        worst = worst.max(ms(t));
    }
    println!("titles after {:.0} ms, the slowest frame {worst:.1} ms", ms(t));
    for keys in ["f", "plan", " arch", "<esc>", "f", "<down><down><enter>", "<end>", "<esc>", "/<tab>"] {
        let t = Instant::now();
        d.keys(keys);
        println!("{keys}: {:.2} ms", ms(t));
    }
    let words = std::env::var("READER_WORDS").unwrap_or("benchmark|что-то такое|zzqq".into());
    for word in words.split('|') {
        d.keys(word);
        let t = Instant::now();
        while d.reader.busy() {
            std::thread::sleep(Duration::from_millis(5));
        }
        d.reader.poll();
        d.draw();
        println!("{word}: {:.0} ms\n{}", ms(t), d.screen());
        for _ in word.chars() {
            d.keys("<back>");
        }
    }
}

#[test]
#[ignore]
fn where_the_time_goes() {
    let Ok(path) = std::env::var("READER_ONE") else { return };
    let text = std::fs::read_to_string(path).unwrap();
    let ms = |t: Instant| t.elapsed().as_secs_f64() * 1000.0;
    for _ in 0..3 {
        let t = Instant::now();
        let doc = inner::parse(&text);
        print!("parse {:.2}", ms(t));
        let t = Instant::now();
        let mut answer = Answer::default();
        let rows = answer.rows(&text, 100, &Look::default(), true).len();
        print!(", {} blocks, {rows} rows {:.2}", doc.blocks.len(), ms(t));
        let t = Instant::now();
        inner::html(&doc);
        print!(", html {:.2}", ms(t));
        let mut d = Desk::empty(&[("a.md", text.as_str())], (100, 40));
        let t = Instant::now();
        std::fs::read(d.folder.join("a.md")).unwrap(); // the scanner of Windows looks at a new file
        print!(", read {:.2}", ms(t));
        let t = Instant::now();
        d.reader.open(&["a.md".into()], true).unwrap();
        print!(", open {:.2}", ms(t));
        let t = Instant::now();
        d.draw();
        println!(", draw {:.2}", ms(t));
    }
}
