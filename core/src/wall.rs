//! Native file access and optional Windows process isolation. See ../../SECURITY.md
//! for shell behavior without PSEC and ZARYA_REQUIRE_SANDBOX.
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU32, Ordering};
use std::sync::{Arc, Mutex};

/// Which folders may be changed, for all threads.
#[derive(Clone)]
pub struct Access(Arc<Rules>);
struct Rules {
    open: Mutex<Vec<PathBuf>>,
    /// Counts the changes of `open`.
    version: AtomicU32,
    /// What /tmp is for the commands, and so for our own tools.
    temp: Mutex<PathBuf>,
    /// Somebody is there who can be asked.
    attended: bool,
    /// Closed also inside an open folder: what runs with all rights later, like our live extensions.
    kept: Vec<PathBuf>,
    /// Not even to read.
    secret: Vec<PathBuf>,
    /// Of the package managers. Behind the wall their own ones are empty every time.
    cache: Option<PathBuf>,
}

/// The real place of a path that may not exist yet, without links and `..`.
pub fn real(path: &Path) -> PathBuf {
    let mut rest = Vec::new();
    let mut at = path;
    loop {
        if let Ok(found) = at.canonicalize() {
            let mut found = simple(&found);
            found.extend(rest.iter().rev());
            return found;
        }
        match (at.parent(), at.file_name()) {
            (Some(up), Some(name)) => {
                rest.push(name.to_os_string());
                at = up;
            }
            _ => return path.into(),
        }
    }
}

