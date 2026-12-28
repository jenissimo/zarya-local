//! The reader in the terminal, with a sheet of cells and an agent of the test.
mod help;
use help::*;
use reader::*;
use std::path::PathBuf;
use std::time::Duration;

const PLAN: &str = "# План\n\nПервый абзац о быстрой сборке проекта.\n\nВторой абзац про тесты и проверки, он длиннее.\n\n## Шаги\n\n- собрать ядро\n- проверить тесты\n- выпустить\n\n## Итог\n\nТретий абзац, самый последний.\n";

fn plan(size: (usize, usize), shown: bool) -> Desk {
    Desk::new(&[("plan.md", PLAN)], size, shown)
}
fn text(order: Option<&Order>) -> (Left, bool) {
    match order {
        Some(Order::Close { left, accepted }) => (left.clone(), *accepted),
        other => panic!("{other:?}"),
    }
}

#[test]
fn return_a_document_to_chat_for_revision_without_approval() {
    for shown in [false, true] {
        let mut d = plan((100, 29), shown);
        d.see("d доработать");
        if shown { d.see("a принять, делай"); }
        // Kept notes are separate from the whole-document revision editor.
        d.keys("wОбщая заметка<esc><down><enter>Уточни пример<esc>в");
        d.see("что доработать во всём документе");
        d.see("Enter в чат");
        d.see("Esc отмена");
        d.keys("  <enter>");
        assert!(d.cursor.is_some() && d.orders.is_empty());
        assert!(d.reader.next().is_none());
        d.keys("Упрости весь текст.<shift+enter>Верни на проверку.<enter>");
        let (left, accepted) = text(d.orders.last());
        assert!(!accepted && !d.reader.is_open());
        assert_eq!(left.revision, Some((d.folder.join("plan.md"), shown)));
        assert_eq!(left.notes.len(), 3);
        assert_eq!(left.notes[0].1, "Общая заметка");
        assert_eq!(left.notes[1].1, "Уточни пример");
        assert_eq!(left.notes[2].0, "plan.md, the document as a whole");
        assert_eq!(left.notes[2].1, "Упрости весь текст.\nВерни на проверку.");
        let words = letter(&left, accepted).unwrap();
        assert!(words.starts_with("Please revise plan.md"));
        assert!(words.contains("another review"));
        assert!(!words.contains("go on and do the work"));
        d.reader.open(&["plan.md".into()], shown).unwrap();
        assert!(d.reader.next().is_none());
        d.keys("<esc>");
        let (left, accepted) = text(d.orders.last());
        assert!(left.revision.is_none() && letter(&left, accepted).is_none());
    }
}

#[test]
fn cancelling_a_revision_preserves_notes_without_sending_feedback() {
    let mut d = plan((110, 24), true);
    d.keys("wKeep this<esc>dCancel this<esc>");
    assert!(d.reader.next().is_none() && d.orders.is_empty());
    d.miss("Cancel this");
    d.keys("<esc>");
    let (left, accepted) = text(d.orders.last());
    assert!(!accepted && left.revision.is_none());
    assert_eq!(left.notes.len(), 1);
    assert_eq!(left.notes[0].1, "Keep this");
}

