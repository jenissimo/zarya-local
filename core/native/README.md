# Native project inspection on Windows x64

This development build runs a single project task using Blood and static LuaJIT. It needs a running local model server. The [private chat build](../standalone/README.md) excludes the project modules entirely. Both share their argument parser, prompt loader, console, loopback HTTP client and model protocol with this build.

## Build and verify

Use the [same compiler and static LuaJIT library](../standalone/README.md#build-and-verify) as for chat. Choose an unused output directory. There is no Cargo or Rust library in this build. Python prepares the source tree, embeds the version from Cargo.toml and the trusted prompt and tool descriptions, and invokes the Blood compiler offline. The build removes the shared modules' C export annotations in the staging directory so their functions can be called directly with Blood services.

~~~powershell
python -B tools/blood_chat.py --agent --compiler "$compiler" --luajit C:\path\to\static\lua51.lib --prefix out/native --test
python -B core/test/native_agent.py out/native/zarya.exe
~~~

The integration tests use a temporary Windows project, real junctions and hard links, and a scripted local model. They exercise fragmented SSE, multiple calls, history, output, loop detection, path restrictions and private chat without loading weights.

## Use

Run in the project directory. Set ZARYA_CONTEXT to the context size of your server. A literal task can appear in process listings or shell history. Use `-p -` to supply UTF-8 on stdin.

~~~powershell
$env:ZARYA_URL = 'http://127.0.0.1:18089/v1'
out/native/zarya.exe -p 'Find the project entry point and explain how it handles input.'
out/native/zarya.exe --private
~~~

The default model is muse-sm86 at xhigh effort. The assistant can call four tools in project mode. Paths must be relative to the working directory on a supported local drive. No guide, startup script or plug-in is read automatically. Only the final answer goes to stdout. The client keeps its history in memory. The server receives the prompt, selected file contents, tool outputs and prior assistant turns, and can retain them. Use only a trusted loopback server.

| Tool | Supported behavior |
| --- | --- |
| read | UTF-8 text, one-based offset and line limit, files up to 8 MiB |
| ls | Sorted immediate entries with a trailing slash on directories |
| find | Simple globs such as `*.lua` and `src/**/*.c` |
| grep | Case-sensitive literal search with line numbers and an optional simple glob |

Tool output is limited to 50 KiB plus diagnostics. Search visits up to 4,096 entries and scans up to 64 MiB of file contents. The traversal skips hidden entries, dot names, protected credential paths, reparse points and multiply linked files. It uses built-in exclusions and **does not interpret .gitignore**. Treat ordinary project files as readable, including ignored files. Keep sensitive content outside the project.

Before opening a project file the client requires a complete HTTP response and a terminated tool stream. It checks the batch, validates arguments, then opens files for reading through the handle checks in [files.blood](files.blood). A single malformed argument can be returned to the model for correction. A malformed multi-call request is rejected as a unit. The client bounds each event to 256 KiB, each response to 16 MiB, each batch to 32 calls, and each task to 128 calls. Repeated inspections with identical results stop early. There is no automatic context folding.

Both `--private` and `--chat` select the tool-free conversation path in this executable. It rejects streamed calls and provides no project tools. Use the [full agent](../blood/README.md) for edits, protected commands, network requests, permissions, persistent sessions, managed startup, the reader and the terminal UI. Those features still use the Rust session host.
