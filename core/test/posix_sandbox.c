// SPDX-License-Identifier: Apache-2.0
// Compile this harness with ../posix/sandbox_linux.c in a disposable Linux dir.
#define _GNU_SOURCE
#include "../posix/sandbox_linux.h"
#include <errno.h>
#include <fcntl.h>
#include <linux/landlock.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <unistd.h>

static void require(int ok, const char *what) { if (!ok) { perror(what); exit(1); } }
static void file(const char *name, const char *text) {
    int fd=open(name,O_WRONLY|O_CREAT|O_EXCL,0600); require(fd>=0,"create");
    require(write(fd,text,strlen(text))==(ssize_t)strlen(text),"write"); close(fd);
}
int main(int argc, char **argv) {
    if (argc==5 && !strcmp(argv[1],"child")) {
        int fd=open("visible",O_RDONLY);
        char data[9]={0};
        if (fd<0 || read(fd,data,8)!=8 || strcmp(data,"original")) return 20;
        close(fd);
        const char *denied[] = {argv[2], ".", ".env", ".zarya-recovery/previous", "other", "alias", "shared"};
        for (size_t i=0; i<sizeof denied/sizeof denied[0]; i++) {
            errno=0;
            if (open(denied[i],O_RDONLY)>=0 || errno!=EACCES) return 40+(int)i;
        }
        fd=open("visible",O_WRONLY|O_TRUNC); if (fd>=0) return 22;
        fd=open("created",O_WRONLY|O_CREAT,0600); if (fd>=0) return 23;
        if (!chmod("visible",0777)) return 24;
        if (socket(AF_INET,SOCK_STREAM,0)>=0) return 25;
        if (getenv("ZARYA_SANDBOX_SECRET")) return 26;
        char secret_byte;
        errno=0;
        if (read(atoi(argv[3]), &secret_byte, 1)>=0 || errno!=EBADF) return 28;
        errno=0;
        if (write(atoi(argv[4]), "unexpected", 10)>=0 || errno!=EBADF) return 31;
        errno=0;
        if (syscall(SYS_fork)>=0 || errno!=EPERM) return 29;
        errno=0;
        if (syscall(SYS_vfork)>=0 || errno!=EPERM) return 30;
        if (write(1,"restricted\n",11)!=11) return 27;
        return 0;
    }
    require(argc==2,"expected executable path");
    char root[]="/tmp/zarya-sandbox-XXXXXX"; require(mkdtemp(root)!=NULL,"mkdtemp");
    char project[512], secret[512]; snprintf(project,sizeof project,"%s/project",root); snprintf(secret,sizeof secret,"%s/secret",root);
    require(!mkdir(project,0700),"mkdir"); file(secret,"not allowed");
    int cwd=open(".",O_RDONLY|O_DIRECTORY); require(cwd>=0 && !chdir(project),"chdir"); file("visible","original");
    file(".env","not allowed"); file("other","not assigned");
    require(!mkdir(".zarya-recovery",0700),"create recovery");
    file(".zarya-recovery/previous","not allowed");
    require(!symlink(secret,"alias") && !link(secret,"shared"),"create links");
    int dir=open(".",O_PATH|O_DIRECTORY), visible=open("visible",O_PATH), exe=open(argv[1],O_PATH);
    int loader=open("/lib64/ld-linux-x86-64.so.2",O_PATH), libc=open("/lib/x86_64-linux-gnu/libc.so.6",O_PATH);
    int etc=open("/etc/ld.so.cache",O_PATH);
    require(dir>=0 && visible>=0 && loader>=0 && libc>=0 && etc>=0 && exe>=0,"open inputs");
    int inherited=open(secret,O_RDONLY);
    require(inherited>=3 && !setenv("ZARYA_SANDBOX_SECRET","sentinel",1),"sentinels");
    char descriptor[32]; snprintf(descriptor,sizeof descriptor,"%d",inherited);
    int in[2], out[2], err[2], status[2];
    require(!pipe(in) && !pipe(out) && !pipe(err) && !pipe(status),"pipe");
    char status_descriptor[32]; snprintf(status_descriptor,sizeof status_descriptor,"%d",status[1]);
    pid_t pid=fork(); require(pid>=0,"fork");
    if (!pid) {
        if (dup2(in[0],0)<0 || dup2(out[1],1)<0 || dup2(err[1],2)<0) _exit(124);
        int allow[]={loader,libc,etc,exe}; char *args[]={argv[1],"child",secret,descriptor,status_descriptor,NULL};
        zarya_linux_sandbox_exec(dir,&visible,1,allow,4,status[1],argv[1],args);
        _exit(write(status[1],"E",1)==1 ? 125 : 126);
    }
    close(in[0]); close(in[1]); close(out[1]); close(err[1]); close(status[1]);
    char msg[32]={0}, failure=0; ssize_t n=read(status[0],&failure,1); close(status[0]);
    ssize_t got=read(out[0],msg,sizeof msg-1); close(out[0]); close(err[0]);
    int code; require(waitpid(pid,&code,0)==pid && WIFEXITED(code),"waitpid");
    int abi=(int)syscall(SYS_landlock_create_ruleset,NULL,0,LANDLOCK_CREATE_RULESET_VERSION);
    if (abi<3) {
        require(n==1 && failure=='E' && WEXITSTATUS(code)==125,"must refuse unsupported Landlock");
        puts("PASS: unsupported Landlock fails closed (enforcement not exercised)");
    } else {
        if (WEXITSTATUS(code)!=0) fprintf(stderr,"sandbox child exit: %d\n", WEXITSTATUS(code));
        require(n==0 && WEXITSTATUS(code)==0 && got==11 && !strcmp(msg,"restricted\n"),"sandbox enforcement");
        puts("PASS: read, write, metadata, network and environment restrictions");
    }
    int fd=open("visible",O_RDONLY); char bytes[16]={0}; require(fd>=0 && read(fd,bytes,8)==8 && !strcmp(bytes,"original"),"original"); close(fd);
    require(access("created",F_OK)!=0,"unexpected new file");
    require(!unlink("visible") && !unlink(".env") && !unlink("other") && !unlink("alias") && !unlink("shared") &&
            !unlink(".zarya-recovery/previous") && !rmdir(".zarya-recovery"),"clean fixture");
    close(dir); close(visible); close(loader); close(libc); close(etc); close(exe); close(inherited);
    require(!fchdir(cwd),"restore cwd"); close(cwd);
    require(!unlink(secret) && !rmdir(project) && !rmdir(root),"clean root");
    return 0;
}
