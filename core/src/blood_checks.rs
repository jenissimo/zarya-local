// SPDX-License-Identifier: Apache-2.0
//! Blood owns command classification and the evidence state. Rust keeps
//! the existing Unicode regexes for recognizing lines in cleaned output.
use super::*;

#[derive(Default)]
#[repr(C)]
struct Check {
    key: u64,
    runner: u8,
    direct: bool,
}

#[repr(C)]
pub(super) struct State {
    ran: u64,
    named_len: u64,
    named: [u8; 260],
    explicit_only: bool,
    go_verbose: bool,
    go_case: bool,
    positive: bool,
    pub(super) negative: bool,
    passed_case: bool,
    reported_pass: bool,
}

impl Default for State {
    fn default() -> Self {
        Self {
            ran: 0, named_len: 0, named: [0; 260], explicit_only: false, go_verbose: false,
            go_case: false, positive: false, negative: false, passed_case: false, reported_pass: false,
        }
    }
}

#[repr(u8)]
enum Finding {
    Finish, Bad, GoCase, GoSummary, Ran, Ok, Skipped, NodeCase, NodeSummary,
    Fraction, Good, Count, Named,
}

const _: () = {
    assert!(size_of::<Check>() == 16 && align_of::<Check>() == 8);
    assert!(size_of::<State>() == 288 && align_of::<State>() == 8);
};

unsafe extern "C" {
    fn zarya_check(out: &mut Check, cmd: *const u8, len: usize, tail: bool);
    fn zarya_evidence(state: &mut State, kind: Finding, first: *const u8, n: usize, second: *const u8, m: usize) -> bool;
}

fn identify(command: &str, tail: bool) -> Option<(&'static str, Check)> {
    let mut result = Check::default();
    // SAFETY: The record follows the C header. The UTF-8 input lives
    // separately from the output and is borrowed only during the call.
    unsafe { zarya_check(&mut result, command.as_ptr(), command.len(), tail) };
    crate::blood::check_trap();
    let name = match result.runner {
        0 => return None,
        1 => "pytest", 2 => "ctest", 3 => "unittest", 4 => "cargo", 5 => "test",
        6 => "node", 7 => "make", 8 => "script", 9 => "program",
        tag => panic!("Unknown Blood test runner {tag}"),
    };
    Some((name, result))
}

fn suite_key(command: &str, tail: bool) -> Option<String> {
    let (name, check) = identify(command, tail)?;
    (name != "program").then(|| format!("{name}:{:016x}", check.key))
}

pub fn suite(command: &str) -> Option<String> { suite_key(command, false) }
pub fn unconfirmed_tail(command: &str) -> Option<String> { suite_key(command, true) }

pub fn reporter(command: &str) -> Option<String> {
    let ("program", check) = identify(command, false)? else { return None };
    check.direct.then(|| format!("program:{:016x}", check.key))
}

pub fn trustworthy(command: &str) -> bool {
    identify(command, false).is_some_and(|(name, check)| check.direct && name != "program")
}

impl State {
    pub(super) fn for_command(command: &str) -> Option<Self> {
        let (name, check) = identify(command, false)?;
        if !check.direct { return None; }
        let go_verbose = name == "test" && command.split_whitespace().next().is_some_and(|p| p.rsplit('/').next() == Some("go"));
        Some(Self { explicit_only: name == "program", go_verbose, ..Self::default() })
    }

    fn record(&mut self, kind: Finding, a: &str, b: &str) -> bool {
        // SAFETY: Both captures are immutable and live until return. Blood
        // only retains the name by copying its bytes into this record.
        let passed = unsafe { zarya_evidence(self, kind, a.as_ptr(), a.len(), b.as_ptr(), b.len()) };
        crate::blood::check_trap();
        passed
    }

    pub(super) fn finish(&mut self) -> bool { self.record(Finding::Finish, "", "") }

