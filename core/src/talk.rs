//! The conversation as the model sees it: what goes to the server, what is left of it when it is folded, and its copy on the disk.
use serde_json::{Value, json};
use std::collections::BTreeSet;
use std::fs::{File, OpenOptions};
use std::io::{BufRead, BufReader, Write};
use std::path::{Path, PathBuf};

#[cfg(feature = "blood")]
#[path = "blood_talk.rs"]
mod blood;

#[cfg(feature = "blood")]
#[path = "blood_request.rs"]
mod request;
#[cfg(feature = "blood")]
pub(crate) use request::{Messages, body};
#[cfg(not(feature = "blood"))]
pub(crate) type Messages<'a> = String;
#[cfg(not(feature = "blood"))]
pub(crate) use rust_body as body;

// The wire order is significant. The server's defaults and the quick
// request's extra fields are preformatted JSON, each with a leading comma.
#[cfg(any(not(feature = "blood"), test))]
pub(crate) fn rust_body(
    messages: String, model: &str, most: u64, defaults: &str, extra: &str, effort: &str, tools: &str,
) -> String {
    let tools = if tools == "[]" { String::new() } else { format!("\"tools\":{tools},") };
    format!(
        "{{\"model\":{},\"messages\":[{messages}],\"stream\":true,\"stream_options\":{{\"include_usage\":true}},\"max_tokens\":{most},{tools}\"reasoning_effort\":{}{defaults}{extra}}}",
        json!(model), json!(effort)
    )
}

/// Bytes in a token, rather too few than too many.
const DENSITY: u64 = 3;
const PICTURE: u64 = 1500;

struct Entry {
    /// As it goes to the server.
    wire: String,
    /// The result of a call, which must not stand without its call.
    result: bool,
    /// What the user has said, word for word. Nothing if the harness has said it.
    asked: Option<String>,
    tokens: u64,
}

/// A call as the user saw it.
pub struct Seen {
    pub name: String,
    pub args: Value,
    /// Nothing if it was the same text that the model got.
    pub view: Option<String>,
    pub bad: bool,
    pub seconds: f64,
}

/// A piece of a conversation that is opened again.
pub enum Old {
    User(String),
    Think(String),
    Answer(String),
    Call(Seen),
    Notes(String),
}

#[derive(Default)]
pub struct Talk {
    system: String,
    entries: Vec<Entry>,
    /// What the user has said in the part that is folded, and all the files the agent has changed.
    asked: Vec<String>,
    changed: BTreeSet<String>,
    /// How long it was when the server counted last, and how many entries it had.
    known: (u64, usize),
    /// Where its copy goes. The file is made with the first message.
    path: Option<PathBuf>,
    file: Option<File>,
    folder: PathBuf,
}

// Reuse the serialized message when pricing it, especially for large results.
fn serialize(message: &Value) -> (String, u64) {
    let wire = message.to_string();
    let tokens = match &message["content"] {
        Value::Array(parts) => parts.iter().map(|part| part["text"].as_str().map_or(PICTURE, |text| text.len() as u64 / DENSITY)).sum(),
        _ => wire.len() as u64 / DENSITY,
    };
    (wire, tokens)
}

#[cfg(any(not(feature = "blood"), test))]
fn weight(message: &Value) -> u64 {
    serialize(message).1
}

// Compile the original calculations on Talk in standard builds, and on a
// borrowed transcript for side-by-side checks in Blood builds.
#[cfg(not(feature = "blood"))]
type Reference<'a> = Talk;
#[cfg(all(feature = "blood", test))]
struct Reference<'a>(&'a Talk);
#[cfg(all(feature = "blood", test))]
impl std::ops::Deref for Reference<'_> {
    type Target = Talk;
    fn deref(&self) -> &Talk { self.0 }
}

