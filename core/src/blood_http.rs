// SPDX-License-Identifier: Apache-2.0
//! Carry out the I/O requested by Blood's HTTP response state machine.
//! The native client passes the header directly to its Blood socket writer.
use crate::blood::check_trap;
use std::io::{self, BufRead, Read};
#[cfg(any(test, not(zarya_host)))]
use std::io::Write;

#[repr(C)]
#[derive(Default)]
struct Response {
    left: u64,
    status: u32,
    phase: u8,
    chunked: bool,
}
const _: () = assert!(size_of::<Response>() == 16 && align_of::<Response>() == 8);

// HttpPhase in http.blood. The first two states read the response head,
// the next two read chunk metadata, the last two return payload or EOF.
const STATUS: u8 = 0;
const HEADER: u8 = 1;
const SIZE: u8 = 2;
const SEPARATOR: u8 = 3;
const PAYLOAD: u8 = 4;
const DONE: u8 = 5;

unsafe extern "C" {
    fn zarya_http_request(host: *const u8, host_len: usize, route: *const u8, route_len: usize,
                          post: bool, length: u64, dst: *mut u8, capacity: usize) -> u64;
    fn zarya_http_response(state: &mut Response, line: *const u8, len: usize, count: u64);
}

#[cfg(any(test, not(zarya_host)))]
pub(super) fn write_head(
    writer: &mut impl Write, host: &str, route: &str, body: Option<&str>,
) -> io::Result<()> {
    with_head(host, route, body, |head| writer.write_all(head))
}

pub(super) fn with_head(
    host: &str, route: &str, body: Option<&str>, send: impl FnOnce(&[u8]) -> io::Result<()>,
) -> io::Result<()> {
    let format = |dst: &mut [u8]| {
        // SAFETY: the output is disjoint from the two immutable strings.
        // The body isn't borrowed by Blood. Only its UTF-8 length is needed.
        let n = unsafe {
            zarya_http_request(host.as_ptr(), host.len(), route.as_ptr(), route.len(),
                               body.is_some(), body.unwrap_or_default().len() as u64,
                               dst.as_mut_ptr(), dst.len())
        };
        check_trap();
        usize::try_from(n).expect("invalid Blood header length")
    };
    let mut short = [0; 512];
    let n = format(&mut short);
    if n <= short.len() { return send(&short[..n]); }
    let mut long = vec![0; n];
    assert_eq!(format(&mut long), n, "inconsistent Blood header length");
    send(&long)
}

impl Response {
    fn advance(&mut self, line: &str, count: usize) {
        // SAFETY: no input is retained. The exclusive state matches the C
        // header and is always initialized with phase Status (zero).
        unsafe { zarya_http_response(self, line.as_ptr(), line.len(), count as u64) };
        check_trap();
    }
}

pub(super) struct Body<R> {
    inner: R,
    state: Response,
    line: String,
}

pub(super) fn response<R: BufRead>(inner: R) -> io::Result<(u32, Body<R>)> {
    let mut body = Body { inner, state: Response::default(), line: String::new() };
    while matches!(body.state.phase, STATUS | HEADER) { body.control_line()?; }
    Ok((body.state.status, body))
}

impl<R: BufRead> Body<R> {
    fn control_line(&mut self) -> io::Result<()> {
        self.line.clear();
        self.inner.read_line(&mut self.line)?;
        self.state.advance(&self.line, 0);
        Ok(())
    }
}

impl<R: BufRead> Read for Body<R> {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        if buf.is_empty() { return Ok(0); }
        while matches!(self.state.phase, SIZE | SEPARATOR) { self.control_line()?; }
        if self.state.phase == DONE { return Ok(0); }
        assert_eq!(self.state.phase, PAYLOAD, "invalid Blood HTTP phase");
        let room = buf.len().min(self.state.left as usize);
        let n = self.inner.read(&mut buf[..room])?;
        self.state.advance("", n);
        Ok(n)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::model::{Metrics, Piece, Reply, read_stream, rust_response, rust_write_head};
    use std::io::{BufReader, ErrorKind};
    use std::time::Duration;

    #[test]
    fn request_bytes_match_for_routes_lengths_and_retries() {
        for host in ["localhost:8080", "[::1]:123", &"x".repeat(9000)] {
            for route in ["health", "chat/completions", "v1/chat/completions", "v1/chat/completions?x"] {
                for body in [None, Some(""), Some("東京💡"), Some("1234567890")] {
                    let (mut got, mut expected) = (Vec::new(), Vec::new());
                    write_head(&mut got, host, route, body).unwrap();
                    rust_write_head(&mut expected, host, route, body).unwrap();
                    assert_eq!(got, expected);
                }
            }
        }
        let mut writer = [0; 12];
        let error = write_head(&mut writer.as_mut_slice(), "localhost", "health", None).unwrap_err();
        assert_eq!(error.kind(), ErrorKind::WriteZero);
    }

