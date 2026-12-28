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

// Only a complete, successful response head can supply a denominator. Skip
// informational responses and never take a length from a trailer or a redirect.
fn content_length(head: &[u8]) -> Option<usize> {
    let mut lines = head.split_inclusive(|&b| b == b'\n')
        .filter(|line| line.ends_with(b"\n")).map(|line| line.trim_ascii_end());
    loop {
        let status = lines.next()?.strip_prefix(b"HTTP/")?;
        let code = status.split(|&b| b == b' ').nth(1)?;
        if code.len() != 3 || !code.iter().all(u8::is_ascii_digit) { return None; }
        if code[0] == b'1' {
            while !lines.next()?.is_empty() {}
            continue;
        }
        if &code[..2] != b"20" || code[2] > b'5' { return None; }
        let mut total = None;
        loop {
            let line = lines.next()?;
            if line.is_empty() { return total; }
            let colon = line.iter().position(|&b| b == b':')?;
            let name = &line[..colon];
            if name.eq_ignore_ascii_case(b"transfer-encoding") { return None; }
            if name.eq_ignore_ascii_case(b"content-length") {
                let value = line[colon + 1..].trim_ascii();
                if total.is_some() || !value.iter().all(u8::is_ascii_digit) { return None; }
                total = Some(std::str::from_utf8(value).ok()?.parse().ok()?);
            }
        }
    }
}

#[derive(Default)]
struct Transfer {
    body: Vec<u8>,
    // curl's private stderr pipe. This may include a signed Location or a
    // Set-Cookie. Never surface it in progress updates or error messages.
    metadata: Vec<u8>,
}

// A steady file transfer can legitimately take more than 15 minutes.
// Earn time from body bytes only, never from an untrusted Content-Length.
// Text previews stay within the old budget. curl also enforces its low-speed
// timeout and the absolute cap independently of the host's polling loop.
pub(crate) const TEXT_LIMIT: usize = 4 * 1024 * 1024;
const BASE_SECONDS: u64 = 15 * 60;
const MAX_SECONDS: u64 = 60 * 60;
const CREDIT_BYTES: usize = 96 * 1024;

fn transfer_seconds(limit: usize, received: usize) -> u64 {
    if limit <= TEXT_LIMIT { return BASE_SECONDS; }
    (BASE_SECONDS + (received.min(limit) / CREDIT_BYTES) as u64).min(MAX_SECONDS)
}

impl Transfer {
    fn amounts(&self, limit: usize) -> (usize, Option<usize>) {
        let n = self.body.len();
        (n, content_length(&self.metadata).filter(|&size| size > 0 && size >= n && size <= limit))
    }

