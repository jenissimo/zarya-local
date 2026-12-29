//! The console: keys come in as records, a frame goes out with one write.
use std::mem::zeroed;
use std::sync::OnceLock;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::Instant;
use windows_sys::Win32::Storage::FileSystem::WriteFile;
use windows_sys::Win32::System::Console::*;

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Code {
    Char(char),
    Enter,
    Esc,
    Back,
    Delete,
    Tab,
    Left,
    Right,
    Up,
    Down,
    Home,
    End,
    PageUp,
    PageDown,
    F8,
}

#[derive(Clone, Copy, Debug)]
pub struct Key {
    pub code: Code,
    pub ctrl: bool,
    pub alt: bool,
    pub shift: bool,
    /// The key itself, the same in every keyboard layout.
    pub vk: u16,
    /// More keys came together with this one, so it was pasted.
    pub more: bool,
    pub came: Instant,
}

pub enum Input {
    Key(Key),
    Wheel(i32),
    /// The left button.
    Mouse(reader::Mouse),
    Resize,
}

struct Before {
    input: u32,
    output: u32,
    page: u32,
}
static BEFORE: OnceLock<Before> = OnceLock::new();

fn handle(which: STD_HANDLE) -> windows_sys::Win32::Foundation::HANDLE {
    unsafe { GetStdHandle(which) }
}

pub fn open() -> bool {
    unsafe {
        let (mut input, mut output) = (0, 0);
        if GetConsoleMode(handle(STD_INPUT_HANDLE), &mut input) == 0 || GetConsoleMode(handle(STD_OUTPUT_HANDLE), &mut output) == 0 {
            return false;
        }
        let _ = BEFORE.set(Before { input, output, page: GetConsoleOutputCP() });
        SetConsoleOutputCP(65001);
        SetConsoleMode(handle(STD_INPUT_HANDLE), ENABLE_WINDOW_INPUT | ENABLE_MOUSE_INPUT | ENABLE_EXTENDED_FLAGS);
        SetConsoleMode(handle(STD_OUTPUT_HANDLE), ENABLE_PROCESSED_OUTPUT | ENABLE_VIRTUAL_TERMINAL_PROCESSING | DISABLE_NEWLINE_AUTO_RETURN);
    }
    write(b"\x1b[?1049h\x1b[2J\x1b]0;\xd0\x97\xd0\xb0\xd1\x80\xd1\x8f\x07");
    std::panic::set_hook(Box::new(|info| {
        close();
        eprintln!("{info}");
    }));
    true
}

/// Gives the window our colors, so that everything can be read in a light terminal too. A terminal that cannot do it stays as it is.
pub fn paint(back: u32, text: u32) {
    if back <= 0xffffff {
        PAINTED.store(true, Ordering::Relaxed);
        #[cfg(not(feature = "blood"))]
        write(format!("\x1b]11;#{back:06x}\x07\x1b]10;#{text:06x}\x07").as_bytes());
    } else if PAINTED.swap(false, Ordering::Relaxed) {
        #[cfg(not(feature = "blood"))]
        write(b"\x1b]111\x07\x1b]110\x07");
    } else {
        return;
    }
    #[cfg(feature = "blood")]
    write(crate::screen::osc(None, back, text, &mut [0; 32]));
}
/// What the window is called.
pub fn title(text: &str) {
    #[cfg(feature = "blood")]
    write(crate::screen::osc(Some(text), 0, 0, &mut vec![0; text.len() + 5]));
    #[cfg(not(feature = "blood"))]
    write(format!("\x1b]0;{text}\x07").as_bytes());
}
static PAINTED: AtomicBool = AtomicBool::new(false);

pub fn close() {
    paint(u32::MAX, 0);
    write(b"\x1b[0m\x1b[?25h\x1b[?1049l");
    if let Some(before) = BEFORE.get() {
        unsafe {
            SetConsoleMode(handle(STD_INPUT_HANDLE), before.input);
            SetConsoleMode(handle(STD_OUTPUT_HANDLE), before.output);
            SetConsoleOutputCP(before.page);
        }
    }
}

/// Runs before Windows ends us because the window is closed or the user leaves.
pub fn on_close(job: impl Fn() + Send + Sync + 'static) {
    static JOB: OnceLock<Box<dyn Fn() + Send + Sync>> = OnceLock::new();
    unsafe extern "system" fn handler(event: u32) -> i32 {
        if let (CTRL_CLOSE_EVENT | CTRL_LOGOFF_EVENT | CTRL_SHUTDOWN_EVENT, Some(job)) = (event, JOB.get()) {
            job();
        }
        0
    }
    if JOB.set(Box::new(job)).is_ok() {
        unsafe { SetConsoleCtrlHandler(Some(handler), 1) };
    }
}

