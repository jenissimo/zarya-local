# Project client for Linux and Apple Silicon

The project build adds read, ls, find and grep to the [standalone client](../standalone/README.md). Explicit filename grants can enable write and edit. Blood shares the request parser, text editor, pagination, glob matching, filtering and context reduction code with Windows. LuaJIT provides the embedded prompt. A C adapter opens files relative to the project directory. There is no Rust runtime or launcher.

For English or Russian interface text, set `ZARYA_LANG=en` or `ZARYA_LANG=ru` at startup. The `/lang` menu changes the current session. Private chat inherits the selection and discards its own changes on `/back`. The POSIX client keeps these preferences in memory.

For a single project task, use `--read-only --json -p "Inspect this project"` to stream one JSON object per line on stdout. The shared Windows event format includes inference timings, answers, tool arguments and results, and a final `end` event. Treat the stream as project data, since it may contain file contents. Diagnostics use stderr. Interactive and private chat reject `--json`.

## External tool profiles

For a project request or interactive project conversation, set ZARYA_LUA to an absolute directory outside the project. Separate multiple directories with a colon. The profile replaces the default tool list. A minimal example in a file named inspect.lua follows.

~~~lua
zarya.tool {
  name = "read_notes", description = "Read notes.txt",
  run = function() return zarya.read {path = "notes.txt"} end,
}
~~~

~~~sh
ZARYA_LUA="$HOME/zarya-tools" zarya-posix --read-only --json -p "Summarize my notes"
~~~

Use trusted directories owned by your account. Symlinks, hard-linked scripts and group- or world-writable profiles are rejected. The client loads up to 32 text files ending in .lua in bytewise name order within each directory, with a limit of 128 KiB per file and 512 KiB in total. The shared LuaJIT adapter limits memory and instruction count. Operations use the same read, ls, find, grep, write and edit checks as direct calls. Grant creation or replacement explicitly. Only a full read returned directly to the model in a previous request can authorize replacement.

Each interactive task starts a fresh profile VM from the source bytes loaded at the start of the session. Restart the session to load profile changes. Private chat ignores ZARYA_LUA. Filters, builds, `/spec`, `/interview` and `/intent` are unavailable with a profile. A read-only or explicitly assigned profile conversation supports `--save-session` and `--resume`. Resume with the same Lua sources in the same order, tool schema and prompt. The journal stores a fingerprint and the conversation. Historical tool results are loaded as text. The client never reruns saved calls. For an assigned editing task, `--protect` can save confirmed profile writes and replacements for undo and redo. A failed profile call disables replay for the whole task. A plugin error can occur after a successful file operation. Inspect the project and recovery copies before retrying.

## Build

On Linux x64 and Apple Silicon the unified launcher selects Blood. Use a different directory for each installation.

With a compatible local Blood compiler, LLVM Clang and the pinned LuaJIT source archive, run these commands from the repository root.

~~~sh
python3 -B zarya.py setup --offline --compiler /trusted/bin/blood --clang /trusted/bin/clang --luajit-source /trusted/luajit-src.crate
python3 -B zarya.py doctor
python3 -B zarya.py check --offline
python3 -B zarya.py reader README.md
~~~

The compiler route emits temporary project objects for the current architecture. If you already have trusted project objects, pass `--objects DIR` instead of the two compiler flags. With all inputs in their default locations, `python3 zarya.py setup` uses `out/inspect/linux-x64` or `out/inspect/macos-arm64` and `out/luajit-src.crate`. It creates `out/zarya/zarya-posix` after a local test. Supply `--prefix DIR` on each command to use another installation. The earlier explicit `--preview --prefix DIR` syntax is still accepted.

Use the same pinned Blood compiler, standard library, LLVM Clang and LuaJIT source archive as the standalone build. Choose a new output directory. Generate objects for the target you need. Both steps require the explicit project flag. The linker checks the metadata and object architecture. Only consume build products you trust.

~~~powershell
$clang = (Get-Command clang.exe).Source
python -B tools/posix_chat.py objects --project --compiler "$compiler" --clang "$clang" --target linux-x64 --output out/inspect/linux-x64
python -B tools/posix_chat.py objects --project --compiler "$compiler" --clang "$clang" --target macos-arm64 --output out/inspect/macos-arm64
~~~

