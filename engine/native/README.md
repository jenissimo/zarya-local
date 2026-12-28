# Glimmer on Windows with CUDA

This directory builds a single-model backend for Zarya. The build uses the
source checkout and its top-level LICENSE. No sibling QEngine checkout, model,
network connection or CUDA device is needed for compilation.

## Build

Install the x64 C++ tools for Visual Studio 2022 with a Windows SDK, CUDA
Toolkit 13.0, Python 3.11+, CMake 3.24+ and Ninja. Put CMake and Ninja on PATH.
The Python helper locates VS with `vswhere`. Run from the engine root, the
`engine/` directory of the combined checkout.

~~~powershell
python native/build.py
~~~

The default output is `native/.build/sm86_89/install/zarya_glimmer.dll`.
For a single architecture use `--arch 86` or `--arch 89`. The build directory
then ends in `sm86` or `sm89`. Set `--build` to choose another directory.
Use `--cuda` for an SDK outside `CUDA_PATH_V13_0`. If both the build path
and Windows TEMP contain spaces, choose a build path without spaces.

The install directory holds the DLL, import library, C headers, origin
inventory and license texts. The helper checks the installed notices, runs
two CPU tests, checks 28 required exports and prints the architecture list
and the SHA-256 of the resulting DLL. The digest identifies this build.
MSVC and nvcc can produce different bytes on a later build.

## Independent checks

Use a trusted [ggml build](ORIGINS.md) with GGML type 42 support for the
optional numerical comparison. Set the five environment variables in the
example to a header directory, the path to ggml-base.lib, a verified GSQ
file, and the two verified draft files. An import library also needs the
matching ggml-base.dll on PATH. The production DLL never links this reference.

~~~powershell
python native/build.py --arch 86 --ggml-include "$env:GGML_INCLUDE" --ggml-library "$env:GGML_LIBRARY" --model "$env:IQ3_XXS" --draft "$env:L3" --draft "$env:Q4_K"
~~~

This checks the target layout, host packing and every selector row of
each draft on CPU. Run the following separately on a free sm_86 GPU
to exercise the compiled kernels with real GGUF payloads.

~~~powershell
& native/.build/sm86/gsq_product.exe "$env:IQ3_XXS"
~~~

The [product interface](src/models/glimmer/kernels/gsq.h) separates packing,
row norms and matrix products. The device test compares permutations,
mixed output formats, guard ranges and CUDA graph replay to an independent
reference. Results are recorded in [RESULTS.md](RESULTS.md).

## Interface and flags

Use the Zarya native session for verified deployment. The low-level DLL
expects its caller to authenticate the target weights and validate token
and slot bounds. Calls for a session belong to one host thread.

- [ze_glimmer.h](server/ze_glimmer.h) extends the QEngine API. `ze_abi()`
  returns 1. `ze_cuda_archs()` returns the comma-separated compiled targets.
  Both queries work before the model is loaded. Treat optional declarations
  in [qe_capi.h](server/qe_capi.h) as capabilities to probe individually.
- The regular model directory selects packed INT4 and provides Glimmer
  metadata. `GLIMMER_GSQ` selects a verified IQ3_S or IQ3_XXS target.
  GSQ uses one GPU. The tower for vision also requires the Meta vision assets.
- `GLIMMER_DRAFTER=off` disables drafting. To use the whole DFlash2 helper
  from an L3 or Q4_K GGUF, set `GLIMMER_DRAFT_FULL_GGUF`, leave drafting enabled
  and clear `GLIMMER_DRAFT_FFN_GGUF` and `GLIMMER_ORDER`. A fallback with
  drafting disabled must clear both draft GGUF variables. Query
  `glimmer_has_drafter`, `glimmer_gsq_variant` and `qe_max_context` after start.
- `GLIMMER_W2=2` is a low-level experiment for a one-device packed checkpoint
  with eligible ternary gate/up matrices. It releases their W4 buffers.
  Do not combine it with GSQ or `GLIMMER_ORDER`. `qe_w2_storage` takes five
  unsigned 64-bit values for the layer mask, packed bytes, retained W4 bytes,
  released W4 bytes and mode. The return value is the number of eligible
  layers. Ordinary packed INT4 can have zero eligible layers.

The test and benchmark executables remain in the build directory. Source
provenance and the compilation dependencies are documented in [ORIGINS.md](ORIGINS.md).
