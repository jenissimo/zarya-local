//! Pictures and files from the clipboard. The libraries of Windows for it are only loaded when somebody asks.
use std::ffi::c_void;
use std::path::{Path, PathBuf};
use std::ptr::{null, null_mut};
use windows_sys::Win32::Foundation::HANDLE;
use windows_sys::Win32::System::LibraryLoader::{GetProcAddress, LOAD_LIBRARY_SEARCH_SYSTEM32, LoadLibraryExA};
use windows_sys::core::GUID;

const BITMAP: u32 = 2;
const FILES: u32 = 15;
const PNG: GUID = GUID::from_u128(0x557cf406_1a04_11d3_9a73_0000f81ef32e);

/// `dll` and `name` end with a zero. `T` has to be the type of that function.
unsafe fn export<T: Copy>(dll: &[u8], name: &[u8]) -> Result<T, String> {
    unsafe {
        let module = LoadLibraryExA(dll.as_ptr(), null_mut(), LOAD_LIBRARY_SEARCH_SYSTEM32);
        let found = if module.is_null() { None } else { GetProcAddress(module, name.as_ptr()) };
        found.map(|found| std::mem::transmute_copy(&found)).ok_or_else(|| tr!("Windows has no {}", String::from_utf8_lossy(name).trim_end_matches('\0')))
    }
}

/// The copied files, or the copied picture as a new file in `dir`.
pub fn take(dir: &Path) -> Result<Vec<PathBuf>, String> {
    unsafe {
        let open: unsafe extern "system" fn(HANDLE) -> i32 = export(b"user32.dll\0", b"OpenClipboard\0")?;
        let close: unsafe extern "system" fn() -> i32 = export(b"user32.dll\0", b"CloseClipboard\0")?;
        let get: unsafe extern "system" fn(u32) -> HANDLE = export(b"user32.dll\0", b"GetClipboardData\0")?;
        // Another program may hold it for a moment.
        if !(0..10).any(|_| open(null_mut()) != 0 || { std::thread::sleep(std::time::Duration::from_millis(20)); false }) {
            return Err(tr!("another program is using the clipboard"));
        }
        let files = get(FILES);
        let bitmap = if files.is_null() { get(BITMAP) } else { null_mut() };
        let found = match () {
            _ if !files.is_null() => names(files),
            _ if !bitmap.is_null() => {
                let path = (1..).map(|n| dir.join(format!("picture-{n}.png"))).find(|path| !path.exists()).unwrap_or_default();
                save(bitmap, &path).map(|_| vec![path])
            }
            _ => Ok(Vec::new()),
        };
        close();
        found
    }
}

unsafe fn names(files: HANDLE) -> Result<Vec<PathBuf>, String> {
    unsafe {
        let ask: unsafe extern "system" fn(HANDLE, u32, *mut u16, u32) -> u32 = export(b"shell32.dll\0", b"DragQueryFileW\0")?;
        Ok((0..ask(files, u32::MAX, null_mut(), 0)).map(|i| {
            let mut room = vec![0; ask(files, i, null_mut(), 0) as usize + 1];
            let n = ask(files, i, room.as_mut_ptr(), room.len() as u32) as usize;
            PathBuf::from(String::from_utf16_lossy(&room[..n]))
        }).collect())
    }
}

unsafe fn save(bitmap: HANDLE, path: &Path) -> Result<(), String> {
    #[repr(C)]
    struct Start {
        version: u32,
        callback: *const c_void,
        quiet: i32,
        bare: i32,
    }
    const DLL: &[u8] = b"gdiplus.dll\0";
    unsafe {
        let start: unsafe extern "system" fn(*mut usize, *const Start, *mut c_void) -> i32 = export(DLL, b"GdiplusStartup\0")?;
        let stop: unsafe extern "system" fn(usize) = export(DLL, b"GdiplusShutdown\0")?;
        let make: unsafe extern "system" fn(HANDLE, HANDLE, *mut *mut c_void) -> i32 = export(DLL, b"GdipCreateBitmapFromHBITMAP\0")?;
        let write: unsafe extern "system" fn(*mut c_void, *const u16, *const GUID, *const c_void) -> i32 = export(DLL, b"GdipSaveImageToFile\0")?;
        let drop: unsafe extern "system" fn(*mut c_void) -> i32 = export(DLL, b"GdipDisposeImage\0")?;
        let (mut token, mut image) = (0, null_mut());
        if start(&mut token, &Start { version: 1, callback: null(), quiet: 0, bare: 0 }, null_mut()) != 0 {
            return Err(tr!("the picture in the clipboard cannot be read"));
        }
        let name: Vec<u16> = path.to_string_lossy().encode_utf16().chain([0]).collect();
        let good = make(bitmap, null_mut(), &mut image) == 0 && {
            let good = write(image, name.as_ptr(), &PNG, null()) == 0;
            drop(image);
            good
        };
        stop(token);
        if good { Ok(()) } else { Err(tr!("the picture was not saved to {}", path.display())) }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Without the clipboard, which belongs to the user.
    #[test]
    fn saves_a_picture() {
        let path = std::env::temp_dir().join(format!("zarya-clip-{}.png", std::process::id()));
        unsafe {
            let make: unsafe extern "system" fn(i32, i32, u32, u32, *const c_void) -> HANDLE = export(b"gdi32.dll\0", b"CreateBitmap\0").unwrap();
            let bits = [0x00ff8040u32; 6 * 5];
            save(make(6, 5, 1, 32, bits.as_ptr().cast()), &path).unwrap();
        }
        let data = std::fs::read(&path).unwrap();
        let _ = std::fs::remove_file(&path);
        assert!(data.starts_with(b"\x89PNG") && data[16..24] == [0, 0, 0, 6, 0, 0, 0, 5]);
    }
}
