// SPDX-License-Identifier: Apache-2.0
// Included by files.c. The read-only profile never dispatches a write.

#define Z_PUBLISH_LIMIT (8u * 1024u * 1024u)

#include <sys/xattr.h>
#ifdef __linux__
#include <sys/random.h>
#elif defined(__APPLE__)
#include <sys/acl.h>
#endif

static int publish_same_entry(int parent, const char *name, int fd) {
    struct stat a,b;
    return !fstat(fd,&a) && !fstatat(parent,name,&b,AT_SYMLINK_NOFOLLOW) &&
           S_ISREG(a.st_mode) && S_ISREG(b.st_mode) && same_id(&a,&b);
}

static int publish_check_data(int fd, const uint8_t *data, size_t len, nlink_t links) {
    struct stat st;
    if (fstat(fd,&st) || !S_ISREG(st.st_mode) || st.st_nlink!=links ||
        st.st_size<0 || (uint64_t)st.st_size!=len || (st.st_mode & 07777)!=0600) return 0;
    unsigned char buf[8192]; size_t at=0;
    while (at<len) {
        size_t want=len-at<sizeof buf ? len-at : sizeof buf;
        ssize_t n=pread(fd,buf,want,(off_t)at);
        if (n<0 && errno==EINTR) continue;
        if (n<=0 || memcmp(buf,data+at,(size_t)n)) return 0;
        at+=(size_t)n;
    }
    struct stat after;
    return !fstat(fd,&after) && unchanged(&st,&after);
}

static int publish_data(int fd, const uint8_t *data, size_t len) {
    size_t at=0;
    while (at<len) {
        ssize_t n=write(fd,data+at,len-at);
        if (n<0 && errno==EINTR) continue;
        if (n<=0) return 0;
        at+=(size_t)n;
    }
    return !fsync(fd);
}

static int replace_attrs_clear(int fd);
static void undo_version_bytes(const struct stat *s, uint8_t *out);

