// SPDX-License-Identifier: Apache-2.0
#ifndef ZARYA_SUPERVISE_LINUX_H
#define ZARYA_SUPERVISE_LINUX_H
#include <stddef.h>
#include <stdint.h>

// Run exactly one sandboxed executable. All descriptors and argv remain owned
// by the caller. stdin is closed immediately (EOF); stdout/stderr are captured
// separately, without NUL termination or terminal-control sanitization.
// timeout_ms: 1..3600000, memory_bytes: 16 MiB..8 GiB (RLIMIT_AS, not RSS).
// Each output buffer is capped at 1 MiB; exceeding either stops the child.
// cancel_fd is -1 or an already-open pollable fd: readable, HUP or error means
// cancel; the supervisor does not consume it. Caller must be sole reaper and
// must prevent concurrent fork/descriptor mutation during this call.
// No child process can be created by the executed program under the adapter.
// The caller owns input policy, trusted file selection, output sanitization and
// total host resource control. RLIMIT_AS and wall time are not a cgroup limit.
// Requires Linux x86-64; setup or unsupported isolation fails closed.
enum zarya_supervise_kind {
    ZARYA_RUN_EXITED=0, ZARYA_RUN_SIGNALED, ZARYA_RUN_SETUP_FAILED,
    ZARYA_RUN_TIMEOUT, ZARYA_RUN_CANCELLED, ZARYA_RUN_OUTPUT_LIMIT, ZARYA_RUN_HOST_ERROR
};
struct zarya_supervise_result {
    enum zarya_supervise_kind kind;
    int code;                // exit status or signal, when applicable
    size_t stdout_len;
    size_t stderr_len;
    int exec_confirmed;      // normal exit with clean close-on-exec handshake
};
int zarya_supervise_linux(int project, const int *inputs, size_t ninputs,
    const int *trusted, size_t ntrusted, const char *program, char *const argv[],
    uint64_t timeout_ms, uint64_t memory_bytes, int cancel_fd,
    unsigned char *out, size_t out_cap, unsigned char *err, size_t err_cap,
    struct zarya_supervise_result *result);
// Returns 0 when result is populated, including setup errors; -1 for invalid
// arguments before spawning. After spawning every exit path kills if necessary
// and reaps the direct child, barring unrecoverable waitpid errors or a task
// stuck indefinitely in uninterruptible kernel sleep. The launch status pipe
// cannot distinguish an unexpected pre-exec signal from a post-exec signal.
#endif
