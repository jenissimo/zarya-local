// SPDX-License-Identifier: Apache-2.0
#ifndef ZARYA_SANDBOX_LINUX_H
#define ZARYA_SANDBOX_LINUX_H
#include <stddef.h>
// Invoke only in a single-threaded child, then _exit(nonzero) on any return.
// project sets cwd ONLY and grants no directory or file reads. inputs are
// caller-approved single-link regular file fds (read only, no execution).
// Use the project policy to select them. The host must hold stable versions
// or prepare a private snapshot when concurrent writes are possible.
// trusted is a caller-curated list of open regular file fds for executable,
// loader and system libraries. No directory rules. All supplied fds >=3.
// stdin must be a read-end pipe and stdout/stderr write-end pipes. status is a write-end
// pipe fd >=3 distinct from project and all stdio pipes, reserved for failure reporting by the
// child. It is closed on exec. No other fd survives. program
// is an absolute executable path, argv is NULL-terminated; environment is
// replaced by a fixed minimal one. Landlock ABI >=3 and close_range required.
// Returns -1 on failure, possibly after irreversible restrictions; never retry
// in the parent. On failure the caller must write an error to status and
// _exit; on successful exec the kernel closes status. EOF without an error
// is not sufficient if the child was killed during setup; also check waitpid.
// One process only: fork, vfork, clone and clone3 are denied. This is
// filesystem read-only + network-denied, not a CPU/memory/time limit.
// The selected inodes, pipe endpoints and arguments are visible to the child.
// Path metadata can still be observed with stat/access. The host must choose
// safe inputs and trust anchors and sanitize output.
// Native execution only on Linux x86-64. No guarantee against kernel bugs,
// device-specific issues in allowed paths, or data passed by the parent.
int zarya_linux_sandbox_exec(int project, const int *inputs, size_t ninputs,
                             const int *trusted, size_t count, int status,
                             const char *program, char *const argv[]);
#endif
