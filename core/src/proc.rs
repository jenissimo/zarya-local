//! Runs a program so that a stop really ends everything it has started. Both outputs come through one pipe.
use crate::wall::Wall;
use std::fs::File;
use std::io;
use std::path::Path;
use std::time::Duration;

// Bash, its sandbox probe and direct tool runs use this environment. The inference
// launcher is a separate trusted process, with its own configuration.
fn shell_variable(key: &std::ffi::OsStr) -> bool {
    let Some(key) = key.to_str() else { return false };
    #[cfg(windows)]
    let key = key.to_ascii_uppercase();
    matches!(&key[..],
        "PATH" | "HOME" | "USER" | "LOGNAME" | "SHELL" | "PWD" | "TEMP" | "TMP" | "TMPDIR"
        | "LANG" | "LANGUAGE" | "LC_ALL" | "LC_CTYPE" | "LC_MESSAGES" | "LC_TIME" | "LC_NUMERIC" | "TZ"
        | "TERM" | "NO_COLOR" | "USERPROFILE" | "USERNAME" | "HOMEDRIVE" | "HOMEPATH"
        | "SYSTEMDRIVE" | "SYSTEMROOT" | "WINDIR" | "COMSPEC" | "PATHEXT" | "NUMBER_OF_PROCESSORS"
        | "PROGRAMFILES" | "PROGRAMFILES(X86)" | "PROGRAMW6432" | "PROGRAMDATA" | "APPDATA" | "LOCALAPPDATA"
        | "COMMONPROGRAMFILES" | "COMMONPROGRAMFILES(X86)" | "COMMONPROGRAMW6432" | "PROCESSOR_ARCHITECTURE"
        | "MSYSTEM" | "MSYS2_PATH_TYPE" | "INCLUDE" | "LIB" | "LIBPATH" | "WINDOWSSDKDIR" | "WINDOWSSDKVERSION"
        | "VCINSTALLDIR" | "VCTOOLSINSTALLDIR" | "VSINSTALLDIR" | "CUDA_PATH" | "CUDA_HOME" | "CUDA_VISIBLE_DEVICES"
        | "SDKROOT" | "DEVELOPER_DIR" | "MACOSX_DEPLOYMENT_TARGET" | "CARGO_HOME" | "RUSTUP_HOME"
        | "CARGO_TARGET_DIR" | "GOPATH" | "GOROOT" | "JAVA_HOME" | "DOTNET_ROOT" | "VIRTUAL_ENV" | "CONDA_PREFIX"
        | "PYTHONUTF8" | "PYTHONIOENCODING" | "PYTHONDONTWRITEBYTECODE" | "XDG_CONFIG_HOME" | "XDG_DATA_HOME"
        | "XDG_CACHE_HOME"
    )
}

#[cfg(test)]
#[test]
fn shell_environment_is_opt_in() {
    for key in ["FOO", "MY_TOKEN", "GH_TOKEN", "SSH_AUTH_SOCK", "ZARYA_HOME", "GIT_ASKPASS",
                "BASH_ENV", "BASH_FUNC_f%%", "AWS_SECRET_ACCESS_KEY", "HTTP_PROXY", "LC_SECRET", "PYTHONPATH"] {
        assert!(!shell_variable(key.as_ref()), "{key}");
    }
    for key in ["PATH", "HOME", "SYSTEMROOT", "TMP", "LANG", "JAVA_HOME", "CARGO_HOME"] {
        assert!(shell_variable(key.as_ref()), "{key}");
    }
    assert_eq!(shell_variable("Path".as_ref()), cfg!(windows));
}

/// What to call the programs that a command has left behind.
fn telling(mut names: Vec<String>) -> Vec<String> {
    // They end by themselves some time, so nobody has to hear about them.
    const HELPERS: &[&str] = &["conhost", "mspdbsrv", "vctip", "vbcscompiler", "msbuild", "sccache", "git", "git-remote-https"];
    let plain = |name: &String| name.to_lowercase().trim_end_matches(".exe").to_string();
    names.retain(|name| !HELPERS.contains(&&plain(name)[..]));
    names.sort();
    names.dedup();
    // The shell around a program says nothing, but it may also be a loop of its own.
    let shell = |name: &String| ["bash", "sh"].contains(&&plain(name)[..]);
    if !names.iter().all(shell) {
        names.retain(|name| !shell(name));
    }
    names
}

