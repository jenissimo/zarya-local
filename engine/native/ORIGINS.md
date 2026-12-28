# Glimmer native code and notices

The Zarya Engine source distribution includes the component licenses below. The
Zarya contributions use Apache-2.0 under the top-level LICENSE. Keep that license,
LICENSE.QEngine, gsq_LICENSE.txt and this inventory with the native library.
The native installer copies them together and verifies their contents.

## Imported and adapted code

| Installed source | Origin | Changes |
|---|---|---|
| `src/common/`, `src/compat/win/`, `server/qe_capi.h` | [bpx03/QEngine 6c62e6d](https://github.com/bpx03/QEngine/tree/6c62e6df7fdcff2eb86e2636c5f5825da7a6deab), same paths, MIT, copyright 2026 Krzysztof Jagus | The dependency closure of Glimmer on Windows. Includes POSIX shims, tensor loading, steering and host memory helpers. |
| `src/models/glimmer/` except the additions below | [QEngine Glimmer](https://github.com/bpx03/QEngine/tree/6c62e6df7fdcff2eb86e2636c5f5825da7a6deab/src/models/glimmer), same paths and license | Includes CUDA, host sessions, page management, attention, vision, CLI, speculative decoding and the original embedded draft screening basis in `drafter_basis.inc`. Integrated experimental paths in `capi.cpp`, `engine.cu`, `engine.h`, `drafter.cuh`, `state.cuh`, `load.cuh`, `prefill_ranges.cuh` and `step.cuh`. The two `ze_*` ABI queries are Zarya additions. |
| `CMakeLists.txt` | QEngine root and Glimmer CMake files from the revision above, same license | New standalone build preserving MSVC compatibility flags and the optimization settings for each CUDA translation unit. Independent GSQ target and optional reference executable. |
| `src/models/glimmer/kernels/gsq.cu`, `gsq.h`, `gsq_pack.cuh`, `gsq_tile.cuh` | [niksan/Strata a6e7cc9](https://github.com/niksan/Strata/tree/a6e7cc9f18ddbe603a98cf0c8571d74232ab8854), MIT, copyright 2026 Niko1221 and the Strata contributors | The Glimmer GGUF products and tile layouts were adapted for device-side packing, CUDA graphs and variable batch sizes. Source paths and license are recorded in `src/models/glimmer/kernels/gsq_LICENSE.txt`. |
| `src/models/glimmer/kernels/gsq_grids.cuh` | [ggml-common.h 3cf0325](https://github.com/ggml-org/llama.cpp/blob/3cf03257f219afbe7334045ff7c6a06ac68c627d/ggml/src/ggml-common.h) through the Strata quantization header, MIT, copyright 2023–2026 The ggml authors | Reduced tables for mixed quantization. Both MIT grants are preserved in `gsq_LICENSE.txt`. |
| `src/models/glimmer/kernels/prefill_w2.cuh`, W2 launch code in `step.cuh` | QEngine `kernels/prefill_products.cuh` and `step.cuh`, same revision and MIT terms as above | Zarya adapted the tile shapes, integer reductions and memory pipeline for 2-bit codes. Added per-launch counters. |

The list of QEngine inputs and their original Git object IDs is in
`upstream.json`. Line endings in the source package use LF.

## Zarya integrations and model data

- The GSQ loader `load_gguf.h` and adapters `load_gsq.cuh`, `step_gsq.cuh`,
  `tests/glimmer_gguf_unit.cpp` and `tools/glimmer/gsq_product.cpp` originated in
  Zarya's local Glimmer fork. The expected tensor type layouts come from
  the [ISTA-DASLab tensor allocation tables](https://huggingface.co/ISTA-DASLab/Muse-Glimmer-1.5-30B-GSQ-RCO-GGUF/tree/910b6e20c9764098ef08b708df2e2be98a3c8394/tensor-allocation).
- The GGUF drafter uses Zarya's `yard/speed/round2/` integrations
  `dgg_file.h`, `dgg_load.cuh`, `dgg_sha.cpp`, `full_draft_books.h` and
  `full_draft_load.cuh`. The deployment profiles can use the
  [ARRANCORE LowVRAM-L3](https://huggingface.co/ARRANCORE/DFlash2-Muse-Glimmer-1.5-30B-LowVRAM/tree/203c933c7ae1b715a1f860ae493473481ebaf31e)
  or Q4_K artifact. The GGUF helper hashes match the two pinned revisions.
- The optional W2 path combines Zarya's `yard/speed/soviet/native.cu`,
  `round2/w2_pack.cuh` and `round2/w2_load.cuh` with
  `round3/compact.cuh` and `round3/dispatch.cuh`. The integrated source
  came from the local round-three compact build. The first two W2 headers
  appear under their integration names `kernels/load_w2.cuh` and `load_w2.cuh`.
- Downloaded model checkpoints, tokenizers, chat templates and steering vectors
  stay external. Their respective providers set their usage and redistribution
  terms. The native source tree contains no Tundra files.

## Dependencies for builds and tests

The build uses Windows SDK headers and libraries, the MSVC C++ standard library,
the NVIDIA CUDA Toolkit and a compatible driver. CMake links CUDA driver and
runtime libraries, device support, Windows PSAPI and BCrypt. The Windows
compatibility layer also uses DXGI and optionally reads management information
through NVML. The source package supplies no CUDA SDK, driver, MSVC runtime
installer or Windows SDK. The [CUDA Toolkit license](https://docs.nvidia.com/cuda/archive/13.0.0/eula/index.html)
and applicable toolchain terms must be considered before redistributing compiled artifacts.

The optional `gsq_product` verification executable and the reference configuration
of `draft_unit` link to a user-provided
[ggml-base from llama.cpp b13502](https://github.com/ggml-org/llama.cpp/tree/751851bfd6e0cb217eadcb5d086b5affc391db66/ggml)
for an independent CPU reference. These test executables and the reference library
are outside the CMake install set. The Glimmer DLL has no ggml runtime dependency.
