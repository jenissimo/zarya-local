// SPDX-License-Identifier: Apache-2.0
//! Compile the search grammar in Blood. Directory traversal, access checks,
//! smart case, rule precedence and cancellation stay with the caller.
use crate::blood::check_trap;
use regex::{Regex, RegexBuilder};
use std::sync::OnceLock;

#[repr(C)]
#[derive(Default)]
struct GlobPlan {
    dirs: u64,
    star: u64,
    width: u8,
    simple: bool,
}
const _: () = assert!(size_of::<GlobPlan>() == 24 && align_of::<GlobPlan>() == 8);

unsafe extern "C" {
    fn zarya_glob(pattern: *const u8, len: usize, braces: bool, plan: &mut GlobPlan,
                  dst: *mut u8, cap: usize) -> u64;
    fn zarya_glob_match(plan: &GlobPlan, pattern: *const u8, len: usize,
                        text: *const u8, size: usize, fold: bool) -> bool;
}

fn translate(pattern: &str, braces: bool) -> (GlobPlan, String) {
    let mut plan = GlobPlan::default();
    // Start near the usual size. Blood returns the required length when
    // there was not enough room, without ever exposing a partial expression.
    let mut dst = vec![0; pattern.len() + 32];
    loop {
        // SAFETY: the pattern is immutable and both outputs are disjoint,
        // exclusively borrowed for this call. Layout follows --emit-header.
        let used = unsafe {
            zarya_glob(pattern.as_ptr(), pattern.len(), braces, &mut plan, dst.as_mut_ptr(), dst.len())
        };
        check_trap();
        let used = usize::try_from(used).expect("Blood glob length");
        if used <= dst.len() {
            dst.truncate(used);
            return (plan, String::from_utf8(dst).expect("Blood glob UTF-8"));
        }
        dst.resize(used, 0);
    }
}

pub(super) struct Matcher {
    simple: Option<(GlobPlan, Box<str>)>,
    regex: OnceLock<Regex>,
    source: String,
    fold: bool,
}

pub(super) fn compile(pattern: &str, braces: bool, fold: bool) -> Result<Matcher, regex::Error> {
    let (plan, source) = translate(pattern, braces);
    // Only bounded literals and star globs are guaranteed to produce a
    // valid, small regex. Surface every other build error at the usual time.
    if plan.simple && pattern.len() <= 256 && (!fold || pattern.is_ascii()) {
        return Ok(Matcher {
            simple: Some((plan, pattern.into())),
            regex: OnceLock::new(),
            source,
            fold,
        });
    }
    let regex = RegexBuilder::new(&source).case_insensitive(fold).build()?;
    Ok(Matcher { simple: None, regex: OnceLock::from(regex), source: String::new(), fold })
}

impl Matcher {
    pub(super) fn is_match(&self, text: &str) -> bool {
        if let Some((plan, pattern)) = &self.simple
            && (!self.fold || text.is_ascii())
        {
            // Most names rejected by an exact filename query need no FFI.
            // Unicode folding can change length, hence the ASCII guard above.
            if plan.width == 0 && plan.dirs == 0 && pattern.len() != text.len() {
                return false;
            }
            // SAFETY: read-only borrows of UTF-8 slices and the descriptor
            // produced for this exact pattern. No pointer escapes the call.
            let matched = unsafe {
                zarya_glob_match(plan, pattern.as_ptr(), pattern.len(), text.as_ptr(), text.len(), self.fold)
            };
            check_trap();
            return matched;
        }
        // Unicode simple folding also pairs some ASCII letters with non-ASCII
        // scalars, e.g. s with the long s. Build at most once per rule.
        self.regex.get_or_init(|| {
            RegexBuilder::new(&self.source).case_insensitive(true).build().expect("bounded simple glob")
        }).is_match(text)
    }
}

#[cfg(test)]
mod tests {
    use super::super::glob;
    use super::*;

    fn reference(pattern: &str, braces: bool, fold: bool) -> Result<Regex, regex::Error> {
        RegexBuilder::new(&glob(pattern, braces)).case_insensitive(fold).build()
    }

    #[test]
    fn regex_source_matches_rust() {
        let check = |s: &str| {
            for braces in [false, true] {
                assert_eq!(translate(s, braces).1, glob(s, braces), "{s:?} braces={braces}");
            }
        };
        check(r"\.+*?()|[]{}^$#&-~");
        check(r"[!&&&&&[\\]{a,{б,中},z}/**/*?.txt");
        check(&"[".repeat(512));
        check(&"{".repeat(512));
        check(&"?*a**/".repeat(512));
        check(std::str::from_utf8(&(0u8..128).collect::<Vec<_>>()).unwrap());
        let chars: Vec<_> = "ab/*?{,}[]!^&-#\\$~\nßЯ中😀".chars().collect();
        let mut state = 7u32;
        for i in 0..5000 {
            let mut pattern = String::new();
            for _ in 0..i % 49 {
                state = state.wrapping_mul(1664525).wrapping_add(1013904223);
                pattern.push(chars[(state >> 16) as usize % chars.len()]);
            }
            check(&pattern);
        }
    }

