//! Evidence about one invocation. Never evaluate shell input to discover what it means.
use regex::Regex;
use std::sync::LazyLock;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Completion {
    pub id: u32,
    pub code: Option<i32>,
    pub stopped: bool,
    pub timed_out: bool,
    pub own: bool,
    /// Positive test output on an unmasked, uninterrupted run. The caller
    /// must also check the exit code and the version of the tested files.
    pub evidence: bool,
}

impl Completion {
    /// Musical feedback on this invocation only. Never used for project verification.
    pub fn passed(&self) -> bool {
        self.evidence && self.code == Some(0) && !self.stopped && !self.timed_out && !self.own
    }
}

#[cfg(feature = "blood")]
#[path = "blood_checks.rs"]
mod blood;
#[cfg(feature = "blood")]
use blood::State;
#[cfg(feature = "blood")]
pub use blood::{reporter, suite, trustworthy, unconfirmed_tail};
#[cfg(not(feature = "blood"))]
use rust::State;
#[cfg(not(feature = "blood"))]
pub use rust::{reporter, suite, trustworthy, unconfirmed_tail};

/// Inspect the pipe as it arrives. Neither clipping the model's view nor a
/// later marker should erase an explicit failure or an empty collection.
#[derive(Default)]
pub(crate) struct Evidence {
    pending: Vec<u8>,
    long: bool,
    state: State,
}

impl Evidence {
    pub(crate) fn for_command(command: &str) -> Option<Self> {
        Some(Self { state: State::for_command(command)?, ..Self::default() })
    }

    pub(crate) fn push(&mut self, data: &[u8]) {
        for part in data.split_inclusive(|b| matches!(b, b'\n' | b'\r')) {
            if self.state.negative {
                return;
            }
            if self.pending.len() + part.len() <= 4096 {
                self.pending.extend_from_slice(part);
            } else {
                self.long = true;
            }
            if part.ends_with(b"\n") || part.ends_with(b"\r") {
                self.line();
            }
        }
    }

    pub(crate) fn finish(mut self) -> bool {
        self.line();
        self.state.finish()
    }

    fn line(&mut self) {
        if !self.long && !self.pending.is_empty() {
            let text = crate::shell::clean(&String::from_utf8_lossy(&self.pending));
            self.state.observe(text.trim());
        }
        self.pending.clear();
        self.long = false;
    }
}

// Both implementations recognize the same Unicode boundaries and captures.
static BAD: LazyLock<Regex> = LazyLock::new(|| Regex::new(
    r"(?i)\b(no tests (ran|collected|found)|collected 0 items|ran 0 tests?|[1-9][0-9]* (failed|errors?|failures?)|test result: failed)\b|^(fail(ed)?|error)(:|\s|$)|^(#|ℹ)\s+((fail|cancelled)\s+[1-9]|tests\s+0\b)|^not ok\s+\d+\b"
).unwrap());
static FRACTION: LazyLock<Regex> = LazyLock::new(|| Regex::new(
    r"(?i)\b([0-9]+)\s*/\s*([0-9]+) (tests? |checks? )?pass(ed)?\b"
).unwrap());
static GOOD: LazyLock<Regex> = LazyLock::new(|| Regex::new(
    r"(?i)\b([1-9][0-9]* (tests?|checks?) pass(ed)?|100% tests passed, 0 tests failed out of [1-9][0-9]*)\b"
).unwrap());
static COUNT: LazyLock<Regex> = LazyLock::new(|| Regex::new(
    r"(?i)\b[1-9][0-9]* passed\b"
).unwrap());
static RAN: LazyLock<Regex> = LazyLock::new(|| Regex::new(
    r"(?i)^ran ([0-9]+) tests? in\s+"
).unwrap());
static SKIP: LazyLock<Regex> = LazyLock::new(|| Regex::new(
    r"(?i)^ok \(skipped=([0-9]+)\)$"
).unwrap());
static CASE: LazyLock<Regex> = LazyLock::new(|| Regex::new(
    r"^(?:ok\s+\d+\s+-\s+|✔\s+)(.+?)(?:\s+\([0-9.]+(?:ms|s)\))?$"
).unwrap());
static FILE: LazyLock<Regex> = LazyLock::new(|| Regex::new(
    r"(?:^|[/\\])[^/\\]+\.[[:alnum:]_+-]{1,16}$"
).unwrap());
static PASS: LazyLock<Regex> = LazyLock::new(|| Regex::new(
    r"^(?:#|ℹ)\s+pass\s+[1-9][0-9]*$"
).unwrap());
static NAMED: LazyLock<Regex> = LazyLock::new(|| Regex::new(
    r"(?i)^([a-z][a-z0-9_.-]{1,64}) (ok|passed)$"
).unwrap());
// Go's package status alone also covers empty selections and cached
// packages. Require a named case and a fresh package summary.
static GO_CASE: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^--- PASS: Test\S+ \([0-9.]+s\)$").unwrap());
static GO_OK: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^ok\s+\S+\s+[0-9.]+s$").unwrap());

