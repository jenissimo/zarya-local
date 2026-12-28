// SPDX-License-Identifier: Apache-2.0
//! Console entry point for the Windows portable distribution.
use std::env;
use std::io::{self, IsTerminal};
use std::process::Command;

fn run() -> io::Result<()> {
    let mut args = env::args_os().skip(1);
    let check = match (args.next(), args.next()) {
        (None, _) => false,
        (Some(flag), None) if flag == "--check" => true,
        _ => return Err(io::Error::other("Usage: Zarya.exe [--check]")),
    };
    let exe = env::current_exe()?;
    let root = exe.parent().ok_or_else(|| io::Error::other("Cannot locate Zarya"))?;
    let mut app = Command::new(root.join("runtime/python.exe"));
    app.current_dir(root)
        .args(["-I", "-B", "-X", "utf8"])
        .arg(root.join("app/zarya.py"))
        .arg("app");
    if check {
        app.arg("--check");
    }
    for (key, _) in env::vars_os() {
        if key.to_string_lossy().to_ascii_uppercase().starts_with("ZARYA_") {
            app.env_remove(key);
        }
    }
    if !app.status()?.success() {
        return Err(io::Error::other("Zarya could not finish startup"));
    }
    Ok(())
}

fn main() {
    if let Err(error) = run() {
        eprintln!("Zarya: {error}");
        if io::stdin().is_terminal() && env::args_os().len() == 1 {
            eprintln!("Press Enter to close.");
            let _ = io::stdin().read_line(&mut String::new());
        }
        std::process::exit(1);
    }
}
