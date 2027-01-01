// SPDX-License-Identifier: Apache-2.0
#define _GNU_SOURCE 1
#include <stdint.h>
#ifdef __linux__
#include "supervise_linux.h"
#include <fcntl.h>
#include <linux/landlock.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <unistd.h>

// No PATH, project, environment, ldconfig, ldd or symlink traversal. Only
// root-owned non-writable-by-others ancestors and individual system ELFs.
static int trusted_file(const char *path) {
    if (*path++ != '/') return -1;
    int fd = open("/", O_PATH|O_DIRECTORY|O_CLOEXEC);
    for (;;) {
        struct stat st;
        if (fd < 0) return -1;
        if (fd < 3 || fstat(fd, &st) || st.st_uid != 0 || (st.st_mode & 0022)) break;
        if (!path) {
            unsigned char ident[4];
            if (!S_ISREG(st.st_mode) || (st.st_mode & (S_ISUID|S_ISGID)) ||
                pread(fd, ident, sizeof ident, 0) != 4 || memcmp(ident, "\177ELF", 4)) break;
            return fd;
        }
        if (!S_ISDIR(st.st_mode)) break;
        const char *end = strchr(path, '/');
        size_t length = end ? (size_t)(end-path) : strlen(path);
        char part[256];
        if (!length || length >= sizeof part || path[0] == '.') break;
        memcpy(part, path, length);
        part[length] = 0;
        int flags = end ? O_PATH|O_DIRECTORY : O_RDONLY|O_NONBLOCK;
        int next = openat(fd, part, flags|O_CLOEXEC|O_NOFOLLOW);
        close(fd);
        fd = next;
        path = end ? end+1 : NULL;
    }
    close(fd);
    return -1;
}

// The first argument is an approved system basename. Only the operator
// supplies the fixed extra arguments. The model supplies none of this data.
static int unpack(char *spec, size_t len, char **argv) {
    size_t n = 0;
    for (size_t i = 0; i <= len; i++) {
        if (!i || !spec[i-1]) {
            if (n >= 32) return 0;
            argv[n++] = &spec[i];
        }
    }
    argv[n] = NULL;
    if (strncmp(spec, "/usr/bin/", 9) || !spec[9]) return 0;
    for (size_t i = 9; spec[i]; i++) {
        unsigned char c = spec[i];
        if (!((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9')
            || (i > 9 && strchr("-_.+", c)))) return 0;
    }
    return 1;
}

static int64_t invoke(int project, char **argv, const int *trusted,
                      const unsigned char *data, size_t len, unsigned char *out) {
    unsigned char first[16384], second[16384];
    struct zarya_supervise_result result;
    if (zarya_supervise_stdin_linux(project, NULL, 0, trusted, 3, argv[0], argv,
            5000, UINT64_C(256)*1024*1024, -1, first, sizeof first, second, sizeof second,
            &result, data, len)) return -1;
    switch (result.kind) {
    case ZARYA_RUN_SETUP_FAILED: return -2;
    case ZARYA_RUN_TIMEOUT: return -3;
    case ZARYA_RUN_OUTPUT_LIMIT: return -4;
    case ZARYA_RUN_INPUT_CLOSED: return -5;
    case ZARYA_RUN_EXITED: break;
    default: return -1;
    }
    if (!result.exec_confirmed || result.stdout_len > sizeof first ||
        result.stderr_len > sizeof second) return -1;
    int n = snprintf((char *)out, 64, "exit=%d\nstdout:\n", result.code);
    if (n < 1 || n >= 64) return -1;
    memcpy(out+n, first, result.stdout_len);
    n += (int)result.stdout_len;
    memcpy(out+n, "\nstderr:\n", 9);
    n += 9;
    memcpy(out+n, second, result.stderr_len);
    return n+(int64_t)result.stderr_len;
}
#endif

// The caller owns all buffers. Mode 0 probes the trust roots and ABI only.
// Every invocation reopens and verifies all executable descriptors. The child
// has no Landlock grants for project files. Input is the captured pipe data.
int64_t zarya_filter_run(int32_t project, uint32_t mode, const unsigned char *packed, uint64_t size,
                         const unsigned char *data, uint64_t len, unsigned char *out, uint64_t cap) {
#ifdef __linux__
    if (project < 3 || mode > 1 || !packed || size < 10 || size > 4096 ||
        len > 1048576 || (len && !data) || (mode && (!out || cap < 32896))) return -1;
    if (geteuid() == 0 || syscall(SYS_landlock_create_ruleset, NULL, 0,
                                  LANDLOCK_CREATE_RULESET_VERSION) < 3) return -2;
    char spec[4097], *argv[33];
    memcpy(spec, packed, size);
    spec[size] = 0;
    if (!unpack(spec, size, argv)) return -1;
    int trusted[] = {trusted_file(spec),
                     trusted_file("/usr/lib/x86_64-linux-gnu/libc.so.6"),
                     trusted_file("/usr/lib/x86_64-linux-gnu/ld-linux-x86-64.so.2")};
    int64_t ret = -2;
    if (trusted[0] >= 0 && trusted[1] >= 0 && trusted[2] >= 0 && !faccessat(trusted[0], "", X_OK, AT_EMPTY_PATH))
        ret = mode ? invoke(project, argv, trusted, data, len, out) : 0;
    for (int i = 0; i < 3; i++) if (trusted[i] >= 0) close(trusted[i]);
    return ret;
#else
    (void)project; (void)mode; (void)packed; (void)size;
    (void)data; (void)len; (void)out; (void)cap;
    return -2;
#endif
}
