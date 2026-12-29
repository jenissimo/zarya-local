//! Zarya: the core of the harness.
// The Unix build offers the headless agent and recovery commands.
#![cfg_attr(unix, allow(dead_code))]
#[macro_use]
mod tr;
mod agent;
mod checks;
mod iterations;
mod protection;
mod risk;
mod compact;
mod direct;
mod stable;
#[cfg(windows)]
mod app;
#[cfg(feature = "blood")]
mod blood;
#[cfg(feature = "blood")]
mod blood_args;
mod chat;
#[cfg(windows)]
mod clip;
#[cfg(windows)]
mod edit;
mod ext;
#[cfg_attr(all(feature = "blood", not(test)), allow(dead_code))]
mod flow;
mod head;
mod hooks;
mod https;
mod menu;
mod model;
#[cfg(windows)]
mod msvc;
mod network;
mod proc;
mod screen;
mod search;
mod server;
mod shell;
mod snaps;
mod spec;
mod state;
mod talk;
#[cfg(windows)]
mod term;
mod tools;
mod wall;

// Only the static host built by tools/blood_client.py exports these entry points.
#[allow(unexpected_cfgs)]
mod embedded {
    #[cfg(zarya_host)]
    include!("../host/abi.rs");
}

use std::io::Read;
use std::path::{Path, PathBuf};
use std::time::Instant;

const HELP: &str = include_str!("../client/help.txt");

fn main() {
    std::process::exit(start());
}

/// The streaming client speaks plaintext HTTP. Keep host:port shorthand
/// and Docker service aliases, but never reinterpret an https URL as HTTP.
fn external_endpoint(input: &str) -> Option<String> {
    let address = input.strip_prefix("http://").unwrap_or(input).trim_end_matches('/');
    if address.contains("://") || address.contains(['@', '?', '#', '\\'])
        || address.chars().any(|c| c.is_control() || c.is_whitespace())
    {
        return None;
    }
    let host = address.split('/').next()?;
    let (name, port) = host.rsplit_once(':')?;
    let valid_name = if name.starts_with('[') {
        name.strip_prefix('[')?.strip_suffix(']')?.parse::<std::net::Ipv6Addr>().is_ok()
    } else {
        !name.is_empty() && name.bytes().all(|b| b.is_ascii_alphanumeric() || b"._-".contains(&b))
    };
    (valid_name && port.parse::<u16>().ok()? > 0).then(|| address.to_owned())
}

#[test]
fn endpoint_transport_and_port_are_explicit() {
    for good in ["127.0.0.1:3000/v1", "localhost:4321", "relay-1:8080/v1", "[::1]:9090/prefix/v1"] {
        assert_eq!(external_endpoint(&format!("http://{good}/")).as_deref(), Some(good));
        assert_eq!(external_endpoint(good).as_deref(), Some(good));
    }
    for bad in ["", "http://", "https://host:443/v1", "http://user:secret@host:80", "localhost", "h:0", "h:65536",
                "h:80/v1?token=secret", "h:80/v1#x", "h:80/\r\n"] {
        assert!(external_endpoint(bad).is_none());
    }
}

// The only state shared with Blood. Option values and filesystem access stay here.
#[repr(C)]
#[derive(Clone, Copy, Debug, Default, PartialEq)]
struct Flags {
    events: bool,
    chat: bool,
    last: bool,
    pick: bool,
    private_chat: bool,
    unload: bool,
    trust_project: bool,
    unix: bool,
}

#[derive(Debug, PartialEq)]
enum Arg {
    Next, Task, Model, Effort, Protect, Allow, Anywhere,
    Version, Help, Unknown, Conflict, Start,
}

