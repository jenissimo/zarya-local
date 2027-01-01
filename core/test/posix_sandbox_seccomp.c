// SPDX-License-Identifier: Apache-2.0
// Independent seccomp check, including on kernels without Landlock.
#include "../posix/sandbox_linux.c"
#include <stdio.h>
#include <stdlib.h>
#include <sys/socket.h>
#include <sys/wait.h>

int main(void) {
    char folder[]="/tmp/zarya-seccomp-XXXXXX";
    if (!mkdtemp(folder) || chdir(folder)) return 1;
    int fd=open("file",O_CREAT|O_WRONLY|O_EXCL,0600);
    if (fd<0 || write(fd,"ok",2)!=2 || close(fd)) return 2;
    pid_t p=fork();
    if (p<0) return 3;
    if (!p) {
        if (prctl(PR_SET_NO_NEW_PRIVS,1,0,0,0) || restrict_calls()) _exit(4);
        if (socket(AF_INET,SOCK_STREAM,0)>=0) _exit(5);
        if (!chmod("file",0777)) _exit(6);
        if (!unlink("file")) _exit(7);
        if (openat(AT_FDCWD,"file",O_WRONLY)>=0) _exit(10);
        if (openat(AT_FDCWD,"file",O_RDONLY|O_TRUNC)>=0) _exit(11);
        if (openat(AT_FDCWD,"new",O_CREAT|O_RDONLY,0600)>=0) _exit(12);
        if (openat(AT_FDCWD,".",O_TMPFILE|O_RDWR,0600)>=0) _exit(13);
        if (syscall(SYS_fork)>=0 || syscall(SYS_vfork)>=0 || syscall(SYS_clone,17,0,0,0,0)>=0) _exit(14);
        int r=open("file",O_RDONLY); char b[2];
        if (r<0 || read(r,b,2)!=2 || b[0]!='o' || b[1]!='k') _exit(8);
        _exit(0);
    }
    int status=0; struct stat st;
    int ok=waitpid(p,&status,0)==p && WIFEXITED(status) && WEXITSTATUS(status)==0 &&
           !stat("file",&st) && (st.st_mode & 0777)==0600;
    int a[2], b[2], c[2], d[2];
    if (pipe(a) || pipe(b) || pipe(c) || pipe(d)) return 15;
    pid_t check=fork();
    if (check<0) return 16;
    if (!check) {
        if (dup2(a[0],0)<0 || dup2(b[1],1)<0 || dup2(c[1],2)<0) _exit(17);
        if (!valid_channels(d[1]) || valid_channels(d[0]) || valid_channels(b[1])) _exit(18);
        if (dup2(a[1],0)<0 || valid_channels(d[1])) _exit(19);
        if (dup2(a[0],0)<0 || dup2(b[0],1)<0 || valid_channels(d[1])) _exit(20);
        if (dup2(b[1],1)<0 || dup2(c[0],2)<0 || valid_channels(d[1])) _exit(21);
        if (dup2(c[1],2)<0 || !prepare_channels(d[1]) || !(fcntl(d[1],F_GETFD) & FD_CLOEXEC)) _exit(26);
        _exit(0);
    }
    int checked=0;
    ok = ok && waitpid(check,&checked,0)==check && WIFEXITED(checked) && WEXITSTATUS(checked)==0;
    close(a[0]); close(a[1]); close(b[0]); close(b[1]); close(c[0]); close(c[1]); close(d[0]); close(d[1]);
    // Exercise the same filter across a real exec of a normal read utility.
    int output[2]; if (pipe(output)) return 22;
    pid_t cat=fork(); if (cat<0) return 23;
    if (!cat) {
        close(output[0]);
        if (dup2(output[1],1)<0 || prctl(PR_SET_NO_NEW_PRIVS,1,0,0,0) || restrict_calls()) _exit(24);
        char *const args[]={"/usr/bin/cat","file",NULL};
        char *const env[]={"PATH=/usr/bin:/bin","LANG=C",NULL};
        execve(args[0],args,env); _exit(25);
    }
    close(output[1]); char result[8]={0}; ssize_t n=read(output[0],result,sizeof result); close(output[0]);
    int cat_status=0;
    ok = ok && waitpid(cat,&cat_status,0)==cat && WIFEXITED(cat_status) && WEXITSTATUS(cat_status)==0 && n==2 && result[0]=='o' && result[1]=='k';
    if (unlink("file") || chdir("/") || rmdir(folder)) return 27;
    if (!ok) { fprintf(stderr,"seccomp check failed: status=%d\n",status); return 9; }
    puts("PASS: seccomp, pipe direction and real read-only exec");
    return 0;
}
