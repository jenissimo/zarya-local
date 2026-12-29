// SPDX-License-Identifier: Apache-2.0
//! Decisions use metadata only. A verdict never grants a filesystem right.
use super::{risk, Risk};

#[cfg(feature = "blood")]
fn class(r: Risk) -> u8 {
    match r { Risk::Normal => 0, Risk::Check => 1, Risk::Ambiguous => 2, Risk::External => 3, Risk::Destructive => 4 }
}

#[repr(C)]
#[derive(Debug, Clone, Copy)]
pub(super) struct Before {
    pub carried: bool, pub pending: bool, pub incident: bool, pub incomplete: bool, pub new_access: bool,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Refusal { Allow, EarlierJob, Discard, External, Busy, Partial, Access }

impl Before {
    #[cfg(any(not(feature = "blood"), test))]
    fn reference(&self, risk: Risk) -> Refusal {
        if self.carried { Refusal::EarlierJob }
        else if risk == Risk::Destructive { Refusal::Discard }
        else if risk == Risk::External { Refusal::External }
        else if risk == Risk::Ambiguous && (self.pending || self.incident) { Refusal::Busy }
        else if risk == Risk::Ambiguous && self.incomplete { Refusal::Partial }
        else if self.new_access { Refusal::Access }
        else { Refusal::Allow }
    }

    fn authorize(&self, risk: Risk) -> Refusal {
        #[cfg(not(feature = "blood"))]
        return self.reference(risk);
        #[cfg(feature = "blood")]
        {
            use Refusal::*;
            unsafe extern "C" { fn zarya_authorize(risk: u8, b: &Before) -> u8; }
            // SAFETY: C record and checked input class. No retained pointers.
            let tag = unsafe { zarya_authorize(class(risk), self) };
            crate::blood::check_trap();
            [Allow, EarlierJob, Discard, External, Busy, Partial, Access][tag as usize]
        }
    }

    pub fn refusal(&self, risk: Risk) -> Option<&'static str> {
        Some(match self.authorize(risk) {
            Refusal::Allow => return None,
            Refusal::EarlierJob => "Not run: a job from the previous task is still active. Use job to wait or stop it before making changes.",
            Refusal::Discard => risk::DISCARD,
            Refusal::External => "Not run: publication or a change of permissions cannot be undone by the local project journal. Leave this step to the operator.",
            Refusal::Busy => "Not run: finish the outstanding job or restore the affected files and verify them before another cleanup. Use a precise edit instead.",
            Refusal::Partial => "Not run: the recovery point is incomplete. Narrow the operation to a verified file.",
            Refusal::Access => "Not run: folder permissions changed. Recheck the target.",
        })
    }
}

#[repr(C)]
#[derive(Debug, Clone, Copy)]
pub(super) struct Change {
    pub removed: u64, pub replaced: u64, pub carried: bool, pub shrunk: bool,
    pub lost_input: bool, pub lost_checked: bool, pub trustworthy: bool, pub stable: bool,
    pub evidence: bool, pub ok: bool, pub suspect: bool,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum Evidence { Unconfirmed, Failed, Recheck }

impl Change {
    #[cfg(any(not(feature = "blood"), test))]
    fn reference(&mut self, risk: Risk) -> Evidence {
        self.suspect = (self.carried && (self.removed > 0 || self.replaced != 0))
            || self.shrunk || self.lost_input || self.lost_checked || self.removed >= 2
            || (risk == Risk::Ambiguous && self.removed > 0) || self.replaced >= 3;
        if self.trustworthy && self.stable && self.evidence && self.ok { Evidence::Recheck }
        else if self.trustworthy && !self.ok { Evidence::Failed }
        else { Evidence::Unconfirmed }
    }

