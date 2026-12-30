// SPDX-License-Identifier: Apache-2.0
// Included by files.c. The read-only profile never dispatches a write.

#define Z_PUBLISH_LIMIT (8u * 1024u * 1024u)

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

// 0: published and fsynced; 1: name was linked but post-check, cleanup or
// fsync failed (caller must treat the destination as potentially present);
// -1: no link reported. No parent directories are created. The caller owns
// root, obtained from zarya_root, and must also enforce Blood path policy.
int32_t zarya_publish_new(int32_t root, const uint8_t *path, uint64_t path_len,
                          const uint8_t *data, uint64_t data_len) {
    if (!path || !path_len || path_len>Z_PATH_MAX || data_len>Z_PUBLISH_LIMIT ||
        (!data && data_len)) return -1;
    struct policy policy;
    if (!policy_root(root,&policy)) return -1;
    struct walk w={0};
    int base=open_child(root,root,".",1);
    if (base<0) return -1;
    w.fd[w.count++]=base;
    int result=-1, temp=-1;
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
    int actual=open_child(root,parent,leaf,0);
    if (actual<0) goto done;
    struct stat staged,installed;
    if (!fstat(temp,&staged) && !fstat(actual,&installed) && same_id(&staged,&installed) &&
        policy_fd(&policy,actual) && publish_check_data(actual,data,(size_t)data_len,1) &&
        publish_same_entry(parent,leaf,temp) && walk_ok(&w) && policy_fd(&policy,parent)) result=0;
    if (close(actual)) result=1;
done:
#ifdef __APPLE__
    // Do not deliberately remove a different inode if a staging name changed.
    if (temp>=0 && stage[0] && publish_same_entry(w.fd[w.count-1],stage,temp))
        (void)unlinkat(w.fd[w.count-1],stage,0);
#endif
    if (temp>=0 && close(temp) && result==0) result=1;
    close_walk(&w);
    return result;
}
