//! The servers of the models, as the extensions describe them (lua/servers.lua): which one is up, how to start and stop it.
use crate::{model, proc, state};
use serde_json::Value;
use std::path::Path;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

#[cfg(windows)]
#[path = "qengine.rs"]
mod qengine;

const PATIENCE: Duration = Duration::from_secs(600);

/// Started by us for a wish that has changed since. It does not answer yet, so nobody else can see it.
static EARLY: Mutex<Option<(Model, proc::Child)>> = Mutex::new(None);

#[derive(Clone)]
pub struct Model {
    pub id: String,
    pub name: String,
    /// What the user may call it. The first one is how we remember it.
    pub names: Vec<String>,
    pub efforts: Vec<String>,
    pub effort: String,
    /// Tokens the server has room for.
    pub limit: u64,
    /// Like `localhost:8080/v1`.
    pub address: String,
    /// More fields for every request, as JSON after a comma.
    pub more: String,
    /// The same for an answer without thinking that leaves the memory of the server as it is. Nothing means it cannot.
    pub quick: Option<String>,
    /// Nothing means that somebody else starts and stops it.
    pub server: Option<Arc<Value>>,
}

/// A model on its way into the memory of the card.
#[derive(Clone)]
pub struct Load {
    pub name: String,
    pub unload: bool,
    pub since: Instant,
    /// Seconds it took the last time.
    pub usual: f64,
    /// Used and whole memory of the card in bytes.
    pub card: Option<(u64, u64)>,
}

fn words(value: &Value) -> Vec<String> {
    value.as_array().into_iter().flatten().map(|word| word.as_str().map_or_else(|| word.to_string(), String::from)).collect()
}

/// All models of all servers. The effort is the one that the user has chosen last.
pub fn models(servers: Vec<Value>) -> Vec<Model> {
    let chosen = state::setting("effort");
    let of = |server: Arc<Value>| -> Vec<Model> {
        let all = server["models"].as_array().into_iter().flatten();
        all.map(|m| {
            let text = |name: &str| m[name].as_str().map(String::from);
            let id = text("id").unwrap_or_default();
            let mut names = words(&m["names"]);
            if names.is_empty() {
                names.push(id.clone());
            }
            let efforts = words(&m["efforts"]);
            let fields = |name: &str| m[name].as_object().map(|all| all.iter().map(|(name, value)| format!(",{}:{value}", Value::from(&name[..]))).collect::<String>());
            let kept = chosen[&names[0]].as_str().map(String::from).filter(|effort| efforts.contains(effort));
            let mut more = fields("more").unwrap_or_default();
            if state::private() && server["managed"] == "qengine" {
                more.push_str(&format!(",\"zarya_owner\":{}", std::process::id()));
            }
            Model {
                name: text("name").unwrap_or(id.clone()),
                effort: kept.or(text("effort")).unwrap_or("high".into()),
                limit: m["context"].as_f64().unwrap_or(32768.0) as u64,
                address: server["address"].as_str().unwrap_or_default().trim_start_matches("http://").trim_end_matches('/').into(),
                more,
                quick: fields("quick"),
                server: Some(server.clone()),
                id,
                names,
                efforts,
            }
        })
        .collect()
    };
    servers.into_iter().map(Arc::new).flat_map(of).collect()
}

pub fn find<'a>(models: &'a [Model], name: &str) -> Option<&'a Model> {
    let name = name.to_lowercase();
    models.iter().find(|m| m.id == name || m.name.to_lowercase() == name || m.names.contains(&name))
}

/// What the server says about itself. Nothing means that nobody is there.
fn health(model: &Model) -> Option<Value> {
    let route = model.server.as_ref()?["health"].as_str().unwrap_or("health");
    model::call(model.host(), route, None, Duration::from_secs(3))
}
fn up(info: &Value) -> bool {
    info["loaded"].as_bool().unwrap_or(true)
}

impl Model {
    fn managed(&self) -> bool {
        self.server.as_ref().is_some_and(|s| s["managed"] == "qengine")
    }

    fn host(&self) -> &str {
        self.address.split('/').next().unwrap_or_default()
    }

