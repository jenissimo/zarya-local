// SPDX-License-Identifier: Apache-2.0
// With -DZARYA_SUPERVISE_TEST_STUB this checks the supervisor independently;
// the stub is TEST ONLY and does not isolate the executed program.
#define _GNU_SOURCE
#include "../posix/supervise_linux.h"
#include "../posix/sandbox_linux.h"
#include <errno.h>
#include <fcntl.h>
#include <linux/landlock.h>
#include <poll.h>
#include <stdio.h>
#include <signal.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <sys/prctl.h>
#include <sys/timerfd.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <unistd.h>

#ifdef ZARYA_SUPERVISE_TEST_STUB
static int death_report=-1;
int zarya_linux_sandbox_exec(int project, const int *inputs, size_t ninputs,
    const int *trusted, size_t ntrusted, int status, const char *program, char *const argv[]) {
    (void)project; (void)inputs; (void)ninputs; (void)trusted; (void)ntrusted; (void)status;
    int death=0;
    if (prctl(PR_GET_PDEATHSIG,&death) || death!=SIGKILL) return -1;
    if (!strcmp(argv[2],"setupfail")) return -1;
    if (!strcmp(argv[2],"orphan")) {
        pid_t me=getpid();
        if (write(death_report,&me,sizeof me)!=(ssize_t)sizeof me) return -1;
    }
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
    if (!strcmp(mode,"duplex")) {
        unsigned char buf[4096];
        for (;;) {
            ssize_t n=read(0,buf,sizeof buf);
            if (!n) break;
            if (n<0) return 91;
            for (ssize_t at=0;at<n;) {
                ssize_t done=write(1,buf+at,(size_t)(n-at));
                if (done<=0) return 92;
                at+=done;
            }
        }
        return write(2,"complete",8)==8 ? 0 : 93;
    }
    if (!strcmp(mode,"closein")) { close(0); return write(1,"closed",6)==6 ? 0 : 94; }
    if (!strcmp(mode,"spin") || !strcmp(mode,"orphan")) { for (;;) {} }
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
static struct zarya_supervise_result run_data(int root, int *trusted, const char *exe,
    const char *mode, uint64_t ms, int cancel, const unsigned char *input, size_t len,
    unsigned char *output, size_t capacity) {
    unsigned char err[64]; struct zarya_supervise_result r;
    char *args[]={(char *)exe,(char *)"child",(char *)mode,NULL};
    int before=fd_count();
    int rc=zarya_supervise_stdin_linux(root,NULL,0,trusted,4,exe,args,ms,64u*1024u*1024u,cancel,
                                       output,capacity,err,sizeof err,&r,input,len);
    check(rc==0 && fd_count()==before,"stdin call and descriptors");
    if (!strcmp(mode,"duplex") && r.kind==ZARYA_RUN_EXITED)
        check(r.code==0 && r.exec_confirmed && r.stdout_len==len && r.stderr_len==8 &&
              (!len || !memcmp(output,input,len)) && !memcmp(err,"complete",8),"complete binary duplex");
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
        const size_t size=1024u*1024u;
        unsigned char *input=malloc(size+1), *output=malloc(size);
        check(input && output,"stdin buffers");
        for (size_t i=0;i<size;i++) input[i]=(unsigned char)(i*31u);
        r=run_data(root,trusted,exe,"duplex",10000,-1,input,size,output,size);
        check(r.kind==ZARYA_RUN_EXITED,"1 MiB duplex");
        r=run_data(root,trusted,exe,"duplex",3000,-1,NULL,0,output,size);
        check(r.kind==ZARYA_RUN_EXITED,"empty stdin");
        char *args[]={(char *)exe,(char *)"child",(char *)"duplex",NULL};
        struct zarya_supervise_result invalid;
        check(zarya_supervise_stdin_linux(root,NULL,0,trusted,4,exe,args,3000,64u*1024u*1024u,-1,
              output,size,NULL,0,&invalid,NULL,1)==-1,"null stdin rejected");
        check(zarya_supervise_stdin_linux(root,NULL,0,trusted,4,exe,args,3000,64u*1024u*1024u,-1,
              output,size,NULL,0,&invalid,input,size+1)==-1,"oversized stdin rejected");
        // Default SIGPIPE action verifies that an early close cannot kill the
        // supervisor, including the race between poll and write.
        check(signal(SIGPIPE,SIG_DFL)!=SIG_ERR,"default SIGPIPE");
        for (int i=0;i<10;i++) {
            r=run_data(root,trusted,exe,"closein",3000,-1,input,size,output,size);
            check(r.kind==ZARYA_RUN_INPUT_CLOSED && r.exec_confirmed && r.code==0,"early stdin close");
        }
        // A SIGPIPE already pending for the caller must not be consumed.
        sigset_t pipe_set, previous, pending;
        check(!sigemptyset(&pipe_set) && !sigaddset(&pipe_set,SIGPIPE) &&
              !sigprocmask(SIG_BLOCK,&pipe_set,&previous) && !raise(SIGPIPE),"queue SIGPIPE");
        r=run_data(root,trusted,exe,"closein",3000,-1,input,size,output,size);
        check(r.kind==ZARYA_RUN_INPUT_CLOSED && !sigpending(&pending) &&
              sigismember(&pending,SIGPIPE)==1,"preserve pending SIGPIPE");
        struct timespec zero={0,0};
        check(sigtimedwait(&pipe_set,NULL,&zero)==SIGPIPE && !sigprocmask(SIG_SETMASK,&previous,NULL),
              "restore signal mask");
        r=run_data(root,trusted,exe,"spin",150,-1,input,size,output,size);
        check(r.kind==ZARYA_RUN_TIMEOUT,"blocked stdin deadline");
        int input_timer=timerfd_create(CLOCK_MONOTONIC,TFD_CLOEXEC);
        struct itimerspec input_later={.it_value={.tv_nsec=100000000}};
        check(input_timer>=0 && !timerfd_settime(input_timer,0,&input_later,NULL),"stdin cancellation timer");
        r=run_data(root,trusted,exe,"spin",3000,input_timer,input,size,output,size);
        check(r.kind==ZARYA_RUN_CANCELLED,"blocked stdin cancellation"); close(input_timer);
        free(input); free(output);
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
#ifdef SYS_pidfd_open
        // A separate owner starts the child, then dies. The sandbox test stub
        // exposes the child PID; pidfd becomes readable on death even if the
        // orphan is awaiting its new parent's waitpid.
        int report[2]; check(!pipe2(report,O_CLOEXEC),"parent death pipe");
        death_report=report[1];
        pid_t owner=fork(); check(owner>=0,"parent death fork");
        if (!owner) {
            close(report[0]);
            (void)run(root,trusted,exe,"orphan",10000,-1,8192);
            _exit(1);
        }
        close(report[1]);
        pid_t descendant=0;
        ssize_t got=read(report[0],&descendant,sizeof descendant); close(report[0]);
        check(got==(ssize_t)sizeof descendant && descendant>0,"parent death child ready");
        int death_fd=(int)syscall(SYS_pidfd_open,descendant,0);
        check(death_fd>=0,"parent death pidfd");
        check(!kill(owner,SIGKILL),"kill owner");
        int owner_status=0; check(waitpid(owner,&owner_status,0)==owner,"reap owner");
        struct pollfd death={death_fd,POLLIN,0};
        int stopped=poll(&death,1,3000);
        if (stopped!=1) (void)kill(descendant,SIGKILL);
        close(death_fd);
        check(stopped==1 && (death.revents & POLLIN),"child killed on owner death");
#endif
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
