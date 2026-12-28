// g++ -std=c++20 -O2 tests/glimmer_gguf_unit.cpp -o /tmp/gguf && /tmp/gguf [IQ3_S.gguf] [IQ3_XXS.gguf]
// No CUDA or weights required. Optional files exercise the read-only mapping and their actual norm payloads.
#include "../src/models/glimmer/load_gguf.h"
#include <cstdio>
#include <limits>
#include <vector>

using namespace gl;
namespace gd = gl::gsq_detail;

static int tests;
static void check(bool ok, const char* reason) {
    ++tests;
    if (!ok) throw std::runtime_error(reason);
}
template <class F> static void rejects(const char* reason, F action) {
    try { action(); }
    catch (const std::runtime_error&) { ++tests; return; }
    throw std::runtime_error(reason);
}

struct Buffer {
    std::string data;
    template <class T> void put(T value) { data.append(reinterpret_cast<const char*>(&value), sizeof value); }
    void text(const std::string& t) { put<uint64_t>(t.size()); data += t; }
    void key(const char* name, uint32_t type) { text(name); put(type); }
    void array(const char* name, uint32_t type, uint64_t n) { key(name, 9); put(type); put(n); }
};

static void metadata_cases() {
    Buffer b;
    b.data = "GGUF";
    b.put<uint32_t>(3);
    b.put<uint64_t>(731);
    b.put<uint64_t>(21);
    b.key("general.architecture", 8); b.text("muse-glimmer");
    b.key("general.type", 8); b.text("model");
    b.key("general.name", 8); b.text("Muse Glimmer 1.5 30B GSQ-RCO");
    b.key("general.quantization_version", 4); b.put<uint32_t>(2);
    b.key("muse-glimmer.block_count", 4); b.put<uint32_t>(52);
    b.key("muse-glimmer.embedding_length", 4); b.put<uint32_t>(6656);
    b.key("muse-glimmer.feed_forward_length", 4); b.put<uint32_t>(19968);
    b.key("muse-glimmer.attention.head_count", 4); b.put<uint32_t>(32);
    b.key("muse-glimmer.attention.head_count_kv", 4); b.put<uint32_t>(2);
    b.key("muse-glimmer.attention.key_length", 4); b.put<uint32_t>(128);
    b.key("muse-glimmer.attention.value_length", 4); b.put<uint32_t>(128);
    b.key("muse-glimmer.attention.sliding_window", 4); b.put<uint32_t>(2048);
    b.key("muse-glimmer.attention.layer_norm_rms_epsilon", 6); b.put(1e-5f);
    b.key("muse-glimmer.rope.freq_base", 6); b.put(500000.f);
    b.key("muse-glimmer.logit_scale", 6); b.put(0.19611613513818404f);
    b.key("muse-glimmer.final_logit_softcapping", 6); b.put(20.f);
    b.array("muse-glimmer.attention.sliding_window_pattern", 7, 52);
    const size_t pattern = b.data.size();
    for (int i = 0; i < 52; ++i) b.put<uint8_t>(i % 4 != 3);
    b.array("tokenizer.ggml.tokens", 8, 202048);
    const size_t tokens = b.data.size();
    b.data.append(202048 * 8, '\0');                          // empty synthetic vocabulary
    b.key("tokenizer.ggml.eos_token_id", 4); b.put<uint32_t>(200001);
    b.key("tokenizer.ggml.eot_token_id", 4); b.put<uint32_t>(200008);
    b.key("general.alignment", 4); b.put<uint32_t>(32);
    gd::Cursor r{b.data};
    gd::metadata(r);
    check(r.left.empty(), "metadata ended at the wrong position");
    auto fail = [&] { gd::Cursor v{b.data}; gd::metadata(v); };
    auto bad = [&](const char* why, size_t at) {
        b.data.at(at) ^= 1;
        rejects(why, fail);
        b.data[at] ^= 1;
    };
    bad("magic", 0);
    bad("version", 4);
    bad("count", 8);
    bad("oversized key", 31);
    bad("architecture", b.data.find("muse-glimmer"));
    bad("block_count", b.data.find("block_count") + 15);
    bad("pattern", pattern + 51);
    bad("nested array", tokens - 12);
    bad("bad array count", tokens - 1);
    bad("bad token length", tokens + 7);
    bad("missing EOT field", b.data.find("eot_token_id") + 2);
    bad("wrong EOT token", b.data.find("eot_token_id") + 16);
    size_t at = b.data.find("eot_token_id") + 2;
    b.data[at] = 's';
    rejects("duplicate field", fail);
    b.data[at] = 't';
    bad("alignment", b.data.size() - 4);
    b.data.pop_back();
    rejects("truncated field", fail);
}

