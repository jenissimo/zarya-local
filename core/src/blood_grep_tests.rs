// SPDX-License-Identifier: Apache-2.0
use super::{Control, Hits, PAGE, Want, scan_literal, scan_reader};
use std::io::{self, Read};

// Cycle through short reads even when the scanner offers a large buffer.
struct Fragments<'a> {
    data: &'a [u8],
    sizes: &'a [usize],
    next: usize,
}

impl Read for Fragments<'_> {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        let n = buf.len().min(self.sizes[self.next % self.sizes.len()]);
        self.next += 1;
        self.data.read(&mut buf[..n])
    }
}

fn literal(pattern: &str, limit: usize) -> Want<'_> {
    Want { pattern, glob: None, any_case: false, literal: true, context: 0, limit }
}

fn previous(count: usize) -> Hits {
    let mut hits = Hits { lines: Vec::new(), bytes: 0, count, more: false, cut: false };
    for row in 1..=count {
        hits.show("prior.txt", row, b"earlier hit", true);
    }
    hits
}

fn same(actual: &Hits, expected: &Hits) {
    assert_eq!(actual.count, expected.count);
    assert_eq!(actual.more, expected.more);
    assert_eq!(actual.cut, expected.cut);
    assert_eq!(actual.bytes, expected.bytes);
    assert_eq!(actual.lines, expected.lines);
}

fn compare(data: &[u8], want: &Want<'_>, prior: usize, sizes: &[usize]) -> Hits {
    let control = Control::default();
    let mut expected = previous(prior);
    if !data[..data.len().min(8192)].contains(&0) {
        scan_literal(data, "file", want, &mut expected, &control).unwrap();
    }
    let mut actual = previous(prior);
    let reader = Fragments { data, sizes, next: 0 };
    scan_reader(reader, "file", want, &mut actual, &control).unwrap();
    same(&actual, &expected);
    actual
}

#[test]
fn short_reads_preserve_line_numbers_crlf_and_unterminated_tail() {
    let samples: &[&[u8]] = &[
        b"",
        b"\r\n",
        b"\n\nmiss",
        b"hit",
        b"hit\r",
        b"hit\r\n\nhit hit\r\n",
        b"\xffhit\xfe\r\nhit\rhit\n\nhit",
        "до🐈Ж\r\n\n🐈Ж🐈Ж\nнет\n🐈Ж".as_bytes(),
    ];
    for data in samples {
        for pattern in ["hit", "🐈Ж"] {
            for sizes in [&[1][..], &[3, 2, 7, 1], &[usize::MAX]] {
                compare(data, &literal(pattern, usize::MAX), 1, sizes);
            }
        }
    }
}

#[test]
fn binary_probe_precedes_the_match_limit_and_stops_at_8192_bytes() {
    // Even two early hits must disappear if the last byte of the probe is NUL.
    for offset in [0, 10, 8191, 8192] {
        let mut data = b"hit\nhit\n".to_vec();
        data.resize(offset.max(data.len()), b'x');
        data.insert(offset, 0);
        let hits = compare(&data, &literal("hit", 2), 1, &[4, 4, 1, 511, 97]);
        assert_eq!((hits.count, hits.more), if offset < 8192 { (1, false) } else { (2, true) });
    }
}

#[test]
fn paging_distinguishes_an_exact_global_limit_from_one_more_hit() {
    for available in [0, 1, 127, 128, 129, 256, 257] {
        let want = literal("hit", 2 + available);
        let mut text = "miss\nhit hit\r\n\n".repeat(available);
        for extra in [false, true] {
            if extra {
                text.push_str("miss\nhit");
            }
            for sizes in [&[usize::MAX][..], &[1, 17, 3, 257]] {
                let hits = compare(text.as_bytes(), &want, 2, sizes);
                assert_eq!((hits.count, hits.more), (want.limit, extra));
            }
        }
    }
}

#[test]
fn split_utf8_and_megabyte_lines_preserve_matching_and_display() {
    let needle = "🐈Ж";
    for boundary in [8192, PAGE, PAGE * 2] {
        // The first byte of the four-byte scalar is just before the boundary.
        let text = format!("{}\n{needle}\r\n{needle}", "x".repeat(boundary - 2));
        compare(text.as_bytes(), &literal(needle, 10), 0, &[boundary, 1, 2, 3]);
    }
    let long = "x".repeat(1024 * 1024 + 37);
    let text = format!("{long}{needle}\r\n{long}\n{needle}{long}{needle}\n\n{needle}");
    let hits = compare(text.as_bytes(), &literal(needle, 10), 0, &[8191, 1, 65537, 4096]);
    assert_eq!(hits.count, 3);
    assert!(hits.cut);
    assert_eq!(hits.lines.last().unwrap(), "file:5: 🐈Ж");
}

#[test]
fn a_full_page_requires_another_read_to_decide_eof_or_overflow() {
    let mut data = b"hit\n".repeat(127);
    data.resize(PAGE - 4, b'x');
    data.extend_from_slice(b"hit\r");
    let want = literal("hit", 130);
    let exact = compare(&data, &want, 2, &[8191, 7, 65536]);
    assert_eq!((exact.count, exact.more), (130, false));

    // The CRLF straddles pages. The extra match is the last, unterminated row.
    data.extend_from_slice(b"\nmiss\nhit");
    let extra = compare(&data, &want, 2, &[PAGE, 1, 5]);
    assert_eq!((extra.count, extra.more), (130, true));
    let all = compare(&data, &literal("hit", 131), 2, &[PAGE, 1, 5]);
    assert_eq!(all.lines.last().unwrap(), "file:130: hit");
}

#[test]
fn a_second_early_hit_avoids_reading_the_entire_file() {
    let prefix = b"hit\nhit\n";
    let size = 10 * 1024 * 1024;
    let mut reader = prefix.as_slice().chain(io::repeat(b'x').take(size - prefix.len() as u64));
    let mut hits = previous(0);
    scan_reader(&mut reader, "file", &literal("hit", 1), &mut hits, &Control::default()).unwrap();
    assert_eq!((hits.count, hits.more), (1, true));
    let consumed = size - reader.get_ref().1.limit();
    assert!((8192..size).contains(&consumed), "read {consumed} bytes");
}

#[test]
fn failed_read_rolls_back_only_the_current_file() {
    struct Fault(bool);
    impl Read for Fault {
        fn read(&mut self, _: &mut [u8]) -> io::Result<usize> {
            self.0 = true;
            Err(io::Error::other("injected read failure"))
        }
    }
    // Force both a truncated line and several full batches before the fault.
    let large = format!("hit{}\n{}{}", "x".repeat(600), "hit\n".repeat(300), "skip\n".repeat(220_000));
    for data in [b"hit\n".as_slice(), large.as_bytes()] {
        let mut reader = data.chain(Fault(false));
        let mut hits = previous(2);
        scan_reader(&mut reader, "file", &literal("hit", usize::MAX), &mut hits, &Control::default()).unwrap();
        assert!(reader.get_ref().1.0);
        same(&hits, &previous(2));
    }
}