/// Without the prefix that hardly any program understands.
fn simple(path: &Path) -> PathBuf {
    let text = path.to_string_lossy();
    match text.strip_prefix(r"\\?\UNC\") {
        Some(rest) => PathBuf::from(format!(r"\\{rest}")),
        None => PathBuf::from(text.strip_prefix(r"\\?\").unwrap_or(&text)),
    }
}

/// Whether `path` is `folder` or lies in it. By whole names, so D:\ab is not in D:\a.
pub(crate) fn within(path: &Path, folder: &Path) -> bool {
    #[cfg(unix)]
    { path.starts_with(folder) }
    #[cfg(windows)]
    {
        // Frequently called once per denied location for every search result.
        let mut parts = path.components();
        folder.components().all(|want| parts.next().is_some_and(|part| {
            let (a, b) = (part.as_os_str(), want.as_os_str());
            a.eq_ignore_ascii_case(b) || (!(a.is_ascii() && b.is_ascii())
                && a.to_string_lossy().to_lowercase() == b.to_string_lossy().to_lowercase())
        }))
    }
}

fn home() -> PathBuf {
    std::env::home_dir().map(|home| real(&home)).unwrap_or_default()
}

/// Folders that hold the system, the settings of every program or our own state.
fn system() -> Vec<PathBuf> {
    let vars = ["SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData", "APPDATA", "LOCALAPPDATA"];
    let mut all: Vec<PathBuf> = vec![real(&crate::state::home())];
    all.extend(vars.iter().filter_map(std::env::var_os).map(|path| real(Path::new(&path))));
    all.push(home().join("AppData"));
    if cfg!(unix) {
        all.extend(["/etc", "/usr", "/bin", "/lib", "/boot"].map(PathBuf::from));
    }
    #[cfg(target_os = "macos")]
    {
        // /etc canonicalizes to /private/etc. Keep ordinary projects under
        // ~/Library (including cloud storage) usable.
        all.extend(["/System", "/Library", "/private/etc"].map(PathBuf::from));
        all.push(home().join("Library/Keychains"));
    }
    all
}

/// A folder nobody may open for the agent: one of the system, or one that contains it, like a whole drive.
pub fn never(folder: &Path) -> bool {
    let folder = real(folder);
    let home = home();
    let state = real(&crate::state::home());
    // CI and portable installations can put HOME or ZARYA_HOME under TMPDIR.
    // The exception for ordinary scratch projects must not grant these roots.
    if folder.parent().is_none() || within(&home, &folder) || within(&folder, &state) || within(&state, &folder)
        || sensitive_paths(&home).iter().any(|path| within(&folder, path)) {
        return true;
    }
    let temp = real(&std::env::temp_dir());
    if folder != temp && within(&folder, &temp) {
        return false;
    }
    system().iter().any(|kept| within(&folder, kept) || within(kept, &folder))
}

/// Include standard and relocated profiles. Keep even absent paths for the
/// native tools: a credentials file may be created while the client is open.
fn sensitive_paths(home: &Path) -> Vec<PathBuf> {
    let configured = |key: &str| std::env::var_os(key).map(PathBuf::from).filter(|p| p.is_absolute());
    let store = crate::state::home();
    #[cfg(all(windows, feature = "blood"))]
    let mut paths = blood_secrets::collect(home, &store, configured)
        .unwrap_or_else(|| profile_paths(home, &store, configured));
    #[cfg(not(all(windows, feature = "blood")))]
    let mut paths = profile_paths(home, &store, configured);
    paths.sort();
    paths.dedup();
    for path in &mut paths {
        if path.exists() {
            *path = real(path);
        }
    }
    paths
}

#[cfg(all(windows, feature = "blood"))]
#[path = "blood_secrets.rs"]
mod blood_secrets;

fn profile_paths(home: &Path, store: &Path, configured: impl Fn(&str) -> Option<PathBuf>) -> Vec<PathBuf> {
    let mut paths: Vec<_> = [
        ".ssh", ".gnupg", ".aws", ".azure", ".kube", ".git-credentials", ".npmrc", ".netrc", "_netrc",
        ".pypirc", ".docker/config.json", ".cargo/credentials", ".cargo/credentials.toml", ".mozilla/firefox",
        ".local/share/keyrings", ".local/share/gh", ".local/share/gcloud",
    ].map(|name| home.join(name)).into();
    for config in [Some(home.join(".config")), configured("XDG_CONFIG_HOME")].into_iter().flatten() {
        paths.extend(["git/credentials", "gh", "gcloud", "glab-cli", "google-chrome", "chromium",
            "BraveSoftware/Brave-Browser", "microsoft-edge", "opera", "vivaldi", "mozilla/firefox"]
            .map(|name| config.join(name)));
    }
    if let Some(cargo) = configured("CARGO_HOME") {
        paths.extend([cargo.join("credentials"), cargo.join("credentials.toml")]);
    }
    if let Some(docker) = configured("DOCKER_CONFIG") {
        paths.push(docker.join("config.json"));
    }
    paths.extend(["GH_CONFIG_DIR", "CLOUDSDK_CONFIG", "AWS_SHARED_CREDENTIALS_FILE",
        "GOOGLE_APPLICATION_CREDENTIALS", "NPM_CONFIG_USERCONFIG", "NETRC"].into_iter().filter_map(&configured));
    #[cfg(windows)]
    {
        for roaming in [Some(home.join("AppData/Roaming")), configured("APPDATA")].into_iter().flatten() {
            paths.extend(["Microsoft/Credentials", "Microsoft/Protect", "Mozilla/Firefox/Profiles", "Opera Software",
                "GitHub CLI", "gh", "gcloud"].map(|name| roaming.join(name)));
        }
        for local in [Some(home.join("AppData/Local")), configured("LOCALAPPDATA")].into_iter().flatten() {
            paths.extend(["Microsoft/Credentials", "Google/Chrome/User Data", "Microsoft/Edge/User Data",
                "BraveSoftware/Brave-Browser/User Data", "Chromium/User Data"].map(|name| local.join(name)));
        }
    }
    #[cfg(target_os = "macos")]
    paths.extend(["Library/Keychains", "Library/Accounts", "Library/Safari", "Library/Application Support/Google/Chrome",
        "Library/Application Support/Firefox/Profiles", "Library/Application Support/BraveSoftware/Brave-Browser",
        "Library/Application Support/Microsoft Edge", "Library/Application Support/Chromium"].map(|name| home.join(name)));
    paths.push(store.join("iterations"));
    paths.push(store.join("network"));
    paths
}

impl Access {
    pub fn new(project: &Path, more: &[PathBuf], kept: &[PathBuf], cache: Option<PathBuf>, attended: bool) -> Access {
        let secret = sensitive_paths(&home());
        let open = [project.to_path_buf()].iter().chain(more).map(|dir| real(dir)).collect();
        Access(Arc::new(Rules { open: Mutex::new(open), version: 0.into(), temp: Mutex::new(real(&std::env::temp_dir())), attended, kept: kept.iter().map(|dir| real(dir)).collect(), secret, cache }))
    }

    pub fn open(&self) -> Vec<PathBuf> {
        self.0.open.lock().unwrap().clone()
    }

    /// Register the trusted store before cloning Access or creating the OS wall.
    pub(crate) fn protect_store(&mut self, path: &Path) -> Result<(), String> {
        let rules = Arc::get_mut(&mut self.0).ok_or("Access is already in use")?;
        let path = real(path);
        if !rules.secret.contains(&path) { rules.secret.push(path); }
        Ok(())
    }

    /// For the model and the screen.
    pub fn list(&self) -> String {
        self.open().iter().map(|dir| dir.display().to_string()).collect::<Vec<_>>().join(", ")
    }

    /// Where the package managers put what they load, as variables for the commands.
    pub fn caches(&self) -> Vec<(&'static str, String)> {
        let place = |name: &str| self.0.cache.as_ref().map(|dir| dir.join(name).display().to_string());
        [("npm_config_cache", "npm"), ("PIP_CACHE_DIR", "pip"), ("UV_CACHE_DIR", "uv"), ("YARN_CACHE_FOLDER", "yarn")].into_iter().filter_map(|(var, name)| Some((var, place(name)?))).collect()
    }

    pub fn version(&self) -> u32 {
        self.0.version.load(Ordering::SeqCst)
    }

    pub fn temp(&self) -> PathBuf {
        self.0.temp.lock().unwrap().clone()
    }
    pub fn set_temp(&self, temp: &Path) {
        *self.0.temp.lock().unwrap() = real(temp);
    }

    /// True if that is news.
    pub fn allow(&self, folder: &Path) -> bool {
        let folder = real(folder);
        let mut open = self.0.open.lock().unwrap();
        let news = !open.contains(&folder);
        if news {
            open.push(folder);
            self.0.version.fetch_add(1, Ordering::SeqCst);
        }
        news
    }

    /// Takes a folder back. The project itself stays.
    pub fn close(&self, folder: &Path) {
        let folder = real(folder);
        let mut at = 0;
        self.0.open.lock().unwrap().retain(|open| {
            at += 1;
            at == 1 || *open != folder
        });
        self.0.version.fetch_add(1, Ordering::SeqCst);
    }

    pub fn may_change(&self, path: &Path) -> bool {
        let path = real(path);
        if self.0.secret.iter().any(|dir| within(&path, dir)) {
            return false;
        }
        // The most exact entry decides.
        let depth = |dirs: &[PathBuf]| dirs.iter().filter(|dir| within(&path, dir)).map(|dir| dir.components().count()).max().unwrap_or(0);
        if within(&path, &self.temp()) {
            return true;
        }
        let open = depth(&self.0.open.lock().unwrap());
        open > 0 && open >= depth(&self.0.kept)
    }

    pub fn may_read(&self, path: &Path) -> bool {
        let path = real(path);
        !self.0.secret.iter().any(|dir| within(&path, dir))
    }

    /// What the model hears when it wants to change something else.
    pub fn refusal(&self, path: &Path) -> String {
        let folder = path.parent().unwrap_or(path);
        let next = if self.0.attended {
            format!("To ask the user, call access with {}.", serde_json::json!({ "path": folder.display().to_string(), "why": "..." }))
        } else {
            "Nobody is here to ask: do the task without it and say so at the end.".into()
        };
        format!("Not done: {} is outside the folders you may change ({}). {next}", path.display(), self.list())
    }
}

/// The bash for the agent, behind the wall if both can do it.
pub struct Guard {
    pub bash: PathBuf,
    pub wall: Option<Wall>,
    /// Why there is no wall, for the user.
    pub trouble: Option<String>,
    version: u32,
}

impl Guard {
    pub fn new(access: &Access) -> Guard {
        let version = access.version();
        let bashes = crate::shell::bashes();
        let first = bashes.first().cloned().unwrap_or("bash".into());
        let open = |trouble: String| Guard { bash: first.clone(), wall: None, trouble: Some(trouble).filter(|_| cfg!(windows)), version };
        if std::env::var("ZARYA_WALL").is_ok_and(|v| v == "0") {
            return open(tr!("it is switched off by ZARYA_WALL"));
        }
        let able: Vec<PathBuf> = bashes.into_iter().filter(|bash| knows_walls(bash)).collect();
        if able.is_empty() {
            return open(tr!("the installed Git Bash cannot work in it, 2.98 is needed. core/get-git.ps1 downloads it"));
        }
        let wall = match Wall::new(access) {
            Ok(wall) => wall,
            Err(why) => return open(why),
        };
        for bash in able {
            if let Some(temp) = probe(&bash, &wall) {
                access.set_temp(&temp);
                return Guard { bash, wall: Some(wall), trouble: None, version };
            }
        }
        open(tr!("Git Bash has not started in it"))
    }

    /// A new wall when the folders have changed. Programs that run already keep what they have.
    pub fn renew(&mut self, access: &Access) -> Result<(), String> {
        let version = access.version();
        if self.wall.is_none() || self.version == version {
            return Ok(());
        }
        let wall = Wall::new(access)?;
        let temp = probe(&self.bash, &wall).ok_or("the sandbox does not start again")?;
        // The old one takes its temporary files along when it goes.
        copy(&access.temp(), &temp);
        access.set_temp(&temp);
        (self.wall, self.version) = (Some(wall), version);
        Ok(())
    }
}

/// Whether the runtime of this bash was made for walls. An older one must not even be tried:
/// it dies there, and takes ordinary bashes that start at the same moment along.
fn knows_walls(bash: &Path) -> bool {
    const SIGN: &[u8] = b"GetAppContainerNamedObjectPath";
    let Some(dir) = bash.parent() else { return false };
    ["msys-2.0.dll", "../usr/bin/msys-2.0.dll"].iter().any(|name| {
        std::fs::read(dir.join(name)).is_ok_and(|data| data.windows(SIGN.len()).any(|part| part == SIGN))
    })
}

/// Whether this bash works behind the wall, and which folder it takes for /tmp.
fn probe(bash: &Path, wall: &Wall) -> Option<PathBuf> {
    use std::io::Read;
    const TRY: &str = "x=$(echo a | /usr/bin/cat); (exit 0) & wait; [ \"$x\" = a ] && cd /tmp && pwd -W";
    // One start in a hundred dies before it begins.
    for _ in 0..3 {
        let (child, mut pipe) = crate::proc::Child::start(bash, &["-c", TRY], &std::env::temp_dir(), &[], Some(wall)).ok()?;
        let code = child.wait(std::time::Duration::from_secs(5));
        if code.is_none() {
            child.kill();
        }
        let mut said = String::new();
        let _ = pipe.read_to_string(&mut said);
        let temp = PathBuf::from(said.trim());
        if code == Some(0) && temp.is_dir() {
            return Some(temp);
        }
    }
    None
}

fn copy(from: &Path, to: &Path) {
    for entry in std::fs::read_dir(from).into_iter().flatten().flatten() {
        let target = to.join(entry.file_name());
        match entry.file_type() {
            Ok(kind) if kind.is_dir() => {
                let _ = std::fs::create_dir_all(&target);
                copy(&entry.path(), &target);
            }
            Ok(kind) if kind.is_file() => drop(std::fs::copy(entry.path(), target)),
            _ => {}
        }
    }
}

/// Where Zarya runs on Linux, the container around it is the sandbox.
#[cfg(unix)]
pub struct Wall;
#[cfg(unix)]
impl Wall {
    pub fn new(_: &Access) -> Result<Wall, String> {
        Err(String::new())
    }
}

#[cfg(windows)]
/// Every folder at the top of the drives, because a grant for the drive itself does not reach them.
fn tops() -> (Vec<PathBuf>, Vec<PathBuf>) {
    use windows_sys::Win32::Storage::FileSystem::GetDriveTypeW;
    const FIXED: u32 = 3;
    let drives = (b'A'..=b'Z').map(|letter| format!("{}:\\", letter as char));
    let drives: Vec<PathBuf> = drives.filter(|root| unsafe { GetDriveTypeW(root.encode_utf16().chain([0]).collect::<Vec<_>>().as_ptr()) } == FIXED).map(PathBuf::from).collect();
    let folders = drives.iter().flat_map(|root| std::fs::read_dir(root).into_iter().flatten().flatten());
    // What even the user cannot list would spoil the whole policy.
    let folders = folders.filter(|entry| entry.file_type().is_ok_and(|t| t.is_dir())).map(|entry| entry.path()).filter(|dir| std::fs::read_dir(dir).is_ok());
    (folders.collect(), drives)
}

#[cfg(windows)]
fn sandbox_paths(access: &Access) -> (Vec<PathBuf>, Vec<PathBuf>, Vec<PathBuf>, Vec<PathBuf>) {
    let rules = &access.0;
    let mut open = access.open();
    // A folder that does not exist would spoil the policy.
    open.extend(rules.cache.iter().filter(|dir| std::fs::create_dir_all(dir).is_ok()).cloned());
    let (tops, drives) = tops();
    let read: Vec<PathBuf> = tops.into_iter().chain(rules.kept.iter().cloned()).filter(|dir| !open.contains(dir)).collect();
    let deny: Vec<_> = rules.secret.iter().filter(|path| path.exists()).cloned().collect();
    (open, read, deny, drives)
}

#[cfg(all(windows, zarya_host))]
#[path = "../windows/policy.rs"]
mod policy;
#[cfg(all(windows, zarya_host))]
pub use policy::Wall;
#[cfg(all(windows, not(zarya_host)))]
pub use win::Wall;

#[cfg(all(windows, not(zarya_host)))]
mod win {
    use super::*;
    use std::ffi::c_void;
    use std::ptr::null_mut;
    use windows_sys::Win32::Foundation::HANDLE;
    use windows_sys::Win32::System::LibraryLoader::{GetProcAddress, LOAD_LIBRARY_SEARCH_SYSTEM32, LoadLibraryExW};

    /// Rights for the programs started with it. They keep them when it is closed.
    pub struct Wall(HANDLE);
    unsafe impl Send for Wall {}
    unsafe impl Sync for Wall {}

    /// Not in every Windows 11, so it is looked up at run time.
    unsafe fn export<T: Copy>(name: &[u8]) -> Option<T> {
        unsafe {
            let dll: Vec<u16> = "processmodel.dll\0".encode_utf16().collect();
            let module = LoadLibraryExW(dll.as_ptr(), null_mut(), LOAD_LIBRARY_SEARCH_SYSTEM32);
            if module.is_null() {
                return None;
            }
            GetProcAddress(module, name.as_ptr()).map(|found| std::mem::transmute_copy(&found))
        }
    }

    impl Wall {
        pub fn new(access: &Access) -> Result<Wall, String> {
            type Create = unsafe extern "system" fn(*const c_void, u32, u32, *mut HANDLE) -> i32;
            type Supported = unsafe extern "system" fn(u32, *mut u8, *mut u32) -> i32;
            unsafe {
                let old = tr!("this Windows cannot lock programs in yet, a recent Windows 11 is needed");
                let supported: Supported = export(b"IsProcessSecurityEnvironmentVersionSupported\0").ok_or(&old[..])?;
                let create: Create = export(b"CreateProcessSecurityEnvironment\0").ok_or(&old[..])?;
                let (mut good, mut minor) = (0, 0);
                if supported(1, &mut good, &mut minor) < 0 || good == 0 || minor < 1 {
                    return Err(old);
                }
                let policy = policy(access);
                let mut handle = null_mut();
                let code = create(policy.as_ptr().cast(), policy.len() as u32, 0, &mut handle);
                if code < 0 { Err(tr!("Windows has not made it, code {}", format!("{code:#010x}"))) } else { Ok(Wall(handle)) }
            }
        }

        pub fn handle(&self) -> HANDLE {
            self.0
        }
    }

    impl Drop for Wall {
        fn drop(&mut self) {
            unsafe {
                if let Some(close) = export::<unsafe extern "system" fn(HANDLE)>(b"CloseProcessSecurityEnvironment\0") {
                    close(self.0);
                }
            }
        }
    }

    fn policy(access: &Access) -> Vec<u8> {
        let (open, read, deny, drives) = sandbox_paths(access);
        flat(&open, &read, &deny, &drives)
    }

    /// The policy is a FlatBuffer: tables that point to each other, every offset counted from its own place.
    fn flat(write: &[PathBuf], read: &[PathBuf], deny: &[PathBuf], list: &[PathBuf]) -> Vec<u8> {
        let mut out = vec![0; 8];
        out[4..8].copy_from_slice(b"PSEC");
        let root = table(&mut out, &[(0, &[1, 0, 1, 0]), (1, &[0; 4]), (4, &[0; 4]), (5, &[0; 4]), (6, &[0; 4]), (7, &[0; 4]), (8, &[0; 4])]);
        point(&mut out, 0, root.0);
        let none = string(&mut out, "");
        point(&mut out, root.1[1], none);
        for (slot, paths) in [(4, write), (5, read), (6, deny), (8, list)] {
            pad(&mut out, 4);
            let at = out.len();
            out.extend((paths.len() as u32).to_le_bytes());
            out.resize(at + 4 + 4 * paths.len(), 0);
            for (i, path) in paths.iter().enumerate() {
                let text = string(&mut out, &path.display().to_string());
                point(&mut out, at + 4 + 4 * i, text);
            }
            point(&mut out, root.1[slot], at);
        }
        // PSEC FilterAction: deny = 0, allow = 1. Deny external traffic in
        // both directions, retaining host_loopback for local dev servers.
        // Approved downloads run on the host, never by widening this wall.
        let net = table(&mut out, &[(1, &[0; 4]), (3, &[0; 4])]);
        point(&mut out, root.1[7], net.0);
        let outward = table(&mut out, &[(0, &[0])]);
        point(&mut out, net.1[1], outward.0);
        let inward = table(&mut out, &[(0, &[0]), (1, &[1])]);
        point(&mut out, net.1[3], inward.0);
        out
    }

    fn pad(out: &mut Vec<u8>, to: usize) {
        out.resize(out.len().next_multiple_of(to), 0);
    }
    fn point(out: &mut [u8], from: usize, to: usize) {
        out[from..from + 4].copy_from_slice(&((to - from) as u32).to_le_bytes());
    }
    fn string(out: &mut Vec<u8>, text: &str) -> usize {
        pad(out, 4);
        let at = out.len();
        out.extend((text.len() as u32).to_le_bytes());
        out.extend(text.as_bytes());
        out.push(0);
        at
    }
    /// Returns where the table is, and where each of its slots is. The widest fields come first.
    fn table(out: &mut Vec<u8>, fields: &[(usize, &[u8])]) -> (usize, [usize; 9]) {
        let slots = fields.iter().map(|(slot, _)| slot + 1).max().unwrap_or(0);
        let (mut places, mut size) = ([0usize; 9], 4);
        for (slot, value) in fields {
            size = usize::next_multiple_of(size, value.len());
            places[*slot] = size;
            size += value.len();
        }
        pad(out, 2);
        let about = out.len();
        out.extend(((4 + 2 * slots) as u16).to_le_bytes());
        out.extend((size as u16).to_le_bytes());
        for place in &places[..slots] {
            out.extend((*place as u16).to_le_bytes());
        }
        pad(out, 8);
        let at = out.len();
        out.extend(((at - about) as i32).to_le_bytes());
        out.resize(at + size, 0);
        for (slot, value) in fields {
            out[at + places[*slot]..][..value.len()].copy_from_slice(value);
        }
        (at, places.map(|place| at + place))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sensitive_files_are_closed_even_when_created_after_startup() {
        let root = real(&std::env::temp_dir()).join(format!("zarya-private-paths-{}", std::process::id()));
        std::fs::create_dir(&root).unwrap();
        let mut access = Access::new(&root, &[], &[], None, true);
        Arc::get_mut(&mut access.0).unwrap().secret = sensitive_paths(&root);
        for name in [".npmrc", ".pypirc", ".git-credentials", ".netrc", ".docker/config.json", ".cargo/credentials.toml",
                     ".config/gcloud/credentials.db", ".config/gh/hosts.yml", ".mozilla/firefox/profile/key4.db",
                     ".config/google-chrome/Default/Cookies", ".config/git/credentials"] {
            let file = root.join(name);
            std::fs::create_dir_all(file.parent().unwrap()).unwrap();
            std::fs::write(&file, "fixture").unwrap();
            assert!(!access.may_read(&file) && !access.may_change(&file), "{name}");
        }
        for name in [".npmrc.example", ".cargo/config.toml", ".config/gh-example/SETUP.txt"] {
            let file = root.join(name);
            assert!(access.may_read(&file) && access.may_change(&file), "{name}");
        }
        std::fs::remove_dir_all(&root).unwrap();
    }

    #[test]
    fn whole_names_and_real_places() {
        let root = real(&std::env::temp_dir()).join(format!("zarya-wall-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        for dir in ["a/sub", "ab", "a/lua", "other"] {
            std::fs::create_dir_all(root.join(dir)).unwrap();
        }
        let access = Access::new(&root.join("a"), &[], &[root.join("a/lua")], None, true);
        // Not the whole temporary folder, where this test lives.
        access.set_temp(&root.join("tmp"));
        let may = |path: &str| access.may_change(&root.join(path));
        assert!(may("a/x.txt") && may("a/new/deep/x.txt") && may("a/sub"));
        assert!(!may("ab/x.txt") && !may("other/x") && !may("x"));
        assert!(!may("a/lua/look.lua") && !may("a/lua"));
        // macOS can use either case-sensitive or case-insensitive volumes.
        assert_eq!(may("A/X.TXT"), cfg!(windows) || real(&root.join("A")) == real(&root.join("a")));
        #[cfg(windows)]
        {
            let link = std::process::Command::new("cmd").arg("/c").arg("mklink").arg("/J").arg(root.join("a").join("link")).arg(root.join("other")).output().unwrap();
            assert!(link.status.success() && !may("a/link/x.txt") && !may("a/link/new/x.txt"));
        }
        assert!(access.allow(&root.join("other")) && !access.allow(&root.join("other")) && may("other/x"));
        assert!(access.allow(&root.join("a/lua")) && may("a/lua/look.lua"));
        access.close(&root.join("other"));
        access.close(&root.join("a"));
        assert!(!may("other/x") && may("a/x") && may("tmp/x") && access.version() == 4);
        std::fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn some_folders_never() {
        let home = home();
        assert!(never(&home) && never(home.parent().unwrap()) && never(&home.join(".zarya")) && !never(&home.join("Documents")));
        #[cfg(target_os = "macos")]
        assert!(never(Path::new("/etc")) && never(Path::new("/System")) && never(&home.join("Library/Keychains")));
        assert!(!never(&std::env::temp_dir().join("x")) && (cfg!(unix) || never(&std::env::temp_dir())));
        if cfg!(windows) {
            assert!(never(Path::new("C:\\")) && never(Path::new("D:\\")) && never(&home.join("AppData/Roaming/x")) && never(Path::new("C:\\Windows\\Temp")) && !never(Path::new("D:\\Projects")));
        }
    }
}
