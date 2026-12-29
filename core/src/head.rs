//! Zarya without a screen: one task, for scripts, the benchmarks and other agents.
use crate::agent::{How, Agent, Order, Setup, Step};
use crate::ext::Ext;
use crate::hooks;
use serde_json::{Value, json};
use std::cell::Cell;
use std::io::Write;
use std::path::PathBuf;
use std::sync::mpsc::channel;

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
    let inner = Cell::new(false);
    let say = |mut event: Value| {
        if events {
            if inner.get() {
                event["inner"] = true.into();
            }
            let _ = writeln!(std::io::stdout().lock(), "{event}");
        }
    };
    let (mut last, mut loads) = (String::new(), false);
    let mut requests = 0_u64;
    for step in receive {
        let step = match step {
            Step::Inner(step) => {
                inner.set(true);
                *step
            }
            step => {
                inner.set(false);
                step
            }
        };
        match step {
            Step::Hire { role, system, tools, answer } => {
                let _ = answer.send(ext.hire(&role, &system, tools));
                say(json!({ "type": "hire", "role": role }));
            }
            Step::Fired => ext.fired(),
            Step::Inference(mut event) => {
                requests += 1;
                event["request"] = requests.into();
                say(event);
            }
            Step::Reply { text, finish, context, written } => {
                say(json!({ "type": "answer", "text": text, "finish": finish, "context": context, "written": written }));
                if !text.trim().is_empty() && !inner.get() {
                    last = text;
                }
            }
            Step::Call { call, mut args, answer } => {
                let _ = answer.send(hooks::call(&ext, &call, &args));
                // The readable card label isn't part of the replayable call.
                if call.name == "bash" && args.get("argv").is_some() {
                    args = serde_json::from_str(&call.args).unwrap_or(args);
                }
                say(json!({ "type": "call", "id": call.id, "name": call.name, "args": args }));
            }
            Step::Folding { asked, changed, notes, answer } => drop(answer.send(ext.folded(&asked, &changed, &notes))),
            Step::Folded { before, after, notes } => say(json!({ "type": "fold", "before": before, "after": after, "fallback": notes.is_empty(), "notes": notes })),
            Step::Loading(load) if !std::mem::replace(&mut loads, true) => say(json!({ "type": "loading", "model": load.name, "usual": load.usual })),
            Step::Loaded(Ok(seconds)) => say(json!({ "type": "loaded", "seconds": seconds })),
            Step::Notice(text, _) => say(json!({ "type": "note", "text": text })),
            // Nobody is here to answer.
            Step::Ask { answer, .. } => drop(answer.send(None)),
            Step::Guard(trouble) => {
                ext.tell("walled", trouble.is_none() && cfg!(windows));
                say(json!({ "type": "guard", "trouble": trouble }));
            }
            Step::Act { name, args, answer } => drop(answer.send(ext.act(&name, &args))),
            Step::Did { done, answer } => drop(answer.send(ext.did(done))),
            Step::Result { done, seconds, answer } => {
                let _ = answer.send(hooks::result(&ext, &done, seconds));
                say(json!({ "type": "result", "bad": done.bad, "seconds": seconds, "text": done.text, "running": done.running, "exit": done.exit }));
            }
            Step::Circle { steps, times, again, same, answer } => drop(answer.send(hooks::circle(&ext, &steps, times, again, same))),
            Step::Restored { context, .. } => say(json!({ "type": "restored", "context": context })),
            Step::Finish { reply, running, answer } => {
                let _ = answer.send(hooks::finish(&ext, &reply, &running));
            }
            Step::End(end) => {
                say(json!({ "type": "end", "trouble": end.as_ref().err() }));
                return match end {
                    Ok(_) => {
                        if !events {
                            println!("{}", last.trim());
                        }
                        0
                    }
                    Err(why) => {
                        eprintln!("{why}");
                        1
                    }
                };
            }
            _ => {}
        }
        while let Some(text) = ext.said().or_else(|| ext.report()) {
            say(json!({ "type": "note", "text": text }));
        }
    }
    1
}
