// SPDX-License-Identifier: Apache-2.0
// Linux build profile. The trusted operator selects the Bubblewrap executable
// and the input filenames. Only the command string is supplied by the model.
#define _GNU_SOURCE 1
#include <stdint.h>
#ifdef __linux__
#include "build_seccomp.h"
#include "build_cgroup.h"
#include "supervise_linux.h"
#include <dirent.h>
#include <linux/close_range.h>
#include <signal.h>
#include <sys/signalfd.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/stat.h>

#define BUILD_INPUTS 128
#define BUILD_STREAM 65536
#define BUILD_BUNDLE (16u * 1024u * 1024u)
#define BUILD_ROOTS 256
int zarya_build_mounts_ok(int project, const char *const roots[], size_t nroots);
struct build_run {
    int launcher;
    struct build_group budget;
    sigset_t caller_mask;
    int fds[BUILD_INPUTS + 2]; // seccomp, status, snapshots
    char numbers[BUILD_INPUTS + 2][16];
    char *names[BUILD_INPUTS];
    char *roots[BUILD_ROOTS];
    char *args[(BUILD_INPUTS + BUILD_ROOTS) * 3 + 128];
    size_t count, nroots;
};

// Keep the toolchain separate from kernel modules and WSL host integration.
// Never bind the whole of /usr/lib recursively. Check exactly the same list
// used to construct bwrap's arguments for mount aliases and protected paths.
static int add_root(struct build_run *run, const char *path, int optional) {
    struct stat st;
    if (lstat(path,&st)) return optional && errno == ENOENT;
    if (!S_ISDIR(st.st_mode) || st.st_uid || (st.st_mode & 0022) ||
        run->nroots == BUILD_ROOTS) return 0;
    char *copy = strdup(path);
    if (!copy) return 0;
    run->roots[run->nroots++] = copy;
    return 1;
}

static int toolchain(struct build_run *run, int project) {
    if (!add_root(run,"/usr/bin",0) || !add_root(run,"/usr/lib64",0) ||
        !add_root(run,"/usr/libexec",1) || !add_root(run,"/usr/include",1)) return 0;
    DIR *dir = opendir("/usr/lib");
    if (!dir) return 0;
    int ok = 0;
    for (;;) {
        errno = 0;
        struct dirent *entry = readdir(dir);
        if (!entry) { ok = !errno; break; }
        const char *name = entry->d_name;
        if (*name == '.' || !strcmp(name,"wsl") || !strcmp(name,"modules")) continue;
        struct stat st;
        if (fstatat(dirfd(dir),name,&st,AT_SYMLINK_NOFOLLOW)) break;
        if (!S_ISDIR(st.st_mode)) continue;
        char path[280];
        int n = snprintf(path,sizeof path,"/usr/lib/%s",name);
        if (n < 1 || n >= (int)sizeof path || !add_root(run,path,0)) break;
    }
    closedir(dir);
    return ok && zarya_build_mounts_ok(project,(const char *const *)run->roots,run->nroots);
}

// Resolve the explicitly trusted executable from the root, never from PATH,
// the workspace or a symbolic link. Hold its descriptor through execveat.
static int launcher_fd(int project, char *name) {
    struct stat base, st;
    if (name[0] != '/' || fstat(project, &base) || !S_ISDIR(base.st_mode)) return -1;
    int fd = open("/", O_PATH|O_DIRECTORY|O_CLOEXEC);
    char *part = name + 1;
    for (;;) {
        if (fd < 0) return -1;
        if (fd < 3 || fstat(fd, &st) || (st.st_uid != 0 && st.st_uid != geteuid()) ||
            (st.st_dev == base.st_dev && st.st_ino == base.st_ino)) break;
        if (!part) {
            unsigned char magic[4];
            if (!S_ISREG(st.st_mode) || (st.st_mode & (0022|S_ISUID|S_ISGID)) ||
                pread(fd, magic, sizeof magic, 0) != 4 || memcmp(magic, "\177ELF", 4)) break;
            return fd;
        }
        if (!S_ISDIR(st.st_mode) || ((st.st_mode & 0022) &&
            !(st.st_uid == 0 && (st.st_mode & S_ISVTX)))) break;
        char *slash = strchr(part, '/');
        if (slash) *slash = 0;
        if (!*part || !strcmp(part, ".") || !strcmp(part, "..") || (!slash && strcmp(part,"bwrap"))) break;
        int flags = slash ? O_PATH|O_DIRECTORY : O_RDONLY|O_NONBLOCK;
        int next = openat(fd, part, flags|O_NOFOLLOW|O_CLOEXEC);
        close(fd);
        fd = next;
        part = slash ? slash + 1 : NULL;
    }
    close(fd);
    return -1;
}