Linux requires x86-64-v3, glibc, GCC, binutils, Make and Python 3.11 or newer. File operations require openat2 and an accessible /proc/self/fd. Build the LuaJIT archive once or reuse your existing pinned Linux archive.

~~~sh
python3 -B tools/posix_luajit.py --source luajit-src.crate --output out/inspect/libluajit.a
python3 -B tools/posix_chat.py link-linux --project --objects out/inspect/linux-x64 --luajit out/inspect/libluajit.a --output out/inspect/zarya-posix
~~~

On an Apple Silicon Mac, use native arm64 Python 3.11 or newer, macOS 15 or newer and Xcode Command Line Tools. Transfer the trusted project objects, this checkout and the pinned `luajit-src-210.5.12+a4f56a4` source archive to the Mac. The source builder verifies its pinned SHA-256 and builds LuaJIT in a temporary directory; it does not download or install anything. From the repository root, choose a fresh executable path:

~~~sh
python3 -B tools/macos_chat.py --project --source luajit-src.crate --objects out/inspect/macos-arm64 --output out/inspect/zarya-posix
~~~

For a separate tool-free private client, generate another object set **without** `--project` and build it without that flag. The private and project object manifests are not interchangeable:

~~~powershell
python -B tools/posix_chat.py objects --compiler "$compiler" --clang "$clang" --target macos-arm64 --output out/private/macos-arm64
~~~

~~~sh
python3 -B tools/macos_chat.py --source luajit-src.crate --objects out/private/macos-arm64 --output out/private/zarya-chat
~~~

Alternatively, if you already have a trusted static macOS arm64 LuaJIT archive, link the matching object set on the Mac. This route checks the archive's Mach-O members and required symbols; it does not establish provenance or verify the source archive's pinned hash. `macos_chat.py` builds its own library in a temporary directory and does not export it for reuse.

~~~sh
python3 -B tools/posix_chat.py link-macos --luajit /trusted/path/libluajit.a --objects out/private/macos-arm64 --output out/private/zarya-chat
python3 -B tools/posix_chat.py link-macos --project --luajit /trusted/path/libluajit.a --objects out/inspect/macos-arm64 --output out/inspect/zarya-posix
~~~

Both macOS routes check object metadata and architecture, compile the project C adapters when requested, check for a dynamic Lua dependency, sign the executable ad hoc, verify the signature and run `--version` before publishing it. They require a new output path. Object generation and host-independent tests have run; native linking, signing, file access and conversations still need verification on a physical Apple Silicon Mac. No Mac sandbox for command execution is provided.

## Verify and run

To install the project preview in a new directory, use the source tree corresponding to your project objects. For example, from Linux x86-64 with a local static archive and an existing `out` directory, run

~~~sh
python3 -B zarya.py setup --preview --objects out/inspect/linux-x64 --luajit /trusted/path/libluajit.a --prefix out/preview
python3 -B zarya.py doctor --preview --prefix out/preview
python3 -B zarya.py check --preview --offline --prefix out/preview
python3 -B zarya.py check --preview --offline --full --prefix out/preview
python3 -B zarya.py run --preview --prefix out/preview -- --read-only
out/preview/zarya-posix --version
~~~

The optional `--full` check requires a C compiler and runs the filesystem, project, session, creation and replacement suites. On Linux it also probes process isolation, filtering and builds. Read the skip reports. Linux without Landlock ABI 3 cannot demonstrate filter enforcement on the host. Add `--kernel /trusted/path/vmlinuz` for a separate run with the installed client inside a networkless QEMU guest. Add `--bwrap /usr/bin/bwrap` to exercise isolated builds on a compatible Linux host. Both flags require trusted local files and absolute paths.

This route also accepts `--luajit-source` with the pinned local archive. On Apple Silicon use the `macos-arm64` project objects on macOS 15 or later. The installer checks architecture and profile, links, runs a two-request read-only test against a local scripted server, then publishes a new directory. No weights or Cargo are needed. The linker checks SHA-256 digests of the numbered objects, staged Blood code, generated prompts and target-specific C adapters. Rebuild the objects after source changes or when upgrading from older metadata. Keep metadata.json beside the objects. These checks detect stale or mixed files. Only accept trusted builds because anyone replacing the objects can also rewrite their metadata. The existing launcher stays in place.

