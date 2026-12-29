// SPDX-License-Identifier: Apache-2.0
#[repr(C)]
struct Printed {
    breaks: u64,
    last: u64,
}

#[repr(C)]
#[derive(Default)]
struct OutputSpan {
    first: u64,
    end: u64,
    lines: u64,
}

unsafe extern "C" {
    fn zarya_printed(p: &mut Printed, data: *const u8, n: usize);
    fn zarya_output(
        span: &mut OutputSpan, text: *const u8, n: usize, dst: *mut u8, cap: usize,
        bytes: u64, lines: u64,
    ) -> bool;
}

pub(super) fn printed(breaks: usize, line: usize, data: &[u8]) -> (usize, usize) {
    let mut p = Printed { breaks: breaks as u64, last: line as u64 };
    unsafe { zarya_printed(&mut p, data.as_ptr(), data.len()) };
    crate::blood::check_trap();
    (p.breaks as usize, p.last as usize)
}

pub(super) fn render(text: &str, bytes: usize, lines: usize) -> (String, usize, usize) {
    let mut span = OutputSpan::default();
    let mut dst = vec![0u8; text.len()];
    let ok = unsafe {
        zarya_output(&mut span, text.as_ptr(), text.len(), dst.as_mut_ptr(), dst.len(),
            bytes as u64, lines as u64)
    };
    crate::blood::check_trap();
    assert!(ok && span.first <= span.end && span.end <= text.len() as u64);
    dst.truncate(span.end as usize);
    let text = String::from_utf8(dst).expect("UTF-8 from Blood output");
    let from = span.first as usize;
    assert!(text.is_char_boundary(from));
    (text, from, span.lines as usize)
}

#[cfg(test)]
mod tests {
    use super::super::{visible, visible_rust};
    use super::printed;

    #[test]
    fn output_windows_and_progress() {
        let cases: &[&[u8]] = &[
            b"", b"\n\n", b"\r\n\r\nabc\n \n", b"x\r1\r2\r3\r4\r \r\n",
            b"a\x1b]foo\x07\x1b[32mfoo\x1b[0m\nq\x1b]oops\x1b\\!",
            "Начало\x1b(Ж🚀\r\nend\x1b🚀\x1b".as_bytes(),
            "0\r1\r2\r3\r4\r\u{2002}\r\t\r\nЖЖЖ\n".as_bytes(),
            b"\xff\xfa\x1b[31m\xaa\n\x80\n", b"x\x1b[123\nz\x1b]\n",
        ];
        for &raw in cases {
            for lines in [0, 1, 3, 2000] {
                for bytes in [0, 1, 2, 3, 4, 17, 50 * 1024] {
                    assert_eq!(visible(raw, bytes, lines), visible_rust(raw, bytes, lines),
                        "{raw:?} {bytes} {lines}");
                }
            }
        }
        let raw = cases.concat().repeat(500);
        for n in [1, 3, 64, 4096] {
            let (mut breaks, mut last) = (0, 0);
            for chunk in raw.chunks(n) { (breaks, last) = printed(breaks, last, chunk); }
            assert_eq!(breaks, raw.iter().filter(|&&c| c == b'\n').count());
            assert_eq!(last, raw.rsplit(|&c| c == b'\n').next().unwrap().len());
        }
        assert_eq!(visible(&raw, 51200, 2000), visible_rust(&raw, 51200, 2000));
    }

    #[test]
    #[ignore = "paired release timing"]
    fn measure_output() {
        use std::{hint::black_box, time::Instant};
        for line in ["node/1234  compiled successfully — 📦\n",
                     "\x1b[94mbuild\x1b[0m 0%\r1%\r6%\r50%\r100% done\r\n"] {
            let data = line.repeat(2400);
            let data = data.as_bytes();
            assert_eq!(visible(data, 51200, 2000), visible_rust(data, 51200, 2000));
            for f in [visible_rust, visible] {
                let start = Instant::now();
                for _ in 0..250 { black_box(f(black_box(data), 51200, 2000)); }
                eprintln!("{} bytes {:?}/call", data.len(), start.elapsed() / 250);
            }
        }
    }
}
