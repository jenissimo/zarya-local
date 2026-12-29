# Zarya

[Working with short contexts, project trust and test results](docs/HARNESS.md)

Zarya is a terminal coding agent for a local model. It reads a project, edits files, runs commands, and checks its work. The Rust client owns file access, process tracking and recovery. LuaJIT extensions control the tools, prompts and reminders.

**Source preview.** One checkout contains the Rust and LuaJIT client, the document reader and [Zarya Engine](engine/README.md). The 16 GiB NVIDIA and Apple Silicon profiles are experimental. The first exercise runs without weights or credentials.

Start with `python zarya.py setup` to test the client without a GPU. On macOS use `python3` and install the Xcode Command Line Tools for the client. On Apple Silicon try `python3 zarya.py app --check` for an offline inventory before setup. Read the [unified setup guide](docs/UNIFIED.md) before downloading models or starting an agent in a trusted project.

On Windows x64 with NVIDIA, try `python zarya.py app` after setup. The [first-run wizard](docs/WINDOWS.md) shows the proposed profile, asks where to work and requests permission to download missing files. The repository includes the source for a Rust launcher and a portable build with an embedded Python runtime. No prebuilt app is published yet.

[Русская инструкция](README.ru.md) · [Security boundaries](SECURITY.md) · [Recovery](docs/RECOVERY.md) · [Model setup](docs/MODELS.md) · [Hardware](docs/HARDWARE.md) · [Evaluation](docs/EVALUATION.md)

## Try the client in a temporary project

Install Python 3.11 or newer, Rust 1.88 or newer with Cargo, Git and Bash. For Windows use the MSVC Rust toolchain and Visual Studio C++ build tools with the Windows SDK. On Linux install a C compiler and Make. LuaJIT builds with the Rust dependencies. The first build needs the crates in `core/Cargo.lock`, either in the Cargo cache or available for download.

Run from the top of this checkout.

~~~sh
python zarya.py setup
~~~

Setup builds a **new** directory at `out/zarya`, reports hardware resources and runs a scripted demo. Repeating setup on this installation runs the checks again. Use `--prefix PATH` to choose another location. You can move that directory as a unit. Use `setup --offline` if the dependencies are cached. On systems with only `python3` use that executable throughout.

For a hardware report without compilation, run `python tools/hardware.py`. The [16 GiB profiles](docs/HARDWARE.md) are experimental. No model is downloaded by default. The [optional model cache](docs/CACHE.md) can check existing files or fetch missing files where available. The native engine requires a local build.

The demo runs the installed client against a scripted loopback server. It writes and reads a greeting, then extracts a saved version to another folder and compares the bytes. It reports whether Windows process isolation is active and removes the disposable workspace on exit. The demo does not measure a model's ability to solve tasks.

## Run Glimmer locally

On Windows x64 with NVIDIA or on Apple Silicon, run `python zarya.py plan` from this checkout to inspect the selected model and available memory without loading weights. The 16 GiB profiles need about 13.35 GiB of downloads on Windows or 10.23 GiB on Mac. Review [model sources and requirements](engine/THIRD_PARTY.md) first. Linux users can connect to an existing local server below.

