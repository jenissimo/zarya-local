// Independent FP64 dot products against the CPU ggml reader. The reference
// library is used only by this executable, never linked into the engine.
// See gsq_product.md for build and run instructions.
#include "../../src/models/glimmer/kernels/gsq.h"
#include "../../src/models/glimmer/load_gguf.h"
#include <ggml.h>
#include <algorithm>
#include <cstdio>
#include <numeric>
#include <random>
#include <set>
#include <vector>

using namespace gl::gsq;
using bf = __nv_bfloat16;

static void check(cudaError_t e) {
    if (e != cudaSuccess) throw std::runtime_error(cudaGetErrorString(e));
}
static void require(bool ok, const char* msg) {
    if (!ok) throw std::runtime_error(msg);
}
template<class T> struct Buffer {
    T* p = nullptr;
    explicit Buffer(size_t n) { check(cudaMalloc(reinterpret_cast<void**>(&p), n * sizeof(T))); }
    ~Buffer() { cudaFree(p); }
    Buffer(const Buffer&) = delete;
    void upload(const T* src, size_t n) { check(cudaMemcpy(p, src, n * sizeof(T), cudaMemcpyHostToDevice)); }
    std::vector<T> take(size_t n) {
        std::vector<T> r(n);
        check(cudaMemcpy(r.data(), p, n * sizeof(T), cudaMemcpyDeviceToHost));
        return r;
    }
};

constexpr int N = 128, MaxRows = 513, Stride = N + 16;
struct Matrix {
    Buffer<uint8_t> codes;
    Buffer<float> norms;
    Weight w;
    std::vector<float> reference;
    Matrix(const gl::GsqTensor& t, std::mt19937& rng, cudaStream_t stream)
      : codes(packed_bytes(t.type, N, t.k)), norms(N),
        w{codes.p, norms.p, t.type, N, t.k}, reference(N * t.k) {
        const auto* tr = ggml_get_type_traits(ggml_type(t.type));
        const size_t len = packed_bytes(t.type, N, t.k);
        require(tr && tr->to_float && tr->blck_size && len == N * t.k / tr->blck_size * tr->type_size &&
                t.n >= N && t.nbytes >= len, "unexpected ggml geometry");
        const auto* ptr = reinterpret_cast<const uint8_t*>(t.data);
        std::vector<int> order(N);
        std::iota(order.begin(), order.end(), 0);
        std::shuffle(order.begin(), order.end(), rng);
        std::vector<uint8_t> expected(len);
        pack(t.type, N, t.k, ptr, order.data(), expected.data());
        Buffer<uint8_t> src(len);
        Buffer<int> perm(N);
        src.upload(ptr, len);
        perm.upload(order.data(), N);
        pack_device(t.type, N, t.k, src.p, perm.p, codes.p, stream);
        measure(w, norms.p, stream);
        check(cudaStreamSynchronize(stream));
        require(expected == codes.take(len), "device pack differs from CPU");
        auto bounds = norms.take(N);
        for (int i = 0; i < N; ++i) {
            auto* row = reference.data() + i * t.k;
            tr->to_float(ptr + order[i] * (len / N), row, t.k);
            double sq = 0;
            for (int j = 0; j < t.k; ++j) sq += double(row[j]) * row[j];
            require(std::isfinite(bounds[i]) && bounds[i] >= std::sqrt(sq) * 0.999999 &&
                    bounds[i] <= 2.000001 * std::sqrt(sq), "row bound vs ggml");
        }
    }
};

