//! Classify intent before execution. This is not a shell sandbox or a grant
//! of access. Only the caller can compare actual files, permissions and backups.
use serde_json::{Value, json};
use std::io::{Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::path::Path;
use std::time::{Duration, Instant};

#[cfg(feature = "blood")]
#[path = "blood_risk.rs"]
mod blood_risk;
#[cfg(feature = "blood")]
use blood_risk::command_risk;
#[cfg(not(feature = "blood"))]
use reference_command_risk as command_risk;

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub enum Risk {
    Normal,
    Check,
    Ambiguous,
    External,
    Destructive,
}

pub const DISCARD: &str = "Not run: this operation can discard project work or Git state. Narrow it to explicit files and preserve the existing changes.";

/// Also used when the recovery journal is off. Keep a single shell parser
/// for the mandatory guard and the optional, more conservative journal.
pub fn destructive(command: &str, argv: Option<&[&str]>) -> bool {
    command_risk(command, argv, None) == Risk::Destructive
}

#[cfg(any(test, not(feature = "blood")))]
fn reference_command_risk(command: &str, argv: Option<&[&str]>, root: Option<&Path>) -> Risk {
    match argv {
        Some(words) if local_executable(words, root) => Risk::Ambiguous,
        Some(words) => invocation(words, 0, false),
        None => shell(command, 0, root),
    }
}

pub fn classify_at(name: &str, args: &Value, root: Option<&Path>) -> Risk {
    match name {
        "bash" => {
            let command = args["command"].as_str().unwrap_or("");
            match command_risk(command, crate::direct::words(args).as_deref(), root) {
                Risk::Normal if crate::checks::suite(command).is_some() => Risk::Check,
                risk => risk,
            }
        }
        "publish" | "upload" | "deploy" | "push" => Risk::External,
        _ => Risk::Normal, // native writes and edits are compared with their actual previous bytes
    }
}

// Keep arguments separate from command positions. In particular, quoted
// examples, comments and heredoc bodies in newly written files are data.
#[cfg(any(test, not(feature = "blood")))]
fn shell(command: &str, depth: u8, root: Option<&Path>) -> Risk {
    if depth > 3 {
        return Risk::Ambiguous;
    }
    let mut risk = Risk::Normal;
    let mut words = Vec::new();
    let mut word = String::new();
    let mut quote = None;
    let mut docs = Vec::new();
    let mut redirect = false;
    let mut in_subdir = false;
    let mut original_cwd = depth == 0;
    let mut input = command.chars().chain(['\n']).peekable();
    while let Some(ch) = input.next() {
        if ch == '\\' && quote != Some('\'') {
            if let Some(next) = input.next().filter(|c| *c != '\n') {
                // NUL cannot occur in a real argv. Preserve literal stars until
                // we know whether the utility itself interprets wildcards.
                word.push(if next == '*' { '\0' } else { next });
            }
        } else if let Some(q) = quote {
            if q == '"' && (ch == '`' || (ch == '$' && input.peek() == Some(&'('))) {
                risk = risk.max(Risk::Ambiguous);
            }
            if ch == q {
                quote = None;
            } else {
                word.push(if ch == '*' { '\0' } else { ch });
            }
        } else if matches!(ch, '\'' | '"') {
            quote = Some(ch);
        } else if ch == '#' && word.is_empty() {
            while input.next_if(|c| *c != '\n').is_some() {}
        } else if ch == '<' && input.next_if_eq(&'<').is_some() {
            if input.next_if_eq(&'<').is_some() {
                continue;
            }
            input.next_if_eq(&'-');
            while input.next_if(|c| matches!(c, ' ' | '\t')).is_some() {}
            let mut tag = String::new();
            while let Some(c) = input.next_if(|c| !c.is_whitespace() && !";|&<>".contains(*c)) {
                if !"'\"\\".contains(c) {
                    tag.push(c);
                }
            }
            if !tag.is_empty() {
                docs.push(tag);
            }
        } else if ch.is_whitespace() || ";|&()<>`".contains(ch) {
            if !word.is_empty() {
                if redirect {
                    if !matches!(word.as_str(), "/dev/null" | "NUL") && !word.starts_with("/tmp/") {
                        risk = risk.max(Risk::Ambiguous);
                    }
                    redirect = false;
                    word.clear();
                } else {
                    words.push(std::mem::take(&mut word));
                }
            }
            if ch == '>' {
                // Append and file descriptor duplication do not truncate a target.
                redirect = input.next_if_eq(&'>').is_none() && input.next_if_eq(&'&').is_none();
            } else if ";|&()\n`".contains(ch) {
                let args: Vec<_> = words.iter().map(String::as_str).collect();
                if !args.is_empty() {
                    let operation =
                        if original_cwd && local_executable(&args, root) { Risk::Ambiguous } else { invocation(&args, depth, in_subdir) };
                    risk = risk.max(operation);
                    original_cwd &= !args.iter().any(|word| matches!(*word, "cd" | "pushd" | "popd"));
                    // Only a direct successful cd to a child proves that the
                    // next relative mask need not match at the project root.
                    in_subdir = ch == '&'
                        && input.peek() == Some(&'&')
                        && matches!(args.as_slice(), ["cd" | "pushd", dir] if dir.trim_start_matches("./")
                            .bytes().all(|b| b.is_ascii_alphanumeric() || b"_-".contains(&b))
                            && !dir.trim_start_matches("./").is_empty());
                }
                if ch == '\n' {
                    for tag in docs.drain(..) {
                        while input.peek().is_some() {
                            let line: String = input.by_ref().take_while(|c| *c != '\n').collect();
                            if line.trim_start_matches('\t').trim_end_matches('\r') == tag {
                                break;
                            }
                        }
                    }
                }
                words.clear();
                redirect = false;
            }
        } else {
            word.push(ch);
        }
    }
    if quote.is_some() { risk.max(Risk::Ambiguous) } else { risk }
}

// The only permission change that can be reviewed as a local edit.
fn local_executable(args: &[&str], root: Option<&Path>) -> bool {
    let ["chmod", "+x" | "u+x", paths @ ..] = args else { return false };
    (1..=4).contains(&paths.len()) && paths.iter().all(|path| {
        let name = path.strip_prefix("./").unwrap_or(path);
        (paths.len() == 1 && !name.contains('/') || name.ends_with(".sh"))
            && name.split('/').all(|part| {
                part.as_bytes().first().is_some_and(|b| b.is_ascii_alphanumeric() || *b == b'_')
                    && part.bytes().all(|b| b.is_ascii_alphanumeric() || b"_-.".contains(&b))
            })
            && root.is_none_or(|root| {
                let file = root.join(name);
                file.is_file() && crate::wall::real(&file) == file
                    && file.ancestors().take_while(|p| *p != root).all(|p| !p.is_symlink())
            })
    })
}

#[cfg(any(test, not(feature = "blood")))]
fn flag(args: &[&str], short: char, long: &str) -> bool {
    args.iter()
        .take_while(|x| **x != "--")
        .any(|x| *x == long || x.strip_prefix('-').is_some_and(|s| !s.starts_with('-') && s.contains(short)))
}

#[cfg(any(test, not(feature = "blood")))]
fn whole(path: &str) -> bool {
    matches!(path.trim_end_matches('/'), "" | "." | ".." | "*" | "*.*" | "./*" | "./*.*" | ".git" | "./.git")
}

// Root-wide masks can match project inputs from any stack. A few ordinary
// compiler outputs are eligible for cleanup. Keep this in sync with guard.lua.
// Never make an authorization decision from the judge's guess of a file type.
#[cfg(any(test, not(feature = "blood")))]
fn project_mask(path: &str) -> bool {
    let file = path.trim_start_matches("./");
    if !file.starts_with('*') || file.contains(['/', '\\']) {
        return false;
    }
    let tail = file.trim_start_matches('*');
    let Some(ext) = tail.strip_prefix('.').or_else(|| tail.starts_with('{').then_some(tail)) else {
        return false;
    };
    let generated = |x: &str| matches!(x.to_ascii_lowercase().as_str(), "o" | "pyc" | "rlib" | "rmeta");
    if let Some(list) = ext.strip_prefix('{').and_then(|s| s.strip_suffix('}')) {
        !list.split(',').all(|x| generated(x.strip_prefix('.').unwrap_or(x)))
    } else {
        !generated(ext)
    }
}

#[cfg(any(test, not(feature = "blood")))]
fn git(mut words: &[&str]) -> Risk {
    use Risk::*;
    while let Some((&word, rest)) = words.split_first().filter(|(w, _)| w.starts_with('-')) {
        words = if matches!(word, "-C" | "-c" | "--git-dir" | "--work-tree" | "--namespace") {
            rest.get(1..).unwrap_or_default()
        } else {
            rest
        };
    }
    let Some((&sub, args)) = words.split_first() else { return Normal };
    let options = args.split(|x| *x == "--").next().unwrap_or_default();
    let force = flag(args, 'f', "--force");
    // Git interprets pathspec wildcards even when the shell did not expand them.
    let all = args.iter().any(|x| {
        let path = x.replace('\0', "*");
        whole(&path) || project_mask(&path)
    });
    match sub {
        "clean" | "push" | "rm" if flag(args, 'n', "--dry-run") => Normal,
        "push" | "send-email" => External,
        "reset" if options.contains(&"--hard") => Destructive,
        "clean" if force => {
            // -e takes a pattern, not a path limiting what can be removed.
            let mut skip = false;
            for arg in args {
                if skip {
                    skip = false;
                    continue;
                }
                skip = matches!(*arg, "-e" | "--exclude");
                if !arg.starts_with('-') && !whole(arg) && !project_mask(arg) && !all {
                    return Ambiguous;
                }
            }
            Destructive
        }
        "branch" if flag(args, 'D', "--delete-force") || (force && flag(args, 'd', "--delete")) => Destructive,
        "branch" if flag(args, 'd', "--delete") => Ambiguous,
        "stash" if matches!(args.first(), Some(&"drop" | &"clear")) => Destructive,
        "switch" | "checkout" if force || options.contains(&"--discard-changes") => Destructive,
        "restore" if flag(args, 'S', "--staged") && !flag(args, 'W', "--worktree") => Normal,
        "rm" if options.contains(&"--cached") => Ambiguous,
        "restore" | "rm" if all => Destructive,
        "restore" | "rm" => Ambiguous,
        "checkout" if all => Destructive,
        "checkout" if args.contains(&"--") || options.iter().any(|a| a.starts_with("--pathspec-from-file")) => Ambiguous,
        "worktree" | "remote" if args.first() == Some(&"remove") => Ambiguous,
        _ => Normal,
    }
}

#[cfg(any(test, not(feature = "blood")))]
fn invocation(mut words: &[&str], depth: u8, in_subdir: bool) -> Risk {
    use Risk::*;
    while let Some((&head, rest)) = words.split_first() {
        if matches!(
            head,
            "then"
                | "if"
                | "do"
                | "else"
                | "while"
                | "!"
                | "env"
                | "command"
                | "time"
                | "exec"
                | "nohup"
                | "sudo"
                | "xargs"
                | "{"
                | "builtin"
        ) || head.split_once('=').is_some_and(|(k, _)| k.chars().all(|c| c.is_ascii_alphanumeric() || c == '_'))
        {
            words = rest;
        } else if head == "timeout" {
            words = rest.get(1..).unwrap_or_default();
        } else {
            break;
        }
    }
    let Some((&exe, args)) = words.split_first() else { return Normal };
    let exe = exe.rsplit(['/', '\\']).next().unwrap_or(exe).to_ascii_lowercase();
    let exe = exe.strip_suffix(".exe").unwrap_or(&exe);
    let first = args.first().copied().unwrap_or("");
    if matches!(first, "-h" | "--help" | "-V" | "--version") {
        return Normal;
    }
    match exe {
        "git" => git(args),
        "sh" | "bash" | "zsh" if matches!(first, "-c" | "-lc") => {
            args.get(1).map_or(Ambiguous, |s| shell(&s.replace('\0', "*"), depth + 1, None))
        }
        "pwsh" | "powershell" | "cmd" => args
            .iter()
            .position(|s| matches!(s.to_ascii_lowercase().as_str(), "-c" | "-command" | "/c"))
            .map_or(Ambiguous, |i| shell(&args[i + 1..].join(" ").replace('\0', "*"), depth + 1, None)),
        "rm" | "del" | "unlink" | "shred" | "rmdir" | "remove-item" | "erase" => {
            let broad = args.iter().any(|a| if in_subdir { whole(a) && !a.contains('*') } else { whole(a) || project_mask(a) });
            if broad { Destructive } else { Ambiguous }
        }
        "find"
            if args.contains(&"-delete")
                || args.windows(2).any(|s| matches!(s, ["-exec" | "-execdir", "rm" | "unlink" | "shred"])) =>
        {
            let broad = args.windows(2).any(|pair| {
                let mask = pair[1].replace('\0', "*");
                matches!(pair[0], "-name" | "-iname" | "-path") && (whole(&mask) || project_mask(&mask))
            });
            if (first == "/" || !in_subdir && (first.starts_with('-') || matches!(first, "." | "./")))
                && (broad
                    || !args.iter().any(|s| matches!(*s, "-name" | "-iname" | "-path" | "-empty" | "-mtime" | "-regex" | "-size")))
            {
                Destructive
            } else {
                Ambiguous
            }
        }
        "truncate" | "clear-content" if !in_subdir && args.iter().any(|a| project_mask(a) || whole(a)) => Destructive,
        "mv" | "cp" | "move-item" | "copy-item" | "clear-content" | "truncate" | "tee" => Ambiguous,
        "bfd" if args.iter().any(|s| s.starts_with("--exec") || s.strip_prefix('-').is_some_and(|f| !f.starts_with('-') && f.contains(['x', 'X']))) => Destructive,
        "bdiff" | "bsort" if args.iter().any(|s| s.starts_with("--apply") || s.starts_with("--output") || s.starts_with("-o")) => Ambiguous,
        "bsed" | "sed" | "perl"
            if args.iter().any(|s| {
                s.starts_with("--in-place")
                    || s.strip_prefix('-').is_some_and(|s| s.trim_start_matches(['p', 'n', 'E', 'r']).starts_with('i'))
            }) =>
        {
            if !in_subdir && args.last().is_some_and(|a| project_mask(a) || whole(a)) {
                Destructive
            } else {
                Ambiguous
            }
        }
        "python" | "python3" | "node" | "ruby"
            if matches!(first, "-c" | "-e")
                && args.get(1).is_some_and(|s| {
                    [
                        ".remove(",
                        ".rmtree(",
                        ".unlink(",
                        ".rename(",
                        "os.replace(",
                        ".write_text(",
                        ".write_bytes(",
                        ".rmSync(",
                        ".unlinkSync(",
                    ]
                    .iter()
                    .any(|op| s.contains(op))
                }) =>
        {
            Ambiguous
        }
        "curl"
            if args.iter().any(|x| {
                matches!(*x, "-d" | "-F" | "-T" | "--upload-file" | "--form" | "--json" | "POST" | "PUT" | "PATCH" | "DELETE")
                    || x.starts_with("--data")
                    || x.starts_with("-XPOST")
                    || x.starts_with("-XPUT")
            }) =>
        {
            External
        }
        "chmod" | "chown" | "chgrp" | "setfacl" | "icacls" => External,
        "scp" | "sftp" | "rsync" if args.last().is_some_and(|s| s.contains(':')) => External,
        "npm" | "cargo" | "pnpm" | "yarn" | "docker" | "dotnet"
            if matches!(first, "publish" | "push") && !args.contains(&"--dry-run") =>
        {
            External
        }
        "gh" if matches!(args, ["pr" | "issue" | "release" | "repo", "create" | "edit" | "delete" | "merge" | "upload", ..]) => {
            External
        }
        "pytest" | "ctest" | "jest" | "vitest" | "make" | "ninja" | "gcc" | "g++" | "clang" | "clang++" | "cc" | "cl" | "rustc" => Check,
        "cmake" if first == "--build" => Check,
        "cargo" | "npm" | "go" | "dotnet" | "yarn" | "pnpm" | "bun"
            if matches!(first, "test" | "check" | "build") || matches!(args, ["run", "test" | "check" | "build", ..]) =>
        {
            Check
        }
        "python" | "python3" | "node"
            if args.windows(2).any(|s| matches!(s, ["-m", "unittest" | "pytest" | "py_compile" | "compileall"]))
                || first == "--test" =>
        {
            Check
        }
        _ => Normal,
    }
}

// A separate, single inference. Never route this through the tool-capable agent.
// Return fixed error codes only, since a server can echo its entire input.
pub fn review(address: &str, model: &str, evidence: &Value) -> Result<Value, String> {
    let enabled = std::env::var("ZARYA_RISK_JUDGE").as_deref() == Ok("1") && !crate::state::private();
    local_review(enabled, address, model, evidence).map_err(String::from)
}

fn endpoint(address: &str) -> Option<SocketAddr> {
    let address = address.strip_prefix("http://").unwrap_or(address);
    let host = address.strip_suffix("/v1").unwrap_or(address);
    let socket = if let Some(port) = host.strip_prefix("localhost:") {
        SocketAddr::from(([127, 0, 0, 1], port.parse().ok()?))
    } else {
        host.parse::<SocketAddr>().ok()?
    };
    (socket.ip().is_loopback() && socket.port() != 0).then_some(socket)
}

fn kind(path: &str) -> &'static str {
    let name = path.rsplit(['/', '\\']).next().unwrap_or_default();
    if name.starts_with("test_") || name.contains(".test.") || name.contains("_test.") {
        return "test";
    }
    match name.rsplit('.').next().unwrap_or_default().to_ascii_lowercase().as_str() {
        "md" | "txt" | "rst" => "document",
        "toml" | "json" | "yaml" | "yml" | "ini" => "config",
        // "source" means project material, including data and unknown formats.
        _ => "source",
    }
}