// 0: published and fsynced; 1: name was linked but post-check, cleanup or
// fsync failed (caller must treat the destination as potentially present);
// -1: no link reported. No parent directories are created. The caller owns
// root, obtained from zarya_root, and must also enforce Blood path policy.
static int32_t publish_new_internal(int32_t root, const uint8_t *path, uint64_t path_len,
                          const uint8_t *data, uint64_t data_len, int *published, uint8_t *version) {
    if (!path || !path_len || path_len>Z_PATH_MAX || data_len>Z_PUBLISH_LIMIT ||
        (!data && data_len)) return -1;
    struct policy policy;
    if (!policy_root(root,&policy)) return -1;
    struct walk w={0};
    int base=open_child(root,root,".",1);
    if (base<0) return -1;
    w.fd[w.count++]=base;
    int result=-1, temp=-1, actual=-1;
    char leaf[256], parent_path[Z_PATH_MAX+1], dest[Z_PATH_MAX+1];
#ifdef __APPLE__
    char stage[64]="";
#endif
    size_t begin=0;
    for (size_t i=0;i<=path_len;i++) {
        if (i<path_len && path[i]!='/') continue;
        size_t len=i-begin;
        if (!component((const char *)path+begin,len) || !utf8(path+begin,len)) goto done;
        if (i==path_len) { memcpy(leaf,path+begin,len); leaf[len]=0; break; }
        if (!descend(&w,(const char *)path+begin,len,1) || !policy_fd(&policy,w.fd[w.count-1])) goto done;
        begin=i+1;
    }
    int parent=w.fd[w.count-1];
    if (!walk_ok(&w) || !policy_fd(&policy,parent) || !fd_path(parent,parent_path) ||
        hidden_ancestor(parent_path)) goto done;
    // Refuse parent aliases, including case or normalization aliases.
    char expected[Z_PATH_MAX+1];
    int size=snprintf(expected,sizeof expected,"%s/%.*s",policy.root,(int)path_len,(const char *)path);
    if (size<0 || (size_t)size>=sizeof expected) goto done;
    int n=snprintf(dest,sizeof dest,"%s/%s",parent_path,leaf);
    if (n<0 || (size_t)n>=sizeof dest || strcmp(expected,dest) || blocked(&policy,dest)) goto done;
#ifdef __linux__
    // No source pathname to race or clean up. Require anonymous staging
    // on this filesystem. Never fall back to a partial destination.
    temp=openat(parent,".",O_RDWR|O_TMPFILE|O_CLOEXEC,0600);
    if (temp<0 || fchmod(temp,0600) || !publish_data(temp,data,(size_t)data_len) ||
        !publish_check_data(temp,data,(size_t)data_len,0)) goto done;
    char source[64];
    n=snprintf(source,sizeof source,"/proc/self/fd/%d",temp);
    if (n<0 || (size_t)n>=sizeof source || !walk_ok(&w) || !policy_fd(&policy,parent)) goto done;
    if (linkat(AT_FDCWD,source,parent,leaf,AT_SYMLINK_FOLLOW)) goto done;
    result=1;
#else
    // Darwin lacks anonymous staging. Keep the random sibling private.
    unsigned char token[16];
    arc4random_buf(token,sizeof token);
    static const char hex[]="0123456789abcdef";
    memcpy(stage,".zarya-",7);
    for (size_t i=0;i<sizeof token;i++) { stage[7+2*i]=hex[token[i]>>4]; stage[8+2*i]=hex[token[i]&15]; }
    memcpy(stage+39,".tmp",5);
    temp=openat(parent,stage,O_RDWR|O_CREAT|O_EXCL|O_CLOEXEC|O_NOFOLLOW,0600);
    if (temp<0) goto done;
    if (fchmod(temp,0600) || !publish_data(temp,data,(size_t)data_len) ||
        !publish_check_data(temp,data,(size_t)data_len,1) ||
        !publish_same_entry(parent,stage,temp) || !walk_ok(&w) || !policy_fd(&policy,parent)) goto done;
    if (linkat(parent,stage,parent,leaf,0)) goto done;
    result=1;
    if (!publish_same_entry(parent,leaf,temp) || !publish_same_entry(parent,stage,temp) ||
        !walk_ok(&w) || !policy_fd(&policy,parent)) goto done;
    if (unlinkat(parent,stage,0)) goto done;
    stage[0]=0;
#endif
    // A descriptor from O_TMPFILE retains its anonymous /proc path after
    // linking. Check the actual published name via a new, no-follow handle.
    if (fsync(parent) || !walk_ok(&w) || !policy_fd(&policy,parent)) goto done;
    actual=open_child(root,parent,leaf,0);
    if (actual<0) goto done;
    struct stat staged,installed;
    if (!fstat(temp,&staged) && !fstat(actual,&installed) && same_id(&staged,&installed) &&
        policy_fd(&policy,actual) && publish_check_data(actual,data,(size_t)data_len,1) &&
        publish_same_entry(parent,leaf,temp) && walk_ok(&w) && policy_fd(&policy,parent)) {
        if (!published) result=0;
        else {
            struct stat before,after;
            if (!fstat(actual,&before) && before.st_uid==geteuid() &&
                (before.st_mode & 07777)==0600 && replace_attrs_clear(actual) &&
                publish_check_data(actual,data,(size_t)data_len,1) && !fstat(actual,&after) &&
                unchanged(&before,&after) && before.st_uid==after.st_uid && before.st_gid==after.st_gid &&
                replace_attrs_clear(actual) && publish_same_entry(parent,leaf,actual) &&
                walk_ok(&w) && policy_fd(&policy,parent) && policy_fd(&policy,actual)) {
                undo_version_bytes(&after,version);
                result=0;
            }
        }
    }
done:
#ifdef __APPLE__
    // Do not deliberately remove a different inode if a staging name changed.
    if (temp>=0 && stage[0] && publish_same_entry(w.fd[w.count-1],stage,temp))
        (void)unlinkat(w.fd[w.count-1],stage,0);
#endif
    if (temp>=0 && close(temp) && result==0) result=1;
    close_walk(&w);
    if (result==0 && published) { *published=actual; actual=-1; }
    if (actual>=0 && close(actual) && result==0) result=1;
    return result;
}

int32_t zarya_publish_new(int32_t root, const uint8_t *path, uint64_t path_len,
                          const uint8_t *data, uint64_t data_len) {
    return publish_new_internal(root,path,path_len,data,data_len,NULL,NULL);
}

// Transfer the exact checked destination descriptor only after durable link.
int32_t zarya_publish_held(int32_t root, const uint8_t *path, uint64_t path_len,
    const uint8_t *data, uint64_t data_len, uint8_t *version, uint64_t cap) {
    if (!version || cap!=48) return -1;
    int fd=-1;
    int result=publish_new_internal(root,path,path_len,data,data_len,&fd,version);
    return result==0 ? fd : result==-1 ? -1 : -2;
}

// An open descriptor pins the inode, not its contents: a different process
// can still write through its own descriptor at any time. Successful swaps
// therefore retain the displaced inode in the owner's recovery directory.
static int replace_attrs_clear(int fd) {
#ifdef __APPLE__
    if (flistxattr(fd,NULL,0,0)!=0) return 0;
    errno=0;
    acl_t acl=acl_get_fd_np(fd,ACL_TYPE_EXTENDED);
    if (acl) { acl_free(acl); return 0; }
    return errno==ENOENT;
#else
    return flistxattr(fd,NULL,0)==0;
#endif
}