#[cfg(windows)]
pub use win::{Child, alive, end, is_program};

#[cfg(windows)]
mod win {
    use super::*;
    #[cfg(not(zarya_host))]
    use std::{collections::BTreeMap, ffi::{OsStr, OsString, c_void}, os::windows::ffi::OsStrExt, ptr::{null, null_mut}};
    use std::os::windows::io::{AsRawHandle, OwnedHandle};
    use windows_sys::Win32::Foundation::*;
    #[cfg(not(zarya_host))]
    use windows_sys::Win32::System::JobObjects::*;
    use windows_sys::Win32::System::Threading::*;

    pub struct Child {
        process: HANDLE,
        /// Everything the program starts is in here, also what has lost its parent.
        job: HANDLE,
    }
    unsafe impl Send for Child {}
    unsafe impl Sync for Child {}

    enum Launch { Shell, Detached, Guarded }

    // The native Blood executable owns CreateProcessW. The caller
    // lends the pipe and PSEC handles, retaining both originals.
    #[cfg(zarya_host)]
    #[repr(C)]
    #[derive(Default)]
    struct Started { process: u64, job: u64 }

    #[cfg(zarya_host)]
    unsafe extern "C" {
        fn zarya_win_wait(process: u64, ms: u64, code: &mut u32) -> u32;
        fn zarya_win_id(process: u64) -> u32;
        fn zarya_win_active(job: u64) -> bool;
        fn zarya_win_left(job: u64, pids: *mut u32, capacity: usize) -> u32;
        fn zarya_win_kill(job: u64) -> u32;
        fn zarya_win_release(job: u64) -> u32;
        fn zarya_win_launch(
            tag: u8, explicit: bool,
            exe: *const u8, exe_len: usize, args: *const u8, units: usize,
            vars: *const u8, size: usize, cwd: *const u8, cwd_len: usize,
            bin: *const u8, bin_len: usize,
            input: u64, output: u64, security: u64, result: &mut Started,
        ) -> u32;
    }

    // A Python runner decodes its own subprocess pipes before our terminal
    // decoder sees anything. UTF-8 mode covers both ends, including text=True.
    // Scope this default to tool processes. Respect inherited encoding choices.
    #[cfg(not(zarya_host))]
    fn python_text_mode(env: &mut BTreeMap<OsString, OsString>) {
        for (key, value) in env.iter() {
            if key.eq_ignore_ascii_case(OsStr::new("PYTHONUTF8")) { return; }
            if key.eq_ignore_ascii_case(OsStr::new("PYTHONIOENCODING")) {
                let value = value.to_string_lossy();
                let encoding = value.split(':').next().unwrap_or_default();
                if !encoding.is_empty() && !encoding.eq_ignore_ascii_case("utf-8") && !encoding.eq_ignore_ascii_case("utf8") {
                    return;
                }
            }
        }
        env.insert("PYTHONUTF8".into(), "1".into());
    }

    #[cfg(not(zarya_host))]
    fn wide(text: impl AsRef<OsStr>) -> Vec<u16> {
        text.as_ref().encode_wide().chain([0]).collect()
    }

    /// The way programs built with Microsoft's runtime take a command line apart.
    #[cfg(not(zarya_host))]
    fn quoted(word: &str) -> String {
        if !word.is_empty() && !word.contains([' ', '\t', '\n', '"']) {
            return word.to_string();
        }
        let (mut out, mut slashes) = (String::from("\""), 0);
        for ch in word.chars() {
            match ch {
                '\\' => slashes += 1,
                '"' => {
                    out.extend(std::iter::repeat_n('\\', slashes + 1));
                    slashes = 0;
                }
                _ => slashes = 0,
            }
            out.push(ch);
        }
        out.extend(std::iter::repeat_n('\\', slashes));
        out + "\""
    }