impl Talk {
    /// `folder` is the one it is about.
    pub fn new(path: Option<PathBuf>, folder: &Path) -> Talk {
        Talk { path, folder: folder.into(), ..Talk::default() }
    }

    pub fn system(&mut self, text: &str) {
        self.system = json!({ "role": "system", "content": text }).to_string();
    }

    pub fn len(&self) -> usize {
        self.entries.len()
    }

    pub(crate) fn messages<'a>(&'a self, ask: Option<&'a str>) -> Messages<'a> {
        #[cfg(feature = "blood")]
        { Messages::new(self, self.len(), ask) }
        #[cfg(not(feature = "blood"))]
        { self.wire(self.len(), ask) }
    }

    /// The messages as JSON, without the ones from `end` on and with one more from the harness.
    #[cfg(any(not(feature = "blood"), test))]
    pub fn wire(&self, end: usize, more: Option<&str>) -> String {
        let more = more.map(|text| json!({ "role": "user", "content": text }).to_string());
        let all = [&self.system].into_iter().chain(self.entries[..end].iter().map(|entry| &entry.wire)).chain(more.as_ref());
        all.map(String::as_str).collect::<Vec<_>>().join(",")
    }

    /// The server has counted everything up to now.
    pub fn counted(&mut self, tokens: u64) {
        if tokens > 0 {
            self.known = (tokens, self.entries.len());
        }
    }
}

#[cfg(any(not(feature = "blood"), test))]
impl Reference<'_> {
    pub fn tokens(&self) -> u64 {
        let system = if self.known.1 == 0 { self.system.len() as u64 / DENSITY } else { 0 };
        self.known.0 + system + self.entries[self.known.1..].iter().map(|entry| entry.tokens).sum::<u64>()
    }

    /// Before the first usage report (and after a fold), include the tool
    /// definitions. The server's subsequent prompt count already includes them.
    pub fn prompt_tokens(&self, tools: &str) -> u64 {
        let extra = if self.known.1 == 0 { (tools.len() as u64).div_ceil(DENSITY) } else { 0 };
        self.tokens().saturating_add(extra)
    }

    /// The fixed template can take most of a 4K window. Reserving a quarter
    /// of the *entire* context there would request a fold on every turn.
    pub fn reserve(&self, tools: &str, limit: u64, requested: u64) -> u64 {
        let fixed = ((self.system.len() + tools.len()) as u64).div_ceil(DENSITY);
        requested.min(limit / 4).min(limit.saturating_sub(fixed) / 2)
    }

    /// Split room for new output between every call, including its envelope.
    /// Near the fold threshold still allow a small result and a useful reply.
    pub fn result_budget<'a>(&self, tools: &str, limit: u64, reserve: u64, ids: impl Iterator<Item = &'a str>) -> usize {
        let free = limit.saturating_sub(self.prompt_tokens(tools));
        let room = free.saturating_sub((limit / 16).min(1024));
        // At the very edge, give a short result to the summarizer rather
        // than an empty string. The following request still has to fit.
        let total = (room.saturating_mul(2) / 3).min(free.saturating_sub(reserve + 128))
            .max(room / 3).max(free.min(96));
        let (mut bytes, mut count) = (total.saturating_mul(DENSITY) as usize, 0);
        for id in ids {
            let overhead = json!({"role":"tool","content":"","tool_call_id":id}).to_string().len() + 1;
            bytes = bytes.saturating_sub(overhead);
            count += 1;
        }
        bytes.checked_div(count).unwrap_or(0)
    }

    /// Commit only if the replacement, the untouched tail and the tool
    /// schemas will fit with room for another turn. An overlong summary is
    /// no reason to discard the original conversation.
    pub fn fits_fold(&self, text: &str, cut: usize, tools: &str, ceiling: u64) -> bool {
        let fixed = ((self.system.len() + tools.len()) as u64).div_ceil(DENSITY);
        let notes = weight(&json!({"role":"user","content":text}));
        let tail = self.entries[cut..].iter().map(|entry| entry.tokens).sum::<u64>();
        !text.trim().is_empty() && fixed + notes + tail < ceiling.min(self.prompt_tokens(tools))
    }
}

