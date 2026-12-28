// The two Muse Glimmer GSQ-RCO language checkpoints. CPU only. The mapping owns
// all views until the caller finishes uploading or copying them. Verify artifact
// hashes when obtaining the files: layout checks do not authenticate payloads.
#pragma once
#include "config.h"
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <fcntl.h>
#include <map>
#include <stdexcept>
#include <string>
#include <string_view>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

namespace gl {

struct GsqTensor {
    const char* data;
    size_t nbytes;
    int type, n, k;                                          // GGML type, rows, columns. Vectors have one row.
};

namespace gsq_detail {

constexpr size_t iq3_s_size = 13442362880ull, iq3_xxs_size = 12627774976ull;
constexpr size_t header_size = 13124096;
static_assert(sizeof(size_t) == 8 && sizeof(float) == 4);
inline void require(bool ok, const char* what) {
    if (!ok) throw std::runtime_error(std::string("Glimmer GSQ GGUF: ") + what);
}

// Never scan beyond the directory. Counts are checked before products or loops.
// Both platforms supported by this engine use little endian.
struct Cursor {
    std::string_view left;
    std::string_view take(uint64_t n) {
        require(n <= left.size(), "truncated header or invalid length");
        auto v = left.substr(0, n);
        left.remove_prefix(n);
        return v;
    }
    template <typename T> T number() {
        T n;
        std::memcpy(&n, take(sizeof n).data(), sizeof n);
        return n;
    }
    uint32_t u32() { return number<uint32_t>(); }
    uint64_t u64() { return number<uint64_t>(); }
    std::string_view text() { return take(u64()); }
    void skip_value() {
        uint32_t type = u32();
        uint64_t count = 1;
        if (type == 9) {
            type = u32();
            count = u64();
            require(count <= 1000000, "oversized metadata array");
        }
        if (type == 8) {
            for (uint64_t i = 0; i < count; ++i) text();
        } else {
            constexpr uint8_t width[] = {1, 1, 2, 2, 4, 4, 4, 1, 0, 0, 8, 8, 8};
            require(type < sizeof width && width[type], "bad metadata type");
            take(count * width[type]);
        }
    }
};

inline void metadata(Cursor& r) {
    require(r.take(4) == "GGUF" && r.u32() == 3, "expected GGUF v3");
    require(r.u64() == 731, "expected 731 tensors");
    const uint64_t count = r.u64();
    require(count <= 128, "too many metadata fields");
    std::map<std::string_view, Cursor> fields;
    for (uint64_t i = 0; i < count; ++i) {
        auto key = r.text();
        require(!key.empty() && key.size() <= 256 && fields.emplace(key, r).second, "invalid or duplicate metadata key");
        r.skip_value();
    }
    auto field = [&](const char* key, uint32_t code) {
        auto it = fields.find(key);
        require(it != fields.end(), key);
        Cursor v = it->second;
        require(v.u32() == code, key);
        return v;
    };
    auto integer = [&](const char* key, uint32_t value) { require(field(key, 4).u32() == value, key); };
    auto real = [&](const char* key, float value) { require(field(key, 6).number<float>() == value, key); };
    auto string = [&](const char* key, const char* value) { require(field(key, 8).text() == value, key); };
    string("general.architecture", "muse-glimmer");
    string("general.type", "model");
    string("general.name", "Muse Glimmer 1.5 30B GSQ-RCO");
    if (fields.count("general.alignment")) integer("general.alignment", 32);
    integer("general.quantization_version", 2);
    integer("muse-glimmer.block_count", LAYERS);
    integer("muse-glimmer.embedding_length", HID);
    integer("muse-glimmer.feed_forward_length", FFN);
    integer("muse-glimmer.attention.head_count", HEADS);
    integer("muse-glimmer.attention.head_count_kv", KV_HEADS);
    integer("muse-glimmer.attention.key_length", 128);
    integer("muse-glimmer.attention.value_length", 128);
    integer("muse-glimmer.attention.sliding_window", 2048);
    real("muse-glimmer.attention.layer_norm_rms_epsilon", 1e-5f);
    real("muse-glimmer.rope.freq_base", ROPE_THETA);
    real("muse-glimmer.logit_scale", OUT_MULT);
    real("muse-glimmer.final_logit_softcapping", SOFTCAP);
    Cursor pattern = field("muse-glimmer.attention.sliding_window_pattern", 9);
    require(pattern.u32() == 7 && pattern.u64() == LAYERS, "sliding window pattern");
    for (int l = 0; l < LAYERS; ++l) require(pattern.number<uint8_t>() == !is_global(l), "sliding window layer");
    Cursor tokens = field("tokenizer.ggml.tokens", 9);
    require(tokens.u32() == 8 && tokens.u64() == VOCAB, "token vocabulary");
    integer("tokenizer.ggml.eos_token_id", END_OF_TEXT);
    integer("tokenizer.ggml.eot_token_id", END_OF_TURN);
}

// Bytes for 256 consecutive weights, including all block headers and scales.
inline size_t bytes256(int type) {
    switch (type) {
    case 8: return 272;                                      // Q8_0
    case 10: return 84;                                      // Q2_K
    case 11: return 110;                                     // Q3_K
    case 12: return 144;                                     // Q4_K
    case 16: return 66;                                      // IQ2_XXS
    case 17: return 74;                                      // IQ2_XS
    case 18: return 98;                                      // IQ3_XXS
    case 19: return 50;                                      // IQ1_S
    case 21: return 110;                                     // IQ3_S
    case 22: return 82;                                      // IQ2_S
    case 23: return 136;                                     // IQ4_XS
    case 29: return 56;                                      // IQ1_M
    case 42: return 72;                                      // Q2_0
    default: throw std::runtime_error("Glimmer GSQ GGUF: unsupported matrix type");
    }
}

// Tensor types from ISTA-DASLab/Muse-Glimmer-1.5-30B-GSQ-RCO-GGUF at
// 910b6e20c9764098ef08b708df2e2be98a3c8394, tensor-allocation/*.rco-allocation.txt.
// One row per block in numerical order. Each half gives the six variable GGML
// IDs in file order (attention gate, output, Q, FFN down, gate, up).
template <class F> inline void layout(bool xxs, F tensor) {
    static constexpr uint8_t allocation[LAYERS][12] = {
        // IQ3_S                  IQ3_XXS
        {23, 18, 11, 21, 16, 10,  29, 18, 16, 22, 11, 22},
        {18, 10, 22, 22, 18, 11,  11, 18, 29, 18, 16, 22},
        {21, 23, 11, 23, 18, 10,  18, 11, 22, 17, 19, 17},
        {21, 18, 22, 17, 17, 16,  10, 22, 29, 23, 10, 10},
        {18, 11, 10, 18, 10, 11,  21, 18, 21, 11, 22, 10},
        {22, 18, 17, 11, 18, 10,  18, 11, 21, 17, 10, 22},
        {23, 11, 18, 17, 11, 21,  21, 22, 10, 10, 18, 21},
        {22, 11, 21, 21, 12, 18,  23, 21, 16, 18, 21, 18},
        {18, 21, 22, 18, 10, 11,  17, 21, 42, 19, 19, 18},
        {18, 23, 22, 21, 23, 18,  18, 18, 19, 21, 22, 42},
        {22, 18, 18, 22, 22, 29,  22, 21, 16, 11, 29, 11},
        {18, 21, 18, 11, 11, 19,  21, 10, 23, 10, 21, 42},
        {42, 21, 18, 21, 16, 18,  12, 42, 22, 10, 22, 10},
        {10, 11, 12, 21, 18, 22,  11, 22, 12, 21, 22, 10},
        {11, 10, 18, 10, 21, 16,  18, 21, 17, 21, 17, 10},
        {21, 21, 18, 11, 18, 22,  29, 21, 18, 22, 19, 22},
        {23, 11, 22, 10, 21, 21,  19, 11, 11, 22, 17, 21},
        {18, 12, 10, 21, 10, 18,  19, 11, 21, 22, 16, 42},
        {19, 10, 22, 18, 18, 21,  22, 21, 11, 22, 21, 21},
        {11, 18, 21, 17, 10, 21,  10, 23, 21, 11, 22, 22},
        {21, 11, 10, 11, 10, 21,  19, 11, 29, 21, 21, 22},
        {21, 21, 11, 11, 11, 21,  17, 21, 16, 21, 21, 22},
        {11, 21, 18, 21, 18, 18,  10, 11, 11, 11, 18, 18},
        {18, 12, 21, 21, 21, 21,  16, 18, 29, 18, 18, 21},
        {22, 12, 10, 21, 17, 21,  10, 21, 12, 21, 11, 21},
        {18, 11, 18, 21, 18, 21,  16, 21, 18, 18, 18, 21},
        {11, 21, 18, 11, 18, 21,  17, 21, 22, 11, 18, 22},
        {18, 23, 23, 11, 18, 21,  18, 23, 18, 11, 18, 22},
        {22, 23, 18, 21, 21, 21,  29, 12, 21, 18, 17, 18},
        {22, 23, 11, 18, 18, 21,  22, 21, 18, 21, 10, 21},
        {17, 21, 10, 21, 18, 21,  16, 11, 10, 18, 18, 18},
        {10, 21, 21, 18, 18, 21,  17, 21, 21, 21, 22, 18},
        {22, 11, 18, 11, 22, 11,  17, 23, 18, 21, 22, 21},
        {17, 23, 18, 18, 18, 21,  17, 23, 18, 21, 29, 11},
        {22, 21, 18, 21, 21, 21,  17, 11, 11, 21, 16, 18},
        {22, 12, 23, 21, 22, 21,  16, 23, 21, 18, 22, 21},
        {17, 21, 22, 21, 18, 21,  16, 21, 17, 21, 29, 11},
        {29, 11, 18, 21, 18, 21,  16, 21, 18, 18, 18, 21},
        {22, 23, 22, 21, 18, 18,  29, 21, 16, 10, 22, 18},
        {22, 18, 18, 21, 21, 18,  42, 11, 22, 21, 18, 22},
        {10, 23, 22, 21, 11, 11,  17, 21, 16, 11, 22, 18},
        {22, 11, 22, 21, 11, 18,  22, 21, 17, 21, 22, 10},
        {17, 21, 22, 11, 21, 21,  22, 11, 42, 21, 16, 22},
        {22, 18, 18, 11, 21, 21,  16, 21, 18, 42, 18, 18},
        {17, 21, 17, 21, 21, 11,  17, 18, 19, 21, 21, 21},
        {17, 18, 16, 18, 11, 18,  29, 18, 19, 21, 18, 18},
        {18, 18, 16, 18, 21, 18,  18, 21, 17, 21, 22, 22},
        {17, 11, 21, 18, 18, 18,  10, 11, 22, 18, 22, 10},
        {10, 11, 17, 11, 18, 21,  22, 11, 17, 18, 17, 22},
        {10, 11, 16, 18, 22, 18,  10, 16, 17, 22, 22, 18},
        {17, 21, 16, 18, 18, 18,  29, 18, 16, 18, 18, 22},
        {17, 21, 18, 21, 21, 11,  19, 18, 18, 18, 18, 21},
    };
    tensor("output.weight", VOCAB, HID, 23);
    tensor("output_norm.weight", 1, HID, 0);
    tensor("token_embd.weight", VOCAB, HID, 30);
    for (int l = 0; l < LAYERS; ++l) {
        const auto* a = allocation[l] + (xxs ? 6 : 0);
        const std::string b = "blk." + std::to_string(l) + ".";
        tensor(b + "attn_gate.weight", HEADS * 128, HID, a[0]);
        tensor(b + "attn_k.weight", KV_HEADS * 128, HID, 8);
        tensor(b + "attn_k_norm.weight", 1, 128, 0);
        tensor(b + "attn_norm.weight", 1, HID, 0);
        tensor(b + "attn_output.weight", HID, HEADS * 128, a[1]);
        tensor(b + "attn_q.weight", HEADS * 128, HID, a[2]);
        tensor(b + "attn_q_norm.weight", 1, 128, 0);
        tensor(b + "attn_v.weight", KV_HEADS * 128, HID, 8);
        tensor(b + "ffn_down.weight", HID, FFN, a[3]);
        tensor(b + "ffn_gate.weight", FFN, HID, a[4]);
        tensor(b + "ffn_norm.weight", 1, HID, 0);
        tensor(b + "ffn_up.weight", FFN, HID, a[5]);
        tensor(b + "post_attention_norm.weight", 1, HID, 0);
        tensor(b + "post_ffw_norm.weight", 1, HID, 0);
    }
}

inline void check_gain(const std::string& name, const char* p, int k) {
    const float fixed = name.find(".attn_q_norm.") != std::string::npos ? QK_SCALE : 1.f;
    for (int j = 0; j < k; ++j) {
        float value;
        std::memcpy(&value, p + j * 4, 4);
        require(std::isfinite(value) && (k != 128 || std::fabs(value - fixed) < 1e-5f), name.c_str());
    }
}

// Verify type, rank, axes, order and exact contiguous byte ranges against the
// local schema. Sizes come only from trusted dimensions. No gaps or aliases.
template <class F> inline void directory(Cursor& r, size_t file_size, F visit) {
    size_t at = header_size;
    layout(file_size == iq3_xxs_size, [&](const std::string& name, int n, int k, int type) {
        require(r.text() == name && r.u32() == (n == 1 ? 1u : 2u) && r.u64() == (uint64_t)k &&
                (n == 1 || r.u64() == (uint64_t)n) && r.u32() == (uint32_t)type && r.u64() == at - header_size,
                name.c_str());
        const size_t row = type == 0 ? k * 4 : type == 30 ? k * 2 : k / 256 * bytes256(type);
        const size_t bytes = row * n;
        require(at <= file_size && bytes <= file_size - at, name.c_str());
        visit(name, at, bytes, n, k, type);
        at += bytes;
    });
    require(r.left.size() < 32 && at == file_size, "unexpected header or payload length");
}
}  // namespace gsq_detail

class GsqFile {
public:
    explicit GsqFile(const std::string& path) {
        using namespace gsq_detail;
        const int fd = ::open(path.c_str(), O_RDONLY | O_NONBLOCK);
        if (fd < 0) throw std::runtime_error("Glimmer GSQ GGUF: cannot open " + path);
        struct stat st{};
        if (::fstat(fd, &st) != 0 || !S_ISREG(st.st_mode) ||
            (st.st_size != (int64_t)iq3_s_size && st.st_size != (int64_t)iq3_xxs_size)) {
            ::close(fd);
            throw std::runtime_error("Glimmer GSQ GGUF: expected a single IQ3_S or IQ3_XXS file of the published size");
        }
        mapping_.bytes = (size_t)st.st_size;
        mapping_.base = ::mmap(nullptr, mapping_.bytes, PROT_READ, MAP_PRIVATE, fd, 0);
        ::close(fd);
        require(mapping_.base != MAP_FAILED, "cannot map checkpoint");
        const auto* base = static_cast<const char*>(mapping_.base);
        Cursor r{std::string_view(base, header_size)};
        metadata(r);
        directory(r, mapping_.bytes, [&](const std::string& name, size_t at, size_t bytes, int n, int k, int type) {
            if (type == 0) check_gain(name, base + at, k);
            tensors_.emplace(name, GsqTensor{base + at, bytes, type, n, k});
        });
    }
    GsqFile(const GsqFile&) = delete;
    GsqFile& operator=(const GsqFile&) = delete;
    const char* variant() const { return mapping_.bytes == gsq_detail::iq3_xxs_size ? "IQ3_XXS" : "IQ3_S"; }
    const GsqTensor& get(const std::string& name) const {
        auto it = tensors_.find(name);
        if (it == tensors_.end()) throw std::runtime_error("Glimmer GSQ GGUF: missing " + name);
        return it->second;
    }
private:
    struct Mapping {
        void* base = MAP_FAILED;
        size_t bytes = 0;
        ~Mapping() { if (base != MAP_FAILED) ::munmap(base, bytes); }
    } mapping_;
    std::map<std::string, GsqTensor> tensors_;
};

}  // namespace gl
