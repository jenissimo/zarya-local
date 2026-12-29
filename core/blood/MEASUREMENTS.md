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

## Directory filtering and protected Windows launch

A second paired run used `f8244f4` (SHA-256 `21191049d0d122892bbd2a3a48f1f188b4872d618e272c543bfc554402ab8270`) and the same reference, fixtures, alternating order and pair counts. Absolute times shifted with host load. Compare the builds within each run. The directory walker now checks the leaf name against the mask before canonicalizing its path. Every directory and every matching entry still passes through the access check. This algorithm change applies to both builds made from the new source. In a separate paired traversal test the broad mask `*` was almost unchanged (35.30 to 35.03 ms). The selective mask `*.rs` matched 55 of 1,300 files.

| Operation | Rust, repeated | Port, repeated | Rust, unique | Port, unique |
| --- | ---: | ---: | ---: | ---: |
| Literal grep, first 100 | 39.42 | 13.88 | 45.47 | 15.90 |
| Literal grep, last line | 39.73 | 15.95 | 46.23 | 18.25 |
| Regex grep | 41.87 | 13.59 | 53.63 | 15.26 |
| Read near EOF | 32.13 | 26.44 | 46.90 | 39.92 |
| Find mask | 67.58 | 5.59 | 114.85 | 8.59 |
| Read before edit | 1.11 | 0.83 | 1.70 | 1.18 |
| Protected edit, 24 replacements | 618.06 | 312.24 | 1083.12 | 654.80 |
| Total for seven calls | 844.83 | 395.91 | 1383.98 | 753.06 |
| Wall time | 1586.48 | 937.88 | 6244.39 | 4201.44 |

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

## Windows process startup and external tools

The native client at `b195517` includes the Blood Windows launcher and job supervision.
The candidate SHA-256 was `521ed4e16bada3cfe5b8b08f1e29d5c29f0fc88da7bf30fd5b66ec4bca737fad`.
Set `ZARYA_BASH` to the installed Git for Windows `bin/bash.exe`, and install the optional
Blood utilities beside the candidate under `blood-bin`. Use the same reference as above.

~~~powershell
python -B core/test/blood_speed.py out/reference/zarya.exe out/client/zarya.exe --utilities same --pairs 16
python -B core/test/blood_speed.py out/reference/zarya.exe out/client/zarya.exe --utilities blood --pairs 16
~~~

Each run executes four tiny commands directly and again via Bash. The commands use absolute
executable paths and check line counts, numeric sorting with deduplication, a regular expression
common to both implementations, and substitution in UTF-8 text in a filename with spaces.
The test checks exact output including newlines. A failed tool excludes its entire pair from
timing, remains in the report, and makes the benchmark exit unsuccessfully.

| Median, ms | Release with Git | Port with Git | Release with Git | Port with Blood tools |
| --- | ---: | ---: | ---: | ---: |
| Direct wc | 48.85 | 49.09 | 49.20 | 47.99 |
| Direct sort | 38.97 | 39.13 | 39.45 | 38.94 |
| Direct grep | 61.85 | 61.16 | 60.70 | 29.51 |
| Direct sed | 44.99 | 45.08 | 45.19 | 29.24 |
| Bash grep | 92.20 | 92.23 | 91.87 | 76.08 |
| Total for all eight calls | 531.42 | 517.46 | 512.33 | 466.64 |
| Full client run | 766.18 | 758.35 | 734.48 | 690.43 |
| Completed measured pairs | 14/16 | 14/16 | 16/16 | 16/16 |

The first experiment failed on two direct calls on the candidate, Git grep in pair 8 and
Git sed in pair 14, both with Windows status `0xC0000142`. Two shorter preliminary runs also
hit that status. The existing shell code documents this intermittent start failure under PSEC.
Replaying an arbitrary argv command can repeat its side effects. The client leaves the failure
visible. Identical programs show little difference in launch times. In the second experiment
the eight-call total decreased by 8.9%. These measurements reflect startup on tiny inputs.
They do not establish equivalence of command-line options or throughput on large files.
Keep the Blood programs available under their own names.

## Real model smoke test

A separate task used Glimmer xhigh with local QEngine, INT4 and DFlash2 on an RTX 3090. The agent received 100,000 JSONL events, aggregated failed requests by service using the packaged tools, wrote a JSON file and read it back. A separate program checked all four counts, the input digest and the exact set of project files. Results matched for three runs with the original tool description and three with an expanded description. The medians were 33.94 and 37.55 seconds. Both groups showed variable verification behaviour. Some runs triggered additional disposable failure checks without convincing the harness that the checks were conclusive. The original description was retained. These six runs compare prompts on one build and cannot establish end-to-end model speedup over the Rust release.

A subsequent protected smoke test of `efb2566` finished in 10.96 seconds with the correct counts for all four services, the original input intact and one new file. The server was already running. The model selected its own ten tool calls. This single run is a functional check. Only the paired test above fixes the workload for a speed comparison.

The same independent checks passed with `b195517` in 17.48 seconds and seven tool calls.
The number of generated tokens, tool plan and inference latency vary across live runs.