#[test]
fn a_note_goes_out_at_once_or_waits() {
    let mut d = plan((100, 40), false);
    d.keys("<down><enter>");
    assert!(d.cursor.is_some());
    d.see("Shift+Enter новая строка");
    d.keys("Собирать ли заранее?<enter>");
    d.see("в очереди");
    let message = d.reader.next().unwrap();
    assert!(message.contains("plan.md:3, section «План», at the words «Первый абзац о быстрой сборке проекта.»"), "{message}");
    assert!(message.contains("\n\nСобирать ли заранее?\n\nA wish is a change"), "{message}");
    d.reader.step(Step::Turn);
    d.reader.step(Step::Act("read"));
    d.draw();
    d.see("Заря читает · 0 с");
    d.reader.step(Step::Text("Сейчас посмотрю"));
    d.reader.step(Step::Turn);
    d.reader.step(Step::Text("Да, **заранее**."));
    d.draw();
    d.see("Да, **заранее**.");
    d.miss("Сейчас посмотрю");
    d.reader.step(Step::End { ok: true });
    d.draw();
    d.see("Да, заранее.");
    assert!(d.reader.next().is_none());

    // Many notes can wait, Enter opens one again, an empty one vanishes.
    d.keys("<down><enter>Первая мысль<esc><down><down><enter>Вторая<esc>");
    assert_eq!(d.screen().matches("не отправлена").count(), 2);
    assert!(d.reader.next().is_none());
    d.keys("<enter>");
    assert_eq!(d.screen().matches("не отправлена").count(), 1);
    d.keys(" мысль<esc><down><enter><esc>");
    assert_eq!(d.screen().matches("не отправлена").count(), 2);
    d.see("Вторая мысль");
    d.keys("<esc>");
    let (left, accepted) = text(d.orders.last());
    assert!(!accepted && !d.reader.is_open());
    assert_eq!(left.files, ["plan.md"]);
    assert_eq!(left.notes.len(), 2);
    let letter = letter(&left, accepted).unwrap();
    assert!(letter.starts_with("I have finished reading plan.md. These notes are still open:\n\n1. plan.md:5, section «План», at the words «Второй абзац про тесты и проверки, он длиннее.»\n   Первая мысль\n\n2. plan.md:9, section «План → Шаги», at the words «собрать ядро»\n   Вторая мысль\n\n"), "{letter}");
}

#[test]
fn an_end_with_a_decision() {
    let mut d = plan((100, 40), false);
    d.miss("принять");
    d.keys("a");
    assert!(d.reader.is_open());
    let mut d = plan((100, 40), true);
    d.see("a принять, делай");
    d.keys("<down><enter>Сначала тесты<esc>a");
    let (left, accepted) = text(d.orders.last());
    assert!(accepted);
    let words = letter(&left, true).unwrap();
    assert!(words.starts_with("I have read plan.md and accept it with the notes below. They come first:\n\n1. plan.md:3,"), "{words}");
    assert!(words.ends_with("Then go on and do the work by the document."));
    let mut d = plan((100, 40), true);
    d.keys("a");
    let (left, accepted) = text(d.orders.last());
    assert_eq!(letter(&left, accepted).unwrap(), "I have read plan.md and accept it. Go on and do the work by this document.");
    let mut d = plan((100, 40), true);
    d.keys("<esc>");
    let (left, accepted) = text(d.orders.last());
    assert!(letter(&left, accepted).is_none());
}

#[test]
fn how_it_was() {
    let mut d = plan((100, 40), true);
    let new = PLAN.replace("быстрой сборке", "очень быстрой и чистой сборке").replace("- проверить тесты\n", "").replace("## Итог\n", "## Итог\n\nСовсем новый абзац.\n");
    d.edit("plan.md", &new);
    d.see("3 правки");
    d.see("▸ убрано: «проверить тесты»");
    d.keys("<down>");
    d.see("o как было");
    d.keys("o");
    let (x, y) = d.see("Первый абзац о быстрой сборке проекта.");
    let (_, now) = d.see("Первый абзац о очень быстрой и чистой сборке проекта.");
    assert!(y < now);
    assert_eq!(d.inks[y][x].attr & STRIKE, 0, "only the changed words are struck");
    assert_eq!(d.ink("очень быстрой").attr & BOLD, BOLD);
    d.see("r вернуть, как было");
    d.keys("r");
    let Some(Order::Revert { lines, seen, text, .. }) = d.orders.last().cloned() else { panic!() };
    let back = revert(&new, &lines, &seen, &text).unwrap();
    assert_eq!(back, new.replace("очень быстрой и чистой сборке", "быстрой сборке"));
    assert!(revert(&new.replace("чистой", "грязной"), &lines, &seen, &text).is_none(), "the lines are not what the user has seen");
    // The file may have the line ends of Windows.
    assert_eq!(revert(&new.replace('\n', "\r\n"), &lines, &seen, &text).unwrap(), back.replace('\n', "\r\n"));
    d.edit("plan.md", &back);
    d.see("2 правки");

    // The lost line has a place where the cursor can stand.
    d.keys("n");
    d.see("o как было");
    d.keys("o");
    d.see("▾ убрано: «проверить тесты»");
    assert_eq!(d.ink("• проверить тесты").attr, 0);
    d.keys("r");
    let Some(Order::Revert { lines, seen, text, .. }) = d.orders.last().cloned() else { panic!() };
    let back = revert(&back, &lines, &seen, &text).unwrap();
    assert_eq!(back, PLAN.replace("## Итог\n", "## Итог\n\nСовсем новый абзац.\n"));
    d.edit("plan.md", &back);
    d.see("1 правка");
    d.keys("n");
    d.miss("правк");
    d.keys("o");
    d.see("раньше здесь ничего не было");
    d.keys("r");
    let Some(Order::Revert { lines, seen, text, .. }) = d.orders.last().cloned() else { panic!() };
    let back = revert(&back, &lines, &seen, &text).unwrap();
    assert_eq!(reader::inner::parse(&back).blocks.len(), reader::inner::parse(PLAN).blocks.len());
    d.edit("plan.md", PLAN);
    d.miss("изменено");
    d.miss("▎");
}

