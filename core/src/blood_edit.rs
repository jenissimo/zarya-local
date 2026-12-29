// SPDX-License-Identifier: Apache-2.0
//! Build an edit plan in memory. Checking and replacing the file remain a
//! separate operation and can only run after the complete plan succeeds.
use super::{EditError, Plan, Swap};
use crate::blood::check_trap;

#[repr(C)]
#[derive(Default)]
struct EditResult {
    index: u64,
    detail: u64,
    written: u64,
}
const _: () = assert!(size_of::<EditResult>() == 24 && align_of::<EditResult>() == 8);

unsafe extern "C" {
    fn zarya_edit(result: &mut EditResult, src: *const u8, src_len: usize, text: *const u8, text_len: usize,
                  data: *const u8, data_len: usize, rows: *mut u64, words: usize, out: *mut u8, cap: usize) -> u8;
}

pub(super) fn plan<'a>(old: &str, text: &str, edits: &'a [(String, String)]) -> Plan<'a> {
    let mut data = Vec::new();
    let mut rows = Vec::with_capacity(edits.len());
    let mut cap = old.len();
    for (wanted, new) in edits {
        let start = data.len();
        data.extend_from_slice(wanted.as_bytes());
        let fresh = data.len();
        data.extend_from_slice(new.as_bytes());
        rows.push([start as u64, fresh as u64, data.len() as u64]);
        // Upper bound even if every inserted line needs an extra CR.
        cap += new.len();
        if old.len() != text.len() { cap += new.matches('\n').count(); }
    }
    let mut out = vec![0; cap];
    let mut result = EditResult::default();
    let words = rows.as_flattened_mut();
    // SAFETY: the inputs are immutable (old and text may be the same slice).
    // Each output is a distinct, live allocation, borrowed only for this call.
    // The generated header specifies a u64 element count for the row buffer.
    let code = unsafe {
        zarya_edit(&mut result, old.as_ptr(), old.len(), text.as_ptr(), text.len(), data.as_ptr(), data.len(),
                   words.as_mut_ptr(), words.len(), out.as_mut_ptr(), out.len())
    };
    check_trap();
    let (i, detail) = (result.index as usize, result.detail as usize);
    match code {
        0 => {}
        1 => return Err(EditError::Empty(i)),
        2 => return Err(EditError::Missing(i)),
        3 => return Err(EditError::Ambiguous(i, detail)),
        4 => return Err(EditError::Overlap(i, detail)),
        5 => return Err(EditError::Unchanged),
        _ => return Err(EditError::Invalid),
    }

    // Keep invalid offsets or a malformed result out of both the diff and the
    // filesystem, even in case of an ABI mismatch.
    if result.written > out.len() as u64 { return Err(EditError::Invalid); }
    out.truncate(result.written as usize);
    let mut used = vec![false; edits.len()];
    let mut swaps = Vec::with_capacity(edits.len());
    let mut last = 0;
    for [index, from, to] in rows {
        let (index, from, to) = (index as usize, from as usize, to as usize);
        if index >= edits.len() || used[index] || from < last || from >= to || text.get(from..to).is_none() {
            return Err(EditError::Invalid);
        }
        used[index] = true;
        last = to;
        swaps.push(Swap { from, to, new: &edits[index].1 });
    }
    Ok((swaps, String::from_utf8(out).map_err(|_| EditError::Invalid)?))
}

#[cfg(test)]
mod tests {
    use super::super::{changes, plain, rust_edit};
    use super::*;

    fn compare(old: &str, pairs: &[(&str, &str)]) {
        let edits: Vec<_> = pairs.iter().map(|(a, b)| (a.replace("\r\n", "\n"), b.replace("\r\n", "\n"))).collect();
        let text = old.replace("\r\n", "\n");
        let expected = rust_edit(old, &text, &edits);
        let actual = plan(old, &text, &edits);
        assert_eq!(expected, actual, "source={old:?} edits={pairs:?}");
        if let Ok((swaps, _)) = actual { let _ = changes(&text, &swaps); }
    }