    // Bound both the buffer and direct Read calls. A BufReader alone can
    // bypass its buffer when the requested payload is larger than capacity.
    struct Fragments<'a> {
        data: &'a [u8],
        max: usize,
        error_at_end: bool,
    }

    impl Read for Fragments<'_> {
        fn read(&mut self, out: &mut [u8]) -> io::Result<usize> {
            if self.data.is_empty() && self.error_at_end && !out.is_empty() {
                return Err(ErrorKind::TimedOut.into());
            }
            let n = self.max.min(out.len());
            self.data.read(&mut out[..n])
        }
    }

    type Capture = (Option<u32>, Vec<u8>, Option<ErrorKind>);

    fn capture<R: Read>(response: io::Result<(u32, R)>) -> Capture {
        match response {
            Ok((status, mut body)) => {
                let mut bytes = Vec::new();
                let error = body.read_to_end(&mut bytes).err().map(|e| e.kind());
                (Some(status), bytes, error)
            }
            Err(e) => (None, vec![], Some(e.kind())),
        }
    }

    fn compare(data: &[u8], fault: bool) {
        for max in [1, 2, 3, 7, 16, 128] {
            let reader = || BufReader::with_capacity(max, Fragments { data, max, error_at_end: fault });
            assert_eq!(capture(response(reader())), capture(rust_response(reader())),
                       "frame={:?}, max={max}, fault={fault}", String::from_utf8_lossy(data));
        }
    }

    #[test]
    fn status_length_chunking_and_eof_match() {
        for data in [
            b"".as_slice(), b"HTTP/1.1 500 Error\r\n", b"HTTP/1.0 503 Offline\r\n\r\nclosed",
            b"bad\n\ntext", b"HTTP/1.1  200 OK\n\n", b"HTTP/1.1 204\r\n\r\n",
            b"HTTP/1.1 +201 OK\nContent-Length: +4\n\nbodyEXTRA",
            b"HTTP/1.1 4294967296 overflow\nContent-Length: 0\n\nEXTRA",
            b"HTTP/1.1 4294967295 max\nContent-Length: 3\n\nshort",
            b"HTTP/1.1 200 OK\r\nCoNTENT-LengTH:2\r\ncontent-length: 3\r\n\r\n123extra",
            b"HTTP/1.1 200 OK\nContent-Length: 9\n\ntrunc",
            b"HTTP/1.1 200 OK\nContent-Length: 2\nContent-Length: 18446744073709551616\n\nend",
            b"HTTP/1.1 200 OK\nContent-Length: xyz\n\nend",
            b"HTTP/1.1 200 OK\nTransfer-Encoding: chunked\nContent-Length: 1\n\n3\nabc\n0\n\n",
            b"HTTP/1.1 200 OK\nContent-Length: 1\nTrAnSfEr-EnCoDiNg: CHUNKED\n\nA;t=v\n0123456789\n+2\n\xff\0\n0\ntrailer",
            b"HTTP/1.1 200 OK\nTransfer-Encoding: chunked\n\n1\n1\n10000000000000000\nignored",
            b"HTTP/1.1 200 OK\nTransfer-Encoding: chunked\n\n 3 ;ext\nabc\n0\n",
            b"HTTP/1.1 200 OK\nTransfer-Encoding: chunked\n\n5\nabc",
            b"HTTP/1.1 200 OK\nTransfer-Encoding: chunked\n\nq\nnot-a-chunk",
            b"HTTP/1.1 \xff OK\n\n", b"HTTP/1.1 200 OK\nBad: \xff\n\n",
            b"HTTP/1.1 200 OK\nTransfer-Encoding: chunked\n\n\xff\n",
            b"HTTP/1.1 200 OK\nTransfer-Encoding: chunked\n\n3\nabc\xff\n",
            "HTTP/1.1 401 Auth\r\nContent-Length:\u{2003}3\u{a0}\r\n\u{2002}\r\n猫extra".as_bytes(),
        ] { compare(data, false); }
    }

    #[test]
    fn errors_inside_header_size_payload_and_separator_are_preserved() {
        let wire = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n3;ext\r\nabc\r\n2\r\nde\r\n0\r\n";
        for i in 0..=wire.len() { compare(&wire[..i], true); }
        compare(b"HTTP/1.1 200 OK\r\nContent-length: 8\r\n\r\nshort", true);
        compare(b"HTTP/1.1 200 OK\r\n\r\npartial", true);
    }

    #[test]
    fn a_complete_body_never_waits_for_the_socket_to_close() {
        // A completed length or zero chunk is definitive even if the
        // server hasn't yet closed the connection.
        for (data, want) in [
            ("HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n", ""),
            ("HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok", "ok"),
            ("HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n2\r\nok\r\n0\r\n", "ok"),
        ] {
            let reader = BufReader::new(Fragments { data: data.as_bytes(), max: 1, error_at_end: true });
            let (status, mut body) = response(reader).unwrap();
            assert_eq!(status, 200);
            assert_eq!(body.read(&mut []).unwrap(), 0);
            let mut bytes = Vec::new();
            body.read_to_end(&mut bytes).unwrap();
            assert_eq!(bytes, want.as_bytes());
            assert_eq!(body.read(&mut [0; 1]).unwrap(), 0);
        }
    }

    #[test]
    fn sse_can_read_chunked_utf8_across_nested_callbacks() {
        let events = "data: {\"choices\":[{\"delta\":{\"content\":\"猫💡\"},\"finish_reason\":\"stop\"}]}\r\n\r\ndata: [DONE]\r\n";
        for size in [1, 2, 5, 17, 1024] {
            let mut wire = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n".to_vec();
            for part in events.as_bytes().chunks(size) {
                write!(wire, "{:x};part\r\n", part.len()).unwrap();
                wire.extend_from_slice(part);
                wire.extend_from_slice(b"\r\n");
            }
            wire.extend_from_slice(b"0\r\n\r\n");
            let (status, body) = response(BufReader::with_capacity(3, wire.as_slice())).unwrap();
            assert_eq!(status, 200);
            let (mut reply, mut metrics) = (Reply::default(), Metrics::default());
            let mut pieces = String::new();
            let result = read_stream(BufReader::with_capacity(7, body), 0, &mut |p| {
                if let Piece::Text(s) = p { pieces.push_str(s); }
            }, &mut reply, &mut metrics, Duration::from_secs(60));
            assert!(result.is_ok());
            assert_eq!((reply.text.as_str(), reply.finish.as_str(), pieces.as_str()), ("猫💡", "stop", "猫💡"));
        }
    }
}