#[test]
fn what_needs_me() {
    let mut d = plan((100, 44), true);
    assert!(d.reader.remark("Третий абзац", "Он точно последний?", &["Да".into(), "Нет, будет ещё".into()]));
    assert!(!d.reader.remark("таких слов нет", "?", &[]));
    d.draw();
    d.see("1 вопрос");
    d.keys("<down><enter>Вопрос<enter><down><down>");
    d.answer("Ответ");
    d.see("1 новый ответ");
    d.see("новый ответ");
    d.edit("plan.md", &PLAN.replace("собрать ядро", "собрать всё ядро"));
    d.see("1 вопрос · 1 новый ответ · 1 правка");
    d.keys("n");
    let cursor = |d: &Desk| d.text.iter().find(|r| r.contains('▌')).unwrap().clone();
    assert!(cursor(&d).contains("Третий абзац"), "{}", d.screen());
    d.see("1–2 ответить");
    d.keys("n");
    assert!(cursor(&d).contains("Первый абзац"));
    d.miss("новый ответ");
    d.keys("n");
    assert!(cursor(&d).contains("собрать всё ядро"));
    d.miss("правк");
    d.keys("n");
    assert!(cursor(&d).contains("Третий абзац"), "the question is still there");
    d.keys("3");
    d.see("1 вопрос");
    d.keys("2");
    d.miss("1 вопрос");
    let message = d.reader.next().unwrap();
    assert_eq!(message, "The next note: plan.md:15, section «План → Итог», at the words «Третий абзац», next to your remark «Он точно последний?».\n\nНет, будет ещё");
    d.reader.step(Step::End { ok: false });
    d.draw();
    d.see("остановлено, уйдёт агенту при закрытии");
    d.keys("n");
    d.see("Больше вас ничего не ждёт");
}

#[test]
fn own_answer_and_drop() {
    let mut d = plan((100, 40), true);
    d.reader.remark("Первый абзац", "Так можно?", &["Да".into()]);
    d.keys("<down><enter>Можно, но осторожно<enter>");
    assert_eq!(d.screen().matches('┃').count(), 4, "one card for the question and its answer\n{}", d.screen());
    let message = d.answer("Хорошо");
    assert!(message.contains("next to your remark «Так можно?».\n\nМожно, но осторожно"));
    // Talking on goes on in the same card.
    d.keys("<enter>А ещё?<enter>");
    let message = d.reader.next().unwrap();
    assert!(message.contains("next to your remark «Хорошо».\n\nА ещё?"), "{message}");
    d.keys("xs");
    d.see("А ещё?");
    assert_eq!(d.orders, [Order::Stop]);
    d.reader.step(Step::End { ok: false });
    d.keys("x");
    d.miss("┃");
    d.keys("wВ целом хорошо<esc>");
    d.see("к документу целиком");
    d.keys("q");
    let (left, _) = text(d.orders.last());
    assert_eq!(left.notes, [("plan.md, the document as a whole".to_string(), "В целом хорошо".to_string())]);
}

