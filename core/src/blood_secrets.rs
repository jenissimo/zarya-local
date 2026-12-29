// SPDX-License-Identifier: Apache-2.0
//! Windows protected profiles. Keep OS path discovery, sorting, deduplication
//! and canonicalization common to both builds.
use std::path::{Component, Path, PathBuf};

const CONFIG: &[&str] = &[
    "XDG_CONFIG_HOME", "CARGO_HOME", "DOCKER_CONFIG", "GH_CONFIG_DIR", "CLOUDSDK_CONFIG",
    "AWS_SHARED_CREDENTIALS_FILE", "GOOGLE_APPLICATION_CREDENTIALS", "NPM_CONFIG_USERCONFIG",
    "NETRC", "APPDATA", "LOCALAPPDATA",
];

unsafe extern "C" {
    fn zarya_secrets(input: *const u8, len: usize, output: *mut u8, room: usize) -> u64;
}

fn encode(out: &mut Vec<u8>, key: &str, path: &Path) -> Option<()> {
    // Windows verbatim joins have different normalization rules. Do not
    // silently approximate them, or replace an unpaired UTF-16 surrogate.
    if !path.is_absolute() || matches!(path.components().next(),
        Some(Component::Prefix(part)) if part.kind().is_verbatim()) {
        return None;
    }
    let value = path.to_str()?;
    if value.contains('\0') { return None; }
    out.extend_from_slice(key.as_bytes());
    out.push(0);
    out.extend_from_slice(value.as_bytes());
    out.push(0);
    Some(())
}

/// None selects the full native-OS path implementation, never an empty
/// or partially constructed set of protected locations.
pub(super) fn collect(home: &Path, store: &Path, configured: impl Fn(&str) -> Option<PathBuf>) -> Option<Vec<PathBuf>> {
    let mut input = Vec::new();
    encode(&mut input, "HOME", home)?;
    encode(&mut input, "STATE", store)?;
    for &key in CONFIG {
        if let Some(path) = configured(key) {
            encode(&mut input, key, &path)?;
        }
    }
    let fill = |output: &mut [u8]| {
        // SAFETY: both slices are local, disjoint and borrowed synchronously.
        let n = unsafe { zarya_secrets(input.as_ptr(), input.len(), output.as_mut_ptr(), output.len()) };
        crate::blood::check_trap();
        n as usize
    };
    let mut output = vec![0; 8192];
    let n = fill(&mut output);
    if n == 0 || n > 16 * 1024 * 1024 { return None; }
    if n > output.len() {
        output.resize(n, 0);
        if fill(&mut output) != n { return None; }
    }
    let list = std::str::from_utf8(&output[..n]).ok()?.strip_suffix('\0')?;
    list.split('\0').map(|s| Path::new(s).is_absolute().then(|| PathBuf::from(s))).collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::windows::ffi::OsStringExt;

    #[test]
    fn windows_profiles_match_for_every_subset_of_relocated_roots() {
        let home = Path::new(r"C:\Пользователи\Jane Doe");
        let state = Path::new(r"D:\профили\заря");
        for mask in 0..(1usize << CONFIG.len()) {
            let configured = |key: &str| {
                let index = CONFIG.iter().position(|&s| s == key).unwrap();
                (mask & (1 << index) != 0).then(|| PathBuf::from(format!(r"E:\config\Место {index}\")))
            };
            let mut expected = super::super::profile_paths(home, state, configured);
            let mut actual = collect(home, state, configured).unwrap();
            expected.sort();
            actual.sort();
            assert_eq!(expected, actual, "relocations {mask:#x}");
        }
    }

    #[test]
    fn long_unicode_and_unc_profiles_do_not_truncate_the_deny_list() {
        let home = PathBuf::from(format!(r"\\host\share\{}\用户", "длинная папка/".repeat(40)));
        let state = Path::new(r"D:/test/");
        let configured = |_: &str| Some(PathBuf::from(r"\\files\users\中文\config"));
        let mut expected = super::super::profile_paths(&home, state, configured);
        let mut actual = collect(&home, state, configured).unwrap();
        expected.sort();
        actual.sort();
        assert_eq!(expected, actual);
    }

    #[test]
    fn ambiguous_or_non_unicode_profiles_require_the_os_implementation() {
        let base = Path::new(r"C:\profile");
        let odd = PathBuf::from(std::ffi::OsString::from_wide(&[67, 58, 92, 0xd800]));
        for path in [odd, PathBuf::from(r"\\?\C:\profile"), PathBuf::from("relative")] {
            assert!(collect(base, base, |_| Some(path.clone())).is_none());
        }
    }
}