pub fn size() -> (usize, usize) {
    unsafe {
        let mut info: CONSOLE_SCREEN_BUFFER_INFO = zeroed();
        if GetConsoleScreenBufferInfo(handle(STD_OUTPUT_HANDLE), &mut info) == 0 {
            return (80, 24);
        }
        let w = info.srWindow;
        ((w.Right - w.Left + 1).max(1) as usize, (w.Bottom - w.Top + 1).max(1) as usize)
    }
}

/// Height / width of a glyph cell, not the dimensions of the glyph's ink.
/// A pseudoconsole's hidden host has no knowledge of the viewer's font.
pub fn cell_aspect() -> Option<f64> {
    use windows_sys::Win32::UI::WindowsAndMessaging::IsWindowVisible;
    unsafe {
        let window = GetConsoleWindow();
        if window.is_null() || IsWindowVisible(window) == 0 { return None; }
        let mut font: CONSOLE_FONT_INFOEX = zeroed();
        font.cbSize = std::mem::size_of_val(&font) as u32;
        if GetCurrentConsoleFontEx(handle(STD_OUTPUT_HANDLE), 0, &mut font) == 0 { return None; }
        let size = font.dwFontSize;
        if size.X <= 0 || size.Y <= 0 { return None; }
        Some(f64::from(size.Y) / f64::from(size.X))
    }
}

pub fn write(mut bytes: &[u8]) {
    while !bytes.is_empty() {
        let mut done = 0;
        let ok = unsafe { WriteFile(handle(STD_OUTPUT_HANDLE), bytes.as_ptr(), bytes.len() as u32, &mut done, std::ptr::null_mut()) };
        if ok == 0 || done == 0 {
            return;
        }
        bytes = &bytes[done as usize..];
    }
}

pub fn listen(send: impl Fn(Input) -> bool + Send + 'static) -> std::thread::JoinHandle<()> {
    std::thread::spawn(move || {
        let mut records: [INPUT_RECORD; 256] = unsafe { zeroed() };
        let (mut high, mut down) = (None, false);
        loop {
            let mut n = 0;
            if unsafe { ReadConsoleInputW(handle(STD_INPUT_HANDLE), records.as_mut_ptr(), records.len() as u32, &mut n) } == 0 {
                return;
            }
            let mut batch = Vec::new();
            for record in &records[..n as usize] {
                match record.EventType as u32 {
                    KEY_EVENT => {
                        let key = unsafe { record.Event.KeyEvent };
                        // A character that the layout has no key for comes when Alt goes up, like the ones typed by number.
                        let by_number = key.wVirtualKeyCode == 0x12 && unsafe { key.uChar.UnicodeChar } != 0;
                        if (key.bKeyDown != 0 || by_number)
                            && let Some(read) = read_key(&key, &mut high)
                        {
                            for _ in 0..key.wRepeatCount.max(1) {
                                batch.push(Input::Key(read));
                            }
                        }
                    }
                    MOUSE_EVENT => {
                        let mouse = unsafe { record.Event.MouseEvent };
                        if mouse.dwEventFlags == MOUSE_WHEELED {
                            batch.push(Input::Wheel((mouse.dwButtonState as i32 >> 16) / 120));
                        } else {
                            let (x, y) = (mouse.dwMousePosition.X.max(0) as usize, mouse.dwMousePosition.Y.max(0) as usize);
                            let was = std::mem::replace(&mut down, mouse.dwButtonState & FROM_LEFT_1ST_BUTTON_PRESSED != 0);
                            batch.extend(match (was, down) {
                                (false, true) => Some(reader::Mouse::Press { x, y }),
                                (true, true) => Some(reader::Mouse::Drag { x, y }),
                                (true, false) => Some(reader::Mouse::Release { x, y }),
                                _ => None,
                            }.map(Input::Mouse));
                        }
                    }
                    WINDOW_BUFFER_SIZE_EVENT => batch.push(Input::Resize),
                    _ => {}
                }
            }
            let last = batch.len();
            for (i, mut input) in batch.into_iter().enumerate() {
                if let Input::Key(key) = &mut input {
                    key.more = i + 1 < last;
                }
                if !send(input) {
                    return;
                }
            }
        }
    })
}

