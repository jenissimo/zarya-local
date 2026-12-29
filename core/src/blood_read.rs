// SPDX-License-Identifier: Apache-2.0
//! Read text in fixed-size blocks. The response and the fingerprint are
//! independent of how the operating system splits large reads.
use super::{BYTES, LINES, Page};
use std::hash::{DefaultHasher, Hasher};
use std::io::{self, Read};

pub(super) const BLOCK: usize = 1 << 16;

#[repr(C)]
#[derive(Default)]
struct ReadWindow {
    start: u64,
    stop: u64,
    lines: u64,
    breaks: u64,
    first: u64,
    width: u64,
    used: u64,
    cr: bool,
    clipped: bool,
}
const _: () = assert!(size_of::<ReadWindow>() == 64 && align_of::<ReadWindow>() == 8);

unsafe extern "C" {
    fn zarya_read(w: &mut ReadWindow, data: *const u8, len: usize, out: *mut u8, cap: usize);
    fn blood_last_trap_code() -> i32;
}

impl ReadWindow {
    fn feed(&mut self, data: &[u8], out: &mut [u8]) {
        // SAFETY: the header declares two pointer/size_t pairs. The slices
        // are disjoint and Blood borrows them only for this synchronous call.
        unsafe { zarya_read(self, data.as_ptr(), data.len(), out.as_mut_ptr(), out.len()) };
        // SAFETY: read the current thread's trap record immediately.
        assert_eq!(unsafe { blood_last_trap_code() }, 0, "Blood runtime trap");
    }
}

pub(super) fn scan(mut reader: impl Read, from: usize, to: usize) -> io::Result<Page> {
    let mut w = ReadWindow {
        start: from as u64,
        stop: to as u64,
        lines: LINES as u64,
        ..ReadWindow::default()
    };
    let mut hash = DefaultHasher::new();
    let mut out = vec![0; BYTES];
    let mut block = Vec::with_capacity(BLOCK + 1);
    loop {
        block.clear();
        reader.by_ref().take(BLOCK as u64).read_to_end(&mut block)?;
        if !block.is_empty() {
            hash.write(&block);
            w.feed(&block, &mut out);
        }
        if block.len() < BLOCK {
            w.feed(&[], &mut out);
            break;
        }
    }
    let total = w.breaks as usize + 1;
    Ok(Page {
        total,
        taken: to.min(total).saturating_sub(from),
        first: w.first as usize,
        clipped: w.clipped,
        hash: hash.finish(),
        shown: String::from_utf8_lossy(&out[..w.used as usize]).into_owned(),
    })
}

#[cfg(test)]
mod tests {
    use super::super::{answer, fingerprint, scan as rust};
    use super::*;
    use std::time::Instant;

    fn compare(data: &[u8], from: usize, to: usize) {
        let a = rust(data, from, to).unwrap();
        let b = scan(data, from, to).unwrap();
        assert_eq!(b.hash, fingerprint(data));
        assert_eq!((a.total, a.taken, a.first, a.clipped), (b.total, b.taken, b.first, b.clipped),
            "bytes={} from={from} to={to}", data.len());
        if from < a.total {
            assert_eq!(answer(a, "read.txt", from).text, answer(b, "read.txt", from).text);
        }
    }

    #[test]
    fn matches_read_until() {
        for data in [
            vec![], b"\n".to_vec(), b"\r\n\n\r\r\n\r".to_vec(),
            b"\xff\xe2\x82\n\x80\r\n".to_vec(), b"x\n".repeat(LINES),
            b"x\r\n".repeat(LINES + 2), b"\n".repeat(BLOCK * 2),
            vec![0xff; BYTES], vec![b'X'; BLOCK * 3 + 5],
            [vec![0xff; BYTES - 1], b"\nx\n".to_vec()].concat(),
            [vec![b'x'; BLOCK - 1], b"\r\nnext\n".to_vec()].concat(),
            [vec![b'x'; BLOCK - 3], b"\nA\r\nB\r".to_vec()].concat(),
            [vec![b'x'; BLOCK - 2], b"\n\xe2\x82\xac\n".to_vec()].concat(),
        ] {
            for (from, to) in [(0, 0), (0, 1), (0, usize::MAX), (1, 3), (1, usize::MAX),
                (BLOCK + 2, usize::MAX), (usize::MAX - 1, usize::MAX)] {
                compare(&data, from, to);
            }
        }
        for n in [BYTES - 1, BYTES, BYTES + 1] {
            for tail in ["", "\n", "\r\n", "\r\nxx", "\r"] {
                let data = [vec![b'a'; n], tail.as_bytes().to_vec()].concat();
                compare(&data, 0, 1);
                compare(&data, 0, usize::MAX);
            }
        }
    }

    #[test]
    #[ignore = "release throughput, including fingerprint and text output"]
    fn read_speed() {
        use std::hint::black_box;
        for (data, from) in [
            (b"let value = 42;\r\n".repeat(500_000), 0),
            (b"let value = 42;\r\n".repeat(500_000), 490_000),
            (vec![b'x'; 8 << 20], 0),
        ] {
            compare(&data, from, usize::MAX);
            for (label, blood) in [("Rust", false), ("Blood", true)] {
                let start = Instant::now();
                for _ in 0..10 {
                    let input = black_box(data.as_slice());
                    let page = if blood { scan(input, from, usize::MAX) } else { rust(input, from, usize::MAX) }.unwrap();
                    black_box(page.hash);
                    black_box(answer(page, "read.txt", from));
                }
                eprintln!("{label} {} bytes from={from}: {:?}/read", data.len(), start.elapsed() / 10);
            }
        }
    }
}
