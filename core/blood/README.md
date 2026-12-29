# Blood in the Windows chat client

The optional Cargo feature `blood` runs two parts of the chat UI in [Blood](https://blood-lang.org/). The default client builds without the Blood toolchain.

* [flow.blood](flow.blood) accepts a count of new screen letters and a frame time in milliseconds. It smooths the gaps between bursts, counts hidden and shown letters, and flushes pending letters when streaming stops. Rust owns the history of visible letters, the screen layout and the LuaJIT overlay.
* [decode.blood](decode.blood) accepts cumulative engine token counts and signed nanoseconds from a per-reply origin. A two-second window sampled at least 100 ms apart fits 21 entries including both endpoints. Blood reports live tokens per second after 300 ms and returns zero for a missing or stale rate. Rust still computes the final per-task rate from successful engine timings.

The [Rust bridge](../src/blood.rs) owns all storage. Each call borrows one C-compatible record for its duration and checks the current thread's Blood trap code immediately. No text, model data, Lua objects or handles cross the boundary. The package has no dependencies and requests no host capabilities. The agent loop, tool permissions, inference protocol and LuaJIT extensions are unchanged.

## Build a local client

Tested on Windows x64 with Blood 0.0.26, LLVM Clang 21 and the MSVC Rust toolchain. Install [Blood](https://github.com/anomalyco/blood/releases/tag/v0.0.26) and put `blood.exe` and `clang.exe` on PATH. Alternatively set `BLOOD_CC` to the full path to `clang.exe`. Start at the repository root and use an unused prefix.

~~~powershell
blood --version
python -B tools/project.py build --blood --prefix out/blood
out/blood/zarya.exe --version
python -B tools/project.py demo --prefix out/blood
~~~

Add `--offline` to the build command when the Cargo cache is populated. The build script invokes Blood offline. Blood 0.0.26 does not emit Windows static libraries. Keep `zarya_blood.dll` beside `zarya.exe` in the installed prefix. Cargo locates it automatically for `cargo test` and `cargo run`. The headless demo checks installation and the local tool protocol. The interactive Windows chat and focused tests below exercise the ported code.

## Compare the implementations

~~~powershell
Push-Location core/blood
blood check
blood lint
blood test --release
Pop-Location
Push-Location core
cargo test --locked --features blood -- blood flow:: chat:: activity::
cargo test --locked -- flow:: chat:: activity::
Pop-Location
python -B tools/check_sources.py
~~~

The feature tests run the current Rust reference and the linked Blood implementation in one process on the same synthetic traces. They compare hidden counts before and after each frame, completion, letter indices and ages, accepted token totals and exact optional rates. Inputs include empty chunks, overlapping bursts, time reversals, expiration boundaries, duplicate counts and repeated wraps of the sampling window. No model or network server is necessary.

The compiler and runtime are pre-alpha. This feature is for local evaluation. A runtime trap fails the call with an assertion. Other platforms and binary distribution of the experimental build have not been validated.