// Every block has an exactly representable BF16 peak of 127 * 2^e. The INT8
// conversion is exact for these inputs, isolating the weight path and rounding.
static double test(const gl::GsqTensor& t, const gl::GsqTensor& second,
                   std::mt19937& rng, void* scratch, cudaStream_t stream) {
    Matrix a(t, rng, stream), b(second, rng, stream);
    const int k = t.k;
    require(second.k == k, "mixed projection widths");
    std::vector<bf> x(MaxRows * k);
    constexpr int variants = 5;
    for (int i = 0; i < variants; ++i) for (int j = 0; j < k; ++j) {
        int q = j % 256 ? int(rng() % 255) - 127 : 127;
        x[i*k+j] = bf(std::ldexp(float(q), -9 + (i+j/256)%5));
    }
    for (int i = variants; i < MaxRows; ++i)
        std::copy_n(x.begin() + i%variants*k, k, x.begin() + i*k);
    Buffer<bf> input(x.size()), rounded(Stride * (MaxRows+1));
    Buffer<float> raw(Stride * (MaxRows+1));
    input.upload(x.data(), x.size());
    std::vector<float> single(N*variants), other(N*variants);
    double err = 0;
    for (int i = 0; i < variants; ++i) {
        for (Matrix* mat : {&a, &b}) {
            Part part{mat->w, nullptr, raw.p, N};
            project(input.p + i*k, 1, &part, 1, scratch, stream);
            check(cudaStreamSynchronize(stream));
            auto out = raw.take(N);
            std::copy(out.begin(), out.end(), (mat == &a ? single : other).begin() + i*N);
            if (mat != &a) continue;
            for (int j = 0; j < N; ++j) {
                double y = 0, xx = 0, ww = 0;
                for (int c = 0; c < k; ++c) {
                    double val = float(x[i*k+c]), w = mat->reference[j*k+c];
                    y += val*w;
                    xx += val*val;
                    ww += w*w;
                }
                require(std::isfinite(out[j]) && xx*ww > 0, "nonfinite dot or empty row");
                err = std::max(err, std::abs(y-out[j]) / std::sqrt(xx*ww));
            }
        }
    }
    // Each output consists of two 64-row views. Mix formats and destination
    // types in one call. Odd sizes cover both per-step and tiled prefill tails.
    auto slice = [&](Weight w, int at) {
        if (at) { w.codes += packed_bytes(w.type, at, k); w.norm += at; }
        w.n = N/2;
        return w;
    };
    Part parts[] = {{slice(a.w, 0), nullptr, raw.p, Stride},
                    {slice(b.w, 0), rounded.p, nullptr, Stride},
                    {slice(a.w, N/2), nullptr, raw.p + N/2, Stride},
                    {slice(b.w, N/2), rounded.p + N/2, nullptr, Stride}};
    for (int rows : {1, 2, 15, 16, 17, 30, 33, 64, 127, 129, MaxRows}) {
        check(cudaMemsetAsync(raw.p, 0, sizeof(float)*Stride*(rows+1), stream));
        check(cudaMemsetAsync(rounded.p, 0, sizeof(bf)*Stride*(rows+1), stream));
        if (rows == 16 || rows == 129) {
            cudaGraph_t graph;
            cudaGraphExec_t exec;
            check(cudaStreamBeginCapture(stream, cudaStreamCaptureModeThreadLocal));
            project(input.p, rows, parts, 4, scratch, stream);
            check(cudaStreamEndCapture(stream, &graph));
            check(cudaGraphInstantiate(&exec, graph, 0));
            check(cudaGraphLaunch(exec, stream));
            check(cudaGraphLaunch(exec, stream));
            check(cudaGraphExecDestroy(exec));
            check(cudaGraphDestroy(graph));
        } else project(input.p, rows, parts, 4, scratch, stream);
        check(cudaStreamSynchronize(stream));
        auto f = raw.take(Stride*(rows+1));
        auto r = rounded.take(Stride*(rows+1));
        for (int i = 0; i <= rows; ++i) for (int j = 0; j < Stride; ++j) {
            bool active = j < N && i < rows;
            float expected = active ? single[i%variants*N+j] : 0.f;
            bf expected_bf = bf(active ? other[i%variants*N+j] : 0.f);
            if (std::memcmp(&expected, &f[i*Stride+j], sizeof(float)) ||
                std::memcmp(&expected_bf, &r[i*Stride+j], sizeof(bf))) {
                std::fprintf(stderr, "m=%d i=%d j=%d expected %.9g %.9g got %.9g %.9g\n", rows, i, j,
                             expected, float(expected_bf), f[i*Stride+j], float(r[i*Stride+j]));
                throw std::runtime_error("batch-dependent bits or out-of-bounds write");
            }
        }
    }
    return err;
}

