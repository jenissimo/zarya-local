//! Zarya without a screen: one task, for scripts, the benchmarks and other agents.
use crate::agent::{How, Agent, Order, Setup, Step};
use crate::ext::Ext;
use crate::hooks;
#[cfg(any(not(feature = "blood"), test))]
use serde_json::json;
use serde_json::Value;
use std::io::Write;
use std::path::PathBuf;
use std::sync::mpsc::channel;

#[cfg(feature = "blood")]
#[path = "blood_head.rs"]
mod blood_head;

// Only complete, visible events cross into the output protocol. Rust owns the
// channels, plugin callbacks, stdout and the strings for the entire operation.
enum Event {
    Hire(String),
    Inference(Value),
    Answer(String, String, u64, u64),
    Call(String, String, Value),
    Fold(u64, u64, String),
    Loading(String, f64),
    Loaded(f64),
    Note(String),
    Guard(Option<String>),
    Result(crate::tools::Done, f64),
    Restored(u64),
    End(Option<String>),
}

#[repr(C)]
#[derive(Debug, Default, PartialEq)]
struct Head {
    requests: u64,
    events: bool,
    loading: bool,
    emit: bool,
    remember: bool,
    print_last: bool,
    code: i8,
}

struct Output {
    head: Head,
    last: String,
    line: Vec<u8>,
}

impl Output {
    fn say(&mut self, mut event: Event, inner: bool) {
        self.line.clear();
        #[cfg(feature = "blood")]
        blood_head::process(&mut self.head, &mut event, inner, &mut self.line);
        #[cfg(not(feature = "blood"))]
        rust_event(&mut self.head, &mut event, inner, &mut self.line);
        if self.head.emit {
            let _ = std::io::stdout().lock().write_all(&self.line);
        }
        match event {
            Event::Answer(text, ..) if self.head.remember => self.last = text,
            Event::End(Some(why)) => eprintln!("{why}"),
            Event::End(None) if self.head.print_last => println!("{}", self.last.trim()),
            _ => {}
        }
    }
}

// Inference carries server-defined metrics, so preserve the open object.
fn json_line(event: &mut Value, inner: bool, line: &mut Vec<u8>) {
    if inner {
        event["inner"] = true.into();
    }
    serde_json::to_writer(&mut *line, event).unwrap();
    line.push(b'\n');
}

#[cfg(any(not(feature = "blood"), test))]
fn rust_event(h: &mut Head, event: &mut Event, inner: bool, line: &mut Vec<u8>) {
    h.emit = h.events;
    h.remember = false;
    h.print_last = false;
    h.code = -1;
    match event {
        Event::Inference(_) => h.requests += 1,
        Event::Answer(text, ..) => h.remember = !h.events && !inner && !text.trim().is_empty(),
        Event::Loading(..) => {
            h.emit &= !h.loading;
            h.loading = true;
        }
        Event::End(trouble) => {
            h.print_last = !h.events && trouble.is_none();
            h.code = trouble.is_some() as i8;
        }
        _ => {}
    }
    if !h.emit { return; }
    let mut data = match event {
        Event::Hire(role) => json!({ "type": "hire", "role": role }),
        Event::Inference(data) => {
            data["request"] = h.requests.into();
            return json_line(data, inner, line);
        }
        Event::Answer(text, finish, context, written) => json!({ "type": "answer", "text": text, "finish": finish, "context": context, "written": written }),
        Event::Call(id, name, args) => json!({ "type": "call", "id": id, "name": name, "args": args }),
        Event::Fold(before, after, notes) => json!({ "type": "fold", "before": before, "after": after, "fallback": notes.is_empty(), "notes": notes }),
        Event::Loading(model, usual) => json!({ "type": "loading", "model": model, "usual": usual }),
        Event::Loaded(seconds) => json!({ "type": "loaded", "seconds": seconds }),
        Event::Note(text) => json!({ "type": "note", "text": text }),
        Event::Guard(trouble) => json!({ "type": "guard", "trouble": trouble }),
        Event::Result(done, seconds) => json!({ "type": "result", "bad": done.bad, "seconds": seconds, "text": done.text, "running": done.running, "exit": done.exit }),
        Event::Restored(context) => json!({ "type": "restored", "context": context }),
        Event::End(trouble) => json!({ "type": "end", "trouble": trouble }),
    };
    json_line(&mut data, inner, line);
}

