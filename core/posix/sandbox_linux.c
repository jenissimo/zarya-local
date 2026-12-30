// SPDX-License-Identifier: Apache-2.0
// Linux x86-64 child-side sandbox. See sandbox_linux.h for the contract.
#define _GNU_SOURCE
#include "sandbox_linux.h"
#include <errno.h>
#include <fcntl.h>
#include <linux/audit.h>
#include <linux/filter.h>
#include <linux/landlock.h>
#include <linux/seccomp.h>
#include <stddef.h>
#include <stdint.h>
#include <sys/prctl.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <unistd.h>

#if !defined(__linux__) || !defined(__x86_64__)
#error This adapter supports Linux x86-64 only
#endif
#ifndef LANDLOCK_ACCESS_FS_REFER
#define LANDLOCK_ACCESS_FS_REFER (1ULL << 13)
#endif
#ifndef LANDLOCK_ACCESS_FS_TRUNCATE
#define LANDLOCK_ACCESS_FS_TRUNCATE (1ULL << 14)
#endif
#define READ_RIGHTS (LANDLOCK_ACCESS_FS_EXECUTE | LANDLOCK_ACCESS_FS_READ_FILE | LANDLOCK_ACCESS_FS_READ_DIR)
#define WRITE_RIGHTS (LANDLOCK_ACCESS_FS_WRITE_FILE | LANDLOCK_ACCESS_FS_REMOVE_DIR | LANDLOCK_ACCESS_FS_REMOVE_FILE | \
    LANDLOCK_ACCESS_FS_MAKE_CHAR | LANDLOCK_ACCESS_FS_MAKE_DIR | LANDLOCK_ACCESS_FS_MAKE_REG | LANDLOCK_ACCESS_FS_MAKE_SOCK | \
    LANDLOCK_ACCESS_FS_MAKE_FIFO | LANDLOCK_ACCESS_FS_MAKE_BLOCK | LANDLOCK_ACCESS_FS_MAKE_SYM | \
    LANDLOCK_ACCESS_FS_REFER | LANDLOCK_ACCESS_FS_TRUNCATE)
#define ALLOW(n) BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, __NR_##n, 0, 1), BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ALLOW)

static int add_rule(int rules, int fd, int system_file) {
    struct stat st;
    if (fd < 3 || fstat(fd, &st) || !S_ISREG(st.st_mode) || (!system_file && st.st_nlink != 1)) return -1;
    struct landlock_path_beneath_attr rule = { .parent_fd = fd,
        .allowed_access = LANDLOCK_ACCESS_FS_READ_FILE | (system_file ? LANDLOCK_ACCESS_FS_EXECUTE : 0) };
    return (int)syscall(SYS_landlock_add_rule, rules, LANDLOCK_RULE_PATH_BENEATH, &rule, 0);
}

// Default EPERM, architecture mismatch kills. clone, clone3, ioctl, socket,
// metadata changes, ptrace, io_uring, mount, namespace and signals are absent.
static int restrict_calls(void) {
    struct sock_filter code[] = {
        BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, arch)),
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, AUDIT_ARCH_X86_64, 1, 0),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_KILL_PROCESS),
        BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, nr)),
        // openat is permitted only with read-only flags. O_TMPFILE contains
        // O_DIRECTORY, which is safe by itself, so test its private bit.
        BPF_JUMP(BPF_JMP | BPF_JEQ | BPF_K, __NR_openat, 0, 4),
        BPF_STMT(BPF_LD | BPF_W | BPF_ABS, offsetof(struct seccomp_data, args[2])),
        BPF_JUMP(BPF_JMP | BPF_JSET | BPF_K, O_WRONLY | O_RDWR | O_CREAT | O_TRUNC | O_APPEND | (O_TMPFILE & ~O_DIRECTORY), 0, 1),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ERRNO | EPERM),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ALLOW),
        ALLOW(read), ALLOW(write), ALLOW(readv), ALLOW(writev), ALLOW(close),
        ALLOW(newfstatat), ALLOW(fstat), ALLOW(stat), ALLOW(lstat),
        ALLOW(lseek), ALLOW(pread64), ALLOW(getdents64),
        ALLOW(access), ALLOW(faccessat), ALLOW(getcwd), ALLOW(chdir), ALLOW(fchdir),
        ALLOW(mmap), ALLOW(mprotect), ALLOW(munmap), ALLOW(brk), ALLOW(madvise),
        ALLOW(rt_sigaction), ALLOW(rt_sigprocmask), ALLOW(rt_sigreturn), ALLOW(sigaltstack),
        ALLOW(arch_prctl), ALLOW(set_tid_address), ALLOW(set_robust_list), ALLOW(rseq),
        ALLOW(getpid), ALLOW(getppid), ALLOW(getuid), ALLOW(geteuid), ALLOW(getgid), ALLOW(getegid),
        ALLOW(clock_gettime), ALLOW(getrandom), ALLOW(uname), ALLOW(sysinfo), ALLOW(getrlimit),
        ALLOW(execve), ALLOW(exit), ALLOW(exit_group),
        BPF_STMT(BPF_RET | BPF_K, SECCOMP_RET_ERRNO | EPERM),
    };
    struct sock_fprog program = { .len = (unsigned short)(sizeof code / sizeof code[0]), .filter = code };
    return prctl(PR_SET_SECCOMP, SECCOMP_MODE_FILTER, &program);
}