static int replace_matches(int fd, const uint8_t *bytes, size_t len, struct stat *saved) {
    struct stat before,after;
    if (fstat(fd,&before) || !S_ISREG(before.st_mode) || before.st_nlink!=1 ||
        before.st_uid!=geteuid() || !(before.st_mode & S_IWUSR) ||
        (before.st_mode & (S_ISUID|S_ISGID|S_ISVTX)) || before.st_size<0 ||
        (uint64_t)before.st_size!=len || !replace_attrs_clear(fd)) return 0;
    unsigned char buf[8192]; size_t at=0;
    while (at<len) {
        size_t want=len-at<sizeof buf ? len-at : sizeof buf;
        ssize_t n=pread(fd,buf,want,(off_t)at);
        if (n<0 && errno==EINTR) continue;
        if (n<=0 || memcmp(buf,bytes+at,(size_t)n)) return 0;
        at+=(size_t)n;
    }
    if (fstat(fd,&after) || !unchanged(&before,&after) || !replace_attrs_clear(fd)) return 0;
    if (saved) *saved=after;
    return 1;
}

// Rename itself can update ctime, so it cannot be compared across the swap.
// Verify identity, ownership, mode, size and mtime, in addition to bytes.
static int replace_post_same(const struct stat *a, const struct stat *b) {
    if (!same_id(a,b) || a->st_uid!=b->st_uid || a->st_gid!=b->st_gid ||
        a->st_mode!=b->st_mode || a->st_nlink!=b->st_nlink || a->st_size!=b->st_size) return 0;
#ifdef __APPLE__
    return a->st_mtimespec.tv_sec==b->st_mtimespec.tv_sec && a->st_mtimespec.tv_nsec==b->st_mtimespec.tv_nsec;
#else
    return a->st_mtim.tv_sec==b->st_mtim.tv_sec && a->st_mtim.tv_nsec==b->st_mtim.tv_nsec;
#endif
}

// Revalidate the exact public path and every opened ancestor against policy.
static int replace_parent(int root, const uint8_t *path, uint64_t len,
                          struct policy *policy, struct walk *walk, char leaf[256]) {
    if (!path || !len || len>Z_PATH_MAX || !policy_root(root,policy)) return 0;
    int base=open_child(root,root,".",1);
    if (base<0) return 0;
    walk->fd[walk->count++]=base;
    size_t begin=0;
    for (size_t i=0;i<=len;i++) {
        if (i<len && path[i]!='/') continue;
        size_t n=i-begin;
        if (!component((const char *)path+begin,n) || !utf8(path+begin,n)) return 0;
        if (i==len) { memcpy(leaf,path+begin,n); leaf[n]=0; break; }
        if (!descend(walk,(const char *)path+begin,n,1) || !policy_fd(policy,walk->fd[walk->count-1])) return 0;
        begin=i+1;
    }
    char actual[Z_PATH_MAX+1], dest[Z_PATH_MAX+1], expected[Z_PATH_MAX+1];
    int parent=walk->fd[walk->count-1];
    if (!walk_ok(walk) || !policy_fd(policy,parent) || !fd_path(parent,actual) || hidden_ancestor(actual)) return 0;
    int a=snprintf(dest,sizeof dest,"%s/%s",actual,leaf);
    int b=snprintf(expected,sizeof expected,"%s/%.*s",policy->root,(int)len,(const char *)path);
    return a>=0 && b>=0 && (size_t)a<sizeof dest && (size_t)b<sizeof expected &&
           !strcmp(dest,expected) && !blocked(policy,dest);
}

// Check actual write access without truncating or writing the original.
static int replace_writeable(int parent, const char *leaf, int held) {
    int fd=openat(parent,leaf,O_WRONLY|O_NOFOLLOW|O_CLOEXEC|O_NONBLOCK);
    if (fd<0) return 0;
    struct stat a,b;
    int ok=!fstat(fd,&a) && !fstat(held,&b) && same_id(&a,&b) && S_ISREG(a.st_mode) && a.st_nlink==1;
    if (close(fd)) ok=0;
    return ok;
}

int32_t zarya_hold_version(int32_t root, const uint8_t *path, uint64_t path_len,
                           const uint8_t *expected, uint64_t expected_len) {
    if ((!expected && expected_len) || expected_len>Z_PUBLISH_LIMIT) return -1;
    struct policy p; struct walk w={0}; char leaf[256]; int held=-1;
    if (!replace_parent(root,path,path_len,&p,&w,leaf)) goto out;
    int parent=w.fd[w.count-1];
    held=open_child(root,parent,leaf,0);
    if (held<0) goto out;
    if (!policy_fd(&p,held) || !replace_matches(held,expected,(size_t)expected_len,NULL) ||
        !replace_writeable(parent,leaf,held) || !publish_same_entry(parent,leaf,held) || !walk_ok(&w)) {
        close(held); held=-1;
    }
out:
    close_walk(&w);
    return held;
}

