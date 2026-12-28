//! Several documents as one wiki: the list, going there and back, the search in all of them, links to the open one.
mod help;
use help::*;
use reader::*;
use std::path::PathBuf;

const ARCH: &str = "# Архитектура ядра\n\nОкно зовёт читалку, см. [план](plans/PLAN.md) и [хвост](notes/tail.md).\n\n## Слои\n\nСлово якорь стоит здесь.\n";
const PLAN: &str = "# План работ\n\nПо [архитектуре](../ARCH.md#слои).\n\n- первый шаг\n- второй шаг, тут **якорь** и ещё раз якорь\n";

fn files() -> Vec<(&'static str, &'static str)> {
    vec![
        ("ARCH.md", ARCH),
        ("plans/PLAN.md", PLAN),
        ("plans/old/2024.md", "Без заголовка, но с [ссылкой](../../ARCH.md).\n"),
        ("notes/tail.md", "---\ntitle: x\n---\n\n# Хвост `кода`\n\nТут тоже якорь.\n"),
        ("notes/deep/one/two.md", "# Глубоко\n\ntext\n"),
        ("README.md", "# Привет\n\nСм. [сюда](ARCH.md) и [туда](./plans/../ARCH.md#слои).\n"),
        ("log/1.md", ""), ("log/2.md", ""), ("log/3.md", ""), ("log/4.md", ""), ("log/5.md", ""), ("log/6.md", ""), ("log/7.md", ""),
    ]
}

/// All files are known. `shown` of them have come from the agent.
fn desk(size: (usize, usize), shown: usize) -> Desk {
    let files = files();
    let mut d = Desk::empty(&files, size);
    d.reader.corpus(files.iter().map(|f| f.0.into()).collect());
    let first: Vec<PathBuf> = files[..shown.max(1)].iter().map(|f| f.0.into()).collect();
    d.reader.open(&first, shown > 0).unwrap();
    d.draw();
    d
}

fn click(d: &mut Desk, words: &str) {
    let (x, y) = d.see(words);
    d.mouse(Mouse::Press { x, y }).mouse(Mouse::Release { x, y });
}

/// The rows of the left column.
fn column(d: &Desk) -> Vec<String> {
    d.text[2..].iter().map(|r| r.chars().take(34).collect::<String>().trim_end().to_string()).collect()
}

fn cursor(d: &Desk) -> &str {
    d.text.iter().find(|r| r.contains('▌')).map_or("", |r| r.as_str())
}

#[test]
fn a_column_with_all_documents() {
    let mut d = desk((170, 40), 2);
    d.until("Привет");
    let rows = column(&d);
    assert_eq!(rows[..10], [" ▎ Архитектура ядра", "   План работ", "", " ▸ log 7", " ▸ notes 2", " ▸ plans/old 1", "   Привет", " f 13 документов", " ─────────────────────────────────", " ▸Архитектура ядра"], "{}", d.screen());
    d.see("1 из 2");
    let place = d.see("Слово якорь").0;
    // A folder opens with a click, those without a title have their file names.
    click(&mut d, "plans/old 1");
    d.see("     2024.md");
    click(&mut d, "▸ notes 2");
    d.see("   ▸ deep/one 1");
    d.see("     Хвост кода");
    click(&mut d, "Хвост кода");
    d.see("notes/tail.md");
    d.see("Тут тоже якорь");
    d.miss("1 из 2");
    // The text does not move sideways from one document to another, headings or not.
    assert_eq!(d.see("Тут тоже якорь").0, place);
    click(&mut d, "2024.md");
    assert_eq!(d.see("Без заголовка").0, place);
    d.keys("<back><back>");
    d.see("1 из 2");
}

#[test]
fn twins_have_their_file_names() {
    let files = [("a.md", "# Начало\n\n[x](b/x.md) [y](c/y.md)\n"), ("b/x.md", "# Одно имя\n\n[a](../a.md)\n"), ("c/y.md", "# Одно имя\n")];
    let mut d = Desk::empty(&files, (150, 24));
    d.reader.corpus(files.iter().map(|f| f.0.into()).collect());
    d.reader.open(&["a.md".into()], true).unwrap();
    d.until("ссылаются сюда: x.md");
    assert!(column(&d).contains(&"     x.md".into()) && column(&d).contains(&"     y.md".into()), "{}", d.screen());
    d.keys("f");
    d.see("y.md  Одно имя");
    d.keys("одно");
    d.see("Одно имя  c/y.md");
    d.keys("<esc>");
    d.edit("c/y.md", "# Другое имя\n");
    d.keys("fy.md<enter><back>");
    assert!(column(&d).contains(&"     Другое имя".into()) && column(&d).contains(&"     Одно имя".into()), "{}", d.screen());
}

