// SPDX-License-Identifier: Apache-2.0
// With -DZARYA_SUPERVISE_TEST_STUB this checks the supervisor independently;
// the stub is TEST ONLY and does not isolate the executed program.
#define _GNU_SOURCE
#include "../posix/supervise_linux.h"
#include "../posix/sandbox_linux.h"
#include <errno.h>
#include <fcntl.h>
#include <linux/landlock.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <sys/timerfd.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <unistd.h>

#ifdef ZARYA_SUPERVISE_TEST_STUB
int zarya_linux_sandbox_exec(int project, const int *inputs, size_t ninputs,
    const int *trusted, size_t ntrusted, int status, const char *program, char *const argv[]) {
    (void)project; (void)inputs; (void)ninputs; (void)trusted; (void)ntrusted; (void)status;
    if (!strcmp(argv[2],"setupfail")) return -1;
    char *const env[]={"LANG=C",NULL};
    execve(program,argv,env); return -1;
}
#endif
static void check(int ok,const char *name) { if (!ok) { fprintf(stderr,"FAIL: %s errno=%d\n",name,errno); exit(1); } }
static int child(const char *mode) {
    if (!strcmp(mode,"ok")) {
        char ch;
        if (read(0,&ch,1)!=0) return 81;
        if (write(1,"hello",5)!=5 || write(2,"warn",4)!=4) return 82;
        return 7;
    }
    if (!strcmp(mode,"spin")) { for (;;) {} }
    if (!strcmp(mode,"flood") || !strcmp(mode,"flood-err")) {
        char b[4096]; memset(b,'x',sizeof b);
        int fd=!strcmp(mode,"flood") ? 1 : 2;
        for (;;) if (write(fd,b,sizeof b)<0) return 83;
    }
    if (!strcmp(mode,"signal")) { __builtin_trap(); }
    if (!strcmp(mode,"memory")) {
        void *m=mmap(NULL,512u*1024u*1024u,PROT_READ|PROT_WRITE,MAP_PRIVATE|MAP_ANONYMOUS,-1,0);
        if (m!=MAP_FAILED) return 84;
        return 0;
    }
    return 85;
}
static int fd_count(void) {
    int count=0;
    for (int fd=0;fd<1024;fd++) if (fcntl(fd,F_GETFD)>=0) count++;
    return count;
}
static struct zarya_supervise_result run(int root,int *trusted,const char *exe,const char *mode,
                                         uint64_t ms,int cancel,size_t cap) {
    unsigned char out[8192], err[8192];
    struct zarya_supervise_result r;
    char *args[]={(char *)exe,(char *)"child",(char *)mode,NULL};
    int before=fd_count();
    int rc=zarya_supervise_linux(root,NULL,0,trusted,4,exe,args,ms,64u*1024u*1024u,cancel,
                                 out,cap,err,sizeof err,&r);
    check(rc==0,"supervisor call");
    check(fd_count()==before,"descriptor leak");
    if (r.kind==ZARYA_RUN_EXITED && !strcmp(mode,"ok"))
        check(r.exec_confirmed && r.code==7 && r.stdout_len==5 && r.stderr_len==4 &&
              !memcmp(out,"hello",5) && !memcmp(err,"warn",4),"capture and status");
    return r;
}
int main(int argc,char **argv) {
    if (argc==3 && !strcmp(argv[1],"child")) return child(argv[2]);
    char exe[4096]; check(realpath(argv[0],exe)!=NULL,"executable path");
    char temp[]="/tmp/zarya-supervise-XXXXXX"; check(mkdtemp(temp)!=NULL,"temporary project");
    int root=open(temp,O_PATH|O_DIRECTORY), trusted[]={open(exe,O_PATH),
        open("/lib64/ld-linux-x86-64.so.2",O_PATH),
        open("/lib/x86_64-linux-gnu/libc.so.6",O_PATH),open("/etc/ld.so.cache",O_PATH)};
    check(root>=3 && trusted[0]>=3 && trusted[1]>=3 && trusted[2]>=3 && trusted[3]>=3,"roots");
    // Force pipe creation failure after validation. Existing descriptors stay
    // open even when the soft descriptor ceiling is lowered temporarily.
    struct rlimit original;
    check(!getrlimit(RLIMIT_NOFILE,&original) && original.rlim_cur>=3,"get fd limit");
    struct rlimit limited=original; limited.rlim_cur=3;
    check(!setrlimit(RLIMIT_NOFILE,&limited),"lower fd limit");
    struct zarya_supervise_result failed=run(root,trusted,exe,"ok",3000,-1,8192);
    check(!setrlimit(RLIMIT_NOFILE,&original),"restore fd limit");
    check(failed.kind==ZARYA_RUN_HOST_ERROR && !failed.exec_confirmed,"pipe failure cleanup");
    int abi=(int)syscall(SYS_landlock_create_ruleset,NULL,0,LANDLOCK_CREATE_RULESET_VERSION);
#ifndef ZARYA_SUPERVISE_TEST_STUB
    if (abi<3) {
        struct zarya_supervise_result r=run(root,trusted,exe,"ok",3000,-1,8192);
        check(r.kind==ZARYA_RUN_SETUP_FAILED && !r.exec_confirmed && !r.stdout_len,"unsupported must fail closed");
        puts("PASS: supervisor refuses unavailable Landlock (execution tests not exercised)");
    } else
#else
    (void)abi;
#endif
    {
        struct zarya_supervise_result r=run(root,trusted,exe,"ok",3000,-1,8192);
        check(r.kind==ZARYA_RUN_EXITED,"normal exit");
        r=run(root,trusted,exe,"memory",3000,-1,8192);
        check(r.kind==ZARYA_RUN_EXITED && r.code==0,"address space limit");
        r=run(root,trusted,exe,"spin",150,-1,8192);
        check(r.kind==ZARYA_RUN_TIMEOUT,"deadline");
        r=run(root,trusted,exe,"flood",3000,-1,64);
        check(r.kind==ZARYA_RUN_OUTPUT_LIMIT,"stdout limit");
        r=run(root,trusted,exe,"flood-err",3000,-1,8192);
        check(r.kind==ZARYA_RUN_OUTPUT_LIMIT,"stderr limit");
        r=run(root,trusted,exe,"signal",3000,-1,8192);
        check(r.kind==ZARYA_RUN_SIGNALED && !r.exec_confirmed,"signal status");
        int cancel[2]; check(!pipe(cancel) && write(cancel[1],"x",1)==1,"cancel pipe");
        r=run(root,trusted,exe,"spin",3000,cancel[0],8192);
        check(r.kind==ZARYA_RUN_CANCELLED,"pre-cancellation"); close(cancel[0]); close(cancel[1]);
        int timer=timerfd_create(CLOCK_MONOTONIC,TFD_CLOEXEC);
        struct itimerspec later={.it_value={.tv_nsec=100000000}};
        check(timer>=0 && !timerfd_settime(timer,0,&later,NULL),"cancellation timer");
        r=run(root,trusted,exe,"spin",3000,timer,8192);
        check(r.kind==ZARYA_RUN_CANCELLED,"cancel running child"); close(timer);
        // Check descriptor count after each launch as well as no zombies at
        // the end; exercise both ordinary and forced-stop cleanup repeatedly.
        for (int i=0; i<8; i++) {
            r=run(root,trusted,exe,"ok",3000,-1,8192);
            check(r.kind==ZARYA_RUN_EXITED,"repeated exit");
            r=run(root,trusted,exe,"flood",3000,-1,64);
            check(r.kind==ZARYA_RUN_OUTPUT_LIMIT,"repeated forced stop");
        }
#ifdef ZARYA_SUPERVISE_TEST_STUB
        r=run(root,trusted,exe,"setupfail",3000,-1,8192);
        check(r.kind==ZARYA_RUN_SETUP_FAILED && !r.exec_confirmed,"setup failure handshake");
#endif
        int status; errno=0; check(waitpid(-1,&status,WNOHANG)==-1 && errno==ECHILD,"no unreaped children");
#ifdef ZARYA_SUPERVISE_TEST_STUB
        puts("PASS: supervisor lifecycle with TEST-ONLY unsandboxed stub");
#else
        puts("PASS: supervisor lifecycle with Landlock sandbox");
#endif
    }
    close(root); for (int i=0;i<4;i++) close(trusted[i]); check(!rmdir(temp),"cleanup");
    return 0;
}