static int replace_random(unsigned char *out, size_t n) {
#ifdef __APPLE__
    arc4random_buf(out,n); return 1;
#else
    size_t at=0;
    while (at<n) {
        ssize_t got=getrandom(out+at,n-at,0);
        if (got<0 && errno==EINTR) continue;
        if (got<=0) return 0;
        at+=(size_t)got;
    }
    return 1;
#endif
}

static int replace_dir_ok(int parent, int dir) {
    struct stat a,b;
    return !fstat(dir,&a) && !fstatat(parent,".zarya-recovery",&b,AT_SYMLINK_NOFOLLOW) &&
           S_ISDIR(a.st_mode) && S_ISDIR(b.st_mode) && same_id(&a,&b) &&
           a.st_uid==geteuid() && (a.st_mode & 07777)==0700 && replace_attrs_clear(dir);
}

static int replace_gitignore(int dir, int created) {
    int fd;
    // An existing directory with the same name might belong to the project.
    // Never make somebody else's files invisible to Git.
    if (created) {
        fd=openat(dir,".gitignore",O_RDWR|O_CREAT|O_EXCL|O_NOFOLLOW|O_CLOEXEC,0600);
        if (fd<0) return 0;
        int ok=!fchmod(fd,0600) && publish_data(fd,(const uint8_t *)"*\n",2) &&
               publish_check_data(fd,(const uint8_t *)"*\n",2,1) && replace_attrs_clear(fd);
        if (close(fd)) ok=0;
        if (!ok || fsync(dir)) return 0;
    }
    fd=openat(dir,".gitignore",O_RDONLY|O_NOFOLLOW|O_CLOEXEC|O_NONBLOCK);
    if (fd<0) return 0;
    struct stat st;
    int ok=!fstat(fd,&st) && st.st_uid==geteuid() && publish_check_data(fd,(const uint8_t *)"*\n",2,1) &&
           replace_attrs_clear(fd) && publish_same_entry(dir,".gitignore",fd);
    if (close(fd)) ok=0;
    return ok;
}

static int replace_open_dir(int root, int parent) {
    int created=mkdirat(parent,".zarya-recovery",0700)==0;
    if (!created && errno!=EEXIST) return -1;
    int fd=openat(parent,".zarya-recovery",O_RDONLY|O_DIRECTORY|O_NOFOLLOW|O_CLOEXEC);
    if (fd<0) return -1;
    if (!mount_ok(root,fd) || !replace_dir_ok(parent,fd) || !replace_gitignore(fd,created) ||
        !replace_dir_ok(parent,fd) || (created && fsync(parent))) { close(fd); return -1; }
    return fd;
}

// Before a group exchange, reject an unusable recovery directory on any
// member. Never create a directory while presenting a plan for approval.
// A missing directory can still be created by replace_open_dir at swap time.
int32_t zarya_undo_parent(int32_t root, const uint8_t *path, uint64_t path_len) {
    struct policy p; struct walk w={0}; char leaf[256]; int ok=0;
    if (!replace_parent(root,path,path_len,&p,&w,leaf)) goto done;
    int parent=w.fd[w.count-1];
    int dir=openat(parent,".zarya-recovery",O_RDONLY|O_DIRECTORY|O_NOFOLLOW|O_CLOEXEC);
    if (dir<0) ok=errno==ENOENT;
    else {
        ok=mount_ok(root,dir) && replace_dir_ok(parent,dir) && replace_gitignore(dir,0) &&
           replace_dir_ok(parent,dir);
        if (close(dir)) ok=0;
    }
    ok=ok && walk_ok(&w) && policy_fd(&p,parent);
done:
    close_walk(&w);
    return ok;
}