static int remember(struct build_run *run, int fd) {
    if (fd < 3 || run->count >= BUILD_INPUTS + 2) {
        if (fd >= 0) close(fd);
        return 0;
    }
    size_t i = run->count++;
    run->fds[i] = fd;
    snprintf(run->numbers[i], sizeof run->numbers[i], "%d", fd);
    return 1;
}

// Each record contains a canonical relative name, LF, decimal length, LF,
// then exactly that many bytes. No staging directory on the host.
static int snapshots(struct build_run *run, const unsigned char *data, size_t size) {
    size_t pos = 0;
    while (pos < size) {
        size_t n = run->count - 2;
        if (n >= BUILD_INPUTS) return 0;
        size_t start = pos, part = 0;
        while (pos < size && data[pos] != '\n') {
            unsigned char c = data[pos++];
            if (c < 32 || c == 127 || c == '\\' || (!part && (c == '/' || c == '.'))) return 0;
            part = c == '/' ? 0 : part+1;
            if (part > 255) return 0;
        }
        size_t length = pos-start;
        if (!part || pos >= size || length > 4096) return 0;
        char *path = malloc(length + 7);
        if (!path) return 0;
        run->names[n] = path;
        memcpy(path,"/work/",6);
        memcpy(path+6,data+start,length);
        path[length+6] = 0;
        for (size_t i=0;i<n;i++) if (!strcmp(run->names[i],path)) return 0;
        pos++;
        size_t bytes = 0, digits = 0;
        while (pos < size && data[pos] != '\n') {
            unsigned char c = data[pos++];
            if (c < '0' || c > '9' || ++digits > 8) return 0;
            bytes = bytes*10 + (c-'0');
        }
        if (!digits || pos >= size || bytes > 8388608 || bytes > size-(pos+1)) return 0;
        pos++;
        int fd = (int)syscall(SYS_memfd_create,"zarya-input",MFD_CLOEXEC);
        if (!remember(run, fd)) return 0;
        while (bytes) {
            ssize_t sent = write(fd, data+pos, bytes);
            if (sent < 0 && errno == EINTR) continue;
            if (sent <= 0) return 0;
            pos += (size_t)sent;
            bytes -= (size_t)sent;
        }
        if (lseek(fd,0,SEEK_SET)) return 0;
    }
    return 1;
}

