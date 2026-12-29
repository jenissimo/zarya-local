# SPDX-License-Identifier: Apache-2.0
"""Three-dispatch TCQ2 projection for short sequences on Apple GPUs.

The STQ PAIR1 layout and constants are from Sushi (MIT, see THIRD_PARTY.md).
The word kernel preserves single-row arithmetic. The optional matrix kernel
accumulates floating-point products in a different order.
"""
from __future__ import annotations

from functools import cache

MAX_ROWS = 6
MATRIX_ROWS = 64


# Each lane owns positions i, i + 32, i + 64, i + 96 in a block. Complete
# the first five levels across lanes and the last two within registers.
_H128 = """
inline float4 ze_h128(float4 z, uint lane) {
    for (ushort stride = 1; stride < 32; stride *= 2) {
        float4 other = simd_shuffle_xor(z, stride);
        z = other + ((lane & stride) ? -z : z);
    }
    float2 low  = float2(z.x + z.y, z.x - z.y);
    float2 high = float2(z.z + z.w, z.z - z.w);
    return float4(low + high, low - high) * 0.08838834764831845f;
}
"""

_INPUT = """
    const uint lane = thread_index_in_simdgroup;
    const uint base = threadgroup_position_in_grid.x * 128;
    const uint row = threadgroup_position_in_grid.y * WIDTH;
    float4 z;
    for (uint p = 0; p < 4; ++p) {
        uint i = base + lane + p * 32;
        z[p] = float(values[row + i]) * float(scale[i]);
    }
    z = ze_h128(z, lane);
    // Pack each PAIR1 quartet (r, r+1, r+8, r+9) contiguously.
    const uint packed = (lane & 17u) | ((lane & 6u) << 1) | ((lane & 8u) >> 2);
    for (uint p = 0; p < 4; ++p) {
        const uint i = base + packed + 32 * p;
        if (TILES == 0) {
            ordered[row + i] = z[p];
        } else {
            // Transpose as part of the Hadamard pass. Each contiguous
            // 8x8 fragment is consumed in 32 adjacent float2 loads.
            const uint frag = ((i & 4u) << 1) | ((i & 8u) >> 1) | (i & 3u);
            const uint r = threadgroup_position_in_grid.y;
            const uint at = (i / 16 * TILES * 16 + frag) * 8;
            ordered[at + (r / 8) * 128 + r % 8] = z[p];
            if (r + 1 == threadgroups_per_grid.y) {
                for (uint t = r + 1; t < TILES * 8; ++t)
                    ordered[at + (t / 8) * 128 + t % 8] = 0;
            }
        }
    }
"""

# One SIMD group takes a contiguous 128-byte load for all 32 outputs.
# Each lane owns a whole word. Its first four sliding 16-bit windows need
# the preceding word, wrapping at each of two independent 16-word rings.
_GEMV = """
    const uint lane = thread_index_in_simdgroup;
    const uint tile = threadgroup_position_in_grid.x;
    const uint part = thread_position_in_grid.y;
    const uint start = part * (IT / PARTS);
    const ushort prev = ushort((lane & 16u) | ((lane + 15u) & 15u));
    float2 acc[ROWS][2];
    for (uint j = 0; j < ROWS; ++j) {
        acc[j][0] = 0;
        acc[j][1] = 0;
    }
    for (uint k = start; k < start + IT / PARTS; ++k) {
        const uint word = code[(tile * IT + k) * 32 + lane];
        const uint carry = simd_shuffle(word, prev);
        const uint at = k * 16 + (lane & 1u) * 8;
        #pragma clang loop unroll(full)
        for (uint h = 0; h < 2; ++h) {
            const uint state = h ? word : (carry << 16) | (word >> 16);
            const uint4 bits = uint4(state) >> uint4(12, 8, 4, 0);
            const uint4 prod = (bits & 65535u) * 0x3B22BE15u;
            const uint4 left = prod & 0x8ED78C13u;
            const uint4 right = ((prod << 3u) | (prod >> 29u)) & 0x8ECE8C03u;
            const half4 a = as_type<half4>(uint2(left.x, right.x));
            const half4 b = as_type<half4>(uint2(left.y, right.y));
            const half4 c = as_type<half4>(uint2(left.z, right.z));
            const half4 d = as_type<half4>(uint2(left.w, right.w));
            const float4 w0 = float4(float2(a.xz + a.yw), float2(b.xz + b.yw));
            const float4 w1 = float4(float2(c.xz + c.yw), float2(d.xz + d.yw));
            #pragma clang loop unroll(full)
            for (uint j = 0; j < ROWS; ++j) {
                const uint r = j * IT * 16 + at + h * 4;
                const float4 x = float4(ordered[r], ordered[r+1], ordered[r+2], ordered[r+3]);
                acc[j][h] += float2(dot(x, w0), dot(x, w1));
            }
        }
    }
    // For wide verification, all 16 SIMD groups in this threadgroup own
    // the same 32 columns. Keep up to 16 * 6 * 32 floats (12 KiB) local.
    threadgroup float scratch[LOCAL == 1 ? 1 : PARTS * ROWS * 32];
    const uint col = (lane & 16u) + ((lane >> 1) & 7u);
    for (uint j = 0; j < ROWS; ++j) {
        float2 sums = acc[j][0] + acc[j][1];
        sums += simd_shuffle_xor(sums, 1);
        if (LOCAL == 1) {
            if ((lane & 1u) == 0) {
                const uint dst = (part * ROWS + j) * OUT + tile * 32 + col;
                partials[dst] = sums.x * 4096.0f;
                partials[dst + 8] = sums.y * 4096.0f;
            }
        } else {
            const uint dst = (part * ROWS + j) * 32 + col + (lane & 1u) * 8;
            scratch[dst] = ((lane & 1u) ? sums.y : sums.x) * 4096.0f;
        }
    }
    if (LOCAL > 1) {
        threadgroup_barrier(mem_flags::mem_threadgroup);
        // One SIMD group per row. Match the single-row summation order.
        if (part < ROWS) {
            float total = 0;
            #pragma clang loop unroll(full)
            for (uint i = 0; i < PARTS; ++i)
                total += scratch[(i * ROWS + part) * 32 + lane];
            partials[part * OUT + tile * 32 + lane] = total;
        }
    }
"""

