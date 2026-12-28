// Experimental DFlash GGUF for one card. Included after dgg_load.cuh.
// Both files have native Glimmer Q/K row order. Do not use the target's
// GGUF RoPE permutation or infer a screen basis from unrelated weights.
#pragma once
#include "full_draft_books.h"

namespace gl {
static void full_draft_load(Card& c, const DggFile& f, int slots) {
    static_assert(HID == 6656 && HD == 128 && TAPS == 5 && D_LAYERS == 5 && D_KP == 1664);
    static_assert(HEADS == 32 && D_KV == 8 && VOCAB == 202048 && D_RANK == 256);
    dgg_load(c, f);
    auto& d = c.d;
    auto* stage = d.gg_scratch ? static_cast<uint8_t*>(d.gg_scratch) : dev_alloc<uint8_t>(gsq::scratch_bytes);
    size_t payload = 0, bounds = 0, aux = 0, host = 0;
    int seen = 15;
    auto matrix = [&](const std::string& key, int n, int k, int part = 0, int parts = 1) {
        const auto& t = f.get(key);
        if (t.n != n || t.k != k * parts || n % 64 || (t.type != 11 && t.type != 12 && t.type != 14))
            throw std::runtime_error("DFlash GGUF: matrix shape/type " + key);
        const size_t bytes = gsq::packed_bytes(t.type, n, k);
        if (bytes * parts != t.nbytes || part < 0 || part >= parts)
            throw std::runtime_error("DFlash GGUF: matrix slice " + key);
        const size_t w = bytes / n;
        auto* out = dev_alloc<uint8_t>(bytes);
        auto* grid = dev_alloc<float>(n);
        const int batch = int(gsq::scratch_bytes / w / 64) * 64;
        if (!batch) throw std::runtime_error("DFlash GGUF: projection staging");
        for (int r = 0; r < n; r += batch) {
            const int rows = std::min(batch, n - r);
            const char* src = t.data + (size_t(r) * parts + part) * w;
            if (parts == 1)
                GL_CK(cudaMemcpyAsync(stage, src, rows * w, cudaMemcpyHostToDevice, c.s));
            else
                GL_CK(cudaMemcpy2DAsync(stage, w, src, w * parts, w, rows, cudaMemcpyHostToDevice, c.s));
            gsq::pack_device(t.type, rows, k, stage, nullptr, out + r * w, c.s);
        }
        gsq::Weight result{out, grid, t.type, n, k};
        gsq::measure(result, grid, c.s);
        payload += bytes;
        bounds += size_t(n) * sizeof(float);
        if (part == 0) ++seen;
        return result;
    };
    auto floats = [&](const std::string& key, int n, int k) {
        const auto& t = f.get(key);
        if (t.type != 0 || t.k != k || t.n != n || t.nbytes != size_t(k) * n * sizeof(float))
            throw std::runtime_error("DFlash GGUF: vector " + key);
        ++seen;
        std::vector<float> values(n * k);
        std::memcpy(values.data(), t.data, t.nbytes);
        return values;
    };
    auto norm = [&](const std::string& key, int k) {
        auto a = floats(key, 1, k);
        std::vector<float> b(k);
        for (int i = 0; i < k; ++i) b[k == HID ? f32_at(i) : i] = a[i];
        float* p = dev_alloc<float>(k);
        GL_CK(cudaMemcpy(p, b.data(), k * sizeof(float), cudaMemcpyHostToDevice));
        aux += k * sizeof(float);
        return p;
    };
    auto base = [&](const std::string& key) {
        auto a = floats(key, 4, HID);
        std::vector<uint16_t> b(a.size());
        for (size_t i = 0; i < b.size(); ++i) b[i] = full_draft::round_bf16(a[i]);
        bf16* p = dev_alloc<bf16>(b.size());
        GL_CK(cudaMemcpy(p, b.data(), b.size() * sizeof(bf16), cudaMemcpyHostToDevice));
        aux += b.size() * sizeof(bf16);
        return p;
    };
    auto book = [&](const std::string& key) {
        const auto& t = f.get(key);
        if (t.n != VOCAB || t.k != D_RANK || t.type != (f.low() ? 14 : 12))
            throw std::runtime_error("DFlash GGUF: selector " + key);
        auto* p = pin_alloc<uint16_t>(size_t(VOCAB) * D_RANK);
        full_draft::books(t.type, VOCAB, t.data, t.nbytes, p);
        ++seen;
        host += size_t(VOCAB) * D_RANK * sizeof(bf16);
        return reinterpret_cast<bf16*>(p);
    };
    // The five 6656-column slices start on GGML block boundaries.
    for (int i = 0; i < TAPS; ++i) d.full_fc[i] = matrix("fc.weight", HID, HID, i, TAPS);
    d.hidden_norm = norm("enc.output_norm.weight", HID);
    d.norm = norm("output_norm.weight", HID);
    for (int i = 0; i < D_LAYERS; ++i) {
        const auto prefix = "blk." + std::to_string(i) + ".";
        auto& L = d.layers[i];
        L.full_a = matrix(prefix + "attn_conv_proj.weight", D_KP, HID);
        L.full_m = matrix(prefix + "ffn_conv_proj.weight", D_KP, HID);
        L.full_q = matrix(prefix + "attn_q.weight", HEADS * HD, HID);
        L.full_k = matrix(prefix + "attn_k.weight", D_KV * HD, HID);
        L.full_v = matrix(prefix + "attn_v.weight", D_KV * HD, HID);
        L.full_o = matrix(prefix + "attn_output.weight", HID, HEADS * HD);
        L.in = norm(prefix + "attn_norm.weight", HID);
        L.post = norm(prefix + "ffn_norm.weight", HID);
        L.qn = norm(prefix + "attn_q_norm.weight", HD);
        L.kn = norm(prefix + "attn_k_norm.weight", HD);
        L.aconv = base(prefix + "attn_conv_base");
        L.mconv = base(prefix + "ffn_conv_base");
    }
    d.full_hidden = matrix("selector_hidden.weight", D_RANK, HID);
    GL_CK(cudaStreamSynchronize(c.s));
    if (!d.gg_scratch) dev_free(stage);
    d.books = {book("selector_predecessor.weight"), book("selector_successor.weight")};
    if (seen != 81) throw std::runtime_error("DFlash GGUF: incomplete model");

    const size_t R = D_ROWS;
    d.h = dev_alloc<float>(R * HID);
    d.x = dev_alloc<bf16>(R * HID);
    d.dyn = dev_alloc<bf16>(R * D_KP);
    d.y = dev_alloc<bf16>(R * HID);
    d.q8 = {dev_alloc<int8_t>(R * HID), dev_alloc<float>(R * HID / GRP + CHUNK_PAD), dev_alloc<float>(R), (int)R};
    d.hp = dev_alloc<bf16>(R * D_RANK);
    d.out = pin_alloc<Choices>(slots + D_BLOCKS);
    d.top = dev_alloc<float>(R * D_LISTS * CANDS);
    d.cand = dev_alloc<int>(R * D_LISTS * CANDS);
    d.screened = false;
    d.full = d.on = true;
    fprintf(stderr, "[glimmer] DFlash full GGUF %s: 81/81 tensors, no Meta drafter. "
                    "Beyond FFN: payload=%zu bounds=%zu auxiliary=%zu host_books=%zu. "
                    "Full head (no matching screen basis), native selector.\n",
            f.low() ? "L3" : "Q4_K", payload, bounds, aux, host);
}

static void full_project(Card& c, gsq::Weight w, const bf16* x, int n, bf16* out) {
    const gsq::Part p{w, out, nullptr, w.n};
    gsq::project(x, n, &p, 1, c.mixed ? c.mixed->scratch : c.d.gg_scratch, c.s);
}

static void full_qkv(Card& c, const DraftLayer& L, const bf16* x, int n, bool store) {
    const int q = store ? 0 : HEADS * HD, kv = D_KV * HD, stride = q + 2 * kv;
    const gsq::Part p[] = {{L.full_q, c.raw, nullptr, stride},
                           {L.full_k, c.raw + q, nullptr, stride},
                           {L.full_v, c.raw + q + kv, nullptr, stride}};
    gsq::project(x, n, p + int(store), store ? 2 : 3, c.mixed ? c.mixed->scratch : c.d.gg_scratch, c.s);
}

__global__ void __launch_bounds__(N_TH) full_tap(const bf16* tap, const int* sel, int n, int i, bf16* out) {
    for (int r = blockIdx.x; r < n; r += gridDim.x) {
        float v[16];
        ld16(tap + (size_t(sel[r]) * TAPS + i) * HID, v);
        st16(out + size_t(r) * HID, v);
    }
}

// Same sum and BF16 rounding as k_ctx_norm<TAPS>, but the GGUF K/V projections
// read BF16 rows, so the normalized features do not need INT8 quantization.
__global__ void __launch_bounds__(N_TH) full_norm(const bf16* y, int n, const float* w, bf16* out) {
    __shared__ float sm[N_TH / 32];
    float gain[16];
    ld16(w, gain);
    for (int row = blockIdx.x; row < n; row += gridDim.x) {
        float x[16] = {}, u[16], s = 0.f;
#pragma unroll 1
        for (int i = 0; i < TAPS; ++i) {
            ld16(y + (size_t(i) * D_CTX + row) * HID, u);
#pragma unroll
            for (int j = 0; j < 16; ++j) x[j] += u[j];
        }
#pragma unroll
        for (int j = 0; j < 16; ++j) {
            x[j] = __bfloat162float(__float2bfloat16(x[j]));
            s += x[j] * x[j];
        }
        const float v = rsqrtf(row_sum(s, sm) * (1.f / HID) + 1e-5f);
        __syncthreads();
#pragma unroll
        for (int j = 0; j < 16; ++j) x[j] *= v * gain[j];
        st16(out + size_t(row) * HID, x);
    }
}

static void full_features(Card& c, const int* sel, int n) {
    const int g = std::min(n, 2 * c.sms);
    for (int i = 0; i < TAPS; ++i) {
        full_tap<<<g, N_TH, 0, c.s>>>(c.tap, sel, n, i, c.y);
        full_project(c, c.d.full_fc[i], c.y, n, c.ffn + size_t(i) * D_CTX * HID);
    }
    full_norm<<<g, N_TH, 0, c.s>>>(c.ffn, n, c.d.hidden_norm, c.y);
}
} // namespace gl