static void arguments(struct build_run *run, char *command) {
    // Explicitly grant distro toolchain directories only. Nothing in the
    // caller's home, project, /usr/local, /etc, /proc or /sys is mounted.
    char *prefix[] = {
        "bwrap","--unshare-all","--unshare-user","--disable-userns",
        "--die-with-parent","--new-session","--cap-drop","ALL",
        "--clearenv","--setenv","PATH","/usr/bin:/bin","--setenv","HOME","/tmp",
        "--setenv","LC_ALL","C","--setenv","TMPDIR","/tmp","--setenv","PYTHONUTF8","1",
        "--symlink","usr/bin","/bin","--symlink","usr/lib","/lib","--symlink","usr/lib64","/lib64",
        "--dev-bind","/dev/null","/dev/null","--dev-bind","/dev/zero","/dev/zero",
        "--dev-bind","/dev/urandom","/dev/urandom",
        "--size","134217728","--tmpfs","/tmp","--size","268435456","--tmpfs","/work",
        "--seccomp",run->numbers[0],"--json-status-fd",run->numbers[1]
    };
    char *suffix[] = {"--chdir","/work","--remount-ro","/","--",
                      "/usr/bin/bash","--noprofile","--norc","-c",command,NULL};
    _Static_assert(sizeof prefix + sizeof suffix <= 128 * sizeof(char *), "argument space");
    memcpy(run->args,prefix,sizeof prefix);
    size_t at = sizeof prefix / sizeof *prefix;
    for (size_t i=0;i<run->nroots;i++) {
        run->args[at++] = "--ro-bind";
        run->args[at++] = run->roots[i];
        run->args[at++] = run->roots[i];
    }
    for (size_t i=2;i<run->count;i++) {
        run->args[at++] = "--file";
        run->args[at++] = run->numbers[i];
        run->args[at++] = run->names[i-2];
    }
    memcpy(run->args+at,suffix,sizeof suffix);
}

static void launch_build(const void *context, int status) {
    const struct build_run *run = context;
    // The process-pump status pipe is CLOEXEC. Only bwrap receives the
    // policy, own status channel and input snapshots, never the project fd.
    if (status < 3 || !group_enter(&run->budget) || chdir("/") || prctl(PR_SET_NO_NEW_PRIVS,1,0,0,0) ||
        syscall(SYS_close_range,3u,~0u,CLOSE_RANGE_CLOEXEC)) return;
    for (size_t i=0;i<run->count;i++) {
        if (fcntl(run->fds[i], F_SETFD, 0)) return;
    }
    umask(0077);
    struct rlimit files = {256,256}, processes = {64,64}, bytes = {67108864,67108864};
    if (setrlimit(RLIMIT_NOFILE,&files) || setrlimit(RLIMIT_NPROC,&processes) ||
        setrlimit(RLIMIT_FSIZE,&bytes)) return;
    if (sigprocmask(SIG_SETMASK,&run->caller_mask,NULL)) return;
    char *env[] = {"PATH=/usr/bin:/bin","LC_ALL=C",NULL};
    syscall(SYS_execveat,run->launcher,"",run->args,env,AT_EMPTY_PATH);
}

// Require a complete launcher status in addition to the wait result. A
// failed namespace setup must never be reported as a failed project test.
static int confirmed(int fd, int code) {
    char data[4097], tail[64];
    ssize_t n = pread(fd,data,sizeof data-1,0);
    if (n <= 0 || n >= (ssize_t)sizeof data-1 || memchr(data,0,(size_t)n)) return 0;
    data[n] = 0;
    int len = snprintf(tail,sizeof tail,"{ \"exit-code\": %d }\n",code);
    return len > 0 && n > len && !strcmp(data+n-len,tail) &&
        strstr(data,"\"child-pid\":") && strstr(data,"\"pid-namespace\":") &&
        strstr(data,"\"net-namespace\":") && strstr(data,"\"mnt-namespace\":");
}

