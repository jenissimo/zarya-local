// SPDX-License-Identifier: Apache-2.0
//! In-process Blood functions. Each chat block owns its state.
use std::collections::VecDeque;
#[cfg(windows)]
use std::time::Instant;

// The layouts follow the C header emitted by Blood's --emit-header.
#[repr(C)]
#[derive(Default)]
struct Pace {
    behind: f64,
    speed: f64,
    gap: f64,
    came: f64,
    last: f64,
    hidden: u64,
    shown: u64,
    started: bool,
}
const _: () = assert!(size_of::<Pace>() == 64 && align_of::<Pace>() == 8);

#[cfg(windows)]
#[repr(C)]
#[derive(Default)]
struct Window {
    count: u64,
    end: i64,
    head: u64,
    len: u64,
    counts: [u64; 21],
    times: [i64; 21],
}
#[cfg(windows)]
const _: () = assert!(size_of::<Window>() == 368 && align_of::<Window>() == 8);

unsafe extern "C" {
    fn zarya_feed(pace: &mut Pace, letters: u64, now: f64);
    fn zarya_step(pace: &mut Pace, now: f64, live: bool) -> u64;
    fn zarya_literal(data: *const u8, size: usize, needle: *const u8, len: usize, rows: *mut u64, words: usize) -> u64;
    fn zarya_literal_page(data: *const u8, size: usize, first: bool, eof: bool, breaks: &mut u64) -> u64;
    #[cfg(windows)]
    fn zarya_sample(window: &mut Window, n: u64, at: i64);
    #[cfg(windows)]
    fn zarya_rate(window: &Window, now: i64) -> f64;
}

// Only library exports can return to Rust after a Blood trap. Native callbacks
// into a Blood executable use its ordinary fatal trap handler instead.
#[allow(unexpected_cfgs)]
fn trap_code() -> i32 {
    #[cfg(zarya_host)]
    { 0 }
    #[cfg(not(zarya_host))]
    {
        unsafe extern "C" {
            fn blood_last_trap_code() -> i32;
        }
        // SAFETY: read the calling thread's record immediately after the call.
        unsafe { blood_last_trap_code() }
    }
}

/// Each row has a one-based line number and a half-open byte range within data.
pub fn literal_batch(data: &[u8], needle: &[u8], rows: &mut [[u64; 3]]) -> Result<usize, &'static str> {
    let words = rows.as_flattened_mut();
    // SAFETY: distinct caller-owned slices, borrowed only for this call. The
    // C ABI takes a count of u64 elements, not the number of rows or bytes.
    let count = unsafe { zarya_literal(data.as_ptr(), data.len(), needle.as_ptr(), needle.len(), words.as_mut_ptr(), words.len()) };
    if trap_code() != 0 || count > rows.len() as u64 {
        return Err("Blood literal search failed");
    }
    Ok(count as usize)
}

/// Complete prefix and line count for the next page. None denotes a binary file.
pub fn literal_page(data: &[u8], first: bool, eof: bool) -> Result<Option<(usize, usize)>, &'static str> {
    let mut breaks = 0;
    // SAFETY: only reads data and writes one disjoint local scalar.
    let n = unsafe { zarya_literal_page(data.as_ptr(), data.len(), first, eof, &mut breaks) };
    if trap_code() != 0 || breaks > n || n != u64::MAX && n > data.len() as u64 {
        return Err("Blood literal page failed");
    }
    Ok((n != u64::MAX).then_some((n as usize, breaks as usize)))
}

// A trap can look like a frame with no newly visible letters.
pub(crate) fn check_trap() {
    assert_eq!(trap_code(), 0, "Blood runtime trap");
}

#[derive(Default)]
pub struct Flow {
    pace: Pace,
    trail: VecDeque<(u64, f64)>,
    pub live: bool,
    pub keep: f64,
}

impl Flow {
    pub fn feed(&mut self, letters: usize, now: f64) {
        // SAFETY: the call borrows only this block's Pace and retains no pointers.
        unsafe { zarya_feed(&mut self.pace, letters as u64, now) };
        check_trap();
    }

    pub fn step(&mut self, now: f64) {
        // SAFETY: same exclusive, synchronous borrow as feed.
        let more = unsafe { zarya_step(&mut self.pace, now, self.live) };
        check_trap();
        if more > 0 {
            self.trail.push_back((more, now));
        }
        while self.trail.front().is_some_and(|&(_, at)| now - at > self.keep) {
            self.trail.pop_front();
        }
    }