    fn beside(&self, other: &Model) -> bool {
        matches!((&self.server, &other.server), (Some(a), Some(b)) if Arc::ptr_eq(a, b) || a == b)
    }

    /// Is this the server of the model?
    fn holds(&self, info: &Value) -> bool {
        if self.managed() && (info["zarya_backend"] != "qengine" || !info["model"].is_string()) {
            return false;
        }
        let Some(id) = info["model"].as_str() else { return true };
        self.server.iter().flat_map(|server| server["models"].as_array()).flatten().any(|m| m["id"] == id)
    }

    fn stop(&self) -> Result<(), String> {
        let how = &self.server.as_ref().map(|server| server["stop"].clone()).unwrap_or_default();
        if let Some(route) = how["post"].as_str() {
            // It may be gone before the answer gets through.
            model::call(self.host(), route, Some("{}"), Duration::from_secs(30));
        } else if let (Some(file), Some(inside)) = (how["pid"].as_str(), how["inside"].as_str()) {
            let pid = std::fs::read_to_string(file).ok().and_then(|text| text.trim().parse().ok()).unwrap_or(0);
            if !proc::end(pid, Path::new(inside)) {
                return Err(tr!("{} was not started by Zarya, stop it where you started it", self.name));
            }
        } else {
            return Err(tr!("Nobody has said how to stop {}", self.name));
        }
        let begun = Instant::now();
        while health(self).is_some() {
            if begun.elapsed() > Duration::from_secs(15) {
                return Err(tr!("{} has not stopped", self.name));
            }
            std::thread::sleep(Duration::from_millis(100));
        }
        Ok(())
    }

    fn start(&self) -> Result<proc::Child, String> {
        let server = self.server.as_ref().ok_or("")?;
        if let Some(gone) = words(&server["needs"]).into_iter().find(|path| !Path::new(path).exists()) {
            return Err(tr!("{} is missing. {}", gone, server["hint"].as_str().unwrap_or_default()));
        }
        let how = &server["start"];
        let Some(program) = how["program"].as_str() else {
            return Err(tr!("{} is not running, and nobody has said how to start it", self.name));
        };
        let go = || -> std::io::Result<proc::Child> {
            if let Some(path) = how["file"]["path"].as_str() {
                std::fs::write(path, format!("{:#}", how["file"]["json"]))?;
            }
            let log = if self.managed() && state::private() {
                std::fs::File::options().write(true).open("NUL")?
            } else {
                std::fs::File::create(how["log"].as_str().map_or(std::env::temp_dir().join("zarya-model.log"), Into::into))?
            };
            let vars: Vec<(&str, &str)> = how["env"].as_object().into_iter().flatten().filter_map(|(name, value)| Some((&name[..], value.as_str()?))).collect();
            let mut args = words(&how["args"]);
            let cwd = Path::new(how["cwd"].as_str().unwrap_or("."));
            if self.managed() {
                let file = how["pid"].as_str().ok_or_else(|| std::io::Error::other("missing launcher PID file"))?;
                args.extend(["--launcher-pid-file".into(), file.into()]);
                if state::private() {
                    args.extend(["--private-owner".into(), std::process::id().to_string()]);
                }
                #[cfg(windows)]
                return proc::Child::guarded(Path::new(program), &args.iter().map(String::as_str).collect::<Vec<_>>(), cwd, &vars, log);
                #[cfg(unix)]
                return Err(std::io::Error::other("Local managed QEngine requires Windows"));
            }
            let child = proc::Child::detach(Path::new(program), &args.iter().map(String::as_str).collect::<Vec<_>>(), cwd, &vars, log)?;
            self.note(&child);
            Ok(child)
        };
        go().map_err(|why| tr!("{} does not start: {}", self.name, why))
    }

    fn end(&self, child: &proc::Child) {
        let program = self.server.as_ref().and_then(|server| server["start"]["program"].as_str().map(String::from)).unwrap_or_default();
        proc::end(child.id(), Path::new(&program).parent().unwrap_or(Path::new("")));
        child.wait(Duration::from_secs(10));
    }

    fn note(&self, child: &proc::Child) {
        if let Some(path) = self.server.as_ref().and_then(|server| server["start"]["pid"].as_str()) {
            let _ = std::fs::write(path, child.id().to_string());
        }
    }

