// Optional duplicate matrix. Consume exactly the codes and scales used by k_prefill.
#pragma once
namespace gl {
constexpr int W2_N = 2 * FFN, W2_K = HID, W2_G = W2_K / GRP;
constexpr int W2_BYTES = W2_N * W2_K / 4, W2_SCALES = W2_N * W2_G;
static_assert(W2_N == 39936 && W2_K == 6656 && W2_G == 26 && W2_BYTES % 256 == 0);

// Pair 16-row tiles. Source byte: gate | ((up ^ 8) << 4). The last field is signed.
__global__ void k_pack_w2(Mat m, uint8_t* out, uint16_t* scales, unsigned* invalid) {
    const int i = blockIdx.x * blockDim.x + threadIdx.x;
    constexpr int stride = W2_K * 8;
    const int start = i / stride * stride * 2 + i % stride;
    const auto src = reinterpret_cast<const uint8_t*>(m.w);
    const unsigned a = src[start], b = src[start + stride];
    const unsigned g0 = (a & 15) - 7, u0 = ((a >> 4) ^ 8) - 7;
    const unsigned g1 = (b & 15) - 7, u1 = ((b >> 4) ^ 8) - 7;
    bool bad = g0 > 2 || u0 > 2 || g1 > 2 || u1 > 2;
    out[i] = (uint8_t)(g0 | (u0 << 2) | (g1 << 4) | (((u1 - 1) & 3) << 6));
    if (i < W2_SCALES) {
        // Out [pair][group][8][4], in [tile][group][8][gate/up][scale/offset].
        const int r = i % 4, row = i / 4 % 8, group = i / 32 % W2_G, pair = i / (32 * W2_G);
        const int p = ((2 * pair + r / 2) * W2_G + group) * 32 + row * 4 + 2 * (r % 2);
        const auto sc = reinterpret_cast<const uint16_t*>(m.sc);
        const uint16_t s = sc[p], offset = sc[p + 1];
        bad |= offset != 0xc800u || (s & 0x7c00u) == 0x7c00u;
        scales[i] = s;
    }
    if (__syncthreads_or(bad) && threadIdx.x == 0) atomicOr(invalid, 1u);
}
}  // namespace gl
