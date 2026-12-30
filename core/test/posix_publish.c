// SPDX-License-Identifier: Apache-2.0
// Standalone test in a disposable directory. Linux requires openat2 and O_TMPFILE.
#define _GNU_SOURCE 1
#ifdef __APPLE__
#define _DARWIN_C_SOURCE 1
#endif
#include <errno.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>
#include <assert.h>
#include <sys/wait.h>

enum fault { NONE, DATA_SYNC, DIRECTORY_SYNC, LATE_ARRIVAL };
static enum fault inject;
static int test_sync(int fd) {
    struct stat st;
    assert(!fstat(fd,&st));
    if ((inject==DATA_SYNC && S_ISREG(st.st_mode)) ||
        (inject==DIRECTORY_SYNC && S_ISDIR(st.st_mode))) {
        errno=EIO;
        return -1;
    }
    if (inject==LATE_ARRIVAL && S_ISREG(st.st_mode)) {
        int other=open("late",O_CREAT|O_EXCL|O_WRONLY,0600);
        assert(other>=0 && write(other,"editor",6)==6 && close(other)==0);
        inject=NONE;
    }
    return fsync(fd);
}

#define fsync test_sync
#include "../posix/files.c"
#undef fsync

static int32_t put(int root, const char *name, const char *text) {
    return zarya_publish_new(root,(const uint8_t *)name,strlen(name),
                             (const uint8_t *)text,strlen(text));
}

// Two clients start with the same absent destination. Only one can claim
// the name and that client's entire message must be the one on disk.
static void parallel_create(int root) {
    int gate[2];
    assert(!pipe(gate));
    pid_t child=fork();
    assert(child>=0);
    if (!child) {
        char start;
        close(gate[1]);
        if (read(gate[0],&start,1)!=1) _exit(2);
        close(gate[0]);
        int result=put(root,"race","child");
        _exit(result==0 ? 0 : result==-1 ? 1 : 2);
    }
    close(gate[0]);
    assert(write(gate[1],"!",1)==1);
    close(gate[1]);
    int result=put(root,"race","parent"),status;
    assert(waitpid(child,&status,0)==child && WIFEXITED(status));
    assert((result==-1 && WEXITSTATUS(status)==0) || (result==0 && WEXITSTATUS(status)==1));
    char out[8]={0};
    const char *expected=result==0 ? "parent" : "child";
    assert(zarya_inspect(root,0,(const uint8_t *)"race",4,(uint8_t *)out,sizeof out)==(int64_t)strlen(expected));
    assert(!strcmp(out,expected));
    assert(!unlink("race"));
}

int main(void) {
    char tmp[]="/tmp/zarya-publish-XXXXXX";
    assert(mkdtemp(tmp));
    assert(!chdir(tmp));
    assert(!mkdir("project",0700));
    assert(!mkdir("outside",0700));
    assert(!setenv("HOME",tmp,1));
    const char *vars[]={"XDG_CONFIG_HOME","GH_CONFIG_DIR","GOOGLE_APPLICATION_CREDENTIALS",
        "AWS_SHARED_CREDENTIALS_FILE","CLOUDSDK_CONFIG","DOCKER_CONFIG","NETRC",
        "NPM_CONFIG_USERCONFIG","ZARYA_HOME"};
    for (size_t i=0;i<sizeof vars/sizeof vars[0];i++) assert(!unsetenv(vars[i]));
    assert(!chdir("project"));
    assert(!mkdir("sub",0700));
    assert(!symlink("../outside","link"));
    int root=zarya_root();
    assert(root>=0);
    assert(put(root,"sub/cat.txt","hello") == 0);
    assert(put(root,"sub/cat.txt","overwrite") == -1);
    char out[8]={0};
    assert(zarya_inspect(root,0,(const uint8_t *)"sub/cat.txt",11,(uint8_t *)out,sizeof out)==5);
    assert(!memcmp(out,"hello",5));
    assert(put(root,"link/bad","x") == -1);
    assert(put(root,"missing/bad","x") == -1);
    assert(put(root,"../outside/bad","x") == -1);
    assert(put(root,"sub/.hidden","x") == -1);
    assert(put(root,"sub//bad","x") == -1);
    assert(put(root,"sub/\xff","x") == -1);
    assert(zarya_publish_new(root,(const uint8_t *)"zero\0name",9,NULL,0)==-1);
    assert(zarya_publish_new(root,(const uint8_t *)"big",3,(const uint8_t *)"x",Z_PUBLISH_LIMIT+1)==-1);
    assert(!symlink("../outside/file","symlink"));
    assert(put(root,"symlink","x")==-1);
    assert(!unlink("symlink"));
    assert(!mkfifo("pipe",0600));
    assert(put(root,"pipe","x")==-1);
    assert(!unlink("pipe"));
    char secret[512];
    assert(snprintf(secret,sizeof secret,"%s/project/sub/credential",tmp)>0);
    assert(!setenv("NETRC",secret,1));
    assert(put(root,"sub/credential","x")==-1);
    assert(!unsetenv("NETRC"));
    inject=DATA_SYNC;
    assert(put(root,"unpublished","text")==-1);
    assert(access("unpublished",F_OK)==-1 && errno==ENOENT);
    inject=DIRECTORY_SYNC;
    assert(put(root,"uncertain","text")==1);
    inject=NONE;
    assert(put(root,"uncertain","different")==-1);
    assert(zarya_inspect(root,0,(const uint8_t *)"uncertain",9,(uint8_t *)out,sizeof out)==4);
    assert(!memcmp(out,"text",4));
    assert(!unlink("uncertain"));
    inject=LATE_ARRIVAL;
    assert(put(root,"late","agent")==-1 && inject==NONE);
    assert(zarya_inspect(root,0,(const uint8_t *)"late",4,(uint8_t *)out,sizeof out)==6);
    assert(!memcmp(out,"editor",6));
    assert(!unlink("late"));
    parallel_create(root);
    assert(zarya_publish_new(root,(const uint8_t *)"empty",5,NULL,0)==0);
    struct stat st;
    assert(!stat("sub/cat.txt",&st) && (st.st_mode & 0777)==0600 && st.st_nlink==1);
    assert(!zarya_release(root));
    assert(!unlink("sub/cat.txt"));
    assert(!unlink("empty"));
    assert(!unlink("link"));
    assert(!rmdir("sub"));
    assert(!chdir(".."));
    assert(!rmdir("project"));
    assert(!rmdir("outside"));
    assert(!chdir("/"));
    assert(!rmdir(tmp));
    return 0;
}
