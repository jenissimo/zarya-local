//! One anonymous HTTPS GET per approved hop. No shell, project tools,
// curlrc, ambient proxies, credentials, automatic redirects or file options.
use crate::agent::Control;
use std::io::Read;
use std::net::{Ipv4Addr, ToSocketAddrs};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

pub struct Url {
    pub host: String,
    pub full: String,
}

impl Url {
    pub fn parse(input: &str) -> Result<Self, String> {
        let invalid = "fetch requires an HTTPS URL with an exact DNS name, standard port, no credentials or fragment. Encode spaces.";
        if input.len() > 8192 || !input.bytes().all(|b| b.is_ascii_graphic()) || input.contains(['\\', '#', '"', '<', '>']) {
            return Err(invalid.into());
        }
        let rest = input.strip_prefix("https://").ok_or(invalid)?;
        let at = rest.find(['/', '?']).unwrap_or(rest.len());
        let (authority, path) = rest.split_at(at);
        let host = authority.strip_suffix(":443").unwrap_or(authority).to_ascii_lowercase();
        if !valid_host(&host) { return Err(invalid.into()); }
        let full = format!("https://{host}{path}");
        Ok(Self { host, full })
    }
}

pub fn valid_host(host: &str) -> bool {
    host.len() <= 253 && host.contains('.') && !host.ends_with(".localhost") && !host.ends_with(".local")
        && host.rsplit('.').next().is_some_and(|t| t.len() >= 2 && t.bytes().all(|b| b.is_ascii_lowercase()))
        && host.split('.').all(|part| (1..=63).contains(&part.len())
            && !part.starts_with('-') && !part.ends_with('-')
            && part.bytes().all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-'))
}

// Pick one IPv4 answer and pin the connection to it. VPN clients can return
// synthetic 198.18/15 addresses. TLS still verifies the original DNS name.
fn allowed(addr: Ipv4Addr) -> bool {
    !addr.is_private() && !addr.is_loopback() && !addr.is_link_local() && !addr.is_documentation()
        && !matches!(addr.octets(), [0 | 224..=255, ..] | [100, 64..=127, ..] | [192, 0, 0, _] | [192, 88, 99, _])
}

pub enum Response {
    Redirect(Url),
    Data(Vec<u8>),
}

fn response(mut bytes: Vec<u8>, limit: usize) -> Result<Response, String> {
    let missing = "Invalid HTTPS response metadata";
    let split = bytes.iter().rposition(|&b| b == b'\n').ok_or(missing)?;
    let info: serde_json::Value = serde_json::from_slice(&bytes[split + 1..]).map_err(|_| missing)?;
    match info["http_code"].as_u64().ok_or(missing)? {
        301 | 302 | 303 | 307 | 308 => Ok(Response::Redirect(Url::parse(
            info["redirect_url"].as_str().ok_or("Redirect without an HTTPS URL")?
        )?)),
        200..=205 if split <= limit => {
            bytes.truncate(split);
            Ok(Response::Data(bytes))
        }
        200..=205 => Err("Download exceeds the size limit".into()),
        code => Err(format!("HTTPS GET returned HTTP {code}")),
    }
}

fn system_curl() -> Result<Command, String> {
    #[cfg(windows)]
    let file = {
        use std::os::windows::ffi::OsStringExt;
        use windows_sys::Win32::System::SystemInformation::GetSystemDirectoryW;
        let mut buf = [0u16; 1024];
        let n = unsafe { GetSystemDirectoryW(buf.as_mut_ptr(), buf.len() as u32) } as usize;
        if n == 0 || n >= buf.len() { return Err("Windows system directory unavailable".into()); }
        std::path::PathBuf::from(std::ffi::OsString::from_wide(&buf[..n])).join("curl.exe")
    };
    #[cfg(unix)]
    let file = std::path::PathBuf::from("/usr/bin/curl");
    if !file.is_file() { return Err("System curl is unavailable".into()); }
    let mut cmd = Command::new(&file);
    cmd.current_dir(file.parent().unwrap()).env_clear();
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(windows_sys::Win32::System::Threading::CREATE_NO_WINDOW);
        let windows = file.parent().unwrap().parent().unwrap();
        cmd.env("SystemRoot", windows).env("WINDIR", windows);
    }
    Ok(cmd)
}