static int64_t run_build(struct build_run *run, uint32_t seconds, unsigned char *out) {
    unsigned char first[BUILD_STREAM], second[BUILD_STREAM];
    struct zarya_supervise_result result;
    // This client launches synchronously on a single thread. Keep SIGINT
    // blocked until the supervisor has stopped and reaped the launcher.
    // The signal descriptor is private to the host and closed on exec.
    sigset_t interrupts, saved;
    sigemptyset(&interrupts);
    sigaddset(&interrupts,SIGINT);
    if (sigprocmask(SIG_BLOCK,&interrupts,&saved)) return -1;
    run->caller_mask = saved;
    int cancel = signalfd(-1,&interrupts,SFD_NONBLOCK|SFD_CLOEXEC);
    int failure = cancel < 0 || zarya_supervise_isolated_linux(launch_build, run, (uint64_t)seconds*1000,
            UINT64_C(128)*1024*1024, cancel, first, sizeof first, second, sizeof second,
            &result, NULL, 0);
    int interrupted = 0;
    if (cancel >= 0) {
        struct signalfd_siginfo event;
        ssize_t n;
        do { n=read(cancel,&event,sizeof event); } while (n<0 && errno==EINTR);
        interrupted = n==(ssize_t)sizeof event && event.ssi_signo==SIGINT;
        close(cancel);
    }
    if (sigprocmask(SIG_SETMASK,&saved,NULL) || failure || result.kind==ZARYA_RUN_HOST_ERROR) return -1;
    if (interrupted || result.kind==ZARYA_RUN_CANCELLED) return -5;
    if (result.kind == ZARYA_RUN_TIMEOUT) return -3;
    if (result.kind == ZARYA_RUN_OUTPUT_LIMIT) return -4;
    if (result.kind != ZARYA_RUN_EXITED || !result.exec_confirmed ||
        !confirmed(run->fds[1],result.code)) return -2;
    if (result.stdout_len > sizeof first || result.stderr_len > sizeof second) return -1;
    int n = snprintf((char *)out,64,"exit=%d\nstdout:\n",result.code);
    if (n < 1 || n >= 64) return -1;
    memcpy(out+n,first,result.stdout_len);
    n += (int)result.stdout_len;
    memcpy(out+n,"\nstderr:\n",9);
    n += 9;
    memcpy(out+n,second,result.stderr_len);
    return n+(int64_t)result.stderr_len;
}
#endif

int64_t zarya_build_run(int32_t project, const unsigned char *bwrap, uint64_t bwrap_len,
                        const unsigned char *cmd, uint64_t cmd_len, uint32_t timeout_seconds,
                        const unsigned char *bundle, uint64_t size, unsigned char *out, uint64_t cap) {
#ifdef __linux__
    if (!bwrap || !bwrap_len || bwrap_len>4096 || !cmd || !cmd_len || cmd_len>32768 ||
        memchr(bwrap,0,bwrap_len) || memchr(cmd,0,cmd_len) || !timeout_seconds || timeout_seconds>120 ||
        (!bundle && size) || size > BUILD_BUNDLE || !out || cap < 131200 || project < 3) return -1;
    if (!geteuid() || getuid() != geteuid() || getgid() != getegid()) return -2;
    char name[4097], command[32769];
    memcpy(name,bwrap,bwrap_len); name[bwrap_len] = 0;
    memcpy(command,cmd,cmd_len); command[cmd_len] = 0;
    struct build_run run = {0};
    run.launcher = launcher_fd(project,name);
    if (run.launcher < 3) { if (run.launcher >= 0) close(run.launcher); return -2; }
    int64_t result = -2;
    if (toolchain(&run,project) && remember(&run,zarya_build_seccomp_fd()) &&
        remember(&run,(int)syscall(SYS_memfd_create,"zarya-status",MFD_CLOEXEC)) &&
        snapshots(&run,bundle,size)) {
        arguments(&run,command);
        if (group_start(&run.budget,getenv("ZARYA_BUILD_CGROUP"),256)) {
            result = run_build(&run,timeout_seconds,out);
            int status=group_finish(&run.budget);
            if (status<0) result=-2;
            else if (status>0 && result!=-5) result=-6;
        }
    }
    close(run.launcher);
    for (size_t i=0;i<run.count;i++) close(run.fds[i]);
    for (size_t i=0;i<BUILD_INPUTS;i++) free(run.names[i]);
    for (size_t i=0;i<run.nroots;i++) free(run.roots[i]);
    return result;
#else
    (void)project; (void)bwrap; (void)bwrap_len; (void)cmd; (void)cmd_len;
    (void)timeout_seconds; (void)bundle; (void)size; (void)out; (void)cap;
    return -2;
#endif
}
