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

/// Prints the last answer, or with `events` everything that happens, one JSON object in a line. The task can go on from an earlier conversation.
pub fn run(setup: Setup, ext: Ext, task: String, events: bool, resume: Option<PathBuf>) -> i32 {
    // A prompt expansion alone cannot enforce a review. Never run this
    // command unattended, even if a local prompt has the same name.
    if task.split_whitespace().next() == Some("/intent") {
        eprintln!("{}", tr!("/intent requires an interactive terminal. Open Zarya without -p."));
        return 2;
    }
    let (send, receive) = channel();
    let agent = Agent::start(setup, move |step| {
        let _ = send.send(step);
    });
    if let Some(path) = resume {
        agent.order(Order::Open(path));
    }
    // The /name of a prompt or a skill stands for its text, like on the screen.
    let (mut text, mut asked) = (task.clone(), task);
    let command = asked.strip_prefix('/').map(|line| line.split_once(char::is_whitespace).unwrap_or((line, "")));
    if let Some((full, shown)) = command.filter(|(name, args)| ext.run(name, args.trim()).0).and_then(|_| ext.sent()) {
        (text, asked) = (full, shown);
    }
    ext.emit("task", asked.as_str().into());
    let how = How { system: ext.prompt(), tools: ext.tools(), fold: ext.fold(None), thoughts: ext.thoughts() };
    agent.order(Order::Task { asked, text, how });
    let mut output = Output { head: Head { events, ..Head::default() }, last: String::new(), line: Vec::new() };
    for step in receive {
        let (step, inner) = match step {
            Step::Inner(step) => (*step, true),
            step => (step, false),
        };
        let mut say = |event| output.say(event, inner);
        match step {
            Step::Hire { role, system, tools, answer } => {
                let _ = answer.send(ext.hire(&role, &system, tools));
                say(Event::Hire(role));
            }
            Step::Fired => ext.fired(),
            Step::Inference(event) => say(Event::Inference(event)),
            Step::Reply { text, finish, context, written } => say(Event::Answer(text, finish, context, written)),
            Step::Call { call, mut args, answer } => {
                let _ = answer.send(hooks::call(&ext, &call, &args));
                // The readable card label isn't part of the replayable call.
                if call.name == "bash" && args.get("argv").is_some() {
                    args = serde_json::from_str(&call.args).unwrap_or(args);
                }
                say(Event::Call(call.id, call.name, args));
            }
            Step::Folding { asked, changed, notes, answer } => drop(answer.send(ext.folded(&asked, &changed, &notes))),
            Step::Folded { before, after, notes } => say(Event::Fold(before, after, notes)),
            Step::Loading(load) => say(Event::Loading(load.name, load.usual)),
            Step::Loaded(Ok(seconds)) => say(Event::Loaded(seconds)),
            Step::Notice(text, _) => say(Event::Note(text)),
            // Nobody is here to answer.
            Step::Ask { answer, .. } => drop(answer.send(None)),
            Step::Guard(trouble) => {
                ext.tell("walled", trouble.is_none() && cfg!(windows));
                say(Event::Guard(trouble));
            }
            Step::Act { name, args, answer } => drop(answer.send(ext.act(&name, &args))),
            Step::Did { done, answer } => drop(answer.send(ext.did(done))),
            Step::Result { done, seconds, answer } => {
                let _ = answer.send(hooks::result(&ext, &done, seconds));
                say(Event::Result(done, seconds));
            }
            Step::Circle { steps, times, again, same, answer } => drop(answer.send(hooks::circle(&ext, &steps, times, again, same))),
            Step::Restored { context, .. } => say(Event::Restored(context)),
            Step::Finish { reply, running, answer } => {
                let _ = answer.send(hooks::finish(&ext, &reply, &running));
            }
            Step::End(end) => {
                say(Event::End(end.err()));
                return output.head.code.into();
            }
            _ => {}
        }
        while let Some(text) = ext.said().or_else(|| ext.report()) {
            say(Event::Note(text));
        }
    }
    1
}