const INVALID: &str = "invalid_evidence";
const REFUSED: &str = "invalid_verdict";
const HEADER_LIMIT: usize = 8 * 1024;
const BODY_LIMIT: usize = 64 * 1024;

// QEngine's non-streaming JSON response has one Content-Length. Fail closed
// on redirects, chunked or compressed streams and ambiguous framing.
fn content_length(header: &[u8]) -> Result<usize, &'static str> {
    let mut lines = std::str::from_utf8(header).map_err(|_| "bad_header")?.split("\r\n");
    let mut status = lines.next().unwrap_or_default().split(' ');
    let version = status.next();
    let code = status.next().unwrap_or_default();
    if !matches!(version, Some("HTTP/1.1" | "HTTP/1.0"))
        || code.len() != 3
        || !code.starts_with('2')
        || !code.bytes().all(|b| b.is_ascii_digit())
    {
        return Err("http_status");
    }
    let mut size = None;
    for line in lines {
        let (name, value) = line.split_once(':').ok_or("bad_header")?;
        if name.is_empty() || name.bytes().any(|b| b <= b' ' || b >= 127) {
            return Err("bad_header");
        }
        let value = value.trim();
        if name.eq_ignore_ascii_case("content-length") {
            if size.is_some() || !value.bytes().all(|b| b.is_ascii_digit()) {
                return Err("bad_header");
            }
            let n = value.parse::<usize>().map_err(|_| "bad_header")?;
            if n > BODY_LIMIT {
                return Err("response_too_large");
            }
            size = Some(n);
        } else if name.eq_ignore_ascii_case("transfer-encoding")
            || name.eq_ignore_ascii_case("content-encoding") && !value.eq_ignore_ascii_case("identity")
        {
            return Err("bad_header");
        }
    }
    size.ok_or("bad_header")
}

