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

Add `--offline` to the build command when the Cargo cache is populated. The build script invokes Blood offline. Keep `zarya_blood.dll` beside `zarya.exe` in the installed prefix. Cargo locates it automatically for `cargo test` and `cargo run`. The headless demo checks installation and the local tool protocol. The interactive Windows chat and focused tests below exercise the ported code.

## Link Blood into the executable

The official 0.0.26 compiler refuses Windows static archives. The optional static build uses [our Windows x64 compiler branch](https://github.com/jenissimo/blood/tree/contribution/windows-coff). The [upstream discussion](https://github.com/anomalyco/blood/issues/354) includes [patcito's proposal](https://github.com/anomalyco/blood/issues/354#issuecomment-7981108643) and [acomarcho's embedding notes](https://github.com/anomalyco/blood/issues/354#issuecomment-8114937459). The compiler branch implements the feature independently.

In a new PowerShell session at the Zarya root, put the LLVM tools on PATH and build the compiler in a separate, fresh directory. We tested LLVM 21 with Clang, lld-link, llvm-ar, llvm-objcopy and llvm-nm, plus the MSVC x64 tools and Windows SDK. Start from the official Blood 0.0.26 installation. The new compiler needs a standard library built with that same compiler.

~~~powershell
$env:Path = "$env:ProgramFiles\LLVM\bin;" + $env:Path
git clone --single-branch --branch contribution/windows-coff https://github.com/jenissimo/blood.git ../blood-coff
if ($LASTEXITCODE) { throw 'Clone failed' }
Push-Location ../blood-coff
try {
    blood load --stage-only .
    if ($LASTEXITCODE) { throw 'Staging failed' }
    blood build --dev --offline blood.drive.main -o target/blood.exe
    if ($LASTEXITCODE) { throw 'Compiler build failed' }
    $build = (Resolve-Path target).Path
    & "$build\blood.exe" build --std-store "$build\std-store"
    if ($LASTEXITCODE) { throw 'Standard library build failed' }
} finally { Pop-Location }
~~~

Use that session for the static build. The installed compiler remains available for other projects. Run Cargo from `core` so its Windows x64 MSVC flags include `+crt-static`.

~~~powershell
$compiler = Join-Path $build 'blood.exe'
$env:BLOOD_STD_STORE = Join-Path $build 'std-store'
$env:BLOOD_CC = (Get-Command clang.exe).Source
python -B tools/project.py build --blood-static "$compiler" --prefix out/blood-static
out/blood-static/zarya.exe --version
python -B tools/project.py demo --prefix out/blood-static
Push-Location core
$env:ZARYA_BLOOD_COMPILER = $compiler
cargo test --locked --features blood-static -- blood flow:: chat:: activity::
Pop-Location
~~~

The [build script](../build.rs) requests `--release --emit staticlib --lto off` and links `zarya_blood.lib` into the client. This installation needs the usual LuaJIT resources but no adjacent Blood DLL. The installed [Blood MIT notice](../../LICENSES/Blood-MIT.txt) applies to the embedded runtime too. Include `--blood-static "$compiler"` with `tools/project.py check` to run the full suite against this configuration. Use a fresh shell for the stock toolchain so it locates its own standard library.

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