#[test]
fn nothing_jumps() {
    let long: String = (0..60).map(|i| format!("Абзац номер {i} со своими словами.\n\n")).collect();
    let mut d = Desk::new(&[("a.md", &long)], (100, 30), true);
    d.keys("/номер 30<enter>");
    let place = d.see("Абзац номер 30");
    // Text above gets longer, then shorter than what is hidden above the screen.
    d.edit("a.md", &long.replace("Абзац номер 5 со", "Абзац номер 5\n\nи ещё\n\nи ещё\n\nсо"));
    assert_eq!(d.see("Абзац номер 30"), place);
    d.edit("a.md", &long[long.find("Абзац номер 28").unwrap()..]);
    assert_eq!(d.see("Абзац номер 30"), place);
    d.edit("a.md", &long);
    assert_eq!(d.see("Абзац номер 30"), place);
    // While the user writes, nothing at all moves: neither the text nor the other cards.
    d.keys("<esc><up><enter>Заметка<enter><down><enter>Пишу");
    let place = d.see("Абзац номер 30");
    d.reader.next().unwrap();
    d.edit("a.md", &long.replace("Абзац номер 29 со", "Абзац номер 29\n\nи ещё\n\nсо"));
    d.reader.step(Step::Text("раз\nдва\nтри\nчетыре\nпять"));
    d.draw();
    assert_eq!(d.see("Абзац номер 30"), place, "{}", d.screen());
    d.miss("и ещё");
    d.see("Пишу");
    d.keys("<esc>");
    assert_eq!(d.see("Абзац номер 30"), place);
    d.see("и ещё");
    d.see("пять");
}

#[test]
fn state_survives() {
    let mut d = plan((100, 40), true);
    d.reader.remark("Третий абзац", "Он последний?", &["Да".into(), "Нет".into()]);
    d.keys("<down>v<ctrl+right><shift+ctrl+right><enter>Заметка<esc><down><enter>Отправлено<enter><down><down><enter>Стоит<enter>");
    d.answer("Ответ агента");
    d.reader.next().unwrap();
    assert!(d.reader.unsaved());
    let state = d.reader.state();
    assert!(!d.reader.unsaved());
    let json = to_json(&state);
    assert_eq!(from_json(&json), state);
    // Another day: the file has changed a little, the program has started again.
    let new = format!("Вступление.\n\n{}", PLAN.replace("собрать ядро", "собрать быстрое ядро"));
    let mut d = Desk::new(&[("other.md", "x"), ("plan.md", &new)], (100, 50), true);
    let mut state = from_json(&json);
    state[0].path = d.folder.join("plan.md");
    d.reader.restore(state);
    d.reader.open(&[PathBuf::from("plan.md")], true).unwrap();
    d.draw();
    for words in ["Заметка", "не отправлена", "Ответ агента", "остановлено", "Он последний?", "1  Да"] {
        d.see(words);
    }
    assert!(d.reader.next().is_none(), "nothing goes out by itself");
    d.keys("<esc>");
    let (left, _) = text(d.orders.last());
    assert_eq!(left.notes.len(), 2);
    assert!(left.notes[0].0.contains("at the words «абзац о»"), "{left:?}");
    // The document opens again with its notes, the old ones have gone out.
    d.reader.open(&[PathBuf::from("plan.md")], true).unwrap();
    d.draw();
    d.see("ушло агенту, ответ в чате");
    d.reader.private(true);
    assert!(d.reader.state().is_empty());
}

