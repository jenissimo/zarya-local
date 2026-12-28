// One-card GSQ-RCO target, included inside namespace gl by load.cuh.
// GGUF data goes directly into the mixed tile layout, never through Meta INT4.
#pragma once

static void load_gsq(Card& c, const char* path) {
    GsqFile f(path);
    fprintf(stderr, "[glimmer] GSQ-RCO %s on card %d, %d layers\n", f.variant(), c.dev, LAYERS);
    c.mixed = std::make_unique<GsqModel>();
    GsqModel& model = *c.mixed;
    model.variant = f.variant();
    gsq::init(c.s);
    size_t total = 0;
    // Stage whole heads at a time. The permutation is local to each 128-row
    // head, including those of the global layers which do not apply RoPE.
    constexpr int batch = 2048;
    constexpr size_t capacity = 32u << 20;
    auto* tmp = dev_alloc<uint8_t>(capacity);
    int* order = dev_alloc<int>(batch);
    std::vector<int> perm(batch);
    for (int i = 0; i < batch; i++) perm[i] = i / HD * HD + i % (HD / 2) * 2 + i % HD / (HD / 2);
    GL_CK(cudaMemcpyAsync(order, perm.data(), batch * sizeof(int), cudaMemcpyHostToDevice, c.s));
    auto matrix = [&](const std::string& name, bool pair = false) {
        const GsqTensor& t = f.get(name + ".weight");
        const size_t b = gsq::packed_bytes(t.type, t.n, t.k);
        if (t.nbytes != b || (pair && t.n % HD)) throw std::runtime_error("GSQ bad matrix " + name);
        auto* out = dev_alloc<uint8_t>(b);
        auto* norm = dev_alloc<float>(t.n);
        total += b + sizeof(float) * t.n;
        const size_t row = b / t.n;
        const int step = std::min(batch, (int)(capacity / row / HD) * HD);
        if (!step) throw std::runtime_error("GSQ row too large");
        for (int i = 0; i < t.n; i += step) {
            const int n = std::min(t.n - i, step);
            GL_CK(cudaMemcpyAsync(tmp, t.data + i * row, row * n, cudaMemcpyHostToDevice, c.s));
            gsq::pack_device(t.type, n, t.k, tmp, pair ? order : nullptr, out + i * row, c.s);
        }
        gsq::Weight w{out, norm, t.type, t.n, t.k};
        gsq::measure(w, norm, c.s);
        return w;
    };
    auto gain = [&](const std::string& name) {
        // F32 gains already include the residual norm's shift in this GGUF.
        const GsqTensor& t = f.get(name + ".weight");
        const auto* data = reinterpret_cast<const float*>(t.data);
        std::vector<float> h(HID);
        for (int i = 0; i < HID; ++i) h[f32_at(i)] = data[i];
        auto* d = dev_alloc<float>(HID);
        GL_CK(cudaMemcpy(d, h.data(), HID * sizeof(float), cudaMemcpyHostToDevice));
        total += HID * sizeof(float);
        return d;
    };
    for (int i = 0; i < LAYERS; ++i) {
        const std::string b = "blk." + std::to_string(i) + ".";
        auto& a = model.layer[i];
        a.q = matrix(b + "attn_q", true);
        a.k = matrix(b + "attn_k", true);
        a.v = matrix(b + "attn_v");
        a.gate = matrix(b + "attn_gate");
        a.o = matrix(b + "attn_output");
        a.fg = matrix(b + "ffn_gate");
        a.fu = matrix(b + "ffn_up");
        a.down = matrix(b + "ffn_down");
        Layer l{};
        l.in = gain(b + "attn_norm");
        l.post_att = gain(b + "post_attention_norm");
        l.pre_ffn = gain(b + "ffn_norm");
        l.post_ffn = gain(b + "post_ffw_norm");
        c.layers.push_back(l);
    }
    model.head = matrix("output");
    c.final_norm = gain("output_norm");
    GL_CK(cudaStreamSynchronize(c.s));
    dev_free(order);
    dev_free(tmp);
    const GsqTensor& e = f.get("token_embd.weight");
    auto* table = pin_alloc<bf16>(size_t(VOCAB) * HID);
    memcpy(table, e.data, e.nbytes);
    model.embeddings = table;
    c.emb.norm = true;
    fprintf(stderr, "[glimmer] GSQ-RCO %s target with row bounds %.3f GB, host BF16 embeddings %.3f GB\n",
            f.variant(), total / 1e9, e.nbytes / 1e9);
}
