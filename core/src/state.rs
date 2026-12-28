//! What Zarya remembers between two starts. Never kept in the project: a downloaded one must not bring its own permissions.
use serde_json::{Value, json};
use std::path::{Path, PathBuf};

pub fn home() -> PathBuf {
    std::env::var_os("ZARYA_HOME").map(PathBuf::from).unwrap_or_else(|| std::env::home_dir().unwrap_or_default().join(".zarya"))
}

static HIDDEN: std::sync::OnceLock<PathBuf> = std::sync::OnceLock::new();
/// Where the whole output of long commands goes.
pub fn scratch() -> PathBuf {
    let dir = HIDDEN.get().cloned().unwrap_or_else(|| std::env::temp_dir().join("zarya"));
    let _ = std::fs::create_dir_all(&dir);
    dir
}
/// A private chat takes a folder that goes away with it.
pub fn hide(dir: &Path) {
    let _ = HIDDEN.set(dir.into());
}
pub fn private() -> bool {
    HIDDEN.get().is_some()
}

fn load(name: &str) -> Value {
    if private() {
        if let Some(value) = LOCAL.lock().unwrap().get(name) {
            return value.clone();
        }
    }
    std::fs::read(home().join(name)).ok().and_then(|text| serde_json::from_slice(&text).ok()).unwrap_or(Value::Null)
}

static LOCAL: std::sync::Mutex<std::collections::BTreeMap<String, Value>> =
    std::sync::Mutex::new(std::collections::BTreeMap::new());

fn save(name: &str, value: &Value) -> std::io::Result<()> {
    if private() {
        LOCAL.lock().unwrap().insert(name.into(), value.clone());
        return Ok(());
    }
    std::fs::create_dir_all(home())?;
    // First beside it, so that a crash never leaves half a file.
    let (path, fresh) = (home().join(name), home().join(format!("{name}.{}", std::process::id())));
    std::fs::write(&fresh, format!("{value:#}\n"))?;
    std::fs::rename(fresh, path)
}

/// What the user has chosen: `model` is a name, `effort` has one for every model.
pub fn setting(name: &str) -> Value {
    load("settings.json")[name].take()
}
pub fn set(name: &str, value: Value) {
    change("settings.json", name, value);
}
/// How many seconds a model needs to load.
pub fn usual(model: &str) -> f64 {
    load("loads.json")[model].as_f64().unwrap_or(30.0)
}
pub fn took(model: &str, seconds: f64) {
    change("loads.json", model, json!((seconds * 10.0).round() / 10.0));
}
fn change(file: &str, name: &str, value: Value) {
    let mut all = load(file);
    if !all.is_object() {
        all = json!({});
    }
    all[name] = value;
    let _ = save(file, &all);
}

/// A name for what belongs to a folder, the same in every version of the program.
pub fn label(folder: &Path) -> String {
    let id = folder.to_string_lossy().to_lowercase().bytes().fold(0xcbf2_9ce4_8422_2325u64, |id, b| (id ^ b as u64).wrapping_mul(0x100_0000_01b3));
    let name: String = folder.file_name().unwrap_or_default().to_string_lossy().chars().filter(|c| c.is_alphanumeric()).take(24).collect();
    format!("{name}-{id:016x}")
}

/// Where the conversations of a project are. Chats without a project share one place.
pub fn sessions(project: Option<&Path>) -> PathBuf {
    home().join("sessions").join(project.map_or("chats".into(), label))
}

/// User-owned instructions are trusted. Project instructions require explicit
/// consent on each launch. Never walk into unrelated parent directories.
pub fn guides(project: &Path, trusted: bool) -> Vec<(String, String)> {
    const MOST: usize = 60_000;
    let mut dirs = vec![home()];
    if trusted && project != dirs[0] { dirs.push(project.to_path_buf()); }
    dirs.iter().filter_map(|dir| {
        let (path, data) = ["AGENTS.md", "CLAUDE.md"].iter().find_map(|name| {
            let path = dir.join(name);
            let meta = path.symlink_metadata().ok()?;
            if !meta.is_file() || meta.len() > 1024 * 1024 || crate::wall::real(&path).parent()? != crate::wall::real(dir) {
                return None;
            }
            Some((path.clone(), std::fs::read(path).ok()?))
        })?;
        let mut text = String::from_utf8_lossy(&data).trim_start_matches('\u{feff}').trim().to_string();
        if text.len() > MOST {
            let end = (0..=MOST).rev().find(|&at| text.is_char_boundary(at)).unwrap_or(0);
            text.truncate(end);
            text += "\n[The rest is left out. Read the file if you need it.]";
        }
        Some((path.display().to_string(), text)).filter(|(_, text)| !text.is_empty())
    }).collect()
}

/// The branch of the project, or the commit without one.
pub fn branch(project: &Path) -> Option<String> {
    let git = project.ancestors().map(|dir| dir.join(".git")).find(|git| git.exists())?;
    // In a worktree it is a file that names the real folder.
    let git = match std::fs::read_to_string(&git) {
        Ok(text) => git.parent()?.join(text.strip_prefix("gitdir:")?.trim()),
        Err(_) => git,
    };
    let head = std::fs::read_to_string(git.join("HEAD")).ok()?;
    Some(head.trim().strip_prefix("ref: refs/heads/").map_or_else(|| head.chars().take(7).collect(), Into::into))
}

/// The folders the user has opened in this project for good.
pub fn folders(project: &Path) -> Vec<PathBuf> {
    load("permissions.json")[project.to_string_lossy().as_ref()].as_array().into_iter().flatten().filter_map(|dir| dir.as_str()).map(PathBuf::from).collect()
}

pub fn set_folders(project: &Path, folders: &[PathBuf]) -> std::io::Result<()> {
    let mut all = load("permissions.json");
    if !all.is_object() {
        all = json!({});
    }
    all[project.to_string_lossy().as_ref()] = folders.iter().map(|dir| json!(dir.to_string_lossy())).collect();
    save("permissions.json", &all)
}