#[cfg(any(not(feature = "blood"), test))]
fn rust_shorter(wire: &str, room: u64) -> Option<String> {
    let mut row: Value = serde_json::from_str(wire).ok()?;
    let text = row["content"].as_str()?;
    let shorter = crate::compact::bounded(text, (room as usize * DENSITY as usize).saturating_sub(80), None)?;
    row["content"] = json!(shorter);
    Some(row.to_string())
}

impl Talk {
    /// Last resort after a failed summary. Only the model's working view
    /// of large tool results changes. Leave the journal, user messages,
    /// assistant turns, call IDs and arguments intact. Work on a copy first.
    pub fn shorten_results(&mut self, tools: &str, target: u64) {
        let fixed = ((self.system.len() + tools.len()) as u64).div_ceil(DENSITY);
        let mut total = fixed + self.entries.iter().map(|entry| entry.tokens).sum::<u64>();
        let mut replacements = Vec::new();
        for (i, entry) in self.entries.iter().enumerate() {
            if total <= target { break; }
            if !entry.result || entry.tokens < 128 { continue; }
            let room = entry.tokens.saturating_sub(total - target).max(96);
            #[cfg(not(feature = "blood"))]
            let Some(wire) = rust_shorter(&entry.wire, room) else { continue };
            #[cfg(feature = "blood")]
            let Some(wire) = blood::excerpt(&entry.wire, room, true) else { continue };
            let cost = wire.len() as u64 / DENSITY;
            if cost >= entry.tokens { continue; }
            total -= entry.tokens - cost;
            replacements.push((i, wire, cost));
        }
        if total < self.prompt_tokens(tools) && !replacements.is_empty() {
            for (i, wire, tokens) in replacements {
                self.entries[i].wire = wire;
                self.entries[i].tokens = tokens;
            }
            self.known = (0, 0);
        }
    }
}

#[cfg(any(not(feature = "blood"), test))]
impl Reference<'_> {
    /// Make a bounded copy for the summarizer, leaving the transcript intact.
    /// A single large tool result can otherwise displace the summary itself.
    pub fn summary_wire(&self, end: usize, ask: &str, tools: Option<&str>, limit: u64, notes: u64) -> Option<(String, u64)> {
        // None means a fresh request without tool schemas. The previous
        // server count includes them and cannot be used for that request.
        let (known, start) = if tools.is_some() && self.known.1 > 0 && self.known.1 <= end {
            self.known
        } else {
            (((self.system.len() + tools.unwrap_or_default().len()) as u64).div_ceil(DENSITY), 0)
        };
        let question = json!({"role":"user","content":ask}).to_string();
        let room = limit.checked_sub(known)?.checked_sub((limit / 16).min(512))?
            .checked_sub((question.len() as u64).div_ceil(DENSITY))?;
        let tail = &self.entries[start..end];
        let size = tail.iter().map(|e| e.tokens).sum::<u64>();
        if size < room && room - size >= notes.min(256) {
            return Some((self.wire(end, Some(ask)), notes.min(room - size)));
        }
        let count = tail.iter().filter(|e| e.result).count() as u64;
        let fixed = tail.iter().filter(|e| !e.result).map(|e| e.tokens).sum::<u64>();
        let available = room.checked_sub(fixed)?;
        let output = notes.min(available / 3);
        let per_result = (available - output).checked_div(count)?;
        if per_result < 80 || output == 0 {
            return None;
        }
        let mut messages = self.wire(start, None);
        for entry in tail {
            messages.push(',');
            if !entry.result || entry.tokens <= per_result {
                messages.push_str(&entry.wire);
                continue;
            }
            let row: Value = serde_json::from_str(&entry.wire).ok()?;
            let text = row["content"].as_str()?;
            let mut n = (per_result as usize).min(text.len() / 2);
            loop {
                let mut head = n;
                let mut last = text.len() - n;
                while !text.is_char_boundary(head) { head -= 1; }
                while !text.is_char_boundary(last) { last += 1; }
                let mut shortened = row.clone();
                shortened["content"] = json!(format!("{}\n[Output shortened for summary. Read the source again if needed.]\n{}", &text[..head], &text[last..]));
                let wire = shortened.to_string();
                if wire.len() as u64 <= per_result * DENSITY {
                    messages.push_str(&wire);
                    break;
                }
                if n == 0 { return None; }
                n /= 2;
            }
        }
        messages.push(',');
        messages.push_str(&question);
        Some((messages, output))
    }
}