    /// The last lines of its log, if it did not even come up.
    fn last_words(&self) -> String {
        if self.managed() && state::private() {
            return tr!("The private server did not start. Its output was not logged");
        }
        let path = self.server.as_ref().and_then(|server| server["start"]["log"].as_str().map(String::from)).unwrap_or_default();
        let text = std::fs::read(path).map(|text| String::from_utf8_lossy(&text).into_owned()).unwrap_or_default();
        let lines: Vec<&str> = text.lines().filter(|line| !line.trim().is_empty()).collect();
        tr!("{} has not started:\n{}", self.name, lines[lines.len().saturating_sub(6)..].join("\n"))
    }

}

/// Lets the server that is up drop the last conversation from its memory. False if it may still be there.
pub fn forget(all: &[Model]) -> bool {
    #[cfg(windows)]
    if state::private() && let Some(model) = all.iter().find(|m| m.managed())
        && !qengine::forget(model) {
        return false;
    }
    let first = |i: usize| !all[..i].iter().any(|m| m.beside(&all[i]));
    let Some(model) = (0..all.len()).filter(|i| first(*i)).map(|i| &all[i]).find(|m| !m.managed() && health(m).is_some_and(|info| m.holds(&info) && up(&info))) else { return true };
    let route = model.server.as_ref().and_then(|server| server["forget"].as_str().map(String::from));
    route.and_then(|route| model::call(model.host(), &route, Some("{}"), Duration::from_secs(10))).is_some_and(|info| info["error"].is_null())
}

/// The model that is in memory already, if it is another one of ours.
pub fn loaded(model: &Model, all: &[Model]) -> Option<Model> {
    if model.managed() {
        return None; // Both profiles share the same resident weights.
    }
    let info = health(model).filter(|info| !model.holds(info))?;
    all.iter().find(|other| info["model"] == other.id[..]).cloned()
}

/// Stops all servers but the one of `keep`: the card has room for one.
pub fn clear(all: &[Model], keep: Option<&Model>) -> Result<(), String> {
    if let Some((model, child)) = EARLY.lock().unwrap().take_if(|(model, _)| !keep.is_some_and(|keep| keep.beside(model))) {
        model.end(&child);
    }
    let mut seen: Vec<(&str, Option<Value>)> = Vec::new();
    for model in all.iter().filter(|m| m.server.is_some() && !keep.is_some_and(|keep| keep.beside(m))) {
        if !seen.iter().any(|(host, _)| *host == model.host()) {
            #[cfg(windows)]
            if model.managed() {
                qengine::unload(model)?;
                seen.push((model.host(), None));
                continue;
            }
            seen.push((model.host(), health(model)));
        }
        let at = seen.iter().position(|(host, _)| *host == model.host()).unwrap();
        // Without a name in its answer nobody knows whose it is.
        if seen[at].1.as_ref().is_some_and(|info| info["model"].is_string() && model.holds(info)) {
            model.stop()?;
            seen[at].1 = None;
        }
    }
    Ok(())
}

