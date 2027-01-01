// SPDX-License-Identifier: Apache-2.0
// Borrow clipboard handles only while open. The host owns the output buffer.
#define COBJMACROS
#include <windows.h>
#include <shlobj.h>
#include <stdint.h>
#include <string.h>

// The SDK's gdiplus.h is C++ only. Use the flat GDI+ ABI with version 1.
typedef struct {
    UINT32 version;
    void (WINAPI *debug)(int, char *);
    BOOL suppress_thread, suppress_codecs;
} StartupInput;
typedef struct GpBitmap GpBitmap;
int WINAPI GdiplusStartup(ULONG_PTR *, const StartupInput *, void *);
void WINAPI GdiplusShutdown(ULONG_PTR);
int WINAPI GdipCreateBitmapFromHBITMAP(HBITMAP, HPALETTE, GpBitmap **);
int WINAPI GdipSaveImageToStream(GpBitmap *, IStream *, const CLSID *, const void *);
int WINAPI GdipDisposeImage(GpBitmap *);

enum { MAX_BYTES = 8 * 1024 * 1024, MAX_PIXELS = 16 * 1024 * 1024 };

static uint32_t be32(const BYTE *p) {
    return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) | (p[2] << 8) | p[3];
}

// GlobalSize includes allocator padding. Walk chunk boundaries, never search
// within compressed data for an end marker or copy bytes following IEND.
static int64_t copy_png(BYTE *out, size_t cap, const BYTE *p, size_t size) {
    if (size < 33 || memcmp(p, "\x89PNG\r\n\x1a\n", 8) ||
        be32(p + 8) != 13 || memcmp(p + 12, "IHDR", 4)) return -1;
    uint32_t w = be32(p + 16), h = be32(p + 20);
    if (!w || !h || w > INT32_MAX || h > INT32_MAX) return -1;
    if (w > 32767 || h > 32767 || w > MAX_PIXELS / h) return -2;
    BOOL data = FALSE;
    for (size_t pos = 33; size - pos >= 12;) {
        size_t n = be32(p + pos);
        const BYTE *type = p + pos + 4;
        if (n > size - pos - 12) return -1;
        pos += n + 12;
        if (pos > cap) return -2;
        if (!memcmp(type, "IDAT", 4) && n) data = TRUE;
        if (!memcmp(type, "IEND", 4)) {
            if (n || !data) return -1;
            memcpy(out, p, pos);
            return (int64_t)pos;
        }
    }
    return -1;
}

// Bound the double-NUL list by its allocation even on malformed CF_HDROP.
static int64_t copy_paths(BYTE *out, size_t cap, const BYTE *p, size_t size) {
    DROPFILES d;
    if (size < sizeof d) return -1;
    memcpy(&d, p, sizeof d);
    if (d.pFiles < sizeof d || d.pFiles >= size || (d.fWide && d.pFiles % 2)) return -1;
    size_t pos = d.pFiles, used = 0;
    const size_t step = d.fWide ? sizeof(WCHAR) : 1;
    for (unsigned count = 0; ; ++count) {
        size_t start = pos;
        while (size - pos >= step && (p[pos] || (d.fWide && p[pos + 1]))) {
            pos += step;
            if ((pos - start) / step > 32767) return -2;
        }
        if (size - pos < step) return -1;
        if (pos == start) return count ? -100 - (int64_t)used : -1;
        if (count >= 8) return -2;
        int len = (int)((pos - start) / step);
        pos += step;
        WCHAR converted[32768];
        const WCHAR *path = (const WCHAR *)(p + start);
        if (!d.fWide) {
            len = MultiByteToWideChar(CP_ACP, MB_ERR_INVALID_CHARS,
                                      (LPCSTR)(p + start), len, converted, 32768);
            if (!len) return -1;
            path = converted;
        }
        BOOL drive = len >= 3 && ((path[0] >= 'A' && path[0] <= 'Z') ||
                                  (path[0] >= 'a' && path[0] <= 'z')) &&
                     path[1] == ':' && (path[2] == '\\' || path[2] == '/');
        if (!drive && !(len > 2 && path[0] == '\\' && path[1] == '\\')) return -1;
        for (int i = 0; i < len; ++i) if (path[i] < 32) return -1;
        if (cap - used <= (size_t)(count != 0)) return -2;
        if (count) out[used++] = '\n';
        int bytes = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, path, len,
                                        (LPSTR)(out + used), (int)(cap - used), NULL, NULL);
        if (!bytes) return GetLastError() == ERROR_INSUFFICIENT_BUFFER ? -2 : -1;
        used += bytes;
    }
}

