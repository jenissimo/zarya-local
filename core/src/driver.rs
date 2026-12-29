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

pub(super) enum Outcome { Resume(bool), End(bool) }

type Effect<'a> = dyn FnMut(Action, &mut Driver) -> Result<Outcome, String> + 'a;

#[cfg(not(feature = "blood"))]
pub(super) fn run(effect: &mut Effect<'_>) -> Result<bool, String> {
    let mut state = Driver::default();
    let mut action = Infer;
    loop {
        match effect(action, &mut state)? {
            Outcome::End(stopped) => return Ok(stopped),
            Outcome::Resume(yes) => action = state.advance(action, yes),
        }
    }
}

#[cfg(feature = "blood")]
pub(super) fn run(effect: &mut Effect<'_>) -> Result<bool, String> {
    use std::panic::{AssertUnwindSafe, catch_unwind, resume_unwind};
    struct Host<'a> {
        effect: &'a mut Effect<'a>,
        result: Option<Result<bool, String>>,
        panic: Option<Box<dyn std::any::Any + Send>>,
    }
    type Execute = unsafe extern "C" fn(u64, u8, &mut Driver) -> i32;
    unsafe extern "C" {
        fn zarya_task(context: u64, execute: Execute);
    }
    unsafe extern "C" fn execute(context: u64, tag: u8, state: &mut Driver) -> i32 {
        // SAFETY: a synchronous callback has exclusive access to both state
        // and host. A child job receives its own distinct host and state.
        let host = unsafe { &mut *(context as *mut Host<'_>) };
        if host.panic.is_some() || host.result.is_some() { return -1; }
        match catch_unwind(AssertUnwindSafe(|| (host.effect)(ACTIONS[tag as usize], state))) {
            Ok(Ok(Outcome::Resume(yes))) => return i32::from(yes),
            Ok(Ok(Outcome::End(stopped))) => host.result = Some(Ok(stopped)),
            Ok(Err(reason)) => host.result = Some(Err(reason)),
            Err(payload) => host.panic = Some(payload),
        }
        -1
    }
    let mut host = Host { effect, result: None, panic: None };
    // SAFETY: one synchronous call. No pointers, callbacks or effects are
    // retained. A panic can only resume after leaving the Blood frame.
    unsafe { zarya_task(std::ptr::from_mut(&mut host) as u64, execute) };
    crate::blood::check_trap();
    if let Some(payload) = host.panic { resume_unwind(payload); }
    host.result.unwrap_or_else(|| Err("Agent ended without a terminal action".into()))
}

impl Driver {
    #[cfg(all(feature = "blood", test))]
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

    #[test]
    fn nested_tasks_own_their_state_and_can_fail_from_any_effect() {
        let mut outer = Vec::new();
        let result = run(&mut |action, state| {
            outer.push(action);
            if action == Infer {
                state.calls = true;
                let inner = run(&mut |a, inner| {
                    assert_eq!(a, Infer);
                    assert_eq!(*inner, Driver::default());
                    inner.link = true;
                    Err("cancel".into())
                });
                assert_eq!(inner, Err("cancel".into()));
                assert!(!state.link);
            }
            if action == Tools { return Ok(Outcome::End(false)) }
            assert!(outer.len() < 5);
            Ok(Outcome::Resume(false))
        });
        assert_eq!(result, Ok(false));
        assert_eq!(outer, [Infer, Record, Publish, Tools]);
    }

    #[test]
    fn panic_returns_to_rust_before_unwinding() {
        let r = std::panic::catch_unwind(|| run(&mut |_, _| panic!("cancel test")));
        assert!(r.is_err());
        assert_eq!(run(&mut |_, _| Ok(Outcome::End(true))), Ok(true));
    }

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