/// Returns the room of the model in tokens as soon as it can be asked. `go` turns false when nobody wants it any more.
pub fn ready(model: &Model, all: &[Model], go: &dyn Fn() -> bool, tell: &dyn Fn(Load)) -> Result<u64, String> {
    let Some(server) = &model.server else { return Ok(model.limit) };
    #[cfg(windows)]
    if model.managed() {
        return qengine::ready(model, all, go, tell);
    }
    let room = |info: &Value| info["max_context"].as_u64().unwrap_or(model.limit);
    let mut info = health(model);
    if let Some(info) = info.as_ref().filter(|info| model.holds(info) && up(info)) {
        return Ok(room(info));
    }
    if let Some(mark) = words(&server["unless"]).into_iter().find(|path| Path::new(path).exists()) {
        return Err(tr!("Loading of models is paused: {}", mark));
    }
    let card = Card::open();
    let mut load = Load { name: model.name.clone(), unload: info.as_ref().is_some_and(|info| !model.holds(info)), since: Instant::now(), usual: state::usual(&model.names[0]), card: card.memory() };
    tell(load.clone());
    clear(all, Some(model))?;
    info = health(model);
    if let Some(id) = info.as_ref().filter(|info| !model.holds(info)).map(|info| info["model"].to_string()) {
        return Err(tr!("{} is taken by another model, {}. Stop it where you started it", model.host(), id));
    }
    load.unload = false;
    // Another window may be loading it already.
    let mut child = EARLY.lock().unwrap().take().map(|(_, child)| child).filter(|child| child.wait(Duration::ZERO).is_none());
    if child.is_none() && info.is_none() && go() {
        child = Some(model.start()?);
    }
    loop {
        if !go() {
            *EARLY.lock().unwrap() = child.map(|child| (model.clone(), child));
            return Err(String::new());
        }
        load.card = card.memory();
        tell(load.clone());
        info = health(model);
        if let Some(info) = info.as_ref().filter(|info| model.holds(info) && up(info)) {
            if let Some(child) = child.filter(|child| child.wait(Duration::ZERO).is_none()) {
                // If two were started at once, the slower one may have written its number over ours.
                model.note(&child);
                state::took(&model.names[0], load.since.elapsed().as_secs_f64());
            }
            return Ok(room(info));
        }
        if child.as_ref().is_none_or(|child| child.wait(Duration::ZERO).is_some()) {
            // Two windows at once: the port belongs to the faster one.
            if health(model).is_none() {
                return Err(model.last_words());
            }
            child = None;
        }
        if load.since.elapsed() > PATIENCE {
            return Err(tr!("{} has been loading for more than {} minutes", model.name, PATIENCE.as_secs() / 60));
        }
        std::thread::sleep(Duration::from_millis(150));
    }
}

/// The memory of NVIDIA cards, through the library of the driver. It is only loaded while a model is.
#[cfg(windows)]
struct Card(windows_sys::Win32::Foundation::HMODULE);
#[cfg(windows)]
impl Card {
    fn open() -> Card {
        use windows_sys::Win32::System::LibraryLoader::{LOAD_LIBRARY_SEARCH_SYSTEM32, LoadLibraryExA};
        unsafe {
            let library = LoadLibraryExA(c"nvml.dll".as_ptr().cast(), std::ptr::null_mut(), LOAD_LIBRARY_SEARCH_SYSTEM32);
            let card = Card(library);
            card.call(c"nvmlInit_v2", 0, std::ptr::null_mut());
            card
        }
    }
    /// All of them take up to two words and give back zero.
    unsafe fn call(&self, name: &std::ffi::CStr, a: usize, b: *mut std::ffi::c_void) -> bool {
        use windows_sys::Win32::System::LibraryLoader::GetProcAddress;
        if self.0.is_null() {
            return false;
        }
        unsafe {
            let Some(function) = GetProcAddress(self.0, name.as_ptr().cast()) else { return false };
            let function: unsafe extern "C" fn(usize, *mut std::ffi::c_void) -> i32 = std::mem::transmute(function);
            function(a, b) == 0
        }
    }
    fn memory(&self) -> Option<(u64, u64)> {
        let (mut count, mut used, mut whole) = (0u32, 0, 0);
        unsafe {
            if !self.call(c"nvmlDeviceGetCount_v2", (&raw mut count) as usize, std::ptr::null_mut()) {
                return None;
            }
            for i in 0..count as usize {
                let (mut device, mut memory) = (0usize, [0u64; 3]);
                if self.call(c"nvmlDeviceGetHandleByIndex_v2", i, (&raw mut device).cast()) && self.call(c"nvmlDeviceGetMemoryInfo", device, memory.as_mut_ptr().cast()) {
                    whole += memory[0];
                    used += memory[2];
                }
            }
        }
        (whole > 0).then_some((used, whole))
    }
}
#[cfg(windows)]
impl Drop for Card {
    fn drop(&mut self) {
        unsafe {
            self.call(c"nvmlShutdown", 0, std::ptr::null_mut());
            if !self.0.is_null() {
                windows_sys::Win32::Foundation::FreeLibrary(self.0);
            }
        }
    }
}
#[cfg(unix)]
struct Card;
#[cfg(unix)]
impl Card {
    fn open() -> Card {
        Card
    }
    fn memory(&self) -> Option<(u64, u64)> {
        None
    }
}
