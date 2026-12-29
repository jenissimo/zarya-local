# Windows client measurements

These measurements cover the development port on a single Windows x64 workstation. They include both algorithm changes and replacing some Rust code with Blood. They do not isolate a language effect.

## Paired application test

Run [blood_speed.py](../test/blood_speed.py) from the repository root with two installed clients. Both installations must be able to start the Windows process sandbox. Each has a fresh project and home for every run. The input is synthetic. A localhost server feeds the same eight model responses to each client. Both run with `--protect --json`. The test checks that the journal records an active sandbox, all seven tools report success, the result texts have the same hashes, and the edited bytes are exactly as expected. It takes one warm-up pair and alternates the execution order of subsequent pairs.

~~~powershell
python -B core/test/blood_speed.py out/reference/zarya.exe out/client/zarya.exe --pairs 10
python -B core/test/blood_speed.py out/reference/zarya.exe out/client/zarya.exe --unique --pairs 4
~~~

The reference is the installed Rust client built from the glimmer-30 release. The candidate is the native Blood entry point plus the Rust host at `cc71fa9`. Both use LuaJIT. The reference executable has SHA-256 `46180f53a97f7990b85cb2cf64ee7c613e7f772c2b2b073bb21cf5691c0bfd3e`. The candidate has SHA-256 `2535a3c7bb5cef6d3530eaf14d470fe51c6d1c3d62cda71b216615738b6eb040`.

All times below are medians in milliseconds. The log is 48,762,013 bytes. The project has 1,300 additional small files with either identical empty content or different contents. The latter workload requires a fresh journal object per file. Wall time spans process start through exit, excluding fixture creation. Per-tool time includes the checks within that tool. The total is the median of per-run sums.

| Operation | Rust, repeated | Port, repeated | Rust, unique | Port, unique |
| --- | ---: | ---: | ---: | ---: |
| Literal grep, first 100 | 33.59 | 12.44 | 33.37 | 11.70 |
| Literal grep, last line | 34.11 | 14.24 | 33.54 | 13.65 |
| Regex grep | 35.28 | 11.85 | 35.20 | 11.76 |
| Read near EOF | 31.29 | 24.26 | 30.91 | 24.51 |
| Find mask | 62.55 | 61.15 | 62.36 | 61.37 |
| Read before edit | 1.06 | 0.81 | 1.17 | 0.87 |
| Protected edit, 24 replacements | 579.80 | 276.21 | 684.48 | 446.55 |
| Total for seven calls | 775.65 | 402.67 | 880.57 | 576.60 |
| Wall time | 1458.64 | 877.32 | 4908.28 | 3567.32 |

Read-only search benefits from stopping at the requested limit. Directory traversal dominates this find workload. The recovery journal groups identical objects after checking their bytes and verifies or saves independent private objects on up to four threads. All source inputs are opened, read and closed sequentially. An earlier trial held several source handles open and prevented concurrent saves on Windows. That trial was removed. A separate writer probe saw zero sharing violations in 50 attempts with 8 files and 50 with 128 files after the change.

These are warm-cache local timings with a small number of paired samples. Machine load, filesystem, antivirus and content diversity affect the results. There is no inference in this test. Model speed cannot be inferred from it.

## Isolated components

These release-mode comparisons use the in-process reference tests. They exclude transport, GPU work and physical terminal output. The active-frame comparison also changes how values are passed to Lua.

| Workload | Rust | Port |
| --- | ---: | ---: |
| Assemble a 1,058,744-byte request | 522 µs | 189 µs |
| Parse and deliver 60 SSE deltas | 43.9 µs | 24.1 µs |
| Parse and deliver 1,800 SSE deltas | 19.24 ms | 1.02 ms |
| Publish an active tool update to Lua | 2.12 µs | 1.12 µs |
| Publish an idle update | 243 ns | 275 ns |
| Encode a full 132×44 frame | 46.43 µs | 25.28 µs |
| Cascade plus frame encoding | 123.28 µs | 93.06 µs |

The width lookup uses 272 KiB and took 1.17 ms to initialize once. HTTP header and chunk processing were similar in both implementations.

## Real model smoke test

A separate task used Glimmer xhigh with local QEngine, INT4 and DFlash2 on an RTX 3090. The agent received 100,000 JSONL events, aggregated failed requests by service using the packaged tools, wrote a JSON file and read it back. A separate program checked all four counts, the input digest and the exact set of project files. Results matched for three runs with the original tool description and three with an expanded description. The medians were 33.94 and 37.55 seconds. Both groups showed variable verification behaviour. Some runs triggered additional disposable failure checks without convincing the harness that the checks were conclusive. The original description was retained. These six runs compare prompts on one build and cannot establish end-to-end model speedup over the Rust release.