static int64_t copy_bitmap(BYTE *out, size_t cap, HBITMAP bitmap) {
    static const CLSID png = {0x557cf406, 0x1a04, 0x11d3,
                              {0x9a,0x73,0,0,0xf8,0x1e,0xf3,0x2e}};
    BITMAP b;
    if (GetObjectW(bitmap, sizeof b, &b) != sizeof b ||
        b.bmWidth <= 0 || b.bmHeight <= 0) return -1;
    // Bound both GDI+ working storage and the memory stream before encoding.
    if (b.bmWidth > 32767 || b.bmHeight > 32767 ||
        b.bmWidth > MAX_PIXELS / b.bmHeight) return -2;
    StartupInput input = {1, NULL, FALSE, TRUE};
    ULONG_PTR token;
    if (GdiplusStartup(&token, &input, NULL)) return -1;
    GpBitmap *image = NULL;
    IStream *stream = NULL;
    int64_t result = -1;
    if (!GdipCreateBitmapFromHBITMAP(bitmap, NULL, &image) && image &&
        SUCCEEDED(CreateStreamOnHGlobal(NULL, TRUE, &stream)) &&
        !GdipSaveImageToStream(image, stream, &png, NULL)) {
        STATSTG stat;
        LARGE_INTEGER zero = {0};
        ULONG read = 0;
        if (SUCCEEDED(IStream_Stat(stream, &stat, STATFLAG_NONAME))) {
            if (stat.cbSize.QuadPart > cap) result = -2;
            else if (stat.cbSize.QuadPart &&
                     SUCCEEDED(IStream_Seek(stream, zero, STREAM_SEEK_SET, NULL)) &&
                     IStream_Read(stream, out, stat.cbSize.LowPart, &read) == S_OK &&
                     read == stat.cbSize.LowPart) result = read;
        }
    }
    if (stream) IStream_Release(stream);
    if (image) GdipDisposeImage(image);
    GdiplusShutdown(token);
    return result;
}

#ifndef ZARYA_CLIPBOARD_OFFLINE_TEST
int64_t zarya_clip_picture(unsigned char *out, uint64_t capacity) {
    if (!out || !capacity || !OpenClipboard(NULL)) return -1;
    size_t cap = min(capacity, MAX_BYTES);
    UINT format = CF_HDROP;
    int64_t result = -1;
    if (!IsClipboardFormatAvailable(format)) {
        format = RegisterClipboardFormatW(L"PNG");
        if (!format) goto done;
        if (!IsClipboardFormatAvailable(format)) {
            if (!IsClipboardFormatAvailable(CF_BITMAP)) result = 0;
            else result = copy_bitmap(out, cap, (HBITMAP)GetClipboardData(CF_BITMAP));
            goto done;
        }
    }
    HGLOBAL mem = GetClipboardData(format);
    if (mem) {
        const BYTE *p = GlobalLock(mem);
        if (p) {
            size_t size = GlobalSize(mem);
            result = format == CF_HDROP ? copy_paths(out, cap, p, size)
                                       : copy_png(out, cap, p, size);
            GlobalUnlock(mem);
        }
    }
done:
    CloseClipboard();
    return result;
}
#endif
