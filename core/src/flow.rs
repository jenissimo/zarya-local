//! Letters come in bursts. Here they get a steady pace, and the look learns how fresh every one of them is.
use std::collections::VecDeque;

/// No letter waits longer than this, in milliseconds.
pub const LAG: f64 = 160.0;
const SOON: f64 = 30.0;

/// A letter that has just come. Extensions read these directly, see core.lua.
#[repr(C)]
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Letter {
    /// The cell of the screen.
    pub at: u32,
    /// Its number in the text, the same in every frame.
    pub n: u32,
    /// In milliseconds.
    pub age: f32,
}

#[derive(Default)]
pub struct Flow {
    /// Letters at the end that are not shown yet.
    behind: f64,
    /// Letters in a millisecond.
    speed: f64,
    /// The usual time between two pieces.
    gap: f64,
    came: Option<f64>,
    last: f64,
    /// How many letters were shown so far, and when the newest of them were, the last ones at the end.
    shown: usize,
    trail: VecDeque<(usize, f64)>,
    /// More is still coming. Without it nothing is held back.
    pub live: bool,
    /// What is older than so many milliseconds is not fresh any more.
    pub keep: f64,
}

impl Flow {
    pub fn feed(&mut self, letters: usize, now: f64) {
        if letters == 0 {
            return;
        }
        if let Some(came) = self.came.replace(now) {
            self.gap += ((now - came).min(LAG * 2.0) - self.gap) * 0.3;
        }
        if self.behind <= 0.0 {
            (self.last, self.speed) = (now, 0.0);
        }
        self.behind += letters as f64;
        // It never slows down while something waits: this keeps the promise of LAG.
        self.speed = self.speed.max(self.behind / self.gap.clamp(SOON, LAG));
    }

    /// One frame.
    pub fn step(&mut self, now: f64) {
        let before = self.hidden();
        self.behind = if self.live { (self.behind - self.speed * (now - self.last).max(0.0)).max(0.0) } else { 0.0 };
        self.last = now;
        let more = before - self.hidden();
        if more > 0 {
            self.shown += more;
            self.trail.push_back((more, now));
        }
        while self.trail.front().is_some_and(|&(_, at)| now - at > self.keep) {
            self.trail.pop_front();
        }
    }

    /// Letters at the end that nobody sees yet.
    pub fn hidden(&self) -> usize {
        self.behind.ceil() as usize
    }

    pub fn over(&self) -> bool {
        !self.live && self.trail.is_empty()
    }

    /// The number and the age of the letters, from the newest one back.
    pub fn fresh(&self, now: f64) -> impl Iterator<Item = (u32, f32)> {
        let ages = self.trail.iter().rev().flat_map(move |&(count, at)| std::iter::repeat_n((now - at) as f32, count));
        ages.enumerate().map(|(i, age)| ((self.shown - 1 - i) as u32, age))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Feeds pieces of (milliseconds, letters) at 60 frames in a second. Returns the longest time a letter had to wait.
    fn longest(pieces: &[(f64, usize)]) -> f64 {
        let mut flow = Flow { live: true, keep: 1000.0, ..Flow::default() };
        let (mut now, mut longest, mut next) = (0.0, 0.0f64, 0);
        let mut waiting: VecDeque<f64> = VecDeque::new();
        while next < pieces.len() || flow.hidden() > 0 {
            while next < pieces.len() && pieces[next].0 <= now {
                flow.feed(pieces[next].1, now);
                waiting.extend(std::iter::repeat_n(now, pieces[next].1));
                next += 1;
            }
            flow.step(now);
            while waiting.len() > flow.hidden() {
                longest = longest.max(now - waiting.pop_front().unwrap());
            }
            now += 16.0;
        }
        longest
    }

    #[test]
    fn no_letter_waits_long() {
        // A steady stream, bursts, and one long piece with a trickle after it.
        let steady: Vec<_> = (0..200).map(|i| (i as f64 * 12.0, 5)).collect();
        let bursts: Vec<_> = (0..20).map(|i| (i as f64 * 220.0, 60)).collect();
        let trickle: Vec<_> = [(0.0, 900)].into_iter().chain((1..80).map(|i| (i as f64 * 8.0, 1))).collect();
        for pieces in [steady, bursts, trickle] {
            assert!(longest(&pieces) <= LAG + 16.0, "{}", longest(&pieces));
        }
    }

    #[test]
    fn bursts_are_spread_and_the_end_hides_nothing() {
        let mut flow = Flow { live: true, keep: 1000.0, ..Flow::default() };
        for i in 0..10 {
            flow.feed(40, i as f64 * 150.0);
            flow.step(i as f64 * 150.0 + 149.0);
        }
        flow.feed(40, 1500.0);
        flow.step(1516.0);
        assert!((20..40).contains(&flow.hidden()), "{}", flow.hidden());
        flow.live = false;
        flow.step(1520.0);
        assert_eq!(flow.hidden(), 0);
        let fresh: Vec<_> = flow.fresh(1530.0).collect();
        assert_eq!(fresh[0], (439, 10.0));
        assert!(fresh.windows(2).all(|two| two[0].0 == two[1].0 + 1 && two[0].1 <= two[1].1));
        assert!(!flow.over());
        flow.step(9000.0);
        assert!(flow.over());
    }
}