static void tensor_cases(bool xxs) {
    Buffer b;
    size_t offset = 0, changed = 0, overlap = 0, count = 0;
    const size_t size = xxs ? gd::iq3_xxs_size : gd::iq3_s_size;
    gd::layout(xxs, [&](const std::string& name, int n, int k, int type) {
        ++count;
        b.text(name);
        b.put<uint32_t>(n == 1 ? 1 : 2);
        b.put<uint64_t>(k);
        if (n != 1) b.put<uint64_t>(n);
        if (type == 11) changed = b.data.size();               // Q3_K has same size as IQ3_S
        b.put<uint32_t>(type);
        if (name == "output_norm.weight") overlap = b.data.size();
        b.put<uint64_t>(offset);
        offset += type == 0 ? (size_t)k * 4 : type == 30 ? (size_t)n * k * 2 : (size_t)n * k / 256 * gd::bytes256(type);
    });
    check(count == 731 && offset + gd::header_size == size, "bad directory size");
    check(changed && overlap && b.data.size() == 43648, "incomplete directory");
    auto parse = [&](size_t bytes) {
        gd::Cursor r{b.data};
        gd::directory(r, bytes, [](const std::string&, size_t, size_t, int, int, int) {});
    };
    parse(size);
    auto bad = [&](const char* why, size_t at, char mask) {
        b.data.at(at) ^= mask;
        rejects(why, [&] { parse(size); });
        b.data[at] ^= mask;
    };
    bad("name", 8, 1);
    bad("rank", 21, 1);
    bad("K", 25, 1);
    bad("N", 33, 1);
    bad("same-size type substitution", changed, 11 ^ 21);
    bad("offset", overlap, 1);
    bad("offset overflow", overlap + 7, 64);
    rejects("wrong profile", [&] { parse(xxs ? gd::iq3_s_size : gd::iq3_xxs_size); });
    rejects("truncated payload", [&] { parse(size - 1); });
    b.data.append(32, '\0');
    rejects("trailing header bytes", [&] { parse(size); });
    b.data.resize(b.data.size() - 33);
    rejects("truncated directory", [&] { parse(size); });
}

static void gains() {
    std::vector<float> gain(128, 1.f);
    auto test = [&](const char* which, int n) { gd::check_gain(which, reinterpret_cast<const char*>(gain.data()), n); };
    test("blk.0.attn_k_norm.weight", 128);
    rejects("Q gain", [&] { test("blk.0.attn_q_norm.weight", 128); });
    gain.assign(128, 3.87f);
    test("blk.0.attn_q_norm.weight", 128);
    rejects("K gain", [&] { test("blk.0.attn_k_norm.weight", 128); });
    gain.assign(6656, -0.5f);
    test("output_norm.weight", 6656);
    gain.back() = std::numeric_limits<float>::quiet_NaN();
    rejects("NaN", [&] { test("output_norm.weight", 6656); });
    gain.back() = std::numeric_limits<float>::infinity();
    rejects("Inf", [&] { test("output_norm.weight", 6656); });
}

static void checkpoint(const char* path) {
    GsqFile f(path);
    const GsqTensor& emb = f.get("token_embd.weight");
    check(emb.n == 202048 && emb.k == 6656 && emb.type == 30 && emb.nbytes == 2689662976ull, "embedding");
    check(f.get("output.weight").nbytes == 714441728 && f.get("output_norm.weight").nbytes == 26624, "head");
    check(f.get("blk.51.attn_k.weight").type == 8 && f.get("blk.0.attn_q_norm.weight").k == 128, "attention");
    check(f.get("blk.0.attn_q.weight").type == (std::string_view(f.variant()) == "IQ3_S" ? 11 : 16), "variant");
    rejects("unknown tensor", [&] { f.get("blk.52.attn_k.weight"); });
    std::printf("%s: checked 731 tensors and 313 F32 gain vectors\n", f.variant());
}

int main(int argc, char** argv) {
    try {
        metadata_cases();
        tensor_cases(false);
        tensor_cases(true);
        gains();
        rejects("missing file", [] { GsqFile f(""); });
        for (int i = 1; i < argc; ++i) checkpoint(argv[i]);
        std::printf("Glimmer GSQ GGUF: %d checks passed\n", tests);
        return 0;
    } catch (const std::exception& e) {
        std::fprintf(stderr, "failure after %d checks: %s\n", tests, e.what());
        return 1;
    }
}