**Apple Silicon.** Local inference requires macOS 26.2+ and native arm64 Python 3.11.1+. Choose either the default CPU profile below or [experimental TCQ2 with DFlash2 on Metal](docs/UNIFIED.md#tcq2-и-dflash2-на-metal). Each uses separate weights. The CPU profile uses MLX, mlx-kquant's ARM NEON kernels and Accelerate. It memory-maps IQ2_XS, uses a 4096-token window and runs without a draft model. Generation can be very slow if macOS has to keep reading evicted pages from disk.

From the repository root, use the [local Python environment](docs/UNIFIED.md) to check the CPU profile and ask one question. The `ask` command works without building the Rust client. If weights are missing, add `--download` to `prepare` to fetch them at up to 8,000,000 bytes/s.

~~~sh
.venv/bin/python zarya.py app --check
.venv/bin/python zarya.py prepare --backend cpu
.venv/bin/python zarya.py ask "What is 2 + 3?"
~~~

For several requests, start a server with `.venv/bin/python zarya.py serve --direct-answer`. The flag prefills the `to=user` header for requests without tools. Requests with tools ignore it. For images, add `--vision` to `plan`, `prepare` and `serve` and use `ask "What is this?" --image photo.png` for a single question. This requires a separate Q8_0 projector (2,055,298,080 bytes).

To try [hybrid inference](engine/docs/METAL.md), add `--gpu-layers N` to `plan`, `prepare` and `serve`. Choose 1 to 20 layers with IQ2_XS and a 4096-token window. Metal runs the first N of 52 decoder layers. The CPU handles the rest, including embeddings, output and image encoding. With weights ready, try a single question without a server using `.venv/bin/python zarya.py ask "What is 2 + 3?" --gpu-layers 4`.

[LayerFit TCQ2](engine/docs/METAL.md) streams packed weights to Metal one layer at a time. The weights and tokenizer require a separate 7.53 GB download. Select `--backend tcq` for `plan`, `prepare`, `ask`, `serve` and `run`. Images use the same Q8_0 projector on the CPU. For text, `--backend tcq --tcq-mapped` gives Metal direct read-only access to all 52 layers. The aligned cache needs an additional 6.29 GB of disk space. Under tighter memory limits, try `--tcq-cache-layers 20` without `--tcq-mapped`.

On macOS the Rust client needs a task after the separator. From a trusted project after setup, replace the checkout path and run

~~~sh
ROOT=/path/to/zarya-local
"$ROOT/.venv/bin/python" "$ROOT/zarya.py" run --backend cpu -- --protect -p "List the test commands for this project."
~~~

All GPU modes on Mac are experimental, including full `--backend metal`. Short hybrid tests with 4, 12 and 20 GPU layers completed on an M1 Pro. An earlier GPU test with a draft model coincided with a kernel panic. Save your work before testing.

**Windows with NVIDIA.** If the plan fits, run `python zarya.py prepare --download` after setup. To build and provision in one step, use `python zarya.py setup --download`. From a trusted, disposable project, substitute the absolute path to your checkout and run

~~~sh
python /path/to/zarya-local/zarya.py run -- --protect -p "List the test commands for this project."
~~~

This launches the engine on loopback and stops it when the client exits. The agent can run commands with your permissions. [Recovery](docs/RECOVERY.md) provides limited undo and does not isolate processes.

## Thoughts and effects

While the model thinks, the conversation shows the last lines of its reasoning. When it moves on, the block folds into one row with the time and token count. `Ctrl+T` opens and closes the last thoughts, `Ctrl+O` does it for all cards and thoughts, and a click anywhere on a block of thoughts opens or folds it. A long open block also ends with a `▴ fold` row. `/thoughts open` keeps them unfolded.

New letters arrive at a steady pace with an effect of your choice, see `/fx text`. The line above the input field moves differently for each state, such as reading, thinking, answering, writing, running a tool or waiting for you, and speeds up with TPS. `/fx calm` turns all motion off.

Open `/theme` to preview 17 palettes. Use the arrow keys to browse, Enter to save and Esc to restore your previous colors. Try `/theme arcade` for neon or `/theme folio` for a warm paper background. Colors cascade across the screen unless you switch to `/fx calm`, which applies them instantly.

The rest of the screen answers too. Typed letters glow and get hotter with speed, a sent message flies off, a bar of light follows the choice in menus, errors shake their card, `/new` melts the old conversation, and a long task ends with fireworks. Effects never cover text, and the input field and questions never move. `/fx juice soft` keeps only the light, `/fx juice off` turns this part off.

### Scenes on Windows

**F8** opens the last scene or returns to your draft. **Tab** and **Shift+Tab** cycle through Orbit, Highway, Train, City, Abyss, Demo and Camp. **Space** hides or restores the instruments. Type a letter to resume editing.

Press **Enter** for the gallery. Browse live previews with the arrow keys, press **Enter** to keep one or **Esc** to cancel. Choose **Auto** to follow the radio style. Auto shows Orbit when the radio is off. The existing `/orbit` shortcut always opens the globe.

A question, permission request or spec review pauses the view and takes keyboard focus. For a question, use the arrow keys to select an option and Enter to confirm. The same view resumes after an answer or spec approval. Esc cancels a question and returns to the conversation.

Watch Highway while the agent writes a file. Traffic speeds up as tokens arrive, coasts during reasoning and slows down for a command. All seven scenes and the optional radio follow changes in the live token counter. If the server has no counter, the client follows streamed text fragments. A stalled stream settles even when the last reported TPS stays high.

City uses file activity from the read, edit, write and fetch tools. Directories group buildings, reads light windows and writes add floors. Opening City in a project enables a local cache of numerical file and directory identifiers and counters in `settings.json` for up to 64 files per project and four projects. City does not scan the disk. Private chats skip this cache and do not save the scene selection.

If the globe looks tall, press **→** in Orbit to widen it. **←** narrows it. The setting persists. You can also specify a terminal cell's pixel dimensions with `/orbit 10x23` or its height divided by its width with `/orbit 2.3`. Use `/orbit auto` to return to the console's reported proportions. When the terminal hides its font metrics, Orbit assumes a cell twice as tall as it is wide.

The optional Windows [radio](plugins/radio/README.md) composes music in 16 live styles. With `/radio` on, the instruments display eight frequency bands from the audio stream. In `/fx full` each scene also reacts to the music. Build and install the radio plugin separately.

### Charts

The agent can draw a chart of data it already has, such as the output of the last command. There are lines, columns, bars, sparklines and shares of a whole. Ask for one in your own words. You see the picture, the model gets a short text about it, and `Ctrl+O` or a click on the card shows that text to you too.

Charts are drawn again when the window changes. Every line has a sign of its own, so they work without color as well, see `NO_COLOR`. With a context of 8192 tokens or less the tool is off to save room. All of it is one Lua file, [chart.lua](core/lua/chart.lua). Tools of your own can draw into their cards the same way with `paint`, see [tools.lua](core/lua/tools.lua).

## Tool activity

The Windows status line distinguishes tool preparation from execution. When available it shows tool argument tokens, serialized argument bytes, elapsed time and a rate. During execution the timer stays beside the tool name even before the first output and in narrow windows. In `/fx full` a spinner runs alongside it. The preview size appears when there is room. After three seconds without an update the rate gives way to the time since the last data. Counts are independent of the final file size. External servers that buffer an entire call may only reveal the tool name at the end.

The native backend supports the optional `X-Zarya-Progress: 1` header on streaming chat requests. With it, `delta.zarya_tokens` reports the cumulative count of generated token IDs for the current reply during reasoning and text generation. Its `delta.tool_progress` objects contain the tool name, call index, total generated tokens for this reply and argument tokens for this call. They carry no argument text and cannot trigger a tool. The regular validated call still controls execution.

The terminal shows live **TPS** from generated token counts over a rolling two-second window. The final rate uses server decode timings and excludes prompt processing and tool waits. Streaming chunks can each contain multiple tokens. When counts are unavailable, the display labels chunks separately.

During `fetch`, the status line shows received bytes, transfer speed and elapsed time. When the server and system curl provide a reliable length, the line adds a progress bar, percentage and total. Wider windows also show an estimated time remaining. When data stops arriving, a wait timer replaces the speed. A failed or cancelled transfer never shows 100%. File downloads start with a 15-minute budget per transfer. Each 96 KiB received adds one second, up to one hour in total. The connection and low-speed limits still apply.

### Running programs with literal arguments

The agent's `bash` tool accepts either a `command` string for Bash syntax or an `argv` array for a single executable. Each entry is a separate argument. Pass paths with spaces as plain strings. Shell operators, variables and wildcards are passed to the program literally. The same sandbox policy, recovery checks, timeouts and job controls apply to both forms.

~~~json
{"argv":["cl.exe","/nologo","hello world.c","/Fe:hello world.exe"]}
~~~

On Windows x64, Zarya looks for the installed Visual Studio C++ tools and Windows SDK when running `cl.exe`. It sets the compiler environment for that process only. Use `./hello world.exe` to run a project executable, or give its full path. Use `command` for pipes, redirection and shell scripts.

With the Windows PSEC sandbox active, a failed command can display a separate access or network hint. Zarya keeps the original output and exit status. A permission error may come from policy, file permissions or a lock. The agent is asked to check partial results and test the failing step independently before attributing a bug. These hints never grant additional access.

## Download permissions

In the Windows terminal, ask Zarya to read a public HTTPS page or download a file. The main agent uses `fetch`. Review the exact hostname, URL, reason and optional new filename. Choose **Deny**, **Allow once**, **Allow for this session**, **Always allow for this project** or **Allow this host for this task**. No option is selected initially. For a multi-host download the agent can suggest up to four additional names in `related_hosts`. A separate sixth option lists every host and grants access to that set only for this task. A denial stands for the rest of the task. Each redirect needs permission for its exact hostname. A single download can follow up to five redirects.

Use `/network` to list grants. `/network session docs.example.org cdn.example.org` allows two exact hosts in this conversation. `/network revoke cdn.example.org` removes that host from both session and project grants. `/network clear` removes all grants for this session and project. Task grants expire when the agent finishes or stops. Starting or resuming another conversation clears session grants. Permanent grants are stored outside the checkout. The downloader is unavailable in private chats, headless runs, draft mode and subagents.

Only anonymous GET requests are supported. Keep secrets out of URLs. With no path the tool previews up to 50 KiB of text from a response up to 4 MiB. Files up to 256 MiB can be saved under new names in existing project directories. Verify downloaded code before running it. Files over 8 MiB exceed the recovery journal's per-file limit. See [network boundaries](SECURITY.md#network-access).

## Starting a project in the Windows terminal

Type a task in a project to start with **Intent**. The agent can inspect files and answer questions directly. Before it edits files, saves downloads, runs a command or delegates work, you review a short proposal. Even a command that only runs tests needs approval because a shell command can change files.

Use a shortcut for one task or `/start <task>` to open the full menu before the first model request. Number keys select a mode. Opening the menu leaves all four options unselected.

| Choice | What happens |
| --- | --- |
| Build now | Go straight to implementation and verification. Shortcut `/build <task>`. |
| Write a spec | The agent resolves open questions and drafts `SPEC.md`. Shortcut `/spec <task>`. |
| Interview, then write a spec | The agent inspects the project and asks one to four questions before drafting. Pick an option or type your own answer. Shortcut `/interview <task>`. |
| Intent | Review a short proposal, key choices and an example in chat. Shortcut `/intent <task>`. |

In Intent, the agent can only list, find, search and read files. Press **1** to approve and build, **2** to give feedback and review the revised proposal, or **Esc** to stop. Each revision needs a new decision. No separate document is created. Normal conversation history still applies. Headless `-p` rejects `/intent` because approval requires a person at the terminal.

For small changes, both draft modes aim for about one screen. This is a guideline. Explicit requirements, risks and interactions between features take priority. Ask for a detailed spec when you need one.

The agent can inspect files and change only the project's `SPEC.md`. Shell commands and delegation stay blocked. The agent reads back the draft and checks the requirements, examples and verification plan together. Every correction requires a fresh read of the complete file before you can approve it. The agent uses the margins only for unresolved questions in your language.

The [test strategy](docs/HARNESS.md#fast-test-feedback) groups logic cases in one process when safe and keeps real end-to-end tests for public interfaces. During repairs, the agent can focus on a failing case and then rerun the original suite on the final revision. For changes to stored data, the agent is asked to [test what survives a failure](docs/HARNESS.md#data-preservation) on disposable inputs.

Press **D** to request changes to the whole document. Type your feedback and press **Enter** to return to chat and follow the revision. The updated spec opens again after review. **Esc** in this field discards the unsent request. Press **A** to approve that version and start implementation with your notes. A changed file needs a new review.

**Esc** closes the reader without approval. Open it again with `/gloss SPEC.md`, request revisions in chat, or use `/cancel-spec` to leave draft mode and keep the file. Draft mode belongs to this conversation in the running app. Starting a new chat or restoring a conversation resets it. Headless runs skip the interactive workflow.

**Esc** cancels a question and stops the current turn without picking an answer. Drag to select text in the chat or reader. Copy the selection with **Ctrl+Shift+C**, **Ctrl+Insert** or **Ctrl+C**. Without a selection, **Ctrl+C** exits Zarya even during a question or a response.

**Ctrl+PgUp** and **Ctrl+PgDn** jump between user requests in chat. **PgUp** and **PgDn** scroll by half a screen. The viewport stays put while new output arrives. Go back to the bottom to follow the response.

## Private chat

In the Windows terminal, send `/private` or `/incognito` on its own after a response. A fresh chat opens without the previous project or its conversation. Existing history is preserved. The new conversation stays in memory until you leave with `/exit` or clear it with `/new`. Repeating the command keeps privacy on. To start in this mode, use `zarya --chat --private`. See [privacy limits](SECURITY.md) for files, external model servers and other programs.

Private chats start in the blue and teal `polar` theme. A **PRIVATE** badge stays in the footer even if you use `/theme` to change the colors. These changes leave the regular theme untouched.

## Connect to an existing server

Start a trusted local server that supports the [streaming tool protocol](docs/MODELS.md). Set its address and model ID explicitly. Use a throwaway project first. The examples below assume a running server at `127.0.0.1:18089`. Substitute your settings.

For a loopback server with `/v1/models` use `python tools/project.py setup --connect 18089`. From a disposable project run the installed `start.py` with Python and your task. The script rechecks the server and applies the saved model ID and context cap to the client process. The following manual examples also work without a saved profile.

**PowerShell**

~~~powershell
$client = (Resolve-Path .\out\zarya\zarya.exe).Path
$env:ZARYA_URL = 'http://127.0.0.1:18089/v1'
$env:ZARYA_MODEL = 'muse-sm86'
Set-Location C:\path\to\disposable-project
& $client --protect --effort xhigh -p 'Find a boundary case, add a regression test, fix the bug and run the tests.'
~~~

**Linux inside an isolated workspace**

~~~sh
client="$(pwd)/out/zarya/zarya"
export ZARYA_URL=http://127.0.0.1:18089/v1
export ZARYA_MODEL=muse-sm86
cd /path/to/disposable-project
"$client" --protect --effort xhigh -p 'Find a boundary case, add a regression test, fix the bug and run the tests.'
~~~

On Windows, omit `-p` for interactive mode. Use `--help` to list options. Headless mode takes a single task and supports `--json` for event output. Review the actual diff and test evidence before accepting a change. Use `--iterations` in the same directory to list recovery points.

If the demo reports missing Windows process isolation, see [Security](SECURITY.md). A separate optional `core/get-git.ps1` downloads a pinned PortableGit release, checks its SHA-256 and extracts it under the user's home. Set `$env:ZARYA_BASH = Join-Path $HOME '.zarya\git\bin\bash.exe'` in that shell and repeat the demo. Check the reported isolation status before running commands.

## Where the boundaries are

* A model can execute shell commands. Use trusted tools and an isolated account or container for unfamiliar code. On Windows a compatible Git Bash and OS are required for process isolation. If unavailable, commands may still run. Linux relies on the surrounding environment.
* The client uses plaintext HTTP. The endpoint receives the conversation and tool content. Keep it local and see [security guidance](SECURITY.md) before working with sensitive files.
* `--protect` is opt-in and stores copies of eligible project files outside the project. A check is tied to a particular version. An unrecognized test report may require manual review. Keep an independent backup.

## Develop

Run `python tools/project.py check` after building. Use `--lua lua` to include the standalone Lua rule tests. On a Windows machine with compatible Git Bash, add `--wall` to require the native isolation test. See [Contributing](CONTRIBUTING.md) for the release checklist.

Original Zarya code is licensed under [Apache-2.0](LICENSE). The [third-party inventory](THIRD_PARTY.md) describes included components and their separate terms.