fn transport_error(error: std::io::Error) -> &'static str {
    match error.kind() {
        std::io::ErrorKind::TimedOut | std::io::ErrorKind::WouldBlock => "timeout",
        _ => "unavailable",
    }
}

// The general model::call helper has a per-read timeout and discards HTTP
// status. Keep this stricter, single-use transport private to review.
fn post(host: SocketAddr, body: &str, budget: Duration) -> Result<Value, &'static str> {
    if !host.ip().is_loopback() || host.port() == 0 {
        return Err("local_only");
    }
    let deadline = Instant::now() + budget;
    let left = || deadline.checked_duration_since(Instant::now()).filter(|d| !d.is_zero()).ok_or("timeout");
    let mut stream = TcpStream::connect_timeout(&host, left()?.min(Duration::from_millis(150))).map_err(transport_error)?;
    let request = format!(
        "POST /v1/chat/completions HTTP/1.1\r\nHost: {host}\r\nContent-Type: application/json\r\n\
         Accept: application/json\r\nConnection: close\r\nContent-Length: {}\r\n\r\n{body}",
        body.len()
    );
    let mut pending = request.as_bytes();
    while !pending.is_empty() {
        stream.set_write_timeout(Some(left()?)).map_err(transport_error)?;
        let n = stream.write(pending).map_err(transport_error)?;
        if n == 0 {
            return Err("unavailable");
        }
        pending = &pending[n..];
    }
    let mut bytes = Vec::new();
    let mut buffer = [0; 4096];
    let mut start = None;
    let mut limit = HEADER_LIMIT;
    loop {
        // Recompute the remaining budget even when the peer trickles bytes.
        stream.set_read_timeout(Some(left()?)).map_err(transport_error)?;
        let available = (limit - bytes.len()).min(buffer.len());
        let n = stream.read(&mut buffer[..available]).map_err(transport_error)?;
        if n == 0 {
            return Err("truncated");
        }
        let scan = bytes.len().saturating_sub(3);
        bytes.extend_from_slice(&buffer[..n]);
        if start.is_none()
            && let Some(split) = bytes[scan..].windows(4).position(|s| s == b"\r\n\r\n")
        {
            let end = scan + split;
            start = Some(end + 4);
            limit = end + 4 + content_length(&bytes[..end])?;
        }
        if bytes.len() >= limit {
            let start = start.ok_or("response_too_large")?;
            if bytes.len() != limit {
                return Err("bad_header");
            }
            let value = serde_json::from_slice(&bytes[start..]).map_err(|_| REFUSED)?;
            left()?;
            return Ok(value);
        }
    }
}

