# Project client for Linux and Apple Silicon

The project build adds read, ls, find and grep to the [standalone client](../standalone/README.md). The Blood code for interpreting requests, reading pages, matching globs, filtering results and shortening large tool messages is shared with Windows. LuaJIT provides the embedded prompt. A small C adapter opens files relative to the project directory. There is no Rust runtime or launcher.

## Build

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

On Apple Silicon use macOS 15 or newer with Xcode Command Line Tools and Python 3.11 or newer. This path has object generation and host-independent tests. Linking and execution still need verification on macOS.

~~~sh
python3 -B tools/macos_chat.py --project --source luajit-src.crate --objects out/inspect/macos-arm64 --output out/inspect/zarya-posix
~~~

## Verify and run

From the repository root, run the local tests. The second suite starts a temporary loopback server.

~~~sh
python3 -B core/test/posix_files.py
python3 -B core/test/posix_project.py "$PWD/out/inspect/zarya-posix"
python3 -B core/test/posix_sessions.py "$PWD/out/inspect/zarya-posix"
python3 -B core/test/posix_create.py "$PWD/out/inspect/zarya-posix"
~~~

Launch from a project you want the local model to inspect. Use a trusted external server bound to loopback. The server can retain prompts, tool results and cache entries. By default the client keeps history in memory. A literal prompt can remain in shell history. Use -p - to read it from standard input.

~~~sh
export ZARYA_URL=http://127.0.0.1:18089/v1
out/inspect/zarya-posix --read-only -p 'Where are command line options parsed?'
out/inspect/zarya-posix --read-only --interactive
out/inspect/zarya-posix --allow-write notes.md -p 'Read the project and create notes.md with build instructions.'
out/inspect/zarya-posix --private
~~~

Use `-p` for one task. For an ongoing read-only conversation, start at a terminal without `-p` or pass `--interactive` for line-based input. Each line starts a task. The project history includes past answers and tool results. It lasts until `/new`, `/clear` or exit. Use `/effort low`, `medium`, `high` or `xhigh` to adjust reasoning effort.

Use `/private` or `/incognito` for a separate conversation without tools or project messages. Inside it, `/new` and `/clear` clear only private history. Use `/back` to discard that conversation and return to the previous project and effort setting. Use `/exit` to leave the client. Lines starting with a slash are treated as local commands in both parts of this interactive project session.

The model can request multiple batches per task, up to 128 calls. Repeated identical inspections stop the task. Large tool messages can be shortened in the model context. An invalid or interrupted model response ends the session. The client has no shell, downloads, managed inference or project plug-ins.

## Creating assigned files

Give one --allow-write option per new project-relative filename, up to 128. This mode keeps the conversation in memory and adds write to the inspection tools. It cannot resume an existing session. The parent directory must exist. The model may create an assigned UTF-8 file with mode 0600. It cannot overwrite that file or edit existing files. Tool arguments for one write are limited to 1 MiB of JSON. The read-only profile still rejects all writes.

The host validates the entire batch of tool arguments and assignments before acting. A filesystem error can occur after an earlier valid file was created. An occupied name always wins. If the final publication or durability check is inconclusive, the client stops the task. Inspect the destination before retrying.

## Saving project conversations

Choose an explicit name to record a new conversation or resume an existing one in the same project. Use 1 to 64 ASCII letters, digits, underscores or hyphens, without a leading hyphen or extension.

~~~sh
out/inspect/zarya-posix --read-only --save-session parser -p 'Find the parser tests.'
out/inspect/zarya-posix --read-only --resume parser --interactive
~~~

`/resume NAME` switches to a validated project session. A failed switch keeps the current conversation. `/new` and `/clear` close the project journal and start an in-memory conversation. Inside `/private` these commands affect only private memory. The client never records private messages. `--no-session` or `ZARYA_NO_SESSION=1` disables all project history on disk, including resume.

Sessions are plaintext under `$ZARYA_HOME/sessions` or `$HOME/.zarya/sessions`, grouped by project device and inode. The recorded project path must still match. Use a private local directory outside the project with an absolute path and no symlinks. Directories use 0700 and files use 0600. Tool inputs and results can contain sensitive material. The host locks each journal for one writer and appends a turn after the model completes it. A failed first turn can leave a header with the project path. No historical tool calls execute during replay.

File locks are advisory. Keep the state directory away from other writers. An interrupted filesystem write can leave an incomplete journal. The client refuses to resume damaged or incomplete turns and leaves the file available for inspection.

## File access

* Start in an ordinary, visible project directory. The filesystem root, home directories and their parents, hidden directories and configured credential locations are unsuitable. Relative or unresolvable credential overrides can deny access.
* Use portable relative paths. Both platforms share conservative Windows filename restrictions, including reserved device names and backslash separators. Symbolic links, multiply linked files, special files and mount crossings are refused. File size is limited to 8 MiB.
* Find and grep use case-sensitive ignore rules on these targets. Ignore rules guide discovery. They do not protect a file from an explicit read. Keep secrets outside the project even when ignored.
* Descriptor checks and metadata comparisons can reject concurrent changes. They cannot prevent another local process from rewriting a file. Inspect a stable tree. This preview provides bounded file access only and does not provide a sandbox for running programs.

## Checking file creation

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
