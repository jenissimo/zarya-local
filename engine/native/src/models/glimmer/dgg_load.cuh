// Private one-card DFlash FFN path. Included by engine.cu after step.cuh.
#pragma once
#include "dgg_file.h"
namespace gl {

static void dgg_load(Card& c, const DggFile& f) {
    Drafter& d = c.d;
    if (!c.mixed) gsq::init(c.s);
    const size_t staging = gsq::scratch_bytes;
    auto* stage = dev_alloc<uint8_t>(staging);
    size_t payload = 0, bounds = 0, baseline = 0, workspace = 0;
    int count = 0;
    auto matrix = [&](const std::string& name) {
        const auto& t = f.get(name);
        const size_t bytes = gsq::packed_bytes(t.type, t.n, t.k);
        if (bytes != t.nbytes || t.n % 64) throw std::runtime_error("DFlash GGUF bad shape " + name);
        const size_t width = bytes / t.n;
        auto* out = dev_alloc<uint8_t>(bytes);
        auto* norm = dev_alloc<float>(t.n);
        const int batch = int(staging / width / 64) * 64;
        if (!batch) throw std::runtime_error("DFlash GGUF staging buffer");
        for (int i = 0; i < t.n; i += batch) {
            const int n = std::min(batch, t.n - i);
            GL_CK(cudaMemcpyAsync(stage, t.data + width * i, width * n, cudaMemcpyHostToDevice, c.s));
            gsq::pack_device(t.type, n, t.k, stage, nullptr, out + width * i, c.s);
        }
        gsq::Weight w{out, norm, t.type, t.n, t.k};
        gsq::measure(w, norm, c.s);
        payload += bytes;
        bounds += size_t(t.n) * sizeof(float);
        baseline += size_t(t.n) * (t.k / 2 + t.k / GRP * 4 + sizeof(float));
        ++count;
        return w;
    };
    for (int l = 0; l < D_LAYERS; ++l) {
        DraftLayer& y = d.layers[l];
        const std::string prefix = "blk." + std::to_string(l) + ".ffn_";
        y.gg_gate = matrix(prefix + "gate.weight");
        y.gg_up = matrix(prefix + "up.weight");
        y.gg_down = matrix(prefix + "down.weight");
    }
    GL_CK(cudaStreamSynchronize(c.s)); // the mapping is released on return
    if (c.mixed) dev_free(stage);       // share the target workspace on the same stream
    else {
        d.gg_scratch = stage;
        d.gg_aux = dev_alloc<bf16>(size_t(D_ROWS) * FFN);
        workspace = staging + size_t(D_ROWS) * FFN * sizeof(bf16);
    }
    d.dgg = true;
    fprintf(stderr, "[glimmer] DFlash GGUF FFN %s: %d matrices, payload=%zu bounds=%zu workspace=%zu "
                    "replaced_INT4=%zu delta_saved=%lld bytes; screen=off (changed drafter)\n",
            f.low() ? "L3" : "Q4_K", count, payload, bounds, workspace, baseline,
            (long long)baseline - (long long)(payload + bounds + workspace));
}

// Same dynamic convolution as k_conv_in but keep its result in BF16. The
// preceding k_sub_in has finished reading d.y before we use it as temporary.
__global__ void __launch_bounds__(N_TH) dgg_conv(const bf16* x, const bf16* dyn,
        const bf16* base, int T, int B, bf16* out) {
    for (int row = blockIdx.x; row < T; row += gridDim.x) {
        float v[16];
        conv16(x, row, B, dyn, 0, base, v);
        st16(out + size_t(row) * HID, v);
    }
}

static void dgg_ffn(Card& c, const DraftLayer& L, int T, int B, int g) {
    Drafter& d = c.d;
    void* scratch = c.mixed ? c.mixed->scratch : d.gg_scratch;
    bf16* up = c.mixed ? c.mixed->up : d.gg_aux;
    dgg_conv<<<g, N_TH, 0, c.s>>>(d.x, d.dyn, L.mconv, T, B, d.y);
    const gsq::Part pair[] = {{L.gg_gate, c.ffn, nullptr, FFN}, {L.gg_up, up, nullptr, FFN}};
    gsq::project(d.y, T, pair, 2, scratch, c.s);
    k_gsq_swiglu<<<std::min(8 * c.sms, (T * FFN + 255) / 256), 256, 0, c.s>>>(c.ffn, up, T * FFN);
    const gsq::Part down{L.gg_down, d.y, nullptr, HID};
    gsq::project(c.ffn, T, &down, 1, scratch, c.s);
}
} // namespace gl
