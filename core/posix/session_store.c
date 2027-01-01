// SPDX-License-Identifier: Apache-2.0
// Descriptor-anchored private session files for the POSIX project client.
#define _GNU_SOURCE 1
#ifdef __APPLE__
#define _DARWIN_C_SOURCE 1
#endif
#include <sys/types.h>
#include <sys/stat.h>
#include <sys/file.h>
#include <fcntl.h>
#include <unistd.h>
#include <errno.h>
#include <stdint.h>
#include <stdatomic.h>
#include <stddef.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <dirent.h>

#define SESSION_PATH 4096u
#define SESSION_LIMIT (32u * 1024u * 1024u)

static int same_inode(const struct stat *a, const struct stat *b) {
    return a->st_dev == b->st_dev && a->st_ino == b->st_ino;
}
static int safe_dir(const struct stat *s) {
    return S_ISDIR(s->st_mode) && s->st_uid == geteuid() &&
           (s->st_mode & (S_IRWXG | S_IRWXO | S_ISUID | S_ISGID | S_ISVTX)) == 0;
}
static int safe_file(const struct stat *s) {
    return S_ISREG(s->st_mode) && s->st_nlink == 1 && s->st_uid == geteuid() &&
           (s->st_mode & 07777) == 0600 &&
           s->st_size >= 0 && (uint64_t)s->st_size <= SESSION_LIMIT;
}
static int utf8_valid(const unsigned char *s) {
    size_t i=0;
    while (s[i]) {
        unsigned c=s[i++], n; uint32_t v, min;
        if (c<0x80) { if (c<32 || c==127) return 0; continue; }
        if (c>=0xc2 && c<=0xdf) { n=1; v=c&31; min=0x80; }
        else if (c>=0xe0 && c<=0xef) { n=2; v=c&15; min=0x800; }
        else if (c>=0xf0 && c<=0xf4) { n=3; v=c&7; min=0x10000; }
        else return 0;
        while (n--) { unsigned x=s[i++]; if (!x || (x&0xc0)!=0x80) return 0; v=(v<<6)|(x&63); }
        if (v<min || v>0x10ffff || (v>=0xd800 && v<=0xdfff) || (v>=0x80 && v<=0x9f)) return 0;
    }
    return 1;
}
static int clean_path(const char *p) {
    if (!p || p[0]!='/' || !p[1] || strlen(p)>=SESSION_PATH || !utf8_valid((const unsigned char *)p)) return 0;
    const char *s=p+1;
    for (const char *q=s;;q++) {
        if (*q=='\\') return 0;
        if (*q=='/' || !*q) {
            size_t n=(size_t)(q-s);
            if (!n || n>255 || (n==1 && s[0]=='.') || (n==2 && s[0]=='.' && s[1]=='.')) return 0;
            if (!*q) break;
            s=q+1;
        }
    }
    return 1;
}
static int overlaps(const char *a, const char *b) {
    size_t x=strlen(a), y=strlen(b), n=x<y?x:y;
    return !memcmp(a,b,n) && (x==y || (x<y ? b[n]=='/' : a[n]=='/'));
}
static int descriptor_path(int fd, char path[SESSION_PATH]) {
#ifdef __APPLE__
    if (fcntl(fd,F_GETPATH,path)<0) return 0;
#else
    char link[64]; int n=snprintf(link,sizeof link,"/proc/self/fd/%d",fd);
    if (n<0 || (size_t)n>=sizeof link) return 0;
    ssize_t got=readlink(link,path,SESSION_PATH-1);
    if (got<=0 || (size_t)got>=SESSION_PATH-1) return 0;
    path[got]=0;
#endif
    struct stat held, named;
    return clean_path(path) && !fstat(fd,&held) && !lstat(path,&named) && same_inode(&held,&named);
}
static int root_path(int root, char path[SESSION_PATH], struct stat *st) {
    struct stat named;
    if (fstat(root,st) || !S_ISDIR(st->st_mode) || !getcwd(path,SESSION_PATH) || !clean_path(path) ||
        stat(path,&named) || !same_inode(st,&named)) return 0;
    return 1;
}
static int state_path(char path[SESSION_PATH]) {
    const char *specified=getenv("ZARYA_HOME");
    const char *home=getenv("HOME");
    if (specified) {
        if (!clean_path(specified)) return 0;
        memcpy(path,specified,strlen(specified)+1);
    } else {
        if (!clean_path(home)) return 0;
        int n=snprintf(path,SESSION_PATH,"%s/.zarya",home);
        if (n<0 || (size_t)n>=SESSION_PATH) return 0;
    }
    return clean_path(path);
}
// Ancestors may be owned by root or this user. Writable ancestors are accepted
// only when sticky and owned by root or this user (e.g. /tmp). The state and
// descendants always require private ownership and no group/other access.
static int safe_parent(const struct stat *s) {
    if (!S_ISDIR(s->st_mode) || (s->st_uid!=0 && s->st_uid!=geteuid())) return 0;
    return !(s->st_mode & (S_IWGRP|S_IWOTH)) || (s->st_mode & S_ISVTX);
}
static int open_dir_at(int parent, const char *name, int create, int private_dir, int *missing) {
    struct stat before, after;
    if (fstatat(parent,name,&before,AT_SYMLINK_NOFOLLOW)) {
        if (errno!=ENOENT) return -1;
        if (!create) { *missing=1; return -1; }
        if (mkdirat(parent,name,0700) && errno!=EEXIST) return -1;
        if (fstatat(parent,name,&before,AT_SYMLINK_NOFOLLOW)) return -1;
    }
    if (!(private_dir ? safe_dir(&before) : safe_parent(&before))) return -1;
    int fd=openat(parent,name,O_RDONLY|O_DIRECTORY|O_CLOEXEC|O_NOFOLLOW);
    if (fd<0) return -1;
    if (fstat(fd,&after) || !same_inode(&before,&after) ||
        !(private_dir ? safe_dir(&after) : safe_parent(&after))) { close(fd); return -1; }
    return fd;
}
static int open_state(const char *path, int create, int *missing) {
    struct stat project;
    if (stat(".", &project)) return -1;
    char tmp[SESSION_PATH]; memcpy(tmp,path,strlen(path)+1);
    int parent=open("/",O_RDONLY|O_DIRECTORY|O_CLOEXEC);
    if (parent<0) return -1;
    char *part=tmp+1;
    for (;;) {
        char *slash=strchr(part,'/');
        if (slash) *slash=0;
        int child=open_dir_at(parent,part,create,slash==NULL,missing);
        close(parent);
        if (child<0) return -1;
        // Catch aliases, including a case-insensitive spelling of the
        // project directory, before creating anything under that handle.
        struct stat current;
        if (fstat(child,&current) || same_inode(&project,&current)) { close(child); return -1; }
        parent=child;
        if (!slash) break;
        part=slash+1;
    }
    return parent;
}
static int project_name(const struct stat *root, char out[64]) {
    int n=snprintf(out,64,"p-%016llx-%016llx",(unsigned long long)root->st_dev,(unsigned long long)root->st_ino);
    return n>0 && n<64;
}
static int dir_identity(int dir) {
    char state[SESSION_PATH], cwd[SESSION_PATH], path[SESSION_PATH], expected[SESSION_PATH], name[64];
    struct stat root, got, named;
    int fd=open(".",O_RDONLY|O_DIRECTORY|O_CLOEXEC|O_NOFOLLOW);
    if (fd<0) return 0;
    int ok=root_path(fd,cwd,&root) && state_path(state) && !overlaps(cwd,state) && project_name(&root,name);
    close(fd);
    if (!ok || fstat(dir,&got) || !safe_dir(&got) || !descriptor_path(dir,path)) return 0;
    int n=snprintf(expected,sizeof expected,"%s/sessions/%s",state,name);
    if (n<0 || (size_t)n>=sizeof expected || strcmp(path,expected)) return 0;
    int missing=0, parent=open_state(state,0,&missing);
    if (parent<0) return 0;
    int sessions=open_dir_at(parent,"sessions",0,1,&missing);
    close(parent);
    if (sessions<0) return 0;
    int current=open_dir_at(sessions,name,0,1,&missing);
    close(sessions);
    if (current<0) return 0;
    ok=!fstat(current,&named) && same_inode(&got,&named);
    close(current);
    return ok;
}
static int session_name(const uint8_t *name, uint64_t len, char out[71]) {
    if (!name || !len || len>64) return 0;
    for (uint64_t i=0;i<len;i++) {
        unsigned c=name[i];
        if (!((c>='a' && c<='z') || (c>='A' && c<='Z') || (c>='0' && c<='9') || c=='_' || c=='-')) return 0;
        out[i]=(char)c;
    }
    memcpy(out+len,".jsonl",7);
    return 1;
}
static int same_file(int dir, int fd, const char *name, struct stat *held) {
    struct stat named;
    return !fstat(fd,held) && safe_file(held) &&
           !fstatat(dir,name,&named,AT_SYMLINK_NOFOLLOW) && safe_file(&named) && same_inode(held,&named);
}

