# Historical Windows comparison builds with the Rust host

The full experimental agent enters through [main.blood](../client/main.blood). The executable contains a Blood runtime and a [Rust session host](../host/abi.rs). Building it still requires Cargo. The host owns access grants, project journals, parts of the LuaJIT and reader bindings, managed model processes, sockets, and parts of the interactive UI. Glimmer, DFlash2 and CUDA stay in the existing local inference engine.

The [standalone private chat](../standalone/README.md) and [project client](../native/README.md) build without the Rust host. Both use Blood and static LuaJIT. The project client can [start and stop managed QEngine](../native/README.md#managed-qengine-on-windows) or use the same external loopback endpoint as private chat. The project client handles multi-turn tasks with read, ls, find, regex or literal grep, edit and write. Use `--read-only` for inspection. Use `--sandbox` to add foreground PSEC commands with read-only inputs. Use [output directories](../native/README.md#output-directories) to grant build access upfront or once at the terminal. Use `--protect` for compatible project snapshots. The standalone client can list and compare iterations and extract files into a new directory offline. Protected PSEC checks can confirm a test report against the current tree and give the model one follow-up before delivery. A [native worker queue](../native/README.md#running-isolated-workers) accepts trusted host plans. The host can also [prepare isolated worker views](../native/README.md#preparing-worker-inputs) and [combine proposals for one build](../native/README.md#combining-proposals-for-one-build) offline. The [line console](../native/README.md#interactive-console) supports multiple tasks, [Intent review](../native/README.md#intent-review), [Spec and Interview](../native/README.md#spec-and-interview), private chats and compatible project sessions. Use `ZARYA_RISK_JUDGE=1` with `--protect` for [independent risk review](../native/README.md#recovery). The main Windows console supports [operator-approved HTTPS downloads](../native/README.md#https-downloads). The [full-screen Blood reader](../../reader/blood/README.md) opens local Markdown files and accepts comments on verified Spec drafts. Source-writing shell commands, background jobs and the full-screen chat UI still depend on the Rust host.

### When to compare releases

The final comparison is deferred until the full agent can run from a clean build
without Cargo, rustc, the Rust session archive or a prebuilt Rust reader. A single
executable alone is insufficient because it can contain statically linked Rust.
Keep LuaJIT and the CUDA engine. Verify protected tool execution, permissions,
recovery, private sessions, resume, the reader and interactive controls before
running a release comparison. Until then, rely on correctness and isolation tests.

The [optional profiler](../test/blood_profile.py) lives outside normal builds and
checks. Its fixed scenario exercises seven real tools on synthetic JSONL data
with a scripted local responder. Its live scenario gives the same task to a
running loopback model. The latter can choose different tools and generate
different token counts. Retain failed attempts, alternate run order, exclude
the first pair as warm-up and check the input bytes and independently counted
output. Keep the tool directory and model settings common to both clients.
Use a shared trusted Lua resource tree to isolate client changes when both
versions support the same plug-in API. Also check each release's own defaults.

The [offline viewer](../test/blood_report.py) reads local profiles of the same
client pair. The Windows counters refer to the main process. Descendant memory
is sampled and can miss short jobs. IO counts include pipes and sockets. GPU
samples cover the device, server memory covers only the supplied processes.
Use the counters-only control to detect interference from sampling. The viewer
embeds input metadata, so only process trusted local logs.

| Area | Implemented in Blood | Host responsibility |
| --- | --- | --- |
| CLI and agent | Arguments, headless events, task loop, retries, stop conditions, Intent and Spec gates | Operator input, synchronization, plug-ins, I/O and dispatch |
| Model | Request formatting, Windows loopback connection and socket I/O, HTTP framing, SSE events, token timing, repetition limits, history budgets and summary selection | Other address resolution, socket ownership, timeouts, cancellation, message ownership and journal |
| Tools | Read windows, literal grep, glob compilation and common masks, edit planning, result limits, command classification, log cleanup and test evidence | Directory traversal, full regular expressions, filesystem identity, atomic replacement, legacy code pages, local executable checks and shell |
| Recovery | Manifest path rules, permission and evidence decisions, completion and reminder policy | OS grants, durable snapshots, version checks, incident state and recovery |
| Protected profiles | Standard and relocated Windows credential stores, including absent files and private Zarya state | Discover absolute roots, preserve native-only Windows paths, canonicalize existing paths and enforce the resulting deny list |
| Windows processes in the native client | PSEC policy and lifetime, argv quoting, tool and model environments, launch, grouping, wait, cancellation and release | Approved roots and executables, pipe and file ownership, process names, job scheduling and model lifecycle decisions |
| Terminal | Editor and history transitions, chat layout and drawing, activity, timing, colours, cascade, ANSI frame encoding | Unicode widths, frame buffers, terminal handles, keyboard and mouse |

[driver.blood](driver.blood) runs a synchronous task on the agent thread. Calls into the host borrow an opaque context for the duration of that task. A nested job receives its own context. [sse.blood](sse.blood) consumes the response incrementally via callbacks. Neither module keeps foreign pointers after return. Treat Blood and the native host as a single trusted executable. The library requests no ambient capabilities, but its allowlisted native callbacks have host privileges. The child-process sandbox and filesystem checks remain mandatory wherever the original client required them.

The regular Cargo build is a reference implementation. The optional `blood` and `blood-static` Cargo features exercise the same Blood modules from a Rust entry point and support differential tests. The client build below places the entry point in Blood. All three modes use the same model endpoint and LuaJIT resources.

## Build the comparison client with a DLL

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

## Build the client with a Blood entry point

Use the compiler, standard library and LLVM environment prepared above. Build into a new prefix each time. The builder stages the shared core, client and Windows modules together and links the session archive into the executable. Its Windows runtime dependencies include the MSVC runtime and UCRT. It needs no separate Zarya, LuaJIT or Blood DLL.

~~~powershell
python -B tools/blood_client.py --compiler "$compiler" --prefix out/client --test
out/client/zarya.exe --version
python -B tools/project.py demo --prefix out/client
python -B core/test/managed_probe.py out/client/zarya.exe
python -B core/test/loopback.py out/client/zarya.exe
python -B tools/project.py check --prefix out/client --blood-static "$compiler" --wall
~~~

The wall test needs a compatible Windows process isolation setup and Git Bash. Set `ZARYA_BASH` to the full path of the installed Bash executable when needed. Supply `--lua` with the LuaJIT executable to run additional Lua tests. Run from a clean developer shell with a populated Cargo cache to add `--offline`.

The native Windows client refuses model commands when PSEC initialization or the probe fails. Its policy accepts local absolute paths, rejects UNC, and uses an explicit drive root only for listing. An explicit operator setting of `ZARYA_WALL=0` preserves the existing unprotected mode unless `ZARYA_REQUIRE_SANDBOX=1` is set. The Rust and Cargo library builds retain their previous defaults. This difference applies to the native executable built by `tools/blood_client.py` only.

The managed probe creates a temporary launcher plus an HTTP worker and never needs a GPU. It covers public and private startup, rejected health, and a detached worker. Only trusted server launchers inherit the full environment, including Windows drive state. The filtered environment for tools applies both inside PSEC and to operator commands.

The [native client transport](../windows/loopback.blood) connects directly to canonical
`127.0.0.1`, `[::1]` and `localhost` endpoints with a 100 ms limit per address.
The host handles other spellings through the existing resolver. A failed direct connection
never falls back to DNS. The host owns the connected socket so that cancellation can
interrupt an in-flight read. The loopback probe splits UTF-8 inside fixed-length and
chunked HTTP responses and checks recovery after an incomplete SSE line times out.

### Optional command-line tools

Use an unmodified checkout at [e975acb](https://github.com/jenissimo/blood/commit/e975acbb70b0aa16cc4bdb0e93d776b2dd29716d) as input. The builder checks the revision, source digest, toolchain and license. Run the tool builder with the stock Blood 0.0.26 and its own standard library.

~~~powershell
python -B tools/blood_tools.py --source ../blood-coff --prefix out/client
python -B core/test/blood_tools.py out/client/zarya.exe
python -B core/test/windows_host.py out/client/zarya.exe
~~~

The sibling `blood-bin` directory is appended only to child PATHs. Existing executables retain priority. The seven explicit command names are `bjq`, `bgrep`, `bfd`, `bsort`, `bwc`, `bsed` and `bdiff`. Flag support, output and exit status can differ from other utilities. Do not alias them globally. This build targets x64 Windows. The runtime and optional utilities carry the [Blood MIT license](../../LICENSES/Blood-MIT.txt).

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

The feature tests compare the two implementations in one process on the same inputs. They cover partial and cancelled turns, retries, time windows, Unicode, history folding, malformed JSON, test evidence, interrupted writes, and workflow gates. The Windows profile tests check every subset of 11 supported override variables. Ambiguous, verbatim or non-Unicode profiles still use the host's complete OS path implementation. A library trap is checked immediately on return. Fatal traps in the native executable or aborts in a release build terminate the process. Test-mode unwinding is handled at the callback boundary.

See [performance measurements](MEASUREMENTS.md) for the paired client test and its limitations. The compiler and runtime are pre-alpha. The experimental client is built locally. Distribution on other machines and platforms has not been validated.
