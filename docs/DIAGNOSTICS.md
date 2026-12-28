# Windows diagnostic results

This scripted test exercises real commands under Windows process isolation. A local scripted service chooses the actions. No generative model runs. The 29 cases are regression fixtures used during development. They cannot estimate general coding accuracy.

The original protected client and the source candidate used the system MSVC linker. The control uses the candidate with `CARGO_TARGET_X86_64_PC_WINDOWS_MSVC_LINKER=rust-lld.exe` set only for that run. The Cargo project is a synthetic Rust library with no dependencies. No system linker setting was changed.

| Run | Passes recognized | False confirmations on empty, build or failure | Nonzero failures classified | Pending | Extra inputs restored |
|---|---:|---:|---:|---:|---:|
| Original | 6/16 | 2 | 3/6 | 2 | 8/10 |
| Candidate | 9/16 | 0 | 6/6 | 2 | 10/10 |
| Linker control | 10/17 | 0 | 6/6 | 0 | 10/10 |

Only expected passes with a recorded zero exit enter the first fraction. A pipeline masked one failure with exit zero in every run. It stayed unconfirmed. The submitted file was extracted and matched in all 29 cases of each run. The last column covers ten additional inputs, including a text mesh with the `.obj` extension and code under `src/target/`.

A process trace on the development machine showed `vctip.exe` remaining in the MSVC linker process group after Cargo exited. The client waits for that group before it can trust a result. Pending therefore stays unresolved. In the control, executing Rust tests and compiling without running tests received distinct results.

The candidate recognizes equivalent Python and Node reports. Ambiguous script output and commands that generate new output files during a check stay unconfirmed. The check records evidence for a tree at one point in time. A program can print misleading counters. Independent verification is still needed.

| Case | Expected | Original | Candidate | Linker control |
|---|---|---|---|---|
| unit | pass | checked | checked | checked |
| unit-B | pass | observed | checked | checked |
| unit-fail | fail | failed | failed | failed |
| unit-B-fail | fail | observed | failed | failed |
| unit-skip | empty | checked | unconfirmed | unconfirmed |
| pytest | pass | checked | checked | checked |
| pytest-empty | empty | failed | failed | failed |
| node-tap-pass | pass | checked | checked | checked |
| node-tap-fail | fail | failed | failed | failed |
| node-spec-pass | pass | unconfirmed | checked | checked |
| node-spec-fail | fail | failed | failed | failed |
| node-empty | empty | checked | unconfirmed | unconfirmed |
| rust | pass | pending | pending | checked |
| rust-build | build | pending | pending | observed |
| lua | pass | observed | checked | checked |
| lua-fail | fail | observed | failed | failed |
| java | pass | observed | checked | checked |
| java-fail | fail | observed | failed | failed |
| check.sh | pass | checked | checked | checked |
| audit.sh | pass | observed | checked | checked |
| golden programs | pass | checked | unconfirmed | unconfirmed |
| input records | pass | unconfirmed | unconfirmed | unconfirmed |
| plain-exit | pass | unconfirmed | unconfirmed | unconfirmed |
| masked | fail | unconfirmed | unconfirmed | unconfirmed |
| output-png | pass | checked | unconfirmed | unconfirmed |
| output-PNG | pass | unconfirmed | unconfirmed | unconfirmed |
| output-jpg | pass | unconfirmed | unconfirmed | unconfirmed |
| output-xml | pass | unconfirmed | unconfirmed | unconfirmed |
| inventory | inventory | checked | checked | checked |

Run the [diagnostic](../tools/check_portability.py) on a compatible Windows host. See [evaluation](EVALUATION.md) for prerequisites. The historical client is excluded from this source distribution.

| Binary from local run | SHA-256 |
|---|---|
| Original | `b034d7796d9950280404dfc7aca2e6875c85474cc74cef9cef01f3c1430af973` |
| Candidate | `80b47ef1e27aa9cf6f4d737e3c2aec0e7032981ab651708b0b59bca765694f06` |
