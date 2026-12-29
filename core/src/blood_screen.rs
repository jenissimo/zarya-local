// SPDX-License-Identifier: Apache-2.0
//! Pass the two grids in place. The reusable output buffer stays initialized
//! to its high-water mark so an unchanged frame pays for neither a copy nor a fill.
use super::{Cell, Screen, width};
use crate::blood::check_trap;
use std::sync::OnceLock;

#[repr(C)]
#[derive(Default)]
struct Frame {
    width: u64,
    x: u64,
    y: u64,
    last_x: u64,
    last_y: u64,
    index: u64,
    used: u64,
    pen: u64,
    fg: u32,
    bg: u32,
    attr: u32,
    bare: bool,
}
const _: () = assert!(size_of::<Frame>() == 80 && align_of::<Frame>() == 8);
const _: () = assert!(size_of::<Cell>() == 16 && align_of::<Cell>() == 4);
const _: () = assert!(super::BOLD == 1 && super::ITALIC == 2 && super::UNDERLINE == 4 && super::STRIKE == 8);

unsafe extern "C" {
    fn zarya_frame(f: &mut Frame, cells: *const Cell, n: usize, shown: *mut Cell, m: usize,
                   widths: *const u8, count: usize, out: *mut u8, cap: usize) -> bool;
    #[cfg(any(windows, test))]
    fn zarya_osc(title: bool, text: *const u8, n: usize, back: u32, fg: u32, out: *mut u8, cap: usize) -> u64;
}

// The reader and Lua can write arbitrary scalars directly into the grid.
// Share the reader's precise width rules without a callback per glyph.
fn make_widths() -> Box<[u8]> {
    let mut widths = vec![0u8; 0x110000 / 4];
    for (i, packed) in widths.iter_mut().enumerate() {
        for offset in 0..4 {
            let cp = (4 * i + offset) as u32;
            *packed |= (char::from_u32(cp).map_or(1, width) as u8) << (2 * offset);
        }
    }
    widths.into_boxed_slice()
}

pub(crate) fn glyph_widths() -> &'static [u8] {
    static WIDTHS: OnceLock<Box<[u8]>> = OnceLock::new();
    WIDTHS.get_or_init(make_widths)
}

pub(super) fn frame(screen: &mut Screen) -> &[u8] {
    let widths = glyph_widths();
    let mut f = Frame {
        width: screen.w as u64, x: screen.cursor.0 as u64, y: screen.cursor.1 as u64,
        last_x: screen.shown_cursor.0 as u64, last_y: screen.shown_cursor.1 as u64,
        bare: screen.bare, ..Frame::default()
    };
    let out = &mut screen.out;
    if out.is_empty() { out.resize(screen.cells.len() + 1024, 0); }
    loop {
        // SAFETY: the writable grid, output buffer and descriptor are disjoint.
        // All slices are borrowed only for this call and have element counts.
        let done = unsafe {
            zarya_frame(&mut f, screen.cells.as_ptr(), screen.cells.len(), screen.shown.as_mut_ptr(),
                        screen.shown.len(), widths.as_ptr(), widths.len(), out.as_mut_ptr(), out.len())
        };
        check_trap();
        if done {
            screen.shown_cursor = (f.last_x as usize, f.last_y as usize);
            return &out[..f.used as usize];
        }
        out.resize(out.len() * 2, 0);
    }
}

