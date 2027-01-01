// SPDX-License-Identifier: Apache-2.0
// Init for the disposable in-memory test machine. Never run as a host tool.
#define _GNU_SOURCE
#include <grp.h>
#include <fcntl.h>
#include <string.h>
#include <linux/landlock.h>
#include <net/if.h>
#include <sys/ioctl.h>
#include <sys/mount.h>
#include <sys/socket.h>
#include <stdio.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <unistd.h>

static int put(const char *path, const char *value) {
    int fd=open(path,O_WRONLY|O_CLOEXEC);
    if (fd<0) { perror(path); return 0; }
    int ok=write(fd,value,strlen(value))==(ssize_t)strlen(value);
    if (!ok) perror(path);
    close(fd);
    return ok;
}

static int run(const char *name) {
    pid_t p = fork();
    if (p < 0) return 0;
    if (p == 0) {
        if (!strcmp(name,"/budget-test") &&
            !put("/sys/fs/cgroup/test/host/cgroup.procs","0")) _exit(122);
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

// No NIC, routes, host shares or disk. The scripted HTTP server is in the
// guest and reachable only over the guest's own loopback interface.
static int client_test(void) {
    if (chmod("/", 0755) || chown("/fixture-home", 1000, 1000) || chmod("/fixture-home", 0700)) return 0;
    struct ifreq link = { .ifr_name = "lo" };
    int fd = socket(AF_INET, SOCK_DGRAM|SOCK_CLOEXEC, 0);
    if (fd < 0 || ioctl(fd, SIOCGIFFLAGS, &link)) return 0;
    link.ifr_flags |= IFF_UP;
    if (ioctl(fd, SIOCSIFFLAGS, &link) || close(fd)) return 0;
    if (mount("proc", "/proc", "proc", MS_NODEV|MS_NOSUID|MS_NOEXEC, NULL)) return 0;
    return run("/filter-test");
}

// Delegate a subtree in this diskless guest only. The test launcher remains
// outside each budgeted leaf and drops all privileges before creating it.
static int budget_test(void) {
    if (mkdir("/sys",0755) || mkdir("/sys/fs",0755) || mkdir("/sys/fs/cgroup",0755) ||
        mount("none","/sys/fs/cgroup","cgroup2",MS_NODEV|MS_NOSUID|MS_NOEXEC,NULL) ||
        !put("/sys/fs/cgroup/cgroup.subtree_control","+memory +pids") ||
        mkdir("/sys/fs/cgroup/test",0755) ||
        !put("/sys/fs/cgroup/test/cgroup.subtree_control","+memory +pids") ||
        mkdir("/sys/fs/cgroup/test/host",0755) ||
        chown("/sys/fs/cgroup/test",1000,1000) ||
        chown("/sys/fs/cgroup/test/cgroup.procs",1000,1000)) {
        perror("guest cgroup setup");
        return 0;
    }
    return run("/budget-test");
}

int main(void) {
    if (getpid() != 1 || getuid() != 0) return 2;
    setbuf(stdout, NULL);
    long abi = syscall(SYS_landlock_create_ruleset, NULL, 0, LANDLOCK_CREATE_RULESET_VERSION);
    printf("Landlock ABI %ld\n", abi);
    int ok = abi >= 3 && !chmod("/tmp", 01777) && run("/seccomp") && run("/sandbox") && run("/supervise");
    if (ok && !access("/filter-test", F_OK)) ok = client_test();
    if (ok) ok = budget_test();
    puts(ok ? "ZARYA_GUEST_OK" : "ZARYA_GUEST_FAILED");
    // The test runner owns the VM and stops it after observing the result.
    for (;;) pause();
}
