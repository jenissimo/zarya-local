// SPDX-License-Identifier: Apache-2.0
// Linux x86-64 build-command filter for bubblewrap --seccomp. Include from a
// _GNU_SOURCE translation unit. The returned memfd is CLOEXEC; the launcher
// must explicitly preserve it across exec of bwrap, then close its copy.
// Bubblewrap applies this filter only to its sandboxed child. This filter is
// not a filesystem policy: it depends on the caller's mount/user/pid isolation,
// capability drop, descriptor hygiene and no_new_privs.
#ifndef ZARYA_BUILD_SECCOMP_H
#define ZARYA_BUILD_SECCOMP_H
#if !defined(__linux__) || !defined(__x86_64__)
#error "build seccomp supports Linux x86-64 only"
#endif
#include <errno.h>
#include <fcntl.h>
#include <linux/audit.h>
#include <linux/filter.h>
#include <linux/seccomp.h>
#include <linux/sched.h>
#include <linux/memfd.h>
#include <stddef.h>
#include <stdint.h>
#include <sys/syscall.h>
#include <unistd.h>

#define ZARYA_BUILD_ALLOW(name) \
    BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, __NR_##name, 0, 1), \
    BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ALLOW)

static int zarya_build_seccomp_fd(void) {
    const struct sock_filter code[] = {
        BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, arch)),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, AUDIT_ARCH_X86_64, 1, 0),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_KILL_PROCESS),
        BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, nr)),
        // x32 shares AUDIT_ARCH_X86_64 but has a different syscall table.
        BPF_JUMP(BPF_JMP | BPF_JSET | BPF_K, 0x40000000u, 0, 1),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_KILL_PROCESS),
#ifdef __NR_clone3
        // glibc and runtimes retry clone when clone3 is unavailable.
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, __NR_clone3, 0, 1),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ERRNO | ENOSYS),
#endif
        // Classic clone takes flags directly. Prohibit namespace creation,
        // reparenting and tracing while retaining ordinary fork and threads.
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, __NR_clone, 0, 4),
        BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, args[0])),
        BPF_JUMP(BPF_JMP | BPF_JSET | BPF_K,
                 CLONE_NEWNS | CLONE_NEWCGROUP | CLONE_NEWUTS | CLONE_NEWIPC |
                 CLONE_NEWUSER | CLONE_NEWPID | CLONE_NEWNET | 0x80u |
                 CLONE_PARENT | CLONE_PTRACE | CLONE_UNTRACED, 0, 1),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ERRNO | EPERM),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ALLOW),
        ZARYA_BUILD_ALLOW(read), ZARYA_BUILD_ALLOW(write),
        ZARYA_BUILD_ALLOW(readv), ZARYA_BUILD_ALLOW(writev),
        ZARYA_BUILD_ALLOW(pread64), ZARYA_BUILD_ALLOW(pwrite64),
        ZARYA_BUILD_ALLOW(lseek), ZARYA_BUILD_ALLOW(close),
        ZARYA_BUILD_ALLOW(dup), ZARYA_BUILD_ALLOW(dup2), ZARYA_BUILD_ALLOW(dup3),
        ZARYA_BUILD_ALLOW(fcntl), ZARYA_BUILD_ALLOW(pipe), ZARYA_BUILD_ALLOW(pipe2),
        ZARYA_BUILD_ALLOW(open), ZARYA_BUILD_ALLOW(openat),
        ZARYA_BUILD_ALLOW(stat), ZARYA_BUILD_ALLOW(lstat), ZARYA_BUILD_ALLOW(fstat),
        ZARYA_BUILD_ALLOW(newfstatat), ZARYA_BUILD_ALLOW(statx),
        ZARYA_BUILD_ALLOW(access), ZARYA_BUILD_ALLOW(faccessat),
#ifdef __NR_faccessat2
        ZARYA_BUILD_ALLOW(faccessat2),
