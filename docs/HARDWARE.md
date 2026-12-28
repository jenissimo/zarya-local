# First-run hardware report

For the separate Windows CUDA and macOS Metal trials see [Laptop profiles](LAPTOPS.md). The inventory alone never installs or starts a model.

Run from the source root with Python 3.11 or later. Choose a local destination on the same volume as your planned model files.

~~~sh
python tools/hardware.py
python tools/hardware.py --json --path ./models
python -B -m unittest discover -s tools -p test_hardware.py
~~~

The probe reads system metrics. It creates no destination, downloads no weights and starts no inference server. The default target is the current directory. For a future directory it checks the nearest existing parent. Output omits the destination and hostname.

## How to read the suggested profile

| Profile | Selection rule | Meaning |
|---|---|---|
| `nvidia-24gb` | One GPU reports at least 23 GiB total | Candidate for further checks. The reference machine uses an RTX 3090. |
| `nvidia-16gb` | One GPU reports at least 15 GiB total and none reaches 23 GiB | Experimental laptop test class. |
| `apple-silicon-16gb` | Apple Silicon reports at least 16 GiB unified memory | Experimental Metal path. Native compilation and model fit need a real Mac. |
| `external` | No matching class or insufficient information | Supply a trusted [model server](MODELS.md) on a supported client platform. |

The NVIDIA thresholds allow for memory reserved by the driver. The probe selects the largest matching class, then the device with the most reported free memory within it. It never adds capacities across boards. A busy GPU keeps its class even with zero free memory. Check current free memory, driver and runtime compatibility, model size, context, cache and system overhead before loading anything. A class alone establishes neither model fit nor performance.

## Measurement limits

- JSON schema 1 uses MiB. Missing values are `null`. Warnings indicate incomplete measurements. The exit status reflects whether the report ran.
- Windows uses `GlobalMemoryStatusEx`. Linux reads `MemTotal` and `MemAvailable` from `/proc/meminfo`. Container limits can be lower.
- On Windows and Linux, `nvidia-smi` in standard driver locations supplies per-device totals and a snapshot of free VRAM. Custom installations or restricted driver access can leave the device list empty.
- On macOS, `sysctl` supplies physical memory. Apple Silicon shares that pool with applications, the operating system and graphics. The report leaves available memory unknown and counts the pool once. A null `unified` flag means the probe cannot classify the memory arrangement.

The offline tests use simulated measurements. The 16 GiB NVIDIA and Apple Silicon profiles require trials on actual hardware before recommending a local deployment.

## One-slot trial on the RTX 3090

The Windows client used the [reference packed INT4 target](MODELS.md), one QEngine slot, no draft assistant, no steering, a 16,384-token cap and image input. Each fresh process answered a short text prompt and read two new 672 × 336 PNGs through different input paths. All six image answers matched. The largest prompt was under 3,400 tokens. The encoder reported 1.74 GB of pinned host memory.

| Requested KV pool in GB | Reported pool in GB | Before in MiB | Sampled peak in MiB | After shutdown in MiB | Peak minus before in GiB |
|---|---|---:|---:|---:|---:|
| 0.75 | 0.74 | 3,326 | 18,592 | 3,352 | 14.91 |
| 0.40 | 0.33 | 3,329 | 17,679 | 2,873 | 14.01 |
| 0.40 | 0.33 | 2,880 | 17,602 | 2,877 | 14.38 |

The samples cover total device memory reported by `nvidia-smi` on a 24 GiB card. The desktop and other processes are included. Background usage changed during the second run, which prompted the repeat. Sampling can miss short peaks. All three total peaks exceeded 16 GiB. A laptop with a free discrete GPU may behave differently. Check available memory, paging, larger images and a full prompt on that device before enabling a profile.
