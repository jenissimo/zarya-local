// SPDX-License-Identifier: Apache-2.0
// Optional cgroup v2 budget for one Linux build. The caller supplies a
// delegated parent outside the sandbox. Never repurpose an existing leaf.
#ifndef ZARYA_BUILD_CGROUP_H
#define ZARYA_BUILD_CGROUP_H
#include <errno.h>
#include <fcntl.h>
#include <linux/magic.h>
#include <linux/openat2.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/random.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/vfs.h>
#include <time.h>
#include <unistd.h>

struct build_group {
    int parent, leaf;
    char name[48];
};

static int group_write(int dir, const char *file, const char *value, size_t len) {
    int fd=openat(dir,file,O_WRONLY|O_CLOEXEC|O_NOFOLLOW);
    if (fd<0) return 0;
    ssize_t n;
    do { n=write(fd,value,len); } while (n<0 && errno==EINTR);
    int closed=close(fd);
    return n==(ssize_t)len && !closed;
}

static int group_event(int dir, const char *file, const char *key) {
    int fd=openat(dir,file,O_RDONLY|O_CLOEXEC|O_NOFOLLOW);
    if (fd<0) return -1;
    char buf[1024];
    ssize_t n=read(fd,buf,sizeof buf-1);
    close(fd);
    if (n<=0 || n==(ssize_t)sizeof buf-1) return -1;
    buf[n]=0;
    size_t k=strlen(key);
    for (char *p=buf; p && *p; ) {
        if (!strncmp(p,key,k) && p[k]==' ' && p[k+1]>='0' && p[k+1]<='9') return p[k+1]!='0';
        p=strchr(p,'\n');
        if (p) ++p;
    }
    return -1;
}

// Return 1 for a kernel OOM, 0 for a clean stop, -1 for a control error.
static int group_finish(struct build_group *g) {
    if (g->parent<0) return 0;
    int status=-1;
    if (g->leaf>=0) {
        if (group_write(g->leaf,"cgroup.kill","1",1)) {
            struct timespec pause={0,10000000};
            for (int i=0;i<100;i++) {
                int alive=group_event(g->leaf,"cgroup.events","populated");
                if (!alive) {
                    status=group_event(g->leaf,"memory.events","oom_kill");
                    break;
                }
                if (alive<0) break;
                nanosleep(&pause,NULL);
            }
        }
        close(g->leaf);
    }
    if (unlinkat(g->parent,g->name,AT_REMOVEDIR)) status=-1;
    close(g->parent);
    g->parent=g->leaf=-1;
    return status;
}

static int group_start(struct build_group *g, const char *path, unsigned mib) {
    g->parent=g->leaf=-1;
    if (!path) return 1;
    static const char prefix[]="/sys/fs/cgroup/";
    if (strncmp(path,prefix,sizeof prefix-1) || !mib || mib>4096) return 0;
    const char *sub=path+sizeof prefix-1;
    if (!*sub || *sub=='/' || *sub=='.' || strstr(sub,"/.") || strstr(sub,"//")) return 0;
    int base=open("/sys/fs/cgroup",O_DIRECTORY|O_RDONLY|O_NOFOLLOW|O_CLOEXEC);
    if (base<0) return 0;
    struct open_how how={.flags=O_DIRECTORY|O_RDONLY|O_CLOEXEC,
        .resolve=RESOLVE_BENEATH|RESOLVE_NO_SYMLINKS|RESOLVE_NO_XDEV};
    int dir=(int)syscall(SYS_openat2,base,sub,&how,sizeof how);
    close(base);
    if (dir<0) return 0;
    struct statfs fs;
    struct stat st;
    uint64_t nonce;
    if (fstatfs(dir,&fs) || fs.f_type!=CGROUP2_SUPER_MAGIC || fstat(dir,&st) ||
        st.st_uid!=geteuid() || (st.st_mode&0022) ||
        getrandom(&nonce,sizeof nonce,0)!=sizeof nonce) {
        close(dir);
        return 0;
    }
    snprintf(g->name,sizeof g->name,"zarya-%016llx",(unsigned long long)nonce);
    if (mkdirat(dir,g->name,0700)) { close(dir); return 0; }
    g->parent=dir;
    g->leaf=openat(dir,g->name,O_DIRECTORY|O_RDONLY|O_CLOEXEC|O_NOFOLLOW);
    char limit[32];
    int len=snprintf(limit,sizeof limit,"%llu",(unsigned long long)mib*1048576);
    if (g->leaf<0 || !group_write(g->leaf,"memory.max",limit,(size_t)len) ||
        !group_write(g->leaf,"memory.swap.max","0",1) ||
        !group_write(g->leaf,"memory.oom.group","1",1) ||
        !group_write(g->leaf,"pids.max","32",2) ||
        !group_write(g->leaf,"cgroup.kill","1",1) ||
        group_event(g->leaf,"memory.events","oom_kill")!=0) {
        group_finish(g);
        return 0;
    }
    return 1;
}

// Only the forked child enters the group. No host-side supervisor or
// unrelated process is charged to the build's memory or PID budget.
static int group_enter(const struct build_group *g) {
    return g->leaf<0 || group_write(g->leaf,"cgroup.procs","0",1);
}
#endif
