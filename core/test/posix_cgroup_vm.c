// SPDX-License-Identifier: Apache-2.0
// Run exclusively as a guest fixture under posix_sandbox_vm.c.
#define _GNU_SOURCE
#include "../posix/build_cgroup.h"
#include <stdlib.h>
#include <signal.h>
#include <sys/wait.h>

static const char root[]="/sys/fs/cgroup/test";

static int exercise(int mode) {
    struct build_group g;
    if (!group_start(&g,root,64)) { perror("group_start"); return 0; }
    pid_t pid=fork();
    if (!pid) {
        if (!group_enter(&g)) _exit(101);
        if (!mode) _exit(0);
        alarm(8);
        for (int i=0;i<3;i++) {
            pid_t child=fork();
            if (child<0) _exit(102);
            if (!child) {
                alarm(8);
                if (mode==1) {
                    // Each child fits by itself. Touch each page so that
                    // overcommit cannot turn the check into a virtual mapping.
                    size_t size=28u*1024*1024;
                    volatile unsigned char *block=malloc(size);
                    if (!block) _exit(103);
                    for (size_t j=0;j<size;j+=4096) block[j]=1;
                }
                pause();
                _exit(104);
            }
        }
        if (mode==2) _exit(0);
        pause();
        _exit(105);
    }
    int status=0;
    int waited=pid>0 && waitpid(pid,&status,0)==pid;
    int outcome=group_finish(&g);
    char leaf[128];
    snprintf(leaf,sizeof leaf,"%s/%s",root,g.name);
    if (!waited || !access(leaf,F_OK) || errno!=ENOENT || outcome!=(mode==1)) {
        fprintf(stderr,"budget test mode %d result %d status %d\n",mode,outcome,status);
        return 0;
    }
    if (mode==1) return WIFSIGNALED(status) && WTERMSIG(status)==SIGKILL;
    return WIFEXITED(status) && !WEXITSTATUS(status);
}

int main(void) {
    struct build_group g;
    if (getppid()!=1 || getuid()!=1000 || access("/budget-test",X_OK) ||
        group_start(&g,"/sys/fs/cgroup/test/host",64) ||
        !exercise(0) || !exercise(1) || !exercise(2) || !exercise(0)) return 1;
    puts("PASS: delegated cgroup, aggregate OOM, descendant cleanup and fresh build");
    return 0;
}
