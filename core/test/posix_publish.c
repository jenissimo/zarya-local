// SPDX-License-Identifier: Apache-2.0
// Standalone test in a disposable directory. Linux requires openat2 and O_TMPFILE.
#define _GNU_SOURCE 1
#ifdef __APPLE__
#define _DARWIN_C_SOURCE 1
#endif
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <sys/stat.h>
#include <unistd.h>
#include <assert.h>
#include <sys/wait.h>
#include <time.h>

enum fault { NONE, DATA_SYNC, DIRECTORY_SYNC, LATE_ARRIVAL,
             VERSION_INODE, VERSION_CONTENT, VERSION_POST_SWAP };
static const char *version_target;
static enum fault inject;
static int test_sync(int fd) {
    struct stat st;
    assert(!fstat(fd,&st));
    struct stat cwd;
    assert(!stat(".",&cwd));
    int project_dir=S_ISDIR(st.st_mode) && st.st_dev==cwd.st_dev && st.st_ino==cwd.st_ino;
    if ((inject==DATA_SYNC && S_ISREG(st.st_mode)) ||
        (inject==DIRECTORY_SYNC && project_dir)) {
        errno=EIO;
        return -1;
    }
    if ((inject==VERSION_INODE && S_ISREG(st.st_mode)) ||
        (inject==VERSION_POST_SWAP && project_dir)) {
        int other=open("version-other",O_CREAT|O_EXCL|O_WRONLY,0600);
        assert(other>=0 && write(other,"old",3)==3 && close(other)==0);
        assert(!rename("version-other",version_target));
        inject=NONE;
    }
    if (inject==VERSION_CONTENT && S_ISREG(st.st_mode)) {
        int other=open(version_target,O_WRONLY|O_TRUNC);
        assert(other>=0 && write(other,"editor",6)==6 && close(other)==0);
        inject=NONE;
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

// Every successful hold is closed with the public release API.
#ifdef __linux__
static int hold_version(int root, const char *name, const void *expected, size_t n) {
    return zarya_hold_version(root,(const uint8_t *)name,strlen(name),expected,n);
}

static int replace_version(int root, const char *name, int held,
                           const void *old, size_t old_n, const void *data, size_t data_n) {
    uint8_t backup[128]={0};
    int rc=zarya_replace_version_named(root,(const uint8_t *)name,strlen(name),held,
                                       old,old_n,data,data_n,backup,sizeof backup);
    if (rc>=0) {
        char saved[256];
        assert(backup[0] && !strchr((const char *)backup,'/'));
        assert(snprintf(saved,sizeof saved,".zarya-recovery/%s",backup)>0);
        struct stat a,b;
        assert(!lstat(saved,&a) && S_ISREG(a.st_mode));
        if (!rc) assert(!fstat(held,&b) && a.st_dev==b.st_dev && a.st_ino==b.st_ino);
        assert(!unlink(saved));
    }
    return rc;
}

static void create_version(const char *name, const void *data, size_t n, mode_t mode) {
    int fd=open(name,O_CREAT|O_EXCL|O_WRONLY,0600);
    assert(fd>=0);
    size_t pos=0;
    while (pos<n) {
        ssize_t count=write(fd,(const char *)data+pos,n-pos);
        assert(count>0);
        pos+=(size_t)count;
    }
    assert(!fchmod(fd,mode));
    assert(!close(fd));
}

static void version_equals(const char *name, const void *data, size_t n, mode_t mode) {
    struct stat st;
    int fd=open(name,O_RDONLY|O_NOFOLLOW);
    assert(fd>=0 && !fstat(fd,&st) && S_ISREG(st.st_mode));
    assert((st.st_mode & 0777)==mode && st.st_size==(off_t)n);
    unsigned char buf[8192]; size_t pos=0;
    while (pos<n) {
        size_t want=n-pos<sizeof buf ? n-pos : sizeof buf;
        ssize_t count=read(fd,buf,want);
        assert(count>0 && !memcmp(buf,(const char *)data+pos,(size_t)count));
        pos+=(size_t)count;
    }
    assert(!close(fd));
}

static void version_tests(int root) {
    assert(!mkdir(".zarya-recovery",0700));
    create_version("version","old",3,0600);
    int occupied=hold_version(root,"version","old",3);
    assert(occupied>=0 && replace_version(root,"version",occupied,"old",3,"new",3)==-1);
    assert(!rmdir(".zarya-recovery")); // left untouched, no new .gitignore
    version_equals("version","old",3,0600);
    assert(!chmod("version",0400));
    assert(hold_version(root,"version","old",3)==-1);
    assert(replace_version(root,"version",occupied,"old",3,"new",3)==-1);
    version_equals("version","old",3,0400);
    assert(!chmod("version",0600));
    if (!setxattr("version","user.zarya-test","private",7,0)) {
        assert(hold_version(root,"version","old",3)==-1);
        assert(replace_version(root,"version",occupied,"old",3,"new",3)==-1);
        char attr[8]={0};
        assert(getxattr("version","user.zarya-test",attr,sizeof attr)==7 && !memcmp(attr,"private",7));
        version_equals("version","old",3,0600);
    } else assert(errno==ENOTSUP);
    assert(!zarya_release(occupied) && !unlink("version"));
    const mode_t modes[]={0600,0644,0755};
    for (size_t i=0;i<sizeof modes/sizeof modes[0];i++) {
        create_version("version", "old",3,modes[i]);
        int held=hold_version(root,"version","old",3);
        assert(held>=0);
        assert(replace_version(root,"version",held,"old",3,"new",3)==0);
        version_equals("version","new",3,modes[i]);
        assert(!zarya_release(held));
        assert(!unlink("version"));
    }
    // Exercise the public unnamed wrapper as well as the named recovery API.
    create_version("version","old",3,0600);
    int wrapped=hold_version(root,"version","old",3);
    assert(wrapped>=0);
    assert(zarya_replace_version(root,(const uint8_t *)"version",7,wrapped,
        (const uint8_t *)"old",3,(const uint8_t *)"new",3)==0);
    version_equals("version","new",3,0600);
    DIR *recovery=opendir(".zarya-recovery");
    assert(recovery);
    struct dirent *entry; int found=0;
    while ((entry=readdir(recovery))) {
        if (!strcmp(entry->d_name,".") || !strcmp(entry->d_name,"..") ||
            !strcmp(entry->d_name,".gitignore")) continue;
        char saved[512];
        assert(snprintf(saved,sizeof saved,".zarya-recovery/%s",entry->d_name)>0);
        struct stat a,b;
        assert(!lstat(saved,&a) && !fstat(wrapped,&b) && a.st_dev==b.st_dev && a.st_ino==b.st_ino);
        assert(!unlink(saved));
        found++;
    }
    assert(!closedir(recovery) && found==1);
    assert(!zarya_release(wrapped) && !unlink("version"));
    // A pre-existing editor fd continues to target the retained original.
    create_version("version","old",3,0600);
    int editor=open("version",O_WRONLY);
    int prior=hold_version(root,"version","old",3);
    uint8_t backup[128]={0};
    assert(editor>=0 && prior>=0);
    assert(zarya_replace_version_named(root,(const uint8_t *)"version",7,prior,
        (const uint8_t *)"old",3,(const uint8_t *)"new",3,backup,sizeof backup)==0);
    assert(backup[0] && !strchr((const char *)backup,'/'));
    char saved[256];
    assert(snprintf(saved,sizeof saved,".zarya-recovery/%s",backup)>0);
    assert(zarya_recovery_compare(root,(const uint8_t *)"version",7,backup,43)==1);
    assert(zarya_recovery_compare(root,(const uint8_t *)"../version",10,backup,43)==-1);
    assert(zarya_recovery_compare(root,(const uint8_t *)"version",7,backup,42)==-1);
    assert(pwrite(editor,"new",3,0)==3);
    assert(zarya_recovery_compare(root,(const uint8_t *)"version",7,backup,43)==0);
    assert(!rename(saved,"saved-temporary"));
    assert(!symlink("../version",saved));
    assert(zarya_recovery_compare(root,(const uint8_t *)"version",7,backup,43)==-1);
    assert(!unlink(saved) && !rename("saved-temporary",saved));
    assert(lseek(editor,0,SEEK_SET)==0);
    assert(write(editor,"late",4)==4 && !close(editor));
    version_equals(saved,"late",4,0600);
    version_equals("version","new",3,0600);
    assert(!zarya_release(prior) && !unlink(saved) && !unlink("version"));
    // A verified exchange returns the new inode, not a later pathname open.
    create_version("version","old",3,0600);
    prior=hold_version(root,"version","old",3);
    memset(backup,0,sizeof backup);
    uint8_t captured[48], observed[48];
    int published=zarya_replace_version_held(root,(const uint8_t *)"version",7,prior,
        (const uint8_t *)"old",3,(const uint8_t *)"new",3,backup,sizeof backup,captured,sizeof captured,NULL,0);
    assert(published>=0);
    int current=hold_version(root,"version","new",3);
    assert(zarya_undo_version(current,observed,sizeof observed)==1 && !memcmp(captured,observed,sizeof captured));
    assert(current>=0 && zarya_same_version(published,current)==1);
    uint8_t token[48], same[48], other[48];
    assert(zarya_undo_version(published,token,sizeof token)==1);
    assert(zarya_undo_version(current,same,sizeof same)==1 && !memcmp(token,same,sizeof token));
    assert(!zarya_undo_version(current,NULL,sizeof token));
    assert(!zarya_undo_version(current,same,sizeof same-1));
    assert(!zarya_undo_version(-1,same,sizeof same));
    // Same inode and bytes, but a rewrite after approval changes the token.
    static const char hex[]="0123456789abcdef";
    uint8_t required[96], next[48], refused[128]={0};
    for (size_t i=0;i<sizeof token;i++) {
        required[2*i]=(uint8_t)hex[token[i]>>4];
        required[2*i+1]=(uint8_t)hex[token[i]&15];
    }
    int writer=open("version",O_WRONLY|O_CLOEXEC);
    assert(writer>=0);
    struct timespec delay={0,10000000};
    for (int tries=0;tries<200;tries++) {
        assert(pwrite(writer,"new",3,0)==3);
        assert(zarya_undo_version(current,same,sizeof same)==1);
        if (memcmp(token,same,sizeof token)) break;
        assert(!nanosleep(&delay,NULL));
    }
    assert(!close(writer) && memcmp(token,same,sizeof token));
    assert(zarya_replace_version_held(root,(const uint8_t *)"version",7,current,
        (const uint8_t *)"new",3,(const uint8_t *)"old",3,refused,sizeof refused,
        next,sizeof next,required,sizeof required)==-1);
    assert(!refused[0]);
    version_equals("version","new",3,0600);
    assert(!zarya_release(current));
    create_version("version-other","new",3,0600);
    assert(!rename("version-other","version"));
    current=hold_version(root,"version","new",3);
    assert(current>=0 && zarya_same_version(published,current)==0);
    assert(zarya_undo_version(current,other,sizeof other)==1 && memcmp(token,other,sizeof token));
    assert(!link("version","version-link"));
    assert(!zarya_undo_version(current,other,sizeof other));
    assert(!unlink("version-link"));
    assert(snprintf(saved,sizeof saved,".zarya-recovery/%s",backup)>0);
    assert(!zarya_release(current) && !zarya_release(published) && !zarya_release(prior));
    assert(!unlink(saved) && !unlink("version"));
    // An unchanged captured token permits the exchange.
    create_version("version","old",3,0600);
    prior=hold_version(root,"version","old",3);
    assert(prior>=0 && zarya_undo_version(prior,token,sizeof token)==1);
    for (size_t i=0;i<sizeof token;i++) {
        required[2*i]=(uint8_t)hex[token[i]>>4];
        required[2*i+1]=(uint8_t)hex[token[i]&15];
    }
    memset(backup,0,sizeof backup);
    published=zarya_replace_version_held(root,(const uint8_t *)"version",7,prior,
        (const uint8_t *)"old",3,(const uint8_t *)"new",3,backup,sizeof backup,
        captured,sizeof captured,required,sizeof required);
    assert(published>=0);
    version_equals("version","new",3,0600);
    assert(snprintf(saved,sizeof saved,".zarya-recovery/%s",backup)>0);
    assert(!zarya_release(published) && !zarya_release(prior));
    assert(!unlink(saved) && !unlink("version"));
    create_version("version",NULL,0,0600);
    int held=hold_version(root,"version",NULL,0);
    assert(held>=0 && replace_version(root,"version",held,NULL,0,NULL,0)==0);
    version_equals("version",NULL,0,0600);
    assert(!zarya_release(held) && !unlink("version"));

    size_t n=Z_PUBLISH_LIMIT;
    unsigned char *old=malloc(n), *fresh=malloc(n);
    assert(old && fresh);
    for (size_t i=0;i<n;i++) { old[i]=(unsigned char)i; fresh[i]=(unsigned char)(i^0xa5); }
    create_version("version",old,n,0600);
    held=hold_version(root,"version",old,n);
    assert(held>=0 && replace_version(root,"version",held,old,n,fresh,n)==0);
    version_equals("version",fresh,n,0600);
    assert(!zarya_release(held) && !unlink("version"));
    free(old); free(fresh);

    create_version("version","old",3,0600);
    assert(hold_version(root,"version","wrong",5)==-1);
    held=hold_version(root,"version","old",3);
    assert(held>=0);
    create_version("version-other","old",3,0600);
    assert(!rename("version-other","version"));
    assert(replace_version(root,"version",held,"old",3,"new",3)==-1);
    version_equals("version","old",3,0600);
    assert(!zarya_release(held));
    held=hold_version(root,"version","old",3);
    assert(held>=0);
    int changed=open("version",O_WRONLY|O_TRUNC);
    assert(changed>=0 && write(changed,"editor",6)==6 && !close(changed));
    assert(replace_version(root,"version",held,"old",3,"new",3)==-1);
    version_equals("version","editor",6,0600);
    assert(!zarya_release(held) && !unlink("version"));

    assert(hold_version(root,"missing","old",3)==-1);
    assert(!symlink("../outside/file","version"));
    assert(hold_version(root,"version","old",3)==-1 && !unlink("version"));
    assert(!mkfifo("version",0600));
    assert(hold_version(root,"version","old",3)==-1 && !unlink("version"));
    assert(hold_version(root,"sub","old",3)==-1);
    assert(hold_version(root,"../outside/file","old",3)==-1);
    create_version("version","old",3,0600);
    assert(!link("version","version-other"));
    assert(hold_version(root,"version","old",3)==-1);
    assert(!unlink("version-other"));
    assert(replace_version(root,"version",-1,"old",3,"new",3)==-1);
    held=hold_version(root,"version","old",3);
    assert(held>=0);
    inject=DATA_SYNC;
    assert(replace_version(root,"version",held,"old",3,"new",3)==-1);
    inject=NONE;
    version_equals("version","old",3,0600);
    assert(!zarya_release(held));
    held=hold_version(root,"version","old",3);
    assert(held>=0);
    inject=DIRECTORY_SYNC;
    assert(replace_version(root,"version",held,"old",3,"new",3)>0);
    inject=NONE;
    version_equals("version","new",3,0600);
    assert(!zarya_release(held) && !unlink("version"));

    for (int action=VERSION_INODE;action<=VERSION_POST_SWAP;action++) {
        create_version("version","old",3,0600);
        held=hold_version(root,"version","old",3);
        assert(held>=0);
        version_target="version";
        inject=(enum fault)action;
        int rc=replace_version(root,"version",held,"old",3,"new",3);
        assert(inject==NONE && rc!=0);
        const char *external=action==VERSION_CONTENT ? "editor" : "old";
        version_equals("version",external,strlen(external),0600);
        assert(!zarya_release(held) && !unlink("version"));
    }
    // A staged write that fails its final pre-swap checks is deliberately
    // preserved. Only clean up known fixture data inside this test project.
    DIR *failed=opendir(".zarya-recovery");
    assert(failed);
    int leftovers=0;
    while ((entry=readdir(failed))) {
        if (strncmp(entry->d_name,".zarya-",7)) continue;
        assert(strlen(entry->d_name)==43 && !strcmp(entry->d_name+39,".tmp"));
        char path[128];
        assert(snprintf(path,sizeof path,".zarya-recovery/%s",entry->d_name)>0);
        version_equals(path,"new",3,0600);
        assert(!unlink(path));
        leftovers++;
    }
    assert(!closedir(failed) && leftovers==3);
}

static void created_tests(int root) {
    const uint8_t *path=(const uint8_t *)"created";
    const uint8_t *data=(const uint8_t *)"new";
    uint8_t version[48], current[48], parked_version[48], backup[128]={0}, token[96];
    static const char hex[]="0123456789abcdef";
    assert(zarya_publish_held(root,path,7,data,3,version,47)==-1);
    assert(zarya_publish_held(root,path,7,data,3,NULL,48)==-1);
    inject=DATA_SYNC;
    assert(zarya_publish_held(root,path,7,data,3,version,48)==-1);
    inject=NONE;
    assert(access("created",F_OK)<0 && errno==ENOENT);
    int held=zarya_publish_held(root,path,7,data,3,version,48);
    assert(held>=0 && zarya_undo_version(held,current,48)==1 && !memcmp(version,current,48));
    assert(zarya_publish_held(root,path,7,data,3,current,48)==-1);
    for (size_t i=0;i<48;i++) { token[2*i]=(uint8_t)hex[version[i]>>4]; token[2*i+1]=(uint8_t)hex[version[i]&15]; }
    assert(zarya_park_created(root,path,7,held,data,3,token,95,backup,sizeof backup,parked_version,48)==-1);
    assert(zarya_park_created(root,path,7,held,(const uint8_t *)"bad",3,token,96,backup,sizeof backup,parked_version,48)==-1);
    token[0]=token[0]=='0' ? '1' : '0';
    assert(zarya_park_created(root,path,7,held,data,3,token,96,backup,sizeof backup,parked_version,48)==-1);
    token[0]=(uint8_t)hex[version[0]>>4];
    version_equals("created","new",3,0600);
    char cwd[Z_PATH_MAX+1], secret[Z_PATH_MAX+1];
    assert(getcwd(cwd,sizeof cwd));
    assert(snprintf(secret,sizeof secret,"%s/.zarya-recovery",cwd)>0);
    assert(!setenv("NETRC",secret,1));
    assert(zarya_park_created(root,path,7,held,data,3,token,96,backup,sizeof backup,parked_version,48)==-1);
    assert(!unsetenv("NETRC"));
    assert(zarya_park_created(root,path,7,held,data,3,token,96,backup,sizeof backup,parked_version,48)==0);
    assert(strlen((const char *)backup)==43 && access("created",F_OK)<0 && errno==ENOENT);
    assert(zarya_undo_version(held,current,48)==1 && !memcmp(parked_version,current,48));
    assert(zarya_hold_parked(root,path,7,backup,42,data,3)==-1);
    assert(zarya_hold_parked(root,(const uint8_t *)"../created",10,backup,43,data,3)==-1);
    assert(zarya_hold_parked(root,path,7,backup,43,(const uint8_t *)"bad",3)==-1);
    assert(snprintf(secret,sizeof secret,"%s/.zarya-recovery/%s",cwd,backup)>0);
    assert(!setenv("NETRC",secret,1));
    assert(zarya_hold_parked(root,path,7,backup,43,data,3)==-1);
    assert(!unsetenv("NETRC"));
    int parked=zarya_hold_parked(root,path,7,backup,43,data,3);
    assert(parked>=0 && zarya_same_version(held,parked));
    int fresh=zarya_publish_held(root,path,7,data,3,current,48);
    assert(fresh>=0 && !zarya_same_version(parked,fresh));
    assert(zarya_hold_parked(root,path,7,backup,43,data,3)==-1);
    assert(!zarya_release(fresh) && !unlink("created"));
    assert(!zarya_release(parked) && !zarya_release(held));
    char saved[256];
    assert(snprintf(saved,sizeof saved,".zarya-recovery/%s",backup)>0 && !unlink(saved));

    // Substituting equal bytes at the public name cannot authorize parking.
    held=zarya_publish_held(root,path,7,data,3,version,48);
    assert(held>=0);
    for (size_t i=0;i<48;i++) { token[2*i]=(uint8_t)hex[version[i]>>4]; token[2*i+1]=(uint8_t)hex[version[i]&15]; }
    create_version("created-other","new",3,0600);
    assert(!rename("created-other","created"));
    assert(zarya_park_created(root,path,7,held,data,3,token,96,backup,sizeof backup,parked_version,48)==-1);
    version_equals("created","new",3,0600);
    assert(!zarya_release(held) && !unlink("created"));

    // A post-move flush failure is uncertain and preserves the parked inode.
    held=zarya_publish_held(root,path,7,data,3,version,48);
    assert(held>=0);
    for (size_t i=0;i<48;i++) { token[2*i]=(uint8_t)hex[version[i]>>4]; token[2*i+1]=(uint8_t)hex[version[i]&15]; }
    inject=DIRECTORY_SYNC;
    assert(zarya_park_created(root,path,7,held,data,3,token,96,backup,sizeof backup,parked_version,48)==-2);
    inject=NONE;
    assert(access("created",F_OK)<0 && errno==ENOENT);
    assert(snprintf(saved,sizeof saved,".zarya-recovery/%s",backup)>0);
    version_equals(saved,"new",3,0600);
    assert(!zarya_release(held) && !unlink(saved));
}
#endif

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
#ifdef __linux__
    version_tests(root);
    created_tests(root);
    assert(!unlink(".zarya-recovery/.gitignore"));
    assert(!rmdir(".zarya-recovery"));
#endif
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