/// A second client must never share a pending console read with the first.
pub fn stop_listener(thread: std::thread::JoinHandle<()>) -> bool {
    use std::os::windows::io::AsRawHandle;
    use std::time::Duration;
    use windows_sys::Win32::System::IO::CancelSynchronousIo;
    let start = Instant::now();
    while !thread.is_finished() {
        if start.elapsed() >= Duration::from_secs(1) {
            return false;
        }
        // The receiver is dropped. A read in progress might finish just before
        // cancellation, so retry until the handle signals termination.
        unsafe { CancelSynchronousIo(thread.as_raw_handle()); }
        std::thread::sleep(Duration::from_millis(2));
    }
    thread.join().is_ok()
}

fn read_key(key: &KEY_EVENT_RECORD, high: &mut Option<u16>) -> Option<Key> {
    let state = key.dwControlKeyState;
    let unit = unsafe { key.uChar.UnicodeChar };
    // Some terminal input arrives as a character packet without a physical key.
    let vk = match (key.wVirtualKeyCode, unit) {
        (0 | 0xe7, 3) => b'C' as u16,
        (0 | 0xe7, 27) => 0x1b,
        (vk, _) => vk,
    };
    let ctrl = state & (LEFT_CTRL_PRESSED | RIGHT_CTRL_PRESSED) != 0 || (vk == b'C' as u16 && unit == 3);
    let alt = state & (LEFT_ALT_PRESSED | RIGHT_ALT_PRESSED) != 0;
    let code = match vk {
        0x0D => Code::Enter,
        0x1B => Code::Esc,
        0x08 => Code::Back,
        0x09 => Code::Tab,
        0x2E => Code::Delete,
        0x25 => Code::Left,
        0x26 => Code::Up,
        0x27 => Code::Right,
        0x28 => Code::Down,
        0x24 => Code::Home,
        0x23 => Code::End,
        0x21 => Code::PageUp,
        0x22 => Code::PageDown,
        0x77 => Code::F8,
        // Ctrl+Insert has no Unicode payload. Keep its physical key code
        // so the application can distinguish copy from quit.
        0x43 | 0x2d if ctrl && !alt => Code::Char('c'),
        vk => {
            let ch = match unit {
                0 => return None,
                // A letter with Ctrl arrives as a control character.
                1..=31 => char::from_u32(vk as u32)?.to_ascii_lowercase(),
                0xD800..=0xDBFF => {
                    *high = Some(unit);
                    return None;
                }
                0xDC00..=0xDFFF => char::decode_utf16([high.take()?, unit]).next()?.ok()?,
                _ => char::from_u32(unit as u32)?,
            };
            Code::Char(ch)
        }
    };
    let alt = alt && key.wVirtualKeyCode != 0x12;
    // AltGr is Ctrl and Alt together and only writes a character.
    let altgr = ctrl && alt && unit > 31;
    Some(Key { code, ctrl: ctrl && !altgr, alt: alt && !altgr, shift: state & SHIFT_PRESSED != 0, vk, more: false, came: Instant::now() })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn decode(vk: u16, unit: u16, flags: u32) -> Key {
        let mut event: KEY_EVENT_RECORD = unsafe { zeroed() };
        event.wVirtualKeyCode = vk;
        event.uChar.UnicodeChar = unit;
        event.dwControlKeyState = flags;
        read_key(&event, &mut None).unwrap()
    }

    #[test]
    fn orbit_shortcut_has_no_unicode_payload() {
        assert_eq!(decode(0x77, 0, 0).code, Code::F8);
        assert_eq!(decode(0, 'w' as u16, 0).code, Code::Char('w'));
    }

    #[test]
    fn exit_and_cancel_work_for_virtual_keys_and_character_packets() {
        for key in [
            decode(0x43, 0, LEFT_CTRL_PRESSED),
            decode(0x43, 'с' as u16, RIGHT_CTRL_PRESSED),
            decode(0, 3, 0),
            decode(0xe7, 3, 0),
        ] {
            assert_eq!((key.ctrl, key.vk, key.code), (true, 0x43, Code::Char('c')));
        }
        for vk in [0x1b, 0, 0xe7] {
            assert_eq!(decode(vk, 27, 0).code, Code::Esc);
        }
        assert!(!decode(0x43, 'c' as u16, 0).ctrl);
        assert!(!decode(0x43, 'ć' as u16, LEFT_CTRL_PRESSED | RIGHT_ALT_PRESSED).ctrl);
        let insert = decode(0x2d, 0, LEFT_CTRL_PRESSED);
        assert_eq!((insert.ctrl, insert.vk, insert.code), (true, 0x2d, Code::Char('c')));
        let shifted = decode(0x43, 3, SHIFT_PRESSED | LEFT_CTRL_PRESSED);
        assert!(shifted.ctrl && shifted.shift);
    }
}
