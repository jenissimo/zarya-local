// SPDX-License-Identifier: Apache-2.0
//! The classifier only reports intent. The host retains all path checks,
// including the exception for making a local script executable.
use super::{Risk, local_executable};
use std::panic::{AssertUnwindSafe, catch_unwind, resume_unwind};
use std::path::Path;

type Local = unsafe extern "C" fn(u64, *const u8, usize, *const u64, usize) -> bool;

unsafe extern "C" {
    fn zarya_risk(data: *const u8, size: usize, lengths: *const u64, count: usize,
                  direct: bool, context: u64, check: Local) -> u8;
}

struct Check<'a> {
    root: Option<&'a Path>,
    panic: Option<Box<dyn std::any::Any + Send>>,
}

unsafe extern "C" fn local(
    context: u64, bytes: *const u8, size: usize, lengths: *const u64, count: usize,
) -> bool {
    // SAFETY: Blood calls synchronously with nonempty, immutable buffers
    // and the context of this one invocation. Nothing is retained.
    let check = unsafe { &mut *(context as *mut Check<'_>) };
    if check.panic.is_some() || !(3..=6).contains(&count) || size == 0 { return false; }
    let result = catch_unwind(AssertUnwindSafe(|| {
        let data = unsafe { std::slice::from_raw_parts(bytes, size) };
        let lengths = unsafe { std::slice::from_raw_parts(lengths, count) };
        let Ok(mut text) = std::str::from_utf8(data) else { return false };
        let mut words = [""; 6];
        for (word, &len) in words.iter_mut().zip(lengths) {
            let Some((head, tail)) = text.split_at_checked(len as usize) else { return false };
            *word = head;
            text = tail;
        }
        text.is_empty() && local_executable(&words[..count], check.root)
    }));
    match result {
        Ok(allowed) => allowed,
        Err(payload) => {
            check.panic = Some(payload);
            false
        }
    }
}

pub(super) fn command_risk(command: &str, argv: Option<&[&str]>, root: Option<&Path>) -> Risk {
    // Avoid shell quoting entirely for direct argv. Empty arguments and
    // arbitrary UTF-8 remain distinguishable from command separators.
    let mut packed = String::new();
    let mut lengths = Vec::new();
    let data = if let Some(args) = argv {
        for arg in args {
            packed.push_str(arg);
            lengths.push(arg.len() as u64);
        }
        packed.as_str()
    } else { command };
    let mut check = Check { root, panic: None };
    // SAFETY: both input slices remain live, and this stack context is
    // exclusively borrowed through the callback until the call returns.
    let intent = unsafe {
        zarya_risk(data.as_ptr(), data.len(), lengths.as_ptr(), lengths.len(), argv.is_some(),
                   std::ptr::from_mut(&mut check) as u64, local)
    };
    crate::blood::check_trap();
    if let Some(payload) = check.panic { resume_unwind(payload); }
    match intent {
        0 => Risk::Normal,
        1 => Risk::Check,
        2 => Risk::Ambiguous,
        3 => Risk::External,
        _ => Risk::Destructive,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::risk::reference_command_risk;

    fn compare(command: &str, argv: Option<&[&str]>) {
        let expected = reference_command_risk(command, argv, None);
        let actual = command_risk(command, argv, None);
        assert_eq!(actual, expected, "command={command:?}, argv={argv:?}");
    }

    // None of the text in these tests is ever executed.
    #[test]
    fn nested_shells_quotes_heredocs_and_redirects() {
        for command in [
            "", " ", "\t\r\n", "echo 🐈\u{2003}中", "printf %s '\\\\' > file",
            "git status # git push\ncargo test", "cat <<-A <<'B'\n\tA\r\nrm *\nB\nmake",
            "cat <<EOF\none\ntwo", "cat <<'猫'\nrm *\n猫\ncargo check", "cat <<< text",
            "echo \"value $(date)\"", "printf '`' | cat", "echo \"unterminated",
            "echo a\\\nb", "echo x\\", "echo ok > /dev/null", "echo ok 2>&1 | cat",
            "echo 'one' >>file", "cargo test; echo complete", "time timeout 5 cargo build",
            "chmod +x scripts/build.sh && ./scripts/build.sh", "chmod +x build.sh check.sh",
            "cd build && chmod +x build.sh", "cd ./build && rm *.o", "pushd build && rm *.rs",
            "cd ./build && rm ./", "git -C work restore -- '*.rs'", "rm './*'", "rm \\*",
            "sh -c 'cargo check'", "powershell -Command \"Get-ChildItem\"", "cmd /C echo run",
            "if test -n a; then echo ok; else cargo build; fi", "sh -lc 'sh -lc true'",
            "cargo\u{2007}test", "cargo\tbuild", "A=1 B=2 env command cargo test",
            "find ./ -type f -name '*.rs' -print", "python", "python -m py_compile file.py",
        ] { compare(command, None); }
        let mut nested = String::from("cargo build");
        for _ in 0..7 {
            nested = format!("cmd /c {nested}");
            compare(&nested, None);
        }
    }

    #[test]
    fn direct_arguments_and_masks_are_preserved() {
        for argv in [
            &[][..], &[""], &["python"], &["bash", "-c"], &["cmd", "/c", ""],
            &["printf", "a b", "&&", "git push"], &["git", "checkout", "", "topic"],
            &["C:\\Program Files\\Git\\bin\\git.EXE", "status"], &["chmod", "+x", "scripts/build.sh"],
            &["chmod", "+x", "x", "y", "z", "w", "k"], &["mv", "source", "目标"],
            &["git", "clean", "--dry-run", "-f"], &["rsync", "a", "other:path"],
            &["python", "-c", "print('🐈')"], &["", "\0", "embedded\0empty"],
        ] { compare("unused", Some(argv)); }
        for mask in [
            "", "*", "*.o", "**.pyc", "*{.o,.rmeta}", "*.{o,pyc}", "*.{o,}", "*.{}",
            "*{.o,source}", "././*.x", "*/build/*.o", ".git/", "./.git", ".*", "***.TXT", "././//",
        ] {
            for prefix in ["rm", "git restore --", "find . -delete -name", "truncate", "sed -i s/a/b/"] {
                for arg in [mask.to_string(), format!("'{mask}'"), format!("\"{mask}\"")] {
                    compare(&format!("{prefix} {arg}"), None);
                    let mut direct: Vec<_> = prefix.split(' ').collect();
                    direct.push(&arg);
                    compare("", Some(&direct));
                }
            }
        }
    }

    #[test]
    fn deterministic_mixed_commands_match_reference() {
        let programs = [
            "git", "rm", "find", "truncate", "sed", "bsed", "perl", "bfd", "bsort", "bdiff", "echo",
            "bash", "zsh", "cmd", "pwsh", "python", "python3", "node", "ruby", "cargo", "docker",
            "pytest", "gh", "curl", "chmod", "cp", "tee", "move-item", "scp", "make", "CC.EXE",
            "time", "timeout", "env", "GIT.EXE", "cd", "pushd", "npm", "go", "bun", "pnpm", "dotnet",
        ];
        let fragments = [
            "a", "./", "src", "a b", "*", "*.rs", "*.{o,pyc}", "./*", ".git", "猫", "á", "", "\0",
            " ", "\t", "\u{a0}", "\n", "#", "'", "\"", "\\", "<<", "\r\n", ">", ">>", "2>&1", ";",
            "(", ")", "<", "&&", "|", "`", "$", "=", "true", "A=1", "!", "u+x", "+x", "build.sh",
            "--", "-c", "-e", "/C", "-m", "-n", "-i", "-f", "-d", "-D", "-x", "-X", "-XPUT", "-o",
            "-exec", "-delete", "-name", "-path", "--data", "--force", "--hard", "--apply", "--test",
            "--help", "--dry-run", "check", "build", "test", "run", "push", "publish", "checkout",
            "restore", "reset", "branch", "stash", "clean", "rm", "status", "unittest", "script.py",
        ];
        let mut seed = 0xb8c6d1e5c45620a1u64;
        let mut index = |len: usize| {
            seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1);
            (seed >> 32) as usize % len
        };
        for _ in 0..12_000 {
            let mut argv = vec![programs[index(programs.len())]];
            for _ in 0..index(12) {
                argv.push(if index(5) == 0 { programs[index(programs.len())] } else { fragments[index(fragments.len())] });
            }
            compare("", Some(&argv));
            compare(&argv.join(" "), None);
            compare(&argv.concat(), None);
        }
    }
}