int32_t zarya_session_dir(int32_t root, uint32_t create, uint8_t *cwd, uint64_t cap) {
    char state[SESSION_PATH], project[SESSION_PATH], name[64], dirpath[SESSION_PATH];
    struct stat st, same;
    if (create>1 || !cwd || cap<SESSION_PATH || !root_path(root,project,&st) ||
        !state_path(state) || overlaps(project,state) || !project_name(&st,name)) return -1;
    int missing=0, statefd=open_state(state,(int)create,&missing);
    if (statefd<0) return missing ? -2 : -1;
    int sessions=open_dir_at(statefd,"sessions",(int)create,1,&missing);
    close(statefd);
    if (sessions<0) return missing ? -2 : -1;
    int dir=open_dir_at(sessions,name,(int)create,1,&missing);
    close(sessions);
    if (dir<0) return missing ? -2 : -1;
    if (!root_path(root,project,&same) || !same_inode(&st,&same) || !descriptor_path(dir,dirpath) ||
        !dir_identity(dir)) { close(dir); return -1; }
    memcpy(cwd,project,strlen(project)+1);
    return dir;
}
int32_t zarya_session_open(int32_t dir, const uint8_t *name, uint64_t len, uint32_t create) {
    char file[71];
    if (create>1 || !session_name(name,len,file) || !dir_identity(dir)) return -1;
    int flags=O_RDWR|O_CLOEXEC|O_NOFOLLOW|O_NONBLOCK;
    struct stat original;
    if (create) flags|=O_CREAT|O_EXCL;
    else if (fstatat(dir,file,&original,AT_SYMLINK_NOFOLLOW) || !safe_file(&original)) return -1;
    int fd=openat(dir,file,flags,0600);
    if (fd<0) return -1;
    struct stat st;
    if (flock(fd,LOCK_EX|LOCK_NB) || !same_file(dir,fd,file,&st) ||
        (!create && !same_inode(&original,&st)) || !dir_identity(dir)) {
        close(fd); return -1;
    }
    return fd;
}

