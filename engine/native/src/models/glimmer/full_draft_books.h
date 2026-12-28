// Host-side conversion only. DFlash2's selector reads BF16 books on pinned host memory.
// Each of the two pinned models has exactly one GGML block per token row.
#pragma once
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <stdexcept>

namespace gl::full_draft {
inline float half_at(const uint8_t* p) {
    const unsigned w = unsigned(p[0]) + (unsigned(p[1]) << 8);
    const unsigned e = (w >> 10) & 31, m = w & 1023;
    if (e == 31) throw std::runtime_error("DFlash GGUF: nonfinite book scale");
    const float f = e ? std::ldexp(float(1024 + m), int(e) - 25) : float(m) * 0x1p-24f;
    return (w & 0x8000) ? -f : f;
}

inline uint16_t round_bf16(float v) {
    uint32_t bits;
    std::memcpy(&bits, &v, sizeof(bits));
    if ((bits & 0x7f800000u) == 0x7f800000u)
        throw std::runtime_error("DFlash GGUF: nonfinite scalar");
    return uint16_t((bits + 0x7fffu + ((bits >> 16) & 1)) >> 16);
}

inline void books(int type, size_t rows, const void* data, size_t bytes, uint16_t* out) {
    const size_t stride = type == 12 ? 144 : type == 14 ? 210 : 0;
    if (!stride || !rows || rows > 202048 || !out || !data || bytes != rows * stride)
        throw std::runtime_error("DFlash GGUF: invalid selector table");
    auto* block = static_cast<const uint8_t*>(data);
    for (size_t row = 0; row < rows; ++row, block += stride) {
        if (type == 14) {
            const float scale = half_at(block + 208);
            for (int i = 0; i != 256; ++i) {
                const int lo = block[(i >> 7) * 64 + (i & 63)] >> (i & 64 ? 4 : 0);
                const int high = block[128 + (i >> 7) * 32 + (i & 31)] >> ((i >> 5 & 3) * 2);
                const int code = (lo & 15) + 16 * (high & 3) - 32;
                const int s = int(int8_t(block[192 + (i >> 4)]));
                *out++ = round_bf16(scale * s * code);
            }
        } else {
            const float factor = half_at(block), minimum = half_at(block + 2);
            for (int sub = 0; sub < 8; ++sub) {
                const int a = block[4 + (sub & 3)], b = block[8 + (sub & 3)], extra = block[12 + (sub & 3)];
                const int sc = sub < 4 ? a & 63 : (a >> 6) * 16 + (extra & 15);
                const int mn = sub < 4 ? b & 63 : (b >> 6) * 16 + (extra >> 4);
                for (int j = 0; j < 32; ++j) {
                    const int q = (block[16 + (sub >> 1) * 32 + j] >> (4 * (sub & 1))) & 15;
                    *out++ = round_bf16(factor * sc * q - minimum * mn);
                }
            }
        }
    }
}
} // namespace gl::full_draft
