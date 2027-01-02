# Connecting a model

Use the [unified launcher](UNIFIED.md) when Zarya should start and stop its own engine. To connect to a trusted server that is already running, build the Blood client with `python zarya.py setup --offline` using the local compiler and LuaJIT inputs in the [Windows](WINDOWS.md#developer-build) or [POSIX](../core/posix/README.md#build) guide.

## Connect a standalone client

Run from a disposable copy of the project. In Windows PowerShell set the endpoint and the model ID, then run the installed client.

~~~powershell
$env:ZARYA_URL = 'http://127.0.0.1:18089/v1'
$env:ZARYA_MODEL = 'muse'
& 'C:\path	o\out\zarya\zarya.exe' --read-only -p 'Summarize this project.'
~~~

On Linux or macOS use the POSIX executable from the same installation prefix.

~~~sh
ZARYA_URL=http://127.0.0.1:18089/v1 ZARYA_MODEL=muse \
  /path/to/out/zarya/zarya-posix --read-only -p 'Summarize this project.'
~~~

Replace `muse` with the server's exact ID. Use port 18198 if the bundled engine is serving on its default port. The offline setup demo checks the client protocol with a fixture. The direct command above checks the connection to the selected server. See the [hardware report](HARDWARE.md) and [model cache guide](CACHE.md) for checks that require no client build.

## Connection settings

For shorter contexts the client limits the requested response using the remaining estimated prompt budget, taking tool descriptions into account before the server reports usage. Model tokenization, vision and template overhead can still differ. The server is authoritative. Choose a large enough window to fit the initial instructions, tool list and project data.

## Local HTTP server

Set `ZARYA_URL` to a trusted local base URL such as `http://127.0.0.1:18089/v1`. Select the server's exact model ID with `--model` or `ZARYA_MODEL`. Zarya appends `/chat/completions` and expects a streaming response with text and structured tool calls. The reference server emits server-sent events with `choices[].delta`, a finish reason and a terminal `[DONE]`. The client can request reasoning effort. A server that provides text alone cannot run the tool loop.

The Blood clients accept a plaintext HTTP loopback endpoint with an explicit port. TLS, credentials and API keys in URLs are unsupported. Selecting an external endpoint transfers control of startup, caches, storage and shutdown to its operator. With `ZARYA_URL` set, `--private` affects local history and `--stop` is unavailable.

Use `ZARYA_CONTEXT` to lower the context limit to the actual server capacity. Check sampling on the server. The direct external path does not force the managed profile's sampling or steering. The recommended starting values for Muse Glimmer 1.5 are `xhigh` effort, temperature 1, top-p 0.95 and top-k 64. [Meta model card](https://huggingface.co/meta-models/Muse-Glimmer-1.5-30B-INT4) · [Evaluation methodology](https://research.meta.ai/static/muse-glimmer-1-5-evaluation-methodology)

## Tundra for large repositories

The Windows Blood client can use Tundra 0.3.1 as a loopback OpenAI-compatible endpoint. The measured RTX 3090 profile used Qwen4-35B-A3B FROST3.5, INT8 KV, DFlash2 and a server context of 131072. Prepare the text-only Tundra profile with those settings and configure it to bind to `127.0.0.1`. From the Tundra installation directory, start the profile you prepared.

~~~powershell
.\bin\tundra.cmd serve --config qwen4-bench.json --host 127.0.0.1 --port 29682
~~~

In a dedicated PowerShell session, open the project with the installed Blood client. `ZARYA_CONTEXT` should match the Tundra profile's context capacity.

~~~powershell
$env:ZARYA_URL = 'http://127.0.0.1:29682/v1'
$env:ZARYA_MODEL = 'qwen4-35b-a3b-frost3.5'
$env:ZARYA_CONTEXT = '131072'
zarya
~~~

The same endpoint can be selected in `tools/context_bench.py` with `--endpoint` and `--model`. In two paired repository edits on the RTX 3090, Tundra read 101309 input tokens and passed both external checks. Median time to the passing check was 21.32 seconds for Tundra and 28.61 seconds for Glimmer using its shortened history. Median time to process exit was 22.31 and 48.28 seconds respectively. Peak task VRAM was 22377 MiB for Tundra and 16970 MiB for Glimmer. Run one of these profiles at a time on the 24 GiB card.

## Reference deployment

The development machine uses QEngine on a 24 GiB RTX 3090. Model artifacts are external. For traceability these are the model repositories and revisions recorded for that installation.

| Artifact | Revision |
|---|---|
| [Packed target](https://huggingface.co/meta-models/Muse-Glimmer-1.5-30B-INT4) | `a40eef960bfbb0afd41ced4ba1fc168f46d968bf` |
| [Draft assistant](https://huggingface.co/meta-models/Muse-Glimmer-1.5-30B-INT4-assistant) | `1966a87abdb368b106ae19d1382667ecf6d0b928` |

The reference model ID is `muse-sm86`. The local deployment uses DFlash2. These details identify the tested setup. Other servers, quantizations, context sizes and resource limits need separate testing.

## Existing managed installation on Windows

If you already have the Zarya-specific managed QEngine deployment, clear `ZARYA_URL` and point the client at its existing root and release. The managed path requires the launcher, health and ownership fields, steering metadata, control vector, two model directories, Python environment and server DLL expected by [servers.lua](../core/lua/servers.lua) and [the Blood engine adapter](../core/native/engine.blood). A stock inference server should use the HTTP path above.

~~~powershell
Remove-Item Env:ZARYA_URL -ErrorAction SilentlyContinue
$env:ZARYA_INSTALL = 'C:\path\to\managed-root'
$env:ZARYA_RELEASE = 'your-release-name'
$env:ZARYA_BASH = Join-Path $env:ZARYA_INSTALL 'git\bin\bash.exe'
& $client --model muse --effort xhigh -p 'Read the README and summarize the test commands.'
~~~

A deployed `releases/<name>/bin/lua` layout takes precedence over these environment variables. The client defaults to `local` for the release name under an explicit installation root. The managed process respects the root's `PAUSE` marker. This legacy deployment layout is separate from the engine sources in this repository. Obtain weights, vectors and GPU dependencies separately.

## Image input

Use a trusted model that accepts image content and a disposable project containing a small image. For example, run `zarya --protect -p "Read the number in @card.png and describe the symbol below it."` The client can also attach a picture when the model uses the `read` tool. Check the result with a known input. A server listing an image modality alone does not prove that the encoder is ready.

The [Windows client](../core/native/README.md) attaches up to eight images per input via `@path`. Use `@"a path with spaces.png"` for a quoted path. The native [image loader](../core/native/image_attach.blood) recognizes PNG, JPEG, WebP, BMP and GIF signatures and caps each file at 8 MiB. The server must decode the format. Images travel as data URLs and may be retained with conversations or server logs. The client's image path does not attach videos.

For Glimmer the reference [QEngine documentation](https://github.com/bpx03/QEngine/blob/v2.7.1/docs/advanced.md#image-input) describes a built-in image encoder, Pillow for decoding, host storage for vision weights and temporary use of the GPU cache. Keep the fourth model shard. The [engine's single-card 16 GB mode](https://github.com/bpx03/QEngine/blob/v2.7.1/docs/models/muse-glimmer-1.5.md#what-it-needs) can omit the draft assistant. The managed Windows deployment described above still expects the assistant directory. The native Glimmer loader expects the published packed INT4 checkpoint. It cannot load a GSQ GGUF by changing the file name.
