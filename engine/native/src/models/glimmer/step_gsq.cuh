// Included by step.cuh in namespace gl. The GSQ target consumes BF16 rows.
// Attention, position/KV tables, residual layout and steering stay in QEngine.
#pragma once

DI void gsq_norm(float (&x)[16], const float* gain, int row, bf16* out, float* amax, float* sm) {
    float g[16], sum = 0.f;
    ld16(gain, g);
#pragma unroll
    for (int i = 0; i < 16; ++i) sum += x[i] * x[i];
    const float all = row_sum(sum, sm);
    const float inv = rsqrtf(all * (1.f / HID) + 1e-5f);
    __syncthreads();
#pragma unroll
    for (int i = 0; i < 16; ++i) x[i] = x[i] * inv * g[i];
    st16(out + size_t(row) * HID, x);
    // The sampler consults the final marker to reject nonfinite residuals.
    if (threadIdx.x == 0) amax[row] = not_finite(all) ? __uint_as_float(0x7fc00000u) : 1.f;
}

template <bool DRAFT> __global__ void __launch_bounds__(N_TH)
k_gsq_embed(const bf16* table, EmbedTable e, const int* ids, int rows, const float* gain,
            float* h, bf16* out, Int8Rows q) {
    __shared__ float sm[N_TH / 32];
    for (int row = blockIdx.x; row < rows; row += gridDim.x) {
        int id = ids[row];
        float x[16];
        if (id >= IMG_TOKEN) {
            int i = id - IMG_TOKEN;
            ld16(static_cast<const bf16*>((*e.slabs)[i / IMG_SLAB]) + size_t(i % IMG_SLAB) * HID, x);
        } else {
            ld16(table + size_t(id) * HID, x);
            if (e.norm) {
                float sum = 0.f;
#pragma unroll
                for (int i = 0; i < 16; ++i) sum += x[i] * x[i];
                const float inv = rsqrtf(row_sum(sum, sm) * (1.f / HID) + 1e-5f);
#pragma unroll
                for (int i = 0; i < 16; ++i) x[i] *= inv;
            }
        }
        __syncthreads();
        st16(h + size_t(row) * HID, x);
        if constexpr (DRAFT) {
            float g[16];
            ld16(gain, g);
            norm_row(x, g, q, row, sm);
        } else gsq_norm(x, gain, row, out, q.amax, sm);
        __syncthreads();
    }
}

// A selected row updates its original position in the residual, but the next
// normalized matrix is dense. A selection without a post product only gathers.
__global__ void __launch_bounds__(N_TH)
k_gsq_residual(const bf16* y, float* h, const int* sel, int rows, const float* post, const float* pre,
               bf16* out, float* amax, Steer steer, int layer) {
    __shared__ float sm[N_TH / 32];
    float w[16];
    if (post) ld16(post, w);
    for (int row = blockIdx.x; row < rows; row += gridDim.x) {
        float* hr = h + size_t(sel ? sel[row] : row) * HID;
        float x[16];
        ld16(hr, x);
        if (post) {
            const auto* p = reinterpret_cast<const uint4*>(y + size_t(row) * HID) + 2 * threadIdx.x;
            add_row(x, p[0], p[1], w, sm);
            if (steer.row) steer_row(x, steer, row, layer, sm);
            st16(hr, x);
        }
        gsq_norm(x, pre, row, out, amax, sm);
        __syncthreads();
    }
}

__global__ void k_gsq_swiglu(bf16* gate, const bf16* up, int n) {
    for (int i = blockIdx.x * blockDim.x + threadIdx.x; i < n; i += blockDim.x * gridDim.x)
        gate[i] = __float2bfloat16(silu(__bfloat162float(gate[i])) * __bfloat162float(up[i]));
}

static void gsq_head(Card& c, const bf16* x, int count, float* out) {
    const gsq::Part h{c.mixed->head, nullptr, out, VOCAB};
    gsq::project(x, count, &h, 1, c.mixed->scratch, c.s);
}

static void gsq_qkv(Card& c, int layer, int rows, bool kv_only) {
    const auto& a = c.mixed->layer[layer];
    // Place each K/V head beside its queries in the normal RAW layout.
    // A prompt's last layer can emit just the four 128-wide K/V pieces.
    gsq::Part p[8];
    int count = 0, col = 0;
    const int stride = kv_only ? KV_ROWS : RAW;
    auto half_to = [&](gsq::Weight w, int second) {
        w.n /= 2;
        if (second) {
            w.codes += gsq::packed_bytes(w.type, w.n, w.k);
            w.norm += w.n;
        }
        p[count++] = gsq::Part{w, c.raw + col, nullptr, stride};
        col += w.n;
    };
    if (!kv_only) half_to(a.gate, 0), half_to(a.q, 0);
    half_to(a.k, 0), half_to(a.v, 0), half_to(a.k, 1), half_to(a.v, 1);
    if (!kv_only) half_to(a.q, 1), half_to(a.gate, 1);
    gsq::project(c.mixed->input, rows, p, count, c.mixed->scratch, c.s);
}

static void gsq_after_attention(Card& c, int layer, int rows, const int* sel, float* h, Steer steer, const float* next) {
    auto& model = *c.mixed;
    const auto& a = model.layer[layer];
    const auto& y = c.layers[layer];
    const int blocks = std::min(rows, 2 * c.sms);
    const gsq::Part o{a.o, c.y, nullptr, HID};
    gsq::project(c.ao, rows, &o, 1, model.scratch, c.s);
    k_gsq_residual<<<blocks, N_TH, 0, c.s>>>(c.y, h, sel, rows, y.post_att, y.pre_ffn, model.input, c.x.amax, Steer{}, layer);
    const gsq::Part pair[] = {{a.fg, c.ffn, nullptr, FFN}, {a.fu, model.up, nullptr, FFN}};
    gsq::project(model.input, rows, pair, 2, model.scratch, c.s);
    k_gsq_swiglu<<<std::min(8 * c.sms, (rows * FFN + 255) / 256), 256, 0, c.s>>>(c.ffn, model.up, rows * FFN);
    const gsq::Part down{a.down, c.y, nullptr, HID};
    gsq::project(c.ffn, rows, &down, 1, model.scratch, c.s);
    k_gsq_residual<<<blocks, N_TH, 0, c.s>>>(c.y, h, sel, rows, y.post_ffn, next, model.input, c.x.amax, steer, layer);
}
