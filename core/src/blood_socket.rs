// SPDX-License-Identifier: Apache-2.0
//! Native Windows client. Keep a TcpStream owner so the existing stop
//! channel can shut down an in-flight request from another thread.
use crate::blood::check_trap;
use std::io::{self, Read};
use std::net::TcpStream;
use std::os::windows::io::{AsRawSocket, FromRawSocket};

unsafe extern "C" {
    fn zarya_win_connect(host: *const u8, len: usize, socket: &mut u64) -> u32;
    fn zarya_win_send(socket: u64, head: *const u8, n: usize, body: *const u8, len: usize) -> u32;
    fn zarya_win_recv(socket: u64, dst: *mut u8, len: usize, read: &mut u64) -> u32;
}

fn check(code: u32) -> io::Result<()> {
    check_trap();
    if code == 0 { Ok(()) } else { Err(io::Error::from_raw_os_error(code as i32)) }
}

/// None means a different address spelling, handled by the normal resolver.
/// A failure on an explicit loopback address never triggers another lookup.
pub(super) fn loopback(host: &str) -> Option<io::Result<TcpStream>> {
    let mut raw = u64::MAX;
    // SAFETY: host is borrowed only during the call. The result slot is exclusive.
    let code = unsafe { zarya_win_connect(host.as_ptr(), host.len(), &mut raw) };
    check_trap();
    if code == u32::MAX { return None; }
    if code != 0 { return Some(Err(io::Error::from_raw_os_error(code as i32))); }
    assert_ne!(raw, u64::MAX, "invalid socket");
    // SAFETY: success transfers the sole owner of an initialized WinSock socket.
    Some(Ok(unsafe { TcpStream::from_raw_socket(raw) }))
}

pub(super) struct Incoming(TcpStream);

impl Incoming {
    pub(super) fn send(stream: TcpStream, host: &str, route: &str, body: Option<&str>) -> io::Result<Self> {
        super::blood_http::with_head(host, route, body, |head| {
            let payload = body.unwrap_or_default().as_bytes();
            // SAFETY: synchronous writes borrow both slices and the live socket.
            check(unsafe {
                zarya_win_send(stream.as_raw_socket(), head.as_ptr(), head.len(), payload.as_ptr(), payload.len())
            })
        })?;
        Ok(Self(stream))
    }
}

impl Read for Incoming {
    fn read(&mut self, dst: &mut [u8]) -> io::Result<usize> {
        let mut count = 0;
        // SAFETY: the socket remains owned and the output slice is unique.
        let code = unsafe {
            zarya_win_recv(self.0.as_raw_socket(), dst.as_mut_ptr(), dst.len(), &mut count)
        };
        // TcpStream also reports a local shutdown as EOF on Windows.
        if code == 10058 { check_trap(); return Ok(0); }
        check(code)?;
        assert!(count <= dst.len() as u64);
        Ok(count as usize)
    }
}
