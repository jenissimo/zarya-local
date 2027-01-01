# Contributing to Zarya

Start with a short description of the user-visible problem and the smallest way to reproduce it. For a behavior change include a test that fails before the fix. Keep language-specific examples in fixtures. Prefer tests that vary paths, file types, interpreter flags, working directories and report formats while keeping the underlying task constant.

## Check a change

Use Python 3.11+ from the repository root. For Windows x64, follow the [Blood build prerequisites](docs/WINDOWS.md#developer-build) and run in a Native Tools shell with Git Bash available. Supply trusted local inputs. The full regression compares the checkout to the Git index, so stage the changes you intend to check first.

~~~powershell
python -B tools/ci_windows_blood.py --compiler (Get-Command blood.exe).Source --luajit-source out/luajit-src.crate --bash $env:ZARYA_BASH
~~~

The driver builds a fresh client without Cargo, runs scripted loopback and sandbox tests and discards the temporary installation. For a quicker check of an installed Blood client use `python zarya.py check --offline --prefix out/zarya`. For Linux and macOS see the [POSIX Blood preview](core/posix/README.md).

### Legacy Rust comparison

Use a new client prefix. On macOS use `python3`.

~~~sh
python -B tools/check_sources.py
python tools/project.py build --prefix out/candidate
python tools/project.py check --prefix out/candidate
cargo test --locked --manifest-path reader/Cargo.toml -- --test-threads=2
python -B engine/tools/release.py
~~~

Then run the engine suite from `engine/`. Set `ZE_BENCH_PREFIX` to the client installation so that the three scripted tool-call scenarios exercise the actual Rust client. In PowerShell use the following commands.

~~~powershell
Set-Location engine
$env:ZE_BENCH_PREFIX = (Resolve-Path '../out/candidate').Path
python -B -m unittest discover -s tests
~~~

In a POSIX shell run `cd engine` and then `ZE_BENCH_PREFIX=../out/candidate python3 -B -m unittest discover -s tests`. These tests use a scripted server and require no GPU or model download. Pillow is optional for the in-memory image test.

The check runs locked Rust tests, a scripted session with the installed client and integration tests using local loopback servers. Cargo can fetch dependencies on the first run. With a populated Cargo cache add `--offline` to both commands. Use a fresh prefix each time. Additional options for `check` include `--lua lua` and the Windows-only `--wall` for compatible Git Bash. A separate ignored Rust test expects a local archive of private model calls that is excluded from the distribution.

* Enforce permissions in the client host. A new tool or extension must respect folder permissions and the chosen isolation boundary.
* Test both successful and failed commands. Include zero-test runs, filtered output and background completion when relevant.
* Keep fixtures synthetic. Remove tokens, user names, prompts from real sessions, machine-specific paths and generated files. Review [SECURITY.md](SECURITY.md) before reporting sensitive issues.
* Identify the source and license of third-party material. Preserve upstream notices and describe modifications. Submit only contributions you have the right to license under the terms of [Apache-2.0](LICENSE).

## Release checklist

Keep [SOURCE_FILES.txt](SOURCE_FILES.txt) sorted, with one reviewed repository-relative path per line. The default checker reads only those files. After staging an intended change, run `python -B tools/check_sources.py --index` from the root to check that the Git index matches the inventory and the reviewed working files. Untracked build outputs and caches stay outside that check. Never include a model, local session, recording, access token or compiled runtime in this source list.

1. Confirm version, lock files, dependencies, license inventory and tested platform support.
2. Build from an exported source tree on Windows and Linux. Exercise the demo, the test suite and an actual task with the intended inference server. Test relocation to a fresh directory with spaces.
3. Record reproduction settings, timeouts and failures. Keep task solutions, grading fixtures and raw conversations outside the release.
4. Inspect the complete archive for unwanted files and personal data. Rebuild twice from identical sources and verify the archive digest. Arrange a private security contact before announcing the repository.
5. Review CI on the intended commit. Publish a version tag and checksums only after the maintainer approves the release.