#[test]
fn words_are_marked_by_keys_and_by_mouse() {
    let mut d = plan((100, 40), true);
    d.keys("<down>v<ctrl+right><shift+ctrl+right><shift+ctrl+right>");
    let chosen = Look::default();
    let _ = chosen;
    let marked = |d: &Desk| -> String {
        let row = d.see("Первый абзац").1;
        d.text[row].chars().zip(&d.inks[row]).filter(|(_, i)| i.bg != NONE).map(|(c, _)| c).collect()
    };
    assert_eq!(marked(&d), "абзац о б");
    assert_eq!(d.reader.picked_text().as_deref(), Some("абзац о б"));
    d.keys("<shift+right><enter>Какой?<enter>");
    let message = d.reader.next().unwrap();
    assert!(message.contains("at the words «абзац о бы»"), "{message}");
    d.reader.step(Step::End { ok: true });

    let mut d = plan((100, 40), true);
    let (x, y) = d.see("длиннее");
    d.mouse(Mouse::Press { x, y }).mouse(Mouse::Drag { x: x + 3, y }).mouse(Mouse::Drag { x: x + 6, y }).mouse(Mouse::Release { x: x + 6, y });
    d.see("Enter заметка к выделенному");
    assert_eq!(d.reader.picked_text().as_deref(), Some("длиннее"));
    assert!(d.reader.picked_here(x + 6, y));
    assert!(!d.reader.picked_here(0, y));
    let (first, above) = d.see("Первый абзац");
    assert!(!d.reader.picked_here(first, above));
    d.keys("<enter>Насколько?<enter>");
    assert!(d.reader.next().unwrap().contains("at the words «длиннее»"));
    // A click only moves the cursor.
    let (x, y) = d.see("выпустить");
    d.mouse(Mouse::Press { x, y }).mouse(Mouse::Release { x, y });
    assert!(d.text[y].contains('▌'));
    // Without a range the word under the cursor counts.
    d.keys("v<right><right>");
    assert_eq!(d.reader.picked_text().as_deref(), Some("выпустить"));
    d.reader.clear_pick();
    assert!(d.reader.picked_text().is_none());
    d.keys("v<right><right><enter>Когда?<enter>");
    d.reader.step(Step::End { ok: true });
    assert!(d.reader.next().unwrap().contains("at the words «выпустить»"));
    // In a table the quote has all its cells.
    let mut d = Desk::new(&[("t.md", "| Имя | Число |\n|---|---:|\n| раз 🚀 | 10 |\n| два | 20 |\n")], (80, 24), false);
    let ((x, y), (x2, y2)) = (d.see("раз"), d.see("20"));
    d.mouse(Mouse::Press { x, y }).mouse(Mouse::Drag { x: x2 + 1, y: y2 }).mouse(Mouse::Release { x: x2 + 1, y: y2 }).keys("<enter>?<enter>");
    let message = d.reader.next().unwrap();
    assert!(message.contains("«раз 🚀 10 два 20»"), "{message}");
}

#[test]
fn search_and_contents() {
    let long: String = (0..40).map(|i| format!("## Раздел {i}\n\nТекст раздела {i}, а слово Искомое стоит в {}.\n\n", if i % 10 == 3 { "нём" } else { "другом" })).collect::<String>().replace("Искомое стоит в другом", "просто");
    let mut d = Desk::new(&[("long.md", &long)], (170, 40), false);
    d.see("▸");
    d.keys("/искомОЕ");
    d.see("/искомОЕ");
    d.see("Раздел 3");
    assert_ne!(d.ink("Искомое").bg, NONE);
    d.keys("<enter>n");
    let row = |d: &Desk| d.text.iter().find(|r| r.contains("▌  ")).unwrap().clone();
    assert!(row(&d).contains("раздела 13"), "{}", d.screen());
    d.keys("n");
    assert!(row(&d).contains("раздела 23"));
    d.keys("N");
    assert!(row(&d).contains("раздела 13"));
    // Esc ends the search first, then `n` means something else.
    d.keys("<esc>n");
    assert!(d.reader.is_open());
    d.see("ничего не ждёт");
    // A click into the contents.
    let (x, y) = (6, d.text.iter().position(|r| r.chars().take(20).collect::<String>().contains("Раздел 16")).unwrap());
    d.mouse(Mouse::Press { x, y }).mouse(Mouse::Release { x, y });
    assert!(row(&d).contains("Раздел 16"));
    d.keys("<tab>");
    assert!(row(&d).contains("Раздел 17"));
    d.keys("<shift+tab><shift+tab>");
    assert!(row(&d).contains("Раздел 15"));
    d.keys("<end>");
    assert!(row(&d).contains("раздела 39"));
    d.see("100%");
    d.keys("<home>/нету");
    d.see("/нету  Нет слов «нету»");
    // What was found with fewer letters is not the place to stay.
    d.keys("<esc>/слово иском");
    assert!(row(&d).contains("раздела 3"));
    d.keys("<back><back><back><back><back><back>");
    assert!(row(&d).contains("раздела 0"));
    d.keys("<esc>");
    assert!(row(&d).contains("Раздел 0"));
}