_OUTPUT = """
    const uint lane = thread_index_in_simdgroup;
    const uint base = threadgroup_position_in_grid.x * 128 + lane;
    const uint row = threadgroup_position_in_grid.y * OUT;
    float4 sums = 0;
    for (uint part = 0; part < PARTS; ++part) {
        uint i = part * ROWS * OUT + row + base;
        sums += float4(partials[i], partials[i+32], partials[i+64], partials[i+96]);
    }
    sums = ze_h128(sums, lane);
    for (uint p = 0; p < 4; ++p) {
        uint i = base + p * 32;
        result[row + i] = T(sums[p] * float(scale[i]));
    }
"""


# FP32 8x8 matrix products for an eight-row speculative block or a
# prefill chunk. The thread layout here is specific to Apple GPUs.
_MATRIX = """
    const uint lane = thread_index_in_simdgroup;
    const uint tile = threadgroup_position_in_grid.x * 2 + simdgroup_index_in_threadgroup;
    const uint part = threadgroup_position_in_grid.y;
    const uint first = threadgroup_position_in_grid.z * BLOCKS;
    const uint start = part * (IT / PARTS);

    // Each lane owns two adjacent entries at (m, n:n+2) of an 8x8 tile.
    const uint m = (lane >> 4) * 4 + ((lane >> 1) & 3u);
    const uint n = ((lane >> 3) & 1u) * 4 + (lane & 1u) * 2;
    const uint wordoff = m * 2 + n / 4;
    const uint shift = (lane & 1u) ? 0u : 4u;
    simdgroup_float8x8 acc0[RINGS][BLOCKS], acc1[RINGS][BLOCKS];
    for (uint g = 0; g < RINGS; ++g) {
        for (uint j = 0; j < BLOCKS; ++j) {
            acc0[g][j] = make_filled_simdgroup_matrix<float, 8, 8>(0.f);
            acc1[g][j] = make_filled_simdgroup_matrix<float, 8, 8>(0.f);
        }
    }
    for (uint k = start; k < start + IT / PARTS; ++k) {
        // Each PAIR1 ring has 16 channels. Share the input fragments
        // between adjacent rings without changing the reduction order.
        #pragma clang loop unroll(full)
        for (uint g = 0; g < RINGS; ++g) {
            const uint ring = tile * RINGS + g;
            const uint at = (ring / 2 * IT + k) * 32 + (ring & 1u) * 16;
            const uint word = code[at + wordoff];
            const uint carry = code[at + ((wordoff + 15u) & 15u)];
            #pragma clang loop unroll(full)
            for (uint h = 0; h < 2; ++h) {
                const uint state = h ? word : (carry << 16) | (word >> 16);
                const uint window = state >> shift;
                const uint2 prod = (uint2(window >> 8, window) & 65535u) * 0x3B22BE15u;
                const uint2 left = prod & 0x8ED78C13u;
                const uint2 right = ((prod << 3u) | (prod >> 29u)) & 0x8ECE8C03u;
                const half4 a = as_type<half4>(uint2(left.x, right.x));
                const half4 b = as_type<half4>(uint2(left.y, right.y));
                const float2 wa = float2(a.xz + a.yw), wb = float2(b.xz + b.yw);
                simdgroup_float8x8 a0, a1;
                a0.thread_elements()[0] = wa.x;
                a0.thread_elements()[1] = wa.y;
                a1.thread_elements()[0] = wb.x;
                a1.thread_elements()[1] = wb.y;
                #pragma clang loop unroll(full)
                for (uint j = 0; j < BLOCKS; ++j) {
                    const uint offset = (k * TILES + first + j) * 128 + h * 64 + m * 8 + n;
                    const float2 pair = *reinterpret_cast<const device float2 *>(ordered + offset);
                    simdgroup_float8x8 x;
                    x.thread_elements()[0] = pair.x;
                    x.thread_elements()[1] = pair.y;
                    simdgroup_multiply_accumulate(acc0[g][j], a0, x, acc0[g][j]);
                    simdgroup_multiply_accumulate(acc1[g][j], a1, x, acc1[g][j]);
                }
            }
        }
    }
    for (uint g = 0; g < RINGS; ++g) {
        for (uint j = 0; j < BLOCKS; ++j) {
            for (uint v = 0; v < 2; ++v) {
                const uint r = (first + j) * 8 + n + v;
                const uint dst = (part * TILES * 8 + r) * OUT + (tile * RINGS + g) * 16 + m;
                partials[dst] = acc0[g][j].thread_elements()[v] * 4096.f;
                partials[dst + 8] = acc1[g][j].thread_elements()[v] * 4096.f;
            }
        }
    }
"""


