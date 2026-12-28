//! What the extensions get to know, and what they may decide.
use crate::ext::Ext;
use crate::model::{Call, Reply};
use crate::tools::Done;
use serde_json::{Value, json};
use std::cell::RefCell;

thread_local! {
    /// The calls that are being done, for the event after each. The ones of a subagent come on top of the one that has started it.
    static CALLS: RefCell<Vec<(String, Value)>> = const { RefCell::new(Vec::new()) };
}

pub fn call(ext: &Ext, call: &Call, args: &Value) -> Option<String> {
    CALLS.with_borrow_mut(|calls| calls.push((call.name.clone(), args.clone())));
    ext.emit("call", json!({ "name": call.name, "args": args }))
}

pub fn result(ext: &Ext, done: &Done, seconds: f64) -> Option<String> {
    let (name, args) = CALLS.with_borrow_mut(Vec::pop).unwrap_or_default();
    ext.emit("result", json!({ "name": name, "args": args, "text": done.text, "bad": done.bad, "seconds": seconds, "running": done.running, "exit": done.exit }))
}

pub fn circle(ext: &Ext, steps: &[String], times: usize, again: usize, same: bool) -> Option<String> {
    ext.emit("circle", json!({ "steps": steps, "times": times, "again": again, "same": same }))
}

pub fn finish(ext: &Ext, reply: &Reply, running: &[(u32, String)]) -> Option<String> {
    let running: Value = running.iter().map(|(id, command)| json!({ "id": id, "command": command })).collect();
    ext.emit("finish", json!({ "finish": reply.finish, "text": reply.text.trim(), "think": reply.think, "written": reply.written, "looped": reply.looped, "running": running }))
}