#[test]
fn links_and_back() {
    let a = "# А\n\nСм. [второй файл](docs/b.md#часть-два) здесь.\n\n[сайт](https://example.org/x) и [код](src/main.rs#L12) и [вниз](#конец)\n\nПлохо: [сеть](//host/x.md), [сеть](\\\\\\\\host\\\\x.md), [js](javascript:alert(1)), [файл](file:///C:/x.md), [нет](nope.md)\n\nСноска[^1].\n\n## Конец\n\n[^1]: Слова сноски.\n";
    let long: String = (0..50).map(|i| format!("Абзац {i}.\n\n")).collect();
    let b = format!("# Б\n\n{long}## Часть два\n\nВот она. [назад](../a.md)\n\n{long}");
    let mut d = Desk::new(&[("a.md", a), ("docs/b.md", &b), ("src/main.rs", "fn main() {}")], (110, 30), true);
    d.keys("<down>g");
    let top = d.see("Часть два").1;
    assert!(top <= 4, "the place is at the top\n{}", d.screen());
    d.see("docs/b.md  ");
    d.keys("<back>");
    d.see("второй файл");
    assert!(d.text.iter().any(|r| r.contains('▌') && r.contains("второй файл")));
    d.keys("<down>g");
    d.see("1 сайт   2 код   3 вниз");
    d.keys("1");
    assert_eq!(d.orders.pop(), Some(Order::Browse { url: "https://example.org/x".into() }));
    d.keys("g2");
    assert_eq!(d.orders.pop(), Some(Order::Edit { path: d.folder.join("src/main.rs"), line: 12 }));
    d.keys("g3");
    assert!(d.text.iter().any(|r| r.contains('▌') && r.contains("Конец")));
    d.keys("<back><down>");
    for i in 1..=5 {
        d.keys(&format!("g{i}"));
        assert!(d.find("Такую ссылку не открыть").is_some() || d.find("Нет файла").is_some(), "{i}\n{}", d.screen());
    }
    assert!(d.orders.is_empty(), "{:?}", d.orders);
    // A footnote, and a click on a link, but not one behind it.
    let (x, y) = d.see("вниз");
    d.mouse(Mouse::Press { x: x + 9, y }).mouse(Mouse::Release { x: x + 9, y });
    assert!(d.text[y].contains('▌'));
    let (x, y) = d.see("[1].");
    d.mouse(Mouse::Press { x, y }).mouse(Mouse::Release { x, y });
    assert!(d.text.iter().any(|r| r.contains('▌') && r.contains("Слова сноски")), "{}", d.screen());
    d.keys("e");
    assert_eq!(d.orders.pop(), Some(Order::Edit { path: d.folder.join("a.md"), line: 13 }));
    // Notes of a document that was opened by a link go out too, and only the shown one can be accepted.
    d.keys("fb.md<enter><end><up><enter>Вторая<esc>a");
    let (left, accepted) = text(d.orders.last());
    assert!(accepted);
    assert_eq!(left.files, ["a.md", "docs/b.md"]);
    assert!(left.notes[0].0.starts_with("docs/b.md:"));
}

#[test]
fn diagrams() {
    let tall: String = (0..30).map(|i| format!("  A{i}[Шаг {i}] --> A{}[Шаг {}]\n", i + 1, i + 1)).collect();
    let wide: String = (0..9).map(|i| format!("  Участник{i}->>Участник{}: очень длинное сообщение {i}\n", i + 1)).collect();
    let source = format!("# С\n\nДо.\n\n```mermaid\nflowchart TD\n{tall}```\n\nМежду.\n\n```mermaid\nsequenceDiagram\n{wide}```\n\n```mermaid\nflowchart ничего не выйдет -->\n```\n\n```wireframe\nscreen A\n```\n");
    let mut d = Desk::new(&[("s.md", &source)], (110, 40), false);
    d.see("рисую схему…");
    d.until("▸ всего ");
    d.see("Шаг 1");
    d.miss("Шаг 9 ");
    d.keys("<down><down>u");
    d.miss("▸ всего ");
    d.keys("u");
    d.see("▸ всего ");
    d.keys("<down><down>");
    d.until("двигают схему");
    let (_, y) = d.see("← → двигают схему: ");
    let before = d.text[y].clone();
    d.keys("<right><right>");
    assert_ne!(d.text[d.see("двигают схему").1], before);
    d.keys("<end>");
    d.until("эту схему умеет рисовать только браузер");
    d.see("макет экрана, рисует его браузер");
}