From the repository root, run the local tests. The private and project integration suites use disposable loopback model fixtures; they do not test a real model or GPU. On macOS these are verification steps to perform on the target Mac, not previously demonstrated results.

~~~sh
python3 -B -m unittest discover -s tools -p 'test_posix_chat.py'
python3 -B -m unittest discover -s tools -p 'test_macos_chat.py'
python3 -B core/test/blood_chat.py "$PWD/out/private/zarya-chat"
python3 -B core/test/posix_files.py
python3 -B core/test/posix_project.py "$PWD/out/inspect/zarya-posix"
python3 -B core/test/posix_sessions.py "$PWD/out/inspect/zarya-posix"
python3 -B core/test/posix_create.py "$PWD/out/inspect/zarya-posix"
python3 -B core/test/posix_replace.py "$PWD/out/inspect/zarya-posix"
~~~

Launch from a project you want the local model to inspect. Use a trusted external server bound to loopback. The server can retain prompts, tool results and cache entries. By default the client keeps history in memory. A literal prompt can remain in shell history. Use -p - to read it from standard input.

~~~sh
export ZARYA_URL=http://127.0.0.1:18089/v1
# Save absolute executable paths before changing into the project.
PROJECT_CLIENT="$PWD/out/inspect/zarya-posix"
PRIVATE_CLIENT="$PWD/out/private/zarya-chat"
"$PRIVATE_CLIENT" -p 'Hello'
cd /path/to/trusted/project
"$PROJECT_CLIENT" --read-only -p 'Where are command line options parsed?'
"$PROJECT_CLIENT" --read-only --interactive
"$PROJECT_CLIENT" --allow-write notes.md -p 'Read the project and create notes.md with build instructions.'
"$PROJECT_CLIENT" --allow-edit README.md --allow-write notes.md -p 'Fix typos in README.md and summarize the changes in notes.md.'
"$PROJECT_CLIENT" --private
~~~

Use `-p` for one task. For an ongoing read-only conversation, start at a terminal without `-p` or pass `--interactive` for line-based input. Each line starts a task. The project history includes past answers and tool results. It lasts until `/new`, `/clear` or exit. Use `/effort low`, `medium`, `high` or `xhigh` to adjust reasoning effort.

Use `--trust-project` only after reviewing the project. It adds the root `AGENTS.md`, or `CLAUDE.md` only when `AGENTS.md` is absent, as trusted instructions. The client checks a regular, single-link UTF-8 file of at most 1 MiB and includes at most 60,000 bytes at a UTF-8 boundary. Unsafe files stop the request. It does not search parent or nested directories, add file permissions, or send these instructions to private chat. Assigned-file and private sessions reject the flag. The instructions are loaded when the project session starts.

On a terminal, Left and Right move through the input, Home and End jump to its ends, and Backspace and Delete remove characters. Up and Down browse up to 32 earlier lines in memory and preserve the current draft. Each edited line holds up to 4,096 Unicode characters; the terminal beeps at the limit. Project and private input histories are separate, and private input history is erased on return. Redirected input keeps its existing line protocol. A `TERM=dumb` terminal uses the system's normal line input.

Use `/private` or `/incognito` for a separate conversation without tools or project messages. Inside it, `/new` and `/clear` clear only private history. Use `/back` to discard that conversation and return to the previous project and effort setting. Use `/exit` to leave the client. Lines starting with a slash are treated as local commands in both parts of this interactive project session.

In interactive project chat the first attempt to write, edit or run a sandbox build pauses the whole batch. The model can inspect files and propose a plan. Type feedback to revise it, `/approve` to allow fresh calls for this task, or `/cancel` to discard the proposal. Approval never expands the command-line grants. Use `/intent TASK` to start with a proposal or `/build TASK` to skip review for one task. Single requests with `-p` run directly. A terminal discards queued input before each proposal prompt. An explicit `--interactive` pipe trusts the input script, so keep model output out of that pipe.