    pub(super) fn observe(&mut self, line: &str) {
        use Finding::*;
        if self.go_verbose && GO_CASE.is_match(line) {
            self.record(GoCase, "", "");
        } else if self.go_verbose && self.go_case && GO_OK.is_match(line) {
            self.record(GoSummary, "", "");
        } else if BAD.is_match(line) {
            self.record(Bad, "", "");
        } else if let Some(found) = RAN.captures(line) {
            self.record(Ran, &found[1], "");
        } else if self.ran != 0 && line.starts_with("OK") {
            if line == "OK" {
                self.record(Ok, "", "");
            } else if let Some(c) = SKIP.captures(line) {
                self.record(Skipped, &c[1], "");
            } else {
                self.record(Bad, "", "");
            }
        } else if let Some(found) = CASE.captures(line) {
            let name = found[1].trim();
            if !FILE.is_match(name) { self.record(NodeCase, name, ""); }
        } else if PASS.is_match(line) {
            self.record(NodeSummary, "", "");
        } else if let Some(counts) = FRACTION.captures(line) {
            self.record(Fraction, &counts[1], &counts[2]);
        } else if GOOD.is_match(line) {
            self.record(Good, "", "");
        } else if COUNT.is_match(line) {
            self.record(Count, "", "");
        } else if !self.explicit_only && !self.positive && let Some(found) = NAMED.captures(line) {
            self.record(Named, &found[1], "");
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn compare(command: &str) {
        assert_eq!(suite(command), rust::suite(command), "suite {command:?}");
        assert_eq!(trustworthy(command), rust::trustworthy(command), "direct {command:?}");
        assert_eq!(reporter(command), rust::reporter(command), "reporter {command:?}");
        assert_eq!(unconfirmed_tail(command), rust::unconfirmed_tail(command), "tail {command:?}");
        assert_eq!(State::for_command(command).is_some(), rust::State::for_command(command).is_some(), "{command:?}");
    }

    #[test]
    fn every_selector_and_control_operator_matches_rust() {
        for prefix in [
            "", "time ", "time timeout 3.25m ", "timeout 1. ", "timeout .5 ", "env A=3 FOO='a b' ",
            "A=2 ", "env =x ", "cc main.c&&make && ", "echo x && ", "make &&& ", "\u{2003}",
        ] {
            for command in [
                "pytest", "/bin/py.test.exe.exe", "ctest", "python3.12 -X utf8 -IB -W ignore -m unittest",
                "py -m pytest", "python3. -m unittest", "python -X", "python -B -c 'pytest'",
                "python -m other", "cargo test", "go test", "dotnet test", "npm run test", "pnpm test",
                "yarn run test", "bun test", "node --test", "make check", "lua HelloTest.lua",
                "'C:\\bin\\smoke.sh'", "bash dir/validate.sh", "python tools/quality.py", "./ci",
                "cat test.cat", "echo check.sh", "grep foo test.lua", "python 'путь/снег-test.py'",
                "./测试/ExampleSpec", "bash test\u{2003}suite", "", "env", "'unclosed",
            ] {
                for suffix in [
                    "", " --help", " --no-run", " --collect-only", " '2'>out", " 2>err", " 2>&1 ",
                    " 2>&1 | tail", "; echo done", " && echo good", " || true", "\ntrue", " >x",
                    " 'a | b'", " ''", " \"a\\b\"", " $HOME", " *", " [x]", " # comment", "\u{3000}",
                ] {
                    compare(&format!("{prefix}{command}{suffix}"));
                }
            }
        }
    }

    #[test]
    fn fragmented_and_conflicting_reports_match_rust() {
        let samples = [
            "3 passed", "10 tests passed", "1/2 passed", "01/01 tests passed", "1/01 checks passed",
            "0/0 tests passed", "no tests collected", "12 failed", "Ran 3 tests in 1s", "Ran 0 tests in 1s",
            "Ran 18446744073709551616 tests in 1s", "Ran 18446744073709551615 tests in 1s",
            "OK", "OK (skipped=2)", "OK (skipped=3)", "OK (skipped=18446744073709551616)",
            "OK (expected failures=2)", "--- PASS: TestABC (0.02s)", "ok\tpkg\t0.001s", "ok\tpkg\t(cached)",
            "✔ file.test.js (1ms)", "ok 3 - smoke # SKIP", "ok 3 - smoke # TODO", "✔ smoke (1ms)",
            "# pass 1", "ℹ fail 1", "Build OK", "Test OK", "ABC OK", "abc passed", "DEF OK",
            "Key OK", "ſuccess OK", "\x1b[31mFAILED\x1b[0m", "",
        ];
        for command in ["pytest -q", "go test ./...", "bash ci.sh", "python -m unittest"] {
            for (i, first) in samples.iter().enumerate() {
                for (j, second) in samples.iter().enumerate() {
                    let mut expected = rust::State::for_command(command).unwrap();
                    let log = format!("{first}\r\n{second}\n");
                    for line in log.lines() {
                        if expected.negative { break; }
                        expected.observe(crate::shell::clean(line).trim());
                    }
                    let mut actual = Evidence::for_command(command).unwrap();
                    for part in log.as_bytes().chunks(1 + (i + j) % 11) { actual.push(part); }
                    assert_eq!(actual.finish(), expected.finish(), "{command:?} {log:?}");
                }
            }
        }
    }

    #[test]
    fn long_or_invalid_output_cannot_erase_a_failure() {
        for width in [1, 3, 4096, 8192] {
            let mut run = Evidence::for_command("pytest").unwrap();
            let mut bytes = b"Error: failed early\r\n".to_vec();
            bytes.extend([0xff; 8192]);
            bytes.extend_from_slice(b"\n3 passed");
            for part in bytes.chunks(width) { run.push(part); }
            assert!(!run.finish());
        }
    }
}