#[test]
fn a_few_letters_find_a_document() {
    let mut d = desk((90, 24), 2);
    d.until("f документы");
    d.keys("f");
    d.until("Привет");
    // One more key changes between the two that the agent has shown.
    assert!(cursor(&d).contains("План работ  PLAN.md"), "{}", d.screen());
    d.keys("<enter>");
    d.see("PLAN.md  2 из 2");
    d.keys("f<enter>");
    d.see("ARCH.md  1 из 2");
    // The beginnings of words, pieces, the path, several words, the wrong layout.
    for (query, name) in [("архяд", "ARCH.md"), ("плра", "plans/PLAN.md"), ("хво", "notes/tail.md"), ("old 24", "plans/old/2024.md"), ("нодд", ""), ("куфв", "README.md"), ("НОТЕ", ""), ("readme", "README.md"), ("плн", "")] {
        d.keys(&format!("f{query}"));
        d.see(&format!(" f {query}"));
        if name.is_empty() {
            d.see(&format!("Ничего не найдено: «{query}»"));
            d.keys("<enter><esc>");
        } else {
            assert!(cursor(&d).contains(name), "{query}\n{}", d.screen());
            d.keys("<enter>");
            d.see(name.rsplit('/').next().unwrap());
            assert!(d.find("Enter открыть").is_none());
        }
    }
    // The tree goes with the arrows as well.
    d.keys("f<home><down><down><down>");
    assert!(cursor(&d).contains("▸ notes 2"), "{}", d.screen());
    d.see("Enter раскрыть папку");
    d.keys("<right><down><left>");
    d.see("▾ notes 2");
    assert!(cursor(&d).contains("▾ notes"));
    d.keys("<left>");
    d.see("▸ notes 2");
    d.keys("<enter><down><down><enter>");
    d.see("tail.md");
    d.keys("f<back>");
    d.miss("Esc назад");
    d.keys("f<ctrl+c>");
    assert!(d.reader.is_open());
    d.see("Тут тоже якорь");
    // With the mouse.
    d.keys("f").mouse(Mouse::Wheel(-30)).mouse(Mouse::Wheel(1));
    assert!(cursor(&d).contains("План работ"));
    click(&mut d, "Архитектура ядра");
    d.see("1 из 2");
}

#[test]
fn words_in_all_documents() {
    let mut d = desk((100, 40), 2);
    d.keys("/якор");
    d.see("Tab искать во всех документах");
    d.keys("ь<tab>");
    d.until("Хвост кода");
    d.see(" / якорь");
    d.see("Архитектура ядра  ARCH.md · 1 место");
    d.see("План работ  plans/PLAN.md · 1 место");
    assert_ne!(d.ink("якорь стоит").bg, NONE);
    // The word in the middle of the line, where Markdown has its marks between the words.
    d.see("второй шаг, тут якорь и ещё раз якорь");
    d.keys("<end><enter>");
    d.see("tail.md");
    assert!(cursor(&d).contains("Тут тоже якорь"), "{}", d.screen());
    assert_ne!(d.ink("якорь").bg, NONE);
    // The same again where the user was, then another place.
    d.keys("/<tab>");
    assert!(cursor(&d).contains("Тут тоже якорь"), "{}", d.screen());
    d.keys("<up><up><enter>");
    d.see("PLAN.md  2 из 2");
    assert!(cursor(&d).contains("второй шаг"));
    d.keys("<back>");
    d.see("tail.md");
    d.keys("<back>");
    d.see("ARCH.md  1 из 2");
    // Several words, capital letters, nothing at all, and Tab goes over to the names.
    d.keys("<esc>");
    d.keys("/<tab>");
    for _ in 0..5 {
        d.keys("<back>");
    }
    d.see("Наберите, что искать");
    d.keys("СЛОВО Якорь");
    d.until("ARCH.md · 1 место");
    d.miss("tail.md");
    d.keys("ъ");
    d.until("Ничего не найдено: «СЛОВО Якорьъ»");
    d.keys("<esc>");
    d.keys("fплан<tab>");
    d.until("plans/PLAN.md · 1 место");
    d.keys("<tab>");
    assert!(cursor(&d).contains("План работ"));
    d.keys("<esc>");
    // `/` without Tab stays in this document, as before.
    d.keys("/хвост<enter>");
    assert!(cursor(&d).contains("[хвост]") || cursor(&d).contains("хвост"));
    d.see("ARCH.md");
}

