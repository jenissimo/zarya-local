# SPDX-License-Identifier: Apache-2.0
"""Three-dispatch TCQ2 projection for short sequences on Apple GPUs.

The STQ PAIR1 layout and constants are from Sushi (MIT, see THIRD_PARTY.md).
All rows in a verification block use the same accumulation order as one row.
"""
from __future__ import annotations

from functools import cache

MAX_ROWS = 6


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
    for (uint p = 0; p < 4; ++p)
        ordered[row + base + packed + 32 * p] = z[p];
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


def project(mx, x, code, suh, svh):
    """Compute one to six rows, sharing decoded weights across all rows."""
    groups, it, pairs, words = code.shape
    width, out = it * 16, groups * 32
    if (it <= 0 or groups <= 0 or (pairs, words) != (2, 16) or it % 16 or out % 128
            or x.shape[-1] != width or code.dtype != mx.uint32
            or suh.shape != (width,) or svh.shape != (out,)):
        raise ValueError("Unexpected TCQ2 projection layout")
    rows = x.size // width
    if not 1 <= rows <= MAX_ROWS:
        raise ValueError(f"TCQ2 short projection requires 1 to {MAX_ROWS} input rows")

    pack, gemv, finish = _kernels()
    parts = 16
    # Keep independent splits for one row and the narrow K/V projections.
    # At 256 outputs, grouping by tile would leave only eight threadgroups.
    local_parts = parts if rows > 1 and out >= 4096 else 1
    planes = parts // local_parts
    shape = [("ROWS", rows), ("OUT", out)]
    ordered = pack(
        inputs=[x, suh], template=[("WIDTH", width)],
        grid=(width // 4, rows, 1), threadgroup=(32, 1, 1),
        output_shapes=[(rows, width)], output_dtypes=[mx.float32],
    )[0]
    partials = gemv(
        inputs=[code, ordered], template=[*shape, ("PARTS", parts), ("LOCAL", local_parts), ("IT", it)],
        grid=(out, parts, 1), threadgroup=(32, local_parts, 1),
        output_shapes=[(planes, rows, out)], output_dtypes=[mx.float32],
    )[0]
    return finish(
        inputs=[partials, svh], template=[*shape, ("PARTS", planes), ("T", x.dtype)],
        grid=(out // 4, rows, 1), threadgroup=(32, 1, 1),
        output_shapes=[(*x.shape[:-1], out)], output_dtypes=[x.dtype],
    )[0]
