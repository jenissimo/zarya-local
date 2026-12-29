//! A palette change travels through the grid in staggered ribbons.
//! Keep the terminal defaults until the wave has crossed the window.
use super::{NONE, Screen, Tube};

const SWEEP: f64 = 520.0;
type Inks = (u32, u32);

#[derive(Default)]
pub struct Palette {
    tube: Option<Tube>,
    base: Inks,
    accent: u32,
    painted: Option<Inks>,
    wave: Option<Wave>,
    backgrounds: Vec<u32>,
}

struct Wave {
    start: f64,
    size: (usize, usize),
    // Only colors, never the chat text. A second keystroke starts from the
    // visible intermediate frame instead of flashing the abandoned theme.
    from: Vec<Inks>,
    backgrounds: Vec<u32>,
}

fn resolve(color: u32, default: u32) -> u32 {
    if color >= NONE { default } else { color }
}

fn mix(a: u32, b: u32, t: u32) -> u32 {
    let channel = |mask| (((a & mask) * (16 - t) + (b & mask) * t) >> 4) & mask;
    channel(0xff00ff) | channel(0x00ff00)
}

fn light(rgb: u32) -> u32 {
    (3 * (rgb >> 16 & 255) + 6 * (rgb >> 8 & 255) + (rgb & 255)) / 10
}

impl Palette {
    pub fn back(&self) -> u32 { self.base.1 }

    pub fn change(&mut self, screen: &Screen, tube: Option<Tube>, back: u32, text: u32, accent: u32, now: f64) {
        let shade = |ink| tube.as_ref().map_or(ink, |t| t.shade(ink));
        let base = (shade(text), shade(back));
        let accent = shade(accent);
        if self.tube == tube && self.base == base && self.accent == accent {
            return;
        }
        self.wave = self.painted.filter(|&(fg, bg)| fg < NONE && bg < NONE && base.0 < NONE && base.1 < NONE)
            .map(|(fg, bg)| Wave {
                start: now,
                size: (screen.w, screen.h),
                backgrounds: std::mem::take(&mut self.backgrounds),
                from: screen.shown.iter().map(|c| (resolve(c.fg, fg), resolve(c.bg, bg))).collect(),
            });
        self.tube = tube;
        self.base = base;
        self.accent = accent;
    }

    pub fn draw(&mut self, screen: &mut Screen, lively: bool, now: f64, paint: impl FnOnce(u32, u32)) -> bool {
        // Save the role of each background before shading. A moving selection
        // or closing picker must react to input immediately, even mid-wave.
        self.backgrounds.clear();
        self.backgrounds.extend(screen.cells.iter().map(|cell| cell.bg));
        if let Some(tube) = &self.tube { screen.through(tube); }
        if lively && let Some(wave) = &self.wave && wave.size == (screen.w, screen.h)
            && now - wave.start < SWEEP && screen.w > 0 && screen.h > 0 {
            wave.apply(screen, self, (now - wave.start) / SWEEP);
            return true;
        }
        self.wave = None;
        // Some terminal hosts ignore OSC 11. Light themes must still have
        // dark text on paper, even if the terminal itself remains dark.
        if self.base.1 < NONE && light(self.base.1) > light(self.base.0) {
            for cell in &mut screen.cells {
                cell.bg = resolve(cell.bg, self.base.1);
                if cell.ch != 32 || cell.attr != 0 {
                    cell.fg = resolve(cell.fg, self.base.0);
                }
            }
        }
        if self.painted != Some(self.base) {
            paint(self.base.1, self.base.0);
            self.painted = Some(self.base);
        }
        false
    }
}