#[test]
fn spoilers() {
    let source = "# С\n\n<details><summary>Длинный <b>вывод</b></summary>\n\nСпрятанное слово.\n\n- пункт\n\n</details>\n\nПосле.\n";
    let mut d = Desk::new(&[("s.md", source)], (90, 24), false);
    d.see("▸ Длинный вывод");
    d.miss("Спрятанное");
    d.keys("<down><down>");
    assert!(d.text.iter().any(|r| r.contains('▌') && r.contains("После")), "{}", d.screen());
    d.keys("<up>u");
    d.see("▾ Длинный вывод");
    d.see("Спрятанное");
    d.keys("<down>u");
    d.miss("Спрятанное");
    assert!(d.text.iter().any(|r| r.contains('▌') && r.contains("Длинный вывод")), "{}", d.screen());
    // A search opens it.
    d.keys("/пункт<enter>");
    d.see("• пункт");
    let long = source.replace("Длинный", "Очень длинный и подробный, на целую строку с лишним,");
    assert!(layout(&long, 30, &Look::default()).iter().all(|row| row.len() <= 30));
}

#[test]
fn sections_with_the_same_name() {
    let many = "## 🚀\n\n## А\n\n## А\n\n## А 1\n\n## А\n\n## 🚀\n\n[к третьему](#а-2) и [к другому](#а-1-1)\n";
    let doc = inner::parse(many);
    let names: Vec<&str> = doc.blocks.iter().map(|b| b.slug.as_str()).collect();
    assert_eq!(names, ["", "а", "а-1", "а-1-1", "а-2", "-1", ""]);
    // Twenty thousand of them take no longer than other text.
    let time = std::time::Instant::now();
    inner::parse(&"## То же\n\n".repeat(20_000));
    assert!(time.elapsed() < Duration::from_secs(1), "{:?}", time.elapsed());
}

#[test]
fn the_russian_layout() {
    let mut d = plan((100, 40), true);
    d.keys(".искать<esc>о");
    assert!(d.text.iter().any(|r| r.contains('▌') && r.contains("Первый")), "{}", d.screen());
    let key = |c: char, vk: u16, shift: bool| Key { vk, shift, ..Key::new(Code::Char(c)) };
    d.reader.key(key(',', 0xbf, true));
    d.draw();
    d.see("по абзацам");
    d.reader.key(key('ф', 0x41, false));
    assert!(d.reader.is_open(), "the first key only closes the help");
    let orders = d.reader.key(key('ф', 0x41, false));
    assert!(matches!(orders.last(), Some(Order::Close { accepted: true, .. })));
}

#[test]
fn the_look_is_changed_on_the_fly() {
    let mut d = plan((100, 40), true);
    let mut look = Look::default();
    look.language(ru);
    assert!(look.color("head2", 0x123456) && look.sign("bullet", "*") && look.key("accept", "p") && look.size("column", 40));
    assert!(!look.color("nonsense", 1));
    d.reader.look(look);
    d.draw();
    d.see("* собрать ядро");
    d.see("p принять");
    assert_eq!(d.ink("Шаги").fg, 0x123456);
    assert!(d.text.iter().all(|r| !r.contains("Второй абзац про тесты и проверки, он длиннее")));
}

#[test]
fn the_file_changes_by_itself() {
    let mut d = plan((100, 40), true);
    assert!(d.reader.wait().is_none());
    d.write("plan.md", &PLAN.replace("Третий", "Четвёртый"));
    d.until("Четвёртый");
    d.see("1 правка");
    // An empty file is one that is being written.
    d.edit("plan.md", "");
    d.see("Четвёртый");
    std::fs::remove_file(d.folder.join("plan.md")).unwrap();
    d.reader.reload();
    d.see("Четвёртый");
}