#[cfg(any(windows, test))]
pub(crate) fn osc<'a>(title: Option<&str>, back: u32, fg: u32, out: &'a mut [u8]) -> &'a [u8] {
    let text = title.unwrap_or_default();
    // SAFETY: immutable title and uniquely borrowed output, no escaping pointers.
    let n = unsafe {
        zarya_osc(title.is_some(), text.as_ptr(), text.len(), back, fg, out.as_mut_ptr(), out.len())
    };
    check_trap();
    &out[..n as usize]
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::screen::{NONE, Palette, Style, Tube, cascade::Palette as RustPalette};
    use std::hint::black_box;
    use std::time::Instant;

    #[test]
    fn osc_keeps_terminal_color_format_and_bel() {
        let mut out = [0; 128];
        for (bg, fg) in [(0, 1), (0x123456, 0xffffff), (0xffffff, NONE), (3, u32::MAX)] {
            assert_eq!(osc(None, bg, fg, &mut out), format!("\x1b]11;#{bg:06x}\x07\x1b]10;#{fg:06x}\x07").as_bytes());
        }
        assert_eq!(osc(None, NONE, 0, &mut out), b"\x1b]111\x07\x1b]110\x07");
        assert_eq!(osc(Some("Заря 🌍"), 0, 0, &mut out), "\x1b]0;Заря 🌍\x07".as_bytes());
    }

    fn scene(w: usize, h: usize) -> Screen {
        let mut s = Screen::new(w, h);
        let lines = [
            "Заря  ·  текущий запрос   ▏  输入，日本語  🌔  ответ",
            "  ↳ grep   src/main.rs    fn main() { println!(\"hello\"); }",
            "    123/456  ████████▒▒▒▒  2.4 MB/s     ♥ 예시 текст 🎨",
            "⠹  preparing response…   128 tokens  ·  37.5 tok/s",
        ];
        for y in 0..h {
            let mut x = 0;
            for ch in lines[y % lines.len()].chars() {
                let attr = ((x / 9 + y) % 16) as u32;
                let fg = [NONE, 0x123456, 0xfedcba, 0xff3b4f][(y + x / 12) % 4];
                let bg = if y % 6 == 5 { 0x141943 } else { NONE };
                x += s.put(x, y, ch, Style { fg, bg, attr });
            }
        }
        s
    }

    fn same(a: &mut Screen, b: &mut Screen) {
        let left = a.rust_frame();
        let right = b.frame();
        if left != right {
            let i = left.iter().zip(right).position(|(l, r)| l != r).unwrap_or(left.len().min(right.len()));
            panic!("ANSI byte {i}: {:?} != {:?}", &left[i..(i + 32).min(left.len())], &right[i..(i + 32).min(right.len())]);
        }
        assert!(a.shown == b.shown);
        assert_eq!(a.shown_cursor, b.shown_cursor);
    }

    #[test]
    fn byte_exact_cursor_effects_and_untrusted_cells() {
        for (w, h) in [(0, 0), (1, 1), (3, 9), (132, 44)] {
            let (mut a, mut b) = (scene(w, h), scene(w, h));
            same(&mut a, &mut b);
            same(&mut a, &mut b);
            for i in 0..32 {
                a.bare = i % 3 == 2;
                a.cursor = (i * 9, i * 4);
                if i % 4 == 0 {
                    // Lua can supply controls, invalid scalars and combining
                    // marks in any cell, independent of the reader's layout.
                    let glyphs = [0, 7, 27, 127, 159, 160, 0x301, 0x200d, 0xd800, 0x10ffff, 0x110000, 0x1f41d, 0x4e2d, u32::MAX];
                    a.over(|s| {
                        for (j, cell) in s.cells.iter_mut().enumerate() {
                            cell.ch = glyphs[(i + j) % glyphs.len()];
                            cell.fg = [NONE, 0, 1, 0xffffff, 0xfeffffff][j % 5];
                            cell.bg = (j * 91) as u32;
                            cell.attr = (j % 32) as u32;
                        }
                    });
                }
                b.cells.copy_from_slice(&a.cells);
                b.bare = a.bare;
                b.cursor = a.cursor;
                same(&mut a, &mut b);
            }
        }
    }

    #[test]
    fn palette_and_ansi_match_through_interruptions_and_resize() {
        let (mut a, mut b) = (Screen::new(103, 29), Screen::new(103, 29));
        let (mut old, mut new) = (RustPalette::default(), Palette::default());
        let mut base = scene(a.w, a.h);
        for k in 0..100 {
            let now = f64::from(k) * 16.625;
            if k == 51 {
                (a, b) = (Screen::new(29, 103), Screen::new(29, 103));
                base = scene(a.w, a.h);
            }
            if matches!(k, 0 | 3 | 19 | 23 | 46 | 53 | 90) {
                let stops = match k {
                    3 => vec![0xffffff, 0, 0x193844],
                    19 | 23 => vec![0, 0x335577, 0xefedca, 0xffffff],
                    53 => vec![0xffffff, 0],
                    _ => vec![],
                };
                let (t1, t2) = (Tube::rust_new(&stops, 0xff3b4f), Tube::new(&stops, 0xff3b4f));
                assert!(t1 == t2);
                let bg = if k == 90 { NONE } else { 0x102030 };
                old.change(&a, t1, bg, 0xffffff, 0xff3b4f, now);
                new.change(&b, t2, bg, 0xffffff, 0xff3b4f, now);
                assert_eq!(old.back(), new.back());
            }
            a.cells.copy_from_slice(&base.cells);
            a.cells[k as usize].bg = 0xaabbcc;
            b.cells.copy_from_slice(&a.cells);
            let (mut p, mut q) = (None, None);
            let active = old.draw(&mut a, k != 43, now, |bg, fg| p = Some((bg, fg)));
            assert_eq!(new.draw(&mut b, k != 43, now, |bg, fg| q = Some((bg, fg))), active, "frame {k}");
            assert_eq!(p, q, "frame {k}");
            assert!(a.cells == b.cells, "palette mismatch at frame {k}, cell {:?}", a.cells.iter().zip(&b.cells).position(|(x, y)| x != y));
            same(&mut a, &mut b);
        }
    }

    fn measure<const BLOOD: bool>(kind: &str, n: usize) -> (u128, usize) {
        let mut s = scene(132, 44);
        let base = s.cells.clone();
        let (mut a, mut b) = (RustPalette::default(), Palette::default());
        if BLOOD {
            b.change(&s, None, 0x202020, 0xffffff, 0xf04070, 0.0);
            b.draw(&mut s, true, 0.0, |_, _| {});
            s.frame();
        } else {
            a.change(&s, None, 0x202020, 0xffffff, 0xf04070, 0.0);
            a.draw(&mut s, true, 0.0, |_, _| {});
            s.rust_frame();
        }
        let mut bytes = 0;
        let begin = Instant::now();
        for i in 0..n {
            match kind {
                "sparse" => s.cells[17].ch = (65 + i % 2) as u32,
                "full" => s.shown.fill(Cell { ch: 1, ..Cell::default() }),
                "cascade" => {
                    s.cells.copy_from_slice(&base);
                    let now = (i * 17) as f64;
                    if i % 32 == 0 {
                        let bg = if i % 64 == 0 { 0x122044 } else { 0x202020 };
                        if BLOOD { b.change(&s, None, bg, 0xffffff, 0xf04070, now); }
                        else { a.change(&s, None, bg, 0xffffff, 0xf04070, now); }
                    }
                    if BLOOD { b.draw(&mut s, true, now, |_, _| {}); }
                    else { a.draw(&mut s, true, now, |_, _| {}); }
                }
                _ => {}
            }
            let data = if BLOOD { s.frame() } else { s.rust_frame() };
            bytes += black_box(data).len();
        }
        (begin.elapsed().as_nanos() / n as u128, bytes)
    }

    #[test]
    #[ignore = "release frame benchmark, no Windows console I/O"]
    fn frame_speed() {
        let start = Instant::now();
        let table = black_box(make_widths());
        eprintln!("one-time width lookup: {:?}, {} bytes", start.elapsed(), table.len());
        for (kind, n) in [("idle", 1500), ("sparse", 1500), ("full", 150), ("cascade", 192)] {
            let (mut rust, mut blood) = ([0; 5], [0; 5]);
            let mut bytes = 0;
            for i in 0..5 {
                let (a, b) = if i % 2 == 0 { (measure::<false>(kind, n), measure::<true>(kind, n)) }
                else { let b = measure::<true>(kind, n); (measure::<false>(kind, n), b) };
                assert_eq!(a.1, b.1);
                bytes = a.1 / n;
                (rust[i], blood[i]) = (a.0, b.0);
            }
            rust.sort_unstable();
            blood.sort_unstable();
            eprintln!("{kind} {bytes} bytes/frame, ns/frame: Rust {}, Blood {}", rust[2], blood[2]);
        }
    }
}
