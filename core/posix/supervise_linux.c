// SPDX-License-Identifier: Apache-2.0
#define _GNU_SOURCE
#include "supervise_linux.h"
#include "sandbox_linux.h"
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stdint.h>
#include <string.h>
#include <sys/resource.h>
#include <sys/syscall.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#if !defined(__linux__) || !defined(__x86_64__)
#error Linux x86-64 only
#endif
#define OUT_MAX (1024u*1024u)
static int64_t now_ms(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC,&t)) return -1;
    return (int64_t)t.tv_sec*1000 + t.tv_nsec/1000000;
}
static void close_one(int *fd) { if (*fd>=0) { close(*fd); *fd=-1; } }
static int nonblock(int fd) {
    int flags=fcntl(fd,F_GETFL);
    return flags>=0 && fcntl(fd,F_SETFL,flags|O_NONBLOCK)==0;
}
static int drain(int *fd, unsigned char *buf, size_t cap, size_t *used) {
    unsigned char chunk[4096];
    for (;;) {
        ssize_t n=read(*fd,chunk,sizeof chunk);
        if (n>0) {
            if ((size_t)n>cap-*used) return 1;
            memcpy(buf+*used,chunk,(size_t)n); *used+=(size_t)n;
            continue;
        }
        if (!n) { close_one(fd); return 0; }
        // Return to the deadline/cancellation check even under a signal storm.
        if (errno==EINTR) return 0;
        return errno==EAGAIN || errno==EWOULDBLOCK ? 0 : -1;
    }
}
static int reap(pid_t pid, int *status) {
    for (;;) {
        pid_t r=waitpid(pid,status,0);
        if (r==pid) return 0;
        if (r<0 && errno==EINTR) continue;
        return -1;
    }
}