    pub fn assess(&mut self, risk: Risk) -> Evidence {
        #[cfg(not(feature = "blood"))]
        return self.reference(risk);
        #[cfg(feature = "blood")]
        {
            unsafe extern "C" { fn zarya_assess(risk: u8, details: &mut Change) -> u8; }
            // SAFETY: bounded enum and exclusive borrow until return.
            let tag = unsafe { zarya_assess(class(risk), self) };
            crate::blood::check_trap();
            [Evidence::Unconfirmed, Evidence::Failed, Evidence::Recheck][tag as usize]
        }
    }
}

#[repr(C)]
#[derive(Debug, Clone, Copy)]
pub(super) struct Handoff {
    pub checked: bool, pub warned: bool, pub skipped: bool, pub pending: bool,
    pub unconfirmed: bool, pub failed: bool, pub incident: bool, pub changed: bool,
    pub missing: bool, pub reminded: bool, pub verified: bool,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum Gap { Quiet, Missing, Changed, Failed, Incident, Unconfirmed, Pending }

impl Handoff {
    #[cfg(any(not(feature = "blood"), test))]
    fn reference(&mut self) -> Gap {
        let uncertain = !self.checked || self.warned || self.skipped || self.pending || self.unconfirmed
            || self.failed || self.incident || self.changed || self.missing;
        self.verified = !uncertain;
        if self.reminded { Gap::Quiet }
        else if self.missing { Gap::Missing }
        else if self.changed { Gap::Changed }
        else if self.failed { Gap::Failed }
        else if self.incident { Gap::Incident }
        else if self.unconfirmed || self.warned { Gap::Unconfirmed }
        else if self.pending { Gap::Pending }
        else { Gap::Quiet }
    }

    pub fn conclude(&mut self) -> Gap {
        #[cfg(not(feature = "blood"))]
        return self.reference();
        #[cfg(feature = "blood")]
        {
            use Gap::*;
            unsafe extern "C" { fn zarya_conclude(details: &mut Handoff) -> u8; }
            // SAFETY: no borrowed pointers inside the record, exclusive until return.
            let tag = unsafe { zarya_conclude(self) };
            crate::blood::check_trap();
            [Quiet, Missing, Changed, Failed, Incident, Unconfirmed, Pending][tag as usize]
        }
    }
}

const _: () = assert!(size_of::<Before>() == 5 && size_of::<Change>() == 32 && size_of::<Handoff>() == 11);

#[test]
#[cfg(feature = "blood")]
fn all_gates_evidence_and_final_states() {
    for risk in [Risk::Normal, Risk::Check, Risk::Ambiguous, Risk::External, Risk::Destructive] {
        for m in 0..32 {
            let b = Before { carried: m&1 != 0, pending: m&2 != 0, incident: m&4 != 0, incomplete: m&8 != 0, new_access: m&16 != 0 };
            assert_eq!(b.authorize(risk), b.reference(risk));
        }
        for m in 0..256 {
            for removed in [0, 1, 2] {
                for replaced in [0, 1, 2, 3] {
                    let mut c = Change {
                        removed, replaced, carried: m&1 != 0, shrunk: m&2 != 0, lost_input: m&4 != 0,
                        lost_checked: m&8 != 0, trustworthy: m&16 != 0, stable: m&32 != 0,
                        evidence: m&64 != 0, ok: m&128 != 0, suspect: true,
                    };
                    let mut r = c;
                    assert_eq!(c.assess(risk), r.reference(risk));
                    assert_eq!(c.suspect, r.suspect);
                }
            }
        }
    }
    for m in 0..1024 {
        let mut h = Handoff {
            checked: m&1 != 0, warned: m&2 != 0, skipped: m&4 != 0, pending: m&8 != 0,
            unconfirmed: m&16 != 0, failed: m&32 != 0, incident: m&64 != 0, changed: m&128 != 0,
            missing: m&256 != 0, reminded: m&512 != 0, verified: true,
        };
        let mut r = h;
        assert_eq!(h.conclude(), r.reference());
        assert_eq!(h.verified, r.verified);
    }
}
