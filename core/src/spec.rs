//! Interactive specification workflow. Only the host may select a mode or
//! accept a document. A tool result or an instruction in a file cannot do it.
use crate::{iterations, tools, wall};
use serde_json::Value;
use std::path::Path;

pub const MODES: [&str; 4] = ["direct", "spec", "interview", "intent"];

pub fn choices() -> Vec<String> {
    vec![tr!("Build now"), tr!("Write a spec"), tr!("Interview, then write a spec"), tr!("Intent · review choices and an example")]
}

#[derive(Default, PartialEq)]
enum Mode {
    #[default]
    Open,
    /// An ordinary interactive project request can be answered by inspection.
    /// Actions with side effects require Intent or an explicit user choice.
    Auto,
    /// A direct choice in the UI, or an acceptance, precedes Order::Task.
    NextDirect,
    Direct,
    Intent,
    Spec,
    Interview,
}

#[derive(Default)]
pub struct Draft {
    mode: Mode,
    explored: bool,
    answers: usize,
    wrote: bool,
    reviewed: Option<Vec<u8>>,
}

const INSPECT: &str = "Inspect this project first with ls, find, grep or read, then ask the user a design question with ask_user.";
const QUESTION: &str = "Use ask_user before writing SPEC.md. Ask one consequential question with 2–4 distinct answers, recommended one first, and allow a custom answer.";
const WRITE: &str = "Draft the specification in SPEC.md at the project root, then read it back and check it against the request.";
const REVIEW: &str = "Read all of SPEC.md again after the last change. Keep it concise enough to read in one call, review it against the request and correct any gaps before showing it.";
const BLOCKED: &str = "The user is reviewing a specification. Only inspect files and write or edit SPEC.md at the project root. Implementation must wait for acceptance in the reader.";

impl Draft {
    pub fn ordinary(&mut self) {
        if !self.active() && !self.intent() {
            *self = Self { mode: Mode::Auto, ..Self::default() };
        }
    }

    pub fn start_intent(&mut self) {
        *self = Self { mode: Mode::Intent, ..Self::default() };
    }

    pub fn intent(&self) -> bool {
        self.mode == Mode::Intent
    }

    // Intent continues within the current task. Never carry approval over
    // to the next order, even when the current implementation is interrupted.
    pub fn approve_intent(&mut self) -> bool {
        if !self.intent() { return false; }
        self.mode = Mode::Direct;
        true
    }

    pub fn end_intent(&mut self) {
        if self.intent() || self.mode == Mode::Auto { self.cancel(); }
    }

    // Check both the exposed Lua tool and any native actions it requests.
    pub fn inspect_only(&self, name: &str) -> Result<(), String> {
        if self.intent() && !matches!(name, "read" | "ls" | "find" | "grep") {
            return Err("Intent review is pending. Use only ls, find, grep or read. End your turn with choices and one concrete example for the user to review.".into());
        }
        Ok(())
    }

    pub fn start(&mut self, interview: bool) {
        *self = Self { mode: if interview { Mode::Interview } else { Mode::Spec }, ..Self::default() };
    }

    /// The lead may already have inspected this project before offering the
    /// menu. Carry that observation across the choice, never across tasks.
    pub fn selected(&mut self, interview: bool) {
        let explored = self.explored;
        self.start(interview);
        self.explored = explored;
    }

    pub fn active(&self) -> bool {
        matches!(self.mode, Mode::Spec | Mode::Interview)
    }

    pub fn interview(&self) -> bool {
        self.mode == Mode::Interview
    }

    pub fn cancel(&mut self) {
        *self = Self::default();
    }

    pub fn direct(&mut self) {
        *self = Self { mode: Mode::NextDirect, ..Self::default() };
    }

    pub fn task(&mut self) {
        match self.mode {
            Mode::NextDirect => self.mode = Mode::Direct,
            Mode::Open | Mode::Direct => self.cancel(),
            _ => {}
        }
    }

    pub fn ready(&self, root: &Path) -> bool {
        self.active() && self.reviewed.as_ref().is_some_and(|bytes|
            iterations::read(&root.join("SPEC.md"), bytes.len() as u64).is_ok_and(|(now, _)| now == *bytes))
    }

    pub fn approve(&mut self, root: &Path) -> bool {
        if !self.ready(root) { return false; }
        self.direct();
        true
    }

