// Private Windows prototype. These are DFlash files, NOT a GSQ target.
#pragma once
#include "load_gguf.h"

namespace gl {
void dgg_verify(const char* base, size_t length, bool low);

class DggFile {
    struct Mapping {
        void* data = MAP_FAILED;
        size_t length = 0;
        ~Mapping() { if (data != MAP_FAILED) ::munmap(data, length); }
    } mapping;
    std::map<std::string, GsqTensor> tensors;
    static constexpr size_t l3_size = 903473312, q4_size = 1645665280;
    static void check(bool ok) {
        if (!ok) throw std::runtime_error("DFlash GGUF: unexpected tensor directory");
    }
public:
    DggFile(const DggFile&) = delete;
    DggFile& operator=(const DggFile&) = delete;
    bool low() const { return mapping.length == l3_size; }
    const GsqTensor& get(const std::string& name) const {
        const auto it = tensors.find(name);
        if (it == tensors.end()) throw std::runtime_error("DFlash GGUF missing " + name);
        return it->second;
    }
    explicit DggFile(const std::string& path) {
        const int fd = ::open(path.c_str(), O_RDONLY | O_NONBLOCK);
        if (fd < 0) throw std::runtime_error("DFlash GGUF: cannot open " + path);
        struct stat st{};
        if (::fstat(fd, &st) != 0 || !S_ISREG(st.st_mode) ||
            (st.st_size != int64_t(l3_size) && st.st_size != int64_t(q4_size))) {
            ::close(fd);
            throw std::runtime_error("DFlash GGUF: only the pinned L3 and Q4_K files are supported");
        }
        mapping.length = size_t(st.st_size);
        mapping.data = ::mmap(nullptr, mapping.length, PROT_READ, MAP_PRIVATE, fd, 0);
        ::close(fd);
        if (mapping.data == MAP_FAILED) throw std::runtime_error("DFlash GGUF: map failed");
        const auto* base = static_cast<const char*>(mapping.data);
        dgg_verify(base, mapping.length, low());
        const size_t header = low() ? 13085600 : 13086720;
        gsq_detail::Cursor r{std::string_view(base, header)};
        check(r.take(4) == "GGUF" && r.u32() == 3 && r.u64() == 81);
        const auto fields = r.u64();
        check(fields == (low() ? 48u : 44u));
        bool arch = false;
        for (uint64_t i = 0; i < fields; ++i) {
            if (r.text() == "general.architecture") {
                check(!arch && r.u32() == 8 && r.text() == "dflash");
                arch = true;
            } else r.skip_value();
        }
        check(arch);
        size_t at = header;
        for (int i = 0; i < 81; ++i) {
            std::string key(r.text());
            auto rank = r.u32();
            check(!key.empty() && key.size() < 128 && rank >= 1 && rank <= 4);
            uint64_t dims[4] = {1,1,1,1};
            for (uint32_t j = 0; j < rank; ++j) {
                dims[j] = r.u64();
                check(dims[j] > 0 && dims[j] <= 202048);
            }
            check(dims[3] == 1 && (dims[2] == 1 || (dims[2] == 2 && dims[1] == 2)));
            int k = int(dims[0]), n = int(dims[1] * dims[2]);
            const int type = int(r.u32());
            const size_t width = type == 11 ? 110 : type == 12 ? 144 : type == 14 ? 210 : type == 16 ? 66 : 0;
            check(type == 0 || (width && k % 256 == 0));
            const size_t bytes = size_t(n) * (type ? size_t(k / 256) * width : k * sizeof(float));
            check(r.u64() == at - header && bytes <= mapping.length - at);
            check(tensors.emplace(key, GsqTensor{base + at, bytes, type, n, k}).second);
            at += bytes;
        }
        check(at == mapping.length && r.left.size() < 32);
        for (int i = 0; i < 5; ++i) {
            const std::string prefix = "blk." + std::to_string(i) + ".ffn_";
            for (auto name : {"gate", "up", "down"}) {
                const auto& t = get(prefix + name + ".weight");
                const bool down = std::string_view(name) == "down";
                check(t.k == (down ? FFN : HID) && t.n == (down ? HID : FFN));
                check(t.type == (low() ? 16 : down && (i == 2 || i == 4) ? 14 : 12));
            }
        }
    }
};
} // namespace gl
