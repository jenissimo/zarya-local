//! What stays behind when the document is closed: no thread, no socket, hardly any memory.
#![cfg(windows)]
mod help;
use help::*;
use std::io::{Read, Write};
use std::time::{Duration, Instant};
use windows_sys::Win32::Foundation::CloseHandle;
use windows_sys::Win32::System::Diagnostics::ToolHelp::*;
use windows_sys::Win32::System::ProcessStatus::*;
use windows_sys::Win32::System::Threading::*;

/// The names of all threads. Those of Windows itself have none.
fn threads() -> Vec<String> {
    unsafe {
        let all = CreateToolhelp32Snapshot(TH32CS_SNAPTHREAD, 0);
        let mut one = THREADENTRY32 { dwSize: size_of::<THREADENTRY32>() as u32, ..std::mem::zeroed() };
        let (mut names, own) = (vec![], GetCurrentProcessId());
        let mut more = Thread32First(all, &mut one) != 0;
        while more {
            if one.th32OwnerProcessID == own {
                let thread = OpenThread(THREAD_QUERY_LIMITED_INFORMATION, 0, one.th32ThreadID);
                let mut name = std::ptr::null_mut();
                GetThreadDescription(thread, &mut name);
                let units: Vec<u16> = (0..).map(|i| *name.add(i)).take_while(|u| *u != 0).collect();
                names.push(String::from_utf16_lossy(&units));
                CloseHandle(thread);
            }
            more = Thread32Next(all, &mut one) != 0;
        }
        CloseHandle(all);
        names
    }
}
/// Private memory now and its peak, in MB.
fn memory() -> (f64, f64) {
    unsafe {
        let mut m: PROCESS_MEMORY_COUNTERS_EX = std::mem::zeroed();
        K32GetProcessMemoryInfo(GetCurrentProcess(), (&raw mut m).cast(), size_of::<PROCESS_MEMORY_COUNTERS_EX>() as u32);
        (m.PrivateUsage as f64 / 1048576.0, m.PeakPagefileUsage as f64 / 1048576.0)
    }
}

#[test]
fn nothing_stays_behind() {
    let diagram = |i: usize| format!("```mermaid\nflowchart LR\n  a{i}[Раз] --> b[Два] --> c[Три]\n  a{i} --> c\n```\n\n");
    let text = format!("# Схемы\n\n{}", (0..30).map(diagram).collect::<String>());
    let many = project(2000);
    let mut files: Vec<(&str, &str)> = many.iter().map(|f| (f.0.as_str(), f.1.as_str())).collect();
    files.extend([("a.md", text.as_str()), ("README.md", "# Только текст\n")]);
    let mut d = Desk::empty(&files, (170, 40));
    // Once open and closed again, so that all titles are known.
    let (rest, before) = (threads(), memory().0);
    d.reader.corpus(files.iter().map(|f| f.0.into()).collect());
    d.reader.open(&["README.md".into()], true).unwrap();
    while d.reader.busy() {
        std::thread::sleep(Duration::from_millis(5));
    }
    d.reader.poll();
    d.keys("f<esc>");
    println!("2000 documents: {:.1} MB more, {:?}", memory().0 - before, threads());
    assert!(memory().0 - before < 10.0);
    assert!(!threads().iter().any(|n| n == "titles"));
    d.keys("/нет таких слов<tab><esc>q");
    let before = memory().0;
    println!("before: {rest:?}, {before:.1} MB");
    d.reader.open(&["a.md".into()], true).unwrap();
    d.until("┌");
    let start = Instant::now();
    while start.elapsed() < Duration::from_secs(4) {
        d.keys("<end><home>");
        std::thread::sleep(Duration::from_millis(50));
    }
    d.keys("b");
    let url = d.orders.iter().find_map(|o| match o {
        reader::Order::Browse { url } => Some(url.clone()),
        _ => None,
    }).unwrap();
    let host = url["http://".len()..].split('/').next().unwrap().to_string();
    let mut s = std::net::TcpStream::connect(&host).unwrap();
    write!(s, "GET /{} HTTP/1.1\r\nHost: {host}\r\n\r\n", url.splitn(4, '/').nth(3).unwrap()).unwrap();
    let mut answer = String::new();
    s.read_to_string(&mut answer).unwrap_or_default();
    println!("open: {:?}, {:.1} MB, at most {:.1}", threads(), memory().0, memory().1);
    d.keys("<esc>");
    assert!(!d.reader.is_open());
    let start = Instant::now();
    while threads() != rest && start.elapsed() < Duration::from_secs(5) {
        std::thread::sleep(Duration::from_millis(20));
    }
    let took = start.elapsed().as_secs_f64() * 1000.0;
    std::thread::sleep(Duration::from_millis(500));
    println!("closed: {:?} after {took:.0} ms, {:.1} MB", threads(), memory().0);
    assert!(threads().iter().filter(|n| !n.is_empty()).eq(rest.iter().filter(|n| !n.is_empty())), "{:?}", threads());
    assert!(std::net::TcpStream::connect_timeout(&host.parse().unwrap(), Duration::from_millis(400)).is_err(), "the page still listens");
    assert!(memory().0 - before < 2.0);
}