pub fn get(url: &Url, limit: usize, control: &Control, progress: &dyn Fn(String)) -> Result<Response, String> {
    if url.host.ends_with(".invalid") { return Err("Reserved .invalid domain".into()); }
    let cancelled = || control.stopped() || control.hurried();
    if cancelled() { return Err("Download cancelled".into()); }
    let mut cmd = system_curl()?;
    let host = url.host.clone();
    let (tx, rx) = std::sync::mpsc::channel();
    std::thread::spawn(move || {
        let address = (host.as_str(), 443).to_socket_addrs().ok().and_then(|mut iter| iter.find_map(|a|
            match a.ip() { std::net::IpAddr::V4(ip) if allowed(ip) => Some(ip), _ => None }));
        let _ = tx.send(address);
    });
    let started = Instant::now();
    let tick = Duration::from_millis(100);
    let ip = loop {
        if cancelled() { return Err("Download cancelled".into()); }
        match rx.recv_timeout(tick) {
            Ok(Some(ip)) => break ip,
            Err(std::sync::mpsc::RecvTimeoutError::Timeout) if started.elapsed().as_secs() < 12 => {}
            _ => return Err("No permitted IPv4 address for this host".into()),
        }
    };
    if cancelled() { return Err("Download cancelled".into()); }
    let mut child = cmd.args([
        "--disable", "--silent", "--proto", "=https", "--noproxy", "*", "--globoff", "--ipv4",
        "--resolve", &format!("{}:443:{ip}", url.host), "--connect-timeout", "15", "--max-time", "900",
        "--speed-limit", "100", "--speed-time", "45",
        "--max-filesize", &limit.to_string(), "--write-out", "\n%{json}", "--url", &url.full,
    ]).stdin(Stdio::null()).stderr(Stdio::null()).stdout(Stdio::piped())
        .spawn().map_err(|e| format!("Cannot start system curl: {e}"))?;
    let mut stdout = child.stdout.take().unwrap();
    let (tx, rx) = std::sync::mpsc::sync_channel(4);
    std::thread::spawn(move || {
        let mut buf = [0; 65536];
        loop {
            match stdout.read(&mut buf) {
                Ok(0) => break,
                Ok(n) => if tx.send(Ok(buf[..n].to_vec())).is_err() { break; },
                Err(_) => { let _ = tx.send(Err("Cannot read the response")); break; }
            }
        }
    });
    let mut data = Vec::new();
    let mut update = Instant::now();
    let error = loop {
        if cancelled() { break Some("Download cancelled"); }
        if started.elapsed().as_secs() > 920 { break Some("Download timed out"); }
        match rx.recv_timeout(tick) {
            Ok(Ok(chunk)) => {
                if data.len() + chunk.len() > limit + 65536 { break Some("Download exceeds the size limit"); }
                data.extend_from_slice(&chunk);
            }
            Ok(Err(e)) => break Some(e),
            Err(std::sync::mpsc::RecvTimeoutError::Timeout) => {}
            Err(std::sync::mpsc::RecvTimeoutError::Disconnected) => break None,
        }
        if update.elapsed() > Duration::from_millis(400) {
            progress(format!("GET {}  {}", url.host, crate::tools::size(data.len())));
            update = Instant::now();
        }
    };
    if error.is_some() { let _ = child.kill(); }
    let status = child.wait().map_err(|e| e.to_string())?;
    if let Some(e) = error { return Err(e.into()); }
    match status.code() {
        Some(0) => response(data, limit),
        Some(63) => Err("Download exceeds the size limit".into()),
        _ => Err(format!("HTTPS GET failed for {} ({status})", url.host)),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn only_unambiguous_https_origins_and_pinned_addresses() {
        assert_eq!(Url::parse("https://Docs.Example.com:443/a%20b").unwrap().full, "https://docs.example.com/a%20b");
        for bad in ["http://example.com", "file:///test", "https://example.com:80/", "https://example.com@evil.com",
            "https://example.com\\@evil.com", "https://.example.com", "https://localhost", "https://test.localhost",
            "https://127.1", "https://[::1]/", "https://0177.0.0.1", "https://192.168.0.1", "https://2130706433/",
            "https://example.com/\rtest", "https://-evil.com", "https://evil.com#fragment", "https://example.com./"] {
            assert!(Url::parse(bad).is_err(), "{bad}");
        }
        for ip in ["0.0.0.0","127.0.0.1","100.64.0.1","10.1.2.3","192.168.0.1","169.254.169.254","172.31.0.1","224.0.0.1","255.255.255.255"] {
            assert!(!allowed(ip.parse().unwrap()), "{ip}");
        }
        assert!(allowed("1.1.1.1".parse().unwrap()));
    }
    #[test]
    fn metadata_is_separate_from_an_untrusted_body() {
        let data = b"\0abc\n{\"http_code\":200}".to_vec();
        assert!(matches!(response(data.clone(), 4), Ok(Response::Data(d)) if d == b"\0abc"));
        assert!(response(data, 3).is_err());
        for bad in ["302", "404", "206"] {
            assert!(response(format!("\n{{\"http_code\":{bad},\"redirect_url\":\"http://bad.com/\"}}").into(), 10).is_err());
        }
    }
}