#endif
        ZARYA_BUILD_ALLOW(getdents64), ZARYA_BUILD_ALLOW(getcwd),
        ZARYA_BUILD_ALLOW(chdir), ZARYA_BUILD_ALLOW(fchdir), ZARYA_BUILD_ALLOW(readlink), ZARYA_BUILD_ALLOW(readlinkat),
        ZARYA_BUILD_ALLOW(mkdir), ZARYA_BUILD_ALLOW(mkdirat), ZARYA_BUILD_ALLOW(rmdir),
        ZARYA_BUILD_ALLOW(unlink), ZARYA_BUILD_ALLOW(unlinkat), ZARYA_BUILD_ALLOW(rename),
        ZARYA_BUILD_ALLOW(renameat), ZARYA_BUILD_ALLOW(renameat2), ZARYA_BUILD_ALLOW(link),
        ZARYA_BUILD_ALLOW(linkat), ZARYA_BUILD_ALLOW(symlink), ZARYA_BUILD_ALLOW(symlinkat),
        ZARYA_BUILD_ALLOW(chmod), ZARYA_BUILD_ALLOW(fchmod), ZARYA_BUILD_ALLOW(fchmodat),
        ZARYA_BUILD_ALLOW(umask), ZARYA_BUILD_ALLOW(truncate), ZARYA_BUILD_ALLOW(ftruncate),
        ZARYA_BUILD_ALLOW(fsync), ZARYA_BUILD_ALLOW(fdatasync), ZARYA_BUILD_ALLOW(utimensat),
        ZARYA_BUILD_ALLOW(mmap), ZARYA_BUILD_ALLOW(mprotect), ZARYA_BUILD_ALLOW(munmap),
        ZARYA_BUILD_ALLOW(mremap), ZARYA_BUILD_ALLOW(brk), ZARYA_BUILD_ALLOW(madvise),
        ZARYA_BUILD_ALLOW(rt_sigaction), ZARYA_BUILD_ALLOW(rt_sigprocmask),
        ZARYA_BUILD_ALLOW(rt_sigreturn), ZARYA_BUILD_ALLOW(sigaltstack),
        ZARYA_BUILD_ALLOW(kill), ZARYA_BUILD_ALLOW(tkill), ZARYA_BUILD_ALLOW(tgkill),
        ZARYA_BUILD_ALLOW(wait4), ZARYA_BUILD_ALLOW(waitid), ZARYA_BUILD_ALLOW(fork),
        ZARYA_BUILD_ALLOW(vfork), ZARYA_BUILD_ALLOW(execve), ZARYA_BUILD_ALLOW(execveat),
        ZARYA_BUILD_ALLOW(exit), ZARYA_BUILD_ALLOW(exit_group),
        ZARYA_BUILD_ALLOW(getpid), ZARYA_BUILD_ALLOW(getppid), ZARYA_BUILD_ALLOW(gettid),
        ZARYA_BUILD_ALLOW(getuid), ZARYA_BUILD_ALLOW(geteuid), ZARYA_BUILD_ALLOW(getgid), ZARYA_BUILD_ALLOW(getegid),
        ZARYA_BUILD_ALLOW(getgroups), ZARYA_BUILD_ALLOW(getpgrp), ZARYA_BUILD_ALLOW(getpgid),
        ZARYA_BUILD_ALLOW(setpgid), ZARYA_BUILD_ALLOW(setsid), ZARYA_BUILD_ALLOW(getsid),
        ZARYA_BUILD_ALLOW(arch_prctl), ZARYA_BUILD_ALLOW(set_tid_address), ZARYA_BUILD_ALLOW(set_robust_list),
        ZARYA_BUILD_ALLOW(futex), ZARYA_BUILD_ALLOW(sched_yield), ZARYA_BUILD_ALLOW(sched_getaffinity),
        ZARYA_BUILD_ALLOW(clock_gettime), ZARYA_BUILD_ALLOW(clock_getres), ZARYA_BUILD_ALLOW(nanosleep),
        ZARYA_BUILD_ALLOW(clock_nanosleep), ZARYA_BUILD_ALLOW(gettimeofday), ZARYA_BUILD_ALLOW(time),
        ZARYA_BUILD_ALLOW(getrandom), ZARYA_BUILD_ALLOW(uname), ZARYA_BUILD_ALLOW(sysinfo),
        ZARYA_BUILD_ALLOW(getrlimit), ZARYA_BUILD_ALLOW(prlimit64), ZARYA_BUILD_ALLOW(getrusage),
        ZARYA_BUILD_ALLOW(times), ZARYA_BUILD_ALLOW(restart_syscall), ZARYA_BUILD_ALLOW(poll),
        ZARYA_BUILD_ALLOW(ppoll), ZARYA_BUILD_ALLOW(select), ZARYA_BUILD_ALLOW(pselect6),
#ifdef __NR_rseq
        ZARYA_BUILD_ALLOW(rseq),
#endif
#ifdef __NR_close_range
        ZARYA_BUILD_ALLOW(close_range),
#endif
        // Includes all socket calls, ptrace/process_vm, bpf, keyrings, mount,
        // namespace, perf, io_uring, userfaultfd, ioctl and future syscalls.
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ERRNO | EPERM),
    };
    int fd = (int)syscall(__NR_memfd_create, "zarya-build-seccomp", MFD_CLOEXEC);
    if (fd < 0) return -1;
    const unsigned char *bytes = (const unsigned char *)code;
    size_t done = 0;
    while (done < sizeof code) {
        ssize_t n = write(fd, bytes + done, sizeof code - done);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) { close(fd); return -1; }
        done += (size_t)n;
    }
    if (lseek(fd, 0, SEEK_SET) < 0) { close(fd); return -1; }
    return fd;
}
#undef ZARYA_BUILD_ALLOW
#endif
