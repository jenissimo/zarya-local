# Windows client measurements

These measurements cover the development port on a single Windows x64 workstation. They include both algorithm changes and replacing some Rust code with Blood. They do not isolate a language effect.

## Paired application test

Run [blood_speed.py](../test/blood_speed.py) from the repository root with two installed clients. Both installations must be able to start the Windows process sandbox. Each has a fresh project and home for every run. The input is synthetic. A localhost server feeds the same eight model responses to each client. Both run with `--protect --json`. The test checks that the journal records an active sandbox, all seven tools report success, the result texts have the same hashes, and the edited bytes are exactly as expected. It takes one warm-up pair and alternates the execution order of subsequent pairs.

~~~powershell
python -B core/test/blood_speed.py out/reference/zarya.exe out/client/zarya.exe --pairs 10
python -B core/test/blood_speed.py out/reference/zarya.exe out/client/zarya.exe --unique --pairs 4
~~~

The reference is the installed Rust client built from the glimmer-30 release. The candidate is the native Blood entry point plus the Rust host at `efb2566`. Both use LuaJIT. The reference executable has SHA-256 `46180f53a97f7990b85cb2cf64ee7c613e7f772c2b2b073bb21cf5691c0bfd3e`. The candidate has SHA-256 `3708e1de34fb5121cd08269ecbdb99423fb08135387b06755934b17ffe4f7cc3`.

All times below are medians in milliseconds. The log is 48,762,013 bytes. The project has 1,300 additional small files with either identical empty content or different contents. The latter workload requires a fresh journal object per file. Wall time spans process start through exit, excluding fixture creation. Per-tool time includes the checks within that tool. The total is the median of per-run sums.

| Operation | Rust, repeated | Port, repeated | Rust, unique | Port, unique |
| --- | ---: | ---: | ---: | ---: |
| Literal grep, first 100 | 40.88 | 15.78 | 37.40 | 14.07 |
| Literal grep, last line | 40.19 | 17.80 | 39.62 | 17.01 |
| Regex grep | 41.76 | 15.61 | 39.91 | 15.34 |
| Read near EOF | 29.91 | 23.66 | 28.69 | 23.44 |
| Find mask | 60.49 | 57.99 | 60.29 | 58.30 |
| Read before edit | 1.07 | 0.79 | 1.06 | 0.76 |
| Protected edit, 24 replacements | 551.35 | 272.72 | 661.80 | 395.98 |
| Total for seven calls | 768.15 | 406.43 | 870.19 | 526.97 |
| Wall time | 1441.20 | 867.18 | 4895.51 | 3469.73 |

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
| Chat cache, 36 rows | 3.25 µs | 2.16 µs |
| Tool card, 200 rows | 471.46 µs | 79.79 µs |
| Collapsed tail, 10 rows | 30.21 µs | 4.42 µs |
| Plain log, 100,800 bytes | 154.61 µs | 55.68 µs |
| Progress updates, 93,600 bytes | 199.05 µs | 38.09 µs |

The width lookup uses 272 KiB and took 1.17 ms to initialize once. HTTP header and chunk processing were similar in both implementations.

## Real model smoke test

A separate task used Glimmer xhigh with local QEngine, INT4 and DFlash2 on an RTX 3090. The agent received 100,000 JSONL events, aggregated failed requests by service using the packaged tools, wrote a JSON file and read it back. A separate program checked all four counts, the input digest and the exact set of project files. Results matched for three runs with the original tool description and three with an expanded description. The medians were 33.94 and 37.55 seconds. Both groups showed variable verification behaviour. Some runs triggered additional disposable failure checks without convincing the harness that the checks were conclusive. The original description was retained. These six runs compare prompts on one build and cannot establish end-to-end model speedup over the Rust release.

A subsequent protected smoke test of `efb2566` finished in 10.96 seconds with the correct counts for all four services, the original input intact and one new file. The server was already running. The model selected its own ten tool calls. This single run is a functional check. Only the paired test above fixes the workload for a speed comparison.