    /// The program of a process.
    fn path(pid: u32) -> Option<String> {
        unsafe {
            let process = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid);
            let (mut name, mut size) = ([0u16; 1024], 1024);
            let good = !process.is_null() && QueryFullProcessImageNameW(process, 0, name.as_mut_ptr(), &mut size) != 0;
            if !process.is_null() {
                CloseHandle(process);
            }
            good.then(|| String::from_utf16_lossy(&name[..size as usize]))
        }
    }

    /// Ends a program of that folder with everything it has started. False if this process is something else.
    pub fn end(pid: u32, inside: &Path) -> bool {
        let Some(path) = path(pid) else { return false };
        let inside = format!("{}\\", inside.display()).to_lowercase();
        use std::os::windows::process::CommandExt;
        let Some(root) = std::env::var_os("SystemRoot") else { return false };
        path.to_lowercase().starts_with(&inside) && std::process::Command::new(Path::new(&root).join("System32/taskkill.exe"))
            .args(["/PID", &pid.to_string(), "/T", "/F"]).creation_flags(CREATE_NO_WINDOW)
            .output().is_ok_and(|out| out.status.success())
    }

    pub fn is_program(pid: u32, program: &Path) -> bool {
        let Some(path) = path(pid) else { return false };
        let (Ok(a), Ok(b)) = (std::fs::canonicalize(path), std::fs::canonicalize(program)) else { return false };
        a.as_os_str().eq_ignore_ascii_case(b.as_os_str())
    }

    pub fn alive(pid: u32) -> bool {
        unsafe {
            let process = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, 0, pid);
            let mut code = 0;
            let good = !process.is_null() && GetExitCodeProcess(process, &mut code) != 0 && code == STILL_ACTIVE as u32;
            if !process.is_null() {
                CloseHandle(process);
            }
            good
        }
    }

    impl Child {
        pub fn start(program: &Path, args: &[&str], cwd: &Path, vars: &[(&str, &str)], wall: Option<&Wall>) -> io::Result<(Child, File)> {
            let (reader, writer) = io::pipe()?;
            let child = Child::launch(program, args, cwd, vars, wall, writer.into(), Launch::Shell)?;
            Ok((child, File::from(OwnedHandle::from(reader))))
        }

        /// A program that goes on without us. It writes into the file.
        pub fn detach(program: &Path, args: &[&str], cwd: &Path, vars: &[(&str, &str)], log: File) -> io::Result<Child> {
            Child::launch(program, args, cwd, vars, None, log.into(), Launch::Detached)
        }

        /// Own the launcher's entire process tree until it reports a successful load.
        /// Closing the console during startup closes the job, including venv's Python child.
        pub fn guarded(program: &Path, args: &[&str], cwd: &Path, vars: &[(&str, &str)], log: File) -> io::Result<Child> {
            Child::launch(program, args, cwd, vars, None, log.into(), Launch::Guarded)
        }

        pub fn id(&self) -> u32 {
            #[cfg(not(zarya_host))]
            unsafe { GetProcessId(self.process) }
            #[cfg(zarya_host)]
            {
                let id = unsafe { zarya_win_id(self.process as u64) };
                crate::blood::check_trap();
                id
            }
        }

        #[cfg(zarya_host)]
        fn launch(program: &Path, args: &[&str], cwd: &Path, vars: &[(&str, &str)], wall: Option<&Wall>, writer: OwnedHandle, mode: Launch) -> io::Result<Child> {
            let nothing = File::open("NUL")?;
            let tag = match (&mode, wall) {
                (Launch::Shell, Some(_)) => 0,
                (Launch::Shell, None) => 1,
                (Launch::Guarded, None) => 2,
                (Launch::Detached, None) => 3,
                _ => return Err(io::Error::other("Unexpected process policy")),
            };
            let explicit = matches!(mode, Launch::Shell) && program.is_absolute()
                && program.extension().is_some_and(|ext| ext.eq_ignore_ascii_case("exe"));
            if wall.is_some() && !explicit {
                return Err(io::Error::new(io::ErrorKind::InvalidInput, "Protected tools require an absolute .exe path"));
            }
            let invalid = || io::Error::new(io::ErrorKind::InvalidInput, "Invalid process arguments");
            let exe = program.to_str().ok_or_else(invalid)?;
            let dir = cwd.to_str().ok_or_else(invalid)?;
            let bin = if matches!(mode, Launch::Shell) {
                crate::direct::blood_bin().unwrap_or(Path::new("")).to_str().ok_or_else(invalid)?
            } else { "" };
            let pack = |parts: &[&str]| -> io::Result<Vec<u8>> {
                let mut data = Vec::new();
                for word in parts {
                    if word.contains('\0') { return Err(invalid()); }
                    data.extend_from_slice(word.as_bytes());
                    data.push(0);
                }
                Ok(data)
            };
            let arguments = pack(args)?;
            let bindings = pack(&vars.iter().flat_map(|&(k,v)| [k,v]).collect::<Vec<_>>())?;
            let mut result = Started::default();
            // SAFETY: these buffers, handles and the caller-owned PSEC
            // object (when present) remain live until the synchronous call returns.
            let code = unsafe {
                zarya_win_launch(tag, explicit, exe.as_ptr(), exe.len(), arguments.as_ptr(), arguments.len(),
                    bindings.as_ptr(), bindings.len(), dir.as_ptr(), dir.len(), bin.as_ptr(), bin.len(),
                    nothing.as_raw_handle() as u64, writer.as_raw_handle() as u64,
                    wall.map_or(0, |p| p.handle() as u64), &mut result)
            };
            crate::blood::check_trap();
            if code != 0 { return Err(io::Error::from_raw_os_error(code as i32)); }
            if result.process == 0 || (result.job == 0) != matches!(mode, Launch::Detached) {
                return Err(io::Error::other("Invalid process handles"));
            }
            Ok(Child { process: result.process as HANDLE, job: result.job as HANDLE })
        }

        #[cfg(not(zarya_host))]
        fn launch(program: &Path, args: &[&str], cwd: &Path, vars: &[(&str, &str)], wall: Option<&Wall>, writer: OwnedHandle, mode: Launch) -> io::Result<Child> {
            let ours = !matches!(mode, Launch::Detached);
            let nothing = File::open("NUL")?;
            let mut line = quoted(&program.display().to_string());
            for arg in args {
                line.push(' ');
                line.push_str(&quoted(arg));
            }
            let mut whole: BTreeMap<OsString, OsString> = std::env::vars_os()
                .filter(|(key, _)| !matches!(mode, Launch::Shell) || shell_variable(key))
                .filter(|(key, _)| !vars.iter().any(|(name, _)| key.eq_ignore_ascii_case(OsStr::new(name))))
                .collect();
            whole.extend(vars.iter().map(|(name, value)| (name.into(), value.into())));
            if matches!(mode, Launch::Shell) {
                python_text_mode(&mut whole);
                #[cfg(feature = "blood")]
                if crate::direct::blood_bin().is_some() {
                    let key = whole.keys().find(|key| key.eq_ignore_ascii_case(OsStr::new("PATH"))).cloned().unwrap_or_else(|| "PATH".into());
                    let path = whole.entry(key).or_default();
                    *path = crate::direct::tool_path(std::mem::take(path));
                }
            }
            let mut block: Vec<u16> = Vec::new();
            for (name, value) in whole {
                block.extend(name.encode_wide().chain([b'=' as u16]).chain(value.encode_wide()).chain([0]));
            }
            block.push(0);
            unsafe {
                let mut child = Child { process: null_mut(), job: if ours { CreateJobObjectW(null(), null()) } else { null_mut() } };
                if ours {
                    child.limit(JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE);
                }
                let mut given = [nothing.as_raw_handle() as HANDLE, writer.as_raw_handle() as HANDLE];
                for handle in given {
                    SetHandleInformation(handle, HANDLE_FLAG_INHERIT, HANDLE_FLAG_INHERIT);
                }
                let mut size = 0;
                InitializeProcThreadAttributeList(null_mut(), 3, 0, &mut size);
                let mut room = vec![0usize; size.div_ceil(size_of::<usize>())];
                let list: LPPROC_THREAD_ATTRIBUTE_LIST = room.as_mut_ptr().cast();
                InitializeProcThreadAttributeList(list, 3, 0, &mut size);
                UpdateProcThreadAttribute(list, 0, PROC_THREAD_ATTRIBUTE_HANDLE_LIST as usize, given.as_mut_ptr().cast(), size_of_val(&given), null_mut(), null());
                // In the job from its first instruction on, so nothing can slip out.
                if ours {
                    UpdateProcThreadAttribute(list, 0, PROC_THREAD_ATTRIBUTE_JOB_LIST as usize, (&raw mut child.job).cast::<c_void>(), size_of::<HANDLE>(), null_mut(), null());
                }
                let rights = wall.map(Wall::handle);
                if let Some(rights) = &rights {
                    const SECURITY_ENVIRONMENT: usize = 35 | 0x20000;
                    if UpdateProcThreadAttribute(list, 0, SECURITY_ENVIRONMENT, (&raw const *rights).cast(), size_of::<HANDLE>(), null_mut(), null()) == 0 {
                        return Err(io::Error::last_os_error());
                    }
                }
                let mut info: STARTUPINFOEXW = std::mem::zeroed();
                info.lpAttributeList = list;
                info.StartupInfo.cb = size_of::<STARTUPINFOEXW>() as u32;
                info.StartupInfo.dwFlags = STARTF_USESTDHANDLES;
                (info.StartupInfo.hStdInput, info.StartupInfo.hStdOutput, info.StartupInfo.hStdError) = (given[0], given[1], given[1]);
                let mut made: PROCESS_INFORMATION = std::mem::zeroed();
                let flags = CREATE_NO_WINDOW | CREATE_UNICODE_ENVIRONMENT | EXTENDED_STARTUPINFO_PRESENT | CREATE_SUSPENDED | if ours { 0 } else { CREATE_NEW_PROCESS_GROUP };
                let application = (matches!(mode, Launch::Shell) && program.is_absolute()
                    && program.extension().is_some_and(|ext| ext.eq_ignore_ascii_case("exe"))).then(|| wide(program));
                let good = CreateProcessW(application.as_ref().map_or(null(), |p| p.as_ptr()), wide(&line).as_mut_ptr(), null(), null(), 1, flags, block.as_ptr().cast(), wide(cwd).as_ptr(), &info.StartupInfo, &mut made);
                let trouble = io::Error::last_os_error();
                DeleteProcThreadAttributeList(list);
                if good == 0 {
                    return Err(trouble);
                }
                child.process = made.hProcess;
                // Behind the wall Windows drops the job of the list without a word.
                let mut inside = 0;
                if ours {
                    IsProcessInJob(child.process, child.job, &mut inside);
                }
                if ours && inside == 0 && AssignProcessToJobObject(child.job, child.process) == 0 {
                    let trouble = io::Error::last_os_error();
                    TerminateProcess(child.process, 1);
                    CloseHandle(made.hThread);
                    return Err(trouble);
                }
                ResumeThread(made.hThread);
                CloseHandle(made.hThread);
                Ok(child)
            }
        }
    }

    #[cfg(zarya_host)]
    impl Child {
        // Each synchronous call borrows this Child's handles. Closing
        // remains the responsibility of Drop, once the last Arc is gone.
        pub fn wait(&self, time: Duration) -> Option<i32> {
            let mut code = 0;
            let ms = time.as_millis().min(u64::MAX as u128) as u64;
            let status = unsafe { zarya_win_wait(self.process as u64, ms, &mut code) };
            crate::blood::check_trap();
            (status == 0).then_some(code as i32)
        }

        pub fn kill(&self) {
            unsafe { zarya_win_kill(self.job as u64) };
            crate::blood::check_trap();
        }

        pub fn active_group(&self) -> bool {
            let active = unsafe { zarya_win_active(self.job as u64) };
            crate::blood::check_trap();
            active
        }

        pub fn left(&self) -> Vec<String> {
            let mut ids = [0u32; 256];
            let count = unsafe { zarya_win_left(self.job as u64, ids.as_mut_ptr(), ids.len()) };
            crate::blood::check_trap();
            telling(ids.into_iter().take(count as usize).filter_map(path)
                .map(|text| text.rsplit('\\').next().unwrap_or_default().to_string()).collect())
        }

        pub fn release(&self) {
            unsafe { zarya_win_release(self.job as u64) };
            crate::blood::check_trap();
        }
    }

    #[cfg(not(zarya_host))]
    impl Child {
        fn limit(&self, flags: u32) {
            unsafe {
                let mut info: JOBOBJECT_EXTENDED_LIMIT_INFORMATION = std::mem::zeroed();
                info.BasicLimitInformation.LimitFlags = flags;
                SetInformationJobObject(self.job, JobObjectExtendedLimitInformation, (&raw const info).cast(), size_of_val(&info) as u32);
            }
        }

        /// The exit code, or nothing if it is still running after that time.
        pub fn wait(&self, time: Duration) -> Option<i32> {
            unsafe {
                if WaitForSingleObject(self.process, time.as_millis().min(u32::MAX as u128 - 1) as u32) != WAIT_OBJECT_0 {
                    return None;
                }
                let mut code = 0;
                GetExitCodeProcess(self.process, &mut code);
                Some(code as i32)
            }
        }

        pub fn kill(&self) {
            unsafe { TerminateJobObject(self.job, 1) };
        }

        /// Unlike the display list, count every member, including unnamed helpers.
        /// A failed query cannot confirm the end of a process group.
        pub fn active_group(&self) -> bool {
            unsafe {
                let mut info: JOBOBJECT_BASIC_ACCOUNTING_INFORMATION = std::mem::zeroed();
                QueryInformationJobObject(self.job, JobObjectBasicAccountingInformation, (&raw mut info).cast(), size_of_val(&info) as u32, null_mut()) == 0
                    || info.ActiveProcesses != 0
            }
        }

        /// The names of the programs in it that still run. Not of those that end by themselves some time.
        pub fn left(&self) -> Vec<String> {
            #[repr(C)]
            struct List {
                all: u32,
                here: u32,
                ids: [usize; 256],
            }
            unsafe {
                let mut list: List = std::mem::zeroed();
                if QueryInformationJobObject(self.job, JobObjectBasicProcessIdList, (&raw mut list).cast(), size_of::<List>() as u32, null_mut()) == 0 {
                    return Vec::new();
                }
                let names = list.ids[..list.here.min(256) as usize].iter().filter_map(|&pid| path(pid as u32)).map(|path| path.rsplit('\\').next().unwrap_or_default().to_string()).collect();
                telling(names)
            }
        }

        /// After a normal end: what the program has left running on purpose, such as a server, may go on.
        pub fn release(&self) {
            self.limit(0);
        }
    }

    impl Drop for Child {
        fn drop(&mut self) {
            unsafe {
                if !self.job.is_null() {
                    CloseHandle(self.job);
                }
                if !self.process.is_null() {
                    CloseHandle(self.process);
                }
            }
        }
    }
}

