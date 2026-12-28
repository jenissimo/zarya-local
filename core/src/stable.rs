//! Optional benchmark presentation. The original Done still goes to keeper and --json.
use regex::Regex;
use std::sync::LazyLock;

pub fn stable_shell(text: &str) -> String {
    static CLOCK: LazyLock<Regex> = LazyLock::new(|| Regex::new(
        r"(?m)^([-dlcbps][rwxStTs-]{9}[.+@]? +[0-9]+ +\S+ +\S+ +[0-9]+ +(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec) +[0-9]{1,2} +)[0-2][0-9]:[0-5][0-9]( +)"
    ).unwrap());
    static SUITE: LazyLock<Regex> = LazyLock::new(|| Regex::new(
        r"(?m)^((?:=+ )?(?:Ran [0-9]+ tests?|[0-9]+ (?:passed|failed|errors?|skipped|warnings?|deselected|xfailed|xpassed)(?:, [0-9]+ (?:passed|failed|errors?|skipped|warnings?|deselected|xfailed|xpassed))*)) in [0-9]+(?:\.[0-9]+)?s(?: =+)?(\r?)$"
    ).unwrap());
    static TIME: LazyLock<Regex> = LazyLock::new(|| Regex::new(
        r"(?m)^(real|user|sys)\t[0-9]+m[0-9]+\.[0-9]+s(\r?)$"
    ).unwrap());
    let clock = CLOCK.replace_all(text, "$1<time>$2");
    let suite = SUITE.replace_all(&clock, "$1$2");
    TIME.replace_all(&suite, "$1\t<time>$2").into_owned()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn archived_variations() {
        for (a,b) in [
            ("-rwxr-xr-x 1 nobody nogroup 30768 Dec 26 16:17 mini", "-rwxr-xr-x 1 nobody nogroup 30768 Dec 26 17:19 mini"),
            ("2 passed, 57 errors in 2.54s", "2 passed, 57 errors in 2.82s"),
            ("Ran 96 tests in 0.179s", "Ran 96 tests in 0.175s"),
            ("real\t0m0.403s", "real\t0m0.346s"),
        ] {
            assert_eq!(stable_shell(a), stable_shell(b));
        }
    }

    #[test]
    fn preserve_diagnostics() {
        let raw = "-rwxr-xr-x 1 u g 300 Dec 26 16:17 mini\nline 10: type error\nexit:1\nRan 96 tests in 0.179s\n2 passed, 57 errors in 2.54s\nreal\t0m0.403s";
        let expected = "-rwxr-xr-x 1 u g 300 Dec 26 <time> mini\nline 10: type error\nexit:1\nRan 96 tests\n2 passed, 57 errors\nreal\t<time>";
        assert_eq!(stable_shell(raw), expected);
        assert_eq!(stable_shell(expected), expected);
        let other = "event 17:19\nerror: timed out in 2.54s\n2026-12-26\nFull output: /tmp/a.log";
        assert_eq!(stable_shell(other), other);
    }
}
