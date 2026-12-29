# Using Zarya in a small context

Start a coding session in a trusted project with `zarya --protect`. The Windows wizard enables recovery when you select a project. The CLI accepts `--trust-project` to load the project's instructions for a single session. Read [security](../SECURITY.md) and [recovery](RECOVERY.md) before running commands against valuable files.

## Windows tool encoding

For Git Bash and direct program calls on Windows, Zarya defaults Python child processes to UTF-8 mode. This covers nested pipes, including a test runner reading a subprocess with `text=True`. It also changes the default for Python text files opened without an encoding. Specify an encoding explicitly for legacy files. Existing files are never converted by this setting.

An existing `PYTHONUTF8` setting or an explicit non-UTF-8 `PYTHONIOENCODING` takes precedence. Set `PYTHONUTF8=0` before starting Zarya to keep the Windows locale default. Python's isolated mode and programs that replace their own environment can ignore the setting. The host console, system code page and inference server settings stay unchanged.

## What happens when space runs out

The client budgets every batch of tool results against the remaining window. Long reads return a range and the next line offset when possible. Search for a distinctive name before reading an entire file. If a single line is too long, inspect a smaller range. A shortened view cannot authorize a full replacement. A precise edit still works. The display and the model can show different amounts of the same output.

The normal request keeps its selected effort. The summary uses low effort when supported, limits reasoning and can omit tool definitions to make space. A disconnect gets one retry. Only a complete, nonempty summary that reduces the prompt can replace older messages. Otherwise the host keeps the discussion and may shorten tool results in the working context. If it still cannot fit the next turn, the task stops with a diagnostic. The original journal remains available in a logged session. Private chats have no persistent conversation journal.

The client tracks repeated call and result pairs across compaction. Changing the read range or receiving new data counts as new evidence. The detector is a heuristic. A deliberate repeated inspection can still trigger it. Inspect the last result and narrow the next request. In JSON mode, a `fold` event with `fallback: true` means the replacement did not commit.

## Data preservation

When an operation could lose existing data, the agent should identify the point where a change becomes visible and describe what must remain recoverable if it fails. The Intent proposal or spec should expose that decision for review. Build and headless tasks use the same testing rule.

1. In the default workflow, `start_intent` asks the agent to state the invariant in `preserve`. Consider the finished feature running on existing data, even when starting in an empty directory. Use `none` if no stored data is at risk. In interactive work the first successful edit prompts a second look. Declare newly discovered risks on `write`, `edit`, or a modifying `bash` call. Repeat the invariant on shell commands that change the implementation.
2. Create disposable state with known contents. Interrupt the real operation after work begins and before commit. Assert that the failure occurred, reopen the stored data, compare it with the expected state and retry. Do this only within the user's permissions.
3. Set `preservation_check` on the test command to describe the fault and expected result. One command may cover the full suite. Run it directly so the exit status is visible.

Keeper checks that the tagged command actually completed successfully, including when a background job needs polling. A later successful file change, a modifying shell command marked with `preserve`, or a failed retry invalidates the evidence. An ordinary passing suite cannot clear this reminder. If testing is blocked, report the limitation. Reminders are bounded and an unresolved check produces a warning.

This check depends on the agent identifying the risk and writing a meaningful test. The harness cannot infer all changes made by shell commands or prove that a test asserted the right property. Keep independent backups. Project recovery points protect the agent's workspace separately.

## Fast test feedback

When planning and writing tests, Zarya asks the agent to exercise many logic cases through the production code in one process with fresh state. End-to-end cases still exercise real interfaces and error handling. Required isolation, black-box runs and project instructions take priority. A spec should identify the full command and a focused retry where available.

For a slow failed test command, Keeper suggests reproducing just the failing case during repairs. It adds the time spent waiting on the command and its job polls. The threshold is two seconds. The suggestion appears at most once per task and contains no command text from the tool. The agent chooses the appropriate selector. The host never runs or rewrites commands to apply the suggestion.

Keeper remembers unresolved test selections across fixes. After a focused pass it can remind the agent to rerun the original suite on the final version. When checks are unavailable, the agent should report the gap. These reminders use command and output heuristics. They do not certify coverage or change the stricter evidence rules for `--protect`. Use a direct command with its original output and exit status.

## Local benchmark

Run the [window exercise](../tools/context_bench.py) against a trusted local Glimmer endpoint configured with `ZARYA_URL` and `ZARYA_MODEL`. Use a server with at least the largest requested capacity. The client limits the prompt and response budget. Changing that limit alone does not reallocate the server's cache.

```sh
python tools/context_bench.py --prefix out/zarya --windows 4096 8192 32768 --keeper both
```

