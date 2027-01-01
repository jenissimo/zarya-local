/* SPDX-License-Identifier: Apache-2.0
 * Link in place of the Windows clipboard adapter for native_paste.py only.
 * The environment variable name also identifies the fixture in the executable.
 */
#include <windows.h>
#include <stdint.h>
#include <string.h>

int64_t zarya_clip_picture(unsigned char *out, uint64_t capacity) {
    static const unsigned char png[] =
        "\x89\x50\x4e\x47\x0d\x0a\x1a\x0a\x00\x00\x00\x0d\x49\x48\x44\x52"
        "\x00\x00\x00\x01\x00\x00\x00\x01\x08\x04\x00\x00\x00\xb5\x1c\x0c"
        "\x02\x00\x00\x00\x0b\x49\x44\x41\x54\x78\xda\x63\xfc\xff\x1f\x00"
        "\x03\x03\x02\x00\xef\x9a\x25\x99\x00\x00\x00\x00\x49\x45\x4e\x44"
        "\xae\x42\x60\x82";
    static WCHAR value[32768];
    DWORD n = GetEnvironmentVariableW(L"TEST_ZARYA_CLIP_STUB_7139", value, 32768);
    if (!out || capacity != 8388608 || !n || n >= 32768) return -1;
    if (n == 1) {
        static int calls;
        ++calls;
        switch (value[0]) {
        case 'S':
            if (calls != 1) return -1;
            memcpy(out, png, sizeof(png) - 1);
            return sizeof(png) - 1;
        case 'P':
            memcpy(out, png, sizeof(png) - 1);
            return sizeof(png) - 1;
        case '0': return 0;
        case '2': return -2;
        default: return -1;
        }
    }
    /* LF-separated absolute file names, without a trailing NUL or LF. */
    int bytes = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, value, (int)n,
                                    (char *)out, (int)capacity, NULL, NULL);
    return bytes ? -(100 + bytes) : -1;
}
