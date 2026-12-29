# Native project tools on Windows x64

This development build runs a single project task using Blood and static LuaJIT. It needs a running local model server. The [private chat build](../standalone/README.md) excludes the project modules entirely. Both share their argument parser, prompt loader, console, loopback HTTP client and model protocol with this build.

**Project mode can now change files.** Start with `--read-only -p` to inspect an unfamiliar project. Use an isolated copy or a version-controlled project for edits. The native client does not yet offer a recovery journal.

## Build and verify

Use the [same compiler and static LuaJIT library](../standalone/README.md#build-and-verify) as for chat. Choose an unused output directory. There is no Cargo or Rust library in this build. Python prepares the source tree, embeds the version from Cargo.toml and the trusted prompt and tool descriptions, and invokes the Blood compiler offline. The build removes the shared modules' C export annotations in the staging directory so their functions can be called directly with Blood services.

~~~powershell
python -B tools/blood_chat.py --agent --compiler "$compiler" --luajit C:\path\to\static\lua51.lib --prefix out/native --test
python -B core/test/native_agent.py out/native/zarya.exe
python -B core/test/native_changes.py out/native/zarya.exe
python -B core/test/native_events.py out/native/zarya.exe
~~~

The integration tests use a temporary Windows project, real junctions and hard links, and a scripted local model. They exercise fragmented SSE, multiple calls, history, output, loop detection, path restrictions, competing file changes, alternate streams and private chat without loading weights.

## Use

Run in the project directory. Set ZARYA_CONTEXT to the context size of your server. A literal task can appear in process listings or shell history. Use `-p -` to supply UTF-8 on stdin.

~~~powershell
$env:ZARYA_URL = 'http://127.0.0.1:18089/v1'
out/native/zarya.exe --read-only -p 'Find the project entry point and explain how it handles input.'
out/native/zarya.exe --json --read-only -p 'Inspect the build instructions.'
out/native/zarya.exe -p 'Create an example under examples and read it back.'
out/native/zarya.exe --private
~~~

The default model is muse-sm86 at xhigh effort. Paths must be relative to the working directory on a supported local drive. The client rejects broad system, profile and state roots. No guide, startup script or plug-in is read automatically. By default only the final answer goes to stdout. The client keeps its history in memory. The server receives the prompt, selected file contents, tool outputs and prior assistant turns, and can retain them. Use only a trusted loopback server.

## Project events

With `--json`, each stdout line contains one UTF-8 JSON object. A turn emits `inference` followed by `answer` and any `call` and `result` pairs in order. The last `end` has a null `trouble` on success. Errors during a task also end the stream with a diagnostic and a nonzero exit code. Startup failures can produce only stderr. Treat a missing end or failed exit as an incomplete task. A failed tool can be retried in a later turn. Invalid JSON arguments are represented by null.

**Tool arguments and results can contain project data.** Only send stdout to a trusted reader. The client omits private reasoning and raw stream fragments. Timing fields accept numbers, booleans and the mode string, with at most 128 names of up to 128 bytes and values up to 256 bytes. Unknown usage counts are null. The private chat modes reject `--json` in this build.

## Project tools

| Tool | Supported behavior |
| --- | --- |
| read | UTF-8 text, one-based offset and line limit, files up to 8 MiB |
| ls | Sorted immediate entries with a trailing slash on directories |
| find | Simple globs such as `*.lua` and `src/**/*.c` |
| grep | Case-sensitive literal search with line numbers and an optional simple glob |
| edit | Up to 128 unique disjoint changes to a UTF-8 file, preserving the BOM and local line endings |
| write | Create a UTF-8 file with parents or replace an unchanged, fully observed file |

Tool output is limited to 50 KiB plus diagnostics. Search visits up to 4,096 entries and scans up to 64 MiB of file contents. The traversal skips hidden entries, dot names, protected credential paths, reparse points and multiply linked files. It uses built-in exclusions and **does not interpret .gitignore**. Treat ordinary project files as readable, including ignored files. Keep sensitive content outside the project.

Before opening a project file the client requires a complete HTTP response and a terminated tool stream. It checks the batch, validates arguments, then opens files for reading through the handle checks in [files.blood](files.blood). A single malformed argument can be returned to the model for correction. A malformed multi-call request is rejected as a unit. The client bounds each event to 256 KiB, each response to 16 MiB, each batch to 32 calls, and each task to 128 calls. Repeated inspections with identical results stop early. There is no automatic context folding.

## Editing and limits

Only the last two tools modify files. The `--read-only` option omits both tools and rejects calls even if the model invents them. Both `--private` and `--chat` select the tool-free conversation path. A writable task with `ZARYA_PROTECT=1` fails before contacting the model. Use the [full agent](../blood/README.md) for recovery, protected commands, network requests, permissions, persistent sessions, managed startup, the reader and the terminal UI. Those features still use the Rust session host.

An existing file needs a complete read in an earlier response before `write`, or a previous successful write in the same task. A partial or clipped result grants no permission to overwrite the entire file. A targeted `edit` can select a unique block directly. After an observation, both tools check the SHA-256 digest of the original bytes. Write refuses to empty a populated file. Each change is limited to 1 MiB of accumulated JSON arguments and 8 MiB of resulting text. Large calls must arrive in fragments within the event limit. Schema errors reject a multi-call response before any writes. File operations then commit individually, so a later filesystem error does not undo an earlier success.

[Publication](publish.blood) stages a sibling file, flushes it, checks its identity and bytes and compares the original again. A new name is installed without overwrite. Replacements use Windows ReplaceFileW with a temporary backup. Paths containing a junction, a multiply linked target, or a destination with incompatible sharing are refused. Do not use a directory shared with an untrusted process of equal privilege. Windows requires releasing the read handle on the replacement immediately before the name-based operation, which leaves a short race. An interruption can leave newly created directories or a `.zarya-*.tmp` sibling. Check for a recoverable original before cleaning up.