Use `/interview TASK` to have the model inspect the project and ask one to four questions before drafting. Choose a numbered option or type an answer. Each question is a separate tool call. The first inspection must succeed before the client offers the question tool.

Use `/spec TASK` to review a complete Markdown draft before implementation. The model can inspect the project while drafting. Use `/reader` for the document viewer, `/view 12` for numbered source lines, or `/note 12-15 explain the failure case` to annotate a range. Type feedback for the entire document or use `/send` to submit notes. Each revision gets its own review. Send or clear pending notes before using `/approve`. Use `/cancel` to discard the draft.

By default the approved document stays in the conversation. An opt-in saved session can include it. With `--allow-write SPEC.md` approval creates the file. With `--allow-edit SPEC.md` the model must first read the full original, and approval replaces it with a recovery copy of the original. A failed publication stops implementation. Approval covers the displayed revision only. During implementation the client rejects further file tool changes to SPEC.md in this task. All other changes still require their own startup grants.

An interactive terminal shows elapsed time and the current response phase. Without token counts from the server the indicator reports chunks. While the project assistant answers, the status line shows the latest text that fits beside the counters. Use /thoughts open to preview reasoning there and /thoughts fold to hide it. The setting lasts for the current process. Private chat shows counters only. Redirected output and single requests omit this status line.

Press Ctrl+C while waiting for a model response to cancel the current task. The client closes the socket, drops the partial reply and returns to interactive input. In single-task mode it exits with code 130. Read-only and private conversations return to the previous completed turn. If a write or edit tool has run, earlier file operations remain in effect and their results stay in memory with a cancellation notice. Check those changes before retrying. At an edited prompt Ctrl+C discards the draft and queued terminal input; Ctrl+D on an empty prompt exits. With the unified launcher, a second Ctrl+C during the same stalled server request stops the application.

The model can request multiple batches per task, up to 128 calls. Repeated identical inspections stop the task. Large tool messages can be shortened in the model context. An invalid response or an unexpected network failure ends the session. Linux can optionally run fixed filters or isolated build commands as described below. The client has no downloads or managed inference. Single project requests and interactive project conversations support external Lua tool profiles.

## Reading a project document offline