    #[test]
    fn original_coordinates_and_diagnostics() {
        compare("", &[("", "x")]);
        compare("a", &[("a", "A"), ("b", "B")]);
        compare("a", &[("a", "A"), ("", "B")]);
        compare("aaaaaaa", &[("aaa", "x")]);
        compare("猫猫猫猫", &[("猫猫", "x")]);
        compare("ababa", &[("aba", "")]);
        compare("first second", &[("second", "first"), ("first", "second")]);
        compare("abcd", &[("bcd", "x"), ("ab", "y")]);
        compare("abcd", &[("ab", "x"), ("abc", "y")]);
        compare("abcd", &[("ab", "a"), ("cd", "bcd")]);
        compare("“Q” \"Q\" 中 — Ω\u{a0}π  ", &[("\"Q\"", "Z"), ("Ω π", "A")]);
        compare("“foo”   \nbar", &[("\"foo\"", "a"), ("foo", "b")]);
        compare("“foo” “foo”", &[("\"foo\"", "")]);
        compare("a\r\nb\nc\r\nd", &[("d", "X\nY"), ("a", "\n"), ("b\nc", "b\nc\nd")]);
        compare("a\r\r\nb\r\nc\rd\r\n", &[("\r", ""), ("c", "z\nx")]);
        compare("heading\r\nlast", &[("last", "last\nline")]);
        compare("heading\nlast\r\n", &[("heading", "first\nsecond")]);
        compare("\0a\r\n猫🌍", &[("\0a", "Z"), ("🌍", "🌐")]);
    }

    #[test]
    fn every_normalized_boundary_maps_back_to_utf8() {
        for old in [
            "‘a’ ‛ “B”\u{a0}—−\u{202f}中🌍\t   \r\n‘c’ \n\n",
            "\t\u{85}\r\n  “hello”\u{3000}\u{200b}\nΩ\u{205f}π\u{2028}\r\nlast  ",
            "‐‑‒–—―−\n‘’‚‛“”„‟\u{2002}x\u{200a}y\u{2000}z \n   ",
            "a\u{a0}\u{a0}b\t \n\u{a0}\n \nc\u{3000}d \u{2029}\u{1680}",
        ] {
            let bare = plain(&old.replace("\r\n", "\n"));
            let offsets: Vec<_> = bare.char_indices().map(|(i, _)| i).chain([bare.len()]).collect();
            for (i, &start) in offsets.iter().enumerate() {
                for &end in &offsets[i + 1..] {
                    compare(old, &[(&bare[start..end], "東\nβ")]);
                }
            }
        }
    }

    #[test]
    #[ignore = "release edit planning and numbered diff, excluding filesystem"]
    fn edit_speed() {
        use std::hint::black_box;
        use std::time::Instant;
        for (windows, fuzzy, count) in [(false, false, 1), (false, false, 24), (true, true, 24)] {
            let ending = if windows { "\r\n" } else { "\n" };
            let old = (0..20000).map(|i| format!("    let item_{i:05} = “value {i}”  {ending}")).collect::<String>();
            let text = old.replace("\r\n", "\n");
            let edits: Vec<_> = (1..=count).rev().map(|k| {
                let i = k * 750;
                let target = if fuzzy { format!("\"value {i}\"") } else { format!("“value {i}”") };
                (target, format!("\"updated {i}\""))
            }).collect();
            let expected = rust_edit(&old, &text, &edits);
            assert!(expected.is_ok());
            assert_eq!(expected, plan(&old, &text, &edits));
            for (label, blood) in [("Rust", false), ("Blood", true)] {
                let start = Instant::now();
                for _ in 0..10 {
                    let inputs = black_box(edits.as_slice());
                    let (swaps, whole) = if blood { plan(&old, &text, inputs) } else { rust_edit(&old, &text, inputs) }.unwrap();
                    black_box((whole, changes(&text, &swaps)));
                }
                eprintln!("{label} {} bytes, {count} edits, fuzzy={fuzzy}: {:?}/batch", old.len(), start.elapsed() / 10);
            }
        }
    }
}
