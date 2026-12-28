# Muse Glimmer model cache

The optional [model helper](../tools/model_cache.py) prepares the files for the reference Muse Glimmer 1.5 INT4 target and DFlash-2 assistant. You can skip it when connecting to an existing [model server](MODELS.md). The cache contains model data only. Preparing it leaves the client, inference engine, GPU and server settings untouched.

Use Python 3.11 or newer from the checkout root. Choose a private local directory on a volume that can store files larger than 5 GB. The default is `~/.cache/zarya/models`. To change it, add `--cache PATH` to each command. Point it at the **parent** of the two model folders outside the checkout.

## Check an existing cache offline

~~~sh
python tools/model_cache.py
~~~

The command checks the type, exact size and SHA-256 of each required file against [models.json](../tools/models.json). A complete audit reads about 16.58 GiB. It creates no directories and makes no network requests. Exit status zero means the 16 files match. Other files are ignored. A missing, changed or unreadable file gives a nonzero exit status.

## Fetch missing files explicitly

Review the model cards, applicable terms and access conditions first. Both cards identify Apache-2.0. The repositories are hosted by Meta on Hugging Face and access can vary by region. [Hub terms](https://huggingface.co/terms-of-service) · [Hub access controls](https://huggingface.co/docs/hub/models-gated)

| Local folder | Model card | Pinned revision |
| --- | --- | --- |
| `packed-int4` | [Target](https://huggingface.co/meta-models/Muse-Glimmer-1.5-30B-INT4) | [a40eef960bfbb0afd41ced4ba1fc168f46d968bf](https://huggingface.co/meta-models/Muse-Glimmer-1.5-30B-INT4/tree/a40eef960bfbb0afd41ced4ba1fc168f46d968bf) |
| `packed-int4-assistant` | [Draft assistant](https://huggingface.co/meta-models/Muse-Glimmer-1.5-30B-INT4-assistant) | [1966a87abdb368b106ae19d1382667ecf6d0b928](https://huggingface.co/meta-models/Muse-Glimmer-1.5-30B-INT4-assistant/tree/1966a87abdb368b106ae19d1382667ecf6d0b928) |

~~~sh
python tools/model_cache.py --download-models
python tools/model_cache.py
~~~

An empty cache requires **17,799,179,252 bytes** for the 16 files. Before any transfer the helper checks existing entries and available space for the missing bytes plus 64 MiB of reserve per volume. This is disk space. Check the [hardware report](HARDWARE.md) separately. The helper makes no inference readiness decision and performs no automatic installation on 16 GiB devices.

The helper requests the exact revisions through `https://huggingface.co/<repo>/resolve/<revision>/<file>`. It uses anonymous HTTPS directly and follows redirects only to Hugging Face hosts under `huggingface.co` or `*.hf.co` on port 443. It uses no local Hugging Face token, cookies or proxy settings. It never runs downloaded code. Use a trusted checkout and a cache that other processes cannot modify during verification.

## Recover after a failure

- **HTTP 401 or 403** — Check the provider's message and access restrictions. A visible card does not guarantee file access. If you already have authorized copies of the exact revisions, put the listed regular files under their respective folders and run the offline check. Avoid links, junctions and other reparse points at the cache root and in the model paths.
- **Interrupted transfer** — Repeat the download command. Each new file is streamed into a private temporary file in its destination directory. Its size and SHA-256 must match before it appears under the final name. Completed files stay in place and are checked again. A partial file restarts from byte zero. A forced process termination may leave an ignored `.zarya-*.part` file.
- **Existing file differs** — The helper stops before downloading. It never overwrites or removes an existing entry. Keep the original and choose a new cache or inspect the discrepancy yourself. On POSIX, publishing a verified file requires hard link support within the destination directory.
- **Unexpected manifest** — Restore the helper and the manifest together from a trusted release. The helper pins the manifest digest, with CRLF normalized to LF.

Run the helper's tests with `python -B tools/test_model_cache.py`. They use temporary files and simulated HTTP responses.