#[cfg(any(not(feature = "blood"), test))]
mod rust {
    use super::{Regex, LazyLock, BAD, FRACTION, GOOD, COUNT, RAN, SKIP, CASE, FILE, PASS, NAMED, GO_CASE, GO_OK};

    /// Read plain words up to the first control operator. An initial test followed
    /// by e.g. a pipe can be identified, but its exit code cannot be inferred.
    fn words(command: &str) -> Option<(Vec<String>, bool)> {
        let mut args = Vec::new();
        let mut word = String::new();
        let mut quote = None;
        let mut started = false;
        let mut quoted = false;
        let mut direct = true;
        for c in command.trim().chars() {
            if let Some(q) = quote {
                if c == q {
                    quote = None;
                } else if q == '"' && matches!(c, '$' | '\x60' | '\\') {
                    return None;
                } else {
                    word.push(c);
                }
                continue;
            }
            match c {
                ' ' | '\t' => {
                    if started {
                        args.push(std::mem::take(&mut word));
                        started = false;
                        quoted = false;
                    }
                }
                '\'' | '"' => {
                    started = true;
                    quoted = true;
                    quote = Some(c);
                }
                '|' | '&' | ';' | '\n' | '<' | '>' => {
                    if matches!(c, '<' | '>') && !quoted && matches!(word.as_str(), "0" | "1" | "2") {
                        started = false; // redirection descriptor, not a suite selector
                    }
                    direct = false;
                    break;
                }
                '$' | '\x60' | '\\' | '*' | '?' | '[' | ']' | '(' | ')' | '{' | '}' | '~' | '#' | '\r' => return None,
                _ => {
                    started = true;
                    word.push(c);
                }
            }
        }
        if started {
            args.push(word);
        }
        quote.is_none().then_some((args, direct))
    }

    fn script(path: &str) -> bool {
        let name = path.rsplit(['/', '\\']).next().unwrap_or("");
        !path.starts_with('-') && name.split(|c: char| !c.is_ascii_alphanumeric()).any(|part| {
            let lower = part.to_ascii_lowercase();
            matches!(lower.as_str(), "check" | "checks" | "test" | "tests" | "verify" | "validate" | "smoke" | "spec" | "pytest")
                || ["Test", "Tests", "Spec"].iter().any(|end| part.ends_with(end))
        })
    }

    // A program may report structured test counts even if it has an arbitrary
    // name. Require actual execution syntax, never e.g. "cat report.txt".
    fn interpreter(name: &str, arg: &str) -> bool {
        if arg.is_empty() || arg.starts_with('-') {
            return false;
        }
        let suffix = arg.rsplit_once('.').map(|(_, ext)| ext);
        matches!(name, "python" | "python3" | "py" | "bash" | "sh" | "node")
            || suffix.is_some_and(|ext| ext == name && !matches!(name, "cat" | "echo" | "head" | "tail" | "grep" | "printf"))
    }