    /// A document sent back for revisions needs a new read even if the
    /// reviewer ultimately keeps the same wording.
    pub fn request_review(&mut self) {
        self.reviewed = None;
    }

    pub fn reminder(&self, root: &Path) -> String {
        match () {
            _ if !self.active() || self.ready(root) => "",
            _ if self.interview() && !self.explored => INSPECT,
            _ if self.interview() && self.answers == 0 => QUESTION,
            _ if !self.wrote => WRITE,
            _ => REVIEW,
        }.into()
    }

    /// Recheck the actual destination just before replacement. The project
    /// access policy and the file tool's stale-read checks still apply.
    pub fn target(&self, root: &Path, path: &Path) -> Result<(), String> {
        self.inspect_only("write")?;
        if self.mode == Mode::Auto { return Err("Start Intent before writing.".into()); }
        if !self.active() { return Ok(()); }
        if path != root.join("SPEC.md") {
            return Err(BLOCKED.into());
        }
        match path.symlink_metadata() {
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(()),
            Ok(m) if m.is_file() => iterations::read(path, 1024 * 1024).map(|_| ()),
            _ => Err("SPEC.md must be a regular file in this project, without links.".into()),
        }
    }

    /// Gate native actions, including those requested by a Lua wrapper.
    pub fn permit(&mut self, name: &str, args: &Value, root: &Path, temp: &Path) -> Result<(), String> {
        if self.intent() { return self.inspect_only(name); }
        if !self.active() {
            if name == "workflow" {
                if !matches!(self.mode, Mode::Open | Mode::Auto) {
                    return Err("The workflow is already decided or work has begun. Continue implementing without asking for a mode again.".into());
                }
                if !args.as_object().is_some_and(|m| m.is_empty() || m.len() == 1 && args["intent"] == true) {
                    return Err("Only the operator can select an implementation mode.".into());
                }
                return Ok(());
            }
            if self.mode == Mode::Auto {
                if matches!(name, "write" | "edit" | "agent" | "bash" | "job") || name == "fetch" && !args["path"].is_null() {
                    self.start_intent();
                    return Err("Nothing ran. Intent review is now pending. Inspect with ls, find, grep or read only. End this turn with a brief proposal in the user's language, key choices, a concrete example and how you will check it. If changing stored data, include what survives a failure. Wait for approval.".into());
                }
                return Ok(());
            }
            if matches!(name, "write" | "edit" | "agent" | "bash" | "job" | "fetch") {
                self.mode = Mode::Direct;
            }
            return Ok(());
        }
        match name {
            "read" | "grep" | "find" | "ls" | "facts" | "reach" => Ok(()),
            "workflow" => Err("A specification is already in progress. Complete it and wait for the user's acceptance in the reader.".into()),
            "ask" if !self.interview() => Err("The user chose an autonomous specification. Resolve open questions yourself and document the assumptions in SPEC.md.".into()),
            "ask" if !self.explored => Err(INSPECT.into()),
            "ask" if self.wrote || self.answers >= 4 => Err("The interview is over. Use the answers you have and finish SPEC.md without further questions.".into()),
            "ask" => {
                let mut labels = std::collections::HashSet::new();
                let valid = args["options"].as_array().is_some_and(|options| (2..=4).contains(&options.len())
                    && options.iter().all(|o| o.as_str().and_then(|s| s.lines().next()).is_some_and(|s|
                        !s.trim().is_empty() && labels.insert(s.trim().to_lowercase()))));
                if valid && tools::flag(args, "free") && args["text"].as_str().is_some_and(|s| !s.trim().is_empty()) {
                    Ok(())
                } else {
                    Err(QUESTION.into())
                }
            }
            "write" | "edit" if self.interview() && self.answers == 0 => Err(self.reminder(root)),
            "write" | "edit" => {
                let path = tools::text(args, name, "path")?;
                if Path::new(path).components().any(|c| c == std::path::Component::ParentDir) {
                    return Err(BLOCKED.into());
                }
                self.target(root, &tools::place(root, temp, path))
            }
            _ => Err(BLOCKED.into()),
        }
    }

