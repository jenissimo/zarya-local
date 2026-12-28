//! Private and public Muse use the same card, but never the same resident process.
use super::{Card, Load, Model, PATIENCE, clear, health, proc, state, words};
use serde_json::Value;
use std::fs::{File, OpenOptions};
use std::net::{SocketAddrV4, TcpStream};
use std::os::windows::fs::OpenOptionsExt;
use std::path::Path;
use std::sync::Mutex;
use std::time::{Duration, Instant};

// Keep the kill-on-close job until this private client exits, including on Ctrl+C.
static PRIVATE: Mutex<Option<proc::Child>> = Mutex::new(None);

struct Running {
    launcher: u32,
    owner: Option<u32>,
    active: bool,
    room: u64,
}

fn owner() -> Option<u32> {
    state::private().then(std::process::id)
}

fn busy() -> String {
    tr!("QEngine is in use. Wait for the other window to finish")
}

fn foreign(model: &Model) -> String {
    tr!("Cannot verify the QEngine process on {}. It was left alone", model.host())
}

fn backend(model: &Model) -> &Value {
    model.server.as_deref().unwrap()
}

fn pid(file: &str) -> Option<u32> {
    std::fs::read_to_string(file).ok()?.trim().parse().ok()
}

// The venv launcher owns the actual Python process. Never kill an arbitrary PID from /health.
fn identify(model: &Model, info: &Value) -> Option<Running> {
    let start = &backend(model)["start"];
    let stop = &backend(model)["stop"];
    let launcher = pid(start["pid"].as_str()?)?;
    let engine = u32::try_from(info["pid"].as_u64()?).ok()?;
    let owner = match info.get("private_owner")? {
        Value::Null => None,
        n => Some(u32::try_from(n.as_u64()?).ok()?),
    };
    let room = info["max_context"].as_u64()?;
    if !model.holds(info) || info["model"] != "muse-sm86" || info["vector"] != "muse-project"
        || room == 0 || info["launcher_pid"] != launcher || !proc::alive(engine)
        || start["pid"] != stop["pid"] || !proc::is_program(launcher, Path::new(start["program"].as_str()?))
    {
        return None;
    }
    Some(Running { launcher, owner, active: info["active"].as_u64()? != 0, room })
}

fn running(model: &Model) -> Result<Option<Running>, String> {
    let host: SocketAddrV4 = model.host().parse().map_err(|_| foreign(model))?;
    if !host.ip().is_loopback() {
        return Err(foreign(model));
    }
    let info = match health(model) {
        Some(info) => info,
        // A server can come online during the probe. Retry if the port is now open.
        None if TcpStream::connect_timeout(&host.into(), Duration::from_millis(80)).is_ok() =>
            health(model).ok_or_else(|| foreign(model))?,
        None => return Ok(None),
    };
    let running = identify(model, &info).ok_or_else(|| foreign(model))?;
    if running.owner.is_some() && running.owner != owner() {
        return Err(tr!("QEngine belongs to another private chat"));
    }
    if !matches!(info["status"].as_str(), Some("ok" | "degraded")) || info["loaded"] != true {
        return Err(busy());
    }
    Ok(Some(running))
}

// Windows file sharing makes a crashed client release its lease without stale lock files.
// Launch and unload are exclusive. Holds during requests can coexist across terminals.
fn gate(model: &Model, shared: bool) -> Result<File, std::io::Error> {
    let pid = backend(model)["start"]["pid"].as_str().ok_or_else(|| std::io::Error::other("missing launcher PID file"))?;
    let file = Path::new(pid).with_extension("lock");
    OpenOptions::new().read(true).write(!shared).create(!shared).share_mode(if shared { 1 } else { 0 }).open(file)
}

impl Model {
    /// Keep this exact process available until the SSE stream closes, including folds and suggestions.
    pub(crate) fn lease(&self) -> Result<Option<File>, String> {
        if !self.managed() {
            return Ok(None);
        }
        // A second window might see /health just before the launcher drops its exclusive lock.
        let begun = Instant::now();
        let lease = loop {
            match gate(self, true) {
                Ok(file) => break file,
                Err(e) if e.raw_os_error() == Some(32) && begun.elapsed() < Duration::from_secs(2) =>
                    std::thread::sleep(Duration::from_millis(20)),
                Err(_) => return Err(busy()),
            }
        };
        if !running(self)?.is_some_and(|r| r.owner == owner()) {
            return Err(foreign(self));
        }
        Ok(Some(lease))
    }
}