fn local_review(enabled: bool, address: &str, model: &str, e: &Value) -> Result<Value, &'static str> {
    if !enabled {
        return Err("disabled");
    }
    let host = endpoint(address).ok_or("local_only")?;
    if model.is_empty() || model.len() > 96 || !model.bytes().all(|b| b.is_ascii_alphanumeric() || b"._-".contains(&b)) {
        return Err("invalid_model");
    }
    let op = e["operation"].as_str().ok_or(INVALID)?;
    if !matches!(op, "bash" | "write" | "edit" | "job" | "fetch") || e["backup"] != true {
        return Err(INVALID);
    }
    let removed = e["removed"].as_u64().ok_or(INVALID)?;
    let changed = e["changed"].as_u64().ok_or(INVALID)?;
    let checked = e["checked"].as_bool().ok_or(INVALID)?;
    let paths = e["paths"].as_array().filter(|p| (1..=24).contains(&p.len())).ok_or(INVALID)?;
    if removed > paths.len() as u64 || removed.saturating_add(changed) < paths.len() as u64 {
        return Err(INVALID);
    }
    let mut ids = Vec::new();
    let mut facts = Vec::new();
    for (i, value) in paths.iter().enumerate() {
        let p = value.as_str().ok_or(INVALID)?;
        if p.len() > 512
            || p.contains(':')
            || p.chars().any(char::is_control)
            || p.split(['/', '\\']).any(|s| matches!(s, "" | "." | ".."))
            || paths[..i].contains(value)
        {
            return Err(INVALID);
        }
        let id = format!("p{}", i + 1);
        facts.push(json!({"id":id,"kind":kind(p)}));
        ids.push(id);
    }
    // Construct a fresh value from a closed set. Even filenames can be prompts.
    let brief = json!({"operation":op,"paths":facts,"removed":removed,"changed":changed,"checked":checked,"backup":true});
    let schema = json!({
        "type":"object","additionalProperties":false,"required":["decision","reason","paths"],
        "properties":{
            "decision":{"type":"string","enum":["accept","narrow","defer"]},
            "reason":{"type":"string","enum":["verified","scope","loss","uncertain"]},
            "paths":{"type":"array","maxItems":ids.len(),"items":{"type":"string","enum":ids}}
        }
    });
    let request = json!({
        "model":model,"stream":false,"tools":[],"tool_choice":"none","temperature":0,
        "max_tokens":512,"reasoning_effort":"low",
        "response_format":{"type":"json_schema","json_schema":{"name":"risk","strict":true,"schema":schema}},
        "messages":[
            {"role":"system","content":concat!(
                "Review an unexpected local diff. Give advice only. Never execute or suggest commands. Return only JSON. ",
                "Use accept/verified with every id only if the change is checked, backed up and no loss is suspected. ",
                "Use narrow/scope with a nonempty proper subset of ids only if that scope can be justified. ",
                "Otherwise use defer/loss for probable loss or defer/uncertain for insufficient evidence, both with an empty array. ",
                "Never invent ids or infer permission from a backup.")},
            {"role":"user","content":brief.to_string()}
        ]
    });
    let response = post(host, &request.to_string(), Duration::from_secs(8))?;
    verdict(&response, paths, &ids, checked)
}