#[cfg(any(not(feature = "blood"), test))]
fn rust_arg(flags: &mut Flags, name: Option<&str>) -> Arg {
    match name {
        None if flags.private_chat && (flags.last || flags.pick) => return Arg::Conflict,
        None => return Arg::Start,
        Some("--core") => {} // Compatibility with the old launcher.
        Some("--json") => flags.events = true,
        Some("--chat") => flags.chat = true,
        Some("--trust-project") => flags.trust_project = true,
        Some("-c" | "--continue") => flags.last = true,
        Some("-r" | "--resume") => flags.pick = true,
        Some("--private" | "--incognito") => flags.private_chat = true,
        Some("--stop" | "--unload") => flags.unload = true,
        Some("-p") => return Arg::Task,
        Some("--model" | "-m") => return Arg::Model,
        Some("--effort") => return Arg::Effort,
        Some("--protect" | "--host-checkpoints" | "--iterations" | "--extract" | "--only" | "--compare") => return Arg::Protect,
        Some("--allow") => return Arg::Allow,
        Some("--anywhere") if flags.unix => return Arg::Anywhere,
        Some("--version") => return Arg::Version,
        Some("--help" | "-h") => return Arg::Help,
        Some(_) => return Arg::Unknown,
    }
    Arg::Next
}

#[derive(Debug, PartialEq)]
struct Launch {
    flags: Flags,
    task: Option<String>,
    wanted: Option<String>,
    effort: Option<String>,
    more: Vec<PathBuf>,
}

#[derive(Debug, PartialEq)]
enum Early {
    Help(i32),
    Version,
    Error(String),
}

fn allow(more: &mut Vec<PathBuf>, dir: Option<String>) -> Result<(), String> {
    match dir.map(|dir| wall::real(Path::new(&dir))) {
        Some(dir) if dir.is_dir() && !wall::never(&dir) => { more.push(dir); Ok(()) }
        dir => Err(tr!("This folder cannot be opened for the agent: {}", dir.unwrap_or_default().display())),
    }
}

fn parse_args(
    mut args: impl Iterator<Item = String>,
    mut wanted: Option<String>,
    mut effort: Option<String>,
    safety: &mut protection::Options,
    decide: impl Fn(&mut Flags, Option<&str>) -> Arg,
) -> Result<Launch, Early> {
    let mut flags = Flags { unix: cfg!(unix), ..Flags::default() };
    let (mut task, mut more) = (None, Vec::new());
    loop {
        let arg = args.next();
        match decide(&mut flags, arg.as_deref()) {
            Arg::Next => {}
            Arg::Task => task = args.next(),
            Arg::Model => wanted = args.next(),
            Arg::Effort => effort = args.next(),
            Arg::Protect => safety.parse(arg.as_deref().unwrap(), &mut args).map_err(Early::Error)?,
            Arg::Allow => allow(&mut more, args.next()).map_err(Early::Error)?,
            // The container is its own fence. Never grant a root on Windows.
            Arg::Anywhere if cfg!(unix) && arg.as_deref() == Some("--anywhere") => more.push("/".into()),
            Arg::Version => return Err(Early::Version),
            Arg::Help => return Err(Early::Help(0)),
            Arg::Unknown | Arg::Anywhere => return Err(Early::Help(1)),
            Arg::Conflict => return Err(Early::Error(tr!("A private chat cannot resume a saved conversation"))),
            Arg::Start => return Ok(Launch { flags, task, wanted, effort, more }),
        }
    }
}

#[cfg(test)]
mod cli_tests {
    use super::*;

    fn parse(input: &[&str]) -> Result<Launch, Early> {
        let run = |decide: fn(&mut Flags, Option<&str>) -> Arg| {
            parse_args(input.iter().map(|s| s.to_string()), Some("env".into()), Some("high".into()),
                &mut protection::Options::default(), decide)
        };
        let expected = run(rust_arg);
        #[cfg(feature = "blood")]
        assert_eq!(run(blood_args::argument), expected, "argv {input:?}");
        expected
    }

    #[test]
    fn operands_are_literal_and_missing_values_clear_defaults() {
        let launch = parse(&["--core", "--json", "--chat", "-p", "привет", "-p", "--version",
            "-m", "--effort", "--effort", "", "--trust-project", "--incognito", "--stop"]).unwrap();
        assert_eq!(launch.task.as_deref(), Some("--version"));
        assert_eq!(launch.wanted.as_deref(), Some("--effort"));
        assert_eq!(launch.effort.as_deref(), Some(""));
        assert!(launch.flags.events && launch.flags.chat && launch.flags.private_chat);
        assert!(launch.flags.trust_project && launch.flags.unload);
        assert_eq!(parse(&["-p", "-"]).unwrap().task.as_deref(), Some("-"));
        assert_eq!(parse(&["-p", "task", "-p"]).unwrap().task, None);
        assert_eq!(parse(&["--model"]).unwrap().wanted, None);
        assert_eq!(parse(&["--effort"]).unwrap().effort, None);
    }

