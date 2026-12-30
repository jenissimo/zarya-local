# Standalone private chat on Windows x64

This is a separately named build of the conversation path. Blood owns argument parsing, the conversation in memory, the TCP connection, HTTP framing, SSE parsing and the console. It runs the embedded [prompt.lua](../lua/prompt.lua) in a short-lived LuaJIT state and uses the general rules and model identity. The restricted prompt describes a chat with no project access. The client cannot execute model tool calls, read project guides, run commands or grant permissions.

The [project client](../native/README.md) can manage a trusted QEngine installation, inspect and edit project files, resume sessions and run sandbox checks in a separate build. For builds choose an [output directory](../native/README.md#output-directories) or approve one command in the terminal. Pass `--read-only` to limit it to inspection and `--no-session` to avoid saving a project conversation. The [full agent](../blood/README.md) still provides broader permissions, source-writing commands, the reader and terminal UI.

## Build and verify

Use Python 3.11 or newer, the [Windows x64 Blood toolchain](../blood/README.md#link-blood-into-the-executable) and LLVM including `llvm-readobj` on PATH. Supply a trusted x64 static LuaJIT archive. The reference build uses the LuaJIT sources at a4f56a4 from luajit-src 210.5.12. A static build with the MSVC x64 toolchain produces lua51.lib. The build reads the version from Cargo.toml and never invokes Cargo or rustc. It needs neither a prebuilt Zarya executable nor a Rust library.

For a fresh LuaJIT build, save the [luajit-src 210.5.12+a4f56a4 source archive](https://static.crates.io/crates/luajit-src/luajit-src-210.5.12%2Ba4f56a4.crate) as luajit-src.crate. Run the following commands from the repository root in an x64 Native Tools environment with the Windows SDK. The offline builder checks the pinned SHA-256 before extraction, runs the upstream static build, checks x64 machine records and Lua API symbols, and refuses to replace an existing output. Both clients can share this library. A prebuilt Blood compiler with its matching standard library is still required.

~~~powershell
python -B tools/build_luajit.py --source luajit-src.crate --output out/lua/lua51.lib
python -B tools/blood_chat.py --compiler "$compiler" --luajit out/lua/lua51.lib --prefix out/chat --test
python -B core/test/blood_chat.py out/chat/zarya-chat.exe
~~~

The last command uses a disposable loopback server. It exercises real sockets, broken responses, stdin, UTF-8, Lua startup, privacy, unsupported actions and multiple turns. The builder rejects a DLL dependency on LuaJIT or the session host. Windows runtime libraries including VCRUNTIME140 must be installed.

## Run

Point the client at an already running Glimmer server. No service is started or stopped. Only literal loopback sockets are accepted. The default model ID is `muse-sm86`, the effort is `xhigh` and the context limit defaults to 262144. Set `ZARYA_CONTEXT` to match the server.

~~~powershell
$env:ZARYA_URL = 'http://127.0.0.1:18089/v1'
out/chat/zarya-chat.exe
~~~

Enter one message per line. Use `/clear` to drop the conversation and `/exit` to quit. For a single prompt use `-p -` to read UTF-8 from stdin. A literal prompt on the command line may appear in shell history and process listings. The program writes no session journal. The terminal can retain scrollback, and the external server controls its own cache and logs. Clearing the conversation does not guarantee memory erasure.

The current protocol requires HTTP and streaming Chat Completions. Input and HTTP bodies are each bounded at 16 MiB. The connection timeout is three seconds and the request deadline is ten minutes. After the SSE end marker the server has up to three seconds to finish HTTP framing. Incoming events are parsed incrementally. Only a complete response is printed and added to memory. Missing output, a tool call, invalid encoding, a cut-off reply or an incomplete HTTP response fails the request. Prompt cost is estimated from message sizes. This profile has no automatic history compression. Use `/clear` if a conversation fills the context.