#[test]
fn a_search_stops_when_the_words_change() {
    let text = "слово ".repeat(20_000);
    let names: Vec<String> = (0..150).map(|i| format!("d{i:03}.md")).collect();
    let files: Vec<(&str, &str)> = names.iter().map(|n| (n.as_str(), text.as_str())).collect();
    let mut d = Desk::empty(&files, (100, 30));
    d.reader.corpus(names.iter().map(PathBuf::from).collect());
    d.reader.open(&["d000.md".into()], false).unwrap();
    d.keys("/<tab>сл");
    d.until("сл");
    let time = std::time::Instant::now();
    d.keys("ово");
    assert!(time.elapsed().as_millis() < 300);
    d.until("d003.md");
    d.keys("<esc>");
    d.keys("q");
    assert!(!d.reader.is_open());
}

#[test]
fn who_links_here() {
    let mut d = desk((100, 40), 1);
    d.until("ссылаются сюда: 2024.md · План работ · Привет");
    // It is the last stop, and nothing but this line.
    d.keys("<end>");
    assert!(cursor(&d).contains("ссылаются сюда"));
    d.see("g по ссылке");
    d.keys("<enter>");
    d.see("1 2024.md   2 План работ   3 Привет");
    d.keys("2");
    d.see("PLAN.md");
    // The one that links back is there as well, and one key is enough.
    d.see("ссылаются сюда: Архитектура ядра");
    d.keys("<end>g");
    d.see("ARCH.md");
    click(&mut d, "2024.md");
    d.see("Без заголовка");
    d.miss("ссылаются");
    d.keys("<back><back><back>");
    assert!(cursor(&d).contains("ссылаются сюда"), "{}", d.screen());
    // Links change with the files.
    d.keys("fold 24<enter>");
    d.edit("plans/old/2024.md", "Ссылки больше нет.\n");
    d.keys("<back>");
    d.see("ссылаются сюда: План работ · Привет");
    d.miss("2024");
    // The place where the reader was is remembered, though this line has no words of the text.
    let state = d.reader.state();
    assert!(state.iter().any(|s| s.path.ends_with("ARCH.md") && s.words.contains("Слово якорь")), "{state:?}");
}

#[test]
fn what_waits_in_other_documents() {
    let mut d = desk((170, 40), 2);
    d.until("Привет");
    assert!(d.reader.remark("второй шаг", "Точно второй?", &["Да".into()]));
    d.draw();
    d.see("План работ ?1");
    d.see("n к другому документу");
    d.see("a принять всё, делай");
    d.keys("n");
    d.see("2 из 2 · 1 вопрос");
    assert!(cursor(&d).contains("второй шаг"));
    d.keys("1");
    d.answer("Хорошо");
    d.edit("ARCH.md", &ARCH.replace("Слово якорь", "Новое слово якорь"));
    d.see("Архитектура ядра ±1");
    d.keys("<down>n");
    assert!(cursor(&d).contains("Новое слово"), "{}", d.screen());
    d.see("Архитектура ядра");
    d.miss("±1");
    // A note in a document that was not shown, in a folder that is closed now.
    d.keys("fхвост<enter><down><enter>Потом<esc>");
    d.see("Хвост кода ✎1");
    d.keys("<back>");
    d.see("▸ notes 2 ✎1");
    d.see("ARCH.md");
    d.keys("n");
    d.see("Больше вас ничего не ждёт");
    d.keys("<enter>Так<esc>a");
    let Some(Order::Close { left, accepted: true }) = d.orders.last() else { panic!("{:?}", d.orders) };
    assert_eq!(left.files, ["ARCH.md", "plans/PLAN.md", "notes/tail.md"]);
    assert_eq!(left.notes.len(), 2);
    let words = letter(left, true).unwrap();
    assert!(words.starts_with("I have read ARCH.md, plans/PLAN.md, notes/tail.md and accept it with the notes below."), "{words}");
}

#[test]
fn a_document_that_comes_while_the_user_writes() {
    let mut d = desk((170, 40), 1);
    d.keys("<down><enter>Пи");
    d.reader.open(&["plans/PLAN.md".into(), "log/1.md".into()], true).unwrap();
    d.draw();
    d.see("1 из 3");
    d.keys("шу<esc>");
    d.see("Пишу");
    d.see("ARCH.md");
    d.reader.open(&["plans/PLAN.md".into()], true).unwrap();
    d.draw();
    d.see("2 из 3");
    d.keys("<back>");
    assert!(cursor(&d).contains("Окно зовёт"));
}