fn stop(model: &Model, running: Running) -> Result<(), String> {
    if running.active {
        return Err(busy());
    }
    let inside = backend(model)["stop"]["inside"].as_str().ok_or_else(|| foreign(model))?;
    let private = PRIVATE.lock().unwrap().take_if(|child| child.id() == running.launcher);
    if let Some(child) = private {
        child.kill();
    } else if !proc::end(running.launcher, Path::new(inside)) {
        return Err(foreign(model));
    }
    let begun = Instant::now();
    while proc::alive(running.launcher) || health(model).is_some() {
        if begun.elapsed() > Duration::from_secs(15) {
            return Err(tr!("{} has not stopped", model.name));
        }
        std::thread::sleep(Duration::from_millis(100));
    }
    if let Some(file) = backend(model)["start"]["pid"].as_str().filter(|file| pid(file) == Some(running.launcher)) {
        let _ = std::fs::remove_file(file);
    }
    Ok(())
}

pub(super) fn unload(model: &Model) -> Result<(), String> {
    let _lock = gate(model, false).map_err(|_| busy())?;
    if let Some(current) = running(model)? {
        stop(model, current)?;
    }
    Ok(())
}

/// A private process watches its parent too, for crashes and sudden console closes.
pub(super) fn forget(model: &Model) -> bool {
    if PRIVATE.lock().unwrap().is_none() {
        return true;
    }
    let Ok(_lock) = gate(model, false) else { return false };
    match running(model) {
        Ok(Some(current)) if current.owner == owner() => stop(model, current).is_ok(),
        Ok(_) => true,
        Err(_) => false,
    }
}

pub(super) fn ready(model: &Model, all: &[Model], go: &dyn Fn() -> bool, tell: &dyn Fn(Load)) -> Result<u64, String> {
    let existing = running(model)?;
    if let Some(current) = existing.as_ref() {
        if current.owner == owner() {
            return Ok(current.room);
        }
        if current.active {
            return Err(busy());
        }
    }
    if let Some(mark) = words(&backend(model)["unless"]).into_iter().find(|path| Path::new(path).exists()) {
        return Err(tr!("Loading of models is paused: {}", mark));
    }
    let card = Card::open();
    let mut load = Load { name: model.name.clone(), unload: existing.is_some(), since: Instant::now(),
        usual: state::usual(&model.names[0]), card: card.memory() };
    tell(load.clone());
    clear(all, Some(model))?;
    let mut lock = None;
    let mut child: Option<proc::Child> = None;
    while go() {
        if load.since.elapsed() > PATIENCE {
            return Err(tr!("{} has been loading for more than {} minutes", model.name, PATIENCE.as_secs() / 60));
        }
        if lock.is_none() {
            match gate(model, false) {
                Ok(file) => lock = Some(file),
                Err(e) if e.raw_os_error() == Some(32) => {
                    // Another window owns the load or is using the model.
                    if let Some(current) = running(model)? {
                        return if current.owner == owner() { Ok(current.room) } else { Err(busy()) };
                    }
                    std::thread::sleep(Duration::from_millis(150));
                    continue;
                }
                Err(e) => return Err(tr!("{} does not start: {}", model.name, e)),
            }
        }
        if let Some(current) = running(model)? {
            if current.owner == owner() {
                if let Some(child) = child.take() {
                    if child.id() != current.launcher {
                        return Err(foreign(model));
                    }
                    if state::private() {
                        *PRIVATE.lock().unwrap() = Some(child);
                    } else {
                        child.release();
                        state::took(&model.names[0], load.since.elapsed().as_secs_f64());
                    }
                }
                return Ok(current.room);
            }
            if child.is_some() {
                return Err(foreign(model));
            }
            stop(model, current)?;
        }
        if let Some(child) = child.as_ref() {
            if child.wait(Duration::ZERO).is_some() {
                return Err(model.last_words());
            }
        } else if go() {
            child = Some(model.start()?);
            load.unload = false;
        }
        load.card = card.memory();
        tell(load.clone());
        std::thread::sleep(Duration::from_millis(150));
    }
    // Dropping the guarded job before release kills an incomplete launch and its entire tree.
    Err(String::new())
}
