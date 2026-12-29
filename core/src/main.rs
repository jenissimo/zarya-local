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

use std::io::Read;
use std::path::{Path, PathBuf};
use std::time::Instant;

const HELP: &str = "zarya                  open a chat in this folder
  -c, --continue       go on with the last conversation
  -r, --resume         choose one of the earlier conversations
  --private            skip local chat history and isolate the managed server
  --protect            keep bounded project iterations and verify changes
  --trust-project      load instructions in this project for this session
  --host-checkpoints   require host confirmation in an isolated Docker run
  --iterations         list this project's local recovery points as JSON
  --extract ID DIR     extract an iteration into a NEW allowed directory
  --only PATH          select a relative file for --extract, can be repeated
  --compare BEFORE AFTER   compare two iterations with the current files
  --model NAME         which model, otherwise the one that is in memory
  --effort HOW         how long it thinks
  --stop               unload the model and free the card
zarya -p \"task\"        do the task without a screen and print the answer, - reads it from stdin
  --chat               just talk, without a project
  --allow FOLDER       the agent can change files in this folder too, can be repeated
  --json               print everything that happens, one event per line
  --version            the version";

fn main() {
    let mut empty = None;
    let code = start(&mut empty);
    if let Some(dir) = empty {
        // Only goes if the chat has left nothing in it, and the folder above only if there are no other chats.
        let _ = std::fs::remove_dir(&dir).and_then(|_| std::fs::remove_dir(dir.parent().unwrap_or(&dir)));
    }
    std::process::exit(code);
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

fn start(chat_folder: &mut Option<PathBuf>) -> i32 {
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
    let mut trouble: Vec<String> = tr::open(looks.iter().filter_map(|dir| Some(dir.parent()?.to_path_buf())).collect()).into_iter().collect();
    let (mut task, mut events, mut chat, mut more) = (None, false, false, Vec::new());
    let (mut last, mut pick, mut private, mut unload) = (false, false, false, false);
    let mut trust_project = false;
    let mut safety = protection::Options::default();
    let (mut wanted, mut effort) = (std::env::var("ZARYA_MODEL").ok(), std::env::var("ZARYA_EFFORT").ok());
    let mut args = std::env::args().skip(1);
    while let Some(arg) = args.next() {
        match &arg[..] {
            "-p" => task = args.next(),
            "--core" => {} // Compatibility with the old launcher.
            "--json" => events = true,
            "--chat" => chat = true,
            "--trust-project" => trust_project = true,
            "-c" | "--continue" => last = true,
            "-r" | "--resume" => pick = true,
            "--private" | "--incognito" => private = true,
            "--protect" | "--host-checkpoints" | "--iterations" | "--extract" | "--only" | "--compare" => {
                if let Err(reason) = safety.parse(&arg, &mut args) {
                    eprintln!("{reason}");
                    return 1;
                }
            }
            "--model" | "-m" => wanted = args.next(),
            "--effort" => effort = args.next(),
            "--stop" | "--unload" => unload = true,
            "--allow" => match args.next().map(|dir| wall::real(Path::new(&dir))) {
                Some(dir) if dir.is_dir() && !wall::never(&dir) => more.push(dir),
                dir => {
                    eprintln!("{}", tr!("This folder cannot be opened for the agent: {}", dir.unwrap_or_default().display()));
                    return 1;
                }
            },
            // For a container, which is a fence of its own. The files of the benchmarks lie anywhere in it.
            #[cfg(unix)]
            "--anywhere" => more.push("/".into()),
            "--version" => {
                println!("zarya {}", env!("CARGO_PKG_VERSION"));
                return 0;
            }
            _ => {
                println!("{}", tr::word(HELP));
                return (arg != "--help" && arg != "-h") as i32;
            }
        }
    }
    if private && (last || pick) {
        eprintln!("{}", tr!("A private chat cannot resume a saved conversation"));
        return 1;
    }
    let secret = std::env::temp_dir().join(format!("zarya-private-{}", std::process::id()));
    if private {
        state::hide(&secret);
    }
    if !looks.iter().any(|dir| dir.is_dir()) {
        eprintln!("{}", tr!("The folder with the tools is missing: {}", looks.first().map(|dir| dir.display().to_string()).unwrap_or_default()));
        return 1;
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
        *chat_folder = Some(cwd.clone());
    }
    if !(private && chat) {
        more.extend(state::folders(&cwd).into_iter().filter(|dir| !wall::never(dir)));
    }
    // PSEC needs an existing directory to exclude grants from child processes.
    if !private { let _ = std::fs::create_dir_all(state::home().join("network")); }
    let mut access = wall::Access::new(&cwd, &more, &looks, Some(state::home().join("cache")).filter(|_| !private), task.is_none());
    let protection = match safety.prepare(&cwd, &mut access, private.then_some(&secret), chat, task.is_some() || unload || last || pick) {
        Ok(protection::Mode::Run(value)) => value,
        Ok(protection::Mode::Reported(value)) => { println!("{value}"); return 0; }
        Err(reason) => { eprintln!("{reason}"); return 1; }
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
            return 1;
        }
        if private {
            eprintln!("{}", tr!("ZARYA_URL is set. Private mode disables local history only. The external server controls its cache and logs."));
        }
        let id = wanted.clone().unwrap_or("muse-sm86".into());
        let Some(address) = external_endpoint(&address) else {
            eprintln!("{}", tr!("Use a local HTTP endpoint such as http://127.0.0.1:18089/v1 for ZARYA_URL. TLS and credentials are unsupported."));
            return 1;
        };
        models = vec![server::Model { name: id.clone(), names: vec![id.clone()], id, efforts: Vec::new(), effort: "xhigh".into(), limit: limit.unwrap_or(262_144), address, more: String::new(), quick: std::env::var("ZARYA_QUICK").ok(), server: None }];
    }
    if models.is_empty() {
        eprintln!("{}", tr!("No model configured. Set ZARYA_URL to a running local server, for example http://127.0.0.1:18089/v1, or configure a managed installation."));
        return 1;
    }
    if unload {
        return match server::clear(&models, None) {
            Ok(()) => {
                println!("{}", tr!("The model is unloaded."));
                0
            }
            Err(why) => {
                eprintln!("{why}");
                1
            }
        };
    }
    let last_used = state::setting("model");
    let found = match &wanted {
        Some(name) => server::find(&models, name),
        None => last_used.as_str().and_then(|name| server::find(&models, name)).or(models.first()),
    };
    let Some(mut model) = found.cloned() else {
        eprintln!("{}", tr!("There is no such model. There are: {}", models.iter().map(|m| &m.names[0][..]).collect::<Vec<_>>().join(", ")));
        return 1;
    };
    if let Some(effort) = effort {
        if !model.efforts.is_empty() && !model.efforts.contains(&effort) {
            eprintln!("{}", tr!("{} can think like this: {}", model.name, model.efforts.join(", ")));
            return 1;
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
        let servers = private.then(|| setup.models.clone());
        let code = head::run(setup, ext, task, events, resume);
        if let Some(models) = servers {
            let forgotten = server::forget(&models);
            let _ = std::fs::remove_dir_all(&secret);
            if !forgotten {
                eprintln!("{}", tr!("The private server did not confirm shutdown"));
                return 1;
            }
        }
        return code;
    }
    #[cfg(windows)]
    return app::run(setup, ext, looks, trouble, born, app::Start { sessions: Some(sessions).filter(|_| !private), resume, pick, chat });
    #[cfg(unix)]
    {
        let _ = (born, trouble, resume, pick, private);
        println!("{}", tr::word(HELP));
        1
    }
}