// Return at most 32 candidate names, newest first. This is only a directory
// listing: the caller must open and validate each complete journal before it
// can be offered. Never follow links or create anything while listing.
int64_t zarya_session_list(int32_t dir, uint8_t *out, uint64_t cap) {
    struct candidate { char name[65]; int64_t sec, nsec; } rows[32];
    size_t count=0, seen=0, used=0;
    if (!out || !dir_identity(dir)) return -1;
    int fd=openat(dir,".",O_RDONLY|O_DIRECTORY|O_CLOEXEC|O_NOFOLLOW);
    if (fd<0) return -1;
    DIR *stream=fdopendir(fd);
    if (!stream) { close(fd); return -1; }
    int ok=1;
    struct dirent *entry;
    for (;;) {
        errno=0;
        entry=readdir(stream);
        if (!entry) { if (errno) ok=0; break; }
        if (++seen>4096) { ok=0; break; }
        size_t len=strlen(entry->d_name);
        if (len<7 || len>70 || strcmp(entry->d_name+len-6,".jsonl")) continue;
        size_t n=len-6; char file[71];
        if (entry->d_name[0]=='-' || !session_name((const uint8_t *)entry->d_name,n,file)) continue;
        struct stat st;
        if (fstatat(dir,file,&st,AT_SYMLINK_NOFOLLOW) || !safe_file(&st)) continue;
        struct candidate row;
        memcpy(row.name,entry->d_name,n); row.name[n]=0;
#ifdef __APPLE__
        row.sec=st.st_mtimespec.tv_sec; row.nsec=st.st_mtimespec.tv_nsec;
#else
        row.sec=st.st_mtim.tv_sec; row.nsec=st.st_mtim.tv_nsec;
#endif
        size_t at=0;
        while (at<count && (rows[at].sec>row.sec || (rows[at].sec==row.sec &&
               (rows[at].nsec>row.nsec || (rows[at].nsec==row.nsec && strcmp(rows[at].name,row.name)<0))))) at++;
        if (at>=32) continue;
        if (count<32) count++;
        for (size_t j=count-1;j>at;j--) rows[j]=rows[j-1];
        rows[at]=row;
    }
    if (closedir(stream)) ok=0;
    if (!ok || !dir_identity(dir)) return -1;
    for (size_t i=0;i<count;i++) {
        size_t len=strlen(rows[i].name)+1;
        if (len>cap-used) return -1;
        memcpy(out+used,rows[i].name,len); used+=len;
    }
    return (int64_t)used;
}
int64_t zarya_session_read(int32_t dir, int32_t fd, const uint8_t *name, uint64_t len,
                           uint8_t *out, uint64_t cap) {
    char file[71]; struct stat first,last;
    if (!session_name(name,len,file) || (!out && cap) || cap>SESSION_LIMIT ||
        flock(fd,LOCK_EX|LOCK_NB) || !dir_identity(dir) || !same_file(dir,fd,file,&first)) return -1;
    uint64_t size=(uint64_t)first.st_size;
    if (!cap) return (int64_t)size;
    if (size>cap) return -1;
    uint64_t at=0;
    while (at<size) {
        ssize_t n=pread(fd,out+at,(size_t)(size-at),(off_t)at);
        if (n<0 && errno==EINTR) continue;
        if (n<=0) return -1;
        at+=(uint64_t)n;
    }
    if (!same_file(dir,fd,file,&last) || !dir_identity(dir) || !same_inode(&first,&last) || first.st_size!=last.st_size) return -1;
#ifdef __APPLE__
    if (first.st_mtimespec.tv_sec!=last.st_mtimespec.tv_sec || first.st_mtimespec.tv_nsec!=last.st_mtimespec.tv_nsec ||
        first.st_ctimespec.tv_sec!=last.st_ctimespec.tv_sec || first.st_ctimespec.tv_nsec!=last.st_ctimespec.tv_nsec) return -1;
#else
    if (first.st_mtim.tv_sec!=last.st_mtim.tv_sec || first.st_mtim.tv_nsec!=last.st_mtim.tv_nsec ||
        first.st_ctim.tv_sec!=last.st_ctim.tv_sec || first.st_ctim.tv_nsec!=last.st_ctim.tv_nsec) return -1;
#endif
    return (int64_t)size;
}
int32_t zarya_session_append(int32_t dir, int32_t fd, const uint8_t *name, uint64_t len,
                             uint64_t expected, const uint8_t *data, uint64_t count) {
    char file[71]; struct stat before, after;
    if (!session_name(name,len,file) || (!data && count) || expected>SESSION_LIMIT ||
        count>SESSION_LIMIT-expected || flock(fd,LOCK_EX|LOCK_NB) || !dir_identity(dir) ||
        !same_file(dir,fd,file,&before) || (uint64_t)before.st_size!=expected) return -1;
    uint64_t at=0;
    while (at<count) {
        ssize_t n=pwrite(fd,data+at,(size_t)(count-at),(off_t)(expected+at));
        if (n<0 && errno==EINTR) continue;
        if (n<=0) goto rollback;
        at+=(uint64_t)n;
    }
    if (fsync(fd) || !same_file(dir,fd,file,&after) || (uint64_t)after.st_size!=expected+count || !dir_identity(dir)) goto rollback;
    return 0;
rollback:
    // Do not truncate a different or unexpectedly larger object.
    if (same_file(dir,fd,file,&after) && (uint64_t)after.st_size==expected+at) {
        if (!ftruncate(fd,(off_t)expected)) (void)fsync(fd);
    }
    return -1;
}


