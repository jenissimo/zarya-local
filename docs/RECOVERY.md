# Recovering project files

Run Zarya from a specific project directory. Keep `ZARYA_HOME` outside it and use the same account, physical project path and state directory for recovery. If the project moves, the client looks up a different journal. Read the [security notes](../SECURITY.md) before letting the model run commands.

## Start a protected task

With the client on your path and a trusted local model configured, try a small change in a disposable copy.

~~~sh
zarya --protect -p "Add a regression test for an empty input and run it."
zarya --iterations
~~~

`ZARYA_PROTECT=1` also enables protection. The first command runs the model. The second prints a JSON array of local points and works without a running model. The client still needs its Lua files. On Windows you can also start an interactive session with `zarya --protect`.

Zarya saves an initial snapshot and checks the project around agent writes, edits and Bash commands. It can refuse broad cleanup, detect unexpected changes and ask for a focused check before finishing. A shell script can perform many operations between snapshots. An interrupted task may have only its earlier points.

## Inspect and extract

1. Pause other writers. Save any newer edits separately. Use the `Before` and `after` identifiers in the incident notice. If the notice is unavailable, inspect `zarya --iterations` for the relevant task. Check `kind`, `at` (Unix milliseconds), `files` and `skipped`. A `checked` point can predate the final edits.
2. Compare the selected pair with the current working tree. The following example uses PowerShell. Paste complete point IDs, including the hyphen.

~~~powershell
$before = Read-Host 'Earlier point ID'
$after = Read-Host 'Later point ID'
zarya --compare $before $after
~~~

| Result | Meaning for paths changed between the two points |
|---|---|
| `unchanged` | The live path matches the earlier version |
| `ready` | The live path matches the later version. Review the earlier state before deciding what to restore |
| `conflicts` | The live path differs from both versions. Preserve the current copy and merge by hand |
| `skipped` | Part of a capture was incomplete. Inspect those paths separately |

3. Extract into a **new directory** under an existing, permitted parent. Choose one of these examples. Substitute actual relative file names from the earlier point. A new file added after that point has no earlier bytes to extract.

~~~powershell
zarya --extract $before recovered-files --only src/parser.rs --only tests/parser.rs
zarya --extract $before recovered-tree
~~~

The first example selects files. The second extracts the entire saved tree and requires a complete capture. On Bash, set `before` and `after` to the IDs and use the same commands. Recovery operations run separately from agent tasks and cannot be combined with `--private`, resume or chat.

4. Review the extracted files before running any code. Compare them with the live files, merge only the changes you intend and rerun the relevant checks. Extraction verifies hashes and current permissions. It refuses an existing destination and leaves the original files and Git index untouched. After an interrupted extraction, inspect the partial directory and choose another new name.

## Understand verification

In a normal protected task, `$ZARYA_HOME/iterations` defaults to `~/.zarya/iterations`. Each project has a directory with `points`, `trees`, `objects` and `events.jsonl`. Match a point ID to a file under `points` to find the corresponding journal. Read the latest `session` and `final` events for the task together with any later background events. Avoid concurrent tasks in one project.

* `session.psec` records whether the Windows process boundary was active at task start. `host_ack` records whether a separate host was required to acknowledge copies.
* `final.checked` identifies the latest saved check, if any. `final.verified` indicates that the captured tree still matched that check with no outstanding tracked problems at that point. `uncertain` also covers a missing check. A task can end with unverified work.
* A direct check needs a successful exit, recognized positive evidence and stable files. A test that writes a new report can require a second run on the stable tree. Hidden failures in pipelines, skipped tests, unusual output and unfinished processes can prevent confirmation. The parser is heuristic. Use independent tests to assess actual behavior.

An attended protected session asks before a command classified as ambiguous. Consent applies once. Recognized destructive and external operations still receive a refusal. The direct CLI enables journaling with `--protect` or `ZARYA_PROTECT=1`. The Windows wizard selects it for a project. The destructive-operation filter also runs without journaling.

A full-file replacement requires the last unchanged version seen through a complete read or the client's own successful write. A partial read supports a precise edit. The client stages content in a sibling file and checks the destination again before publishing. A hard-linked destination requires manual attention. Avoid simultaneous writes by other programs. On Unix the lock is advisory.

For a check that stays unconfirmed the `after.reason` field distinguishes indirect execution, overlapping jobs, incomplete capture, changes to the tree and missing evidence. A final `2>&1` preserves the status of an otherwise direct test. Shell pipelines still need a direct rerun. A successful size or syntax check only confirms that property. Check the task's expected output separately.

The optional risk judge is off by default. `ZARYA_RISK_JUDGE=1` enables advisory requests to the current loopback model for some unexpected changes in protected, nonprivate sessions. This separate request contains counts, action type, temporary IDs, file categories and backup and check status. The judge has no tools or authority to grant access, execute commands or restore files. It may narrow the review, defer or acknowledge a verified rewrite. A timeout or invalid reply leaves the issue open.

## Coverage and limits

Only the working project is captured. Extra `--allow` directories and temporary folders outside it are outside the journal. The [Windows capture policy](../core/native/README.md#recovery) defines eligibility independently of Git. Excluded items may be absent even with an empty `skipped` list.

| Limit | Scope |
|---|---|
| 8 MiB per file, 48 MiB of file data per tree | Single regular files with captured permission bits on Unix or the read-only flag on Windows |
| 8,192 entries, 48 directory levels, 4 MiB manifest | Large or unsupported trees can have gaps |
| 512 MiB of stored objects and records, 4,096 points per project | Identical content can be reused. Old points are never automatically evicted |
| 16 MiB per event log, 64 KiB per event | A failed mandatory journal write can prevent further operations |

Exclusions include Git metadata, dependency and cache directories, selected secret filenames and key extensions, ELF binaries and some build products. A directory named `target` requires a recognized cache tag to qualify as a Cargo cache. Symbolic links, reparse points, multiple hard links, inaccessible files and nonportable names can make a capture incomplete. Store critical assets separately and verify extraction on a sample project.

`--private` uses temporary recovery data with cleanup on normal exit. Keep a separate backup for later recovery. `--host-checkpoints` requires a separately provisioned Linux runner with a trusted host mirror and a read-only acknowledgement mount. The standalone client provides no such mirror.