    #[test]
    fn first_exit_wins_and_the_private_check_runs_last() {
        assert_eq!(parse(&["--private", "-r", "--version", "--allow"]), Err(Early::Version));
        assert_eq!(parse(&["-c", "--incognito", "-h", "--version"]), Err(Early::Help(0)));
        assert_eq!(parse(&["--unknown", "--version"]), Err(Early::Help(1)));
        assert_eq!(parse(&[""]), Err(Early::Help(1)));
        for resume in ["-c", "-r", "--continue", "--resume"] {
            assert!(matches!(parse(&["--private", resume]), Err(Early::Error(_))));
        }
        assert!(matches!(parse(&["--allow"]), Err(Early::Error(_))));
        assert!(matches!(parse(&["--allow", "Cargo.toml", "--help"]), Err(Early::Error(_))));
        assert_eq!(parse(&["--extract", "id", "--help"]), Err(Early::Error("Missing argument to --extract".into())));
        assert_eq!(parse(&["--iterations", "--compare", "a", "b", "--version"]),
            Err(Early::Error("Choose one recovery operation".into())));
        assert_eq!(parse(&["--protect", "--only", "a", "--extract", "id", "dir", "--help"]), Err(Early::Help(0)));
    }
}

struct Resources {
    born: Instant,
    looks: Vec<PathBuf>,
    trouble: Vec<String>,
}

fn resources() -> Resources {
    let born = Instant::now();
    let looks: Vec<PathBuf> = std::env::var_os("ZARYA_LUA").map(|dirs| std::env::split_paths(&dirs).collect()).unwrap_or_else(|| {
        let beside = std::env::current_exe().ok().and_then(|p| Some(p.parent()?.join("lua")));
        // Only development builds can fall back to the original source tree.
        #[allow(unexpected_cfgs)] // Set by tools/windows_bundle.py outside Cargo's default build.
        let ours = if cfg!(zarya_portable) {
            beside.expect("Cannot locate installed Lua resources")
        } else {
            beside.filter(|p| p.is_dir()).unwrap_or_else(|| PathBuf::from(concat!(env!("CARGO_MANIFEST_DIR"), "/lua")))
        };
        let own = state::home().join("lua");
        vec![ours, own]
    });
    let trouble = tr::open(looks.iter().filter_map(|dir| Some(dir.parent()?.to_path_buf())).collect()).into_iter().collect();
    Resources { born, looks, trouble }
}

fn start() -> i32 {
    let loaded = resources();
    #[cfg(feature = "blood")]
    use blood_args::argument as decide;
    #[cfg(not(feature = "blood"))]
    use rust_arg as decide;
    let mut safety = protection::Options::default();
    let launch = match parse_args(
        std::env::args().skip(1), std::env::var("ZARYA_MODEL").ok(), std::env::var("ZARYA_EFFORT").ok(), &mut safety, decide,
    ) {
        Ok(launch) => launch,
        Err(Early::Help(code)) => { println!("{}", tr::word(HELP.trim_end())); return code; }
        Err(Early::Version) => { println!("zarya {}", env!("CARGO_PKG_VERSION")); return 0; }
        Err(Early::Error(reason)) => { eprintln!("{reason}"); return 1; }
    };
    run(loaded, launch, safety)
}

// The native Blood client may keep the prepared task across ABI calls.
// Finish the private server and dispose of empty chat folders on either path.
#[derive(Default)]
struct Cleanup {
    chat_folder: Option<PathBuf>,
    private: Option<(Vec<server::Model>, PathBuf)>,
}

impl Cleanup {
    fn finish(&mut self, mut code: i32) -> i32 {
        if let Some((models, secret)) = self.private.take() {
            let forgotten = models.is_empty() || server::forget(&models);
            let _ = std::fs::remove_dir_all(&secret);
            if !forgotten {
                eprintln!("{}", tr!("The private server did not confirm shutdown"));
                code = 1;
            }
        }
        if let Some(dir) = self.chat_folder.take() {
            // Remove the chat and its parent only if empty.
            let _ = std::fs::remove_dir(&dir).and_then(|_| std::fs::remove_dir(dir.parent().unwrap_or(&dir)));
        }
        code
    }
}