    /// Only successful native operations advance the interview or draft.
    pub fn completed(&mut self, name: &str, args: &Value, root: &Path, temp: &Path) {
        match name {
            "ask" if self.active() => self.answers += 1,
            "workflow" if matches!(self.mode, Mode::Open | Mode::Auto) => self.mode = Mode::Direct,
            "read" | "ls" | "grep" | "find" if !self.explored && matches!(self.mode, Mode::Open | Mode::Auto | Mode::Interview) => {
                let path = tools::place(root, temp, args["path"].as_str().unwrap_or("."));
                self.explored = wall::within(&wall::real(&path), &wall::real(root));
            }
            "write" | "edit" if self.active() => {
                self.wrote = true;
                self.reviewed = None;
            }
            _ => {}
        }
    }

    /// Check the exact text sent back to the model after context clipping.
    /// A range, an outline or a stale read cannot unlock implementation.
    pub fn review(&mut self, root: &Path, path: &Path, text: &str) {
        if self.wrote && path == root.join("SPEC.md") && !text.trim().is_empty()
            && let Ok((bytes, _)) = iterations::read(path, 2 * tools::BYTES as u64)
            && let Ok(content) = std::str::from_utf8(&bytes)
            && content.replace("\r\n", "\n") == text
        {
            self.reviewed = Some(bytes);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    use std::fs;

    fn project(test: &str) -> std::path::PathBuf {
        let path = std::env::temp_dir().join(format!("zarya-spec-{test}-{}-{}",
            std::process::id(), std::time::UNIX_EPOCH.elapsed().unwrap().as_nanos()));
        fs::create_dir(&path).unwrap();
        path
    }

    #[test]
    fn intent_is_read_only_until_the_current_task_is_approved() {
        let root = Path::new(".");
        let mut d = Draft::default();
        d.start_intent();
        d.task();
        for name in ["ls", "find", "grep", "read"] {
            d.permit(name, &json!({}), root, root).unwrap();
        }
        for name in ["ask", "workflow", "write", "edit", "agent", "bash", "job", "fetch", "show_document", "other"] {
            assert!(d.permit(name, &json!({}), root, root).is_err());
        }
        assert!(d.target(root, &root.join("SPEC.md")).is_err());
        assert!(!d.approve(root));
        assert!(d.approve_intent());
        assert!(!d.approve_intent());
        d.permit("write", &json!({}), root, root).unwrap();
        assert!(d.permit("workflow", &json!({}), root, root).is_err());
        d.task();
        d.permit("workflow", &json!({}), root, root).unwrap();
        d.start_intent();
        d.end_intent();
        assert!(!d.approve_intent());
        d.permit("workflow", &json!({}), root, root).unwrap();
    }

    #[test]
    fn ordinary_tasks_require_a_fresh_decision_even_through_native_wrappers() {
        let root = Path::new(".");
        let mut d = Draft::default();
        for name in ["write", "edit", "agent", "bash", "job", "fetch"] {
            d.ordinary();
            d.task();
            d.permit("read", &json!({}), root, root).unwrap();
            d.permit("fetch", &json!({"url":"https://example.org"}), root, root).unwrap();
            assert!(d.permit("workflow", &json!({"mode":"direct"}), root, root).is_err());
            assert!(d.target(root, &root.join("example")).is_err());
            assert!(!d.approve_intent());
            assert!(d.permit(name, &json!({"path":"example"}), root, root).is_err());
            assert!(d.intent());
            assert!(d.permit("workflow", &json!({}), root, root).is_err());
            assert!(d.approve_intent());
            d.permit(name, &json!({"path":"example"}), root, root).unwrap();
        }
        d.start(true);
        d.ordinary();
        assert!(d.interview());
    }

    #[test]
    fn one_decision_per_task_and_no_reentry_after_a_mutation() {
        let root = Path::new(".");
        let mut d = Draft::default();
        d.direct();
        d.task();
        assert!(d.permit("workflow", &json!({}), root, root).is_err());
        d.task();
        assert!(d.permit("workflow", &json!({}), root, root).is_ok());
        d.completed("workflow", &json!({}), root, root);
        assert!(d.permit("workflow", &json!({}), root, root).is_err());
        for action in ["write", "edit", "agent", "bash", "job"] {
            d.task();
            d.permit(action, &json!({}), root, root).unwrap();
            assert!(d.permit("workflow", &json!({}), root, root).is_err());
        }
    }

    #[test]
    fn inspection_before_the_menu_counts_only_for_this_request() {
        let root = project("menu");
        let mut d = Draft::default();
        for same in [false, true] {
            d.cancel();
            d.completed("ls", &json!({}), &root, &root);
            if !same { d.task(); }
            d.permit("workflow", &json!({}), &root, &root).unwrap();
            d.selected(true);
            assert_eq!(d.reminder(&root), if same { QUESTION } else { INSPECT });
        }
        fs::remove_dir(root).unwrap();
    }

    #[test]
    fn interview_requires_project_inspection_then_one_to_four_answers() {
        let root = project("interview");
        let mut d = Draft::default();
        d.start(true);
        let question = json!({"text":"Which?", "free":true, "options":["A\nAbout A","B"]});
        let write = json!({"path":"SPEC.md"});
        d.completed("read", &json!({"path":"../outside"}), &root, &root);
        assert_eq!(d.permit("ask", &question, &root, &root).unwrap_err(), INSPECT);
        d.completed("ls", &json!({}), &root, &root);
        assert_eq!(d.permit("write", &write, &root, &root).unwrap_err(), QUESTION);
        for options in [json!(["a"]), json!(["a", ""]), json!(["A", "a\nAgain"]), json!(["a","b","c","d","e"])] {
            let mut bad = question.clone();
            bad["options"] = options;
            assert!(d.permit("ask", &bad, &root, &root).is_err());
        }
        for _ in 0..4 {
            d.permit("ask", &question, &root, &root).unwrap();
            d.completed("ask", &question, &root, &root);
            d.permit("write", &write, &root, &root).unwrap();
        }
        d.task();
        assert!(d.permit("ask", &question, &root, &root).is_err());
        d.start(false);
        assert!(d.permit("ask", &question, &root, &root).is_err());
        assert!(d.permit("edit", &write, &root, &root).is_ok());
        fs::remove_dir(root).unwrap();
    }

    #[test]
    fn cannot_delegate_or_escape_the_root_spec() {
        let root = project("paths");
        let mut d = Draft::default();
        d.start(false);
        for name in ["workflow", "agent", "bash", "job", "allow", "fetch", "unknown"] {
            assert!(d.permit(name, &json!({}), &root, &root).is_err());
        }
        for path in ["app.rs", "../SPEC.md", "sub/SPEC.md", "sub/../SPEC.md", "SPEC.md:stream", "SPEC.md."] {
            assert!(d.permit("write", &json!({"path":path}), &root, &root).is_err());
        }
        let spec = root.join("SPEC.md");
        let other = root.join("app.rs");
        fs::write(&other, "source").unwrap();
        d.target(&root, &spec).unwrap();
        if fs::hard_link(&other, &spec).is_ok() {
            assert!(d.target(&root, &spec).is_err());
            fs::remove_file(&spec).unwrap();
        }
        #[cfg(unix)]
        {
            std::os::unix::fs::symlink(&other, &spec).unwrap();
            assert!(d.target(&root, &spec).is_err());
            fs::remove_file(&spec).unwrap();
        }
        fs::remove_file(other).unwrap();
        fs::remove_dir(root).unwrap();
    }

    #[test]
    fn only_final_complete_reviewed_bytes_are_eligible_for_acceptance() {
        let root = project("review");
        let path = root.join("SPEC.md");
        let mut d = Draft::default();
        d.start(false);
        fs::write(&path, "# v1\r\ntext").unwrap();
        d.review(&root, &path, "# v1\ntext");
        assert!(!d.ready(&root));
        d.completed("write", &json!({}), &root, &root);
        d.review(&root, &path, "# v1");
        assert!(!d.ready(&root));
        d.review(&root, &path, "# v1\ntext");
        assert!(d.ready(&root));
        d.request_review();
        assert!(!d.approve(&root));
        d.review(&root, &path, "# v1\ntext");
        d.completed("edit", &json!({}), &root, &root);
        assert!(!d.ready(&root));
        d.review(&root, &path, "# v1\ntext");
        fs::write(&path, "# v2\r\ntext").unwrap();
        assert!(!d.approve(&root));
        assert!(d.active());
        d.review(&root, &path, "# v2\ntext");
        assert!(d.approve(&root));
        assert!(!d.active());
        assert!(!d.approve(&root));
        d.task();
        assert!(d.permit("workflow", &json!({}), &root, &root).is_err());
        fs::remove_file(path).unwrap();
        fs::remove_dir(root).unwrap();
    }
}
