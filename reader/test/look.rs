//! Only shows screens: cargo test --test look -- --nocapture
mod help;
use help::*;

#[test]
fn screens() {
    let text = std::fs::read_to_string(concat!(env!("CARGO_MANIFEST_DIR"), "/test/sample.md")).unwrap();
    for size in [(100, 34), (170, 40)] {
        let mut d = Desk::new(&[("PLAN.md", &text)], size, true);
        println!("{}\n{}", "=".repeat(size.0), d.screen());
        d.reader.remark("слой", "Брать слой или ветку?", &["Слой".into(), "Ветку".into()]);
        d.keys("<tab><down><enter>Почему так?<enter>");
        d.answer("Потому что **быстрее**.\n\n- раз\n- два");
        d.keys("<down><enter>Ещё одна мысль<esc>");
        println!("{}\n{}", "=".repeat(size.0), d.screen());
        d.edit("PLAN.md", &text.replace("быстро", "очень быстро и дёшево"));
        d.keys("n<pgdn>");
        d.until("┌");
        println!("{}\n{}", "=".repeat(size.0), d.screen());
        d.keys("?");
        println!("{}\n{}", "=".repeat(size.0), d.screen());
    }
}
