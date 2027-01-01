# Native project tools on Windows x64

This development build runs a project conversation or a single task using Blood and static LuaJIT. It can use an external loopback server or launch a trusted managed QEngine installation. The [private chat build](../standalone/README.md) excludes the project modules entirely. Both share their argument parser, prompt loader, console, loopback HTTP client and model protocol.

**Project mode can now change files.** Start with `--read-only -p` to inspect an unfamiliar project. Use an isolated copy or a version-controlled project for edits. Add `--protect` to save recoverable project snapshots.

## Build and verify

Use the [same compiler and static LuaJIT library](../standalone/README.md#build-and-verify) as for chat. Choose an unused output directory. There is no Cargo or Rust library in this build. Python prepares the source tree, embeds the trusted prompt and tool descriptions, and invokes the Blood compiler offline. The build removes C export annotations from the pure shared modules in the staging directory. Native process and policy code calls Blood helpers directly. The project build checks and stages the vendored [Blood regex package](../../THIRD_PARTY.md) as a local dependency. No package download is needed. Put clang-cl, llvm-lib and llvm-readobj from LLVM on PATH. The first two build the static Windows radio library from the bundled C sources.

~~~powershell
python -B tools/blood_chat.py --agent --compiler "$compiler" --luajit out/lua/lua51.lib --prefix out/native --test
python -B core/test/native_agent.py out/native/zarya.exe
python -B core/test/native_guides.py out/native/zarya.exe
python -B core/test/native_search.py out/native/zarya.exe
python -B core/test/native_fold.py out/native/zarya.exe
python -B core/test/native_compact.py out/native/zarya.exe
python -B core/test/native_gloss.py out/native/zarya.exe
python -B core/test/native_radio.py out/native/zarya.exe
python -B core/test/native_ignore.py out/native/zarya.exe
python -B core/test/native_engine.py out/native/zarya.exe
python -B core/test/native_engine_stop.py out/native/zarya.exe
python -B core/test/native_worker.py out/native/zarya.exe
python -B core/test/native_collect.py out/native/zarya.exe
python -B core/test/native_console.py out/native/zarya.exe
python -B core/test/native_controls.py out/native/zarya.exe
python -B core/test/native_crew.py out/native/zarya.exe
python -B core/test/native_crew_live.py out/native/zarya.exe
python -B core/test/native_crew_engine.py out/native/zarya.exe
python -B core/test/native_stats.py out/native/zarya.exe
python -B core/test/native_templates.py out/native/zarya.exe
python -B core/test/native_rhythm.py out/native/zarya.exe
python -B core/test/native_scenes.py out/native/zarya.exe
python -B core/test/native_language.py out/native/zarya.exe
python -B core/test/native_images.py out/native/zarya.exe
python -B core/test/native_laptop.py out/native/zarya.exe
python -B core/test/native_diff.py out/native/zarya.exe
python -B core/test/native_undo_history.py out/native/zarya.exe
python -B core/test/native_undo_parity.py out/native/zarya.exe
python -B core/test/native_publication.py out/native/zarya.exe
python -B core/test/native_terminal.py out/native/zarya.exe
python -B core/test/native_changes.py out/native/zarya.exe
python -B core/test/native_events.py out/native/zarya.exe
$env:ZARYA_BASH = 'C:\path\to\Git\bin\bash.exe'
python -B core/test/native_sandbox.py out/native/zarya.exe
python -B core/test/native_crew_wall.py out/native/zarya.exe
python -B core/test/native_access.py out/native/zarya.exe
python -B core/test/native_access_parity.py out/native/zarya.exe
python -B core/test/native_child_life.py out/native/zarya.exe
python -B core/test/native_jobs.py out/native/zarya.exe
python -B core/test/native_scene_jobs.py out/native/zarya.exe
python -B core/test/native_job_modes.py out/native/zarya.exe
python -B core/test/native_job_checks.py out/native/zarya.exe
python -B core/test/native_output.py out/native/zarya.exe
python -B core/test/native_approval.py out/native/zarya.exe
python -B core/test/native_input.py out/native/zarya.exe
python -B core/test/native_tui.py out/native/zarya.exe
python -B core/test/native_tui_restore.py out/native/zarya.exe
# Test a disposable build with an in-memory predicate replacing clipboard writes
python -B core/test/native_tui_copy.py --compiler "$compiler" --luajit out/lua/lua51.lib
python -B core/test/native_paste.py --compiler "$compiler" --luajit out/lua/lua51.lib
python -B core/test/native_live.py out/native/zarya.exe
python -B core/test/native_model.py out/native/zarya.exe
python -B core/test/native_steer.py out/native/zarya.exe
python -B core/test/native_private_live.py out/native/zarya.exe
python -B core/test/native_themes.py out/native/zarya.exe
python -B core/test/native_interrupt.py out/native/zarya.exe
python -B core/test/native_intent.py out/native/zarya.exe
python -B core/test/native_spec.py out/native/zarya.exe
python -B core/test/native_workflow.py out/native/zarya.exe
python -B core/test/native_workers.py out/native/zarya.exe
python -B core/test/native_markdown.py out/native/zarya.exe
python -B core/test/native_reader_jump.py out/native/zarya.exe
python -B core/test/native_reader_notes.py out/native/zarya.exe
# Compare 467 saved cases without a second client or compiler.
python -B core/test/native_reader.py out/native/zarya.exe
python -B core/test/native_blocks.py out/native/zarya.exe
python -B core/test/native_safety.py out/native/zarya.exe
python -B core/test/native_judge.py out/native/zarya.exe
python -B core/test/native_network.py out/native/zarya.exe
# Build a separate offline fixture with simulated DNS and transfer processes
python -B core/test/native_fetch_stop.py --compiler "$compiler" --luajit out/lua/lua51.lib
# Inject a failed journal append into a disposable copy and verify recovery
python -B core/test/native_append.py --compiler "$compiler" --luajit out/lua/lua51.lib
python -B core/test/native_publish_race.py --compiler "$compiler" --luajit out/lua/lua51.lib
python -B core/test/native_undo_interrupt.py --compiler "$compiler" --luajit out/lua/lua51.lib --client out/native/zarya.exe
python -B core/test/native_evidence.py out/native/zarya.exe
# Omit the second executable to run only the standalone checks.
python -B core/test/native_recovery.py out/native/zarya.exe out/full/zarya.exe
python -B core/test/native_iterations.py out/native/zarya.exe out/full/zarya.exe
python -B core/test/native_sessions.py out/native/zarya.exe out/full/zarya.exe
~~~

The integration tests use a temporary Windows project, real junctions and hard links, and a scripted local model. They exercise fragmented SSE, multiple calls, history, output, loop detection, path restrictions, competing file changes, alternate streams and private chat without loading weights.

### Verify the build without Rust sources

Run the following from a clean checkout. Use a new destination each time. The first command verifies the complete Git index before exporting the build inputs. The export contains the reviewed standalone client sources and retains third-party notices. The Windows ZIP builder uses the same source inventory.

~~~powershell
python -B tools/check_sources.py --index --export-blood out/blood-src
Set-Location out/blood-src
python -B tools/check_sources.py
python -B zarya.py setup --compiler "$compiler" --luajit-source "$crate" --prefix out/native --test --offline
python -B zarya.py check --prefix out/native --offline --wall
~~~

Use absolute paths for the Blood compiler and the pinned LuaJIT archive. The wall tests require sandbox-compatible Git Bash. Comparisons with the legacy executable remain separate.

## Use

Run in the project directory. Set ZARYA_CONTEXT to the context size of your server. A literal task can appear in process listings or shell history. Use `-p -` to supply UTF-8 on stdin.

~~~powershell
$env:ZARYA_URL = 'http://127.0.0.1:18089/v1'
out/native/zarya.exe --read-only
out/native/zarya.exe --read-only -p 'Find the project entry point and explain how it handles input.'
out/native/zarya.exe --json --read-only -p 'Inspect the build instructions.'
out/native/zarya.exe --sandbox -p 'Check the text fixtures using Git Bash.'
out/native/zarya.exe --sandbox --protect --allow-output build -p 'Build into build and check the result separately.'
out/native/zarya.exe --sandbox --ask-output
out/native/zarya.exe --protect --allow-write src/parser.c --allow-write tests/parser.txt -p 'Fix parsing and add a case.'
out/native/zarya.exe -p 'Create an example under examples and read it back.'
out/native/zarya.exe --private
~~~

The default model is muse-sm86 at xhigh effort. Paths must be relative to the working directory on a supported local drive. The client rejects broad system, profile and state roots. No guide, startup script or plug-in is read automatically. By default only the final answer goes to stdout. The server receives the prompt, selected file contents, tool outputs and prior assistant turns, and can retain them. Use only a trusted loopback server.

## Trusted Lua tool profiles on Windows

Set `ZARYA_LUA` in the launch environment to the absolute path of a trusted local directory. Separate multiple paths with a semicolon. Keep these directories outside the project and the client state directory. Unset the variable to restore the built-in tool set. No project directory is searched. Private and tool-free chats do not load profiles.

For example, save the following as `inspect.lua` in the profile directory.

~~~lua
zarya.rule("Check the ticket before proposing a change.")
zarya.tool {
  name = "inspect_ticket",
  description = "Read a project ticket by relative path",
  args = {{"path", "string", "Project-relative ticket path"}},
  run = function(a)
    return zarya.read {path = a.path}
  end
}
~~~

A project task gets a fresh LuaJIT state. Files load in directory order, then by filename within a directory. A profile replaces the model's project tools. During an interview the host also supplies its own question tool. A `zarya.prompt(function(tools, rules) ... end)` callback can return instructions in place of the default rule list. Tool callbacks return text or a table with `text` and `bad`. They may request `read`, `ls`, `find`, `grep`, `write` or `edit` through `zarya`. Blood checks each operation against the current project, role, review and recovery policies. For a full read to count toward later replacement or spec review, return the original response directly as in the example above. The host checks the content and labels it with the path. A string copy or summary does not grant replacement. While drafting a spec, call one profile tool per turn and return a write or edit directly as the last operation. The host checks the continuation before modifying the draft. Workers do not inherit the lead's profile.

Only use code you trust. These profiles are not a general sandbox for untrusted programs. Their environment excludes FFI, dynamic loading, direct process and filesystem access, and Lua bytecode. Profiles are limited to 32 files (128 KiB each, 512 KiB total), 32 tools, 16 MiB of Lua allocations, 32 project operations per call and 128 per task. The instruction counter checks the time between blocks of Lua instructions. It cannot interrupt a running native library call. Invalid profiles stop the task before its first model request. A runtime failure disables further profile execution in that task. Writes already made remain subject to normal recovery.

Tool profiles can register `zarya.on(event, fn)` during load. Each file has one handler per event. Files run in load order. Handlers run synchronously without project operations and receive independent copies.

* `task` receives the task text before the first model request.
* `call` receives `{name,args}` for an eligible profile tool. Returning text refuses that call.
* `result` receives `{name,args,text,bad,seconds}` including refusals by a handler. Returned text adds a labelled note. It cannot change the status or establish read evidence.
* `finish` receives `{text,finish,running}` after background jobs stop and pending user decisions take priority. Returning text requests another turn, up to three per task. Hooks receive no model reasoning.
* `settled` receives `done`, `cancelled` or `error` after job cleanup if the VM is still usable.

Only these five events are supported. The profile lifetime is one project task. Hook errors stop the task. The offline checks exercise profiles against a scripted loopback server, including the engine's three benchmark fixtures. The supplied token counters and timings are synthetic.

## Managed QEngine on Windows

For a live release check use a dedicated idle installation and a free GPU. Close other clients first and keep them closed for the whole test. The command loads Muse twice, uses a disposable profile and project, and stops the managed server. It checks a random file identifier, session resume, protected writing and readback, private profile isolation and shutdown. The model may answer differently on another run. This optional test is separate from offline CI.

~~~powershell
python -B -X utf8 core/test/native_muse.py out/native/zarya.exe --install C:\path\to\installation --release local --exclusive
~~~

For a side-by-side trial, run the new executable by full path from a separate project and set `ZARYA_HOME` to a fresh directory outside that project in the trial shell. Keep the installed release name in `ZARYA_RELEASE`. Close the trial shell to discard its environment changes. The model installation and server state are still shared. A private request can replace an idle public server.

Use an ordinary project task or `--read-only` to test `/resume`. A restricted `--allow-write` task has no resumable session. With `--protect` its recovery records still exist separately. Run `--check-engine` from the intended project directory to check for an unsafe overlap, inaccessible folders or a missing or disallowed file before loading weights.

Use a separate, operator-controlled installation and a project outside it. The embedded [server profile](../lua/servers.lua) names the venv, engine, model files, vector and sampling settings. No script or release is discovered from the project directory. A source checkout alone does not install the runtime.

~~~powershell
Remove-Item Env:ZARYA_URL -ErrorAction SilentlyContinue
$env:ZARYA_INSTALL = 'C:\path\to\trusted-installation'
$env:ZARYA_RELEASE = 'local'
out/native/zarya.exe --check-engine
out/native/zarya.exe --read-only -p 'Summarize the project.'
out/native/zarya.exe --private
out/native/zarya.exe --stop
~~~

* An explicit `ZARYA_URL` always selects an external server. A malformed address fails. This mode cannot check or stop a managed server. The chat-only build always requires an explicit URL.
* Optional next steps require both `ZARYA_URL` and `ZARYA_QUICK` (a fast model ID on **the same trusted loopback server**). After a project answer the full-screen client can send that model a second copy of the conversation, including tool results, with a 200-token limit and no tools. Managed Glimmer, private chat and scripted input skip this request. Use `/next` to toggle suggestions for this session. Typing cancels them. Alt+1 through Alt+3 sends one visible line as a normal user message. Unchosen suggestions stay out of the journal.
* At the project prompt, `/model` lists the managed profile and opens a menu on a real terminal. With scripted input it prints the selection and consumes no extra line. `/model glimmer`, `/model muse` and `/model muse-sm86` select the single embedded Muse profile. Selection is local to the process and loads no weights. Use `/model off` to free the GPU between tasks. It performs the same ownership and idle checks as `--stop`. The next request can start the engine again. Private chat cannot use this command.
* `--check-engine` checks profile settings and required file paths without opening a socket, starting Python, creating state or loading weights. It cannot verify the driver, model contents or CUDA runtime. The release tag defaults to `local`. The default port is 18089. The test override `ZARYA_ENGINE_PORT` selects a loopback port from 1024 through 65535. Keep the same port for all clients of one installation.
* The first request starts the server if needed. A file named `PAUSE` at the installation root prevents new launches. Public requests share a lease while streaming. The public server stays resident. Use `--stop` or `--unload` to stop an idle server after checking the PID file, launcher path, process relationship, health and socket owner. The context budget also respects the loaded server's reported limit.
* Sending the first private message replaces an idle shared server with a separate Windows job. Other clients cannot join the private conversation. The job closes with the chat, including on `/back` or process termination. An abrupt exit can leave a stale PID file. A PID file alone never authorizes termination.
* During a slow interactive launch the console shows `Loading QEngine`. Esc and Ctrl+C can interrupt a wait for the server lock, startup or a health response. The client releases its own pending job or lease. It leaves an existing shared server running. A synchronous socket connection or process cleanup can delay the return to the prompt. No unanswered startup question is sent on the next request.
* The client checks the established TCP peer before sending a managed request. These checks limit accidental cross-session access. They do not authenticate a malicious local administrator or make untrusted model installations safe.

## Project instructions

Use `--trust-project` only after reviewing the project. At startup and when switching conversations, the unscoped project client checks the root AGENTS.md or, only if that file is absent, CLAUDE.md. Only regular UTF-8 files up to 1 MiB are eligible. The system message includes the first 60,000 bytes of trimmed text at a UTF-8 boundary, with a notice when shortened. There is no automatic search of ancestors, nested directories or user guides. This flag also works for read-only inspection. A private chat or a worker limited to assigned files rejects it.

The automatic instructions go to the local model. The client does not log the system prompt or transfer it into nested private chat. Normal file reads and assistant quotations can still appear in the session journal. Trusting a guide does not grant command, network or write permissions.

## Interactive console

Enter `/help` to see the commands for the current mode. Use /effort to choose a Glimmer setting, or pass one of low, medium, high or xhigh as the argument. The next request uses the selection. Private chat starts with the project setting. Changes made inside private chat end when you return to the project.

In a project terminal, use `/image FILE` to select one project image for the next task. Use `/image` to check the selection or `/image off` to clear it. The client takes a snapshot when selected. PNG, JPEG, GIF, WebP and BMP signatures are recognized up to 8 MiB. The local server must accept vision input. It handles decoding and can reject the request. For Glimmer, the client reserves up to 1,024 image positions plus the start and end markers. The serialized request must also fit the separate HTTP limit.

In a typed project request, attach project images with `@diagram.png` or `@"folder/two words.jpg"`. Up to eight images can accompany a task, including the selection from `/image` and any pasted images. The context reservation applies per image. A rejected mention stops the request. Image input through the read tool is still pending.

At the Windows project prompt, press Alt+V to attach a copied picture or paste a selection of up to eight project files. PNG and bitmap clipboard images stay in memory and are limited to 16,777,216 pixels and 8 MiB encoded. For files, the client snapshots images immediately and inserts other readable files as quoted relative paths in the draft. Those names become part of the question. A failed list leaves the existing draft and attachments unchanged. Use `/image off` to drop attachments. Esc clears both the draft and pending images when no text selection is active. Private prompts ignore Alt+V.

The primary agent and the independent judge for an active `/goal` can see the images during this task. An unconfirmed visual goal ends when the task ends. Attach the images again to start a new attempt. The journal records an omission notice. Typed filenames and descriptions in model replies may remain visible. Starting a new conversation, resuming one or entering private chat clears the selection.

Use `/lang` to choose a language, or enter `/lang ru` or `/lang en`. The choice applies to the interface, including help and live progress. Some diagnostics and specialized controls still use English. The client sends neither the command nor a language instruction to the model.

On startup, an interactive Windows project checks `ZARYA_LANG` first, then `interface.lang` in the user store. When the latter is absent the client can import `lang` from the previous client's `settings.json`. A saved selection goes only to `interface.lang`. The two clients can then use different languages. Private chat and `--no-session` keep changes in memory. Returning from private chat restores the project's choice.

In the full-screen project terminal, `/thoughts open` and `/thoughts fold` show or collapse the lead's reasoning during generation and after completion. A bare `/thoughts` toggles the setting. The display starts folded. Folding only changes the display. Saved project messages can still contain reasoning.

While the lead is answering, the editor previews up to the latest 8 KiB of each visible channel above the input row. Tool arguments stay out of this preview. Returning from F8 shows the latest draft. If the window becomes too small for the current layout, the preview pauses until the layout fits again. The draft stays outside conversation history and is discarded on cancellation or connection failure. Only completed responses enter history. Private chat, line mode and delegated requests keep their existing progress indicators.

Use /goal TEXT with the built-in project tools to start a task with an independent read-only judge. Intent and Spec approvals still apply. The judge sees the operator's goal and the previous finding, and must inspect the project before its report can count. A successful inspection alone cannot establish the quality of its evidence. The judge cannot run commands. Check any requested performance or runtime claims separately.

The built-in Lua keeper limits retries and stops for repeated findings. An unconfirmed goal stays active for the next project task. Use /goal for status or /goal off to clear it. A new or resumed conversation starts without a goal. Private messages never enter the goal service. The project session can contain the original request and tool reports. Reopening a session does not resume unattended work.

Use /access between tasks to list permissions. In an interactive terminal, /access DIR adds an existing local folder for file tools. Use double quotes for spaces. Scripts can pass --allow DIR at startup. The operator may use a relative path such as ../reference. The host gives the lead model the absolute folder path. File tools use absolute paths there and relative paths for the main project.

Grants last until revocation or exit. /access -N revokes the displayed number. Folder numbers start at 101 and are never reused during the process. Sandbox output rights and --ask-output keep their separate small numbers. Existing files stay in place. Reopening a saved conversation does not restore past permissions. Text already read into project history remains visible in that history.

Up to eight distinct folders can be active. Project overlap, protected paths, installed profiles and links are refused. Access is read-only with --read-only or --protect because recovery snapshots cover only the main project. Assigned workers cannot add folders. Grants apply to lead file tools, including those called by a trusted Lua profile. They do not widen sandbox commands, subagents, network access, private chat or the reader.

Use /stats to inspect project tasks, cancellations, tool results, errors and accumulated tool time. Calls include failed attempts. Time measures how long the client waited for each tool, including job waits. A verified task is one that finished with a confirmed --protect snapshot. A completed task can still have failed checks. The Activity row counts observed transitions into thinking, code generation, answering, tool execution and review. The pulse peak is an animation intensity in thousandths. The counters reset on /new and /resume. Private chat cannot use these commands or change the counters.

A project dialog owns one LuaJIT state for trusted UI modules embedded at build time, including rhythm.lua. The client calls rhythm.sample during interactive generation and at tool and review boundaries. Tokens are tracked per reply. Without live token IDs, content-bearing events drive the animation without inventing a token rate. The meter appears at the end of a wide status line. Set ZARYA_MOTION=0 to hide the animation. This meter uses the same Lua rhythm as the original scenes. Neither the private chat nor the job worker can call it. It has no access to prompts or tool arguments through this interface. The adapter is not a sandbox for arbitrary Lua scripts. Only embedded UI modules run in this state.

Press F7 for digital rain or F8 for the scene gallery in the project editor, during a streamed reply, while the local engine starts, or while waiting for Bash, a background job, DNS resolution or an HTTPS download. The /matrix and /orbit commands open the rain and globe directly. In the F8 viewer use Tab and Shift+Tab to cycle through the scenes, Enter to choose from the gallery, Space for the panels and the arrow keys for navigation or aspect ratio. Esc backs out one level at a time. With no scene open, Esc cancels the foreground operation. Ctrl+C cancels directly from a scene. The editor keeps its draft. The overlay releases the terminal before questions, approvals and reviews. Scenes are disabled in private chat, on redirected streams and with ZARYA_MOTION=0.

Scene rendering uses the original embedded Lua modules. Only fixed event names, phase flags, timestamps and numeric counters cross into them. Blood checks each binary cell before emitting terminal output. F8 does not load a plugin from the project directory.

The [radio](../../plugins/radio/README.md) is off by default. In a project console, use /radio to start, /radio list for styles, /radio 12 for volume, and /radio off to stop. The embedded player uses LuaJIT FFI to call its statically linked Windows synthesizer. Orbit shows eight frequency bands during playback. Entering private chat closes the player. The test suite renders short blocks in memory with ZARYA_VIBE_OFFLINE=1. It does not exercise audio hardware.

In a project, /diff lists changes since the latest saved initial checkpoint. Use /diff FILE for a bounded text comparison. The baseline comes from --protect and can predate your last task. Binary and large files show status only. This command uses local files and never asks the model or starts Git.

Use `/diff --task` or `/diff --task FILE` to compare the initial and final snapshots of the latest protected task. Later edits stay out of the comparison. Edits made by another program during the task can appear in it. Use `./--task` to refer to a file named `--task`.

The task view marks a path `[Zarya write]` when the host recorded a continuous series of writes matching both endpoints. Each record includes the relative path, task, action number, Windows file identities, read-only bits and hashes of the old and installed bytes. The host checks these when publishing a file. A broken chain, an external edit to another path or an older journal without records appears as `[unattributed]`. These labels describe saved observations. They do not establish the current file identity or authorize rollback.

The client also checks file identities at the initial and final captures. Replacing a file with an identical copy breaks attribution. If another editor replaces the original during installation, the host checks the actual backup and tries to restore that editor's file. It reports a conflict even if restoration succeeds. If a later edit prevents restoration, inspect the destination and any `.zarya-*.tmp` files in the same directory before retrying.

The command needs a complete pair from a client that recorded both task boundaries. It refuses to substitute an earlier task if the latest one failed, was cancelled, had overlapping actions or an incident, or has incomplete or ambiguous records. Use `--iterations` and `--compare` to inspect two specific snapshots. Comparing snapshots never restores files.

### Undo and redo

Use /undo in the Windows project terminal to review changes from the latest completed protected task. The list shows which files will be deleted, replaced or created. Type 1 and press Enter to advance each page and to approve the last page. Esc cancels. Use /redo to reapply the changes. The current write assignment still applies. Private chat, read-only mode and redirected input cannot approve changes. Review happens locally. The next project turn after an attempted change tells the model to check the files again.

Only direct writes with a continuous record from the initial to the final checkpoint qualify. Files edited by other programs, including shell commands, are skipped. Creation records allow undo to remove a new file. Parent directories remain in place. Redo requires the parent directory to exist. The host checks file identity and bytes again after approval. If the list changes during review, start over.

This version tracks one protected task. A new protected task replaces the previous candidate, even if it made no edits. An unprotected task has no checkpoint of its own. The undo log lives beside the recovery journal and survives restart even with --no-session. Each file has a pending and a completed record. If an operation stops, inspect the files and run the same command again to review any unchanged inputs still pending. A file whose installation could not be verified needs manual inspection. No automatic reversal of an entire batch is attempted. Keep the recovery directory private and trusted.

The Windows client opens a full-screen conversation when input, output and diagnostics are connected to a console. Set `ZARYA_TUI=0` for the line editor, including in private chat. The first screen setup falls back to plain input if the console is too small or cannot enter VT mode. Redirected streams, single tasks and JSON output keep their existing protocol.

The session picker, workflow choices, interview questions and proposal reviews temporarily return to the normal terminal so you can scroll through long text. Text displayed there can remain in terminal scrollback.

An interactive project with local history reads `interface.theme` from the user store. If absent, it imports the previous client's `theme` from `settings.json`. Enter in the picker or a valid `/theme NAME` saves only the canonical palette name to `interface.theme`. Esc cancels the preview. A malformed preference is never overwritten. When `ZARYA_THEME` is set, or history is disabled, theme changes last only for that process. Private chat starts with polar and keeps its own palette in memory.

The project terminal remembers the last F8 scene, chosen intro and motion mode in `interface.scene`, `interface.effect` and `interface.fx`. It can read the corresponding `last_scene`, `effect` and `fx` preferences from the previous client's settings. Only known built-ins are accepted. Intros play on fresh interactive starts after a selection. Resuming a saved conversation skips the intro. With `--no-session` these choices stay in memory.

Letter effects are opt-in on completed answers in the full-screen project terminal. The first key interrupts the effect and goes to the editor. The built-in Lua renderer receives column references, character classes and colors. Blood restores the characters from the original grid. Selection and session history use the original answer. The preference lives in `interface.text` with a fallback to the old `fx_text` setting.

The original Zarya picture tube shader and its CPU checks are in `core/shader` and `core/test/shader.py`. From the source root, run `powershell -NoProfile -File core\shader\install.ps1 -Exe .\out\zarya\zarya.exe` with the path to your Blood build. Open the new **Zarya Blood** Windows Terminal profile. Keep the checkout in place because the profile points to the shader file. Run the same script with `-Remove` to remove the fragment. The client never installs it automatically.

The project editor sends static settings on redraw through low color bits in the top row. Animated overlays use both rows and advance the shader clock. Continuous idle motion and startup warmup are pending. Stored adjustments live in `interface.crt`. With `--no-session` they last until exit.

When you select a different theme, a color wave crosses the chat over 520 ms. The first input ends the effect and goes to the editor. Set ZARYA_MOTION=0 to switch instantly.

Completed answers with Markdown headings, code, lists, links or tables can use the document reader's formatting and the active theme. If the bounded parser cannot format a message, the screen shows plain text instead. Selection copies visible text. The session journal keeps the original Markdown. Reflow and theme changes do not contact the model.

While editing a prompt, scroll the conversation with the mouse wheel or drag across the visible history to select text. Hold Alt when starting a drag for rectangular selection if the terminal forwards that gesture. Ctrl+C copies the selection to the Windows clipboard (up to 64 KiB of UTF-8). Esc clears the selection and keeps your draft. Ctrl+C without a selection exits at the prompt. Copying is an explicit export, including in private chat. Windows clipboard history, sync and other applications may retain what you copy. Only Alt+V at the project prompt requests clipboard contents.

Page Up and Page Down scroll a page. Hold Ctrl to jump to the previous or next question. Ctrl+Home goes to the first cached row and Ctrl+End follows new replies. Home and End without modifiers still edit the draft. The reader and review dialogs use their own controls.

The screen caches up to 256 blocks, 512 KiB of text and 65,536 display rows. It replaces the middle of oversized blocks with a visible notice. Resuming a project rebuilds this cache from original questions, tool calls and final assistant replies. Each tool card shows only a built-in name or `custom`. A card indicates a request, which may have been interrupted before completion. The project and private screens never share display history. Terminal scrollback, recordings and screen captures are controlled by your terminal and operating system.

In a terminal, start without `-p` and enter one question per line. Answers go to stdout. Menus and status lines go to stderr. Each project question starts a new task with fresh read coverage and verification. The model receives earlier conversation turns. Use `-p` for a single task and for automation with `--json`. With redirected stdin, project mode requires `-p -` for one UTF-8 prompt or `--interactive` to explicitly interpret lines as commands and turns.

At the main Windows project prompt, edit with Left, Right, Home, End, Backspace and Delete. Use Up and Down to move through a long draft and recall recent questions. Going down past the most recent question restores the draft. Esc discards the current input. Ctrl+C at this prompt exits without sending it. During an interactive project request the status line shows elapsed time and the current phase. With a compatible engine, it reports tokens per second from cumulative output token IDs across text and buffered tool arguments. It hides stale rates after two seconds. Stream fragments, reasoning and unvalidated tool arguments stay off the status line.

Press Esc or Ctrl+C during model streaming, a sandbox command, a job wait or an HTTPS transfer to return to the project prompt. This closes the local request or stops the Windows job and skips pending calls in the batch. A cancelled transfer discards the partial download and any new grants chosen for that request. Earlier grants remain unchanged. Once the final check for cancellation has passed, saving permissions and publishing the file run to completion. A remote process behind the loopback endpoint may keep computing. Cancellation keeps completed actions and any partial changes on disk. Saved sessions record the interruption and close outstanding tool calls so that resuming the session cannot run them. Startup, permission prompts and other tools have their own input handling. Redirected and single-task runs do not use the live console.

During project generation, a foreground sandbox command or a job wait, type an update for the lead agent. Enter queues it. Up on an empty draft recalls the last queued update for editing. A second, separate Enter on an empty draft during generation interrupts that response and sends the queue immediately. An already running command can finish. Esc or Ctrl+C cancels the task and discards undelivered updates. Close an active scene with Esc before editing.

Updates enter the conversation in order after a complete answer or all pending tool results. A new side effect proposed before the correction is held back until the agent asks again. Updates cannot answer a permission or workflow prompt. Slash commands must wait for the ordinary prompt. Private chat and scripted input have no steering queue. Each task accepts up to eight pending updates of 8 KiB each. Backspace clears an oversized update. An unfinished draft returns to the project editor on normal completion. On a fatal connection error, the terminal shows pending project updates and non-command drafts for copying. Your terminal may retain these lines in scrollback.

At the main prompt press Enter to submit. Extra lines already queued at submission are discarded with a notice to prevent an accidental second task. Use Shift+Enter to insert a newline if your terminal forwards the modifier. Interactive drafts accept up to 1 MiB of UTF-8. Clear an oversized draft with Esc. For larger prompts or multiline scripts, use redirected input.

Input recall keeps up to 64 ordinary project questions and 128 KiB in memory. Longer questions, slash commands, private chat, review responses and permission answers are excluded. Recall resets when switching sessions, starting a new conversation or entering private chat. On return from private chat the console discards pending private keystrokes before displaying the project banner. This input history is separate from the model conversation and saved project sessions.

| Command | Action |
| --- | --- |
| `/plan TASK` or `/spec-review TASK` | Expand a bundled prompt as one project message. |
| `/scout-and-plan TASK` | Ask a scout and a planner for a plan. |
| `/implement TASK` or `/implement-and-review TASK` | Request sequential work by specialized roles. |
| `/check [FOCUS]` | Ask a checker to verify the work against the original requests. |
| `/skill:fix-bug TASK` or `/skill:review-code TASK` | Attach a built-in skill to the task. |
| `/start TASK` | Choose Build, Spec, Interview or Intent from the console. |
| `/intent TASK` | Ask for a proposal before starting work, even when no tool is needed. |
| `/spec TASK` | Draft the root `SPEC.md` autonomously and review it before implementation. |
| `/interview TASK` | Inspect the project and ask one to four questions before drafting the spec. |
| `/build TASK` | Run this task directly with the current permissions. |
| `/resume` or start with `-r` | Choose one of the nine most recent other sessions. Enter 0 to cancel. |
| `/resume NAME` | Continue a named session. A rejected selection preserves the current conversation. |
| `/new` or `/clear` | Start fresh. Previously saved conversations stay on disk. |
| `/theme` or `/theme NAME` | Preview colors with the arrow keys, press Enter to select or Esc to cancel. A name applies directly. |
| `/fx` or `/fx NAME` | Browse the 12 animated logos with arrows or Tab. Enter selects the intro, R chooses a random one on each start, Esc cancels. A name such as `/fx synthgrid` plays and selects it directly. Typing during the intro goes to the editor. |
| `/fx text` or `/fx text NAME` | Preview letter styles, choose one with Enter or press R for a different style per task. For example, try `/fx text decrypt`. Use `/fx text plain` for immediate display. |
| `/crt` or `/crt green` | Optional Windows Terminal shader. In the Zarya Blood profile use 1–7 for presets, arrows to adjust, Space to toggle, Tab to switch columns and Esc to save. The panel needs 75 × 23 cells and full effects. Named presets work in calm mode. |
| `/fx calm` or `/fx full` | Disable or restore scenes, animated logos, letter effects, palette transitions and the motion meter. Live status, token rate and cancellation remain available. `ZARYA_MOTION=0` overrides the command. |
| `/fx juice` or `/fx juice full`, `soft`, `off` | Show or change project editor reactions. Soft highlights clicks, typing, errors and scroll limits. Full adds sparks and movement. Off by default. `/fx calm` suspends reactions without clearing the choice. |
| `/orbit 10x23`, `/orbit 2.3`, `/orbit auto` | Calibrate the globe using the cell width and height in pixels or the height divided by the width (0.5–4). Left and Right adjust by 0.05 outside the gallery. Auto uses a visible Windows console's font metrics or falls back to 2 in ConPTY. Saved in `interface.orbit` unless using `--no-session`. |
| `/reader FILE` | Read a local document without sending it to the model. |
| `/gloss [PATH]` | Read a project file, open a folder's README or index, or pick from up to nine recent Markdown documents. Use c to annotate the current block or w for the whole document. On exit with q, choose 1 to send feedback or 0 to discard it. Sending comments does not approve a specification. |
| `/gloss auto` | Toggle automatic document viewing for this project window. |
| `/compact [FOCUS]` | Ask the local server to summarize older turns without tools. Keep the recent conversation. |
| `/radio` or `/vibe` | Control the built-in radio from an interactive project terminal. |
| `/private` or `/incognito` | Start a separate conversation in memory with no project tools or local log. |
| `/back` | Leave the nested private chat and return to the same project conversation. |
| `/quit` or `/exit` | Exit the client. |

Use `//plan` to send the literal text `/plan`. At the project prompt, `/name` looks for `prompts/name.md` in ZARYA_HOME and `/skill:name` looks for `skills/name/SKILL.md`. The default home is `%USERPROFILE%\.zarya`. A user template can replace a bundled template. Host controls and workflow commands retain priority. A missing user file permits the built-in default. A file that fails safety checks stops the command. The client ignores templates in the current project and never loads these files from private chat.

Use ASCII letters, digits, underscores or hyphens in a name, up to 64 characters. Keep each template within 256 KiB of UTF-8 and the resulting message within 1 MiB. For a prompt, `$@` and `$ARGUMENTS` stand for all arguments, `$1` through `$9` for single words and `${@:-fallback}` for the arguments or a default. For a skill the client keeps the body literal and appends the arguments. The model sees the skill's folder label or local path. The normal tool policy still applies. A saved project session records the command and its expanded text. Resuming reuses that text without reopening the template.

### Delegation in a project conversation

The bundled prompts ask the lead model to call `subagent` with an agent name and a task. The model chooses the calls. Each role runs synchronously in the same project with a new conversation, the same model and effort, and its own record of which files it has read. The lead waits for the result. A managed server stays under the same lease through the handoff. Stop the current task with Esc or Ctrl+C. Changes already made remain on disk. Use `--protect` to record recovery points.

| Roles | Available operations |
| --- | --- |
| scout, planner, reviewer, judge | Read, list and search the project. |
| worker, checker | Also edit and write within the parent scope. In a sandbox they can run foreground Bash checks without writable output grants. |
| Any role under `--read-only` | Read, list and search only. |

Only the lead can delegate. It must send a single call with a nonblank task of at most 16 KiB. A role cannot delegate, ask for permissions, fetch URLs, run background jobs or read the parent's conversation. The checker and judge receive a bounded selection of the original user requests and changed paths. The judge currently uses the requests fallback. Delegation is unavailable during draft or Intent review, private chats and one-shot CLI runs. In the default workflow a request for a writer starts Intent review before the writer runs. Use `/build` to request the direct workflow.

A task may contain `{previous}` to insert the last successful report in this running conversation, including changes observed by the host. A new or resumed conversation starts without that handoff. A saved session contains the outer tool call and its result. It omits the inner conversation. Recorded file paths are context for later checks and grant no access. Mid-task updates go to the lead after the active worker returns its report or stops. Directly addressing a worker is still unsupported. The separate `--workers` command below uses isolated copies and a collection step.

### User roles

With the built-in project tools, place trusted Markdown roles in `%ZARYA_HOME%\agents` (normally `%USERPROFILE%\.zarya\agents`). Set `ZARYA_AGENTS` to select one other absolute local directory outside the project. The interactive client snapshots the files at the start of each task. It ignores project-local agents folders. Private chat, one-shot commands and custom Lua tool profiles do not load these roles.

For example, save this as `auditor.md`.

~~~markdown
---
name: auditor
description: Check the assumptions behind a change
tools: read, grep
gets: requests
---

Look for cases the tests miss. Cite the paths and report what you could verify.
~~~

Start names with a lowercase ASCII letter and use up to 64 lowercase letters, digits, underscores or hyphens. The name must match the filename stem. Built-in names are reserved. The single-line description is shown to the lead. Only the selected role gets the body. Files are limited to 32 roles, 128 KiB each and 512 KiB combined.

Use a comma-separated subset of `read`, `ls`, `find`, `grep`, `edit`, `write` and `bash`. Omitting the tools field requests the worker's permissions, including writes when allowed. The parent scope and review rules always apply. The optional gets field accepts `requests` for a bounded set of user requests and changed filenames or `goal` for the current goal case with the requests fallback. Only the built-in judge can accept a goal. Omit gets for a standalone assignment.

The document viewer is read-only. Closing it cannot approve a spec. Automatic viewing starts enabled. After a successful interactive task it can open Markdown files written with the write tool, or offer a choice if there are several. An edit alone does not trigger the viewer. A non-Markdown write or edit, a spec draft and cancellation suppress the automatic view.

Compaction keeps user requests, tool call IDs and a recent tail of complete calls. It can shorten older tool arguments and long file or search results. Notes remain historical data in a user message. The client checks the summary and resulting context size before appending a fold entry to a saved session. Earlier journal entries remain intact. Compaction does not erase sensitive information from disk. An incomplete reply leaves the previous context active.

The Windows prompt uses the shared Lua catalog of 17 project themes. The project starts in `dawn` unless `ZARYA_THEME` selects another one. Private chat starts with a separate `polar` palette. Use `/theme default` to reset the current mode. Changing the prompt palette leaves the project, the saved conversation and existing scrollback untouched. The choice lasts only for that chat or project window.

In project mode, start a literal slash with `//`. The private chat keeps its own conversation and prompt recall in memory. Esc or Ctrl+C during a private response drops the interrupted question and reply. Earlier completed pairs remain available. Inside private chat, `/clear` clears both private histories. Leaving the chat discards both. Private turns are never appended to the project log or sent back with a project request. Your terminal and the local model server may retain content.

### Intent review

Ordinary interactive questions can use the inspection tools immediately. The model can call `start_intent` to begin a [short review](../prompts/intent.md) or `choose_workflow` to display the same menu as `/start`. Only the operator can choose a mode. If the model attempts an edit, write or shell command before a decision, the client stops the entire batch and asks for a proposal. Expect a concrete example and a verification plan. A plain answer to a question needs no approval.

Read the proposal on stdout. At the review prompt, type feedback to request a revision or enter `/approve` to proceed with the current task. An empty line, `/cancel` or EOF cancels it. Switching to `/private` cancels the proposal before entering a separate chat. Review comments and the decision are part of the project conversation. With `--no-session` they stay in memory.

The model must submit fresh tool calls after approval. File observations, sandbox restrictions, assigned paths and separate command permissions still apply. Resuming a conversation never restores an approval. On Windows the console discards input queued before the decision prompt. With redirected `--interactive` input, the script supplies the decisions. Only use trusted input. Single tasks with `-p` run directly and reject a leading `/intent`, `/spec`, `/interview` or `/start`.

### Spec and Interview

Both modes use the project's [specification template](../prompts/spec.md). Selecting one allows changes to the root `SPEC.md` immediately, including replacing an existing draft after a full read. Use `--protect` for recovery. The client blocks shell commands and all other project changes until approval. In Interview, answer each question by number or in your own words. Questions require a successful inspection and must precede the first draft. Replying to a question never approves implementation.

The model has to write or edit the draft, read the latest full file in one call and finish its response. The console checks the returned text against the original bytes and displays the verified document. A clipped or incomplete read does not qualify. After three unsuccessful reminders the task stops. The host checks the file again when you approve. A change as small as converting line endings requires another read and review.

| During document review | Action |
| --- | --- |
| `/reader` | Open the verified document. Press `c` to comment on the current block, or `v` then `c` for a single source line. |
| `/view 10` | Show up to 20 numbered source lines starting at line 10. |
| `/note 3-5 Explain what happens on failure` | Attach a comment to lines 3 through 5. A single line also works. |
| `/send` or a line of feedback | Send the accumulated notes, quoted text and any general feedback for revision. |
| `/clear` | Discard unsent notes for this version. |
| `/approve` | Accept this version and continue implementation within the existing permissions. Send or clear pending comments first. |
| `/cancel`, `/cancel-spec`, blank or EOF | End the task and leave the draft on disk. |

The console accepts up to 16 notes per revision. The selection and comment can take up to 4 KiB of input per note, with an 8 KiB quote limit and 64 KiB total for quotes and comments. Notes go to the local model only when sent. Enter `/private` to abandon review and switch to private chat.

## Project conversations

**Project tasks now save local history by default**, including read-only tasks. The files under `ZARYA_HOME/sessions` (by default `%USERPROFILE%\.zarya\sessions`) contain plain JSON Lines with user messages, assistant text and reasoning, tool calls and their results. Protect this directory like the project itself.

~~~powershell
out/native/zarya.exe --sessions
out/native/zarya.exe -c -p 'What would you verify next?'
out/native/zarya.exe --resume '2026-12-30 08-10-02.jsonl' -p 'Continue the review.'
out/native/zarya.exe --read-only --no-session -p 'Inspect the tests in memory only.'
~~~

`--sessions` works offline and returns names and first-question previews in descending modification order. The preview stops at a UTF-8 boundary within 512 bytes. `--continue` (`-c`) opens the newest listed session. `--resume NAME` (`-r NAME`) takes an exact filename from that list. The project directory must match the recorded header. A busy writer, a damaged record or a missing selection stops the request. An interrupted tool batch receives an aborted result for each pending call. Resuming does not execute saved calls or restore file permissions and read coverage. The system prompt reminds the agent to re-read current files because a rollback or an editor may have changed them between sessions. This reminder stays out of the saved conversation. Overwriting a file still requires a fresh read.

Use `--no-session` or `ZARYA_NO_SESSION=1` for tasks that must leave no conversation log. The tool-free private chat modes and scoped workers with `--allow-write` always omit the log. All these modes reject continuation. Project snapshots and their audit records are independent and remain enabled when using `--protect`. The session log is limited to 32 MiB and 65,536 lines. The active request must still fit the configured model context. Large projects may need a fresh session.

## HTTPS downloads

In an interactive Windows terminal the main project agent can use `fetch` for a public HTTPS GET. Run the executable from a trusted installation outside the project. The client pins its own resolver executable and the Windows system copy of curl. An executable inside the working folder cannot serve as a trusted helper. The command sandbox keeps its network restrictions.

The agent submits one request at a time. For an unknown host, review the host, URL, reason and destination. Type the option number followed immediately by the six-digit code on screen and press Enter. Esc declines. A denial lasts for the current task. The client discards queued keystrokes before each prompt. Enlarge the terminal if the entire request cannot fit.

| Key | Effect |
| --- | --- |
| 0 | Deny |
| 1 | Allow one download, including redirects to the same host |
| 2 | Allow for this conversation |
| 3 | Remember this exact host for the current project |
| 4 | Allow for the current task |
| 5 | Allow the displayed group of exact hosts for this task, when offered |

Use `/network` to inspect grants. Use `/network session HOST` to grant a host until a new or resumed conversation, `/network revoke HOST` to revoke a session or project grant and `/network clear` to clear both lists. The latter two commands also affect later runs. Project permissions use the same files under `ZARYA_HOME\network` as the hybrid client. A saved grant applies to all paths and queries at the specified host. Avoid secrets in URLs. Ordinary tool calls and their arguments can be included in local history. Private chat, read-only sessions, redirected input, one-shot tasks, assigned workers and unapproved Intent or Spec drafts have no download tool.

The client checks each redirect before DNS and allows at most five redirects. The prompt hides query parameters on redirects. The client resolves the host in a separate job, filters the IPv4 results and pins the chosen address for that hop. It uses no inherited proxy, curl configuration, custom headers, upload body or automatic redirect handling. It reports byte counts, adding a bar and percentage when a supported curl version supplies one consistent length.

Text previews accept up to 4 MiB and return up to 50 KiB of untrusted text. A file download requires an unused name in an existing project directory. The limit is 256 MiB, reduced under `--protect` to 8 MiB or the remaining recovery budget, whichever is smaller. The protected client rechecks the project before publication. A file that appears during transfer wins the name. As an extra Windows device-name check, the client rejects COM or LPT followed by just one non-ASCII character in a filename stem.

## Recovery

Each protected project task gets a random ID in the local audit. Its opening record identifies the initial snapshot and a checksum of earlier checkpoint IDs. The closing record links the final snapshot to that task and records whether it ended normally, was cancelled or failed. The task outcome describes the host session. Test results have their own verification status. An observed file change alone does not establish who made it.

For writable project tasks, `--protect` or `ZARYA_PROTECT=1` enables [project snapshots](journal.blood). The client saves the initial tree before sending the task to the server, records actions and their before and after versions, and saves a final point before delivering the answer. The shell still needs `--sandbox`. A missing input or an unresolved incident produces a warning on stderr or a JSON `note`. A successful command alone leaves `verified` false.

Set `ZARYA_RISK_JUDGE=1` to request independent advice on unexpected changes during protected tasks. The [reviewer](incident.blood) uses the same loopback model with an eight-second deadline. Each request contains the operation type, counts, file categories, temporary IDs and backup and check status. The separate request omits file names, file contents, commands, conversation history and tools. The local audit maps any suggested IDs back to their original paths. The reviewer cannot grant permissions, run tools or restore files.

A complete backup is required. Lost inputs, destructive and external actions and changes affecting more than 24 existing files skip the request. The first opinion can flag a subset of the paths or defer. After a direct passing check, the client can acknowledge an exact restoration itself. Only a successful rewrite within a granted command output directory can receive a second opinion. It must preserve files, avoid severe shrinkage and have no other outstanding checks or incidents. The client compares the project again after the reply. A stale, missing or malformed acceptance leaves the incident open. Private chat does not use the reviewer.

The [journal](../../docs/RECOVERY.md) uses the same format as the full Windows client. It stores project content in plaintext, separately from the conversation, under `ZARYA_HOME\iterations` or `%USERPROFILE%\.zarya\iterations`. Choose a private absolute local directory outside the project. Keep secrets out of the project. Included files may contain secrets even when Git ignores them. The native path restrictions still apply, so hidden files and other inaccessible paths may make a snapshot incomplete. Snapshots cover at most 8,192 entries, 48 directory levels, 8 MiB per file and 48 MiB of file contents in total. Identical files share storage. During a protected task the journal can keep one file of 64 KiB to 8 MiB from the last snapshot in memory. Each read still checks the path and reads the current bytes. The client reuses the digest only after a full byte comparison. A protected write requires a usable earlier snapshot and the new bytes must appear in the next one.

Run the following in the same project. These commands need no server. Replace the example IDs with values from the listing.

~~~powershell
zarya.exe --iterations
zarya.exe --compare BEFORE_ID AFTER_ID
zarya.exe --extract BEFORE_ID recovered --only src/main.txt --only tests/example.txt
~~~

Comparison checks current file contents and the read-only attribute against both versions. Extraction checks all selected objects and permissions before creating a new relative folder. The parent directory must already exist. Omit `--only` to extract an entire complete snapshot. Incomplete snapshots require explicit selection. Inspect the extracted files before applying them yourself. An interrupted extraction can leave a partially populated new directory.

Private chat and read-only tasks ignore the environment switch and reject the explicit protection flag. A protected task never opens a private transcript. Run only one writer per project. The journal lock serializes storage updates, while project files can still change during a task.

## Confirmation of test reports

With `--protect --sandbox`, the client watches the full command stream before clipping the model's view. A recognized direct check must exit cleanly with positive evidence and a complete, unchanged tree. The client then saves a separate `checked` point. It records failures and inconclusive results by suite, so a different passing command cannot clear an earlier failure. A missing or changed file, a mode change or a still-unresolved failure can invalidate the final verdict.

The audit field `final.verified` refers to the current snapshot. The field `final.checked` identifies the most recent confirmed run, which may be older. A successful exit from the agent only means the conversation completed. A script can print a misleading report. Inspect the tests before relying on the result. Unsupported summaries, non-UTF-8 output and lines longer than 4 KiB can leave a check unconfirmed.

If the model tries to finish with a failed, stale or inconclusive check, the client can send one follow-up within the existing tool and context limits. The local audit records `review`, then `final` at completion. The client withholds the provisional answer. It grants no new permissions. The model may rerun the affected check or explain the limitation. The user sees a note in the JSON stream or a warning on stderr if the problem persists.

Recognized direct compiler and bundler commands with plain build output are recorded separately from test runs. A successful compilation leaves the project unverified until a test produces evidence. A failed build needs a successful retry of the same command with the same output grant. Running another build cannot dismiss that failure. Project-defined targets, scripts, pipelines and output that looks like a test report can still require an independent check.

To exercise the optional real runner tests, set `ZARYA_TEST_BUN` to a trusted Bun executable before running `native_evidence.py` and `native_output.py`. Each test uses one temporary toolchain outside the project, disables automatic environment loading and package installation, and checks passing, failing and skipped cases. The Windows launcher refuses multiply linked third-party executables. Keep a regular executable in a trusted host PATH directory when using such an installation.

## Project events

With `--json`, each stdout line contains one UTF-8 JSON object. A turn emits `inference` followed by `answer` and any `call` and `result` pairs in order. The last `end` has a null `trouble` on success. Errors during a task also end the stream with a diagnostic and a nonzero exit code. Startup failures can produce only stderr. Treat a missing end or failed exit as an incomplete task. A failed inference can include a fixed `failure_kind` code describing a decoder error, a local generation limit or a server error. This field never contains the server message or a tool argument. If Glimmer reports a format rejection after starting a response, the project client can request one new generation per task. This requires room for a short reminder and no pending tool call, draft or active background job. The client discards the failed text and logs the reminder in sessions. A failed tool can be retried in a later turn. Invalid JSON arguments are represented by null.

**Tool arguments and results can contain project data.** Only send stdout to a trusted reader. The client omits private reasoning and raw stream fragments. Timing fields accept numbers, booleans and the mode string, with at most 128 names of up to 128 bytes and values up to 256 bytes. Unknown usage counts are null. The private chat modes reject `--json` in this build.

## Project tools

| Tool | Supported behavior |
| --- | --- |
| read | UTF-8 text, one-based offset and line limit, files up to 8 MiB |
| ls | Sorted immediate entries with a trailing slash on directories |
| find | File globs with **, character classes, braces and ? using smart case |
| grep | Line-oriented regular expressions, optional case-sensitive file glob, literal and ignoreCase flags, and 0–100 lines of context |
| edit | Up to 128 unique disjoint changes to a UTF-8 file, preserving the BOM and local line endings |
| write | Create a UTF-8 file with parents or replace an unchanged, fully observed file |
| bash | Optional command or literal argv, requires `--sandbox` |
| job | Wait for a running command or stop it with its descendants, requires `--sandbox` |

Grep defaults to a case-sensitive regular expression. Set "literal" to true to match punctuation verbatim. Context lines do not count against the match limit. Long result lines show the first 500 characters. Patterns are limited to 4,096 bytes. Lookarounds, unsupported syntax and excessive repetition are refused. A separate work limit weights bytes by expression complexity and reports incomplete searches. File globs without a slash match the basename. A slash selects the path relative to the requested directory. In find, an uppercase letter makes the glob case-sensitive.

Tool output is limited to 50 KiB plus diagnostics. Search visits up to 4,096 entries and scans up to 64 MiB of file contents. The traversal skips hidden entries, dot names, protected credential paths, reparse points and multiply linked files. Directory searches with find and grep also apply project-local .gitignore files from the root down, including when starting in a subdirectory. Rules support basename and anchored patterns, **, directory suffixes, escapes and ordered negation. Matching on Windows is case-insensitive. A pruned directory is never visited. Global Git excludes and .git/info/exclude are not consulted.

Only the traversal code can read this dot file. The search accepts up to 64 KiB of UTF-8 ignore files and 256 rules in total, each pattern up to 256 bytes. Missing files are normal. If metadata is inaccessible, linked, malformed or over budget, the search skips the affected subtree and reports incomplete results. Ignore rules filter discovery only. Explicit read, grep on one file, ls and sandbox access keep their existing policies. Keep sensitive content outside the project.

Before opening a project file the client requires a complete HTTP response and a terminated tool stream. It checks the batch, validates arguments, then opens files for reading through the handle checks in [files.blood](files.blood). A single malformed argument can be returned to the model for correction. A malformed multi-call request is rejected as a unit. The client bounds each event to 256 KiB, each response to 16 MiB, each batch to 32 calls, and each task to 128 calls. Repeated inspections with identical results stop early. When little room remains for a reply, the client can shorten earlier read, grep, ls, find and bash results in the next model request. Each excerpt keeps the call ID and marks the omission. User messages, answers to questions, root SPEC.md reads and approval decisions stay intact. The client estimates space at three bytes per token plus message overhead. If the request would still fail for lack of space, the client can clear reasoning text from older assistant tool calls in the model view. It preserves the latest assistant turn, visible text, tool arguments and stored conversation. It stops if the remaining input cannot fit or exceeds the 16 MiB input bound. This step does not summarize the conversation.

Project journals retain the original tool responses. A resumed conversation with a larger context can use those full responses again. An excerpt revokes any permission to replace an entire file that depended on the shortened read. A fresh full read can restore it. Targeted edits still check the original version.

## Windows command checks

Only use `--sandbox` with a trusted toolchain and a disposable or version-controlled project. This option adds commands to the usual editable project tools. **By default, child processes have read-only project access. The model can still use edit and write.** The client rejects combinations with `--read-only`, `--private`, `--incognito` or `--chat`. A compatible Git for Windows and Windows PSEC 1.1 are required. A missing or failed probe, or `ZARYA_WALL=0`, prevents the task from starting. There is no unprotected retry.

The [launcher](guard.blood) rebuilds the file list before each command, pins the selected files and directories against replacement, and gives the job a fresh temporary area. It skips protected paths, hidden files, links, selected binaries and generated folders. More than 4,096 selected entries can prevent a check. A command can read regular project files including ignored files and run project code. Keep secrets outside the project. Use the tool only with trusted local Git and PATH directories. The process has read grants for System32 and parts of Git. An extra executable must come from a checked absolute PATH directory or System32. Its adjacent DLLs and supporting files may be unavailable. The sandbox requests denial of external traffic and retains the host loopback policy described in [SECURITY.md](../../SECURITY.md).

With `--protect`, the client can prepare an empty PSEC environment while it records the pre-command checkpoint. This optimization applies to small projects (up to 64 entries) with at least three worker threads, no overlapping job and no requested output directory. Files can be held against writes and renames during the checkpoint. After authorization, the client reopens the sources and compares the entire policy byte for byte. A changed policy requires a fresh environment. A failed checkpoint or refusal discards the prepared environment without launching a process.

Use exactly one of `command` for Git Bash or `argv` for an executable. Arguments remain separate, including empty and quoted values. Shell startup files are disabled. Each command has closed stdin and runs inside a Windows Job Object with a 30 second default timeout, configurable up to 300 seconds. The client retains the last 50 KiB and up to 2,000 lines of merged output and stops the job above 50 MiB. It attempts UTF-8, then the system ANSI and OEM code pages line by line. Failure to confirm job termination stops the task. The per-job temporary area is disposable. After a foreground command has finished and its output has drained, an idle job worker can close its environment while the client checks the result. The next sandbox launch and task shutdown wait for that cleanup. To keep build products, grant a specific project directory.

### Background commands

A sandboxed command can return a running ID after 10 seconds without output or 20 seconds in total. Set `ZARYA_QUIET` and `ZARYA_PATIENCE` to seconds between 0 and 900 to adjust the two thresholds. The original command deadline still applies. On a runtime with only one worker thread or without a ready background worker the same check stays in the foreground.

Use `job` with `{"action":"wait","id":1,"seconds":5}` or `{"action":"stop","id":1}`. Omitting the ID selects the latest uncollected job of this task. A wait defaults to 60 seconds. An explicit duration is clamped to 1 through 900 seconds. A running reply has no exit code. The terminal result can be collected once. The client stops remaining jobs before finishing or cancelling a task. Jobs never resume from disk.

The client drains pipes while waiting for model output or user input. Up to four project checks with read-only grants may remain active. Wait for the checks to finish before writing project files or using a writable output grant. A job with an output grant runs exclusively. With `--protect`, overlapping checks retain separate audit entries and cannot establish a verified checkpoint. A successful stop only confirms termination.

### Command failures

When commands fail, the client can add a fixed PSEC hint about launch permissions, a possible loader failure, file access or external networking. A hint leaves the reported exit status intact. It does not grant permission or trigger a replay. In particular, a silent Windows exit with `0xC0000142` alone does not establish which side effects occurred. Check the files before repeating a command.

The Git Bash wrapper acknowledges startup before evaluating the command. It removes the transport variable first. Only a silent `0xC0000142` before this acknowledgement, with a fully drained pipe and confirmed job termination, permits another shell launch. All three attempts share the command timeout. The client never retries an acknowledged command or a direct argv invocation.

### Output directories

Choose one option with `--sandbox` for a lead session. Workers with `--allow-write` reject both.

* Repeat `--allow-output DIR` up to eight times to authorize distinct relative paths. The model must select one exact directory with the optional bash argument `output` for each writable command. Omission keeps the job read-only. Point the tool's own output option there too. The working directory stays at the project root.
* Run `--ask-output` in a Windows terminal for one-command approval. The model must submit one bash call by itself. The console displays the directory and exact command or argument array as escaped strings. Enter the six digits shown and press Enter. Esc denies the request. Refusing a directory suppresses more requests for it during that user task. The challenge stays out of the model request and session file. The terminal can pass a fresh paste as keystrokes. Never enter a code from the model.

Interactive approval refuses redirected streams, batch input and requests that do not fit in full. Neither option authorizes network or destructive operations. The shell still runs inside PSEC. Authorize only trusted builds. A program with write permission can change or remove **everything** in its output directory.

The parent must exist. Start with a new or completely empty directory. A missing leaf is created only on use. The host checks protected paths and retains directory handles until the conversation changes or ends. Reuse requires a bounded tree of ordinary files, without hidden entries, dot names, links or protected files. Keep dependency installations and shared caches separate. The client leaves files on disk even after a failed command. Changing conversations releases the handles. A later conversation cannot adopt nonempty output from an earlier one.

With `--protect`, run tests again without an output grant. A command with a writable output cannot confirm a suite, even when the files stayed unchanged. The optional `ZARYA_TEST_BUN` executable also exercises a local build followed by a separate read-only invocation in `native_output.py`.

## Running isolated workers

Use a client installed outside the project. The trusted host sends one JSON plan on stdin to `zarya --workers`. The CLI prepares all working copies, runs the clients and collects their changes for review. The model cannot create workers or extend their assignments. For example, from PowerShell 7 in a project with these three files, run the following.

~~~powershell
$client = 'C:\path\to\native\zarya.exe'
$plan = @{
    parallel = 2
    timeout = 900
    tasks = @(
        @{task='Fix the parser using the grammar.'; files=@('src/parser.c','grammar.txt'); write=@('src/parser.c')}
        @{task='Add a case from the grammar.'; files=@('tests/parser.txt','grammar.txt'); write=@('tests/parser.txt')}
    )
}
$wire = $plan | ConvertTo-Json -Depth 8 -Compress
$result = $wire | & $client --workers
if ($LASTEXITCODE) { throw 'Worker batch stopped. Inspect the retained copies.' }
$proposal = $result | ConvertFrom-Json -AsHashtable
$proposal.workers
$proposal.view.path
~~~

The host chooses 1–8 independent tasks. Each task has up to 16,384 UTF-8 bytes, a list of existing input files and 1–128 exact writable inputs. Assignment sets must be disjoint. The input budget applies to their union, including shared reads. The complete plan must fit in 4 MiB. Keep installed dependencies, mutable caches, Git metadata and build products outside worker views. Review and test the combined proposal in a separate directory. Changes never flow back into the checkout automatically.

The default is one client at a time. Set `parallel` to a number from one through the task count. This limits live client processes. A single-slot server can still serialize their inference. One batch holds a shared managed-server lease. Each worker uses its own history and verifies its own connection. The trusted external loopback option follows the usual project policy. Tasks travel over stdin. Zarya never puts their text on the command line. Worker session logs are disabled. The normal `ZARYA_PROTECT` recovery policy applies separately.

Shell tools are disabled by default. Set `sandbox` to true to enable read-only PSEC checks inside each job. A worker cannot authorize output directories, start a nested batch through the model, or approve a tool. The host checks all selected bytes again before launch and collection. Workers share no writable files.

The `timeout` is 1–7,200 seconds, default 1,800. It covers the queue from the start of scheduling through task completion. File preparation, managed model startup, shutdown and final collection have separate lifetimes. A failure cancels the remaining jobs and suppresses the combined result. Closing the host process also closes the Windows jobs. The client emits progress on stderr. On success stdout contains a `view` receipt plus `workers` in task order. Each entry contains its path and captured report, limited to 1 MiB including diagnostics. Treat reports as untrusted text. A successful queue does not certify the code.

The host retains the worker copies under its temporary directory for inspection, even after a failed task. The CLI identifies those folders on stderr. Protect them like the project itself. Remove only the copies you own after reviewing them.

## Preparing worker inputs

Use `--worker-view` as an offline host command from the source project. Pass a nonempty list of exact paths. For large lists, `--manifest -` reads a UTF-8 JSON array of path strings from stdin. No local server is required. The command reads current bytes including unstaged edits and new files. It never runs Git, scans the entire checkout, installs dependencies or writes a project journal.

~~~powershell
$client = (Resolve-Path out/native/zarya.exe).Path
$receipt = & $client --worker-view --only src/parser.c --only tests/parser.txt
if ($LASTEXITCODE) { throw 'Cannot prepare worker inputs' }
$view = $receipt | ConvertFrom-Json
$view.path
$view.files
~~~

The host selects source inputs and lock files and keeps installed dependencies, mutable caches, build outputs and Git metadata outside each view. A trusted verification step can install dependencies once in a separate slot and reuse immutable downloads. The selection determines what enters the view. A custom cache directory cannot be recognized reliably by name. Never pass a list generated by an untrusted worker without reviewing it.

The command rejects duplicates, missing or mis-cased paths, directory arguments, links and protected files. The source limits are 8 MiB per file, 48 MiB total, 8,192 files and 8,192 directories including the root. The manifest and receipt are bounded at 4 MiB each. Output is a JSON object containing `path` and a `files` map of SHA-256, size and Windows read-only bit. The path points to a fresh random directory under the host's local temporary directory, separate from the project. The client checks the copies and the original inputs again before returning that path.

Use a private, trusted temporary directory outside the original project and the client's state. The host owns cleanup, version control and merging. Use the receipt to check for changes in the original before applying worker edits. These checks do not lock the original throughout the task. An interrupted copy can leave a temporary directory. A worker view limits the inputs supplied to the model. Use PSEC for child process isolation.

### Combining proposals for one build

Keep each original receipt outside the worker directory. After all workers have stopped, run `zarya --worker-collect` from the same source project with the same host temporary directory. Send a UTF-8 JSON array on stdin. Each item has a `view` containing the original receipt and a `write` array containing the exact assignment that the host issued. The host must supply these records itself. Receipts contain checksums and are not signed.

For example, with two host-held receipt objects in PowerShell 7, prepare the combined copy as follows.

~~~powershell
$batch = @(
    @{view = $firstReceipt; write = @('src/parser.c')}
    @{view = $secondReceipt; write = @('tests/parser.txt')}
)
$request = ConvertTo-Json -InputObject $batch -Depth 10 -Compress
$answer = $request | & $client --worker-collect
if ($LASTEXITCODE) { throw 'Inspect the inputs and assignments before retrying' }
$combined = $answer | ConvertFrom-Json -AsHashtable
$combined.path
~~~

The [collector](collect.blood) accepts 1–8 distinct workers and 1–128 existing input files per assignment. The whole request must fit in 4 MiB. Shared reads are allowed. Each file can have only one writer. The source limits apply to the union of inputs and the combined result. The host checks for stale original bytes, changed read-only bits, edits outside the assignment, extra files or directories, links and missing inputs. New files and deletions require separate review.

On success stdout contains the same receipt format for a new directory with the combined proposal. Only the selected sources enter the copy. Run one trusted verification there. Keep installations and build products out of workers. The optional integration test in `native_collect.py` runs two simultaneous clients against scripted local servers, builds once with Bun under PSEC and checks the result in a separate read-only job.

Collection leaves the checkout, Git index and worker inputs untouched. The receipt describes one snapshot. Check for concurrent changes again before applying a reviewed proposal. The host owns the temporary folders. A late failure reports the unpublished folder name on stderr when possible. Abrupt termination can leave a copy without a diagnostic.

## Assigning files to a worker

Use a separate working copy containing only that worker's inputs. Supply one `--allow-write FILE` per assigned destination, up to 128 files. With no assignments the normal project editing rules apply. For an empty assignment use `--read-only`. The host should construct the argument list directly from a trusted manifest and check the returned changes before merging them.

The client tells the model the exact names and checks every edit and write before running a batch. Names are relative and case sensitive. Slashes and backslashes are equivalent and a leading `./` is optional. An assignment grants no directory or wildcard access. Invalid, duplicate and overlapping names stop the task. New files can create their parent folders. The client checks the spelling of existing directories and files before publishing.

Assignments limit project writes only. File tools can still read other accessible inputs. Commands with `--sandbox` still have read-only project access. `--protect` snapshots the entire eligible working copy, including shared inputs. Neither the original checkout nor a writable dependency cache belongs in a worker's view.

## Read a document

Run `zarya --reader README.md` offline, or type `/reader README.md` at the project prompt. Use a path relative to the current project. The [Blood reader](../../reader/blood/README.md) renders Markdown, searches text and can switch to numbered source. In Spec review, `/reader` always reuses the displayed revision. Press l on a block to list links, use the arrows to select one, then Enter to jump or Esc to dismiss. Press b to return. The project reader follows headings and permitted relative document links. Press o to open a project file or r to reload it. Spec review keeps the displayed revision and permits only links within that document. External URLs stay in the link list without opening a browser. Exit the reader with q or Esc. Only the decision prompt can send your notes or approve the draft.

In an ordinary reader session, press `c` to note the current block or `w` to note the whole document. Press `a` to browse or delete its notes. Close with `q` or Esc to save notes, quoted lines and reading positions under the local state directory. Set `ZARYA_NO_SESSION=1` for memory-only reading. See [reader storage](../../reader/blood/README.md#local-notes-and-reading-positions) for limits. Local notes never go to the model. Spec comments remain separate and follow the review workflow.

## Editing and limits

The `--read-only` option omits both editing tools and rejects calls even if the model invents them. Both `--private` and `--chat` select the tool-free conversation path. The previous reader supports diagrams and other features described in the reference tree.

An existing file needs a complete read in an earlier response before `write`, or a previous successful write in the same task. A partial or clipped result grants no permission to overwrite the entire file. A targeted `edit` can select a unique block directly. After an observation, both tools check the SHA-256 digest of the original bytes. Write refuses to empty a populated file. Each change is limited to 1 MiB of accumulated JSON arguments and 8 MiB of resulting text. Large calls must arrive in fragments within the event limit. Schema errors reject a multi-call response before any writes. File operations then commit individually, so a later filesystem error does not undo an earlier success.

[Publication](publish.blood) stages a sibling file, flushes it, checks its identity and bytes and compares the original again. A new name is installed without overwrite. Replacements use Windows ReplaceFileW with a temporary backup. Paths containing a junction, a multiply linked target, or a destination with incompatible sharing are refused. Do not use a directory shared with an untrusted process of equal privilege. Windows requires releasing the read handle on the replacement immediately before the name-based operation, which leaves a short race. An interruption can leave newly created directories or a `.zarya-*.tmp` sibling. Check for a recoverable original before cleaning up.
