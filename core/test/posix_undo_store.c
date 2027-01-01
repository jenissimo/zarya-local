// SPDX-License-Identifier: Apache-2.0
// Standalone private recovery slot test; all paths are disposable.
#define _GNU_SOURCE 1
#ifdef __APPLE__
#define _DARWIN_C_SOURCE 1
#endif
#include <assert.h>
#include <unistd.h>
#include <errno.h>
static int fail_next_sync;
static int test_fsync(int fd) {
    if (fail_next_sync) { fail_next_sync=0; errno=EIO; return -1; }
    return fsync(fd);
}
#define fsync test_fsync
#include "../posix/session_store.c"
#undef fsync

int main(void) {
    char temp[]="/tmp/zarya-undo-store-XXXXXX";
    assert(mkdtemp(temp));
    char canonical[PATH_MAX], project[512], state[512];
    assert(realpath(temp,canonical));
    int n=snprintf(project,sizeof project,"%s/project",canonical);
    assert(n>0 && (size_t)n<sizeof project);
    n=snprintf(state,sizeof state,"%s/state",canonical);
    assert(n>0 && (size_t)n<sizeof state);
    assert(!mkdir(project,0700) && !mkdir(state,0700));
    assert(!setenv("ZARYA_HOME",state,1) && !chdir(project));
    int root=open(".",O_RDONLY|O_DIRECTORY|O_CLOEXEC);
    assert(root>=0);
    uint8_t cwd[SESSION_PATH];
    int32_t dir=-1;
    assert(zarya_undo_peek(root,&dir,cwd,sizeof cwd)==-1 && dir==-1);
    assert(zarya_session_dir(root,0,cwd,sizeof cwd)==-2);
    int fd=zarya_undo_open(root,&dir,cwd,sizeof cwd);
    assert(fd>=0 && dir>=0 && !strcmp((const char *)cwd,project));
    assert(zarya_undo_read(dir,fd,NULL,0)==0);
    const uint8_t record[]="complete record";
    assert(!zarya_undo_write(dir,fd,record,sizeof record));
    assert(zarya_undo_read(dir,fd,NULL,0)==sizeof record);
    uint8_t out[sizeof record];
    assert(zarya_undo_read(dir,fd,out,sizeof out)==sizeof record && !memcmp(out,record,sizeof out));
    assert(zarya_undo_read(dir,fd,out,sizeof out-1)==-1);
    assert(zarya_undo_write(dir,fd,record,UNDO_LIMIT+1u)==-1);
    fail_next_sync=1;
    assert(zarya_undo_write(dir,fd,record,sizeof record)==-1);
    assert(zarya_undo_read(dir,fd,NULL,0)==0);
    assert(!zarya_undo_write(dir,fd,record,sizeof record));
    int32_t locked_dir=-1;
    assert(zarya_undo_open(root,&locked_dir,cwd,sizeof cwd)==-1 && locked_dir==-1);
    assert(zarya_undo_peek(root,&locked_dir,cwd,sizeof cwd)==-1 && locked_dir==-1);
    assert(!zarya_undo_write(dir,fd,NULL,0));
    assert(zarya_undo_read(dir,fd,NULL,0)==0);
    assert(!zarya_undo_write(dir,fd,record,sizeof record));
    assert(!close(fd));
    fd=zarya_undo_open(root,&locked_dir,cwd,sizeof cwd);
    assert(fd>=0 && locked_dir>=0);
    assert(zarya_undo_read(locked_dir,fd,out,sizeof out)==sizeof record && !memcmp(out,record,sizeof out));
    assert(!close(fd) && !close(locked_dir));
    fd=zarya_undo_peek(root,&locked_dir,cwd,sizeof cwd);
    assert(fd>=0 && locked_dir>=0 && (fcntl(fd,F_GETFL)&O_ACCMODE)==O_RDONLY);
    assert(zarya_undo_read(locked_dir,fd,out,sizeof out)==sizeof record && !memcmp(out,record,sizeof out));
    assert(!close(fd) && !close(locked_dir));
    // The fixed slot may not be redirected or shared through hard links.
    assert(!unlinkat(dir,UNDO_FILE,0));
    assert(!symlinkat("elsewhere",dir,UNDO_FILE));
    assert(zarya_undo_open(root,&locked_dir,cwd,sizeof cwd)==-1);
    assert(zarya_undo_peek(root,&locked_dir,cwd,sizeof cwd)==-1);
    assert(!unlinkat(dir,UNDO_FILE,0));
    int other=openat(dir,"other",O_CREAT|O_EXCL|O_RDWR|O_CLOEXEC,0600);
    assert(other>=0 && !close(other));
    assert(!linkat(dir,"other",dir,UNDO_FILE,0));
    assert(zarya_undo_open(root,&locked_dir,cwd,sizeof cwd)==-1);
    assert(zarya_undo_peek(root,&locked_dir,cwd,sizeof cwd)==-1);
    assert(!unlinkat(dir,UNDO_FILE,0) && !unlinkat(dir,"other",0));
    char store[SESSION_PATH], sessions[512];
    assert(descriptor_path(dir,store));
    assert(!close(dir) && !close(root));
    assert(snprintf(sessions,sizeof sessions,"%s/sessions",state)>0);
    assert(!chdir("/") && !rmdir(store) && !rmdir(sessions) && !rmdir(state) && !rmdir(project) && !rmdir(temp));
    return 0;
}