// Argument validation must finish before any CUDA operation. Use an empty
// device list with --cpu to exercise the loader and packing without inference.
static void host_checks(const gl::GsqFile& file) {
    const auto& t = file.get("output.weight");
    const auto* src = reinterpret_cast<const uint8_t*>(t.data);
    const size_t bytes = packed_bytes(t.type, N, t.k);
    std::vector<uint8_t> a(bytes), b(bytes);
    pack(t.type, N, t.k, src, nullptr, a.data());
    std::vector<int> order(N);
    std::iota(order.begin(), order.end(), 0);
    pack(t.type, N, t.k, src, order.data(), b.data());
    require(a == b && std::any_of(a.begin(), a.end(), [](uint8_t v) { return v != 0; }), "identity permutation");
    auto reject = [](auto fn) {
        try { fn(); }
        catch (const std::invalid_argument&) { return; }
        throw std::runtime_error("accepted invalid projection inputs");
    };
    reject([&] { packed_bytes(0, N, t.k); });
    reject([&] { packed_bytes(t.type, N - 1, t.k); });
    reject([&] { packed_bytes(t.type, N, t.k - 1); });
    reject([&] { packed_bytes(t.type, N, 0); });
    reject([&] { pack(t.type, N, t.k, src, nullptr, nullptr); });
    order[N-1] = N;
    reject([&] { pack(t.type, N, t.k, src, order.data(), b.data()); });
    alignas(256) bf dummy[8]{};
    float value = 0;
    Part p{{a.data(), &value, t.type, N, t.k}, dummy, &value, N};
    reject([&] { project(dummy, 1, &p, 1, dummy, nullptr); }); // both outputs
    p.raw = nullptr;
    p.stride = N - 1;
    reject([&] { project(dummy, 1, &p, 1, dummy, nullptr); });
    p.stride = N;
    reject([&] { project(dummy, 1, &p, 11, dummy, nullptr); });
    reject([&] { project(dummy, 0, &p, 1, dummy, nullptr); });
    reject([&] { project(dummy, 1, &p, 1, nullptr, nullptr); });
    reject([&] { project(dummy + 1, 1, &p, 1, dummy, nullptr); });
    std::puts("PASS host packing and 12 invalid-argument cases");
}

int main(int argc, char** argv) try {
    const bool host_only = argc == 3 && std::string(argv[1]) == "--cpu";
    require(host_only || argc == 2, "usage: gsq_product [--cpu] path-to-language-model.gguf");
    gl::GsqFile file(argv[argc - 1]);
    host_checks(file);
    if (host_only) return 0;
    cudaStream_t stream;
    check(cudaStreamCreate(&stream));
    init(stream);
    Buffer<uint8_t> scratch(scratch_bytes);
    std::map<int, std::string> types;
    std::map<int, std::map<int, std::string>> by_k;
    gl::gsq_detail::layout(std::string(file.variant()) == "IQ3_XXS",
        [&](const std::string& name, int, int k, int type) {
            if (!type || type == 30) return;
            types.emplace(type, name);
            by_k[k].emplace(type, name);
        });
    require(types.size() == 13, "expected 13 GGML types");
    std::mt19937 rng(1234567);
    int cases = 0;
    for (const auto& entry : by_k) for (const auto& item : entry.second) {
        int type = item.first;
        auto it = entry.second.upper_bound(type);
        if (it == entry.second.end()) it = entry.second.begin();
        double error = test(file.get(item.second), file.get(it->second), rng, scratch.p, stream);
        std::printf("%s type=%d k=%d max_scaled=%.6g\n", item.second.c_str(), type, entry.first, error);
        std::fflush(stdout);
        require(error <= (type == 42 ? 3e-4 : 3e-5), "dot product vs ggml");
        ++cases;
    }
    check(cudaStreamDestroy(stream));
    std::printf("PASS %s %zu types %d type-width pairs\n", file.variant(), types.size(), cases);
    return 0;
} catch (const std::exception& e) {
    std::fprintf(stderr, "FAIL %s\n", e.what());
    return 1;
}