// All channels must be pipes with the intended direction; the status pipe
// must not alias an output channel, or data could impersonate setup failure.
static int valid_channels(int status) {
    struct stat info[4];
    int fds[] = {0, 1, 2, status};
    for (int i=0; i<4; i++) {
        int flags=fcntl(fds[i], F_GETFL);
        int direction=i==0 ? O_RDONLY : O_WRONLY;
        if (flags<0 || (flags & O_ACCMODE)!=direction || fstat(fds[i], &info[i]) || !S_ISFIFO(info[i].st_mode)) return 0;
    }
    for (int i=0; i<3; i++) if (info[3].st_dev==info[i].st_dev && info[3].st_ino==info[i].st_ino) return 0;
    return 1;
}

static int prepare_channels(int status) {
    return valid_channels(status) && fcntl(status, F_SETFD, FD_CLOEXEC)==0;
}

int zarya_linux_sandbox_exec(int project, const int *inputs, size_t ninputs,
                             const int *trusted, size_t count, int status, const char *program, char *const argv[]) {
    // This function must be called in a freshly forked, single-threaded child.
    if (project < 3 || status < 3 || status == project || !program || program[0] != '/' || !argv || !argv[0] ||
        count > 64 || !count || !trusted || ninputs > 128 || (ninputs && !inputs)) return -1;
    struct stat st;
    if (fstat(project, &st) || !S_ISDIR(st.st_mode)) return -1;
    // Preopened regular files, sockets and terminals bypass path restrictions.
    if (!prepare_channels(status)) return -1;
    int abi = (int)syscall(SYS_landlock_create_ruleset, NULL, 0, LANDLOCK_CREATE_RULESET_VERSION);
    if (abi < 3) return -1;
    struct landlock_ruleset_attr spec = { .handled_access_fs = READ_RIGHTS | WRITE_RIGHTS };
    int rules = (int)syscall(SYS_landlock_create_ruleset, &spec, sizeof spec, 0);
    if (rules < 0) return -1;
    // Landlock directory grants are recursive and additive. Granting cwd
    // would expose hidden files, backups and unrelated project contents.
    for (size_t i=0; i<ninputs; i++) if (add_rule(rules, inputs[i], 0)) { close(rules); return -1; }
    for (size_t i=0; i<count; i++) if (add_rule(rules, trusted[i], 1)) { close(rules); return -1; }
    if (fchdir(project) || prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) ||
        syscall(SYS_landlock_restrict_self, rules, 0)) { close(rules); return -1; }
    close(rules);
    // Require kernel close_range: failure must not let a secret inherited FD
    // bypass Landlock. No fallback with a guessed file-descriptor ceiling.
    if ((status > 3 && syscall(SYS_close_range, 3u, (unsigned)status - 1u, 0u)) ||
        syscall(SYS_close_range, (unsigned)status + 1u, ~0u, 0u)) return -1;
    if (restrict_calls()) return -1;
    char *const env[] = { "PATH=/usr/bin:/bin", "HOME=/nonexistent", "LANG=C", NULL };
    execve(program, argv, env);
    return -1;
}
