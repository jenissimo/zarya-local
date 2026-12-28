//! The few functions of QuickJS that a renderer needs. No files, no network, no timers: its libc is not built.
use std::ffi::{CStr, c_char, c_int, c_void};
use std::time::{Duration, Instant};

#[repr(C)]
#[derive(Clone, Copy)]
struct Value {
    u: u64,
    tag: i64,
}
const EXCEPTION: i64 = 6;
const UNDEFINED: Value = Value { u: 0, tag: 3 };

unsafe extern "C" {
    #[cfg(not(windows))]
    fn JS_NewRuntime() -> *mut c_void;
    #[cfg(windows)]
    fn JS_NewRuntime2(functions: *const heap::Functions, heap: *mut c_void) -> *mut c_void;
    fn JS_FreeRuntime(rt: *mut c_void);
    fn JS_SetMemoryLimit(rt: *mut c_void, limit: usize);
    fn JS_SetMaxStackSize(rt: *mut c_void, size: usize);
    fn JS_SetInterruptHandler(rt: *mut c_void, call: extern "C" fn(*mut c_void, *mut c_void) -> c_int, opaque: *mut c_void);
    fn JS_NewContextRaw(rt: *mut c_void) -> *mut c_void;
    fn JS_AddIntrinsicBaseObjects(ctx: *mut c_void) -> c_int;
    fn JS_AddIntrinsicDate(ctx: *mut c_void) -> c_int;
    fn JS_AddIntrinsicEval(ctx: *mut c_void) -> c_int;
    fn JS_AddIntrinsicRegExp(ctx: *mut c_void) -> c_int;
    fn JS_AddIntrinsicJSON(ctx: *mut c_void) -> c_int;
    fn JS_AddIntrinsicMapSet(ctx: *mut c_void) -> c_int;
    fn JS_AddIntrinsicTypedArrays(ctx: *mut c_void) -> c_int;
    fn JS_FreeContext(ctx: *mut c_void);
    fn JS_Eval(ctx: *mut c_void, input: *const c_char, len: usize, name: *const c_char, flags: c_int) -> Value;
    fn JS_GetException(ctx: *mut c_void) -> Value;
    fn JS_FreeValue(ctx: *mut c_void, v: Value);
    fn JS_NewStringLen(ctx: *mut c_void, s: *const c_char, len: usize) -> Value;
    fn JS_ToCStringLen2(ctx: *mut c_void, len: *mut usize, v: Value, cesu8: bool) -> *const c_char;
    fn JS_FreeCString(ctx: *mut c_void, s: *const c_char);
    fn JS_GetGlobalObject(ctx: *mut c_void) -> Value;
    fn JS_GetPropertyStr(ctx: *mut c_void, this: Value, name: *const c_char) -> Value;
    fn JS_Call(ctx: *mut c_void, f: Value, this: Value, argc: c_int, argv: *const Value) -> Value;
    fn JS_RunGC(rt: *mut c_void);
}

extern "C" fn late(_: *mut c_void, end: *mut c_void) -> c_int {
    let end = unsafe { *(end as *const Option<Instant>) };
    end.is_some_and(|end| Instant::now() > end) as c_int
}

/// A heap of its own: at the end all memory goes back at once and leaves no holes of some MB in the heap of the program.
#[cfg(windows)]
mod heap {
    use std::cell::Cell;
    use std::ffi::c_void;
    use windows_sys::Win32::System::Memory::*;

    // The question for the size of a block does not say which engine it is.
    thread_local!(static NOW: Cell<*mut c_void> = const { Cell::new(std::ptr::null_mut()) });

    #[repr(C)]
    pub struct Functions(
        extern "C" fn(*mut c_void, usize, usize) -> *mut c_void,
        extern "C" fn(*mut c_void, usize) -> *mut c_void,
        extern "C" fn(*mut c_void, *mut c_void),
        extern "C" fn(*mut c_void, *mut c_void, usize) -> *mut c_void,
        extern "C" fn(*const c_void) -> usize,
    );
    pub static FUNCTIONS: Functions = Functions(empty, new, free, resize, size);

    extern "C" fn empty(heap: *mut c_void, count: usize, size: usize) -> *mut c_void {
        count.checked_mul(size).map_or(std::ptr::null_mut(), |size| unsafe { HeapAlloc(heap, HEAP_ZERO_MEMORY, size) })
    }
    extern "C" fn new(heap: *mut c_void, size: usize) -> *mut c_void {
        unsafe { HeapAlloc(heap, 0, size) }
    }
    extern "C" fn free(heap: *mut c_void, block: *mut c_void) {
        if !block.is_null() {
            unsafe { HeapFree(heap, 0, block) };
        }
    }
    extern "C" fn resize(heap: *mut c_void, block: *mut c_void, size: usize) -> *mut c_void {
        if block.is_null() { new(heap, size) } else { unsafe { HeapReAlloc(heap, 0, block, size) } }
    }
    extern "C" fn size(block: *const c_void) -> usize {
        if block.is_null() { 0 } else { unsafe { HeapSize(NOW.get(), 0, block) } }
    }

