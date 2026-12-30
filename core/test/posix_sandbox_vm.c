// SPDX-License-Identifier: Apache-2.0
// Init for the disposable in-memory test machine. Never run as a host tool.
#define _GNU_SOURCE
#include <grp.h>
#include <linux/landlock.h>
#include <stdio.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <unistd.h>

static int run(const char *name) {
    pid_t p = fork();
    if (p < 0) return 0;
    if (p == 0) {
        if (setgroups(0, NULL) || setgid(1000) || setuid(1000)) _exit(120);
        execl(name, name, name, (char *)NULL);
        _exit(121);
    }
    int status = 0;
    if (waitpid(p, &status, 0) != p || !WIFEXITED(status) || WEXITSTATUS(status) != 0) {
        printf("guest failure %s status=%d\n", name, status);
        return 0;
    }
    return 1;
}

int main(void) {
    if (getpid() != 1 || getuid() != 0) return 2;
    setbuf(stdout, NULL);
    long abi = syscall(SYS_landlock_create_ruleset, NULL, 0, LANDLOCK_CREATE_RULESET_VERSION);
    printf("Landlock ABI %ld\n", abi);
    int ok = abi >= 3 && !chmod("/tmp", 01777) && run("/seccomp") && run("/sandbox") && run("/supervise");
    puts(ok ? "ZARYA_GUEST_OK" : "ZARYA_GUEST_FAILED");
    // The test runner owns the VM and stops it after observing the result.
    for (;;) pause();
}