// Project-scoped recovery state is separate from conversation transcripts.
// The caller owns both descriptors until it has finished using the slot.
#define UNDO_LIMIT (20u * 1024u * 1024u)
#define UNDO_FILE "recovery.slot"

static int32_t undo_slot(int32_t root, int32_t *directory, uint8_t *cwd, uint64_t cap, int create) {
    if (!directory) return -1;
    *directory=-1;
    int dir=zarya_session_dir(root,create,cwd,cap);
    if (dir<0) return -1;
    int created=0, fd;
    if (create) {
        fd=openat(dir,UNDO_FILE,O_RDWR|O_CREAT|O_EXCL|O_CLOEXEC|O_NOFOLLOW|O_NONBLOCK,0600);
        if (fd>=0) created=1;
        else if (errno==EEXIST) fd=openat(dir,UNDO_FILE,O_RDWR|O_CLOEXEC|O_NOFOLLOW|O_NONBLOCK);
    } else {
        fd=openat(dir,UNDO_FILE,O_RDONLY|O_CLOEXEC|O_NOFOLLOW|O_NONBLOCK);
    }
    if (fd<0) { close(dir); return -1; }
    struct stat st;
    if (flock(fd,LOCK_EX|LOCK_NB) || !dir_identity(dir) || !same_file(dir,fd,UNDO_FILE,&st) ||
        (uint64_t)st.st_size>UNDO_LIMIT || (created && (fsync(fd) || fsync(dir))) ||
        !same_file(dir,fd,UNDO_FILE,&st) || !dir_identity(dir)) {
        close(fd); close(dir); return -1;
    }
    *directory=dir;
    return fd;
}

