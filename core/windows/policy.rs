// SPDX-License-Identifier: Apache-2.0
//! Windows x64 bridge to sandbox.blood. Collect permissions in wall.rs so
//! both implementations use the same host path and existence checks.
use super::{Access, sandbox_paths};
use std::path::PathBuf;
use windows_sys::Win32::Foundation::HANDLE;

// Matches WinSandbox in Blood's generated C header. Single owner, never
// copied. Only the first word is borrowed by the process launcher.
#[repr(C)]
#[derive(Default)]
struct WinSandbox {
    handle: u64,
    module: u64,
    release: u64,
}
const _: () = assert!(size_of::<WinSandbox>() == 24 && align_of::<WinSandbox>() == 8 && size_of::<HANDLE>() == 8);

unsafe extern "C" {
    // Four borrowed (pointer, byte count) slices, in policy order. Open
    // requires a zeroed block and returns an HRESULT. Close consumes the
    // block's resources and clears all three fields.
    fn zarya_win_sandbox_open(
        write: *const u8, write_len: usize,
        read: *const u8, read_len: usize,
        deny: *const u8, deny_len: usize,
        list: *const u8, list_len: usize,
        state: &mut WinSandbox,
    ) -> i32;
    fn zarya_win_sandbox_close(state: &mut WinSandbox);
}

pub struct Wall(WinSandbox);

// Each item ends in a single NUL. An empty list has zero bytes. Never use
// lossy conversion or drop a path from a deny list on conversion failure.
fn pack(paths: &[PathBuf]) -> Option<Vec<u8>> {
    let mut data = Vec::new();
    for path in paths {
        let bytes = path.to_str()?.as_bytes();
        if bytes.is_empty() || bytes.contains(&0) || data.len() + bytes.len() >= 16 * 1024 * 1024 {
            return None;
        }
        data.extend_from_slice(bytes);
        data.push(0);
    }
    Some(data)
}

impl Wall {
    pub fn new(access: &Access) -> Result<Wall, String> {
        let (write, read, deny, list) = sandbox_paths(access);
        Self::new_from_paths(&write, &read, &deny, &list)
    }

    fn new_from_paths(write: &[PathBuf], read: &[PathBuf], deny: &[PathBuf], list: &[PathBuf]) -> Result<Wall, String> {
        let failed = |code: i32| tr!("Windows has not made it, code {}", format!("{code:#010x}"));
        let [Some(write), Some(read), Some(deny), Some(list)] = [write, read, deny, list].map(pack) else {
            return Err(failed(0x80070057u32 as i32)); // E_INVALIDARG
        };
        let mut state = WinSandbox::default();
        // SAFETY: the borrowed slices remain valid until open returns and
        // cannot alias the exclusive, zeroed output. Blood retains no slices.
        let code = unsafe {
            zarya_win_sandbox_open(
                write.as_ptr(), write.len(), read.as_ptr(), read.len(),
                deny.as_ptr(), deny.len(), list.as_ptr(), list.len(), &mut state,
            )
        };
        crate::blood::check_trap();
        if code == 0x80004001u32 as i32 { // E_NOTIMPL
            return Err(tr!("this Windows cannot lock programs in yet, a recent Windows 11 is needed"));
        }
        if code < 0 {
            return Err(failed(code));
        }
        if state.handle == 0 || state.handle == u64::MAX || state.module == 0 || state.release == 0 {
            return Err(failed(0x80004005u32 as i32)); // E_FAIL
        }
        Ok(Wall(state))
    }

    pub fn handle(&self) -> HANDLE {
        self.0.handle as HANDLE
    }
}

impl Drop for Wall {
    fn drop(&mut self) {
        // SAFETY: successful open produced this exact, unmodified block.
        // Exclusive ownership keeps the DLL loaded through the close call.
        unsafe { zarya_win_sandbox_close(&mut self.0) };
    }
}
