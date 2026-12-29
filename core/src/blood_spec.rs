// SPDX-License-Identifier: Apache-2.0
//! The host keeps the actual reviewed bytes. Only typed operator events can
//! authorize a transition. Native actions supply a name to Permit/Completed.
use super::*;

#[repr(C)]
#[derive(Default, Clone, Copy, Debug, PartialEq)]
struct State {
    answers: u64,
    mode: u8,
    explored: bool,
    wrote: bool,
    reviewed: bool,
}

#[derive(Default)]
#[cfg_attr(test, derive(Clone))]
pub struct Draft {
    state: State,
    reviewed: Option<Vec<u8>>,
}

#[repr(u8)]
enum Event {
    Ordinary, StartIntent, ApproveIntent, EndIntent, Start, Selected, Cancel, Direct, Task,
    Approve, RequestReview, Review, Ready, Reminder, Target, Inspect, Permit, Completed,
    Observed, Active, Interview, Intent,
}

#[derive(Debug, PartialEq)]
enum Reply {
    No, Yes, CheckMenu, CheckQuestion, CheckTarget, CheckProject, Reminder, Message(&'static str),
}
use Reply::*;

const _: () = assert!(size_of::<State>() == 16 && align_of::<State>() == 8);

unsafe extern "C" {
    fn zarya_spec(d: &mut State, event: Event, name: *const u8, len: usize, flag: bool) -> u8;
}

impl State {
    fn step(&mut self, event: Event, name: &str, flag: bool) -> Reply {
        // SAFETY: The record and event follow the generated C header. Both
        // borrows are exclusive of each other and valid throughout the call.
        let tag = unsafe { zarya_spec(self, event, name.as_ptr(), name.len(), flag) };
        crate::blood::check_trap();
        match tag {
            0 => No, 1 => Yes, 2 => CheckMenu, 3 => CheckQuestion, 4 => CheckTarget,
            5 => CheckProject, 6 => Reminder, 7 => Message(INSPECT), 8 => Message(QUESTION),
            9 => Message(WRITE), 10 => Message(REVIEW), 11 => Message(BLOCKED),
            12 => Message(PENDING), 13 => Message(NEED_INTENT), 14 => Message(DECIDED),
            15 => Message(BEGIN_INTENT), 16 => Message(IN_PROGRESS), 17 => Message(AUTONOMOUS),
            18 => Message(FINISHED),
            _ => panic!("Unknown Blood workflow response {tag}"),
        }
    }
}

impl Draft {
    fn query(&self, event: Event, name: &str, flag: bool) -> Reply {
        let mut state = self.state;
        state.step(event, name, flag)
    }

    fn apply(&mut self, event: Event, name: &str, flag: bool) -> Reply {
        let reply = self.state.step(event, name, flag);
        if !self.state.reviewed { self.reviewed = None; }
        reply
    }

    fn command(&mut self, event: Event, flag: bool) {
        assert_eq!(self.apply(event, "", flag), Yes);
    }

    pub fn ordinary(&mut self) { self.command(Event::Ordinary, false); }
    pub fn start_intent(&mut self) { self.command(Event::StartIntent, false); }
    pub fn end_intent(&mut self) { self.command(Event::EndIntent, false); }
    pub fn start(&mut self, interview: bool) { self.command(Event::Start, interview); }
    pub fn selected(&mut self, interview: bool) { self.command(Event::Selected, interview); }
    pub fn cancel(&mut self) { self.command(Event::Cancel, false); }
    pub fn direct(&mut self) { self.command(Event::Direct, false); }
    pub fn task(&mut self) { self.command(Event::Task, false); }
    pub fn request_review(&mut self) { self.command(Event::RequestReview, false); }
    pub fn active(&self) -> bool { self.query(Event::Active, "", false) == Yes }
    pub fn interview(&self) -> bool { self.query(Event::Interview, "", false) == Yes }
    pub fn intent(&self) -> bool { self.query(Event::Intent, "", false) == Yes }
    pub fn approve_intent(&mut self) -> bool { self.apply(Event::ApproveIntent, "", false) == Yes }

    pub fn ready(&self, root: &Path) -> bool {
        self.query(Event::Ready, "", current(root, self.reviewed.as_deref())) == Yes
    }

    pub fn approve(&mut self, root: &Path) -> bool {
        self.apply(Event::Approve, "", current(root, self.reviewed.as_deref())) == Yes
    }

    pub fn reminder(&self, root: &Path) -> String {
        match self.query(Event::Reminder, "", current(root, self.reviewed.as_deref())) {
            Yes => String::new(),
            Message(s) => s.into(),
            _ => unreachable!(),
        }
    }

    pub fn inspect_only(&self, name: &str) -> Result<(), String> {
        match self.query(Event::Inspect, name, false) {
            Yes => Ok(()),
            Message(s) => Err(s.into()),
            _ => unreachable!(),
        }
    }

    pub fn target(&self, root: &Path, path: &Path) -> Result<(), String> {
        match self.query(Event::Target, "", false) {
            Yes => Ok(()),
            CheckTarget => check_destination(root, path),
            Message(s) => Err(s.into()),
            _ => unreachable!(),
        }
    }