#[test]
fn places_and_notes_stay() {
    let long: String = (0..80).map(|i| format!("Абзац {i}.\n\n")).collect();
    let names: Vec<String> = (0..60).map(|i| format!("many/d{i:02}.md")).collect();
    let mut files: Vec<(&str, String)> = names.iter().map(|n| (n.as_str(), format!("# Документ {n}\n\n{long}"))).collect();
    files.push(("a.md", format!("# Первый\n\n{long}")));
    let files: Vec<(&str, &str)> = files.iter().map(|f| (f.0, f.1.as_str())).collect();
    let mut d = Desk::empty(&files, (90, 30));
    d.reader.corpus(files.iter().map(|f| f.0.into()).collect());
    d.reader.open(&["a.md".into()], false).unwrap();
    d.keys("/абзац 40<enter><enter>Заметка<esc><esc>");
    let place = d.see("Абзац 40.");
    // So many that the first ones are no longer in memory.
    for i in 0..60 {
        d.keys(&format!("fd{i:02}<enter>"));
        d.see(&format!("d{i:02}.md"));
        d.keys(&format!("/абзац {i}.<enter><esc>"));
    }
    for i in (0..60).rev() {
        assert!(cursor(&d).contains(&format!("Абзац {i}.")), "{i}\n{}", d.screen());
        d.keys("<back>");
    }
    assert_eq!(d.see("Абзац 40."), place);
    d.see("Заметка");
    assert_eq!(d.reader.state().iter().filter(|s| !s.notes.is_empty()).count(), 1);
    // One that has come back from there by its name stands where the user has left it, too.
    d.keys("fd55<enter>");
    assert!(cursor(&d).contains("Абзац 55."), "{}", d.screen());
    // The way back does not grow for ever, and a document that is gone says so.
    d.keys("fd59<enter>");
    std::fs::remove_file(d.folder.join("many/d40.md")).unwrap();
    d.keys("fd40<enter>");
    d.see("Не открывается");
    d.see("d59.md");
}

#[test]
fn the_corpus_is_free_to_come_and_to_change() {
    // No corpus at all: as before, one document and its headings.
    let mut d = Desk::new(&[("a.md", ARCH), ("plans/PLAN.md", PLAN), ("notes/tail.md", "x")], (170, 30), true);
    d.miss("документ");
    let place = d.see("Слово якорь");
    // It may come late, with whole paths, twice the same, with files that do not exist, and nothing moves.
    d.reader.corpus(vec!["a.md".into(), d.folder.join("plans").join("PLAN.md"), "plans/../a.md".into(), "none.md".into()]);
    d.until("План работ");
    d.see("▾ plans 1");
    d.see("f 3 документа");
    assert_eq!(d.see("Слово якорь"), place);
    // What was opened by a link is there while the reader is open.
    d.keys("<down>g2");
    d.see("tail.md");
    d.see("f 4 документа");
}

#[test]
fn odd_sizes_and_names() {
    let files = [("a.md", "# А\n\n[b](b%20c.md) [z](z.md)\n"), ("b c.md", "# 漢字 🚀 и очень длинный заголовок, который никуда не влезает, как ни старайся\n\n[a](a.md)\n"), ("z.md", ""), ("папка/имя.md", "# \n\n[a](../a.md)\n"), ("папка/ещё/x.md", "нет")];
    for size in [(1, 1), (3, 2), (10, 5), (21, 8), (40, 12), (125, 5), (125, 7), (130, 11), (300, 90)] {
        let mut d = Desk::empty(&files, size);
        d.reader.corpus(files.iter().map(|f| f.0.into()).collect());
        d.reader.open(&["a.md".into(), "b c.md".into()], true).unwrap();
        d.draw();
        d.reader.remark("a", "Вопрос?", &["Да".into()]);
        d.keys("f<down><down><down><down><right><down><end><home><pgdn><pgup><esc>fи<enter>f12<back>x<tab>a<enter><esc>/a<tab><down><down><enter><end>g<esc>n<back><back>");
        for y in 0..size.1 {
            d.mouse(Mouse::Press { x: 5.min(size.0 - 1), y }).mouse(Mouse::Release { x: 5.min(size.0 - 1), y }).mouse(Mouse::Wheel(3));
        }
        d.reader.poll();
        d.draw();
    }
}
