// SPDX-License-Identifier: Apache-2.0
//! Tool history never crosses the ABI. Blood sees fingerprints and flags.
use super::{Trail, Turn};
use crate::blood::check_trap;

#[repr(C)]
#[derive(Default)]
struct Budget {
    answer: u64,
    thoughts: u64,
}

unsafe extern "C" {
    fn zarya_circle(words: *const u64, count: usize) -> i64;
    fn zarya_stalled(words: *const u64, count: usize, folds: u64) -> bool;
    fn zarya_budget(limit: u64, prompt: u64, thoughts: u64, result: &mut Budget);
}

pub(super) fn budget(limit: u64, prompt: u64, thoughts: u64) -> (u64, u64) {
    let mut pair = Budget::default();
    // SAFETY: repr(C), exclusively borrowed until the function returns.
    unsafe { zarya_budget(limit, prompt, thoughts, &mut pair) };
    check_trap();
    (pair.answer, pair.thoughts)
}

pub(super) fn circle(t: &Trail) -> Option<(usize, bool)> {
    if t.turns.len() < super::OFTEN { return None; }
    let mut words = Vec::with_capacity(t.turns.len() * 3);
    for Turn { print, call, place, .. } in &t.turns {
        let flags = if t.word.is_none_or(|w| *place > w) && !t.closed.is_empty() {
            (t.closed.contains(print) as u64) | ((t.closed.contains(call) as u64) << 1)
        } else { 0 };
        words.extend([*print, *call, flags]);
    }
    // SAFETY: a contiguous, read-only word slice with no retained pointers.
    let signed = unsafe { zarya_circle(words.as_ptr(), words.len()) };
    check_trap();
    (signed != 0).then(|| (t.turns.len() - signed.unsigned_abs() as usize, signed > 0))
}

pub(super) fn stalled(t: &Trail) -> bool {
    let mut data = [[0u64; 2]; 8 * super::OFTEN];
    for (dst, &(key, inspected)) in data.iter_mut().zip(&t.recent) {
        *dst = [key, inspected as u64];
    }
    let words = data[..t.recent.len()].as_flattened();
    // SAFETY: the transient view is a slice of u64 pairs. Only its length in words is passed.
    let stop = unsafe { zarya_stalled(words.as_ptr(), words.len(), t.folds as u64) };
    check_trap();
    stop
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parity_across_rewinds_and_folds() {
        let mut seed = 91270u64;
        let mut next = || { seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1); seed >> 32 };
        for period in 1..=11 {
            let mut t = Trail::default();
            for i in 0..340 {
                let random = next();
                if i % 49 == 0 { t.folded(); }
                if i % 33 == 0 { t.word = Some(i); }
                if i % 12 == 0 { t.closed.insert(random % 7); }
                let print = if i % 49 > 30 { random % 13 } else { (i % period) as u64 };
                let inspected = random % 7 != 0;
                let verdict = t.stalled(print, inspected);
                assert_eq!(verdict, t.rust_stalled(inspected), "stalled {period} {i}");
                t.turns.push(Turn { print, call: random % 3, place: i, what: String::new() });
                assert_eq!(t.circle(), t.rust_circle(), "circle {period} {i}");
            }
        }
    }

    #[test]
    fn budget_limits() {
        let values = [0, 1, 16, 1900, 4096, 65536, 262144, u64::MAX];
        for limit in values {
            for prompt in values {
                for thoughts in values {
                    assert_eq!(budget(limit, prompt, thoughts), super::super::rust_budget(limit, prompt, thoughts));
                }
            }
        }
    }
}