@cache
def _matrix_kernel():
    import mlx.core as mx
    return mx.fast.metal_kernel(
        name="ze_tcq2_matrix", input_names=["code", "ordered"], output_names=["partials"],
        source=_MATRIX, header="#include <metal_simdgroup_matrix>\n",
    )


@cache
def _kernels():
    import mlx.core as mx
    kernel = mx.fast.metal_kernel
    return (
        kernel(name="ze_tcq2_pack", input_names=["values", "scale"],
               output_names=["ordered"], source=_INPUT, header=_H128),
        kernel(name="ze_tcq2_word", input_names=["code", "ordered"],
               output_names=["partials"], source=_GEMV),
        kernel(name="ze_tcq2_finish", input_names=["partials", "scale"],
               output_names=["result"], source=_OUTPUT, header=_H128),
    )


def project(mx, x, code, suh, svh, *, matrix=False):
    """Share decoded weights across one to six short rows or an 8–64 row matrix."""
    groups, it, pairs, words = code.shape
    width, out = it * 16, groups * 32
    if (it <= 0 or groups <= 0 or (pairs, words) != (2, 16) or it % 16 or out % 128
            or x.shape[-1] != width or code.dtype != mx.uint32
            or suh.shape != (width,) or svh.shape != (out,)):
        raise ValueError("Unexpected TCQ2 projection layout")
    rows = x.size // width
    if matrix:
        if not 8 <= rows <= MATRIX_ROWS:
            raise ValueError(f"TCQ2 matrix projection requires 8 to {MATRIX_ROWS} input rows")
    elif not 1 <= rows <= MAX_ROWS:
        raise ValueError(f"TCQ2 short projection requires 1 to {MAX_ROWS} input rows")

    pack, gemv, finish = _kernels()
    # Round the temporary arrays only. Never pad KV, attention or the head.
    stripes = 2 if matrix and rows > 32 else 1
    blocks = (rows + stripes * 8 - 1) // (stripes * 8) if matrix else 0
    tiles = stripes * blocks
    padded = tiles * 8 if matrix else rows
    shape = [("ROWS", padded), ("OUT", out)]
    if matrix:
        gemv = _matrix_kernel()
        parts = 4 if out >= 4096 else 16
        # With one 8-row fragment there are enough registers to reuse
        # each load across 64 output channels. Keep narrow K/V parallel.
        rings = (4 if rows == 8 else 2) if out >= 4096 else 1
        local_parts = 1
        template = [("OUT", out), ("TILES", tiles), ("BLOCKS", blocks), ("RINGS", rings)]
        threads = out * 2 // rings
    else:
        # Independent splits for one row and the narrow K/V projections.
        parts = 16
        local_parts = parts if rows > 1 and out >= 4096 else 1
        template = [*shape, ("LOCAL", local_parts)]
        threads = out
    planes = parts // local_parts
    ordered = pack(
        inputs=[x, suh], template=[("WIDTH", width), ("TILES", tiles)],
        grid=(width // 4, rows, 1), threadgroup=(32, 1, 1),
        output_shapes=[(padded, width)], output_dtypes=[mx.float32],
    )[0]
    partials = gemv(
        inputs=[code, ordered], template=[*template, ("PARTS", parts), ("IT", it)],
        grid=(threads, parts, stripes), threadgroup=(64 if matrix else 32, local_parts, 1),
        output_shapes=[(planes, padded, out)], output_dtypes=[mx.float32],
    )[0]
    return finish(
        inputs=[partials, svh], template=[*shape, ("PARTS", planes), ("T", x.dtype)],
        grid=(out // 4, rows, 1), threadgroup=(32, 1, 1),
        output_shapes=[(*x.shape[:-1], out)], output_dtypes=[x.dtype],
    )[0]
