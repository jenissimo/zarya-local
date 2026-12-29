// SPDX-License-Identifier: Apache-2.0
// Private ABI for core/client/main.blood. The caller holds one opaque handle
// on the main thread and releases it on every exit. All byte spans are borrowed.
use super::{Cleanup, Flags, Launch, Resources, allow, head, prepare, protection, resources};
use std::path::PathBuf;

struct Host {
    loaded: Option<Resources>,
    safety: protection::Options,
    more: Vec<PathBuf>,
    task: Option<head::Task>,
    active: Option<head::Session>,
    cleanup: Cleanup,
}

impl Host {
    fn finish(&mut self, code: u8) -> u8 {
        // Drop channel senders, the agent and its main-thread Lua state
        // before asking the private backend to release the conversation.
        self.active = None;
        self.task = None;
        self.cleanup.finish(code.into()) as u8
    }
}

#[repr(C)]
struct Prepared {
    code: u8,
    ready: bool,
    resume: bool,
    command: bool,
    interactive_only: bool,
}

const _: () = assert!(size_of::<Flags>() == 8 && align_of::<Flags>() == 1);
const _: () = assert!(size_of::<Prepared>() == 5 && align_of::<Prepared>() == 1);

#[unsafe(no_mangle)]
extern "C" fn zarya_open() -> *mut Host {
    Box::into_raw(Box::new(Host {
        loaded: Some(resources()),
        safety: protection::Options::default(),
        more: Vec::new(),
        task: None,
        active: None,
        cleanup: Cleanup::default(),
    }))
}

#[unsafe(no_mangle)]
unsafe extern "C" fn zarya_close(host: *mut Host) {
    // SAFETY: the sole owner was returned by zarya_open, and is consumed once.
    let mut host = unsafe { Box::from_raw(host) };
    // Idempotent fallback for an early return before zarya_finish.
    host.finish(1);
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
unsafe extern "C" fn zarya_prepare(
    host: &mut Host, flags: &Flags, present: u8,
    task: *const u8, t: usize, model: *const u8, m: usize, effort: *const u8, e: usize,
    out: &mut Prepared,
) {
    *out = Prepared { code: 1, ready: false, resume: false, command: false, interactive_only: false };
    if flags.private_chat && (flags.last || flags.pick) { return; }
    let Some(loaded) = host.loaded.take() else { return };
    // SAFETY: the three argument spans are valid until the call returns.
    let launch = Launch {
        flags: *flags,
        task: (present & 1 != 0).then(|| unsafe { text(task, t) }),
        wanted: (present & 2 != 0).then(|| unsafe { text(model, m) }),
        effort: (present & 4 != 0).then(|| unsafe { text(effort, e) }),
        more: std::mem::take(&mut host.more),
    };
    match prepare(loaded, launch, std::mem::take(&mut host.safety), &mut host.cleanup) {
        Err(code) => out.code = code as u8,
        Ok(task) => {
            out.ready = true;
            out.resume = task.resume.is_some();
            out.command = task.task.starts_with('/');
            out.interactive_only = task.interactive_only();
            host.task = Some(task);
        }
    }
}

#[unsafe(no_mangle)]
extern "C" fn zarya_head_start(host: &mut Host) -> bool {
    let Some(task) = host.task.take() else { return false };
    if task.interactive_only() || host.active.is_some() { return false; }
    host.active = Some(head::Session::start(task));
    true
}

#[unsafe(no_mangle)]
extern "C" fn zarya_restore(host: &mut Host) -> bool {
    host.active.as_mut().is_some_and(head::Session::restore)
}

#[unsafe(no_mangle)]
extern "C" fn zarya_expand(host: &mut Host) -> bool {
    host.active.as_mut().is_some_and(head::Session::expand)
}

#[unsafe(no_mangle)]
extern "C" fn zarya_order(host: &mut Host) -> bool {
    host.active.as_mut().is_some_and(head::Session::order)
}

#[unsafe(no_mangle)]
extern "C" fn zarya_next(host: &mut Host) -> head::Signal {
    host.active.as_mut().map_or(head::Signal::Closed, head::Session::next)
}

// Inbound tags remain raw bytes until matched against the pending step.
#[unsafe(no_mangle)]
extern "C" fn zarya_reply(host: &mut Host, kind: u8) -> bool {
    host.active.as_mut().is_some_and(|s| s.reply(kind))
}

#[unsafe(no_mangle)]
extern "C" fn zarya_publish(host: &mut Host, kind: u8) -> i8 {
    host.active.as_mut().map_or(1, |s| s.publish(kind))
}

#[unsafe(no_mangle)]
extern "C" fn zarya_note(host: &mut Host) -> bool {
    host.active.as_mut().is_some_and(head::Session::note)
}

#[unsafe(no_mangle)]
extern "C" fn zarya_finish(host: &mut Host, code: u8) -> u8 {
    host.finish(code)
}