#[cfg(unix)]
pub struct Child {
    pid: i32,
    left: std::sync::atomic::AtomicBool,
}
#[cfg(unix)]
pub fn end(_: u32, _: &Path) -> bool {
    false
}
#[cfg(unix)]
impl Child {
    /// A program that goes on without us. It writes into the file.
    pub fn detach(program: &Path, args: &[&str], cwd: &Path, vars: &[(&str, &str)], log: File) -> io::Result<Child> {
        use std::os::unix::process::CommandExt;
        let mut command = std::process::Command::new(program);
        command.args(args).current_dir(cwd).envs(vars.iter().copied()).process_group(0);
        command.stdin(std::process::Stdio::null()).stdout(log.try_clone()?).stderr(log);
        Ok(Child { pid: command.spawn()?.id() as i32, left: true.into() })
    }

    pub fn id(&self) -> u32 {
        self.pid as u32
    }

    pub fn start(program: &Path, args: &[&str], cwd: &Path, vars: &[(&str, &str)], _: Option<&Wall>) -> io::Result<(Child, File)> {
        use std::os::fd::OwnedFd;
        use std::os::unix::process::CommandExt;
        let (reader, writer) = io::pipe()?;
        let mut command = std::process::Command::new(program);
        command.args(args).current_dir(cwd).env_clear()
            .envs(std::env::vars_os().filter(|(key, _)| shell_variable(key)))
            .envs(vars.iter().copied()).process_group(0);
        command.stdin(std::process::Stdio::null()).stdout(writer.try_clone()?).stderr(writer);
        let pid = command.spawn()?.id() as i32;
        Ok((Child { pid, left: false.into() }, File::from(OwnedFd::from(reader))))
    }

