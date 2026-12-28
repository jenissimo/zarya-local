// Local W2 storage policy. Only the one-card target goes through this path.
// At most one gate/up layer is being converted at a time. Keep the FP32 grid.
#pragma once
namespace gl {
constexpr size_t COMPACT_BYTES = size_t(W2_BYTES) + size_t(W2_SCALES)*sizeof(uint16_t);
static_assert(COMPACT_BYTES == 68530176);
static void compact_layer(Card& c, Mat& m, int layer, size_t& packed_bytes) {
    if (!c.w2_compact || m.N != W2_N || m.K != W2_K || !m.w || !m.sc || !m.grid) return;
    if (!c.w2_hits) {
        c.w2_hits = dev_alloc<unsigned long long>(33);
        GL_CK(cudaMemsetAsync(c.w2_hits, 0, 33*sizeof(*c.w2_hits), c.s));
    }
    uint8_t* trial = dev_alloc<uint8_t>(COMPACT_BYTES);
    auto* scales = reinterpret_cast<uint16_t*>(trial + W2_BYTES);
    auto* invalid = dev_alloc<unsigned>(1);
    GL_CK(cudaMemsetAsync(invalid, 0, sizeof(*invalid), c.s));
    k_pack_w2<<<W2_BYTES / 256, 256, 0, c.s>>>(m, trial, scales, invalid);
    GL_CK(cudaGetLastError());
    unsigned bad = 1;
    GL_CK(cudaMemcpyAsync(&bad, invalid, sizeof(bad), cudaMemcpyDeviceToHost, c.s));
    GL_CK(cudaStreamSynchronize(c.s));
    dev_free(invalid);
    if (bad) {
        dev_free(trial);
        return; // untouched INT4 layer
    }
    const Mat prev = m;
    // One allocation owns both codes and scales. The two Mat descriptors alias it.
    c.w2[layer] = m = Mat{(const uint4*)trial, (const uint2*)scales, prev.grid, prev.N, prev.K};
    dev_free(const_cast<uint4*>(prev.w));
    dev_free(const_cast<uint2*>(prev.sc));
    c.w2_count++;
    packed_bytes -= COMPACT_BYTES;
}

int Engine::w2_storage(unsigned long long* out, int n) const {
    if (!out || n < 5) return -1;
    const Card& c = p->c;
    unsigned long long mask = 0, active = 0, dual = 0;
    for (int l=0; l<LAYERS; ++l) {
        if (!c.w2[l].w) continue;
        const Mat& m = c.layers.at(l).glu;
        if ((m.w == c.w2[l].w) != (m.sc == c.w2[l].sc) || m.grid != c.w2[l].grid)
            throw std::runtime_error("inconsistent W2 pointers");
        mask |= 1ull << l;
        active++;
        dual += m.w != c.w2[l].w;
    }
    if (active != c.w2_count || dual != (c.w2_compact ? 0 : active))
        throw std::runtime_error("inconsistent W2 storage");
    out[0] = mask; out[1] = active*COMPACT_BYTES; out[2] = dual*2*COMPACT_BYTES;
    out[3] = (active-dual)*2*COMPACT_BYTES;
    out[4] = c.w2_compact ? 2 : c.w2_hits ? 1 : 0;
    return int(active);
}
} // namespace gl