// Compare an explicitly named retained file with a current project file.
// This cannot establish that the copy came from that file or task: old
// stores have no authenticated index and may also contain staging files.
// -1 means unavailable or changed during inspection, 0 equal, 1 different.
int32_t zarya_recovery_compare(int32_t root, const uint8_t *path, uint64_t path_len,
                               const uint8_t *backup, uint64_t backup_len) {
    if (!backup || backup_len!=43 || memcmp(backup,".zarya-",7) || memcmp(backup+39,".tmp",4)) return -1;
    for (size_t i=7;i<39;i++) if (!((backup[i]>='0' && backup[i]<='9') || (backup[i]>='a' && backup[i]<='f'))) return -1;
    char name[44], leaf[256]; memcpy(name,backup,43); name[43]=0;
    struct policy p; struct walk w={0}; int dir=-1, current=-1, saved=-1, result=-1;
    struct stat a,b,aa,bb;
    if (!replace_parent(root,path,path_len,&p,&w,leaf)) goto done;
    int parent=w.fd[w.count-1];
    current=open_child(root,parent,leaf,0);
    if (current<0 || !policy_fd(&p,current)) goto done;
    dir=openat(parent,".zarya-recovery",O_RDONLY|O_DIRECTORY|O_NOFOLLOW|O_CLOEXEC);
    if (dir<0 || !mount_ok(root,dir) || !replace_dir_ok(parent,dir) || !replace_gitignore(dir,0)) goto done;
    saved=open_child(root,dir,name,0);
    if (saved<0 || fstat(current,&a) || fstat(saved,&b) || a.st_uid!=geteuid() || b.st_uid!=geteuid() ||
        a.st_size<0 || b.st_size<0 || (uint64_t)a.st_size>Z_PUBLISH_LIMIT || (uint64_t)b.st_size>Z_PUBLISH_LIMIT ||
        (a.st_mode & (S_ISUID|S_ISGID|S_ISVTX)) || (b.st_mode & (S_ISUID|S_ISGID|S_ISVTX)) ||
        !replace_attrs_clear(current) || !replace_attrs_clear(saved)) goto done;
    unsigned char x[8192], y[8192];
    uint64_t limit=(uint64_t)(a.st_size>b.st_size?a.st_size:b.st_size);
    int different=a.st_size!=b.st_size;
    for (uint64_t at=0; at<limit; at+=sizeof x) {
        size_t nx=at<(uint64_t)a.st_size ? (size_t)(((uint64_t)a.st_size-at)<sizeof x ? (uint64_t)a.st_size-at : sizeof x) : 0;
        size_t ny=at<(uint64_t)b.st_size ? (size_t)(((uint64_t)b.st_size-at)<sizeof y ? (uint64_t)b.st_size-at : sizeof y) : 0;
        if ((nx && pread(current,x,nx,(off_t)at)!=(ssize_t)nx) || (ny && pread(saved,y,ny,(off_t)at)!=(ssize_t)ny)) goto done;
        if (nx==ny && nx && memcmp(x,y,nx)) different=1;
    }
    if (fstat(current,&aa) || fstat(saved,&bb) || !unchanged(&a,&aa) || !unchanged(&b,&bb) ||
        a.st_uid!=aa.st_uid || a.st_gid!=aa.st_gid || b.st_uid!=bb.st_uid || b.st_gid!=bb.st_gid ||
        !replace_attrs_clear(current) || !replace_attrs_clear(saved) || !walk_ok(&w) || !policy_fd(&p,current) ||
        !publish_same_entry(parent,leaf,current) || !replace_dir_ok(parent,dir) || !replace_gitignore(dir,0) ||
        !publish_same_entry(dir,name,saved)) goto done;
    result=different;
done:
    if (saved>=0) close(saved);
    if (current>=0) close(current);
    if (dir>=0) close(dir);
    close_walk(&w);
    return result;
}

static int replace_exchange(int parent, const char *leaf, int dir, const char *stage) {
#ifdef __APPLE__
    return renameatx_np(parent,leaf,dir,stage,RENAME_SWAP)==0;
#else
    return syscall(SYS_renameat2,parent,leaf,dir,stage,2u)==0;
#endif
}

static void undo_version_bytes(const struct stat *s, uint8_t *out) {
#ifdef __APPLE__
    uint64_t words[6]={(uint64_t)s->st_dev,(uint64_t)s->st_ino,
        (uint64_t)s->st_ctimespec.tv_sec,(uint64_t)s->st_ctimespec.tv_nsec,
        (uint64_t)s->st_mode,(uint64_t)s->st_size};
#else
    uint64_t words[6]={(uint64_t)s->st_dev,(uint64_t)s->st_ino,
        (uint64_t)s->st_ctim.tv_sec,(uint64_t)s->st_ctim.tv_nsec,
        (uint64_t)s->st_mode,(uint64_t)s->st_size};
#endif
    for (size_t i=0;i<6;i++)
        for (size_t j=0;j<8;j++) out[i*8+j]=(uint8_t)(words[i]>>(8*j));
}

// Undo callers supply the saved token in its persisted lowercase hex form.
static int undo_version_matches(const struct stat *st, const uint8_t *expected, size_t len) {
    if (!len) return 1;
    if (!expected || len!=96) return 0;
    uint8_t token[48];
    static const char hex[]="0123456789abcdef";
    undo_version_bytes(st,token);
    for (size_t i=0;i<sizeof token;i++)
        if (expected[2*i]!=(uint8_t)hex[token[i]>>4] || expected[2*i+1]!=(uint8_t)hex[token[i]&15]) return 0;
    return 1;
}

// A parked name is never inferred from a user-controlled path component.
static int parked_name(const uint8_t *raw, uint64_t len, char out[44]) {
    if (!raw || len!=43 || memcmp(raw,".zarya-",7) || memcmp(raw+39,".tmp",4)) return 0;
    for (size_t i=7;i<39;i++)
        if (!((raw[i]>='0' && raw[i]<='9') || (raw[i]>='a' && raw[i]<='f'))) return 0;
    memcpy(out,raw,43); out[43]=0;
    return 1;
}