    pub struct Heap(pub *mut c_void);
    impl Heap {
        pub fn new() -> Option<Heap> {
            let heap = unsafe { HeapCreate(0, 0, 0) };
            NOW.set(heap);
            (!heap.is_null()).then_some(Heap(heap))
        }
    }
    impl Drop for Heap {
        fn drop(&mut self) {
            unsafe { HeapDestroy(self.0) };
        }
    }
}

/// One engine for each thread. It has to stay in the thread that made it.
pub struct Engine {
    rt: *mut c_void,
    ctx: *mut c_void,
    end: Box<Option<Instant>>,
    // Goes last, after the engine.
    #[cfg(windows)]
    _heap: heap::Heap,
}

impl Engine {
    pub fn new(memory: usize, stack: usize) -> Option<Engine> {
        unsafe {
            #[cfg(windows)]
            let heap = heap::Heap::new()?;
            #[cfg(windows)]
            let rt = JS_NewRuntime2(&heap::FUNCTIONS, heap.0);
            #[cfg(not(windows))]
            let rt = JS_NewRuntime();
            if rt.is_null() {
                return None;
            }
            JS_SetMemoryLimit(rt, memory);
            JS_SetMaxStackSize(rt, stack);
            let mut end = Box::new(None);
            JS_SetInterruptHandler(rt, late, (&mut *end as *mut Option<Instant>).cast());
            // Only what pele uses, so that the linker leaves out the rest.
            let ctx = JS_NewContextRaw(rt);
            let parts = [
                JS_AddIntrinsicBaseObjects,
                JS_AddIntrinsicDate,
                JS_AddIntrinsicEval,
                JS_AddIntrinsicRegExp,
                JS_AddIntrinsicJSON,
                JS_AddIntrinsicMapSet,
                JS_AddIntrinsicTypedArrays,
            ];
            if ctx.is_null() || parts.iter().any(|add| add(ctx) != 0) {
                return None;
            }
            Some(Engine {
                rt,
                ctx,
                end,
                #[cfg(windows)]
                _heap: heap,
            })
        }
    }

    fn text(&self, v: Value) -> Result<String, String> {
        unsafe {
            if v.tag == EXCEPTION {
                let e = JS_GetException(self.ctx);
                return Err(self.text(e).unwrap_or_else(|_| "?".into()));
            }
            let mut len = 0;
            let p = JS_ToCStringLen2(self.ctx, &mut len, v, false);
            JS_FreeValue(self.ctx, v);
            if p.is_null() {
                JS_FreeValue(self.ctx, JS_GetException(self.ctx));
                return Err("not a string".into());
            }
            let text = String::from_utf8_lossy(std::slice::from_raw_parts(p.cast(), len)).into_owned();
            JS_FreeCString(self.ctx, p);
            Ok(text)
        }
    }

    pub fn eval(&mut self, mut source: String, time: Duration) -> Result<String, String> {
        *self.end = Some(Instant::now() + time);
        source.push('\0'); // the parser wants to see the end
        self.text(unsafe { JS_Eval(self.ctx, source.as_ptr().cast(), source.len() - 1, c"pele".as_ptr(), 0) })
    }

    /// Calls a global function with strings and stops it when the time is over.
    pub fn call(&mut self, name: &CStr, args: &[&str], time: Duration) -> Result<String, String> {
        *self.end = Some(Instant::now() + time);
        unsafe {
            let global = JS_GetGlobalObject(self.ctx);
            let f = JS_GetPropertyStr(self.ctx, global, name.as_ptr());
            let args: Vec<Value> = args.iter().map(|a| JS_NewStringLen(self.ctx, a.as_ptr().cast(), a.len())).collect();
            let out = JS_Call(self.ctx, f, UNDEFINED, args.len() as c_int, args.as_ptr());
            for v in args.into_iter().chain([f, global]) {
                JS_FreeValue(self.ctx, v);
            }
            let out = self.text(out);
            *self.end = None;
            JS_RunGC(self.rt);
            out
        }
    }
}

impl Drop for Engine {
    fn drop(&mut self) {
        unsafe {
            JS_FreeContext(self.ctx);
            JS_FreeRuntime(self.rt);
        }
    }
}
