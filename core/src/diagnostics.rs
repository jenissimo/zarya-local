//! Advisory context for failed commands. Output is untrusted. It can only
//! select fixed wording, never grant access, trigger execution or change a result.
use regex::Regex;
use std::io::ErrorKind;
use std::sync::LazyLock;

pub(super) type Hint = (&'static str, &'static str);
const LOADER: Hint = ("loader", "Windows status 0xC0000142 with no output can mean DLL initialization failed. \
    This has occurred intermittently under PSEC. The exit code alone cannot prove whether the program ran. \
    Check for partial work before repeating anything. Retry only an operation known to be safe to repeat.");
const START: Hint = ("permission", "A permission error occurred during launch in the Windows PSEC sandbox. \
    The tool did not run. Check executable access and policy before diagnosing the tool.");
const PERMISSION: Hint = ("permission", "The Windows PSEC sandbox was active. Output suggests a permission error. \
    Policy can restrict staging, linking or execution even inside a writable project. \
    ACLs and locks are also possible. A tool bug is unproven. Check for partial work, \
    verify the affected step separately if safe, and report any remaining limit. \
    Repeating a failure inside the same sandbox does not establish its cause.");
const NETWORK: Hint = ("network", "The Windows PSEC sandbox was active. Output suggests a network error. \
    Shell programs cannot reach external hosts. Check the host and DNS as well. \
    This alone does not establish a tool bug. For public HTTPS downloads use fetch \
    only if available and permitted. Respect any refusal.");

pub(super) fn launch(walled: bool, kind: ErrorKind) -> Option<Hint> {
    (walled && kind == ErrorKind::PermissionDenied).then_some(START)
}

// A trailing echo can hide a failure in a successful shell. Require both
// the status expression and a reported nonzero status, never prose alone.
fn reports_failure(command: &str, text: &str) -> bool {
    static STATUS: LazyLock<Regex> = LazyLock::new(|| Regex::new(
        r"(?i)^(?:[a-z_][a-z_0-9-]{0,31}\s*[:=]\s*)?-?[1-9][0-9]{0,9}$"
    ).unwrap());
    (command.contains("$?") || command.contains("$LASTEXITCODE") || command.contains("%ERRORLEVEL%"))
        && text.trim_end().lines().next_back().is_some_and(|line| STATUS.is_match(line.trim()))
}

pub(super) fn finished(walled: bool, command: &str, code: i32, text: &str) -> Option<Hint> {
    if !walled || code == 0 && !reports_failure(command, text) {
        return None;
    }
    if code == super::STILLBORN && text.is_empty() { return Some(LOADER); }
    static DENIED: LazyLock<Regex> = LazyLock::new(|| Regex::new(
        r"(?i)\b(?:errno\s*[:=]?\s*13|(?:winerror|os error|windows error)\s*[:=]?\s*5|eacces|eperm|permission denied|operation not permitted|access (?:to the path .+ )?is denied|unauthorizedaccessexception|error_access_denied|отказано в доступе|доступ запрещ[её]н)\b"
    ).unwrap());
    static NETWORK_ERROR: LazyLock<Regex> = LazyLock::new(|| Regex::new(
        r"(?i)\b(?:could not resolve host(?:name)?|failed to connect to|getaddrinfo (?:failed|enotfound|eai_again)|temporary failure in name resolution|network is unreachable|connect eacces|wsaeacces|winerror 10013)\b"
    ).unwrap());
    static LOCAL: LazyLock<Regex> = LazyLock::new(|| Regex::new(
        r"(?i)\b(?:localhost|127(?:\.[0-9]+){1,3}|0\.0\.0\.0)\b|::1\b"
    ).unwrap());
    static REMOTE_AUTH: LazyLock<Regex> = LazyLock::new(|| Regex::new(
        r"(?i)\b(?:permission denied \((?:publickey|keyboard-interactive|password)|http(?:/\d(?:\.\d)?)?\s+40[13]\b)"
    ).unwrap());
    // Some clients print "Permission denied" on a separate line after HTTP 403.
    if text.lines().rev().take(16).any(|line| REMOTE_AUTH.is_match(line)) { return None; }
    // Prefer the last diagnostic. Loopback is intentionally allowed by PSEC.
    for line in text.lines().rev().take(16) {
        if NETWORK_ERROR.is_match(line) {
            return (!LOCAL.is_match(line)).then_some(NETWORK);
        }
        if DENIED.is_match(line) {
            return Some(PERMISSION);
        }
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn windows_loader_status_is_advisory_only_for_an_empty_failed_result() {
        let status = super::super::STILLBORN;
        assert_eq!(finished(true, "tool", status, ""), Some(LOADER));
        assert_eq!(finished(false, "tool", status, ""), None);
        assert_eq!(finished(true, "tool", status, "files changed"), None);
        assert_eq!(finished(true, "tool", 1, "0xC0000142"), None);
        assert_eq!(finished(true, "tool", 1, ""), None);
    }

    #[test]
    fn only_active_wall_and_failed_operations() {
        assert_eq!(launch(true, ErrorKind::PermissionDenied), Some(START));
        assert_eq!(launch(false, ErrorKind::PermissionDenied), None);
        assert_eq!(launch(true, ErrorKind::NotFound), None);
        for error in ["cannot stage a file (errno 13)", "PermissionError: [WinError 5]", "EACCES: link",
            "EPERM: unlink", "failed to write (os error 5)", "Access is denied.", "Отказано в доступе.",
            "Access to the path 'foo' is denied.", "System.UnauthorizedAccessException"] {
            assert_eq!(finished(true, "tool", 2, error), Some(PERMISSION), "{error}");
            assert_eq!(finished(false, "tool", 2, error), None);
            assert_eq!(finished(true, "tool", 0, error), None);
        }
        for other in ["test failed", "syntax error", "missing file", "errno 130", "WinError 50",
            "HTTP 403 Forbidden", "command not found", "unrelated code 13", "bad option: --EPERMISSION",
            "Permission denied (publickey).", "HTTP/1.1 403 Permission denied", "HTTP 403\nPermission denied"] {
            assert_eq!(finished(true, "tool", 13, other), None, "{other}");
        }
    }

    #[test]
    fn status_printed_after_a_command_is_only_a_hint() {
        let failure = "cannot stage file (errno 13)\nrun_exit:2\n";
        assert_eq!(finished(true, "tool; echo run_exit:$?", 0, failure), Some(PERMISSION));
        assert_eq!(finished(true, "cat log", 0, failure), None);
        assert_eq!(finished(true, "tool; echo run_exit:$?", 0, "errno 13\nrun_exit:0\n"), None);
        assert_eq!(finished(true, "tool; echo $?", 0, "syntax error\n2\n"), None);
    }

    #[test]
    fn network_hints_preserve_the_loopback_exception() {
        for error in ["curl: (6) Could not resolve host: docs.example", "getaddrinfo ENOTFOUND docs.example",
            "Failed to connect to example.com port 443", "Temporary failure in name resolution"] {
            assert_eq!(finished(true, "tool", 1, error), Some(NETWORK));
            assert_eq!(finished(false, "tool", 1, error), None);
        }
        for host in ["localhost:8181", "127.0.0.1", "[::1]:1234"] {
            assert_eq!(finished(true, "tool", 1, &format!("Failed to connect to {host}")), None);
        }
    }
}