// Check the recovery directory path before creating it and the exact
// prospective parked name before moving anything into it.
static int park_policy(const struct policy *p, int parent, const char *name) {
    char base[Z_PATH_MAX+1], path[Z_PATH_MAX+1];
    if (!fd_path(parent,base)) return 0;
    int n=snprintf(path,sizeof path,"%s/.zarya-recovery",base);
    if (n<0 || (size_t)n>=sizeof path || !within(path,p->root) || blocked(p,path)) return 0;
    if (!name) return 1;
    size_t used=(size_t)n;
    n=snprintf(path+used,sizeof path-used,"/%s",name);
    return n>=0 && (size_t)n<sizeof path-used && !blocked(p,path);
}

static int missing_entry(int parent, const char *leaf) {
    struct stat st;
    return fstatat(parent,leaf,&st,AT_SYMLINK_NOFOLLOW)<0 && errno==ENOENT;
}

static int park_noreplace(int parent, const char *leaf, int dir, const char *name) {
#ifdef __APPLE__
    return renameatx_np(parent,leaf,dir,name,RENAME_EXCL)==0;
#else
    return syscall(SYS_renameat2,parent,leaf,dir,name,1u)==0;
#endif
}

// Return 0 only after the original was moved and both directories synced.
// After any post-move failure return -2 and retain the backup for inspection.
int32_t zarya_park_created(int32_t root, const uint8_t *path, uint64_t path_len,
    int32_t held, const uint8_t *expected, uint64_t len, const uint8_t *token, uint64_t token_len,
    uint8_t *backup, uint64_t backup_cap, uint8_t *version, uint64_t version_cap) {
    if (held<0 || (!expected && len) || len>Z_PUBLISH_LIMIT || !token || token_len!=96 ||
        !backup || backup_cap<44 || !version || version_cap!=48) return -1;
    backup[0]=0;
    struct policy p; struct walk w={0}; char leaf[256], name[44];
    int dir=-1, result=-1; struct stat original, now;
    if (!replace_parent(root,path,path_len,&p,&w,leaf)) goto done;
    int parent=w.fd[w.count-1];
    if (!policy_fd(&p,held) || !publish_same_entry(parent,leaf,held) ||
        !replace_matches(held,expected,(size_t)len,&original) || original.st_uid!=geteuid() ||
        (original.st_mode & 07777)!=0600 || !undo_version_matches(&original,token,(size_t)token_len) ||
        !replace_writeable(parent,leaf,held)) goto done;
    if (!park_policy(&p,parent,NULL)) goto done;
    dir=replace_open_dir(root,parent);
    if (dir<0 || !policy_fd(&p,dir)) goto done;
    unsigned char random[16]; static const char hex[]="0123456789abcdef";
    if (!replace_random(random,sizeof random)) goto done;
    memcpy(name,".zarya-",7);
    for (size_t i=0;i<sizeof random;i++) { name[7+2*i]=hex[random[i]>>4]; name[8+2*i]=hex[random[i]&15]; }
    memcpy(name+39,".tmp",5);
    if (!park_policy(&p,parent,name) || !replace_dir_ok(parent,dir) || !policy_fd(&p,dir) || !replace_gitignore(dir,0) || !walk_ok(&w) ||
        !policy_fd(&p,parent) || !publish_same_entry(parent,leaf,held) ||
        !replace_matches(held,expected,(size_t)len,&now) || !unchanged(&original,&now) ||
        original.st_uid!=now.st_uid || original.st_gid!=now.st_gid ||
        !undo_version_matches(&now,token,(size_t)token_len) || !replace_writeable(parent,leaf,held)) goto done;
    if (!park_noreplace(parent,leaf,dir,name)) goto done;
    result=-2;
    memcpy(backup,name,44);
    if (!replace_dir_ok(parent,dir) || !policy_fd(&p,dir) || !replace_gitignore(dir,0) || !publish_same_entry(dir,name,held) ||
        !policy_fd(&p,held) || !missing_entry(parent,leaf) || !walk_ok(&w) || !policy_fd(&p,parent) ||
        !replace_matches(held,expected,(size_t)len,&now) || !replace_post_same(&original,&now) ||
        fsync(dir) || fsync(parent)) goto done;
    if (!replace_dir_ok(parent,dir) || !policy_fd(&p,dir) || !replace_gitignore(dir,0) || !publish_same_entry(dir,name,held) ||
        !policy_fd(&p,held) || !missing_entry(parent,leaf) || !walk_ok(&w) || !policy_fd(&p,parent) ||
        !replace_matches(held,expected,(size_t)len,&now) || !replace_post_same(&original,&now)) goto done;
    undo_version_bytes(&now,version);
    result=0;
done:
    if (dir>=0 && close(dir) && result==0) result=-2;
    close_walk(&w);
    return result;
}

