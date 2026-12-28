# Native verification

Windows x64, MSVC 19.44, CUDA Toolkit 13.0.48, Release with Ninja.
The GPU measurements below used a single RTX 3090.

| Check | Observed |
|---|---|
| Separate sm_86, sm_89 builds and a combined build | Passed. `cuobjdump --list-elf` counted five device objects for each target in the combined DLL. |
| Installed ABI | 28 export checks passed. A C++ caller linked against the import library and read ABI 1 and targets 86,89. |
| CTest, model-free | GSQ and DFlash2 layout tests passed. MSVC emitted C4190 on an internal Win32 path helper from the compatibility layer. |
| IQ3_S and IQ3_XXS files, CPU | 57 checks passed. Each file contained the expected 731 tensors and 313 float32 gain vectors. Host packing and 12 invalid-input checks passed for each profile. |
| L3 and Q4_K files, CPU | Both hashes and 81-tensor layouts matched. For each file all 404,096 selector rows of 256 values matched the independent ggml conversion bit for bit after BF16 rounding. |
| IQ3_XXS matrix products, sm_86 | Passed all 13 quantization types and 31 pairs of type and matrix width. Input row counts ranged from 1 to 513. CUDA graphs were replayed at 16 and 129 rows. |

The independent CPU reference uses [ggml](ORIGINS.md) to unpack real weight
rows and accumulates dot products in FP64. The maximum absolute dot-product
error divided by the product of the input and weight norms was 0.00000930019
for type 42 (limit 0.0003) and 0.0000092424 for the remaining types (limit
0.00003). The product test covers sampled matrices and exactly representable
test activations. It does not measure end-to-end generation quality.

There was no physical Ada device in this run. Compilation and CPU checks
for sm_89 do not establish correctness, memory use or throughput on a laptop.
See the [build and test procedure](README.md) for a repeatable check.