impl Wave {
    fn apply(&self, screen: &mut Screen, palette: &Palette, time: f64) {
        let (w, h) = self.size;
        // Group columns so large blank areas still compress into few SGR runs.
        let ribbon = w.div_ceil(32);
        let mut ink = (NONE, NONE);
        for (i, (cell, &old)) in screen.cells.iter_mut().zip(&self.from).enumerate() {
            if cell.ch == 0 {
                (cell.fg, cell.bg) = ink;
                continue;
            }
            if self.backgrounds.get(i) != Some(&palette.backgrounds[i]) {
                ink = (resolve(cell.fg, palette.base.0), resolve(cell.bg, palette.base.1));
                (cell.fg, cell.bg) = ink;
                continue;
            }
            let x = i % w;
            let drop = [0, 3, 2, 5, 1, 4, 6, 2, 0, 4, 1][x / ribbon % 11];
            let delay = 0.42 * x as f64 / w as f64 + 0.28 * (i / w) as f64 / h as f64 + 0.014 * drop as f64;
            let t = (((time - delay) / 0.21).clamp(0.0, 1.0) * 16.0).round() as u32;
            let new = (resolve(cell.fg, palette.base.0), resolve(cell.bg, palette.base.1));
            // Switch polarity as a pair. Mixing dark ink on white into white
            // on black would make the words disappear at the halfway point.
            let invert = (light(old.0) > light(old.1)) != (light(new.0) > light(new.1));
            let step = if invert { if t < 8 { 0 } else { 16 } } else { t };
            let mut bg = mix(old.1, new.1, step);
            if (5..=11).contains(&t) && palette.accent < NONE && cell.bg >= NONE {
                bg = mix(bg, palette.accent, 4 - t.abs_diff(8));
            }
            let fg = if cell.ch == 32 && cell.attr == 0 { NONE } else { mix(old.0, new.0, step) };
            ink = (fg, bg);
            (cell.fg, cell.bg) = ink;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::{SWEEP, light};
    use crate::screen::{BOLD, NONE, Palette, Screen, Style, Tube};

    fn start(w: usize, h: usize) -> (Palette, Screen) {
        let mut screen = Screen::new(w, h);
        let mut palette = Palette::default();
        palette.change(&screen, None, 0x102030, 0xffffff, 0xff0088, 0.0);
        assert!(!palette.draw(&mut screen, true, 0.0, |bg, fg| assert_eq!((bg, fg), (0x102030, 0xffffff))));
        screen.frame();
        (palette, screen)
    }

    fn no_paint(_: u32, _: u32) { panic!("changed terminal defaults early"); }

    #[test]
    fn wave_moves_across_rows_and_columns_without_changing_text() {
        let (mut palette, mut screen) = start(100, 30);
        palette.change(&screen, None, 0x002244, 0xffeedd, 0x3399ff, 0.0);
        screen.text(0, 0, "言Z", Style::new(0xc0ffee).bold());
        screen.cursor = (4, 2);
        assert!(palette.draw(&mut screen, true, 0.24 * SWEEP, no_paint));
        assert_eq!(screen.cells[0].bg, 0x002244);
        assert_eq!(screen.cells[1].bg, screen.cells[0].bg);
        assert_eq!(screen.cells[0].ch, '言' as u32);
        assert_eq!(screen.cells[1].ch, 0);
        assert_eq!(screen.cells[2].ch, 'Z' as u32);
        assert_eq!(screen.cells[2].attr, BOLD);
        assert_eq!(screen.cursor, (4, 2));
        assert_eq!(screen.cells[99].bg, 0x102030);
        assert_eq!(screen.cells[2900].bg, 0x102030);
        screen.frame();
        screen.clear();
        // Clicking Enter on the previewed theme cannot restart its clock.
        palette.change(&screen, None, 0x002244, 0xffeedd, 0x3399ff, 300.0);
        assert!(!palette.draw(&mut screen, true, SWEEP, |bg, fg| assert_eq!((bg, fg), (0x002244, 0xffeedd))));
        assert!(screen.cells.iter().all(|c| c.bg == NONE));
        assert!(!palette.draw(&mut screen, true, SWEEP + 1.0, no_paint));
    }

    #[test]
    fn quick_preview_resumes_visible_colors_and_calm_or_resize_finishes() {
        let (mut palette, mut screen) = start(50, 10);
        palette.change(&screen, None, 0x110022, 0xffffff, 0xff11cc, 0.0);
        assert!(palette.draw(&mut screen, true, 250.0, no_paint));
        screen.frame();
        let partial: Vec<_> = screen.cells.iter().map(|c| c.bg).collect();
        assert!(partial.iter().any(|&bg| bg != 0x102030 && bg != 0x110022));
        screen.clear();
        palette.change(&screen, None, 0x222222, 0xffffff, 0xfedcba, 250.0);
        assert!(palette.draw(&mut screen, true, 250.0, no_paint));
        assert!(partial.iter().eq(screen.cells.iter().map(|c| &c.bg)));
        screen.clear();
        assert!(!palette.draw(&mut screen, false, 260.0, |bg, _| assert_eq!(bg, 0x222222)));
        assert!(!palette.draw(&mut screen, true, 270.0, no_paint));
        palette.change(&screen, None, 0x123456, 0xffffff, 0xffaa22, 300.0);
        let mut resized = Screen::new(10, 50);
        assert!(!palette.draw(&mut resized, true, 300.0, |bg, _| assert_eq!(bg, 0x123456)));
        palette.change(&resized, None, NONE, 0xffffff, 0xaa2244, 350.0);
        assert!(!palette.draw(&mut resized, true, 350.0, |bg, _| assert_eq!(bg, NONE)));
    }

    #[test]
    fn selection_follows_the_key_before_the_wave() {
        let (mut palette, mut screen) = start(20, 3);
        let highlight = Style::new(0x010203).on(0xffeedd);
        screen.text(12, 1, "a", highlight);
        palette.draw(&mut screen, true, 0.0, no_paint);
        screen.frame();
        palette.change(&screen, None, 0x211020, 0xffeedd, 0xff0088, 0.0);
        screen.clear();
        screen.text(12, 2, "b", highlight);
        assert!(palette.draw(&mut screen, true, 1.0, no_paint));
        assert_eq!(screen.cells[32].bg, 0x211020);
        assert_eq!(screen.cells[52].bg, 0xffeedd);
        assert_eq!(screen.cells[53].bg, 0x102030);
    }

    #[test]
    fn crossing_light_and_dark_preserves_contrast() {
        let (mut palette, mut screen) = start(100, 10);
        palette.change(&screen, Tube::new(&[0xffffff, 0x000000], 0xff3b4f), 0, 0xffffff, 0x999999, 0.0);
        for y in 0..screen.h {
            screen.text(0, y, &"x".repeat(screen.w), Style::new(0xffffff));
        }
        assert!(palette.draw(&mut screen, true, SWEEP * 0.52, no_paint));
        assert!(screen.cells.iter().all(|c| light(c.fg).abs_diff(light(c.bg)) >= 160));
        screen.clear();
        screen.text(0, 0, "!", Style::new(0xff3b4f));
        assert!(!palette.draw(&mut screen, true, SWEEP, |bg, fg| assert_eq!((bg, fg), (0xffffff, 0))));
        assert_eq!(screen.cells[0].fg, 0xff3b4f);
        assert!(screen.cells.iter().all(|c| c.bg == 0xffffff));
    }
}