int32_t zarya_hold_parked(int32_t root, const uint8_t *path, uint64_t path_len,
    const uint8_t *backup, uint64_t backup_len, const uint8_t *expected, uint64_t len) {
    if ((!expected && len) || len>Z_PUBLISH_LIMIT) return -1;
    char name[44], leaf[256]; struct policy p; struct walk w={0};
    int dir=-1, fd=-1; struct stat st;
    if (!parked_name(backup,backup_len,name) || !replace_parent(root,path,path_len,&p,&w,leaf)) goto done;
    int parent=w.fd[w.count-1];
    if (!missing_entry(parent,leaf)) goto done;
    dir=openat(parent,".zarya-recovery",O_RDONLY|O_DIRECTORY|O_NOFOLLOW|O_CLOEXEC);
    if (dir<0 || !mount_ok(root,dir) || !replace_dir_ok(parent,dir) || !policy_fd(&p,dir) ||
        !park_policy(&p,parent,name) || !replace_gitignore(dir,0)) goto done;
    fd=open_child(root,dir,name,0);
    if (fd<0 || !policy_fd(&p,fd) || !replace_matches(fd,expected,(size_t)len,&st) || st.st_uid!=geteuid() ||
        (st.st_mode & 07777)!=0600 || !publish_same_entry(dir,name,fd) || !replace_dir_ok(parent,dir) ||
        !replace_gitignore(dir,0) || !missing_entry(parent,leaf) || !walk_ok(&w) || !policy_fd(&p,parent)) {
        if (fd>=0) close(fd);
        fd=-1;
    }
done:
    if (dir>=0 && close(dir) && fd>=0) { close(fd); fd=-1; }
    close_walk(&w);
    return fd;
}

// -1: no swap; 0: swapped and checked; 2: swapped but conflicted or not
// durable. On both 0 and 2 backup contains the retained sibling basename.
// Do not discard it automatically: another editor may still hold its inode.
static int32_t replace_version_internal(int32_t root, const uint8_t *path, uint64_t path_len,
    int32_t held, const uint8_t *expected, uint64_t expected_len,
    const uint8_t *data, uint64_t data_len, uint8_t *backup, uint64_t capacity, int *published, uint8_t *version,
    const uint8_t *required_version, uint64_t required_len) {
    if (held<0 || (!expected && expected_len) || (!data && data_len) ||
        expected_len>Z_PUBLISH_LIMIT || data_len>Z_PUBLISH_LIMIT || !backup || capacity<45 ||
        (required_len!=0 && (required_len!=96 || !required_version))) return -1;
    backup[0]=0;
    struct policy p; struct walk w={0}; char leaf[256], stage[45]="";
    int dir=-1, temp=-1, result=-1;
    struct stat old, now, fresh;
    if (!replace_parent(root,path,path_len,&p,&w,leaf)) goto done;
    int parent=w.fd[w.count-1];
    if (!policy_fd(&p,held) || !publish_same_entry(parent,leaf,held) ||
        !replace_matches(held,expected,(size_t)expected_len,&old) ||
        !undo_version_matches(&old,required_version,(size_t)required_len) || !replace_writeable(parent,leaf,held)) goto done;
    dir=replace_open_dir(root,parent);
    if (dir<0) goto done;
    unsigned char random[16]; static const char hex[]="0123456789abcdef";
    if (!replace_random(random,sizeof random)) goto done;
    memcpy(stage,".zarya-",7);
    for (size_t i=0;i<sizeof random;i++) { stage[7+2*i]=hex[random[i]>>4]; stage[8+2*i]=hex[random[i]&15]; }
    memcpy(stage+39,".tmp",5);
    temp=openat(dir,stage,O_RDWR|O_CREAT|O_EXCL|O_CLOEXEC|O_NOFOLLOW,0600);
    if (temp<0) goto done;
    if (fchown(temp,(uid_t)-1,old.st_gid) || fchmod(temp,old.st_mode & 0777) ||
        !publish_data(temp,data,(size_t)data_len) ||
        !replace_matches(temp,data,(size_t)data_len,&fresh) || fresh.st_gid!=old.st_gid ||
        (fresh.st_mode & 0777)!=(old.st_mode & 0777)) goto done;
    if (!replace_dir_ok(parent,dir) || !replace_gitignore(dir,0) || !publish_same_entry(dir,stage,temp) || !walk_ok(&w) ||
        !policy_fd(&p,parent) || !publish_same_entry(parent,leaf,held) ||
        !replace_matches(held,expected,(size_t)expected_len,&now) || !unchanged(&old,&now) ||
        !undo_version_matches(&now,required_version,(size_t)required_len) || old.st_gid!=now.st_gid ||
        !replace_writeable(parent,leaf,held)) goto done;
    if (!replace_exchange(parent,leaf,dir,stage)) goto done;
    result=2;
    memcpy(backup,stage,44);
    if (!replace_dir_ok(parent,dir) || !replace_gitignore(dir,0) || !publish_same_entry(dir,stage,held) ||
        !publish_same_entry(parent,leaf,temp) || !walk_ok(&w) || !policy_fd(&p,parent) ||
        !replace_matches(held,expected,(size_t)expected_len,&now) || !replace_post_same(&old,&now) ||
        !replace_matches(temp,data,(size_t)data_len,&fresh) || fresh.st_gid!=old.st_gid ||
        (fresh.st_mode & 0777)!=(old.st_mode & 0777) || fsync(dir) || fsync(parent)) goto done;
    if (!replace_dir_ok(parent,dir) || !replace_gitignore(dir,0) || !publish_same_entry(dir,stage,held) ||
        !publish_same_entry(parent,leaf,temp) || !walk_ok(&w) || !policy_fd(&p,parent) ||
        !replace_matches(held,expected,(size_t)expected_len,&now) || !replace_post_same(&old,&now) ||
        !replace_matches(temp,data,(size_t)data_len,&fresh)) goto done;
    if (version) undo_version_bytes(&fresh,version);
    result=0;
done:
    // Never unlink by a checked pathname: a concurrent same-UID process can
    // replace that name between the check and unlink. Even a failed staging
    // file is left inside the private, ignored recovery directory.
    if (dir>=0 && close(dir) && result==0) result=2;
    close_walk(&w);
    // Transfer the exact inode verified at the exchange boundary to the
    // caller. A later reopen could accept an identical substituted file.
    if (result==0 && published) { *published=temp; temp=-1; }
    if (temp>=0 && close(temp) && result==0) result=2;
    return result;
}