Each case uses a new directory and history, the regular tool definitions, xhigh and `--protect`. A temporary hook restricts calls to fixture reads, search, output writes and a fixed size check. No generated program runs. The external grader compares the answer to a reference, independently of the harness. `correct` refers to that comparison. `verified` means a recognized local check succeeded on a stable project tree. Here that check only confirms that the file exists with a plausible size. It cannot establish whether the answer is right.

The four cases exercise a lookup near the end of a 31 KB table, an aggregation, a typography-sensitive rewrite and a join across distant rows. The comparison alternates ordering and disables the Keeper extension for the control. That changes its reminders and reasoning policy together. The model is sampled, and the engine may reuse cached prefixes. The first run includes cold startup.

### Development measurements

Windows, RTX 3090, local Muse Glimmer 1.5 INT4, QEngine and DFlash2. The client used its own window caps. These measurements do not establish memory fit or speed on either laptop. One attempt per case per condition, 24 attempts in this paired run. The earlier exploratory runs used longer schemas and are excluded from this table.

| Window | Keeper | Correct | Local checks verified | Compactions | Fallbacks | Identical read requests repeated |
| ---: | :--- | ---: | ---: | ---: | ---: | ---: |
| 4096 | on | 4/4 | 4/4 | 1 | 0 | 0 |
| 4096 | off | 2/4 | 2/4 | 15 | 4 | 8 |
| 8192 | on | 4/4 | 4/4 | 1 | 0 | 0 |
| 8192 | off | 4/4 | 4/4 | 1 | 0 | 0 |
| 32768 | on | 4/4 | 4/4 | 0 | 0 | 0 |
| 32768 | off | 4/4 | 4/4 | 0 | 0 | 0 |

One 4096-token control run made 34 calls across 12 compactions. That observation prompted an additional stop condition for irregular repeated inspections. The table predates that condition and the final reminder to run a suite separately. Four cases cannot quantify the general effect of Keeper. The [transfer](TRANSFER.md) and [Terminal-Bench](TERMINAL.md) reports cover different builds and protocols.

After both changes, a second run with Keeper enabled passed all four external comparisons and all four local checks at each window. None of those twelve attempts required compaction or a repeated read. Median wall time across four tasks was 2.49 s at 4096, 2.67 s at 8192 and 4.36 s at 32768. These are short tasks with different sampled tool choices. They do not measure sustained decode speed or rank the window sizes. A [scripted regression suite](../core/test/verification.py) separately forces incomplete summaries, dropped connections, repeating reads and changing offsets.

## Settings

Set these in the client process. The Python launchers forward the strict sandbox setting and stream timeout. They filter experimental overrides by design. Unless stated otherwise, experimental switches are off. Use `1` to enable them.

| Variable | Behavior |
| --- | --- |
| `ZARYA_CONTEXT` | Client window in tokens, capped by server capacity. The launcher sets this from the selected plan. |
| `ZARYA_STREAM_TIMEOUT` | Stream I/O inactivity limit in seconds, 1–86400. Default 600. Allow time for cold startup and long prefills. |
| `ZARYA_REQUIRE_SANDBOX` | Refuse model shell execution without Windows PSEC. Does not isolate the network. |
| `ZARYA_COMPACT` | `logs` shortens selected command logs. `1` adds source outlines, repeated-read hints and compact search results. Window budgeting is independent of this switch. |
| `ZARYA_FOCUS` | Short tool descriptions are automatic with explicit windows through 8192. At 4096 argument descriptions are also reduced. Set `0` to retain the full descriptions. With `ZARYA_COMPACT=1`, setting `1` adds a repair hint and short descriptions at any size. |
| `ZARYA_QUICK_REPAIR` | Headless repair guidance. A successful relevant check can skip a general audit. |
| `ZARYA_LEAN` | With quick repair, suggest smaller reads and a concise finish after successful checks. |
| `ZARYA_EARLY_EDIT` | With quick repair, remind the client to move from investigation to a targeted change. |
| `ZARYA_STABLE_OUTPUT` | Normalize volatile shell output for the headless model and omit slow-command hints. |
| `ZARYA_ADAPTIVE_EFFORT` | Adjust effort during headless work on muse-sm86 starting at medium. Does not change xhigh. |
| `ZARYA_SINGLE_SOURCE` | With adaptive effort, consider a lower initial level for a single recognized source file of at most 8192 bytes. |
| `ZARYA_PREFER_EDIT` | Add a prompt reminder to prefer a narrow edit in an existing file. |
| `ZARYA_REVIEW_UNTIL` | Unix time in seconds after which optional broad rereads stop. Pending jobs and identified gaps still matter. |

Zarya Engine samples a fresh seed for each request without a seed. Pass an explicit integer seed to its HTTP endpoint for controlled comparisons. External inference servers choose their own defaults.