Run `/absolute/path/to/zarya-posix --reader README.md` from a project, or use
`python3 /path/to/zarya.py reader --preview --prefix /trusted/preview README.md`.
Both commands work without a model or server. In a project conversation use
`/reader README.md`. The viewer uses the file tools' project and credential
checks and accepts UTF-8 documents up to 1 MiB. Opening a document sends
no model request and creates no conversation entry. In a terminal, `q` or
Esc saves reading positions and local notes including quoted lines to
`sessions/<project id>/reader.state` under the private state directory.
Set `ZARYA_NO_SESSION=1` for memory-only reading. See the
[reader guide](../../reader/blood/README.md#local-notes-and-reading-positions).

Use the arrow keys or PgUp/PgDn to move, `[` and `]` to jump between headings,
`/` to search, `n` and `N` to repeat, `v` to switch to the source, `l` to
inspect internal links and `b` to go back. Press `q` or Esc to close the
viewer. Ctrl+C also exits while searching. Redirecting any standard stream
selects the plain text rendering. The offline `--reader-diff` and
`--reader-blocks` interfaces use the same JSON protocol as Windows.

## Creating and editing assigned files

Give one `--allow-write` option per new project-relative filename. The parent directory must exist. The model may create an assigned UTF-8 file with mode 0600 once. A later write to the same name is refused. The read-only profile rejects all writes.

Give one `--allow-edit` option per existing project-relative filename. The model can use edit for precise replacements and write for whole-file replacement. Each attempt requires a complete read in an earlier request of the same task. A partial read, a result shortened to fit context, an earlier task or a read in the same tool batch cannot authorize a change. A single read is limited to 50 KiB and the requested line count. Each edit or write accepts up to 1 MiB of JSON. The host refuses to empty a populated file with write. An edit must match the original text unambiguously.

Both types of grants can be repeated, with up to 128 distinct, nonoverlapping paths in total. Granted paths cannot contain backslashes. Assignment mode keeps conversation history in memory and cannot resume or save a session. Tool access to inspect other ordinary project files remains available.

The host validates the entire batch of tool arguments and assignments before acting. A filesystem error can occur after an earlier valid file was created. An occupied name always wins. If the final publication or durability check is inconclusive, the client stops the task. Inspect the destination before retrying.

### Recovering the previous version

Edits require an ordinary writable file owned by the current user, with one link and no extended attributes or special mode bits. The client holds the original file open, compares its identity and contents, then exchanges it with the prepared replacement. Linux requires `RENAME_EXCHANGE`. macOS uses `RENAME_SWAP` and needs testing on real hardware. The replacement keeps ordinary permission bits and group ownership. Unsupported filesystems and metadata fail closed.

The previous file stays under `.zarya-recovery/` beside the target. The client prints its name to standard error. This per-directory store is private to the owner, contains its own `.gitignore`, and is inaccessible to the project tools. It holds real file contents, including writes made later through an editor's already-open handle. Review both files before restoring or deleting a copy. Versions are retained until you remove them. A failed attempt can leave an unused staged file there. Do not commit or distribute this directory.

In an interactive project session, `/recovery PATH BACKUP-NAME` compares the current file with one explicitly named `.zarya-…tmp` copy in its sibling recovery directory. It reports whether their contents matched during inspection; it does not show either file to the model or modify them. The copy name does not prove which file or task produced it, or that a swap completed. Copies can change after inspection, so review them before any manual action.

For the latest completed ordinary task, `/undo` reverses a group of confirmed creations and replacements and `/redo` reapplies them. The client lists the paths and requires a foreground terminal and an explicit `yes`. It checks every write or edit grant, current file, version and recovery directory before asking and again after confirmation. A file replaced by a different inode fails the check even with identical contents. A rewrite restoring identical bytes on the same inode is detectable only when the filesystem timestamp advances.

Repeated edits of one path are combined from the first original to the last result only when each exchange used the previous publication. Paths that returned to their original contents drop out. An interrupted chain or failed write attempt makes the whole task ineligible. Each replacement version is limited to 50 KiB. The budget of 128 tool calls includes creations and the required reads for replacements, allowing at most 64 distinct replacements. Sandbox builds and reviewed SPEC or intent tasks do not produce undo records. Lua profiles produce undo records only with `--protect`.

Use `/diff [PATH]` to compare originals with current files, including later edits. Use `/diff --task [PATH]` to see saved results, even after undo. Both require the corresponding write or edit grants for the group and current read permission for the selected files. Output goes to stderr, stays out of model history and shows one bounded hunk per file. Binary contents are omitted and terminal controls escaped. Viewing a record cannot create it or restore permission to undo a changed file.

Undo moves each newly created file into its sibling `.zarya-recovery` directory. Redo checks that copy and creates a fresh file only if the public name is still free. The copy remains in recovery. After undo, `/diff` shows no visible change for a creation and `/diff --task` shows the saved text. Both refuse to display it if the retained file fails verification or another file occupies the public name.

Use `--protect` with `--allow-write PATH` for each creation and `--allow-edit PATH` for each replacement to keep this record under `ZARYA_HOME` or `~/.zarya` across restarts. The private record contains the original, replacement and created text. It accepts earlier single-file and replacement group formats and limits encoded records to 20 MiB. Without `--protect`, recovery uses memory and leaves the last protected record alone. Starting another protected task, changing grants, starting a new conversation or entering private mode clears the protected record.

The client invalidates the record before replay and saves a new one only after every operation succeeds. Files are handled individually. A later failure can leave a partially applied group. The client reports the path and number of confirmed operations and disables further replay. Check the working files and the retained copies in each `.zarya-recovery` directory. A crash can also leave recovery unavailable.

The exchange is atomic for a pair of names. The surrounding checks cannot prevent another process from modifying or moving files at the same time. A concurrent substitution just before a move can send the substituted file to recovery. If a post-exchange check fails, the original may be in the recovery directory and the destination may already have changed. The client stops without automatically retrying the write.

## Saving project conversations

Choose an explicit name to record a new conversation or resume an existing one in the same project. Use 1 to 64 ASCII letters, digits, underscores or hyphens, without a leading hyphen or extension.

~~~sh
"$PROJECT_CLIENT" --read-only --save-session parser -p 'Find the parser tests.'
"$PROJECT_CLIENT" --read-only --resume parser --interactive
~~~

To save an editing conversation, supply explicit `--allow-write` or `--allow-edit` paths together with `--save-session`. Repeat the same create and replace assignments and `--protect` setting when resuming. The order of the flags may differ. After resuming, read a file again before replacing it. Changing file rights closes the journal and starts a new conversation. The saved history contains completed turns. A completed protected turn saves eligible undo data before appending its conversation. If that append fails, the completed file changes can still be undone. If a turn ends before file changes are confirmed, inspect the working files and any recovery copies before retrying.

`/resume` lists up to 32 recent candidates for this project after validating each journal; enter its number, or 0 to cancel. Busy, damaged or inaccessible journals are omitted, and the currently open journal is busy. `/resume NAME` switches directly to a validated project session. A failed switch keeps the current conversation. `/new` and `/clear` close the project journal and start an in-memory conversation. Inside `/private` these commands affect only private memory. The client never records private messages. `--no-session` or `ZARYA_NO_SESSION=1` disables all project history on disk, including resume.

Use `/compact` or `/compact FOCUS` between project tasks to request brief handoff notes without tools. The client keeps the original user requests and tool records as untrusted historical data, retains a recent tail of complete call groups, and refuses a result that does not fit or fails validation. It applies no changes if the summary is incomplete. The journal retains the original rows and appends a fold record only after a successful summary. After the first explicit `/compact`, older POSIX builds cannot open that journal; this version continues to read older journals. Private chat does not use project compaction.

Sessions are plaintext under `$ZARYA_HOME/sessions` or `$HOME/.zarya/sessions`, grouped by project device and inode. The recorded project path must still match. Use a private local directory outside the project with an absolute path and no symlinks. Directories use 0700 and files use 0600. Tool inputs and results can contain sensitive material. The host locks each journal for one writer and appends a turn after the model completes it. A failed first turn can leave a header with the project path. No historical tool calls execute during replay.

File locks are advisory. Keep the state directory away from other writers. An interrupted filesystem write can leave an incomplete journal. The client refuses to resume damaged or incomplete turns and leaves the file available for inspection.

## File access

In an interactive project conversation, `/access` lists file grants and `/access -N` revokes the numbered grant for this process. A session started with at least one file grant can add a project-relative file with `/access create PATH` or `/access replace PATH`; read-only and sandbox-only sessions cannot add file grants. Every change starts a new in-memory conversation so earlier tool calls and instructions cannot carry a stale assignment. These commands do not change filter or isolated-build permissions.

* Start in an ordinary, visible project directory. The filesystem root, home directories and their parents, hidden directories and configured credential locations are unsuitable. The client protects both `credentials` and `credentials.toml` under a configured `CARGO_HOME`, including their resolved paths. On macOS it also protects Keychains, Accounts, Safari and Application Support under the Library directories of the login and configured homes. Relative or unresolvable credential overrides can deny access.
* Use portable relative paths. Both platforms share conservative Windows filename restrictions, including reserved device names and backslash separators. Symbolic links, multiply linked files, special files and mount crossings are refused. File size is limited to 8 MiB.
* Find and grep use case-sensitive ignore rules on these targets. Ignore rules guide discovery. They do not protect a file from an explicit read. Keep secrets outside the project even when ignored.
* Descriptor checks and metadata comparisons can reject concurrent changes. They cannot prevent another local process from rewriting a file. Inspect a stable tree. File grants alone provide no program execution. Linux filters and isolated builds each require their own explicit option.

## Running an isolated Linux build

During an active build, Ctrl+C stops the task and discards its disposable workspace. In interactive mode the prompt returns without a model retry. The next request includes the tool cancellation. Earlier changes made with the separate file tools remain in the project. In single-task mode the client exits with code 130.

This preview assumes a trusted distribution toolchain. It exposes read-only directories under /usr including bin, lib64, available include and libexec, and individual library directories excluding modules and wsl. Keep private data out of those trees. The launcher rejects nested mounts and overlap with the project, home or configured credential paths. Use ext4, XFS or tmpfs for these paths. On WSL use a project in the Linux filesystem.

Each call takes up to 128 assigned inputs of up to 8 MiB each, with 16 MiB total including framing. The default timeout is 30 seconds and the maximum is 120. Output is limited to 64 KiB per stream. Temporary filesystems allow 128 MiB in /tmp and 256 MiB in /work. File size is capped at 64 MiB. The process limits cover 128 MiB of address space per process and 64 threads per real user ID. Busy accounts may fail the startup check.

For an aggregate budget, set `ZARYA_BUILD_CGROUP` to the absolute path of your delegated cgroup v2 directory below /sys/fs/cgroup. It must belong to your account, with no group or other write permission. Enable the memory and pids controllers for children in advance. Run the client in a separate child of that directory with permission to move its own child processes between the two groups. The kernel must provide memory.swap.max and cgroup.kill. The client does not change permissions or enable controllers.

Each command gets a fresh leaf with 256 MiB for the launcher and its descendants together, zero swap and a maximum of 32 tasks. The client stays outside the leaf. A group OOM stops the build and returns a memory error. The client kills any remaining descendants and removes the leaf at the end of the call. An invalid setting or missing delegation blocks execution, including during startup. If the variable is absent, only the per-process and filesystem limits apply. Use a separately limited VM when delegation is unavailable for untrusted workloads.

On Linux x86-64, `--sandbox` enables a `bash` tool for commands in a disposable Bubblewrap workspace. It is an explicit operator choice: without this flag the project client does not offer a shell. The client checks that the sandbox can start before contacting the model and refuses to fall back to an unisolated command if the check fails. The macOS client does not provide this profile.

Select each file the build needs with a separate `--build-input` option. Paths are project-relative filenames, not directories or glob patterns. The client reads the current bytes through the checked project adapter for each command and places snapshots at the corresponding paths under `/work`. Unlisted project files are not made available to the command. Each invocation gets a fresh workspace; generated files and other changes in it are discarded, so a later command must rebuild them.

For example, after setting `PROJECT_CLIENT` and changing into the project as above:

~~~sh
"$PROJECT_CLIENT" --sandbox \
  --build-input src/main.c --build-input src/common.h \
  -p 'Compile src/main.c in the isolated workspace and report the result.'
~~~

No `--build-input` is needed for a command that does not need project files. `--bwrap /absolute/path/to/bwrap` selects a different trusted Bubblewrap executable; the default is `/usr/bin/bwrap`. It and its path must pass the client's trust checks. Availability of Bubblewrap, Linux namespaces and the required host toolchain affects which commands can run. The build environment exposes selected system toolchain directories, not a copy of the operator's home or the project tree, and has no network access. It does not install missing tools or dependencies.

The model supplies a command and optional timeout to `bash`; the call must be alone in its batch. Its exit code and bounded stdout and stderr go back to the model, and unsafe or non-text output is rejected. A failed command or a failed sandbox check is reported as an error or nonzero exit; neither is evidence that a build passed.

`--build-input` and `--bwrap` require `--sandbox`. The sandbox cannot be combined with `--read-only`, the `--private` or `--chat` launch modes, `--protect`, `--allow-output` or `--ask-output`. A project conversation can still enter `/private`; that separate chat has no project tools. `--allow-filter` can be used alongside the build profile. `--allow-write` and `--allow-edit` are separate permissions for the project file tools: granting a build input does not grant a host write, and granting a host write does not automatically add the file to `/work`.

To check the profile with disposable fixtures and a scripted local model, supply the project executable and the trusted Bubblewrap path:

~~~sh
python3 -B core/test/posix_build.py "$PWD/out/preview/zarya-posix" --bwrap /usr/bin/bwrap
~~~

## Running a fixed Linux filter

On Linux x86-64 an operator can grant specific stdin filters for this process. For example, allow the model to count lines in a project file using the installed `wc` binary.

~~~sh
out/preview/zarya-posix --read-only --allow-filter /usr/bin/wc --filter-arg -l -p 'Count the lines in README.md with wc.'
~~~

Repeat `--allow-filter` for distinct program names, up to 16. Only use trusted filters with safe arguments. Each argument follows its own `--filter-arg` directly after the program. The client advertises only the basenames to the model. The `filter` tool accepts a program name and a project-relative path. It must be the only call in its batch. Private chat has no such tool. A resumed session cannot grant permission.

The client captures up to 1 MiB through the same checked file adapter as `read`. It sends the bytes through a pipe and grants the child no project file descriptors or file access. A closed pipe can detect an incomplete send but cannot prove the program processed every byte. Limits are five seconds, 256 MiB of virtual address space and 16 KiB each for stdout and stderr. Results include the exit code. The host rejects binary and unsafe terminal output. Results can still contain sensitive text and are visible to the model and any enabled project history.

Use an unprivileged account on a system with Landlock ABI 3 or later. Only root-owned ELF files in `/usr/bin` and a fixed glibc and loader under `/usr/lib/x86_64-linux-gnu` qualify. Symlinks and group- or world-writable components are rejected. Programs requiring other libraries, threads or subprocesses may fail. There is no unisolated fallback. The macOS build refuses filter grants.

The stand-alone supervisor in supervise_linux.c runs one program with the sandbox_linux.c adapter. It limits elapsed time, virtual address space and each output stream. The caller can signal cancellation through a file descriptor. The supervisor waits for the child on all normal and forced stops. It requires exclusive ownership of child reaping, stable descriptors and a single-threaded launch context.

The filter profile uses the supervisor for a single fixed filter. The separate build profile below has its own execution policy. The address space limit does not measure resident memory.

The child requires Landlock ABI 3 or later, seccomp and `close_range`. It drops inherited descriptors, uses a fixed environment and accepts only pipes as standard streams. Its working directory grants no access. The caller grants specific regular files by open descriptor, up to 128 single-link inputs and 64 trusted program or library files. The filter denies network sockets, file writes and process creation. Programs needing subprocesses or threads cannot run in this profile. Metadata operations such as `stat` can still report file attributes outside the selected set. An open handle alone does not freeze the file contents.

Run as an ordinary user on Linux x86-64 with glibc, Linux development headers and a C compiler. The test uses generated files. It checks the allowed file, unassigned neighbours, links, a hidden environment file, a recovery file, inherited descriptors and environment, network, process creation and writes. A separate test runs `cat` under the syscall filter.

~~~sh
python3 -B core/test/posix_sandbox.py --require-landlock
python3 -B core/test/posix_filter.py "$PWD/out/preview/zarya-posix"
~~~

On an older kernel, omit `--require-landlock` to check the refusal path and seccomp in isolation. The local runner also tests supervisor cleanup with a test-only stub. The stub runs only the compiled test fixture and provides no isolation. For a full check without changing the host kernel, use a trusted local Ubuntu kernel with a built-in serial console, initramfs and Landlock support. This route needs QEMU x86, cpio, static glibc development files and Ubuntu's x86-64 loader and library paths. It boots a temporary RAM filesystem with no guest network, disk image or host shares. The init process runs all three tests as an unprivileged user using the real sandbox adapter. No project, credentials, model or user home is copied.

~~~sh
python3 -B core/test/posix_sandbox.py --kernel /path/to/vmlinuz
python3 -B core/test/posix_sandbox.py --kernel /path/to/vmlinuz --client out/preview/zarya-posix
~~~

The optional client run additionally copies the trusted project executable, runtime libraries and `wc` into RAM. It enables only guest loopback to exercise a scripted model, an isolated line count and rejection of escape codes in filter output. No host service or model is needed.

## Checking file creation and replacement

A separate test exercises the filesystem adapter in a temporary project. It covers a late arrival, simultaneous writers, failed flushes, credential paths, links, special files and cleanup.

~~~sh
(
    set -eu
    work=$(mktemp -d)
    trap 'rm -f "$work/check" && rmdir "$work"' EXIT
    cc -std=c11 -Wall -Wextra -Werror -O2 core/test/posix_publish.c -o "$work/check"
    "$work/check"
)
~~~

Linux requires anonymous temporary files and /proc/self/fd on the test system. Unsupported filesystems fail closed. The Darwin implementation uses a random named sibling and still needs native testing. Both paths require a stable parent directory. A process with the same user ID can move directories during a call. Directory and file identity checks can detect some of those changes. After the destination is linked, a failed durability or identity check returns a distinct uncertain result and preserves the destination for inspection.