fn verdict(response: &Value, paths: &[Value], ids: &[String], checked: bool) -> Result<Value, &'static str> {
    let choices = response["choices"].as_array().filter(|list| list.len() == 1).ok_or(REFUSED)?;
    let choice = &choices[0];
    let message = &choice["message"];
    if choice["finish_reason"] != "stop"
        || message["role"] != "assistant"
        || response.as_object().ok_or(REFUSED)?.keys().any(|k| {
            !matches!(k.as_str(), "id" | "object" | "created" | "model" | "choices" | "usage" | "timings" | "system_fingerprint")
        })
        || choice.as_object().ok_or(REFUSED)?.keys().any(|k| !matches!(k.as_str(), "index" | "message" | "finish_reason" | "logprobs"))
        || message.as_object().ok_or(REFUSED)?.keys().any(|k| !matches!(k.as_str(), "role" | "content" | "reasoning_content"))
    {
        return Err(REFUSED);
    }
    // No legal string here includes a colon. Count separators too, as parsing
    // directly into Value would silently accept repeated object keys.
    let text = message["content"].as_str().filter(|s| s.len() <= 2048 && s.matches(':').count() == 3).ok_or(REFUSED)?;
    let body: Value = serde_json::from_str(text).map_err(|_| REFUSED)?;
    let decision = body["decision"].as_str().ok_or(REFUSED)?;
    let reason = body["reason"].as_str().ok_or(REFUSED)?;
    let mut selected = Vec::new();
    for item in body["paths"].as_array().ok_or(REFUSED)? {
        let id = item.as_str().ok_or(REFUSED)?;
        let index = ids.iter().position(|v| v == id).ok_or(REFUSED)?;
        let path = paths.get(index).ok_or(REFUSED)?;
        if selected.contains(path) {
            return Err(REFUSED);
        }
        selected.push(path.clone());
    }
    let recommendation = match (decision, reason) {
        ("accept", "verified") if checked && selected.len() == paths.len() => "Keep the verified change within its current scope.",
        ("narrow", "scope") if !selected.is_empty() && selected.len() < paths.len() => "Review only the listed paths.",
        ("defer", "loss") if selected.is_empty() => "Compare the missing work with its saved version.",
        ("defer", "uncertain") if selected.is_empty() => "Confirm the intended scope before proceeding.",
        _ => return Err(REFUSED),
    };
    Ok(json!({"decision":decision,"reason":reason,"paths":selected,"recommendation":recommendation}))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{BufRead, BufReader, Read, Write};
    use std::net::TcpListener;

    fn classify(name: &str, args: &Value) -> Risk {
        classify_at(name, args, None)
    }

    #[test]
    fn executable_requires_an_existing_local_file_without_links() {
        let root = crate::wall::real(&std::env::temp_dir()).join(format!("zarya-mode-{}", std::process::id()));
        std::fs::create_dir(&root).unwrap();
        std::fs::create_dir(root.join("scripts")).unwrap();
        std::fs::write(root.join("scripts/build.sh"), "#!/bin/sh\n").unwrap();
        let classify = |command| classify_at("bash", &json!({"command": command}), Some(&root));
        assert_eq!(classify("chmod +x scripts/build.sh"), Risk::Ambiguous);
        assert_eq!(classify("chmod u+x ./scripts/absent.sh"), Risk::External);
        assert_eq!(classify("chmod +x scripts"), Risk::External);
        #[cfg(unix)]
        {
            std::os::unix::fs::symlink("build.sh", root.join("scripts/link.sh")).unwrap();
            assert_eq!(classify("chmod +x scripts/link.sh"), Risk::External);
        }
        std::fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn classify_without_running_or_reading_anything() {
        use Risk::*;
        assert_eq!(classify("write", &json!({"path":"a.c","text":"rm -rf ."})), Normal);
        assert_eq!(classify("edit", &json!({"path":"b.c","new":"git push"})), Normal);
        for (expected, examples) in [
            (
                Normal,
                &[
                    "git status -s",
                    "git checkout -b feature",
                    "git reset --soft HEAD~1",
                    "git clean -ndfx",
                    "git restore --staged -- .",
                    "git branch --list",
                    "git add . && git commit -m 'rm -rf *'",
                    "echo 'git push' # git reset --hard",
                    "curl http://localhost",
                    "cargo publish --dry-run",
                    "find . -name rm -print",
                    "sed 's/rm -rf .//g' *.mi",
                    "git push --dry-run",
                    "cat <<'EOF'\ngit reset --hard\nrm -f *\nEOF\n",
                ][..],
            ),
            (
                Check,
                &[
                    "cargo test --locked",
                    "python -m pytest",
                    "env CC=clang make -j8",
                    "npm run build",
                    "gcc -o mini mini.c",
                    "ctest 2>&1 | tail",
                    "git status && cargo check",
                    "bash check.sh",
                    "./verify.sh",
                ][..],
            ),
            (
                Ambiguous,
                &[
                    "rm old.c",
                    "rm -f c*.mi",
                    "rm -f build/*.c",
                    "rm -f *.o *.pyc *.rlib *.rmeta",
                    "rm -f *.{o,pyc}",
                    "rm output.mbc",
                    "rm -f '*.mi'",
                    "mv old new",
                    "sed -i 's/~/=/g' single.mi",
                    "bsed.exe -i 's/~/=/g' single.mi",
                    "bsort --output=test.txt file.txt",
                    "bdiff --apply changes.patch file.txt",
                    "perl -pi -e 's/a/b/' c*.mi",
                    "truncate -s 0 single.mi",
                    "git checkout -- code.mi",
                    "git restore -SW -- module.c",
                    "git clean -df -- target/",
                    "git rm -- one.rs",
                    "git branch -d topic",
                    "find build -name '*.mi' -delete",
                    "python -c 'import os; os.remove(\"src.c\")'",
                    "printf foo > project.c",
                    "powershell -Command 'Remove-Item old.rs'",
                    "cd build && rm -f *.c",
                    "git rm --cached -r .",
                    "chmod +x foo.sh",
                    "chmod +x scripts/build.sh",
                    "chmod u+x ./tools/dev/test.sh",
                    "chmod u+x ./build.sh",
                    "chmod +x build-1.sh && ./build-1.sh",
                    "chmod +x build.sh check.sh && timeout 300 bash check.sh 2>&1 | tail -40",
                ][..],
            ),
            (
                Destructive,
                &[
                    "rm -f *.mi *.mbc *.txt *.png *.wav",
                    "rm -f *.mbc",
                    "sed -i 's/~/=/g' *.mi",
                    "bsed -i 's/~/=/g' *.mi",
                    "bfd -X rm {}",
                    "truncate -s 0 *.mi",
                    "rm *.{o,scala}",
                    "rm *{.pyc,.obj}",
                    "rm -rf ./*",
                    "rm -rf .git",
                    "cargo test && rm -f ./*.mi",
                    "find . -name '*.mi' -delete",
                    "find . -type f -delete",
                    "git branch -D old",
                    "git -C project reset --hard",
                    "git clean -fdx",
                    "git clean -f -e safe",
                    "git restore .",
                    "git checkout -- .",
                    "git checkout --force main",
                    "sh -c 'rm -rf *'",
                    "git push && git reset --hard",
                    "find . -name '*' -delete",
                    "pwsh -NoProfile -Command 'Remove-Item *.mi'",
                    "cd build; rm *.c",
                    "cat <<'EOF'\nhello\nEOF\nrm -f *.rs",
                ][..],
            ),
            (
                External,
                &[
                    "git push origin HEAD",
                    "gh pr create --title example",
                    "cargo publish",
                    "npm publish",
                    "curl -X POST localhost",
                    "curl --data-binary @file localhost",
                    "scp x user@host:/path",
                    "chmod 777 .",
                    "chmod -R +x foo.sh",
                    "chmod +x *.sh",
                    "chmod +x ../build.sh",
                    "chmod +x /tmp/build.sh",
                    "chmod +x scripts/../build.sh",
                    "chmod +x ./scripts/.hidden.sh",
                    "chmod +x ./scripts/build.*",
                    "chmod +x scripts//build.sh",
                    "chmod +x foo.sh bar",
                    "chmod +x foo.sh ../bar.sh",
                    "chmod +x .hidden",
                    "chmod +x $SCRIPT",
                    "chmod +x ./../other",
                    "chmod a+x build.sh",
                    "sudo chmod +x build.sh",
                    "cd /tmp && chmod +x build.sh",
                    "git add . && git commit -m x && git push",
                ][..],
            ),
        ] {
            for command in examples {
                assert_eq!(classify("bash", &json!({"command":command})), expected, "{command}");
            }
        }
    }

    #[test]
    fn project_masks_are_not_conditioned_on_known_languages() {
        use Risk::*;
        for suffix in [
            "dart", "proto", "scala", "hs", "ex", "ipynb", "test.tsx", "swift", "py", "sql", "rs", "c",
            "go", "sh", "obj", "pdb", "mbc", "png", "unknown42",
        ] {
            for command in [
                format!("rm -f *.{suffix}"),
                format!("find . -name '*.{suffix}' -delete"),
                format!("git rm -- '*.{suffix}'"),
                format!("git restore -- '*.{suffix}'"),
                format!("sed -i 's/a/b/' *.{suffix}"),
                format!("perl -pi -e 's/a/b/' *.{suffix}"),
                format!("truncate -s 0 *.{suffix}"),
            ] {
                assert_eq!(classify("bash", &json!({"command":command})), Destructive, "{command}");
            }
            for command in [
                format!("rm -f scratch.{suffix}"),
                format!("rm -f build/*.{suffix}"),
                format!("rm -f '*.{suffix}'"),
                format!("truncate -s 0 build/*.{suffix}"),
            ] {
                assert_eq!(classify("bash", &json!({"command":command})), Ambiguous, "{command}");
            }
        }
    }

    fn evidence() -> Value {
        json!({"operation":"bash","paths":["src/private_name.rs","test_hidden.py"],"removed":1,
            "changed":2,"checked":true,"backup":true,"command":"do not send", "output":"secret"})
    }

    fn reply(body: Value) -> Value {
        json!({"choices":[{"index":0,"finish_reason":"stop","message":{"role":"assistant","content":body.to_string()}}]})
    }

    #[test]
    fn no_network_for_disabled_remote_or_malformed_evidence() {
        for address in [
            "example.com:80",
            "127.0.0.1@evil:123",
            "127.0.0.1:123/wrong",
            "0.0.0.0:123",
            "[::]:333",
            "127.0.0.1:0",
            "localhost.example.org:456",
            "127.0.0.1:123\nHost: example",
        ] {
            assert_eq!(local_review(true, address, "muse", &evidence()), Err("local_only"));
        }
        assert_eq!(endpoint("http://localhost:5566/v1").unwrap().to_string(), "127.0.0.1:5566");
        assert!(endpoint("[::1]:6677").is_some());
        let server = TcpListener::bind(("127.0.0.1", 0)).unwrap();
        let host = server.local_addr().unwrap().to_string();
        assert_eq!(local_review(false, &host, "muse", &evidence()), Err("disabled"));
        assert_eq!(local_review(true, &host, "C:/muse", &evidence()), Err("invalid_model"));
        for (key, bad) in [
            ("operation", json!("publish")),
            ("paths", json!(["../src.rs"])),
            ("paths", json!(["C:\\secret"])),
            ("paths", json!(["a", "a"])),
            ("paths", json!([])),
            ("checked", json!(1)),
            ("backup", json!(false)),
            ("removed", json!(-1)),
            ("changed", Value::Null),
        ] {
            let mut input = evidence();
            input[key] = bad;
            assert_eq!(local_review(true, &host, "muse", &input), Err(INVALID));
        }
        server.set_nonblocking(true).unwrap();
        assert_eq!(server.accept().unwrap_err().kind(), std::io::ErrorKind::WouldBlock);
    }

    #[test]
    fn reject_unverified_or_malformed_decisions() {
        let input = evidence();
        let paths = input["paths"].as_array().unwrap();
        let ids = ["p1".to_owned(), "p2".to_owned()];
        let accept = reply(json!({"decision":"accept","reason":"verified","paths":["p1","p2"]}));
        assert_eq!(verdict(&accept, paths, &ids, true).unwrap()["paths"], input["paths"]);
        assert_eq!(verdict(&accept, paths, &ids, false), Err(REFUSED));
        let defer = reply(json!({"decision":"defer","reason":"loss","paths":[]}));
        assert_eq!(verdict(&defer, paths, &ids, false).unwrap()["decision"], "defer");
        for bad in [
            json!({"decision":"accept","reason":"verified","paths":["p1"]}),
            json!({"decision":"accept","reason":"verified","paths":["p1","p1"]}),
            json!({"decision":"narrow","reason":"scope","paths":["p1","p2"]}),
            json!({"decision":"narrow","reason":"scope","paths":["p3"]}),
            json!({"decision":"narrow","reason":"scope","paths":["src/private_name.rs"]}),
            json!({"decision":"accept","reason":"loss","paths":["p1","p2"]}),
            json!({"decision":"defer","reason":"uncertain","paths":["p1"]}),
            json!({"decision":"defer","reason":"uncertain","paths":[],"command":"do not run"}),
            json!({"decision":"defer","reason":"run a command","paths":[]}),
        ] {
            assert_eq!(verdict(&reply(bad), paths, &ids, true), Err(REFUSED));
        }
        for (pointer, invalid) in [
            (
                "/choices/0/message/content",
                json!(r#"{"decision":"defer","decision":"accept","reason":"verified","paths":["p1","p2"]}"#),
            ),
            ("/choices/0/message/content", json!("not JSON")),
            ("/choices/0/finish_reason", json!("length")),
            ("/choices/0/finish_reason", json!("tool_calls")),
            ("/choices/0/message/role", json!("tool")),
        ] {
            let mut malformed = accept.clone();
            *malformed.pointer_mut(pointer).unwrap() = invalid;
            assert_eq!(verdict(&malformed, paths, &ids, true), Err(REFUSED));
        }
    }

    /// One ephemeral loopback endpoint per invocation. No process, live
    /// model, credentials, workspace reads, global environment or user tools.
    fn mock_wire(answer: impl FnOnce(&mut TcpStream)) -> Result<Value, &'static str> {
        let listener = TcpListener::bind(("127.0.0.1", 0)).unwrap();
        let address = format!("{}/v1", listener.local_addr().unwrap());
        let client = std::thread::spawn(move || local_review(true, &address, "muse-sm86", &evidence()));
        listener.set_nonblocking(true).unwrap();
        let start = std::time::Instant::now();
        let mut stream = loop {
            match listener.accept() {
                Ok((s, _)) => break s,
                Err(e) if e.kind() == std::io::ErrorKind::WouldBlock && start.elapsed() < Duration::from_secs(3) => {
                    std::thread::sleep(Duration::from_millis(1))
                }
                Err(e) => panic!("missing mock request: {e}"),
            }
        };
        stream.set_nonblocking(false).unwrap();
        stream.set_read_timeout(Some(Duration::from_secs(2))).unwrap();
        let mut reader = BufReader::new(&stream);
        let mut size = 0;
        let mut line = String::new();
        reader.read_line(&mut line).unwrap();
        assert_eq!(line, "POST /v1/chat/completions HTTP/1.1\r\n");
        loop {
            line.clear();
            assert_ne!(reader.read_line(&mut line).unwrap(), 0);
            if line == "\r\n" {
                break;
            }
            if let Some(n) = line.to_lowercase().strip_prefix("content-length:") {
                size = n.trim().parse::<usize>().unwrap();
            }
        }
        assert!((1..8192).contains(&size));
        let mut bytes = vec![0; size];
        reader.read_exact(&mut bytes).unwrap();
        let body = String::from_utf8(bytes).unwrap();
        for forbidden in ["private_name", "test_hidden", "do not send", "secret"] {
            assert!(!body.contains(forbidden));
        }
        let payload: Value = serde_json::from_str(&body).unwrap();
        assert_eq!(payload["tools"], json!([]));
        assert_eq!(payload["tool_choice"], "none");
        assert_eq!(payload["stream"], false);
        assert_eq!(payload["response_format"]["json_schema"]["strict"], true);
        assert_eq!(payload["messages"].as_array().unwrap().len(), 2);
        assert!(payload["max_tokens"].as_u64().unwrap() <= 512);
        let brief: Value = serde_json::from_str(payload["messages"][1]["content"].as_str().unwrap()).unwrap();
        assert_eq!(brief["paths"], json!([{"id":"p1","kind":"source"},{"id":"p2","kind":"test"}]));
        answer(&mut stream);
        drop(stream);
        let result = client.join().unwrap();
        assert_eq!(listener.accept().unwrap_err().kind(), std::io::ErrorKind::WouldBlock);
        result
    }

    fn mocked(response: Value) -> Result<Value, &'static str> {
        let answer = response.to_string();
        mock_wire(|stream| {
            write!(stream, "HTTP/1.1 200 OK\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{answer}", answer.len()).unwrap();
        })
    }

    #[test]
    fn require_success_and_bounded_framing_before_verdict() {
        let mut good = reply(json!({"decision":"accept","reason":"verified","paths":["p1","p2"]}));
        good["id"] = json!("mock");
        good["object"] = json!("chat.completion");
        good["model"] = json!("muse-sm86");
        good["usage"] = json!({"completion_tokens":42});
        good["timings"] = json!({});
        let body = good.to_string();
        let answer = |code: u16| {
            mock_wire(|s| {
                let http =
                    format!("HTTP/1.1 {code} Mock\r\ncontent-type: application/json\r\ncontent-length: {}\r\n\r\n{body}", body.len());
                s.write_all(http.as_bytes()).unwrap();
            })
        };
        assert_eq!(answer(200).unwrap()["decision"], "accept");
        assert_eq!(answer(500), Err("http_status"));
        assert_eq!(answer(307), Err("http_status"));
        let raw = |response: &str| mock_wire(|s| s.write_all(response.as_bytes()).unwrap());
        assert_eq!(raw(&format!("HTTP/1.1 200 OK\r\nContent-Length: {}\r\n\r\n", BODY_LIMIT + 1)), Err("response_too_large"));
        assert_eq!(raw(&"X".repeat(HEADER_LIMIT)), Err("response_too_large"));
        assert_eq!(raw("HTTP/1.1 200 OK\r\nContent-Length: 42\r\n\r\n{}"), Err("truncated"));
        assert_eq!(raw("HTTP/1.1 200 OK\r\nContent-Length: 2\r\nContent-Length: 2\r\n\r\n{}"), Err("bad_header"));
        assert_eq!(raw("HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nContent-Length: 2\r\n\r\n{}"), Err("bad_header"));
        assert_eq!(raw("HTTP/1.1 200 OK\r\n\r\n{}"), Err("bad_header"));
    }

    #[test]
    fn trickled_bytes_cannot_reset_the_deadline() {
        let listener = TcpListener::bind(("127.0.0.1", 0)).unwrap();
        let host = listener.local_addr().unwrap();
        let server = std::thread::spawn(move || {
            let (mut s, _) = listener.accept().unwrap();
            s.set_read_timeout(Some(Duration::from_secs(2))).unwrap();
            let mut request = [0; 1024];
            let _ = s.read(&mut request);
            let _ = s.write_all(b"HTTP/1.1 200 OK\r\nContent-Length: 18\r\n\r\n");
            for _ in 0..16 {
                std::thread::sleep(Duration::from_millis(20));
                if s.write_all(b" ").is_err() {
                    return;
                }
            }
            let _ = s.write_all(b"{}");
        });
        assert_eq!(post(host, "{}", Duration::from_millis(120)), Err("timeout"));
        server.join().unwrap();
    }

    #[test]
    fn one_local_request_no_tools_or_free_text() {
        let mut good = reply(json!({"decision":"narrow","reason":"scope","paths":["p2"]}));
        good["choices"][0]["message"]["reasoning_content"] = json!("internal note");
        let decision = mocked(good.clone()).unwrap();
        assert_eq!(decision["paths"], json!(["test_hidden.py"]));
        assert_eq!(decision["decision"], "narrow");
        assert_eq!(decision.as_object().unwrap().len(), 4);
        assert!(!decision.to_string().contains("internal note"));
        good["choices"][0]["message"]["tool_calls"] = json!([{"type":"function","function":{"name":"bash"}}]);
        assert_eq!(mocked(good), Err(REFUSED));
        let mut extra = reply(json!({"decision":"defer","reason":"loss","paths":[]}));
        extra["command"] = json!("untrusted");
        assert_eq!(mocked(extra), Err(REFUSED));
        assert_eq!(mocked(reply(json!({"decision":"defer","reason":"loss","paths":[],"command":"echo injected"}))), Err(REFUSED));
        assert_eq!(mocked(reply(json!({"decision":"narrow","reason":"scope","paths":["p7"]}))), Err(REFUSED));
    }
}