fn run(loaded: Resources, launch: Launch, safety: protection::Options) -> i32 {
    let mut cleanup = Cleanup::default();
    let code = match prepare(loaded, launch, safety, &mut cleanup) {
        Ok(task) => head::run(task),
        Err(code) => code,
    };
    cleanup.finish(code)
}

// A prepared task belongs to the caller. Interactive and recovery operations
// complete here and return their final process status instead.
fn prepare(loaded: Resources, launch: Launch, safety: protection::Options, cleanup: &mut Cleanup) -> Result<head::Task, i32> {
    let Resources { born, looks, mut trouble } = loaded;
    let Launch { flags, task, wanted, effort, mut more } = launch;
    let Flags { events, mut chat, last, pick, private_chat: private, unload, trust_project, .. } = flags;
    let secret = std::env::temp_dir().join(format!("zarya-private-{}", std::process::id()));
    if private {
        // Protection may create a journal before model or terminal setup
        // fails. Own the directory first; never adopt a stale PID's data.
        if let Err(error) = std::fs::create_dir(&secret) {
            eprintln!("{}", tr!("Cannot create a private folder: {}", error));
            return Err(1);
        }
        // Only a headless task hands its models to Cleanup. The terminal
        // handles server shutdown itself, including on window close.
        cleanup.private = Some((Vec::new(), secret.clone()));
        state::hide(&secret);
    }
    if !looks.iter().any(|dir| dir.is_dir()) {
        eprintln!("{}", tr!("The folder with the tools is missing: {}", looks.first().map(|dir| dir.display().to_string()).unwrap_or_default()));
        return Err(1);
    }
    let ext = ext::Ext::new(looks.clone()).expect("core.lua");
    let mut cwd = wall::real(&std::env::current_dir().unwrap_or_default());
    let whole = !chat && wall::never(&cwd);
    chat |= whole;
    if chat {
        let home = std::env::home_dir().unwrap_or_default();
        let papers = Some(home.join("Documents")).filter(|dir| dir.is_dir()).unwrap_or(home);
        let mut name = ext.date("%Y-%m-%d %H-%M");
        if private {
            name.push_str(&format!(" - {}", std::process::id()));
        }
        cwd = papers.join("Zarya").join(name);
    }
    let sessions = state::sessions(Some(&cwd).filter(|_| !chat).map(PathBuf::as_path));
    let resume = if last { talk::list(&sessions).into_iter().next().map(|(path, _)| path) } else { None };
    if chat {
        // A chat goes on in the folder it had.
        cwd = resume.as_ref().and_then(|path| talk::folder(path)).unwrap_or(cwd);
        cleanup.chat_folder = Some(cwd.clone());
    }
    if !(private && chat) {
        more.extend(state::folders(&cwd).into_iter().filter(|dir| !wall::never(dir)));
    }
    // PSEC needs an existing directory to exclude grants from child processes.
    if !private { let _ = std::fs::create_dir_all(state::home().join("network")); }
    let mut access = wall::Access::new(&cwd, &more, &looks, Some(state::home().join("cache")).filter(|_| !private), task.is_none());
    let protection = match safety.prepare(&cwd, &mut access, private.then_some(&secret), chat, task.is_some() || unload || last || pick) {
        Ok(protection::Mode::Run(value)) => value,
        Ok(protection::Mode::Reported(value)) => { println!("{value}"); return Err(0); }
        Err(reason) => { eprintln!("{reason}"); return Err(1); }
    };
    ext.tell("attended", task.is_none());
    ext.tell("protected", protection.is_some());
    ext.tell("private", private);
    ext.tell("system", std::env::consts::OS);
    #[cfg(target_os = "macos")]
    ext.tell("scratch", access.temp().display().to_string());
    ext.tell("chat", chat);
    ext.tell("trust_project", trust_project && !chat);
    ext.tell("folders", access.list());
    ext.tell("granted", access.list());
    ext.guard(&access, &cwd);
    ext.tell("version", env!("CARGO_PKG_VERSION"));
    ext.tell("folder", cwd.display().to_string());
    ext.guides();
    ext.tell("anywhere", more.iter().any(|dir| dir.parent().is_none()));
    let mut ext = ext;
    trouble.extend(ext.sync().into_iter().map(|(text, _)| text));
    let limit = std::env::var("ZARYA_CONTEXT").ok().and_then(|n| n.parse().ok());
    let mut models = server::models(ext.servers());
    if let Ok(address) = std::env::var("ZARYA_URL") {
        // Somebody else takes care of this one.
        if unload {
            eprintln!("{}", tr!("ZARYA_URL is set. Stop the external server where you started it."));
            return Err(1);
        }
        if private {
            eprintln!("{}", tr!("ZARYA_URL is set. Private mode disables local history only. The external server controls its cache and logs."));
        }
        let id = wanted.clone().unwrap_or("muse-sm86".into());
        let Some(address) = external_endpoint(&address) else {
            eprintln!("{}", tr!("Use a local HTTP endpoint such as http://127.0.0.1:18089/v1 for ZARYA_URL. TLS and credentials are unsupported."));
            return Err(1);
        };
        models = vec![server::Model { name: id.clone(), names: vec![id.clone()], id, efforts: Vec::new(), effort: "xhigh".into(), limit: limit.unwrap_or(262_144), address, more: String::new(), quick: std::env::var("ZARYA_QUICK").ok(), server: None }];
    }
    if models.is_empty() {
        eprintln!("{}", tr!("No model configured. Set ZARYA_URL to a running local server, for example http://127.0.0.1:18089/v1, or configure a managed installation."));
        return Err(1);
    }
    if unload {
        return Err(match server::clear(&models, None) {
            Ok(()) => {
                println!("{}", tr!("The model is unloaded."));
                0
            }
            Err(why) => {
                eprintln!("{why}");
                1
            }
        });
    }
    let last_used = state::setting("model");
    let found = match &wanted {
        Some(name) => server::find(&models, name),
        None => last_used.as_str().and_then(|name| server::find(&models, name)).or(models.first()),
    };
    let Some(mut model) = found.cloned() else {
        eprintln!("{}", tr!("There is no such model. There are: {}", models.iter().map(|m| &m.names[0][..]).collect::<Vec<_>>().join(", ")));
        return Err(1);
    };
    if let Some(effort) = effort {
        if !model.efforts.is_empty() && !model.efforts.contains(&effort) {
            eprintln!("{}", tr!("{} can think like this: {}", model.name, model.efforts.join(", ")));
            return Err(1);
        }
        // Whichever it will be in the end.
        models.iter_mut().chain([&mut model]).filter(|m| m.efforts.is_empty() || m.efforts.contains(&effort)).for_each(|m| m.effort = effort.clone());
    }
    let mut any = wanted.is_none();
    if task.is_some() && std::mem::take(&mut any) {
        // The first text for the model names it already. With a screen there is time to find out.
        model = server::loaded(&model, &models).unwrap_or(model);
    }
    ext.uses(&model);
    let patient = task.is_some() && model.server.is_none();
    let session = task.as_ref().filter(|_| !private).map(|_| sessions.join(ext.date("%Y-%m-%d %H-%M-%S.jsonl")));
    let setup = agent::Setup { model, models, any, limit, session, cwd, access, snaps: None, attended: task.is_none(), patient, protection };
    if whole && task.is_none() {
        trouble.push(tr!("This whole folder cannot be opened: other programs keep their settings and keys in it. This is just a chat"));
    }

    if let Some(mut task) = task {
        for text in trouble {
            eprintln!("{text}");
        }
        if task == "-" {
            task.clear();
            let _ = std::io::stdin().read_to_string(&mut task);
        }
        if let Some((models, _)) = &mut cleanup.private {
            models.clone_from(&setup.models);
        }
        return Ok(head::Task { setup, ext, task, events, resume });
    }
    #[cfg(windows)]
    return Err(app::run(setup, ext, looks, trouble, born, app::Start { sessions: Some(sessions).filter(|_| !private), resume, pick, chat }));
    #[cfg(unix)]
    {
        let _ = (born, trouble, resume, pick, private);
        println!("{}", tr::word(HELP.trim_end()));
        Err(1)
    }
}
