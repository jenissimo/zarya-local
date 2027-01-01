# Offline Windows Blood regression

Run on Windows x64 with Python 3.11 or newer, the Windows SDK, MSVC build
environment, LLVM tools, a trusted Blood compiler and sandbox-compatible Git
Bash. Supply the locally pinned LuaJIT source archive. No model weights or
downloads are needed.

The [hosted native workflow](../.github/workflows/blood-native.yml) builds the
Windows, Linux and Apple Silicon clients with the SHA-256-pinned
[Blood v0.0.26 release](https://github.com/anomalyco/blood/releases/tag/v0.0.26).
The hosted Windows job runs the compiler and offline client tests. Use this
local driver with compatible Git Bash for the additional PSEC and
fault-injection suites.

```powershell
python -B tools/ci_windows_blood.py `
  --compiler C:\path\to\blood.exe `
  --luajit-source C:\path\to\luajit-src.crate `
  --bash C:\path\to\Git\bin\bash.exe
```

The source inventory and Git index must match the worktree, including these
CI files. The driver validates the complete inventory before exporting its
Rust-free subset to a new temporary directory. It builds a new client with
Blood unit tests, validates its marker, then runs the offline native checks
with `--wall`, the engine release check and the full engine unittest suite.
`ZE_BENCH_PREFIX` points to that freshly built client for the loopback bench.
Five fault-injection suites build separate temporary clients with a freshly
built LuaJIT library. Each stage must succeed for the driver to pass.

The checks use temporary projects and local scripted HTTP servers. Optional
real Bun tests, the legacy hybrid-client comparison and live Rust-oracle
comparisons are not enabled. This driver does not validate actual GPU
inference, audio hardware, a packaged Windows ZIP or behavior on Linux/macOS.

To verify an upgrade and rollback against a trusted Windows installation, add
`--legacy` with the path to its executable. Keep the original Lua directory
alongside that executable. The tests exchange disposable sessions between
clients and check recovery snapshots with loopback fixtures.