impl Talk {
    fn take(&mut self, message: &Value, asked: Option<String>, seen: Option<&Seen>) {
        if let Some(seen) = seen.filter(|seen| !seen.bad && matches!(&seen.name[..], "write" | "edit" | "fetch")) {
            self.changed.extend(seen.args["path"].as_str().map(String::from));
        }
        // Those of a subagent.
        if let Some(files) = seen.and_then(|seen| seen.args["changed"].as_array()) {
            self.changed.extend(files.iter().filter_map(|path| path.as_str()).map(String::from));
        }
        let (wire, tokens) = serialize(message);
        self.entries.push(Entry { wire, result: message["role"] == "tool", asked, tokens });
    }

    pub fn push(&mut self, message: Value, asked: Option<String>, seen: Option<Seen>) {
        let mut line = json!({ "m": message });
        if asked.is_some() {
            line["asked"] = json!(asked);
        }
        if let Some(seen) = &seen {
            line["seen"] = json!({ "name": seen.name, "args": seen.args, "view": seen.view, "bad": seen.bad, "seconds": seen.seconds });
        }
        self.write(&line);
        self.take(&message, asked, seen.as_ref());
    }

    fn write(&mut self, line: &Value) {
        let Some(path) = &self.path else { return };
        if self.file.is_none() {
            let _ = std::fs::create_dir_all(path.parent().unwrap_or(path));
            if !path.exists() {
                let _ = std::fs::write(path, format!("{}\n", json!({ "folder": self.folder.to_string_lossy() })));
            }
            self.file = OpenOptions::new().create(true).append(true).open(path).ok();
        }
        if let Some(file) = &mut self.file {
            // In one piece, so that a crash costs one line at most.
            let _ = file.write_all(format!("{line}\n").as_bytes());
        }
    }
}

#[cfg(any(not(feature = "blood"), test))]
impl Reference<'_> {
    /// Where the last part begins that stays word for word and is not longer than so many tokens.
    pub fn cut(&self, keep: u64) -> usize {
        let (mut start, mut sum) = (self.entries.len(), 0);
        for (i, entry) in self.entries.iter().enumerate().rev() {
            sum += entry.tokens;
            if sum > keep {
                break;
            }
            if !entry.result {
                start = i;
            }
        }
        start
    }
}

impl Talk {
    /// What the user has said before that place, and the files that were changed.
    pub fn facts(&self, cut: usize) -> (Vec<String>, Vec<String>) {
        let asked = self.asked.iter().chain(self.entries[..cut].iter().filter_map(|entry| entry.asked.as_ref()));
        (asked.cloned().collect(), self.changed.iter().cloned().collect())
    }

    /// Puts one text in the place of everything before `cut`.
    pub fn fold(&mut self, text: &str, cut: usize) {
        self.asked = self.facts(cut).0;
        self.write(&json!({ "fold": text, "keep": self.entries.len() - cut }));
        self.folded(text, cut);
    }
    fn folded(&mut self, text: &str, cut: usize) {
        self.entries.drain(..cut);
        let message = json!({ "role": "user", "content": text });
        let (wire, tokens) = serialize(&message);
        self.entries.insert(0, Entry { tokens, wire, result: false, asked: None });
        self.known = (0, 0);
    }

