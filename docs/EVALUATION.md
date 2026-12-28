# Evaluation

The independent projects and Terminal-Bench use different clients, inputs and grading protocols. Scripted tests exercise the client separately from the live model.

## Independent projects

The [three-way comparison](TRANSFER.md) used four new tasks covering Rust, Lua, SQLite and a CSV schedule. All three modes passed all four hidden checks and stopped normally. The final recovery copies matched all twelve submissions. None of the twelve sessions met the harness's internal standard for a verified final state. An agent can produce correct work and run a custom check that the harness cannot interpret.

The reduced mode omitted the Lua keeper while retaining protection and recovery. Four tasks with one attempt each leave too much uncertainty to decide whether to remove the keeper. The cases are now known. Use new tasks for future comparisons.

## Local installation

The extracted source built offline on Windows x64 and Linux x86-64 with cached dependencies. Both installations completed the scripted loopback exercise and recovery in a directory with spaces. The Windows run also checked process isolation. Linux ran inside a container.

The relocated Windows client connected to a separate QEngine instance at a 16,384-token client limit. It produced the expected JSON from a small CSV file and recovered a byte-identical copy. The session ended normally with Windows process isolation active. Its internal verification remained unresolved. An additional risk-review exercise with a scripted actor and live reviewer confirmed that a favorable model opinion could not override the client's refusal.

Two [image input](MODELS.md#image-input) paths passed with the INT4 assistant enabled and again with it disabled. Each test used a fresh PNG with a six-digit number and a colored circle. Direct attachment required no tool calls. The other path required a single image read. These checks cover input routing and simple recognition on the [reference GPU](HARDWARE.md). They say little about complex screenshots or long contexts.

## Windows portability

Read the [paired diagnostic results](DIAGNOSTICS.md). These cases are known to the developers. They exercise completion evidence and recovery independently of model behavior.

Run `python tools/check_portability.py matrix.json` after the standard build. This Windows-only diagnostic expects PSEC, a compatible Git Bash, Python with pytest, Node, Cargo with an MSVC toolchain, Java and Lua on PATH. Set `ZARYA_BASH` for a separate Bash installation. The output contains local command text and may include absolute paths. Keep it private until reviewed.

## External reference

The [eight-task pilot](TERMINAL.md) used the stable deployment. Two saved workspaces passed the independent grader. One of those two sessions ended normally. Six of eight sessions reached the 300-second cutoff.

Meta reports 34.9% for Terminal-Bench 4.1 on the [INT4 model card](https://huggingface.co/meta-models/Muse-Glimmer-1.5-30B-INT4#benchmarks). The [evaluation methodology](https://research.meta.ai/static/muse-glimmer-1-5-evaluation-methodology#page=4) describes Artificial Analysis, 66 tasks and three trials for pass@1. Our local protocol selects eight previously available [Terminal-Bench 4.1.0](https://github.com/harbor-framework/terminal-bench/releases/tag/v4.1.0) tasks, uses local containers and verifier adaptations, and allows a single attempt per task. The executor and budgets differ. This subset cannot establish a ranking relative to the published score.