#[test]
fn notes_follow_their_words() {
    let mut d = plan((100, 60), true);
    d.keys("<down>v<ctrl+right><ctrl+right><ctrl+right><shift+ctrl+right><shift+left><enter>А<esc>");
    d.keys("<down><enter>Б<esc><down><down><down><enter>В<esc>");
    // Words move inside of the block, the block moves, another block goes.
    let new = format!("Начало.\n\n{}", PLAN.replace("Первый абзац о быстрой", "Самый первый абзац: о быстрой").replace("- проверить тесты\n", ""));
    d.edit("plan.md", &new);
    let (_, y) = d.see("Самый первый абзац");
    assert!(d.text[y + 1].contains("┃ А"), "{}", d.screen());
    let (_, y) = d.see("Второй абзац");
    assert!(d.text[y + 1].contains("┃ Б"));
    let (_, y) = d.see("Шаги");
    assert!(d.text[y + 1].contains("┃ проверить тесты"), "the note goes to the heading, with the words that are gone\n{}", d.screen());
    assert!(d.text[y + 2].contains("┃ В"));
    // The words come back, and the note with them.
    d.edit("plan.md", PLAN);
    let (_, y) = d.see("проверить тесты");
    assert!(d.text[y + 1].contains("┃ В"), "{}", d.screen());
    d.keys("<esc>");
    let (left, _) = text(d.orders.last());
    assert!(left.notes[0].0.contains("«быстрой »") || left.notes[0].0.contains("«быстрой»"), "{left:?}");
}

#[test]
fn small_and_odd_screens() {
    let sample = include_str!("sample.md");
    for size in [(1, 1), (3, 2), (10, 5), (21, 8), (40, 12), (123, 7), (300, 90)] {
        let mut d = Desk::new(&[("s.md", sample), ("empty.md", "")], size, true);
        d.reader.remark("слов", "Вопрос с длинным текстом, который не влезает?", &["Да".into()]);
        d.keys("<down><down>o<enter>Текст<esc>v<right><shift+right><esc>?<esc>/а<enter>nw<esc><pgdn><pgdn><end>u<home>");
        d.reader.open(&[PathBuf::from("empty.md")], false).unwrap();
        d.draw();
        d.keys("<down><up>v<enter>Заметка<esc><tab>nou");
    }
}

#[test]
fn a_table_in_a_narrow_window() {
    let table = "| Имя | Число | Что это такое | Сколько стоит |\n|---|--:|---|---|\n| **раз** | 10 | первая строка, она длинная | сто рублей |\n| два | 20 | | даром |\n";
    let d = Desk::new(&[("t.md", table)], (60, 24), false);
    d.see("┌");
    let d = Desk::new(&[("t.md", table)], (34, 24), false);
    d.miss("┌");
    d.see("Имя  раз");
    d.see("Число  10");
    let (x, y) = d.see("Что это такое");
    assert_eq!(d.see("первая строка, она"), (x + 2, y + 1), "{}", d.screen());
    d.see("Сколько стоит  даром");
}

#[test]
fn notes_in_the_margin() {
    let long: String = (0..30).map(|i| format!("## Раздел {i}\n\nАбзац {i} со словами.\n\n")).collect();
    let mut d = Desk::new(&[("a.md", &long)], (180, 40), true);
    let before = d.see("Абзац 1 со");
    d.keys("<down><enter>Первая<esc>");
    let (x, y) = d.see("Первая");
    assert!(x > 110 && y == d.see("Абзац 0 со").1, "{}", d.screen());
    assert_eq!(d.see("Абзац 1 со"), before, "a note in the margin moves nothing");
    // The dot in the contents shows where the notes are.
    assert!(d.text.iter().any(|r| r.chars().take(40).collect::<String>().contains("Раздел 0 ●")), "{}", d.screen());
    // Two notes one after the other do not lie on each other.
    d.keys("<enter><end> слово<enter>");
    d.answer("Раз.\n\nДва.\n\nТри.\n\nЧетыре.");
    d.keys("<down><down><enter>Вторая<esc>");
    let (four, second) = (d.see("Четыре").1, d.see("Вторая").1);
    assert!(second > four && second == d.see("Абзац 1 со").1, "{}", d.screen());
    let (x, y) = d.see("Четыре");
    d.mouse(Mouse::Press { x, y }).mouse(Mouse::Release { x, y });
    assert!(d.text.iter().any(|r| r.contains('▌') && r.contains("Абзац 0")), "{}", d.screen());
}

#[test]
fn a_private_chat_opens_no_browser() {
    let mut d = plan((100, 40), true);
    d.reader.private(true);
    d.keys("b");
    d.see("В приватном чате браузер не открывается");
    assert!(d.orders.is_empty());
    assert!(d.reader.wait().unwrap() <= Duration::from_secs(5));
}
