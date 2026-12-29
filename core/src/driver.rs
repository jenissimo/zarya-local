// SPDX-License-Identifier: Apache-2.0
//! Resumable agent protocol. The driver cannot hold a capability, a prompt
//! or a tool payload. The same executor runs the reference and Blood policies.
#[repr(u8)]
#[derive(Copy, Clone, Debug, Eq, PartialEq)]
pub(super) enum Action {
    Infer, Probe, Reconnect, Retry, Record, Interrupt, Rewrite, Fail,
    Publish, Tools, Answer, Incomplete, Review, Decline, Finish, Truncated,
    Done, Stop,
}

use Action::*;

#[repr(C)]
#[derive(Default, Clone, Debug, Eq, PartialEq)]
pub(super) struct Driver {
    pub tries: u32,
    pub stopped: bool,
    pub hurried: bool,
    pub link: bool,
    pub unread: bool,
    pub refused: bool,
    pub patient: bool,
    pub length: bool,
    pub looped: bool,
    pub proposal: bool,
    pub calls: bool,
    pub intent: bool,
    pub discard: bool,
}

const _: () = assert!(size_of::<Driver>() == 16 && align_of::<Driver>() == 4);

#[cfg(feature = "blood")]
const ACTIONS: [Action; 18] = [
    Infer, Probe, Reconnect, Retry, Record, Interrupt, Rewrite, Fail,
    Publish, Tools, Answer, Incomplete, Review, Decline, Finish, Truncated,
    Done, Stop,
];

impl Driver {
    #[cfg(feature = "blood")]
    pub fn advance(&mut self, completed: Action, yes: bool) -> Action {
        unsafe extern "C" {
            fn zarya_advance(driver: &mut Driver, completed: u8, yes: bool) -> u8;
        }
        // SAFETY: only valid tags enter Blood and the exclusive borrow ends on
        // return. Check the trap and the returned discriminant before dispatch.
        let tag = unsafe { zarya_advance(self, completed as u8, yes) };
        crate::blood::check_trap();
        ACTIONS[tag as usize]
    }

    #[cfg(not(feature = "blood"))]
    pub fn advance(&mut self, completed: Action, yes: bool) -> Action {
        self.reference(completed, yes)
    }

    #[cfg(any(not(feature = "blood"), test))]
    fn reference(&mut self, completed: Action, yes: bool) -> Action {
        const TRIES: u32 = 3;
        match completed {
            Infer => {
                self.discard = self.stopped || self.hurried || self.link || self.unread || self.refused || self.length || self.looped;
                if self.link && !self.stopped && !self.hurried {
                    if self.tries < TRIES { return Probe }
                    if self.patient { return Reconnect }
                }
                Record
            }
            Probe if yes => { self.tries += 1; Retry }
            Probe if self.patient => Reconnect,
            Reconnect if yes => { self.tries = 0; Retry }
            Probe | Reconnect => Record,
            Retry | Rewrite | Interrupt | Tools => Infer,
            Record if self.stopped => Stop,
            Record if self.hurried => Interrupt,
            Record if self.unread && self.tries < TRIES => { self.tries += 1; Rewrite }
            Record if self.link || self.unread || self.refused => Fail,
            Record => { self.tries = 0; Publish }
            Publish if self.calls && !self.discard => Tools,
            Publish => Answer,
            Answer | Review if yes => Infer,
            Answer if !self.intent => Finish,
            Answer if self.proposal => Review,
            Answer => Incomplete,
            Review => Decline,
            Finish if yes => Infer,
            Finish if self.stopped => Stop,
            Finish if self.length => Truncated,
            Finish => Done,
            Fail | Incomplete | Decline | Truncated | Done | Stop => completed,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    // Verify complete paths independently of the state machine, including the
    // priority of stop and steering over all five causes of a discarded turn.
    #[test]
    fn only_a_complete_turn_can_dispatch() {
        for bits in 0..1024 {
            let mut d = Driver {
                stopped: bits & 1 != 0, hurried: bits & 2 != 0,
                link: bits & 4 != 0, unread: bits & 8 != 0, refused: bits & 16 != 0,
                length: bits & 32 != 0, looped: bits & 64 != 0, calls: bits & 128 != 0,
                patient: bits & 256 != 0, intent: bits & 512 != 0, ..Driver::default()
            };
            let mut action = d.advance(Infer, false);
            if action == Probe { action = d.advance(Probe, false); }
            if action == Reconnect { action = d.advance(Reconnect, false); }
            assert_eq!(action, Record);
            assert_eq!(d.discard, bits & 127 != 0);
            action = d.advance(Record, false);
            if d.stopped { assert_eq!(action, Stop); }
            if d.hurried && !d.stopped { assert_eq!(action, Interrupt); }
            if action == Publish { action = d.advance(Publish, false); }
            assert_eq!(action == Tools, bits & 255 == 128);
        }
    }

    #[cfg(feature = "blood")]
    #[test]
    fn every_transition_matches_including_retry_exhaustion() {
        for bits in 0u32..4096 {
            for tries in [0, 2, 3] {
                let d = Driver {
                    tries, stopped: bits & 1 != 0, hurried: bits & 2 != 0,
                    link: bits & 4 != 0, unread: bits & 8 != 0, refused: bits & 16 != 0,
                    patient: bits & 32 != 0, length: bits & 64 != 0, looped: bits & 128 != 0,
                    proposal: bits & 256 != 0, calls: bits & 512 != 0, intent: bits & 1024 != 0,
                    discard: bits & 2048 != 0,
                };
                for action in ACTIONS {
                    for yes in [false, true] {
                        let (mut a, mut b) = (d.clone(), d.clone());
                        assert_eq!(a.advance(action, yes), b.reference(action, yes), "{d:?} {action:?} {yes}");
                        assert_eq!(a, b);
                    }
                }
            }
        }
    }
}
