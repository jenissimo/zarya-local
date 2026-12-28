# Connecting a model

For the bundled [Zarya Engine](../engine/README.md) see the [unified launcher](UNIFIED.md). To attach an existing installation to a running Zarya Engine on its default port, use `python tools/project.py setup --connect 18198`. The examples below also cover independent servers and older client deployments.

## One-command setup

With a trusted model server listening on loopback, run the following in the **source** directory.

~~~sh
python tools/project.py setup --connect 18089
~~~

This builds the client into a new directory or rechecks an existing installation. It runs the offline demo before requesting `GET /v1/models` from `127.0.0.1` at the specified port. It never scans a range of ports. With multiple IDs add `--model ID`. With no advertised `max_model_len` add `--context TOKENS`. The initial cap is the smallest of the advertised length, the optional manual cap and 262144. For the built-in tools, setup reserves a minimum window of 4096. This conservative setup threshold does not apply when running the executable directly. The demo and model listing do not validate actual tool support. Use a disposable task to check it.

Run `python /path/to/out/zarya/start.py --protect -p "Your task"` from your project. The installed helper reads `local-model.json` beside itself, confirms the selected ID and reduces the cap if the server reports a smaller window. It carries over `ZARYA_BASH`, `ZARYA_HOME`, `ZARYA_PROTECT` and `ZARYA_LANG` and drops other inherited `ZARYA_*` settings. The normal extension search under the user home still applies. Use the executable directly for recovery, custom extensions or a different model. Move the saved JSON aside to change the profile. Trust the server before every use. An ID check does not authenticate a process.

Use `setup --cache PATH` for an offline audit of existing [model files](CACHE.md). On the NVIDIA 24 GiB class only, `setup --download-models` can fill the optional cache after you review the model terms. It never starts an engine. `--offline` prohibits downloading dependencies or weights. An explicit `--connect` can still contact loopback. The [hardware report](HARDWARE.md) is available without a build.

For shorter contexts the Rust client limits the requested response using the remaining estimated prompt budget, taking tool descriptions into account before the server reports usage. Model tokenization, vision and template overhead can still differ. The server is authoritative. Choose a large enough window to fit the initial instructions, tool list and project data.

## Local HTTP server

Set `ZARYA_URL` to a trusted local base URL such as `http://127.0.0.1:18089/v1`. Select the server's exact model ID with `--model` or `ZARYA_MODEL`. Zarya appends `/chat/completions` and expects a streaming response with text and structured tool calls. The reference server emits server-sent events with `choices[].delta`, a finish reason and a terminal `[DONE]`. The client can request reasoning effort. A server that provides text alone cannot run the tool loop.

The endpoint must specify a port. Plain `host:port/v1` is accepted. Only plaintext HTTP is supported. TLS, credentials and API keys in URLs are unsupported. Keep the address on loopback or on an isolated private link. Selecting an external endpoint transfers control of startup, caches, storage and shutdown to its operator. With `ZARYA_URL` set, `--private` affects local history and `--stop` is unavailable.

Use `ZARYA_CONTEXT` to lower the context limit to the actual server capacity. Check sampling on the server. The direct external path does not force the managed profile's sampling or steering. The recommended starting values for Muse Glimmer 1.5 are `xhigh` effort, temperature 1, top-p 0.95 and top-k 64. [Meta model card](https://huggingface.co/meta-models/Muse-Glimmer-1.5-30B-INT4) · [Evaluation methodology](https://research.meta.ai/static/muse-glimmer-1-5-evaluation-methodology)

## Reference deployment

The development machine uses QEngine on a 24 GiB RTX 3090. Model artifacts are external. For traceability these are the model repositories and revisions recorded for that installation.

| Artifact | Revision |
|---|---|
| [Packed target](https://huggingface.co/meta-models/Muse-Glimmer-1.5-30B-INT4) | `a40eef960bfbb0afd41ced4ba1fc168f46d968bf` |
| [Draft assistant](https://huggingface.co/meta-models/Muse-Glimmer-1.5-30B-INT4-assistant) | `1966a87abdb368b106ae19d1382667ecf6d0b928` |

The reference model ID is `muse-sm86`. The local deployment uses DFlash2. These details identify the tested setup. Other servers, quantizations, context sizes and resource limits need separate testing.

## Existing managed installation on Windows

If you already have the Zarya-specific managed QEngine deployment, clear `ZARYA_URL` and point the client at its existing root and release. The managed path requires the launcher, health and ownership fields, steering metadata, control vector, two model directories, Python environment and server DLL expected by [servers.lua](../core/lua/servers.lua) and [qengine.rs](../core/src/qengine.rs). A stock inference server should use the HTTP path above.

~~~powershell
Remove-Item Env:ZARYA_URL -ErrorAction SilentlyContinue
$env:ZARYA_INSTALL = 'C:\path\to\managed-root'
$env:ZARYA_RELEASE = 'your-release-name'
$env:ZARYA_BASH = Join-Path $env:ZARYA_INSTALL 'git\bin\bash.exe'
& $client --model muse --effort xhigh -p 'Read the README and summarize the test commands.'
~~~

A deployed `releases/<name>/bin/lua` layout takes precedence over these environment variables. The client defaults to `local` for the release name under an explicit installation root. The managed process respects the root's `PAUSE` marker. `ZARYA_BENCH_ROOT` optionally supplies the additional lab pause locations. This legacy deployment layout is separate from the engine sources in this repository. Obtain weights, vectors and GPU dependencies separately.

## Image input

Use a trusted model that accepts image content and a disposable project containing a small image. For example, run `zarya --protect -p "Read the number in @card.png and describe the symbol below it."` The client can also attach a picture when the model uses the `read` tool. Check the result with a known input. A server listing an image modality alone does not prove that the encoder is ready.

The [client](../core/src/agent.rs) attaches up to eight images per input via `@path`. Use `@"a path with spaces.png"` for a quoted path. The native [reader](../core/src/tools.rs) recognizes PNG, JPEG, WebP, BMP and GIF signatures and caps each file at 8 MiB. The server must decode the format. Images travel as data URLs and may be retained with conversations or server logs. The client's image path does not attach videos.

For Glimmer the reference [QEngine documentation](https://github.com/bpx03/QEngine/blob/v2.7.1/docs/advanced.md#image-input) describes a built-in image encoder, Pillow for decoding, host storage for vision weights and temporary use of the GPU cache. Keep the fourth model shard. The [engine's single-card 16 GB mode](https://github.com/bpx03/QEngine/blob/v2.7.1/docs/models/muse-glimmer-1.5.md#what-it-needs) can omit the draft assistant. The managed Windows deployment described above still expects the assistant directory. The native Glimmer loader expects the published packed INT4 checkpoint. It cannot load a GSQ GGUF by changing the file name.