int32_t zarya_undo_open(int32_t root, int32_t *directory, uint8_t *cwd, uint64_t cap) {
    return undo_slot(root,directory,cwd,cap,1);
}

int32_t zarya_undo_peek(int32_t root, int32_t *directory, uint8_t *cwd, uint64_t cap) {
    return undo_slot(root,directory,cwd,cap,0);
}

int64_t zarya_undo_read(int32_t dir, int32_t fd, uint8_t *out, uint64_t cap) {
    struct stat first,last;
    if ((!out && cap) || cap>UNDO_LIMIT || flock(fd,LOCK_EX|LOCK_NB) || !dir_identity(dir) ||
        !same_file(dir,fd,UNDO_FILE,&first) || (uint64_t)first.st_size>UNDO_LIMIT) return -1;
    uint64_t size=(uint64_t)first.st_size;
    if (!cap) return (int64_t)size;
    if (size>cap) return -1;
    uint64_t at=0;
    while (at<size) {
        ssize_t n=pread(fd,out+at,(size_t)(size-at),(off_t)at);
        if (n<0 && errno==EINTR) continue;
        if (n<=0) return -1;
        at+=(uint64_t)n;
    }
    if (!same_file(dir,fd,UNDO_FILE,&last) || !dir_identity(dir) || !same_inode(&first,&last) ||
        first.st_size!=last.st_size) return -1;
#ifdef __APPLE__
    if (first.st_mtimespec.tv_sec!=last.st_mtimespec.tv_sec || first.st_mtimespec.tv_nsec!=last.st_mtimespec.tv_nsec ||
        first.st_ctimespec.tv_sec!=last.st_ctimespec.tv_sec || first.st_ctimespec.tv_nsec!=last.st_ctimespec.tv_nsec) return -1;
#else
    if (first.st_mtim.tv_sec!=last.st_mtim.tv_sec || first.st_mtim.tv_nsec!=last.st_mtim.tv_nsec ||
        first.st_ctim.tv_sec!=last.st_ctim.tv_sec || first.st_ctim.tv_nsec!=last.st_ctim.tv_nsec) return -1;
#endif
    return (int64_t)size;
}

int32_t zarya_undo_write(int32_t dir, int32_t fd, const uint8_t *data, uint64_t len) {
    struct stat st;
    if ((!data && len) || len>UNDO_LIMIT || flock(fd,LOCK_EX|LOCK_NB) || !dir_identity(dir) ||
        !same_file(dir,fd,UNDO_FILE,&st) || (uint64_t)st.st_size>UNDO_LIMIT) return -1;
    // The old completed state must be durably invalidated before any bytes of
    // a replacement record are written. Never restore it after an error.
    if (ftruncate(fd,0) || fsync(fd) || !same_file(dir,fd,UNDO_FILE,&st) || st.st_size!=0 || !dir_identity(dir)) return -1;
    uint64_t at=0;
    while (at<len) {
        ssize_t n=pwrite(fd,data+at,(size_t)(len-at),(off_t)at);
        if (n<0 && errno==EINTR) continue;
        if (n<=0) return -1;
        at+=(uint64_t)n;
    }
    if (fsync(fd) || !same_file(dir,fd,UNDO_FILE,&st) || (uint64_t)st.st_size!=len || !dir_identity(dir)) return -1;
    return 0;
}