pub struct Task {
    pub setup: Setup,
    pub ext: Ext,
    pub task: String,
    pub events: bool,
    pub resume: Option<PathBuf>,
}

impl Task {
    pub fn interactive_only(&self) -> bool {
        self.task.split_whitespace().next() == Some("/intent")
    }
}

// The host keeps the typed channel payloads, including every response sender.
// A consumer can select a response or output only for the pending step.
#[repr(u8)]
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Signal {
    Closed, Quiet, Hire, Fired, Inference, Answer, Call, Folding, Fold, Loading, Loaded,
    Note, Ask, Guard, Act, Did, Result, Circle, Restored, Finish, End,
}

pub struct Session {
    ext: Ext,
    agent: Agent,
    receive: std::sync::mpsc::Receiver<Step>,
    resume: Option<PathBuf>,
    task: Option<String>,
    expanded: Option<(String, String)>,
    output: Output,
    pending: Option<Step>,
    inner: bool,
    replied: bool,
}

impl Session {
    pub fn start(job: Task) -> Self {
        let Task { setup, ext, task, events, resume } = job;
        let (send, receive) = channel();
        let agent = Agent::start(setup, move |step| { let _ = send.send(step); });
        let output = Output { head: Head { events, ..Head::default() }, last: String::new(), line: Vec::new() };
        Self {
            ext, agent, receive, resume, task: Some(task), expanded: None, output,
            pending: None, inner: false, replied: false,
        }
    }

    pub fn restore(&mut self) -> bool {
        let Some(path) = self.resume.take() else { return false };
        self.agent.order(Order::Open(path));
        true
    }

    pub fn expand(&mut self) -> bool {
        let Some(line) = self.task.as_deref().and_then(|s| s.strip_prefix('/')) else { return false };
        let (name, args) = line.split_once(char::is_whitespace).unwrap_or((line, ""));
        if self.ext.run(name, args.trim()).0 { self.expanded = self.ext.sent(); }
        true
    }

    pub fn order(&mut self) -> bool {
        if self.resume.is_some() { return false; }
        let Some(task) = self.task.take() else { return false };
        let (text, asked) = self.expanded.take().unwrap_or_else(|| (task.clone(), task));
        let ext = &self.ext;
        ext.emit("task", asked.as_str().into());
        let how = How { system: ext.prompt(), tools: ext.tools(), fold: ext.fold(None), thoughts: ext.thoughts() };
        self.agent.order(Order::Task { asked, text, how });
        true
    }

    pub fn next(&mut self) -> Signal {
        if self.pending.is_some() || self.task.is_some() { return Signal::Closed; }
        let Ok(step) = self.receive.recv() else { return Signal::Closed };
        let (step, inner) = match step {
            Step::Inner(step) => (*step, true),
            step => (step, false),
        };
        self.inner = inner;
        self.replied = false;
        let kind = match &step {
            Step::Hire { .. } => Signal::Hire,
            Step::Fired => Signal::Fired,
            Step::Inference(_) => Signal::Inference,
            Step::Reply { .. } => Signal::Answer,
            Step::Call { .. } => Signal::Call,
            Step::Folding { .. } => Signal::Folding,
            Step::Folded { .. } => Signal::Fold,
            Step::Loading(_) => Signal::Loading,
            Step::Loaded(Ok(_)) => Signal::Loaded,
            Step::Notice(..) => Signal::Note,
            Step::Ask { .. } => Signal::Ask,
            Step::Guard(_) => Signal::Guard,
            Step::Act { .. } => Signal::Act,
            Step::Did { .. } => Signal::Did,
            Step::Result { .. } => Signal::Result,
            Step::Circle { .. } => Signal::Circle,
            Step::Restored { .. } => Signal::Restored,
            Step::Finish { .. } => Signal::Finish,
            Step::End(_) => Signal::End,
            _ => return Signal::Quiet,
        };
        self.pending = Some(step);
        kind
    }

