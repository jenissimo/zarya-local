// SPDX-License-Identifier: Apache-2.0
// Private ABI for core/client/main.blood. The caller holds one opaque handle
// on the main thread and releases it on every exit. All byte spans are borrowed.
use super::{Flags, Launch, Resources, allow, protection, resources, run};
use std::path::PathBuf;

struct Host {
    loaded: Option<Resources>,
    safety: protection::Options,
    more: Vec<PathBuf>,
}

const _: () = assert!(size_of::<Flags>() == 8 && align_of::<Flags>() == 1);

#[unsafe(no_mangle)]
extern "C" fn zarya_open() -> *mut Host {
    Box::into_raw(Box::new(Host {
        loaded: Some(resources()),
        safety: protection::Options::default(),
        more: Vec::new(),
    }))
}

#[unsafe(no_mangle)]
unsafe extern "C" fn zarya_close(host: *mut Host) {
    // SAFETY: the sole owner was returned by zarya_open, and is consumed once.
    unsafe { drop(Box::from_raw(host)) };
}

// SAFETY: each pair is a live Blood [u8] slice for the duration of this call.
unsafe fn text(data: *const u8, n: usize) -> String {
    if n == 0 { return String::new(); }
    let bytes = unsafe { std::slice::from_raw_parts(data, n) };
    std::str::from_utf8(bytes).expect("Blood string").to_owned()
}

// Opening the host loaded the selected language. No Lua or session is needed.
#[unsafe(no_mangle)]
unsafe extern "C" fn zarya_message(_host: &Host, message: *const u8, len: usize, error: bool) {
    use std::io::Write;
    // SAFETY: the UTF-8 message is borrowed through return.
    let localized = crate::tr::word(&unsafe { text(message, len) });
    if error {
        let _ = writeln!(std::io::stderr().lock(), "{localized}");
    } else {
        let _ = writeln!(std::io::stdout().lock(), "{localized}");
    }
}

// Return exactly how many operands the existing access/recovery parser used.
#[unsafe(no_mangle)]
unsafe extern "C" fn zarya_option(
    host: &mut Host, name: *const u8, n: usize, remaining: u64,
    first: *const u8, a: usize, second: *const u8, b: usize,
) -> i32 {
    // SAFETY: the three input spans borrow the caller's strings until return.
    let name = unsafe { text(name, n) };
    let mut args = [(first, a), (second, b)].into_iter().take(remaining.min(2) as usize)
        .map(|(p, size)| unsafe { text(p, size) });
    let before = args.len();
    let result = if name == "--allow" {
        allow(&mut host.more, args.next())
    } else {
        host.safety.parse(&name, &mut args)
    };
    if let Err(reason) = result {
        eprintln!("{reason}");
        return -1;
    }
    (before - args.len()) as i32
}

#[unsafe(no_mangle)]
unsafe extern "C" fn zarya_session(
    host: &mut Host, flags: &Flags, present: u8,
    task: *const u8, t: usize, model: *const u8, m: usize, effort: *const u8, e: usize,
) -> u8 {
    if flags.private_chat && (flags.last || flags.pick) { return 1; }
    let Some(loaded) = host.loaded.take() else { return 1 };
    // SAFETY: the three argument spans are valid until the call returns.
    let launch = Launch {
        flags: *flags,
        task: (present & 1 != 0).then(|| unsafe { text(task, t) }),
        wanted: (present & 2 != 0).then(|| unsafe { text(model, m) }),
        effort: (present & 4 != 0).then(|| unsafe { text(effort, e) }),
        more: std::mem::take(&mut host.more),
    };
    run(loaded, launch, std::mem::take(&mut host.safety)) as u8
}
