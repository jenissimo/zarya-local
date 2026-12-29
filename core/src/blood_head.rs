// SPDX-License-Identifier: Apache-2.0
//! The host keeps the stream state. Blood borrows the fields and fills a
//! reusable line buffer. Retrying a large line never replays the transition.
use super::{Event, Head, json_line};
use crate::blood::check_trap;

#[repr(u8)]
#[derive(Clone, Copy)]
enum Message {
    Hire, Inference, Answer, Call, Fold, Loading, Loaded, Note, Guard, Result, Restored, End,
}

#[repr(C)]
#[derive(Default)]
struct Fields {
    first: u64,
    second: u64,
    running: u32,
    exit: i32,
    has_running: bool,
    has_exit: bool,
    bad: bool,
    trouble: bool,
    inner: bool,
    blank: bool,
}

const _: () = assert!(size_of::<Head>() == 16 && align_of::<Head>() == 8);
const _: () = assert!(size_of::<Fields>() == 32 && align_of::<Fields>() == 8);

unsafe extern "C" {
    fn zarya_head(h: &mut Head, kind: Message, fields: &Fields);
    fn zarya_json(kind: Message, fields: &Fields, text: *const u8, text_len: usize,
                  other: *const u8, other_len: usize, raw: *const u8, raw_len: usize,
                  out: *mut u8, cap: usize) -> u64;
}

fn advance(h: &mut Head, kind: Message, f: &Fields) {
    // SAFETY: both records match the generated header. The unique mutable
    // borrow and the shared fields live for this call only.
    unsafe { zarya_head(h, kind, f) };
    check_trap();
}

pub(super) fn process(h: &mut Head, event: &mut Event, inner: bool, line: &mut Vec<u8>) {
    let mut f = Fields { inner, ..Fields::default() };
    let mut text = "";
    let mut other = "";
    let mut args = None;
    let mut time = None;
    let kind = match event {
        Event::Hire(role) => { text = role; Message::Hire }
        Event::Inference(data) => {
            advance(h, Message::Inference, &f);
            if h.emit {
                data["request"] = h.requests.into();
                json_line(data, inner, line);
            }
            return;
        }
        Event::Answer(answer, finish, context, written) => {
            text = answer;
            other = finish;
            f.first = *context;
            f.second = *written;
            f.blank = text.trim().is_empty();
            Message::Answer
        }
        Event::Call(id, name, value) => {
            text = id;
            other = name;
            args = Some(value);
            Message::Call
        }
        Event::Fold(before, after, notes) => {
            f.first = *before;
            f.second = *after;
            text = notes;
            Message::Fold
        }
        Event::Loading(model, usual) => { text = model; time = Some(*usual); Message::Loading }
        Event::Loaded(seconds) => { time = Some(*seconds); Message::Loaded }
        Event::Note(note) => { text = note; Message::Note }
        Event::Guard(trouble) => {
            f.trouble = trouble.is_some();
            text = trouble.as_deref().unwrap_or_default();
            Message::Guard
        }
        Event::Result(done, seconds) => {
            text = &done.text;
            time = Some(*seconds);
            f.has_running = done.running.is_some();
            f.running = done.running.unwrap_or_default();
            f.has_exit = done.exit.is_some();
            f.exit = done.exit.unwrap_or_default();
            f.bad = done.bad;
            Message::Result
        }
        Event::Restored(context) => { f.first = *context; Message::Restored }
        Event::End(trouble) => {
            f.trouble = trouble.is_some();
            text = trouble.as_deref().unwrap_or_default();
            Message::End
        }
    };
    advance(h, kind, &f);
    if !h.emit { return; }
    let raw = if let Some(value) = args {
        serde_json::to_vec(value).unwrap()
    } else if let Some(seconds) = time {
        serde_json::to_vec(&seconds).unwrap()
    } else {
        Vec::new()
    };
    line.resize(text.len() + other.len() + raw.len() + 128, 0);
    loop {
        // SAFETY: all pointer/size_t pairs refer to disjoint, live slices.
        // Only line is writable. Blood does not retain the pointers.
        let size = unsafe {
            zarya_json(kind, &f, text.as_ptr(), text.len(), other.as_ptr(), other.len(),
                       raw.as_ptr(), raw.len(), line.as_mut_ptr(), line.len())
        };
        check_trap();
        let size = usize::try_from(size).unwrap();
        assert!(size > 0, "Blood returned an empty JSON event");
        if size <= line.len() {
            line.truncate(size);
            break;
        }
        line.resize(size, 0);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::tools::Done;
    use serde_json::json;

    fn trace() -> Vec<Event> {
        let special = (0..=31).map(char::from).collect::<String>() + " \"\\/\u{7f}Заря 🌍\u{2028}";
        vec![
            Event::Hire(special.clone()),
            Event::Loading("model".into(), 1e-22),
            Event::Loading("second".into(), 7.0),
            Event::Loaded(f64::NAN),
            Event::Restored(u64::MAX),
            Event::Inference(json!({"type":"inference","timings":{"cached":null},"request":0})),
            Event::Answer(special.clone(), "done".into(), u64::MAX, 0),
            Event::Answer("\u{3000}\t".into(), "".into(), 12, u64::MAX),
            Event::Call("tool\"id".into(), "bash".into(), json!({"argv":[special, null, 12.3]})),
            Event::Fold(20, 1, "".into()),
            Event::Fold(5, 2, special.clone()),
            Event::Guard(None),
            Event::Guard(Some("".into())),
            Event::Note(special.repeat(2048)),
            Event::Result(Done::text("ok"), -0.0),
            Event::Result(Done { bad: true, running: Some(u32::MAX), exit: Some(i32::MIN),
                                 ..Done::text(&special) }, 1.25e30),
            Event::Inference(json!({"type":"inference","request":-1,"more":[true,{}]})),
        ]
    }

    #[test]
    fn events_and_transitions_match_rust() {
        for events in [false, true] {
            for inner in [false, true] {
                for error in [None, Some("no\nanswer".to_owned())] {
                    let initial = || Head { events, ..Head::default() };
                    let (mut rust, mut blood) = (initial(), initial());
                    let run = || trace().into_iter().map(|e| (e, inner))
                        .chain(trace().into_iter().map(|e| (e, !inner)))
                        .chain([(Event::End(error.clone()), inner)]);
                    let (mut a, mut b) = (Vec::new(), Vec::new());
                    for (index, ((mut left, child), (mut right, _))) in run().zip(run()).enumerate() {
                        a.clear();
                        b.clear();
                        super::super::rust_event(&mut rust, &mut left, child, &mut a);
                        process(&mut blood, &mut right, child, &mut b);
                        assert_eq!(rust, blood, "transition {index}, child {child}");
                        assert_eq!(a, b, "JSON line {index}, child {child}");
                    }
                }
            }
        }
    }
}