    pub fn reply(&mut self, kind: Signal) -> bool {
        if self.replied { return false; }
        let Some(step) = self.pending.as_mut() else { return false };
        let ext = &self.ext;
        match (kind, step) {
            (Signal::Hire, Step::Hire { role, system, tools, answer }) =>
                drop(answer.send(ext.hire(role, system, tools.take()))),
            (Signal::Fired, Step::Fired) => ext.fired(),
            (Signal::Call, Step::Call { call, args, answer }) => drop(answer.send(hooks::call(ext, call, args))),
            (Signal::Folding, Step::Folding { asked, changed, notes, answer }) =>
                drop(answer.send(ext.folded(asked, changed, notes))),
            // This channel can never submit an operator approval.
            (Signal::Ask, Step::Ask { answer, .. }) => drop(answer.send(None)),
            (Signal::Guard, Step::Guard(trouble)) => ext.tell("walled", trouble.is_none() && cfg!(windows)),
            (Signal::Act, Step::Act { name, args, answer }) => drop(answer.send(ext.act(name, args))),
            (Signal::Did, Step::Did { done, answer }) => drop(answer.send(ext.did(std::mem::take(done)))),
            (Signal::Result, Step::Result { done, seconds, answer }) => drop(answer.send(hooks::result(ext, done, *seconds))),
            (Signal::Circle, Step::Circle { steps, times, again, same, answer }) =>
                drop(answer.send(hooks::circle(ext, steps, *times, *again, *same))),
            (Signal::Finish, Step::Finish { reply, running, answer }) => drop(answer.send(hooks::finish(ext, reply, running))),
            _ => return false,
        }
        self.replied = true;
        if !matches!(kind, Signal::Hire | Signal::Call | Signal::Guard | Signal::Result) { self.pending = None; }
        true
    }

    // -1 continues, 0 or 1 ends the stream. A mismatched dispatch fails closed.
    pub fn publish(&mut self, kind: Signal) -> i8 {
        if !self.replied && matches!(kind, Signal::Hire | Signal::Call | Signal::Guard | Signal::Result) {
            return 1;
        }
        let Some(step) = self.pending.take() else { return 1 };
        let event = match (kind, step) {
            (Signal::Hire, Step::Hire { role, .. }) => Event::Hire(role),
            (Signal::Inference, Step::Inference(event)) => Event::Inference(event),
            (Signal::Answer, Step::Reply { text, finish, context, written }) => Event::Answer(text, finish, context, written),
            (Signal::Call, Step::Call { call, mut args, .. }) => {
                // The readable card label is not part of the replayable call.
                if call.name == "bash" && args.get("argv").is_some() {
                    args = serde_json::from_str(&call.args).unwrap_or(args);
                }
                Event::Call(call.id, call.name, args)
            }
            (Signal::Fold, Step::Folded { before, after, notes }) => Event::Fold(before, after, notes),
            (Signal::Loading, Step::Loading(load)) => Event::Loading(load.name, load.usual),
            (Signal::Loaded, Step::Loaded(Ok(seconds))) => Event::Loaded(seconds),
            (Signal::Note, Step::Notice(text, _)) => Event::Note(text),
            (Signal::Guard, Step::Guard(trouble)) => Event::Guard(trouble),
            (Signal::Result, Step::Result { done, seconds, .. }) => Event::Result(done, seconds),
            (Signal::Restored, Step::Restored { context, .. }) => Event::Restored(context),
            (Signal::End, Step::End(end)) => Event::End(end.err()),
            _ => return 1,
        };
        self.output.say(event, self.inner);
        self.output.head.code
    }

    pub fn note(&mut self) -> bool {
        let Some(text) = self.ext.said().or_else(|| self.ext.report()) else { return false };
        self.output.say(Event::Note(text), self.inner);
        true
    }
}

/// Reference driver for the Rust executable. The native Blood executable
/// drives the same channel operations directly from client/session.blood.
pub fn run(job: Task) -> i32 {
    if job.interactive_only() {
        eprintln!("{}", tr!("/intent requires an interactive terminal. Open Zarya without -p."));
        return 2;
    }
    let (restore, expand) = (job.resume.is_some(), job.task.starts_with('/'));
    let mut s = Session::start(job);
    if restore && !s.restore() || expand && !s.expand() || !s.order() { return 1; }
    loop {
        let kind = s.next();
        match kind {
            Signal::Closed => return 1,
            Signal::Quiet => {}
            Signal::Fired | Signal::Folding | Signal::Ask | Signal::Act | Signal::Did | Signal::Circle | Signal::Finish => {
                if !s.reply(kind) { return 1; }
            }
            _ => {
                if matches!(kind, Signal::Hire | Signal::Call | Signal::Guard | Signal::Result) && !s.reply(kind) { return 1; }
                let code = s.publish(kind);
                if code >= 0 { return code.into(); }
            }
        }
        while s.note() {}
    }
}