    /// From `from` on only those entries stay, and what the user has said. Returns the old places of all that have stayed there.
    pub fn thin(&mut self, from: usize, stay: &[usize]) -> Vec<usize> {
        self.write(&json!({ "from": from, "stay": stay }));
        let left = (from..self.entries.len()).filter(|at| stay.contains(at) || self.entries[*at].asked.is_some()).collect();
        self.thinned(from, stay);
        left
    }
    fn thinned(&mut self, from: usize, stay: &[usize]) {
        let (mut at, mut known) = (0, self.known);
        self.entries.retain(|entry| {
            let stays = at < from || stay.contains(&at) || entry.asked.is_some();
            if !stays && at < self.known.1 {
                known = (known.0.saturating_sub(entry.tokens), known.1 - 1);
            }
            at += 1;
            stays
        });
        // A short server count can be smaller than the estimates of the
        // removed turns. In that case the prefix must be counted again.
        self.known = if known.0 == 0 || known.1 == 0 { (0, 0) } else { known };
    }

    /// Opens a copy and goes on writing there.
    pub fn open(path: &Path) -> Result<(Talk, Vec<Old>), String> {
        let file = File::open(path).map_err(|why| format!("{}: {why}", path.display()))?;
        let (mut talk, mut old) = (Talk::default(), Vec::new());
        // Calls that have no result yet.
        let mut open: Vec<String> = Vec::new();
        for line in BufReader::new(file).lines().map_while(Result::ok) {
            let Ok(mut line) = serde_json::from_str::<Value>(&line) else { continue };
            if let Some(text) = line["fold"].as_str() {
                let cut = talk.entries.len().saturating_sub(line["keep"].as_u64().unwrap_or(0) as usize);
                talk.asked = talk.facts(cut).0;
                talk.folded(text, cut);
                old.push(Old::Notes(text.into()));
                continue;
            }
            if let Some(from) = line["from"].as_u64() {
                let stay: Vec<usize> = line["stay"].as_array().into_iter().flatten().filter_map(|at| Some(at.as_u64()? as usize)).collect();
                talk.thinned(from as usize, &stay);
                continue;
            }
            if !line["m"].is_object() {
                continue;
            }
            let (message, seen) = (line["m"].take(), line["seen"].take());
            let asked = line["asked"].as_str().map(String::from);
            old.extend(asked.clone().map(Old::User));
            for (field, piece) in [("reasoning_content", Old::Think as fn(String) -> Old), ("content", Old::Answer)] {
                if message["role"] == "assistant" && let Some(text) = message[field].as_str().filter(|text| !text.trim().is_empty()) {
                    old.push(piece(text.into()));
                }
            }
            open.extend(message["tool_calls"].as_array().into_iter().flatten().filter_map(|call| call["id"].as_str()).map(String::from));
            open.retain(|id| message["tool_call_id"] != **id);
            let seen = seen.is_object().then(|| Seen {
                name: seen["name"].as_str().unwrap_or("").into(),
                args: seen["args"].clone(),
                view: seen["view"].as_str().map(String::from),
                bad: seen["bad"] == true,
                seconds: seen["seconds"].as_f64().unwrap_or(0.0),
            });
            talk.take(&message, asked, seen.as_ref());
            old.extend(seen.map(|seen| Old::Call(Seen { view: seen.view.or(message["content"].as_str().map(String::from)), ..seen })));
        }
        if talk.entries.is_empty() {
            return Err(tr!("This conversation is empty"));
        }
        talk.path = Some(path.into());
        // The program ended in the middle of a call. The server refuses calls without results.
        for id in open {
            talk.push(json!({ "role": "tool", "content": "Operation aborted", "tool_call_id": id }), None, None);
        }
        Ok((talk, old))
    }
}