// Reader state uses a stable lock separate from its atomically replaced data.
#define READER_LIMIT (512u * 1024u)
#define READER_FILE "reader.state"
#define READER_LOCK "reader.lock"

static int reader_lock(int dir, int create) {
    int created=0;
    int flags=O_RDWR|O_CLOEXEC|O_NOFOLLOW|O_NONBLOCK;
    int fd=-1;
    if (create) {
        fd=openat(dir,READER_LOCK,flags|O_CREAT|O_EXCL,0600);
        if (fd>=0) created=1;
        else if (errno!=EEXIST) return -1;
    }
    if (fd<0) fd=openat(dir,READER_LOCK,flags);
    if (fd<0) return -1;
    struct stat st;
    if (flock(fd,LOCK_EX|LOCK_NB) || !dir_identity(dir) || !same_file(dir,fd,READER_LOCK,&st) ||
        st.st_size!=0 || (created && (fsync(fd) || fsync(dir))) ||
        !same_file(dir,fd,READER_LOCK,&st) || st.st_size!=0 || !dir_identity(dir)) {
        close(fd); return -1;
    }
    return fd;
}

static int reader_same(const struct stat *a, const struct stat *b) {
    if (!same_inode(a,b) || a->st_size!=b->st_size || a->st_mode!=b->st_mode ||
        a->st_uid!=b->st_uid || a->st_gid!=b->st_gid || a->st_nlink!=b->st_nlink) return 0;
#ifdef __APPLE__
    return a->st_mtimespec.tv_sec==b->st_mtimespec.tv_sec && a->st_mtimespec.tv_nsec==b->st_mtimespec.tv_nsec &&
           a->st_ctimespec.tv_sec==b->st_ctimespec.tv_sec && a->st_ctimespec.tv_nsec==b->st_ctimespec.tv_nsec;
#else
    return a->st_mtim.tv_sec==b->st_mtim.tv_sec && a->st_mtim.tv_nsec==b->st_mtim.tv_nsec &&
           a->st_ctim.tv_sec==b->st_ctim.tv_sec && a->st_ctim.tv_nsec==b->st_ctim.tv_nsec;
#endif
}

// Returns an open descriptor for an existing file, -2 for absence, -1 for
// invalid or changed state. Bind contents to the canonical project pathname.
static int reader_read(int dir, const uint8_t *cwd, uint8_t *out, size_t *len, struct stat *identity) {
    int fd=openat(dir,READER_FILE,O_RDONLY|O_CLOEXEC|O_NOFOLLOW|O_NONBLOCK);
    if (fd<0) return errno==ENOENT ? -2 : -1;
    struct stat first,last;
    size_t pathlen=strlen((const char *)cwd);
    uint8_t header[8];
    if (!same_file(dir,fd,READER_FILE,&first) || first.st_size<8 ||
        (uint64_t)first.st_size>READER_LIMIT+SESSION_PATH+8u ||
        pread(fd,header,sizeof header,0)!=(ssize_t)sizeof header || memcmp(header,"ZRD1",4)) goto fail;
    uint32_t n=(uint32_t)header[4]|((uint32_t)header[5]<<8)|((uint32_t)header[6]<<16)|((uint32_t)header[7]<<24);
    if (n!=pathlen || (uint64_t)first.st_size<=8u+n || (uint64_t)first.st_size-8u-n>READER_LIMIT) goto fail;
    uint8_t path[SESSION_PATH];
    if (pread(fd,path,n,8)!=(ssize_t)n || memcmp(path,cwd,n)) goto fail;
    size_t count=(size_t)first.st_size-8u-n, at=0;
    while (at<count) {
        ssize_t got=pread(fd,out+at,count-at,(off_t)(8u+n+at));
        if (got<0 && errno==EINTR) continue;
        if (got<=0) goto fail;
        at+=(size_t)got;
    }
    if (!same_file(dir,fd,READER_FILE,&last) || !reader_same(&first,&last) || !dir_identity(dir)) goto fail;
    *identity=last; *len=count;
    return fd;
fail:
    close(fd); return -1;
}

