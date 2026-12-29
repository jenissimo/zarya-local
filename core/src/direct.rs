//! A literal process invocation. Its readable label is for cards, recovery
//! and test identification only. Never feed the label to an interpreter.
use serde_json::Value;
use std::path::{Path, PathBuf};

const CHOICE: &str = "bash: supply exactly one of command (Bash text) or argv (a nonempty string array starting with the executable)";

// Installations opt in by building a dedicated directory next to the client.
// No project search. Keep user commands first and never change the parent PATH.
#[cfg(all(windows, feature = "blood"))]
pub fn blood_bin() -> Option<&'static Path> {
    use std::sync::OnceLock;
    static BIN: OnceLock<Option<PathBuf>> = OnceLock::new();
    BIN.get_or_init(|| {
        let dir = std::env::current_exe().ok()?.parent()?.join("blood-bin");
        let names = ["manifest.json", "LICENSE", "bgrep.exe", "bfd.exe", "bjq.exe", "bsort.exe", "bsed.exe", "bdiff.exe", "bwc.exe"];
        if !dir.symlink_metadata().ok()?.is_dir() || dir.to_str()?.contains(';') {
            return None;
        }
        let mut seen = 0;
        for item in dir.read_dir().ok()? {
            let file = item.ok()?;
            if !file.file_type().ok()?.is_file() || !names.contains(&file.file_name().to_str()?) {
                return None;
            }
            seen += 1;
        }
        (seen == names.len()).then_some(dir)
    }).as_deref()
}

#[cfg(windows)]
pub fn tool_path(value: std::ffi::OsString) -> std::ffi::OsString {
    #[cfg(feature = "blood")]
    if let Some(dir) = blood_bin() {
        let mut value = value;
        if !value.is_empty() && !value.to_string_lossy().ends_with(';') {
            value.push(";");
        }
        value.push(dir);
        return value;
    }
    value
}

pub fn validate(args: &Value) -> Result<(), String> {
    if args.get("argv").is_none() {
        return match args["command"].as_str() {
            Some(s) if s.contains('\0') => Err("bash.command: NUL is not allowed".into()),
            Some(_) => Ok(()),
            _ => Err(CHOICE.into()),
        };
    }
    if args.get("command").is_some() {
        return Err(CHOICE.into());
    }
    let words = args["argv"].as_array().filter(|a| !a.is_empty()).ok_or(CHOICE)?;
    for (i, word) in words.iter().enumerate() {
        if !word.as_str().is_some_and(|s| !s.contains('\0')) {
            return Err(format!("bash.argv[{i}]: expected a string without NUL"));
        }
    }
    let exe = words[0].as_str().unwrap();
    if exe.trim().is_empty() || exe.starts_with(['"', '\'']) || exe.ends_with(['"', '\'']) {
        return Err("bash.argv[0]: use an executable name or path without surrounding quotes".into());
    }
    #[cfg(windows)]
    {
        let name = exe.rsplit(['/', '\\']).next().unwrap_or("").to_ascii_lowercase();
        if name.is_empty() || exe.contains('"') || name.ends_with([' ', '.'])
            || matches!(name.as_str(), "cmd" | "cmd.exe")
            || [".cmd", ".bat", ".ps1"].iter().any(|ext| name.ends_with(ext))
        {
            return Err("bash.argv[0]: use a native executable directly, without cmd /c. Use command for shell scripts.".into());
        }
    }
    Ok(())
}

/// Only on validated inputs, never ignore or shift a malformed element.
pub fn words(args: &Value) -> Option<Vec<&str>> {
    args.get("argv")?.as_array()?.iter().map(Value::as_str).collect()
}

pub fn describe(args: &mut Value) {
    if let Some(words) = words(args) {
        let label = words.iter().map(|s| {
            if !s.is_empty() && s.bytes().all(|b| b.is_ascii_alphanumeric() || b"_./:+-".contains(&b)) {
                s.to_string()
            } else {
                format!("'{}'", s.replace('\'', "'\"'\"'"))
            }
        }).collect::<Vec<_>>().join(" ");
        args["command"] = Value::String(label);
    }
}

pub struct Program {
    pub path: PathBuf,
    pub vars: Vec<(&'static str, String)>,
}

#[cfg(unix)]
pub fn resolve(name: &str, cwd: &Path) -> Result<Program, String> {
    let path = if name.contains('/') { cwd.join(name) } else { PathBuf::from(name) };
    Ok(Program { path, vars: vec![] })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::risk::{Risk, classify_at, destructive};
    use serde_json::json;

    #[test]
    fn classify_literal_words_and_never_execute_the_label() {
        for (argv, expected) in [
            (json!(["git.exe", "reset", "--hard"]), Risk::Destructive),
            (json!([r"C:\Program Files\Git\bin\git.exe", "clean", "-fdx"]), Risk::Destructive),
            (json!(["rm", "*.rs"]), Risk::Destructive),
            (json!(["git", "push"]), Risk::External),
            (json!(["echo", "&& git reset --hard", "O'Hara"]), Risk::Normal),
            (json!(["python", "-m", "pytest", "--help"]), Risk::Check),
        ] {
            let mut args = json!({"argv": argv});
            validate(&args).unwrap();
            describe(&mut args);
            let label = args["command"].as_str().unwrap();
            assert_eq!(classify_at("bash", &args, None), expected, "{label}");
            assert_eq!(destructive(label, words(&args).as_deref()), expected == Risk::Destructive, "{label}");
        }
    }

    #[test]
    fn labeled_checks_retain_every_test_selector() {
        let key = |selector: &str| {
            let mut args = json!({"argv": [r"C:\Python Tools\python.exe", "-m", "pytest", "-k", selector]});
            describe(&mut args);
            crate::checks::suite(args["command"].as_str().unwrap()).unwrap()
        };
        assert_ne!(key(""), key("O'Hara & B"));
        assert_ne!(key("O'Hara & B"), key("O'Hara & C"));
    }
}

#[cfg(windows)]
pub fn resolve(name: &str, cwd: &Path) -> Result<Program, String> {
    let path = Path::new(name);
    if let Some((path, vars)) = crate::msvc::discover(path) {
        return Ok(Program { path, vars });
    }
    // Resolve explicitly. No implicit search of the launcher's directory or
    // working directory, no PATHEXT, and no automatic cmd.exe for batch files.
    let exe = if name.to_ascii_lowercase().ends_with(".exe") { name.to_string() } else { format!("{name}.exe") };
    let file = Path::new(&exe);
    let path = if file.is_absolute() {
        Some(file.to_path_buf())
    } else if file.has_root() || exe.contains(':') {
        return Err("bash.argv[0]: use a full Windows path or a path relative to the project".into());
    } else if exe.contains(['/', '\\']) {
        Some(cwd.join(file))
    } else {
        std::env::split_paths(&tool_path(std::env::var_os("PATH").unwrap_or_default()))
            .filter(|dir| dir.is_absolute()).map(|dir| dir.join(file)).find(|p| p.is_file())
    };
    let path = path.ok_or_else(|| {
        if exe.eq_ignore_ascii_case("cl.exe") {
            "cl.exe not found. Install Visual Studio C++ x64 tools and the Windows SDK or start Zarya from a Developer Command Prompt.".into()
        } else {
            format!("Executable {exe} not found on PATH. For a local program use ./name.exe. For Bash commands use command.")
        }
    })?;
    Ok(Program { path, vars: vec![] })
}
