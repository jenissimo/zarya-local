// SPDX-License-Identifier: Apache-2.0
// Offline only. Compile without the production clipboard entry point.
#define ZARYA_CLIPBOARD_OFFLINE_TEST
#include "../native/clipboard_win.c"
#include <assert.h>

int main(void) {
    BYTE png[4096], out[4096];
    DWORD pixels[4] = {0xff0000, 0xff00, 0xff, 0};
    HBITMAP bitmap = CreateBitmap(2, 2, 1, 32, pixels);
    assert(bitmap);
    int64_t n = copy_bitmap(png, sizeof png, bitmap);
    assert(n > 33 && n < (int64_t)sizeof png);
    assert(copy_bitmap(out, 1, bitmap) == -2);
    DeleteObject(bitmap);
    png[n] = 99;
    assert(copy_png(out, n, png, n + 1) == n);
    assert(!memcmp(out, png, n));
    assert(copy_png(out, n - 1, png, n) == -2);
    BYTE width = png[16];
    png[16] = 1;
    assert(copy_png(out, sizeof out, png, n) == -2);
    png[16] = width;
    for (size_t i = 0; i < (size_t)n; ++i)
        assert(copy_png(out, sizeof out, png, i) == -1);
    memset(png + 33, 255, 4);
    assert(copy_png(out, sizeof out, png, n) == -1);

    struct { DROPFILES d; WCHAR paths[128]; } list = {
        {sizeof(DROPFILES), {0, 0}, FALSE, TRUE}, L"C:\\\u044f.png\0D:\\b.jpg\0"
    };
    const char expected[] = "C:\\\xd1\x8f.png\nD:\\b.jpg";
    const BYTE *data = (const BYTE *)&list;
    size_t size = sizeof expected - 1;
    assert(copy_paths(out, size, data, sizeof list) == -100 - (int64_t)size);
    assert(!memcmp(out, expected, size));
    assert(copy_paths(out, size - 1, data, sizeof list) == -2);
    list.paths[4] = '\n';
    assert(copy_paths(out, sizeof out, data, sizeof list) == -1);
    list.d.fWide = FALSE;
    const char paths[] = "C:\\a\0C:\\b\0C:\\c\0C:\\d\0C:\\e\0C:\\f\0C:\\g\0C:\\h\0C:\\i\0";
    memcpy(list.paths, paths, sizeof paths);
    assert(copy_paths(out, sizeof out, data, sizeof list) == -2);
    assert(copy_paths(out, sizeof out, data, sizeof(DROPFILES) + 5) == -1);
    ((BYTE *)list.paths)[40] = 0;
    assert(copy_paths(out, sizeof out, data, sizeof list) == -139);
    list.d.pFiles = UINT32_MAX;
    assert(copy_paths(out, sizeof out, data, sizeof list) == -1);
    return 0;
}
