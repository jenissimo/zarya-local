//! Resolve the x64 MSVC compiler and its SDK for one direct child process.
use find_msvc_tools::{Env, EnvGetter, find_tool_with_env};
use std::env;
use std::path::{Path, PathBuf};

const VARIABLES: [&str; 4] = ["PATH", "LIB", "LIBPATH", "INCLUDE"];
type Compiler = (PathBuf, Vec<(&'static str, String)>);

// Restrict discovery to Visual Studio's COM registration and the registry.
// The default finder can execute cl.exe from PATH or vswhere.exe as a probe
// outside the sandbox. Neither probe is needed to look up an x64 installation.
struct Setup<'a> {
    version: Option<&'a str>,
}

impl EnvGetter for Setup<'_> {
    fn get_env(&self, name: &'static str) -> Option<Env> {
        match name {
            "VCToolsVersion" => self.version.map(Into::into).or_else(|| env::var_os(name))
                .filter(|s| s.to_str().is_some_and(numeric_version)),
            "WindowsSdkDir" | "WindowsSDKVersion" | "VSCMD_ARG_VCVARS_SPECTRE" => env::var_os(name),
            _ if VARIABLES.contains(&name) => env::var_os(name),
            _ => None,
        }.map(Env::Owned)
    }
}

fn numeric_version(name: &str) -> bool {
    name.split('.').all(|part| !part.is_empty() && part.bytes().all(|b| b.is_ascii_digit()))
}

// A pinned ...\MSVC\<version>\bin\Hostx64\x64\cl.exe may use a non-default toolset.
fn version(program: &Path) -> Option<&str> {
    let tools = program.ancestors().nth(4)?;
    if !tools.parent()?.file_name()?.eq_ignore_ascii_case("MSVC") {
        return None;
    }
    let name = tools.file_name()?.to_str()?;
    numeric_version(name).then_some(name)
}

pub(crate) fn discover(program: &Path) -> Option<Compiler> {
    let bare = program.as_os_str().eq_ignore_ascii_case("cl") || program.as_os_str().eq_ignore_ascii_case("cl.exe");
    if !bare && (!program.is_absolute() || !program.file_name()?.eq_ignore_ascii_case("cl.exe")) {
        return None;
    }
    let tool = find_tool_with_env("x64", "cl.exe", &Setup { version: version(program) })?;
    let installed = tool.path();
    if !installed.is_absolute() || !installed.is_file() {
        return None;
    }
    if !bare && !installed.canonicalize().ok()?.as_os_str().eq_ignore_ascii_case(program.canonicalize().ok()?) {
        return None;
    }
    let path = if bare { installed } else { program };
    // In a matching Developer Prompt keep its configured search order.
    if env::var("VSCMD_ARG_TGT_ARCH").as_deref() == Ok("x64")
        && env::var_os("VCToolsInstallDir").is_some_and(|root| Path::new(&root).is_absolute() && installed.starts_with(root))
        && ["INCLUDE", "LIB"].iter().all(|key| env::var_os(key).is_some_and(|s| !s.is_empty()))
    {
        return Some((path.to_owned(), Vec::new()));
    }
    let mut vars = Vec::new();
    for (key, value) in tool.env() {
        if let Some(&name) = VARIABLES.iter().find(|&&name| key.eq_ignore_ascii_case(name)) {
            vars.push((name, value.to_str()?.to_owned()));
        }
    }
    Some((path.to_owned(), vars))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn no_unsandboxed_compiler_or_installer_probe() {
        let setup = Setup { version: None };
        for key in ["VCINSTALLDIR", "VSTEL_MSBuildProjectFullPath", "ProgramFiles", "ProgramFiles(x86)"] {
            assert!(setup.get_env(key).is_none());
        }
        assert!(Setup { version: Some(r"C:\other") }.get_env("VCToolsVersion").is_none());
    }

    #[test]
    fn only_resolve_bare_or_installed_compilers() {
        for name in ["clang-cl.exe", r".\cl.exe", r"tools\cl.exe", r"C:\other-cl-on-disk\cl.exe"] {
            assert!(discover(Path::new(name)).is_none(), "{name}");
        }
        assert_eq!(version(Path::new(r"C:\VS\VC\Tools\MSVC\14.44.35207\bin\Hostx64\x64\cl.exe")), Some("14.44.35207"));
        assert_eq!(version(Path::new(r"C:\VS\VC\Tools\MSVC\..\bin\Hostx64\x64\cl.exe")), None);
    }

    #[test]
    fn bare_and_absolute_names_agree_if_installed() {
        let Some((path, vars)) = discover(Path::new("CL")) else { return };
        assert_eq!(discover(&path), Some((path, vars.clone())));
        for key in ["PATH", "LIB", "INCLUDE"] {
            assert!(vars.iter().any(|(name, value)| *name == key && !value.is_empty()) || env::var_os(key).is_some());
        }
    }
}