int32_t zarya_replace_version_named(int32_t root, const uint8_t *path, uint64_t path_len,
    int32_t held, const uint8_t *expected, uint64_t expected_len,
    const uint8_t *data, uint64_t data_len, uint8_t *backup, uint64_t capacity) {
    return replace_version_internal(root,path,path_len,held,expected,expected_len,data,data_len,backup,capacity,NULL,NULL,NULL,0);
}

// Return the verified destination descriptor, -1 for no exchange, or -2
// for an exchange whose result was not verified and made durable.
int32_t zarya_replace_version_held(int32_t root, const uint8_t *path, uint64_t path_len,
    int32_t held, const uint8_t *expected, uint64_t expected_len,
    const uint8_t *data, uint64_t data_len, uint8_t *backup, uint64_t capacity, uint8_t *version, uint64_t version_cap,
    const uint8_t *required_version, uint64_t required_len) {
    if (!version || version_cap!=48) return -1;
    int published=-1;
    int result=replace_version_internal(root,path,path_len,held,expected,expected_len,data,data_len,backup,capacity,&published,version,required_version,required_len);
    return result==0 ? published : result==-1 ? -1 : -2;
}

// Both descriptors must name the same live inode. The caller independently
// verifies the current pathname and contents with zarya_hold_version.
int32_t zarya_same_version(int32_t a, int32_t b) {
    struct stat x,y;
    return a>=0 && b>=0 && !fstat(a,&x) && !fstat(b,&y) && same_id(&x,&y);
}

// A restart token supplements, but does not replace, the live descriptor
// and pathname/content checks. Encode explicitly so the format is portable
// across endianness and independent of struct stat padding.
int32_t zarya_undo_version(int32_t fd, uint8_t *out, uint64_t cap) {
    struct stat a,b;
    if (fd<0 || !out || cap!=48 || fstat(fd,&a) || !S_ISREG(a.st_mode) ||
        a.st_nlink!=1 || a.st_uid!=geteuid() || !(a.st_mode & S_IWUSR) ||
        (a.st_mode & (S_ISUID|S_ISGID|S_ISVTX)) || a.st_size<0 ||
        (uint64_t)a.st_size>Z_PUBLISH_LIMIT || !replace_attrs_clear(fd) ||
        fstat(fd,&b) || !unchanged(&a,&b) || a.st_uid!=b.st_uid || a.st_gid!=b.st_gid ||
        !replace_attrs_clear(fd)) return 0;
    undo_version_bytes(&b,out);
    return 1;
}

int32_t zarya_replace_version(int32_t root, const uint8_t *path, uint64_t path_len,
    int32_t held, const uint8_t *expected, uint64_t expected_len,
    const uint8_t *data, uint64_t data_len) {
    uint8_t backup[45];
    return zarya_replace_version_named(root,path,path_len,held,expected,expected_len,data,data_len,backup,sizeof backup);
}
