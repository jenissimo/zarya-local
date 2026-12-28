// File integrity on Windows. Keep Win32 headers out of CUDA translation units.
#include <windows.h>
#include <bcrypt.h>
#include <stdexcept>
#include <string>
#pragma comment(lib, "bcrypt.lib")

namespace gl {
void dgg_verify(const char* base, size_t length, bool low) {
    const char* expected = low
        ? "e0642d7fee440b86a2426f4143ca257664e699ccbba25eae573be4aed22b649f"
        : "c3e5501f312c505bd77debe4094e45a192aa7b06ec0d7e3a7a3ce0492b15d076";
    BCRYPT_ALG_HANDLE alg = nullptr;
    BCRYPT_HASH_HANDLE hash = nullptr;
    UCHAR bytes[32]{};
    const bool ok = length <= 0xffffffffULL &&
        BCryptOpenAlgorithmProvider(&alg, BCRYPT_SHA256_ALGORITHM, nullptr, 0) >= 0 &&
        BCryptCreateHash(alg, &hash, nullptr, 0, nullptr, 0, 0) >= 0 &&
        BCryptHashData(hash, reinterpret_cast<PUCHAR>(const_cast<char*>(base)), ULONG(length), 0) >= 0 &&
        BCryptFinishHash(hash, bytes, sizeof bytes, 0) >= 0;
    if (hash) BCryptDestroyHash(hash);
    if (alg) BCryptCloseAlgorithmProvider(alg, 0);
    if (!ok) throw std::runtime_error("DFlash GGUF: SHA-256 unavailable");
    std::string actual;
    for (UCHAR x : bytes) {
        const char* alphabet = "0123456789abcdef";
        actual += alphabet[x >> 4];
        actual += alphabet[x & 15];
    }
    if (actual != expected) throw std::runtime_error("DFlash GGUF: unexpected SHA-256");
}
}