int64_t zarya_reader_store_load(int32_t root, uint8_t *out, uint64_t cap) {
    if (!out || cap<READER_LIMIT) return -1;
    uint8_t cwd[SESSION_PATH];
    int dir=zarya_session_dir(root,0,cwd,sizeof cwd);
    if (dir==-2) return 0;
    if (dir<0) return -1;
    int lock=-1, fd=-1;
    int64_t result=-1;
    struct stat initial;
    // A missing lock is valid only before a state file exists.
    if (fstatat(dir,READER_LOCK,&initial,AT_SYMLINK_NOFOLLOW)<0) {
        if (errno==ENOENT && fstatat(dir,READER_FILE,&initial,AT_SYMLINK_NOFOLLOW)<0 && errno==ENOENT && dir_identity(dir)) result=0;
        goto done;
    }
    lock=reader_lock(dir,0);
    if (lock<0) goto done;
    size_t len=0; struct stat st, held;
    fd=reader_read(dir,cwd,out,&len,&st);
    if ((fd>=0 || fd==-2) && same_file(dir,lock,READER_LOCK,&held) && held.st_size==0 && dir_identity(dir))
        result=fd==-2 ? 0 : (int64_t)len;
done:
    if (fd>=0) close(fd);
    if (lock>=0) close(lock);
    close(dir);
    return result;
}

int32_t zarya_reader_store_save(int32_t root, const uint8_t *expected, uint64_t expected_len,
                                const uint8_t *data, uint64_t len) {
    if ((!expected && expected_len) || !data || !len || expected_len>READER_LIMIT || len>READER_LIMIT) return -1;
    uint8_t cwd[SESSION_PATH];
    int dir=zarya_session_dir(root,1,cwd,sizeof cwd);
    if (dir<0) return -1;
    int lock=reader_lock(dir,1), fd=-1, temp=-1, result=-1;
    uint8_t *old=NULL;
    char stage[80]="";
    struct stat prior, now, held;
    if (lock<0) goto done;
    old=malloc(READER_LIMIT);
    if (!old) goto done;
    size_t oldlen=0;
    fd=reader_read(dir,cwd,old,&oldlen,&prior);
    if (fd==-1 || oldlen!=expected_len || (oldlen && memcmp(old,expected,oldlen))) goto done;
    static _Atomic unsigned counter;
    for (unsigned tries=0;tries<128;tries++) {
        unsigned sequence=atomic_fetch_add_explicit(&counter,1,memory_order_relaxed)+1;
        int n=snprintf(stage,sizeof stage,".reader-%ld-%u.tmp",(long)getpid(),sequence);
        if (n<0 || (size_t)n>=sizeof stage) goto done;
        temp=openat(dir,stage,O_WRONLY|O_CREAT|O_EXCL|O_CLOEXEC|O_NOFOLLOW,0600);
        if (temp>=0 || errno!=EEXIST) break;
    }
    if (temp<0) goto done;
    size_t pathlen=strlen((const char *)cwd);
    uint8_t header[8]={'Z','R','D','1',(uint8_t)pathlen,(uint8_t)(pathlen>>8),(uint8_t)(pathlen>>16),(uint8_t)(pathlen>>24)};
    const uint8_t *parts[3]={header,cwd,data};
    size_t lengths[3]={sizeof header,pathlen,(size_t)len};
    for (size_t i=0;i<3;i++) for (size_t at=0;at<lengths[i];) {
        ssize_t n=write(temp,parts[i]+at,lengths[i]-at);
        if (n<0 && errno==EINTR) continue;
        if (n<=0) goto done;
        at+=(size_t)n;
    }
    if (fsync(temp) || !same_file(dir,temp,stage,&now) ||
        !same_file(dir,lock,READER_LOCK,&held) || held.st_size!=0 || !dir_identity(dir)) goto done;
    if (fd>=0) {
        if (!same_file(dir,fd,READER_FILE,&now) || !reader_same(&prior,&now)) goto done;
    } else if (!fstatat(dir,READER_FILE,&now,AT_SYMLINK_NOFOLLOW) || errno!=ENOENT) goto done;
    if (renameat(dir,stage,dir,READER_FILE)) goto done;
    if (fsync(dir) || !same_file(dir,temp,READER_FILE,&now) ||
        !same_file(dir,lock,READER_LOCK,&held) || held.st_size!=0 || !dir_identity(dir)) goto done;
    result=0;
done:
    // Do not unlink a staged name: a same-UID process can substitute it.
    if (temp>=0) close(temp);
    if (fd>=0) close(fd);
    free(old);
    if (lock>=0) close(lock);
    close(dir);
    return result;
}