/// The folder a conversation is about.
pub fn folder(path: &Path) -> Option<PathBuf> {
    let first = BufReader::new(File::open(path).ok()?).lines().next()?.ok()?;
    serde_json::from_str::<Value>(&first).ok()?["folder"].as_str().map(PathBuf::from)
}

/// The conversations of a project, the latest first, each with its first words.
pub fn list(dir: &Path) -> Vec<(PathBuf, String)> {
    let mut all: Vec<_> = std::fs::read_dir(dir).into_iter().flatten().flatten().filter_map(|entry| Some((entry.metadata().ok()?.modified().ok()?, entry.path()))).collect();
    all.sort();
    let first = |path: &Path| {
        let lines = BufReader::new(File::open(path).ok()?).lines().map_while(Result::ok).take(20);
        lines.filter_map(|line| serde_json::from_str::<Value>(&line).ok()?["asked"].as_str().map(String::from)).next()
    };
    all.into_iter().rev().filter_map(|(_, path)| first(&path).map(|text| (path, text))).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn large_result_is_shortened_only_for_the_summary() {
        let mut talk = Talk::default();
        talk.system("system");
        talk.push(json!({"role":"assistant","tool_calls":[{"id":"a"}]}),None,None);
        talk.counted(6200);
        let original = format!("first{}last", "мир 🎄\n".repeat(1200));
        talk.push(json!({"role":"tool","tool_call_id":"a","content":original}),None,None);
        let (wire, budget) = talk.summary_wire(2,"summarize",Some("[]"),8192,1024).unwrap();
        let sent = body(wire, "model", budget, "", "", "low", "[]");
        let payload: Value = serde_json::from_str(&sent).unwrap();
        let rows = payload["messages"].as_array().unwrap();
        assert_eq!(rows[2]["tool_call_id"],"a");
        let short = rows[2]["content"].as_str().unwrap();
        assert!(short.starts_with("first") && short.ends_with("last") && short.len() < original.len());
        assert!(budget > 0 && budget + 6200 + weight(&rows[2]) + weight(&rows[3]) <= 8192);
        assert!(talk.wire(2, None).contains(&json!(original).to_string()));
        assert!(talk.summary_wire(2,"summarize",Some("[]"),4096,512).is_none());
        assert!(talk.summary_wire(2,"summarize",None,4096,512).is_some());
    }

    #[test]
    fn emergency_shortening_keeps_every_turn_and_the_original_journal() {
        let dir = std::env::temp_dir().join(format!("zarya-trim-{}", std::process::id()));
        let path = dir.join("session.jsonl");
        let mut talk = Talk::new(Some(path.clone()), &dir);
        talk.system("sys");
        talk.push(json!({"role":"user","content":"important"}), Some("important".into()), None);
        talk.push(json!({"role":"assistant","tool_calls":[{"id":"call1","function":{"name":"read","arguments":"{}"}}]}), None, None);
        let original = format!("BEGIN{}END", "中文\n".repeat(4000));
        talk.push(json!({"role":"tool","tool_call_id":"call1","content":original}), None, None);
        talk.push(json!({"role":"user","content":"more"}), Some("more".into()), None);
        let untouched = talk.wire(talk.len(), None);
        assert!(talk.summary_wire(talk.len(), "summarize", None, 8, 8).is_none());
        assert!(!talk.fits_fold(&"bad".repeat(4100), talk.len(), "[]", 4096));
        talk.shorten_results("[]", 1200);
        assert!(talk.prompt_tokens("[]") <= 1200);
        assert_eq!(talk.facts(talk.len()).0, ["important", "more"]);
        let view = talk.wire(talk.len(), None);
        assert!(view.contains("BEGIN") && view.contains("END") && view.contains("Output shortened"));
        assert_eq!(view.matches("call1").count(), 2);
        drop(talk);
        let (mut reopened, _) = Talk::open(&path).unwrap();
        reopened.system("sys");
        assert_eq!(reopened.wire(reopened.len(), None), untouched);
        drop(reopened);
        std::fs::remove_dir_all(&dir).unwrap();
    }

    #[test]
    fn folds_and_comes_back() {
        let dir = std::env::temp_dir().join(format!("zarya-talk-{}", std::process::id()));
        let path = dir.join("one.jsonl");
        let mut talk = Talk::new(Some(path.clone()), &dir);
        talk.system("sys");
        let user = |text: &str| json!({ "role": "user", "content": text });
        let call = |id: &str| json!({ "role": "assistant", "content": null, "tool_calls": [{ "id": id, "type": "function", "function": { "name": "write", "arguments": "{}" } }] });
        let result = |id: &str, text: &str| json!({ "role": "tool", "content": text, "tool_call_id": id });
        let seen = |bad| Some(Seen { name: "write".into(), args: json!({ "path": "a.txt" }), view: None, bad, seconds: 0.5 });
        talk.push(user("[note]\n\nfirst"), Some("first".into()), None);
        talk.push(call("1"), None, None);
        talk.push(result("1", &"x".repeat(3000)), None, seen(false));
        talk.push(user("second"), Some("second".into()), None);
        talk.push(call("2"), None, None);
        talk.push(result("2", "ok"), None, seen(true));
        assert!(talk.tokens() > 1000 && talk.tokens() < 1300);
        // Never between a call and its result.
        assert_eq!([talk.cut(5), talk.cut(200), talk.cut(100_000)], [6, 3, 0]);
        let (asked, changed) = talk.facts(3);
        assert!(asked == ["first"] && changed == ["a.txt"]);
        talk.fold("NOTES", 3);
        assert!(talk.wire(talk.len(), Some("more")).starts_with(r#"{"content":"sys","role":"system"},{"content":"NOTES","role":"user"},{"content":"second","role":"user"},"#));
        talk.counted(500);
        talk.push(call("3"), None, None);
        assert!(talk.tokens() > 500 && talk.tokens() < 600);
        drop(talk);

        let (mut again, old) = Talk::open(&path).unwrap();
        again.system("sys");
        let wire = again.wire(again.len(), None);
        // The call that was cut off has got a result.
        assert!(again.len() == 6 && wire.contains("NOTES") && !wire.contains("first") && wire.ends_with(r#"{"content":"Operation aborted","role":"tool","tool_call_id":"3"}"#));
        assert_eq!(again.facts(again.len()).0, ["first", "second"]);
        let kinds: String = old.iter().map(|old| match old { Old::User(_) => 'u', Old::Think(_) => 't', Old::Answer(_) => 'a', Old::Call(_) => 'c', Old::Notes(_) => 'n' }).collect();
        assert_eq!(kinds, "ucucn");
        // Only the call in the middle goes, with its result.
        let before = again.len();
        for id in ["4", "5", "6"] {
            again.push(call(id), None, None);
            again.push(result(id, "same"), None, None);
        }
        again.push(user("third"), Some("third".into()), None);
        again.counted(900);
        again.thin(before, &[before, before + 1]);
        let wire = again.wire(again.len(), None);
        assert!(again.len() == before + 3 && wire.contains(r#""id":"4""#) && !wire.contains(r#""id":"5""#) && wire.ends_with(r#"{"content":"third","role":"user"}"#));
        assert!(again.tokens() < 900 && again.tokens() > 600);
        drop(again);
        let (mut again, _) = Talk::open(&path).unwrap();
        again.system("sys");
        assert_eq!(again.wire(again.len(), None), wire);
        assert!(list(&dir).len() == 1 && list(&dir)[0].1 == "first" && folder(&path).as_ref() == Some(&dir));
        drop(again);
        std::fs::remove_dir_all(&dir).unwrap();
    }
}