    fn runner(args: &[String]) -> Option<&'static str> {
        let mut it = args.iter().map(String::as_str).peekable();
        if it.peek() == Some(&"env") {
            it.next();
        }
        while it.peek().is_some_and(|word| word.split_once('=').is_some_and(|(key, _)| {
            !key.is_empty() && key.bytes().all(|c| c.is_ascii_alphanumeric() || c == b'_')
        })) {
            it.next();
        }
        let path = it.next()?;
        let name = path.rsplit(['/', '\\']).next()?.trim_end_matches(".exe");
        let python = matches!(name, "python" | "python3" | "py") || name.strip_prefix("python3.")
            .is_some_and(|v| !v.is_empty() && v.bytes().all(|b| b.is_ascii_digit()));
        if python {
            // Interpreter switches precede the module/script. They are retained
            // in the suite key. Never treat the text of -c as a test invocation.
            while let Some(&option) = it.peek() {
                if matches!(option, "-W" | "-X") {
                    it.next();
                    it.next()?;
                } else if option.strip_prefix('-').is_some_and(|s| !s.is_empty() && s.chars().all(|c| "bBdEIOPqsSuv".contains(c))) {
                    it.next();
                } else {
                    break;
                }
            }
        }
        let arg = it.next().unwrap_or_default();
        match name {
            "pytest" | "py.test" => Some("pytest"),
            "ctest" => Some("ctest"),
            _ if python && arg == "-m" => match it.next()? {
                "pytest" => Some("pytest"),
                "unittest" => Some("unittest"),
                _ => None,
            },
            "cargo" if arg == "test" => Some("cargo"),
            "go" | "dotnet" | "npm" | "pnpm" | "yarn" | "bun" if arg == "test" => Some("test"),
            "npm" | "pnpm" | "yarn" | "bun" if arg == "run" && it.next() == Some("test") => Some("test"),
            "node" if arg == "--test" => Some("node"),
            "make" if matches!(arg, "test" | "check" | "tests") => Some("make"),
            _ if path.contains(['/', '\\']) && script(path) => Some("script"),
            _ if interpreter(if python { "python" } else { name }, arg) => {
                Some(if script(arg) { "script" } else { "program" })
            }
            _ if path.starts_with("./") || path.starts_with(".\\") => Some("program"),
            _ => None,
        }
    }

    fn identify(command: &str) -> Option<(&'static str, Vec<String>, bool)> {
        // Merging stderr into the existing stdout leaves the exit status
        // and evidence visible. Keep all other redirects and pipes untrusted.
        let before_merge = command.trim_end().strip_suffix("2>&1")
            .filter(|s| s.ends_with([' ', '\t']));
        let (mut args, direct) = words(before_merge.unwrap_or(command))?;
        if args.first().is_some_and(|a| a=="time") { args.remove(0); }
        // An ordinary timeout preserves the child's exit status on success.
        // Options with different semantics remain unrecognized. A subsequent
        // direct rerun with the same selectors resolves this same check.
        if args.first().is_some_and(|a| a=="timeout") {
            static DURATION: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"^[0-9]+(\.[0-9]+)?[smhd]?$").unwrap());
            if !DURATION.is_match(args.get(1)?) { return None; }
            args.drain(..2);
        }
        if args.iter().any(|word| matches!(word.as_str(),
            "--help" | "-h" | "--version" | "--collect-only" | "--co" | "--no-run" | "--list" | "--dry-run")) {
            return None;
        }
        Some((runner(&args)?, args, direct))
    }

    /// A stable, opaque correlation key. Include every selector, path, flag and
    /// assignment. This is not an authorization decision or a file digest.
    pub fn suite(command: &str) -> Option<String> {
        let (name, args, _) = identify(command)?;
        (name != "program").then(|| key(name, args))
    }

    // Candidate only. Ordinary programs are not tracked as suites until the
    // actual, direct invocation reports a test count.
    pub fn reporter(command: &str) -> Option<String> {
        let ("program", args, true) = identify(command)? else { return None };
        Some(key("program", args))
    }

    fn key(name: &str, args: Vec<String>) -> String {
        let mut hash = 0xcbf29ce484222325u64;
        for word in args {
            for byte in word.bytes().chain([0]) {
                hash = (hash ^ byte as u64).wrapping_mul(0x100000001b3);
            }
        }
        format!("{name}:{hash:016x}")
    }

    pub fn trustworthy(command: &str) -> bool {
        identify(command).is_some_and(|(name, _, direct)| direct && name != "program")
    }

    /// A final test in a simple build && test chain may not even have run.
    /// Only use its key to request a direct rerun. Do not infer the status of
    /// either command from the chain. Avoid shell state changes and quoted &&.
    pub fn unconfirmed_tail(command: &str) -> Option<String> {
        let (prefix, tail) = command.rsplit_once("&&")?;
        for part in prefix.split("&&") {
            let (args, direct) = words(part)?;
            if !direct || !matches!(
                args.first()?.rsplit('/').next()?,
                "python" | "python3" | "node" | "bash" | "sh" | "make" | "cmake" |
                "cargo" | "go" | "gcc" | "cc" | "clang" | "rustc" | "npm" | "pnpm" | "yarn"
            ) {
                return None;
            }
        }
        suite(tail)
    }

    #[derive(Default)]
    pub(super) struct State {
        positive: bool,
        pub(super) negative: bool,
        named: Option<String>,
        explicit_only: bool,
        ran: Option<u64>,
        passed_case: bool,
        reported_pass: bool,
        go_verbose: bool,
        go_case: bool,
    }

    impl State {
        pub(super) fn for_command(command: &str) -> Option<Self> {
            let (name, _, true) = identify(command)? else { return None };
            let go_verbose = name == "test" && command.split_whitespace().next().is_some_and(|p| p.rsplit('/').next() == Some("go"));
            Some(Self { explicit_only: name == "program", go_verbose, ..Self::default() })
        }

        pub(super) fn finish(&mut self) -> bool {
            (self.positive || (self.passed_case && self.reported_pass)) && !self.negative && self.ran.is_none()
        }

        pub(super) fn observe(&mut self, line: &str) {
            if self.go_verbose && GO_CASE.is_match(line) {
                self.go_case = true;
            } else if self.go_verbose && self.go_case && GO_OK.is_match(line) {
                self.positive = true;
            } else if BAD.is_match(line) {
                self.negative = true;
            } else if let Some(found) = RAN.captures(line) {
                // unittest includes skipped cases in "Ran N". Require the closing
                // summary and a positive number of tests that actually ran.
                let count = found[1].parse::<u64>().unwrap_or(0);
                self.negative = self.ran.replace(count).is_some() || count == 0;
            } else if self.ran.is_some() && line.starts_with("OK") {
                let count = self.ran.take().unwrap();
                if line == "OK" || SKIP.captures(line).is_some_and(|c| c[1].parse::<u64>().is_ok_and(|n| n < count)) {
                    self.positive = true;
                } else {
                    self.negative = true;
                }
            } else if let Some(found) = CASE.captures(line) {
                // TAP and spec reporters can count a loaded empty file as a
                // passing subtest. A filename alone is not a named test case.
                let name = found[1].trim();
                if !FILE.is_match(name) && !name.contains(" # SKIP") && !name.contains(" # TODO") {
                    self.passed_case = true;
                }
            } else if PASS.is_match(line) {
                self.reported_pass = true;
            } else if let Some(counts) = FRACTION.captures(line) {
                if counts[1] == counts[2] && counts[1].bytes().any(|b| b != b'0') {
                    self.positive = true;
                } else {
                    self.negative = true;
                }
            } else if GOOD.is_match(line) || (!self.explicit_only && COUNT.is_match(line)) {
                self.positive = true;
            } else if !self.explicit_only && !self.positive && let Some(found) = NAMED.captures(line) {
                // Custom scripts often report named checks rather than counters.
                // Repetition of one banner, even with CHECK-OK, is insufficient.
                let name = found[1].to_ascii_lowercase();
                if !matches!(name.as_str(), "all" | "build" | "check" | "tests" | "test") {
                    self.positive = self.named.as_ref().is_some_and(|old| *old != name);
                    self.named = Some(name);
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_success_cue_needs_an_agent_test_run_and_a_clean_exit() {
        let ok = Completion { id: 1, code: Some(0), evidence: true, stopped: false, timed_out: false, own: false };
        assert!(ok.passed());
        for other in [Completion { code: None, ..ok }, Completion { code: Some(1), ..ok },
                      Completion { evidence: false, ..ok }, Completion { stopped: true, ..ok },
                      Completion { timed_out: true, ..ok }, Completion { own: true, ..ok }] {
            assert!(!other.passed());
        }
    }

    #[test]
    fn identify_only_actual_invocations() {
        for cmd in ["bash check.sh", "time bash ./check.sh", "python3 tools/check_replay.py", "pytest -q",
                    "python -m unittest discover", "cargo test --offline", "./tests/check.sh", "npm test", "go test ./..."] {
            assert!(trustworthy(cmd), "{cmd}");
            assert!(suite(cmd).is_some(), "{cmd}");
        }
        for cmd in ["echo CHECK-OK", "cat check.sh", "echo '3 passed'", "grep check.sh log", "bash -c 'pytest'",
                    "python3 - <<'PY'\nprint('pytest')\nPY", "cargo test --no-run", "pytest --collect-only",
                    "pytest $(find tests)", "cd a && pytest", "echo ignored ; pytest", "python3 -c 'print(42)'"] {
            assert_eq!(suite(cmd), None, "{cmd}");
            assert!(!trustworthy(cmd), "{cmd}");
        }
    }

    #[test]
    fn direct_stderr_merge_keeps_evidence() {
        for cmd in ["pytest -q 2>&1", "pytest -q\t2>&1 "] {
            assert!(trustworthy(cmd));
            assert_eq!(suite(cmd), suite("pytest -q"));
        }
        assert_ne!(suite("pytest -q '2>&1'"), suite("pytest -q"));
        for cmd in ["pytest -q 2>&1 | tail", "pytest -q | tail 2>&1", "pytest -q && echo ok 2>&1",
                    "pytest -q > log 2>&1", "pytest -q 2>&1 || true", "pytest -q ' 2>&1"] {
            assert!(!trustworthy(cmd), "{cmd}");
        }
    }

    #[test]
    fn masked_status_cannot_clear_a_failure() {
        for cmd in ["bash check.sh | tail -5", "bash check.sh; echo ok", "bash check.sh || true",
                    "bash check.sh &", "bash check.sh\nexit 0", "bash check.sh && echo PASS"] {
            assert_eq!(suite(cmd), suite("bash check.sh"), "{cmd}");
            assert!(!trustworthy(cmd), "{cmd}");
        }
    }

    #[test]
    fn a_trailing_test_is_only_a_hint() {
        for cmd in ["python3 -B file.py && bash check.sh", "cc file.c&&make&&bash check.sh",
                    "cargo build && timeout 20 bash check.sh | tail"] {
            assert_eq!(unconfirmed_tail(cmd), suite("bash check.sh"), "{cmd}");
            assert!(!trustworthy(cmd));
        }
        for cmd in ["cd a && pytest", "echo x && pytest", "python -c 'x && pytest'",
                    "make # && pytest", "make || pytest", "make;cd a && pytest",
                    "make && echo pytest", "make && cd a && pytest", "make && pytest --help"] {
            assert_eq!(unconfirmed_tail(cmd), None, "{cmd}");
        }
    }

    #[test]
    fn timeout_does_not_mask_a_pipeline_or_change_suite_identity() {
        let direct=suite("bash check.sh");
        assert!(trustworthy("timeout 300 bash check.sh"));
        assert_eq!(suite("time timeout 2.5m bash check.sh"),direct);
        assert_eq!(suite("timeout 300 bash check.sh 2>&1 | tail -6"),direct);
        assert!(!trustworthy("timeout 300 bash check.sh 2>&1 | tail -6"));
        assert_ne!(suite("timeout 300 bash check.sh 2 >x"),direct);
        assert_ne!(suite("timeout 300 bash check.sh '2'>x"),direct);
        assert!(suite("timeout $DURATION bash check.sh").is_none());
        assert!(suite("timeout --preserve-status 10 bash check.sh").is_none());
    }

    #[test]
    fn selection_and_literals_are_part_of_the_key() {
        assert_eq!(suite("pytest -k 'foo | bar'"), suite("pytest   -k \"foo | bar\""));
        assert!(trustworthy("pytest -k 'foo | bar'"));
        assert_ne!(suite("pytest -k smoke"), suite("pytest"));
        assert_ne!(suite("pytest -k a"), suite("pytest -k b"));
        assert_ne!(suite("cargo test --lib"), suite("cargo test"));
        assert_ne!(suite("bash a/check.sh"), suite("bash b/check.sh"));
        assert_ne!(suite("pytest 'a b'"), suite("pytest a b"));
        assert!(!suite("TOKEN=secret pytest").unwrap().contains("secret"));
    }

    fn observed(text: &str) -> bool {
        let mut evidence = Evidence::default();
        for bytes in text.as_bytes().chunks(3) {
            evidence.push(bytes);
        }
        evidence.finish()
    }

    #[test]
    fn verbose_go_requires_cases_and_a_fresh_summary() {
        let check = |log: &str| {
            let mut e = Evidence::for_command("go test -v ./...").unwrap();
            e.push(log.as_bytes());
            e.finish()
        };
        assert!(check("--- PASS: TestFile (0.00s)\nPASS\nok\texample.org/pkg\t0.002s"));
        assert!(!check("testing: warning: no tests to run\nPASS\nok\tfoo\t0.002s"));
        assert!(!check("--- PASS: TestFile (0.00s)\nok\tfoo\t(cached)"));
        assert!(!check("--- PASS: TestFile (0.00s)\nok\tfoo\t0.002s\nFAIL"));
    }

    #[test]
    fn test_counts_and_named_results_survive_fragmentation() {
        for text in ["\x1b[32m3 passed\x1b[0m in 0.3s", "Ran 3 tests in 1.2s\nOK\n",
                     "test result: ok. 5 passed; 0 failed;\r\ntest result: ok. 0 passed; 0 failed;",
                     "12 checks passed", "FONT OK\nMOVEMENT OK\nCHECK-OK",
                     "10/10 tests passed", "100% tests passed, 0 tests failed out of 5"] {
            assert!(observed(text), "{text}");
        }
        for text in ["PASS", "CHECK-OK", "BUILD OK\nTEST OK", "thing OK\nthing OK", "ran 0 tests\nOK",
                     "0 passed", "0/2 tests passed", "1/2 passed", "3 passed\nno tests ran",
                     "no tests collected\n5 passed", "1 failed, 2 passed", "Ran 2 tests in 2s\nFAILED (errors=1)",
                     "test result: ok. 0 passed; 0 failed;", "20 golden programs pass", "20 input records pass"] {
            assert!(!observed(text), "{text}");
        }
    }

    #[test]
    fn script_names_and_interpreter_flags_do_not_hide_a_test_runner() {
        for cmd in ["python -B -m unittest t", "python3 -X utf8 -B -m pytest", "python3.12 -I -m unittest",
                    "lua test.lua", "java LimitTest.java", "node --test --test-reporter=spec a.js"] {
            assert!(trustworthy(cmd), "{cmd}");
        }
        assert_ne!(suite("python -B -m unittest t"), suite("python -m unittest t"));
        for cmd in ["cat check.sh", "echo test.lua", "grep foo test.lua", "python -B -c 'print(1)'",
                    "bash audit.sh | tail", "bash -c 'echo 5 passed'"] {
            assert!(Evidence::for_command(cmd).is_none(), "{cmd}");
        }
        for cmd in ["bash audit.sh", "python tools/quality.py", "./ci"] {
            assert!(suite(cmd).is_none() && reporter(cmd).is_some());
            let mut run = Evidence::for_command(cmd).unwrap();
            run.push(b"1 test passed");
            assert!(run.finish());
            let mut run = Evidence::for_command(cmd).unwrap();
            run.push(b"1 passed");
            assert!(!run.finish());
        }
    }

    #[test]
    fn unittest_needs_a_summary_and_at_least_one_executed_case() {
        assert!(observed("Ran 3 tests in 0s\nOK (skipped=2)\n"));
        for text in ["Ran 1 test in 0s\nOK (skipped=1)", "Ran 3 tests in 1s", "Ran 20 tests in 1s\nOK (skipped=20)",
                     "Ran 1 test in 1s\nOK (skipped=1)\n4 passed", "Ran 2 tests in 1s\nOK (expected failures=2)"] {
            assert!(!observed(text), "{text}");
        }
    }

    #[test]
    fn both_node_reporters_need_an_actual_case() {
        for text in ["ok 1 - limit\n# tests 1\n# pass 1\n# fail 0", "✔ limit (0.2ms)\nℹ tests 1\nℹ pass 1\nℹ fail 0"] {
            assert!(observed(text), "{text}");
        }
        for text in ["ok 1 - limit.test.js\n# tests 1\n# pass 1\n# fail 0", "✔ src/empty.js (1ms)\nℹ pass 1",
                     "ok 1 - x # SKIP\n# pass 1", "✔ good (1ms)\nℹ pass 1\nℹ fail 2",
                     "# pass 1", "ok 1 - limit\n# pass 1\n# cancelled 1"] {
            assert!(!observed(text), "{text}");
        }
    }

    #[test]
    fn early_failure_survives_long_output() {
        assert!(!observed(&format!("FAILED tests\n{}\n6 passed", "x".repeat(100_000))));
    }
}
