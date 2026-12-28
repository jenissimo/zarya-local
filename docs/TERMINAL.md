# Terminal-Bench 4.1 pilot

**2/8** saved workspaces passed independent checks. **1/8** passed and exited normally. The watchdog interrupted 6/8 sessions. A workspace can already be correct at the cutoff. Counting successful stops answers a separate question about the agent.

The [Meta model card](https://huggingface.co/meta-models/Muse-Glimmer-1.5-30B-INT4#benchmarks) reports 34.9% on Terminal-Bench 4.1. The [evaluation methodology](https://research.meta.ai/static/muse-glimmer-1-5-evaluation-methodology#page=4) describes 66 tasks with pass@1 averaged over three attempts, run by Artificial Analysis. Our pilot uses a previously selected subset, a different agent, local task environments, verifier adapters, a smaller fixed budget and one attempt. These results cannot establish parity or a performance difference.

## Local results

| Task | Version | Checks | Grader | Exit | Grader + normal exit | Agent s | Grader s | Reported output tokens | Decode tok/s |
|---|---|---:|---|---|---|---:|---:|---:|---:|
| cargo-flight-dispatch | 2.4.0 | 32/40 | no | timeout | no | 300.8 | 13.7 | 36,462 | 141.2 |
| embedding-drift-monitor | 2.3.0 | 11/11 | yes | timeout | no | 300.8 | 22.5 | 38,268 | 170.7 |
| telecom-entity-resolution | 2.0.8 | 0/10 | no | timeout | no | 301.2 | 4.5 | 33,466 | 186.4 |
| fin-saccr-rwa | 3.0.6 | 24/24 | yes | normal | yes | 279.0 | 3.8 | 44,214 | 164.5 |
| production-planning | 2.0.6 | 1/20 | no | timeout | no | 301.3 | 3.9 | 46,586 | 191.7 |
| session-window-debug | 2.3.0 | 8/9 | no | normal | no | 226.5 | 9.8 | 39,487 | 183.2 |
| sound-change-cascade | 2.0.8 | 0/7 | no | timeout | no | 300.6 | 3.2 | 35,416 | 145.6 |
| photonic-waveguide-routing | 2.1.1 | 12/14 | no | timeout | no | 300.6 | 4.5 | 376 | 503.4 |

Reported output was 274,275 tokens over 2310.8 seconds of agent time, or 118.7 reported tokens/s end to end. The pooled decode rate was 167.9 tokens/s over 209 of 214 calls with engine timings. Decode uses total predicted tokens divided by total prediction time. Interrupted requests without a final usage report add no tokens to either total. Wall time includes tool calls and waiting. Model startup and independent grading are separate. Other CPU work on the same host could affect elapsed time.

On photonic-waveguide-routing the last request ran into the deadline without a usage report. The unusually high decode rate in this row describes only three short calls totaling 376 tokens. The grader reported a missing routing output. Passing individual checks can reflect properties of the starting workspace. Only the full grader verdict counts.

## Protocol

* RTX 3090, QEngine with the local end-of-turn fix, [Muse Glimmer 1.5 30B INT4 and assistant](MODELS.md), DFlash2, no steering vector. QEngine restarted once per task. Rust and LuaJIT client from the stable `glimmer-04r1` deployment, Linux headless mode. This pilot does not score the new client.
* One attempt per task, `xhigh` effort, temperature 1, top-p 0.95, top-k 64, context 262144, answer limit 65536. The first seed equals 271828 plus the first six hexadecimal digits of SHA-256 of the task name interpreted as a number. Each subsequent call adds one. Local containers ran without public network access. The client had 300 seconds of wall time. Process shutdown can slightly exceed the limit.
* The isolated grader evaluated the saved workspace even on timeout. The client saw neither hidden acceptance tests nor results. Previously used tasks were selected for local availability before this run. No retries or task replacements.
* [Terminal-Bench release](https://github.com/harbor-framework/terminal-bench/releases/tag/v4.1.0) Git `4070d6cef56a7d20cb5dc98d5e10ada88a6b9440`. The local adapter and task images differ from the full external evaluation.
* SHA-256 of the normalized local protocol `abacc2929eab2deec88140ae0ea6a200581edd70db0f2f3991102e809a46e26b`.
* SHA-256 of the Linux client `e78b15917a375cdfa05cf3b732a07bd08a7d1dbc4094cf265ca9323c44f652a5`.
* SHA-256 of the local QEngine library `45d018fd0351fb11c15c32a6c7bf01fbf78f9c9bb2b99711bf7f841c5375c4c7`.
* SHA-256 of the local verifier adapter `0d18fe22c396401f9f21bcedd4f307f55051e13e44ac5609e182c50256ff5d73`.

Raw conversations, submissions, private environments and grader files are excluded from the release. See the [evaluation overview](EVALUATION.md) for the separate client comparison.
