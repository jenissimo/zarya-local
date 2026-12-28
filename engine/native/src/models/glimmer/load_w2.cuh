#pragma once
namespace gl {
static void prepare_w2(Card& c) {
    const char* flag = getenv("GLIMMER_W2");
    if (!flag || strcmp(flag, "1") || c.several || c.mixed || !c.whole || c.layers.size() != LAYERS) return;
    constexpr size_t bytes = W2_BYTES + sizeof(uint16_t) * W2_SCALES;
    c.w2_hits = dev_alloc<unsigned long long>(33);
    GL_CK(cudaMemsetAsync(c.w2_hits, 0, 33 * sizeof(*c.w2_hits), c.s));
    unsigned* invalid = dev_alloc<unsigned>(1);
    uint8_t* trial = nullptr;
    int checked = 0;
    for (int l = 0; l < LAYERS; ++l) {
        const Mat m = c.layers[l].glu;
        if (m.N != W2_N || m.K != W2_K || !m.w || !m.sc || !m.grid) continue;
        if (!trial) {
            size_t available, total;
            GL_CK(cudaMemGetInfo(&available, &total));
            if (available < bytes + (size_t(1) << 30)) break;
            const auto err = cudaMalloc(&trial, bytes);
            if (err == cudaErrorMemoryAllocation) { cudaGetLastError(); break; }
            GL_CK(err);
            keep(&Memory::dev, trial);
        }
        auto* scales = reinterpret_cast<uint16_t*>(trial + W2_BYTES);
        GL_CK(cudaMemsetAsync(invalid, 0, sizeof(*invalid), c.s));
        k_pack_w2<<<W2_BYTES / 256, 256, 0, c.s>>>(m, trial, scales, invalid);
        GL_CK(cudaGetLastError());
        unsigned bad = 1;
        GL_CK(cudaMemcpyAsync(&bad, invalid, sizeof(bad), cudaMemcpyDeviceToHost, c.s));
        GL_CK(cudaStreamSynchronize(c.s));
        ++checked;
        if (bad) continue;   // recycle the rejected buffer, keep dispatch on W4
        c.w2[l] = Mat{(const uint4*)trial, (const uint2*)scales, m.grid, m.N, m.K};
        ++c.w2_count;
        trial = nullptr;
    }
    if (trial) dev_free(trial);
    dev_free(invalid);
    fprintf(stderr, "[glimmer-w2] checked=%d/%d accepted=%d bytes=%zu layers=", checked, LAYERS, c.w2_count, bytes * c.w2_count);
    for (int l = 0; l < LAYERS; ++l) if (c.w2[l].w) fprintf(stderr, " %d", l);
    fprintf(stderr, "\n");
}

int Engine::w2_stats(unsigned long long* counts, int n) const {
    if (!counts || n < 33) return -1;
    const Card& c = p->c;
    if (!c.w2_hits) std::fill_n(counts, 33, 0ull);
    else {
        GL_CK(cudaMemcpyAsync(counts, c.w2_hits, 33 * sizeof(*counts), cudaMemcpyDeviceToHost, c.s));
        GL_CK(cudaStreamSynchronize(c.s));
    }
    return c.w2_count;
}
}  // namespace gl