    #[test]
    fn exact_star_and_regex_parity() {
        let paths = [
            "", "x", "xx", "src", "src/", "src/x", "src/foo/", "src/ab.rs", "src/Заря.rs", "src/a.RS",
            "SRC/ab.rs", "src/d/abc.rs", "src/x\nz/ab.rs", "src/x\n.rs", "src/d/.rs", "src/.rs",
            "src/d/ab\n.rs", ".rs", ".rſ", "x.rſ", "K", "k", "K", "ß", "ТЕСТ", "тест", "中",
            "foo\nbar", "foo/bar", "foooobar", "x/ab/xy", "é😀", "éX😀", "Ж/中🙂", "foo/.git",
            "a+b#-(x)", "file[", "\\", "foo{bar", "a\n", "foo/x/bar", "/", "\n", "\0",
        ];
        for pattern in [
            "", "*", "**", "***", "*/", "x*x", "*x", "x*", "*.rs", "src/*", "src/*.rs", "src/**",
            "src/**/ab.rs", "src/**/a*.rs", "src/**/*.rs", "**/a*", "**/*.rs", "**/", "**/x/y",
            "src/**/x/*", "src/**/**/x", "src/**/x**", "**/.*", "src/**.rs", "src/**/", "src/*/ab.rs",
            "src/**/a?*.rs", "src/*.*", "src/**/?*", "src/*/*.rs", "src/**/**/*.rs", "foo*bar",
            "foo**bar", "k", "*.rſ", "тест", "é*😀", "**/中*", "Ж/**/中*", "[a-z]", "[]x]", "[!]",
            "[z-a]", "[^]", r"[\\&&]", "*.{{x,y},rs}", r"\*", "[", "\\", "a+b#-(x)", "foo{bar",
            "{foo,bar}", "{foo,bar", "file[", "{x,{foo,bar}", "*\n", "\0", r"a\?x", r"\\",
        ] {
            for braces in [false, true] {
                for fold in [false, true] {
                    match (reference(pattern, braces, fold), compile(pattern, braces, fold)) {
                        (Ok(rust), Ok(blood)) => {
                            for path in paths {
                                assert_eq!(rust.is_match(path), blood.is_match(path),
                                    "{pattern:?} {path:?} braces={braces} fold={fold}");
                            }
                        }
                        (Err(a), Err(b)) => assert_eq!(a.to_string(), b.to_string()),
                        _ => panic!("inconsistent compilation for {pattern:?}"),
                    }
                }
            }
        }
    }

    #[test]
    #[ignore = "release benchmark: compare precompiled matchers and preparation separately"]
    fn find_speed() {
        use std::hint::black_box;
        use std::time::Instant;

        let names: Vec<_> = (0..100_000).map(|i| {
            let extension = ["rs", "md", "txt", "json", "RS"][i % 5];
            format!("file_{i:06}.{extension}")
        }).collect();
        let paths: Vec<_> = names.iter().enumerate().map(|(i, name)| {
            format!("{}/d{}/{name}", if i % 3 == 1 { "lib" } else { "src" }, i % 87)
        }).collect();
        for pattern in ["*.rs", "file_0*", "Cargo.toml", "src/**/*.rs", "src/**", "*.{rs,md}"] {
            let items = if pattern.contains('/') { &paths } else { &names };
            let rust = reference(pattern, true, true).unwrap();
            let blood = compile(pattern, true, true).unwrap();
            let expected = items.iter().filter(|s| rust.is_match(s)).count();
            let mut timings = [vec![], vec![]];
            for i in 0..15 {
                for arm in [i % 2, (i + 1) % 2] {
                    let t = Instant::now();
                    let count = if arm == 0 {
                        items.iter().filter(|s| rust.is_match(black_box(s))).count()
                    } else {
                        items.iter().filter(|s| blood.is_match(black_box(s))).count()
                    };
                    let ms = t.elapsed().as_secs_f64() * 1000.0;
                    assert_eq!(expected, count);
                    if i >= 3 { timings[arm].push(ms); }
                }
            }
            let medians = timings.map(|mut values| {
                values.sort_by(f64::total_cmp);
                (values[5] + values[6]) / 2.0
            });
            eprintln!("{pattern} {expected} hits/100k, Rust / Blood {medians:.3?} ms");
        }
        for arm in 0..2 {
            let t = Instant::now();
            for _ in 0..1000 {
                for pattern in ["*.rs", "file_0*", "Cargo.toml", "src/**/*.rs", "src/**"] {
                    if arm == 0 {
                        black_box(reference(pattern, true, true).unwrap());
                    } else {
                        black_box(compile(pattern, true, true).unwrap());
                    }
                }
            }
            eprintln!("arm={arm}, prepare 5000 ASCII glob filters: {:?}", t.elapsed());
        }
    }
}
