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
// The child requests SIGKILL on parent death before sandbox setup; Linux
// ties this to the creating thread. The caller must keep that thread alive.
// No child process can be created by the executed program under the adapter.
// The caller owns input policy, trusted file selection, output sanitization and
// total host resource control. RLIMIT_AS and wall time are not a cgroup limit.
// Requires Linux x86-64; setup or unsupported isolation fails closed.
enum zarya_supervise_kind {
    ZARYA_RUN_EXITED=0, ZARYA_RUN_SIGNALED, ZARYA_RUN_SETUP_FAILED,
    ZARYA_RUN_TIMEOUT, ZARYA_RUN_CANCELLED, ZARYA_RUN_OUTPUT_LIMIT, ZARYA_RUN_HOST_ERROR,
    ZARYA_RUN_INPUT_CLOSED
};
struct zarya_supervise_result {
    enum zarya_supervise_kind kind;
    int code;                // exit status or signal, when applicable
    size_t stdout_len;
    size_t stderr_len;
    int exec_confirmed;      // normal exit with clean close-on-exec handshake
};
// Internal subprocess pump shared by the two isolation adapters. The callback
// runs only in the forked child with stdio pipes ready. It must isolate the
// child and exec, closing all unrelated fds. Any return means setup failed.
// This function is never an FFI entry point or a choice of the model.
int zarya_supervise_isolated_linux(void (*launch)(const void *, int), const void *context,
    uint64_t timeout_ms, uint64_t memory_bytes, int cancel_fd,
    unsigned char *out, size_t out_cap, unsigned char *err, size_t err_cap,
    struct zarya_supervise_result *result, const unsigned char *data, size_t len);
int zarya_supervise_linux(int project, const int *inputs, size_t ninputs,
    const int *trusted, size_t ntrusted, const char *program, char *const argv[],
    uint64_t timeout_ms, uint64_t memory_bytes, int cancel_fd,
    unsigned char *out, size_t out_cap, unsigned char *err, size_t err_cap,
    struct zarya_supervise_result *result);
// The extended call writes up to 1 MiB to stdin while draining both output
// pipes. data is borrowed until return; NULL is allowed only with len == 0.
// It closes stdin after the kernel accepts all bytes. If the child closes its
// input first, unsent bytes are discarded and a normal exit is reported as
// INPUT_CLOSED, with code set to the exit status. Pipe acceptance does not
// prove that the program consumed or interpreted the data. Thread-local
// Maskable signals are briefly blocked in the writing thread while handling
// SIGPIPE; the previous mask and process-wide signal dispositions are retained.
int zarya_supervise_stdin_linux(int project, const int *inputs, size_t ninputs,
    const int *trusted, size_t ntrusted, const char *program, char *const argv[],
    uint64_t timeout_ms, uint64_t memory_bytes, int cancel_fd,
    unsigned char *out, size_t out_cap, unsigned char *err, size_t err_cap,
    struct zarya_supervise_result *result, const unsigned char *data, size_t len);
// Returns 0 when result is populated, including setup errors; -1 for invalid
// arguments before spawning. After spawning every exit path kills if necessary
// and reaps the direct child, barring unrecoverable waitpid errors or a task
// stuck indefinitely in uninterruptible kernel sleep. The launch status pipe
// cannot distinguish an unexpected pre-exec signal from a post-exec signal.
#endif
