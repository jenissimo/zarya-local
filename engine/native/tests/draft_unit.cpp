// CPU verification of both DFlash2 GGUF variants. No model data is embedded.
#include "../src/models/glimmer/dgg_file.h"
#include "../src/models/glimmer/full_draft_books.h"
#include <array>
#include <cstdio>
#include <limits>
#ifdef ZE_GGML_REFERENCE
#include <ggml.h>
#endif

static void require(bool ok, const char* msg) {
    if (!ok) throw std::runtime_error(msg);
}
template <typename F> static void reject(F f) {
    try { f(); } catch (const std::runtime_error&) { return; }
    throw std::runtime_error("accepted invalid draft input");
}
static void synthetic() {
    using namespace gl::full_draft;
    std::array<uint8_t, 210> block{};
    std::array<uint16_t, 256> out{};
    reject([&] { gl::DggFile invalid(""); });
    reject([&] { books(10, 1, block.data(), 144, out.data()); });
    reject([&] { books(14, 1, block.data(), 209, out.data()); });
    reject([&] { books(12, 1, nullptr, 144, out.data()); });
    reject([&] { round_bf16(std::numeric_limits<float>::infinity()); });
    reject([&] { gl::dgg_verify("x", 1, false); });
    reject([&] { gl::dgg_verify("x", 1, true); });
    for (int type : {12, 14}) {
        const size_t bytes = type == 12 ? 144 : 210;
        block.fill(0);
        books(type, 1, block.data(), bytes, out.data());
        for (auto bits : out) require((bits & 0x7fffu) == 0, "nonzero zero row");
        block[type == 12 ? 1 : 209] = 0x7c;
        reject([&] { books(type, 1, block.data(), bytes, out.data()); });
    }
}

static void checkpoint(const char* path) {
    gl::DggFile file(path);
    reject([&] { file.get("blk.5.ffn_up.weight"); });
    for (const char* name : {"selector_predecessor.weight", "selector_successor.weight"}) {
        const auto& t = file.get(name);
        const int expected_type = file.low() ? 14 : 12;
        const size_t stride = file.low() ? 210 : 144;
        require(t.k == 256 && t.n == gl::VOCAB && t.type == expected_type &&
                t.nbytes == size_t(t.n) * stride, "selector shape");
#ifdef ZE_GGML_REFERENCE
        const auto* tr = ggml_get_type_traits(ggml_type(t.type));
        require(tr && tr->to_float && tr->blck_size == t.k && tr->type_size == stride, "ggml type");
#endif
        for (int row = 0; row < t.n; ++row) {
            const auto* data = t.data + row * stride;
            uint16_t out[256];
            gl::full_draft::books(t.type, 1, data, stride, out);
#ifdef ZE_GGML_REFERENCE
            float values[256];
            ggml_bf16_t reference[256];
            tr->to_float(data, values, 256);
            ggml_fp32_to_bf16_row_ref(values, reference, 256);
            require(!std::memcmp(out, reference, sizeof(out)), "selector mismatch vs ggml");
#endif
        }
    }
    std::printf("PASS %s SHA-256, 81 tensors and %d selector rows",
                file.low() ? "L3" : "Q4_K", 2 * gl::VOCAB);
#ifdef ZE_GGML_REFERENCE
    std::printf(" vs ggml");
#endif
    std::puts("");
}

int main(int argc, char** argv) try {
    synthetic();
    std::puts("PASS selector and malformed input cases");
    for (int i = 1; i < argc; ++i) checkpoint(argv[i]);
    return 0;
} catch (const std::exception& ex) {
    std::fprintf(stderr, "FAIL %s\n", ex.what());
    return 1;
}