    fn finish(self, limit: usize, progress: &dyn Fn(usize, Option<usize>)) -> Result<Response, String> {
        let missing = "Invalid HTTPS response metadata";
        let split = self.metadata.iter().rposition(|&b| b == b'\n').ok_or(missing)?;
        let info: serde_json::Value = serde_json::from_slice(&self.metadata[split + 1..]).map_err(|_| missing)?;
        match info["http_code"].as_u64().ok_or(missing)? {
            301 | 302 | 303 | 307 | 308 => Ok(Response::Redirect(Url::parse(
                info["redirect_url"].as_str().ok_or("Redirect without an HTTPS URL")?
            )?)),
            200..=205 if self.body.len() <= limit => {
                let total = content_length(&self.metadata[..split]);
                if total.is_some_and(|n| n != self.body.len()) {
                    return Err("HTTPS response length mismatch".into());
                }
                progress(self.body.len(), total.filter(|&n| n > 0));
                Ok(Response::Data(self.body))
            }
            200..=205 => Err("Download exceeds the size limit".into()),
            code => Err(format!("HTTPS GET returned HTTP {code}")),
        }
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

fn header_support(version: &str) -> bool {
    let mut parts = version.split_ascii_whitespace().nth(1).unwrap_or("").split('.');
    let mut number = || parts.next().and_then(|s| s.parse::<u32>().ok());
    matches!((number(), number()), (Some(major), Some(minor)) if (major, minor) >= (8, 10))
}

// Older curl versions interpret '%' as a literal filename. Keep their byte
// counter but omit the total. --version is local only and runs once.
fn can_dump_headers() -> bool {
    static SUPPORTED: std::sync::OnceLock<bool> = std::sync::OnceLock::new();
    *SUPPORTED.get_or_init(|| {
        system_curl().ok().and_then(|mut cmd| cmd.args(["--disable", "--version"]).output().ok())
            .is_some_and(|r| r.status.success() && header_support(&String::from_utf8_lossy(&r.stdout)))
    })
}

pub fn get(url: &Url, limit: usize, control: &Control, progress: &dyn Fn(usize, Option<usize>)) -> Result<Response, String> {
    let cancelled = || control.stopped() || control.hurried();
    if cancelled() { return Err("Download cancelled".into()); }
    progress(0, None);
    if url.host.ends_with(".invalid") { return Err("Reserved .invalid domain".into()); }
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
    cmd.args([
        "--disable", "--silent", "--proto", "=https", "--noproxy", "*", "--globoff", "--ipv4",
        "--resolve", &format!("{}:443:{ip}", url.host), "--connect-timeout", "15",
        "--max-time", &transfer_seconds(limit, limit).to_string(),
        "--speed-limit", "100", "--speed-time", "45",
        "--max-filesize", &limit.to_string(), "--write-out", "%{stderr}\n%{json}",
    ]);
    if can_dump_headers() { cmd.args(["--dump-header", "%"]); }
    if cancelled() { return Err("Download cancelled".into()); }
    let mut child = cmd.args(["--url", &url.full])
        .stdin(Stdio::null()).stderr(Stdio::piped()).stdout(Stdio::piped())
        .spawn().map_err(|e| format!("Cannot start system curl: {e}"))?;
    // Drain both pipes concurrently. No response framing or curl bookkeeping
    // ever passes through the body, even if the body itself looks like JSON.
    let pipes: [Box<dyn Read + Send>; 2] = [
        Box::new(child.stdout.take().unwrap()), Box::new(child.stderr.take().unwrap()),
    ];
    let (tx, rx) = std::sync::mpsc::sync_channel(4);
    for (pipe, mut reader) in pipes.into_iter().enumerate() {
        let tx = tx.clone();
        std::thread::spawn(move || {
            let mut buf = [0; 65536];
            loop {
                match reader.read(&mut buf) {
                    Ok(0) => break,
                    Ok(n) => if tx.send(Ok((pipe, buf[..n].to_vec()))).is_err() { break; },
                    Err(_) => { let _ = tx.send(Err("Cannot read the response")); break; }
                }
            }
        });
    }
    drop(tx);
    let mut data = Transfer::default();
    let mut update = Instant::now();
    let mut last = (0, None);
    let error = loop {
        if cancelled() { break Some("Download cancelled"); }
        if started.elapsed().as_secs() > 20 + transfer_seconds(limit, data.body.len()) {
            break Some("HTTPS transfer timed out. No file was saved.");
        }
        match rx.recv_timeout(tick) {
            Ok(Ok((0, chunk))) => {
                if data.body.len() + chunk.len() > limit { break Some("Download exceeds the size limit"); }
                data.body.extend_from_slice(&chunk);
            }
            Ok(Ok((_, chunk))) => {
                if data.metadata.len() + chunk.len() > 512 * 1024 { break Some("HTTPS headers too large"); }
                data.metadata.extend_from_slice(&chunk);
            }
            Ok(Err(e)) => break Some(e),
            Err(std::sync::mpsc::RecvTimeoutError::Timeout) => {}
            Err(std::sync::mpsc::RecvTimeoutError::Disconnected) => break None,
        }
        if update.elapsed() >= Duration::from_millis(200) {
            let amounts = data.amounts(limit);
            // Only report 100% after curl and the status/length checks succeed.
            if amounts != last && Some(amounts.0) != amounts.1 {
                progress(amounts.0, amounts.1);
                last = amounts;
            }
            update = Instant::now();
        }
    };
    if error.is_some() { let _ = child.kill(); }
    let status = child.wait().map_err(|e| e.to_string())?;
    if let Some(e) = error { return Err(e.into()); }
    if cancelled() { return Err("Download cancelled".into()); }
    match status.code() {
        Some(0) => data.finish(limit, progress),
        Some(28) => Err("HTTPS connection or transfer timed out. No file was saved.".into()),
        Some(63) => Err("Download exceeds the size limit".into()),
        _ => Err(format!("HTTPS GET failed for {} ({status})", url.host)),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn transfer_budget_requires_real_progress_and_is_bounded() {
        let file = 256 * 1024 * 1024;
        assert_eq!(transfer_seconds(file, 0), 900);
        assert_eq!(transfer_seconds(file, CREDIT_BYTES - 1), 900);
        assert_eq!(transfer_seconds(file, CREDIT_BYTES), 901);
        assert_eq!(transfer_seconds(TEXT_LIMIT, 1024 * 1024), 900);
        assert!(transfer_seconds(file, 90 * 1024 * 1024) > 900);
        assert_eq!(transfer_seconds(file, file), 3600);
        assert_eq!(transfer_seconds(file, usize::MAX), 3600);
    }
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
        let body = b"\0abc\n{\"http_code\":302,\"redirect_url\":\"https://other.invalid/\"}";
        let data = || Transfer { body: body.to_vec(), metadata: b"\n{\"http_code\":200}".to_vec() };
        assert!(matches!(data().finish(body.len(), &|n, total| assert_eq!((n, total), (body.len(), None))),
            Ok(Response::Data(d)) if d == body));
        assert!(data().finish(body.len() - 1, &|_, _| panic!("premature completion")).is_err());
        for bad in ["302", "404", "206"] {
            let metadata = format!("\n{{\"http_code\":{bad},\"redirect_url\":\"http://bad.com/\"}}").into();
            let t = Transfer { body: vec![], metadata };
            assert!(t.finish(10, &|_, _| panic!("not a complete download")).is_err());
        }
    }

    #[test]
    fn checked_header_support_and_incomplete_heads() {
        for version in ["curl 7.87.1", "curl 8.9.1", "", "curl x.y"] {
            assert!(!header_support(version));
        }
        for version in ["curl 8.10.0 (Windows)", "curl 8.23.0", "curl 9.0.0"] {
            assert!(header_support(version));
        }
        let headers = b"HTTP/1.1 103 Early Hints\r\nContent-Length: 88\r\n\r\nHTTP/2 200\r\ncOnTeNt-LeNgTh:\t6\r\n\r\n";
        for end in 0..headers.len() {
            assert_eq!(content_length(&headers[..end]), None);
        }
        let mut data = Transfer { body: b"raw".to_vec(), metadata: headers.to_vec() };
        assert_eq!(data.amounts(6), (3, Some(6)));
        data.body.extend_from_slice(b"\r\n\0");
        data.metadata.extend_from_slice(b"\n{\"http_code\":200}");
        let end = std::cell::Cell::new(None);
        assert!(matches!(data.finish(6, &|n, total| end.set(Some((n, total)))),
            Ok(Response::Data(d)) if d == b"raw\r\n\0"));
        assert_eq!(end.get(), Some((6, Some(6))));
    }

    #[test]
    fn unknown_ambiguous_or_redirected_lengths_never_drive_percentages() {
        for header in [
            "HTTP/1.1 200 OK\r\n\r\nContent-Length: 8\r\n\r\n",
            "HTTP/2 200\r\nContent-Length: 4\r\nTransfer-Encoding: chunked\r\n\r\n",
            "HTTP/3 200\nContent-Length: 4\nContent-Length: 123\n\n",
            "HTTP/2 200\nContent-Length: +4\n\n",
            "HTTP/2 200\nContent-Length: 999999999999999999999\n\n",
            "HTTP/1.1 302 Found\r\nContent-Length: 31\r\n\r\n",
            "HTTP/1.1 403 Forbidden\r\nContent-Length: 5\r\n\r\n",
        ] {
            assert_eq!(content_length(header.as_bytes()), None, "{header}");
        }
        let metadata = b"HTTP/2 302\r\nContent-Length: 4\r\n\r\n\n{\"http_code\":302,\"redirect_url\":\"https://cdn.invalid/a?signature=sensitive\"}".to_vec();
        let t = Transfer { body: vec![1; 4], metadata };
        assert!(matches!(t.finish(10, &|_, _| panic!("redirect is not completion")),
            Ok(Response::Redirect(url)) if url.host == "cdn.invalid"));
    }

    #[test]
    fn truncated_or_overlong_downloads_are_not_complete() {
        for n in [1, 5] {
            let metadata = b"HTTP/1.1 200 OK\r\nContent-Length: 4\r\n\r\n\n{\"http_code\":200}".to_vec();
            let t = Transfer { body: vec![0; n], metadata };
            assert!(t.finish(10, &|_, _| panic!("unverified success")).is_err());
        }
    }
}