    pub fn wait(&self, time: Duration) -> Option<i32> {
        let end = std::time::Instant::now() + time;
        let mut pause = Duration::from_millis(1);
        loop {
            let mut status = 0;
            if unsafe { libc::waitpid(self.pid, &mut status, libc::WNOHANG) } != 0 {
                return Some(if libc::WIFSIGNALED(status) { 128 + libc::WTERMSIG(status) } else { libc::WEXITSTATUS(status) });
            }
            if std::time::Instant::now() >= end {
                return None;
            }
            std::thread::sleep(pause);
            pause = (pause * 2).min(Duration::from_millis(20));
        }
    }

    pub fn kill(&self) {
        unsafe { libc::kill(-self.pid, libc::SIGKILL) };
    }

    /// Some containers never reap orphans. Zombies cannot change files.
    #[cfg(not(target_os = "macos"))]
    fn members(&self) -> io::Result<impl Iterator<Item = String> + '_> {
        Ok(std::fs::read_dir("/proc")?.flatten().filter_map(move |one| {
            // Like `17 (the name) S 1 17 ..`: state, parent, group.
            let bytes = std::fs::read(one.path().join("stat")).ok()?;
            let stat = String::from_utf8_lossy(&bytes);
            let (name, rest) = stat.split_once('(')?.1.rsplit_once(')')?;
            let mut rest = rest.split_whitespace();
            let alive = !matches!(rest.next()?, "Z" | "X");
            (alive && rest.nth(1)?.parse() == Ok(self.pid)).then(|| name.to_string())
        }))
    }

    /// Darwin has no /proc. Query just the group created by Command::process_group.
    #[cfg(target_os = "macos")]
    fn members(&self) -> io::Result<impl Iterator<Item = String> + '_> {
        let mut pids = [0i32; 256];
        // libproc takes a buffer size in bytes but returns the number of PIDs.
        let n = unsafe {
            libc::proc_listpgrppids(self.pid, pids.as_mut_ptr().cast(), size_of_val(&pids) as i32)
        };
        if n < 0 {
            return Err(io::Error::last_os_error());
        }
        let mut names = Vec::new();
        for &pid in pids.iter().take(n as usize).filter(|&&pid| pid > 0) {
            let mut info = std::mem::MaybeUninit::<libc::proc_bsdshortinfo>::uninit();
            let len = size_of_val(&info) as i32;
            // Read only a complete struct and confirm group membership after enumeration.
            let bytes = unsafe {
                libc::proc_pidinfo(pid, libc::PROC_PIDT_SHORTBSDINFO, 0, info.as_mut_ptr().cast(), len)
            };
            if bytes != len {
                if unsafe { libc::getpgid(pid) } == self.pid {
                    names.push(format!("pid {pid}"));
                }
                continue;
            }
            let info = unsafe { info.assume_init() };
            if info.pbsi_pgid == self.pid as u32 && info.pbsi_status != libc::SZOMB {
                let bytes = info.pbsi_comm.map(|b| b as u8);
                let end = bytes.iter().position(|b| *b == 0).unwrap_or(bytes.len());
                names.push(String::from_utf8_lossy(&bytes[..end]).into_owned());
            }
        }
        if names.is_empty() && (n == 0 || n as usize >= pids.len()) && self.group_exists() {
            // No usable snapshot. A live or inaccessible group cannot attest to a check.
            return Err(io::Error::other("Could not inspect process group"));
        }
        Ok(names.into_iter())
    }

    fn group_exists(&self) -> bool {
        (unsafe { libc::kill(-self.pid, 0) } == 0)
            || io::Error::last_os_error().raw_os_error() != Some(libc::ESRCH)
    }

    /// Avoid enumeration in the usual case, when the group no longer exists.
    pub fn active_group(&self) -> bool {
        self.group_exists() && self.members().map_or(true, |mut group| group.next().is_some())
    }

    pub fn left(&self) -> Vec<String> {
        if !self.group_exists() {
            return Vec::new();
        }
        match self.members() {
            Ok(names) => telling(names.collect()),
            Err(_) => vec![format!("process group {}", self.pid)],
        }
    }

    pub fn release(&self) {
        self.left.store(true, std::sync::atomic::Ordering::Relaxed);
    }
}
#[cfg(unix)]
impl Drop for Child {
    fn drop(&mut self) {
        if !self.left.load(std::sync::atomic::Ordering::Relaxed) {
            self.kill();
        }
    }
}

#[cfg(all(test, unix))]
mod tests {
    use super::*;

    #[test]
    fn track_redirected_background_job_after_shell_exit() {
        let (job, _pipe) = Child::start(
            Path::new("/bin/bash"), &["-c", "sleep 15 >/dev/null 2>&1 &"],
            &std::env::temp_dir(), &[], None,
        ).unwrap();
        assert_eq!(job.wait(Duration::from_secs(3)), Some(0));
        assert!(job.active_group());
        let start = std::time::Instant::now();
        while !job.left().iter().any(|name| name == "sleep") {
            assert!(start.elapsed() < Duration::from_secs(3), "{:?}", job.left());
            std::thread::sleep(Duration::from_millis(10));
        }
        job.kill();
        let start = std::time::Instant::now();
        while job.active_group() {
            assert!(start.elapsed() < Duration::from_secs(3), "{:?}", job.left());
            std::thread::sleep(Duration::from_millis(10));
        }
        job.release();
    }
}
