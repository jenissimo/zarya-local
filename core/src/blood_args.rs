// SPDX-License-Identifier: Apache-2.0
//! Decode the option decisions from args.blood. Both an empty argument and
//! the final sentinel have length zero, so pass an explicit end marker.
use super::{Arg, Flags};

const _: () = assert!(size_of::<Flags>() == 8 && align_of::<Flags>() == 1);

unsafe extern "C" {
    fn zarya_arg(flags: &mut Flags, name: *const u8, len: usize, end: bool) -> u8;
    fn blood_last_trap_code() -> i32;
}

pub(super) fn argument(flags: &mut Flags, name: Option<&str>) -> Arg {
    let bytes = name.unwrap_or_default().as_bytes();
    // SAFETY: Flags follows the generated header. Blood borrows the record
    // exclusively and reads the disjoint option bytes only during this call.
    let tag = unsafe { zarya_arg(flags, bytes.as_ptr(), bytes.len(), name.is_none()) };
    // SAFETY: check the current thread's trap before interpreting even a zero.
    assert_eq!(unsafe { blood_last_trap_code() }, 0, "Blood runtime trap");
    match tag {
        0 => Arg::Next,
        1 => Arg::Task,
        2 => Arg::Model,
        3 => Arg::Effort,
        4 => Arg::Protect,
        5 => Arg::Allow,
        6 => Arg::Anywhere,
        7 => Arg::Version,
        8 => Arg::Help,
        9 => Arg::Unknown,
        10 => Arg::Conflict,
        11 => Arg::Start,
        _ => panic!("Unexpected Blood argument tag {tag}"),
    }
}

#[test]
fn every_option_matches_rust_from_each_flag_combination() {
    for bits in 0..256 {
        let initial = || Flags {
            events: bits & 1 != 0,
            chat: bits & 2 != 0,
            last: bits & 4 != 0,
            pick: bits & 8 != 0,
            private_chat: bits & 16 != 0,
            unload: bits & 32 != 0,
            trust_project: bits & 64 != 0,
            unix: bits & 128 != 0,
        };
        for name in [
            "--core", "--json", "--chat", "--trust-project", "-c", "--continue", "-r", "--resume",
            "--private", "--incognito", "--stop", "--unload", "-p", "--model", "-m", "--effort",
            "--protect", "--host-checkpoints", "--iterations", "--extract", "--only", "--compare",
            "--allow", "--anywhere", "--version", "--help", "-h", "", "--", "--json=1", "помощь",
        ].into_iter().map(Some).chain([None]) {
            let (mut rust, mut blood) = (initial(), initial());
            assert_eq!(argument(&mut blood, name), super::rust_arg(&mut rust, name), "{bits} {name:?}");
            assert_eq!(blood, rust, "{bits} {name:?}");
        }
    }
}
