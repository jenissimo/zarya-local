// Adapted from niksan/Strata a6e7cc9f under MIT, see gsq_LICENSE.txt.
#pragma once
#include <cuda_bf16.h>
#include <cuda_runtime_api.h>
#include <cstddef>
#include <cstdint>

namespace gl::gsq {

// A packed, row-major logical matrix [n,k]. The layout groups 16 rows at
// a time. A slice at a 64-row boundary can participate in a joint launch.
struct Weight {
    const uint8_t* codes;
    const float* norm;       // n power-of-two row bounds, populated by measure
    int type, n, k;          // GGML type, output columns, input columns
};
struct Part {
    Weight w;
    __nv_bfloat16* out;      // exactly one of out or raw, at the first column
    float* raw;              // before logit scaling and capping
    int stride;              // elements per output row
};

// Call once on the active device before measuring weights or capturing a graph.
void init(cudaStream_t stream);
size_t packed_bytes(int type, int n, int k);
// src holds contiguous GGUF payload bytes. dst has the same size and must be
// disjoint. Both accept a permutation order[destination row] = source row or
// nullptr. pack uses host pointers. pack_device uses device pointers throughout.
void pack(int type, int n, int k, const uint8_t* src, const int* order, uint8_t* dst);
void pack_device(int type, int n, int k, const uint8_t* src, const int* order,
                 uint8_t* dst, cudaStream_t stream);
void measure(const Weight& w, float* norm, cudaStream_t stream);

// One input x[rows,k] and up to ten outputs. parts is read on the host. All
// buffers are device pointers. Each output must have n divisible by 64. k is
// divisible by 256. Provide one 256-byte-aligned scratch area per active stream.
inline constexpr size_t scratch_bytes = 16u << 20;
void project(const __nv_bfloat16* x, int rows, const Part* parts, int count,
             void* scratch, cudaStream_t stream);

} // namespace gl::gsq