int zarya_supervise_linux(int project, const int *inputs, size_t ninputs,
    const int *trusted, size_t ntrusted, const char *program, char *const argv[],
    uint64_t timeout_ms, uint64_t memory_bytes, int cancel_fd,
    unsigned char *out, size_t out_cap, unsigned char *err, size_t err_cap,
    struct zarya_supervise_result *result) {
    if (!result || project<3 || !program || program[0]!='/' || !argv || !argv[0] ||
        ninputs>128 || (ninputs && !inputs) || !trusted || !ntrusted || ntrusted>64 ||
        timeout_ms<1 || timeout_ms>3600000 || memory_bytes<16u*1024u*1024u ||
        memory_bytes>UINT64_C(8)*1024*1024*1024 || cancel_fd < -1 ||
        out_cap>OUT_MAX || err_cap>OUT_MAX || (!out && out_cap) || (!err && err_cap)) return -1;
    // Keep all pipe ends >=3. The caller retains its standard streams.
    for (int i=0;i<3;i++) if (fcntl(i,F_GETFD)<0) return -1;
    memset(result,0,sizeof *result);
    result->kind=ZARYA_RUN_HOST_ERROR;
    int p[4][2]={{-1,-1},{-1,-1},{-1,-1},{-1,-1}};
    pid_t pid=-1; int status=0, reaped=0, handshake=0, setup_error=0, child_fd=-1;
    int64_t start=now_ms(); if (start<0) goto cleanup;
    if (cancel_fd>=0) {
        struct pollfd cancel={cancel_fd,POLLIN,0};
        int ready=poll(&cancel,1,0);
        if (ready<0) goto cleanup;
        if (ready) { result->kind=ZARYA_RUN_CANCELLED; goto cleanup; }
    }
    for (int i=0;i<4;i++) if (pipe2(p[i],O_CLOEXEC)) goto cleanup;
    pid=fork(); if (pid<0) goto cleanup;
    if (!pid) {
        // Close opposite ends before installing the three distinct pipes.
        close(p[0][1]); close(p[1][0]); close(p[2][0]); close(p[3][0]);
        if (dup2(p[0][0],0)<0 || dup2(p[1][1],1)<0 || dup2(p[2][1],2)<0) goto child_error;
        struct rlimit memory={ (rlim_t)memory_bytes, (rlim_t)memory_bytes }, core={0,0};
        if (setrlimit(RLIMIT_AS,&memory) || setrlimit(RLIMIT_CORE,&core)) goto child_error;
        zarya_linux_sandbox_exec(project,inputs,ninputs,trusted,ntrusted,p[3][1],program,argv);
child_error:
        ;
        ssize_t sent;
        do { sent=write(p[3][1],"E",1); } while (sent<0 && errno==EINTR);
        _exit(sent==1 ? 125 : 126);
    }
    close_one(&p[0][0]); close_one(&p[0][1]); // no input
    close_one(&p[1][1]); close_one(&p[2][1]); close_one(&p[3][1]);
    // The pipes can all close before waitpid sees the exit. Poll the child
    // directly when available to avoid a fixed delay on short commands.
#ifdef SYS_pidfd_open
    child_fd=(int)syscall(SYS_pidfd_open,pid,0);
#endif
    if (!nonblock(p[1][0]) || !nonblock(p[2][0]) || !nonblock(p[3][0])) goto stop;
    for (;;) {
        int64_t now=now_ms();
        if (now<0) goto stop;
        if (now-start >= (int64_t)timeout_ms) { result->kind=ZARYA_RUN_TIMEOUT; goto stop; }
        struct pollfd fds[5]={{p[1][0],POLLIN,0},{p[2][0],POLLIN,0},{p[3][0],POLLIN,0},
                              {cancel_fd,POLLIN,0},{child_fd,POLLIN,0}};
        int64_t remaining=(int64_t)timeout_ms-(now-start);
        int wait=(int)(remaining<50 ? remaining : 50);
        int rc=poll(fds,5,wait);
        if (rc<0) { if (errno==EINTR) continue; goto stop; }
        if (cancel_fd>=0 && (fds[3].revents & (POLLIN|POLLHUP|POLLERR|POLLNVAL))) {
            result->kind=ZARYA_RUN_CANCELLED; goto stop;
        }
        for (int i=1;i<=2;i++) if (p[i][0]>=0) {
            int d=drain(&p[i][0],i==1?out:err,i==1?out_cap:err_cap,
                        i==1?&result->stdout_len:&result->stderr_len);
            if (d>0) { result->kind=ZARYA_RUN_OUTPUT_LIMIT; goto stop; }
            if (d<0) goto stop;
        }
        if (p[3][0]>=0) {
            unsigned char marker[32]; ssize_t n=read(p[3][0],marker,sizeof marker);
            if (n>0) setup_error=1;
            else if (n==0) { handshake=1; close_one(&p[3][0]); }
            else if (errno!=EINTR && errno!=EAGAIN && errno!=EWOULDBLOCK) goto stop;
        }
        if (!reaped) {
            pid_t w=waitpid(pid,&status,WNOHANG);
            if (w==pid) { reaped=1; close_one(&child_fd); }
            // The caller is required to own reaping. If it lost the child,
            // do not signal a PID which could have already been reused.
            else if (w<0 && errno==ECHILD) goto cleanup;
            else if (w<0 && errno!=EINTR) goto stop;
        }
        if (reaped && p[1][0]<0 && p[2][0]<0 && p[3][0]<0) {
            if (setup_error || !handshake) result->kind=ZARYA_RUN_SETUP_FAILED;
            else if (WIFEXITED(status)) {
                result->exec_confirmed=1; result->kind=ZARYA_RUN_EXITED; result->code=WEXITSTATUS(status);
            } else if (WIFSIGNALED(status)) {
                result->kind=ZARYA_RUN_SIGNALED; result->code=WTERMSIG(status);
            } else result->kind=ZARYA_RUN_HOST_ERROR;
            goto cleanup;
        }
    }
stop:
    if (!reaped && pid>0) {
        if (kill(pid,SIGKILL) && errno!=ESRCH) result->kind=ZARYA_RUN_HOST_ERROR;
        if (reap(pid,&status)) result->kind=ZARYA_RUN_HOST_ERROR;
        reaped=1;
    }
cleanup:
    close_one(&child_fd);
    for (int i=0;i<4;i++) { close_one(&p[i][0]); close_one(&p[i][1]); }
    return 0;
}