    pub fn permit(&mut self, name: &str, args: &Value, root: &Path, temp: &Path) -> Result<(), String> {
        match self.apply(Event::Permit, name, !args["path"].is_null()) {
            Yes => Ok(()),
            CheckMenu => check_menu(args),
            CheckQuestion => check_question(args),
            CheckTarget => self.target(root, &spec_path(name, args, root, temp)?),
            Reminder => Err(self.reminder(root)),
            Message(s) => Err(s.into()),
            _ => unreachable!(),
        }
    }

    pub fn completed(&mut self, name: &str, args: &Value, root: &Path, temp: &Path) {
        match self.apply(Event::Completed, name, false) {
            CheckProject => {
                if in_project(args, root, temp) { self.command(Event::Observed, false); }
            }
            Yes => {}
            _ => unreachable!(),
        }
    }

    pub fn review(&mut self, root: &Path, path: &Path, text: &str) {
        if self.state.wrote && let Some(bytes) = reviewed_bytes(root, path, text) {
            self.command(Event::Review, true);
            self.reviewed = Some(bytes);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    use std::fs;

    fn state_of(r: &RustDraft) -> State {
        State {
            mode: r.mode as u8, explored: r.explored, answers: r.answers as u64, wrote: r.wrote,
            reviewed: r.reviewed.is_some(),
        }
    }

    #[test]
    fn every_transition_and_gate_matches_the_rust_workflow() {
        let root = crate::spec::tests::project("parity");
        let spec = root.join("SPEC.md");
        let other = root.join("other.rs");
        fs::write(&spec, "first\r\nnext").unwrap();
        let args = [
            json!({}), json!({"intent":true}), json!({"intent":true,"approved":true}),
            json!({"path":null}), json!({"path":false}), json!({"path":"SPEC.md"}),
            json!({"path":"sub/../SPEC.md"}), json!({"path":"../other.rs"}),
            json!({"options":["test","TEST\nsame"],"free":true,"text":"?"}),
            json!({"options":["А","а"],"free":"true","text":"?"}),
            json!({"options":["А","Б"],"free":"true","text":"?"}),
        ];
        for mode in [Mode::Open, Mode::Auto, Mode::NextDirect, Mode::Direct, Mode::Intent, Mode::Spec, Mode::Interview] {
            for (explored, answers, wrote, snapshot) in [
                (false, 0, false, None), (true, 0, false, None), (true, 1, false, None),
                (true, 3, false, None), (true, 4, false, None), (true, 1, true, None),
                (true, 1, true, Some("first\r\nnext")), (true, 1, true, Some("first\r\nlast")),
            ] {
                if answers > 0 && !matches!(mode, Mode::Spec | Mode::Interview) { continue; }
                let reviewed = snapshot.map(|s| s.as_bytes().to_vec());
                let r = RustDraft { mode, explored, answers, wrote, reviewed };
                let b = Draft { state: state_of(&r), reviewed: r.reviewed.clone() };
                macro_rules! compare {
                    ($call:ident($($arg:expr),*)) => {{
                        let (mut rust, mut blood) = (r.clone(), b.clone());
                        let expected = rust.$call($($arg),*);
                        let got = blood.$call($($arg),*);
                        assert_eq!(got, expected, "{mode:?} {}", stringify!($call));
                        assert_eq!(blood.state, state_of(&rust), "{mode:?} {}", stringify!($call));
                        assert_eq!(blood.reviewed, rust.reviewed, "{mode:?} {}", stringify!($call));
                    }};
                }
                assert_eq!(b.active(), r.active());
                assert_eq!(b.interview(), r.interview());
                assert_eq!(b.intent(), r.intent());
                assert_eq!(b.reminder(&root), r.reminder(&root));
                assert_eq!(b.ready(&root), r.ready(&root));
                assert_eq!(b.target(&root, &spec), r.target(&root, &spec));
                assert_eq!(b.target(&root, &other), r.target(&root, &other));
                compare!(ordinary());
                compare!(start_intent());
                compare!(approve_intent());
                compare!(end_intent());
                compare!(cancel());
                compare!(direct());
                compare!(task());
                compare!(request_review());
                compare!(approve(&root));
                compare!(review(&root, &spec, "first\nnext"));
                compare!(review(&root, &spec, "first"));
                compare!(review(&root, &other, "first\nnext"));
                for interview in [true, false] {
                    compare!(start(interview));
                    compare!(selected(interview));
                }
                for name in [
                    "read", "ls", "find", "grep", "facts", "reach", "ask", "workflow", "write", "edit",
                    "fetch", "agent", "job", "bash", "allow", "show_document", "approve_intent", "read\0", "",
                ] {
                    assert_eq!(b.inspect_only(name), r.inspect_only(name));
                    for arg in &args {
                        compare!(permit(name, arg, &root, &root));
                        compare!(completed(name, arg, &root, &root));
                    }
                }
            }
        }
        fs::remove_file(spec).unwrap();
        fs::remove_dir(root).unwrap();
    }
}