    pub fn hidden(&self) -> usize {
        self.pace.hidden as usize
    }

    pub fn over(&self) -> bool {
        !self.live && self.trail.is_empty()
    }

    pub fn fresh(&self, now: f64) -> impl Iterator<Item = (u32, f32)> {
        let ages = self.trail.iter().rev().flat_map(move |&(count, at)| std::iter::repeat_n((now - at) as f32, count as usize));
        ages.enumerate().map(|(i, age)| ((self.pace.shown - 1 - i as u64) as u32, age))
    }
}

#[cfg(windows)]
#[derive(Default)]
pub struct Decode {
    origin: Option<Instant>,
    window: Window,
}

#[cfg(windows)]
impl Decode {
    // Preserve out-of-order events without passing Rust Instant across the ABI.
    fn nanos(&self, at: Instant) -> i64 {
        let start = self.origin.unwrap_or(at);
        if at >= start {
            (at - start).as_nanos() as i64
        } else {
            -((start - at).as_nanos() as i64)
        }
    }

    pub fn sample(&mut self, n: u64, at: Instant) {
        self.origin.get_or_insert(at);
        let elapsed = self.nanos(at);
        // SAFETY: Window matches the exported Decode layout and is uniquely borrowed.
        unsafe { zarya_sample(&mut self.window, n, elapsed) };
        check_trap();
    }

    pub fn rate(&self, now: Instant) -> Option<f64> {
        // SAFETY: the function only reads Window for the duration of this call.
        let rate = unsafe { zarya_rate(&self.window, self.nanos(now)) };
        check_trap();
        (rate > 0.0).then_some(rate)
    }

    pub fn count(&self) -> u64 {
        self.window.count
    }
}

#[cfg(test)]
mod tests {
    use super::Flow;
    use crate::flow::Flow as RustFlow;

    #[derive(Default)]
    struct Replay {
        rust: RustFlow,
        blood: Flow,
    }

    impl Replay {
        fn feed(&mut self, letters: usize, now: f64) {
            self.rust.feed(letters, now);
            self.blood.feed(letters, now);
            assert_eq!(self.rust.hidden(), self.blood.hidden(), "feed({letters}, {now})");
        }

        fn frame(&mut self, now: f64, live: bool, keep: f64) {
            self.rust.live = live;
            self.blood.live = live;
            self.rust.keep = keep;
            self.blood.keep = keep;
            self.rust.step(now);
            self.blood.step(now);
            assert_eq!(self.rust.hidden(), self.blood.hidden(), "step({now})");
            assert_eq!(self.rust.over(), self.blood.over(), "over at {now}");
            assert!(self.rust.fresh(now).eq(self.blood.fresh(now)), "fresh at {now}");
        }
    }

    #[test]
    fn identical_frames() {
        let mut replay = Replay::default();
        for (now, letters, live, keep) in [
            (0.0, 0, true, 100.0),
            (0.0, 40, true, 100.0),
            (0.0, 3, true, 100.0),
            (11.9, 0, true, 100.0),
            (10.0, 4, true, 100.0),
            (30.0, 1, true, 100.0),
            (110.0, 0, true, 100.0),
            (430.0, 900, true, 100.0),
            (440.0, 1, false, 100.0),
            (540.0, 0, false, 100.0),
            (540.1, 0, false, 100.0),
        ] {
            replay.feed(letters, now);
            replay.frame(now, live, keep);
        }
    }

    #[test]
    fn interleaved_blocks_with_bursts_and_empty_layout_updates() {
        let mut answer = Replay::default();
        let mut thought = Replay::default();
        for i in 0..2000 {
            let now = i as f64 * 1000.0 / 60.0;
            if i % 17 == 0 {
                answer.feed(90, now - 3.5);
                answer.feed(0, now - 2.0);
                answer.feed(4, now - 1.5);
            }
            thought.feed(i % 9, now);
            answer.frame(now, true, 1000.0);
            thought.frame(now, i < 1999, 0.0);
        }
        answer.frame(34000.0, false, 1000.0);
        answer.frame(35000.1, false, 1000.0);
        thought.frame(35000.1, false, 0.0);
        assert!(answer.blood.over() && thought.blood.over());
    }
}
