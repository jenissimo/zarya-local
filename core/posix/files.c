// SPDX-License-Identifier: Apache-2.0
// Descriptor-rooted project access for Linux and macOS. Creation and
// replacement use the same path checks and credential exclusions.
#define _GNU_SOURCE 1
#ifdef __APPLE__
#define _DARWIN_C_SOURCE 1
#endif
#include <sys/types.h>
#include <sys/stat.h>
#include <fcntl.h>
#include <dirent.h>
#include <errno.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <pwd.h>
#include <stdio.h>
#ifdef __linux__
#include <sys/syscall.h>
#ifndef SYS_openat2
#define SYS_openat2 437
#endif
struct z_open_how { uint64_t flags, mode, resolve; };
#define Z_NO_XDEV 0x01u
#define Z_NO_SYMLINKS 0x04u
#define Z_BENEATH 0x08u
#elif defined(__APPLE__)
#include <sys/mount.h>
#else
#error Unsupported operating system
#endif

#define Z_PATH_MAX 4096u
#define Z_DEPTH_MAX 128u
#define Z_ENTRIES_MAX 16384u

static int same_id(const struct stat *a, const struct stat *b) {
    return a->st_dev == b->st_dev && a->st_ino == b->st_ino;
}
static int unchanged(const struct stat *a, const struct stat *b) {
    if (!same_id(a,b) || a->st_mode != b->st_mode || a->st_nlink != b->st_nlink || a->st_size != b->st_size) return 0;
#ifdef __APPLE__
    return a->st_mtimespec.tv_sec == b->st_mtimespec.tv_sec && a->st_mtimespec.tv_nsec == b->st_mtimespec.tv_nsec &&
           a->st_ctimespec.tv_sec == b->st_ctimespec.tv_sec && a->st_ctimespec.tv_nsec == b->st_ctimespec.tv_nsec;
#else
    return a->st_mtim.tv_sec == b->st_mtim.tv_sec && a->st_mtim.tv_nsec == b->st_mtim.tv_nsec &&
           a->st_ctim.tv_sec == b->st_ctim.tv_sec && a->st_ctim.tv_nsec == b->st_ctim.tv_nsec;
#endif
}
static int mount_ok(int root, int fd) {
    struct stat a,b;
    if (fstat(root,&a) || fstat(fd,&b) || a.st_dev != b.st_dev) return 0;
#ifdef __APPLE__
    struct statfs x,y;
    if (fstatfs(root,&x) || fstatfs(fd,&y) || strcmp(x.f_mntonname,y.f_mntonname)) return 0;
#endif
    return 1;
}
static int open_child(int root, int parent, const char *name, int folder) {
    struct stat before;
    if (fstatat(parent,name,&before,AT_SYMLINK_NOFOLLOW)) return -1;
    if (folder ? !S_ISDIR(before.st_mode) : (!S_ISREG(before.st_mode) || before.st_nlink != 1)) {
        errno = EACCES; return -1;
    }
    int flags = O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK | (folder ? O_DIRECTORY : 0);
    int fd;
#ifdef __linux__
    struct z_open_how how = { (uint64_t)flags, 0, Z_NO_XDEV | Z_NO_SYMLINKS | Z_BENEATH };
    fd = (int)syscall(SYS_openat2, parent, name, &how, sizeof(how));
#else
    fd = openat(parent, name, flags);
#endif
    if (fd < 0) return -1;
    struct stat st;
    if (fstat(fd,&st) || !same_id(&before,&st) || !mount_ok(root,fd) ||
        (folder ? !S_ISDIR(st.st_mode) : (!S_ISREG(st.st_mode) || st.st_nlink != 1))) {
        close(fd); errno = EACCES; return -1;
    }
    return fd;
}

// Defend the ABI even when called directly rather than through Blood.
static int component(const char *p, size_t n) {
    if (!n || n > 255 || p[0] == '.') return 0;
    for (size_t i=0; i<n; i++) {
        unsigned char c=(unsigned char)p[i];
        if (c < 32 || c == 127 || c == '\\' || c == '/') return 0;
        if (c == 0xc2 && i+1<n && (unsigned char)p[i+1] >= 0x80 && (unsigned char)p[i+1] <= 0x9f) return 0;
    }
    return 1;
}
// Do not hand undecodable names across the UTF-8 ABI.
static int utf8(const unsigned char *s, size_t n) {
    for (size_t i=0; i<n;) {
        unsigned c=s[i++], need=0; uint32_t v=0, min=0;
        if (c < 0x80) continue;
        if (c >= 0xc2 && c <= 0xdf) { need=1; v=c&31; min=0x80; }
        else if (c >= 0xe0 && c <= 0xef) { need=2; v=c&15; min=0x800; }
        else if (c >= 0xf0 && c <= 0xf4) { need=3; v=c&7; min=0x10000; }
        else return 0;
        if (i+need > n) return 0;
        while (need--) { unsigned x=s[i++]; if ((x&0xc0)!=0x80) return 0; v=(v<<6)|(x&63); }
        if (v < min || v > 0x10ffff || (v >= 0xd800 && v <= 0xdfff)) return 0;
    }
    return 1;
}
// Nine overrides, two Cargo files and four macOS paths for each of
// two homes. Keep both the configured and canonical spelling of each.
#define Z_SECRETS_MAX (2u * (9u + 2u + 4u * 2u))
struct policy { char root[Z_PATH_MAX+1], secret[Z_SECRETS_MAX][Z_PATH_MAX+1]; size_t n; };

static unsigned char fold_ascii(unsigned char c) { return c >= 'A' && c <= 'Z' ? (unsigned char)(c+32) : c; }
static int within(const char *path, const char *base) {
    size_t i=0;
    while (base[i] && path[i] && fold_ascii((unsigned char)base[i])==fold_ascii((unsigned char)path[i])) i++;
    if (base[i]) return 0;
    return i==1 || path[i]==0 || path[i]=='/';
}
static int hidden_ancestor(const char *path) {
    for (size_t i=1; path[i]; i++) if (path[i]=='.' && path[i-1]=='/') return 1;
    return 0;
}
static int clean_absolute(const char *path) {
    size_t n=strlen(path), part=1;
    if (!n || n>Z_PATH_MAX || path[0]!='/') return 0;
    for (size_t i=1; i<=n; i++) {
        unsigned char c=(unsigned char)path[i];
        if (c && (c<32 || c==127 || c=='\\')) return 0;
        if (c=='/' || !c) {
            size_t len=i-part;
            if (!len || (len==1 && path[part]=='.') || (len==2 && path[part]=='.' && path[part+1]=='.')) return 0;
            part=i+1;
        }
    }
    return 1;
}
// Resolve an existing sensitive path, or an absent final leaf whose parent
// can be resolved. Anything more ambiguous denies the whole operation.
static int add_secret(struct policy *p, const char *raw) {
    if (!raw || !*raw) return 1;
    if (!clean_absolute(raw) || p->n+2>Z_SECRETS_MAX) return 0;
    char resolved[Z_PATH_MAX+1];
    if (!realpath(raw,resolved)) {
        if (errno!=ENOENT) return 0;
        char parent[Z_PATH_MAX+1]; size_t n=strlen(raw);
        memcpy(parent,raw,n+1);
        char *last=strrchr(parent,'/');
        if (!last || last==parent || !last[1]) return 0;
        const char *leaf=raw+(last-parent)+1;
#ifdef __APPLE__
        // A missing non-ASCII leaf cannot be compared reliably on a
        // normalization- and case-insensitive volume without opening it.
        for (const unsigned char *c=(const unsigned char *)leaf; *c; c++) if (*c>=128) return 0;
#endif
        *last=0;
        if (!realpath(parent,resolved)) return 0;
        size_t at=strlen(resolved), len=strlen(leaf);
        if (at+1+len>Z_PATH_MAX) return 0;
        resolved[at++]='/'; memcpy(resolved+at,leaf,len+1);
    }
    strcpy(p->secret[p->n++],raw);
    strcpy(p->secret[p->n++],resolved);
    return 1;
}
static int blocked(const struct policy *p, const char *path) {
    for (size_t i=0; i<p->n; i++) if (within(path,p->secret[i])) return 1;
    return 0;
}
static int fd_path(int fd, char *path) {
    struct stat current, observed;
    if (fstat(fd,&current)) return 0;
#ifdef __APPLE__
    if (fcntl(fd,F_GETPATH,path)<0) return 0;
#else
    char link[64]; int len=snprintf(link,sizeof link,"/proc/self/fd/%d",fd);
    if (len<0 || (size_t)len>=sizeof link) return 0;
    ssize_t got=readlink(link,path,Z_PATH_MAX);
    if (got<=0 || got>=Z_PATH_MAX) return 0;
    path[got]=0;
#endif
    return clean_absolute(path) && !stat(path,&observed) && same_id(&current,&observed);
}
// Match the Windows policy for a relocated Cargo profile. Resolve each
// credential separately because a leaf may link outside the directory.
static int cargo_secrets(char paths[2][Z_PATH_MAX+1]) {
    const char *home=getenv("CARGO_HOME");
    if (!home || !*home) return 1;
    size_t len=strlen(home);
    while (len>1 && home[len-1]=='/') len--;
    if (len>Z_PATH_MAX) return 0;
    memcpy(paths[0],home,len);
    paths[0][len]=0;
    if (!clean_absolute(paths[0])) return 0;
    struct stat st;
    // Protect the directory until it exists. Re-evaluate on every access.
    if (stat(paths[0],&st)) return errno==ENOENT;
    if (!S_ISDIR(st.st_mode)) return 0;
    const char *suffix[]={"/credentials","/credentials.toml"};
    for (size_t i=0; i<2; i++) {
        if (len+strlen(suffix[i])>Z_PATH_MAX) return 0;
        memcpy(paths[i],home,len);
        strcpy(paths[i]+len,suffix[i]);
    }
    return 1;
}
static int policy_root(int fd, struct policy *p) {
    p->n=0;
    struct stat current;
    if (fstat(fd,&current) || !S_ISDIR(current.st_mode) || !fd_path(fd,p->root) || hidden_ancestor(p->root)) return 0;
    char scratch[16384], home_real[Z_PATH_MAX+1]; struct passwd rec, *pw=NULL;
    if (getpwuid_r(getuid(),&rec,scratch,sizeof scratch,&pw) || !pw || !pw->pw_dir || !realpath(pw->pw_dir,home_real)) return 0;
    if (within(home_real,p->root)) return 0;
    char env_home[Z_PATH_MAX+1] = "";
    const char *home=getenv("HOME");
    if (home && *home) {
        if (!clean_absolute(home) || !realpath(home,env_home) || within(env_home,p->root)) return 0;
    }
    char cargo[2][Z_PATH_MAX+1]={{0}};
    if (!cargo_secrets(cargo) || !add_secret(p,cargo[0]) || !add_secret(p,cargo[1])) return 0;
    const char *vars[]={"XDG_CONFIG_HOME","GH_CONFIG_DIR","GOOGLE_APPLICATION_CREDENTIALS",
        "AWS_SHARED_CREDENTIALS_FILE","CLOUDSDK_CONFIG","DOCKER_CONFIG","NETRC","NPM_CONFIG_USERCONFIG","ZARYA_HOME"};
    for (size_t i=0; i<sizeof vars/sizeof vars[0]; i++) if (!add_secret(p,getenv(vars[i]))) return 0;
#ifdef __APPLE__
    const char *mac[]={"/Library/Keychains","/Library/Application Support","/Library/Accounts","/Library/Safari"};
    const char *homes[]={home_real,env_home};
    for (size_t h=0; h<sizeof homes/sizeof homes[0]; h++) {
        if (!homes[h][0] || (h==1 && !strcmp(homes[0],homes[1]))) continue;
        char library[Z_PATH_MAX+1]; struct stat st;
        int ln=snprintf(library,sizeof library,"%s/Library",homes[h]);
        if (ln<0 || (size_t)ln>=sizeof library) return 0;
        int missing=stat(library,&st)!=0;
        if (missing && errno!=ENOENT) return 0;
        for (size_t i=0; i<sizeof mac/sizeof mac[0]; i++) {
            char path[Z_PATH_MAX+1];
            int n=snprintf(path,sizeof path,"%s%s",homes[h],mac[i]);
            if (n<0 || (size_t)n>=sizeof path) return 0;
            if (missing) {
                // Home is resolved; no Library exists to redirect these yet.
                // Re-evaluate on every operation, including after creation.
                if (p->n>=Z_SECRETS_MAX) return 0;
                strcpy(p->secret[p->n++],path);
            } else if (!add_secret(p,path)) return 0;
        }
    }
#endif
    return !blocked(p,p->root);
}
#ifdef __linux__
// A mountinfo entry identifies a mounted subtree by filesystem device and
// filesystem-relative root. This catches bind aliases even when their visible
// pathnames do not overlap. Unknown backing filesystems are refused: overlay,
// network and FUSE layers can alias an inode across different device numbers.
#define BUILD_MOUNT_MAX 8192u
#define BUILD_MOUNT_BYTES (4u * 1024u * 1024u)
#define BUILD_ROOT_MAX 256u
struct build_mount { char *point, *root, *type; unsigned major, minor; };
struct build_mounts { struct build_mount *v; size_t n; };

static void build_mounts_free(struct build_mounts *table) {
    for (size_t i=0; i<table->n; i++) {
        free(table->v[i].point); free(table->v[i].root); free(table->v[i].type);
    }
    free(table->v); table->v=NULL; table->n=0;
}

// mountinfo escapes whitespace and backslash as three octal digits.
static int build_unescape(const char *source, char *out, size_t cap) {
    size_t at=0;
    while (*source) {
        unsigned char c=(unsigned char)*source++;
        if (c=='\\') {
            if (!source[0] || !source[1] || !source[2]) return 0;
            if (!strncmp(source,"040",3)) c=' ';
            else if (!strncmp(source,"011",3)) c='\t';
            else if (!strncmp(source,"012",3)) c='\n';
            else if (!strncmp(source,"134",3)) c='\\';
            else return 0;
            source+=3;
        }
        if (!c || at+1>=cap) return 0;
        out[at++]=(char)c;
    }
    out[at]=0;
    return at && out[0]=='/' && (at==1 || out[at-1]!='/');
}

static int build_mounts_read(struct build_mounts *table) {
    FILE *f=fopen("/proc/self/mountinfo","re");
    if (!f) return 0;
    char line[16385]; size_t total=0; int ok=0;
    table->v=calloc(BUILD_MOUNT_MAX,sizeof *table->v);
    if (!table->v) goto done;
    while (fgets(line,sizeof line,f)) {
        size_t len=strlen(line);
        if (!len || line[len-1]!='\n' || len>BUILD_MOUNT_BYTES-total || table->n>=BUILD_MOUNT_MAX) goto done;
        total+=len; line[len-1]=0;
        char *save=NULL, *field[6];
        for (size_t i=0; i<6; i++) if (!(field[i]=strtok_r(i ? NULL : line," ",&save))) goto done;
        unsigned major,minor; char extra;
        if (sscanf(field[2],"%u:%u%c",&major,&minor,&extra)!=2) goto done;
        char root[Z_PATH_MAX+1], point[Z_PATH_MAX+1];
        if (!build_unescape(field[3],root,sizeof root) || !build_unescape(field[4],point,sizeof point)) goto done;
        char *token;
        while ((token=strtok_r(NULL," ",&save)) && strcmp(token,"-")) {}
        if (!token || !(token=strtok_r(NULL," ",&save))) goto done;
        struct build_mount *m=&table->v[table->n++];
        m->major=major; m->minor=minor;
        m->root=strdup(root); m->point=strdup(point); m->type=strdup(token);
        if (!m->root || !m->point || !m->type) goto done;
    }
    if (ferror(f) || !table->n) goto done;
    ok=1;
done:
    if (fclose(f)) ok=0;
    if (!ok) build_mounts_free(table);
    return ok;
}

// Resolve symlinks in the longest existing prefix; append the lexical tail.
// Normalize '.' and '..' first so a missing intermediate path cannot hide an
// overlap. Reject relative, overlong and otherwise ambiguous input.
static int build_resolve(const char *path, char *normal, char *resolved) {
    if (!path || path[0]!='/' || strlen(path)>Z_PATH_MAX) return 0;
    size_t offsets[Z_DEPTH_MAX+1], depth=0, used=1;
    normal[0]='/'; normal[1]=0;
    const char *p=path+1;
    while (*p) {
        while (*p=='/') p++;
        if (!*p) break;
        const char *end=strchr(p,'/');
        size_t n=end ? (size_t)(end-p) : strlen(p);
        for (size_t i=0; i<n; i++) if ((unsigned char)p[i]<32 || p[i]==127 || p[i]=='\\') return 0;
        if (n==1 && p[0]=='.') { p+=n; continue; }
        if (n==2 && p[0]=='.' && p[1]=='.') {
            if (!depth) return 0;
            used=offsets[--depth]; normal[used]=0; p+=n; continue;
        }
        if (!n || n>255 || depth>=Z_DEPTH_MAX) return 0;
        offsets[depth++]=used;
        if (used>1) normal[used++]='/';
        if (n>Z_PATH_MAX-used) return 0;
        memcpy(normal+used,p,n); used+=n; normal[used]=0; p+=n;
    }
    char prefix[Z_PATH_MAX+1]; memcpy(prefix,normal,used+1);
    size_t cut=used;
    for (;;) {
        if (realpath(prefix,resolved)) {
            size_t base=strlen(resolved), tail=used-cut;
            if (base==1 && resolved[0]=='/' && tail && normal[cut]=='/') { base=0; resolved[0]=0; }
            if (tail>Z_PATH_MAX-base) return 0;
            memcpy(resolved+base,normal+cut,tail+1);
            return 1;
        }
        if (errno!=ENOENT || cut<=1) return 0;
        char *slash=strrchr(prefix,'/');
        if (!slash) return 0;
        cut=(size_t)(slash-prefix);
        if (!cut) { cut=1; prefix[1]=0; }
        else prefix[cut]=0;
    }
}

struct build_location { unsigned major, minor; char path[Z_PATH_MAX+1]; };
static int build_location(const struct build_mounts *table, const char *path, struct build_location *out) {
    const struct build_mount *best=NULL; size_t length=0;
    for (size_t i=0; i<table->n; i++) {
        const struct build_mount *m=&table->v[i];
        size_t n=strlen(m->point);
        if (!within(path,m->point)) continue;
        if (n>length) { best=m; length=n; }
        else if (n==length) return 0; // stacked or case-ambiguous mounts
    }
    if (!best || (strcmp(best->type,"ext4") && strcmp(best->type,"xfs") && strcmp(best->type,"tmpfs"))) return 0;
    const char *tail=path+length;
    if (length==1 && best->point[0]=='/' && *tail) tail--;
    size_t base=strlen(best->root), n=strlen(tail);
    if (base==1 && best->root[0]=='/' && *tail=='/') base=0;
    if (base+n>Z_PATH_MAX) return 0;
    memcpy(out->path,best->root,base);
    memcpy(out->path+base,tail,n+1);
    if (!out->path[0]) strcpy(out->path,"/");
    out->major=best->major; out->minor=best->minor;
    return 1;
}

static int build_overlap(const struct build_location *a, const struct build_location *b) {
    return a->major==b->major && a->minor==b->minor &&
           (within(a->path,b->path) || within(b->path,a->path));
}

// The caller must pass exactly every recursive read-only mount source it will
// give to bwrap, and must not add another source after this check. Recheck on
// each invocation. This reports 1 only when the current mount snapshot proves
// separation; any parsing, resolution, alias or nesting ambiguity returns 0.
int zarya_build_mounts_ok(int project, const char *const roots[], size_t nroots) {
    if (project<3 || !roots || !nroots || nroots>BUILD_ROOT_MAX) return 0;
    struct stat st; char project_path[Z_PATH_MAX+1];
    if (fstat(project,&st) || !S_ISDIR(st.st_mode) || !fd_path(project,project_path)) return 0;
    struct build_mounts table={0};
    if (!build_mounts_read(&table)) return 0;
    int ok=0;
    struct build_location *mount_roots=calloc(nroots,sizeof *mount_roots);
    if (!mount_roots) goto done;
    for (size_t i=0; i<nroots; i++) {
        char raw[Z_PATH_MAX+1], resolved[Z_PATH_MAX+1];
        if (!build_resolve(roots[i],raw,resolved) || stat(resolved,&st) || !S_ISDIR(st.st_mode)) goto done;
        for (size_t j=0; j<table.n; j++) {
            const char *mp=table.v[j].point;
            if ((within(mp,raw) && strlen(mp)>strlen(raw)) ||
                (within(mp,resolved) && strlen(mp)>strlen(resolved))) goto done;
        }
        if (!build_location(&table,resolved,&mount_roots[i])) goto done;
    }
    char scratch[16384]; struct passwd rec,*pw=NULL;
    if (getpwuid_r(getuid(),&rec,scratch,sizeof scratch,&pw) || !pw || !pw->pw_dir) goto done;
    char cargo[2][Z_PATH_MAX+1]={{0}};
    if (!cargo_secrets(cargo)) goto done;
    const char *paths[]={project_path,pw->pw_dir,cargo[0],cargo[1],getenv("HOME"),getenv("XDG_CONFIG_HOME"),
        getenv("GH_CONFIG_DIR"),getenv("GOOGLE_APPLICATION_CREDENTIALS"),getenv("AWS_SHARED_CREDENTIALS_FILE"),
        getenv("CLOUDSDK_CONFIG"),getenv("DOCKER_CONFIG"),getenv("NETRC"),getenv("NPM_CONFIG_USERCONFIG"),getenv("ZARYA_HOME")};
    for (size_t i=0; i<sizeof paths/sizeof paths[0]; i++) {
        if (!paths[i] || !*paths[i]) continue;
        char raw[Z_PATH_MAX+1], resolved[Z_PATH_MAX+1];
        if (!build_resolve(paths[i],raw,resolved)) goto done;
        for (int pass=0; pass<2; pass++) {
            struct build_location protected_path;
            if (!build_location(&table,pass ? resolved : raw,&protected_path)) goto done;
            for (size_t j=0; j<nroots; j++) if (build_overlap(&protected_path,&mount_roots[j])) goto done;
        }
    }
    ok=1;
done:
    free(mount_roots); build_mounts_free(&table);
    return ok;
}
#endif

static int policy_fd(const struct policy *p, int fd) {
    char path[Z_PATH_MAX+1];
    return fd_path(fd,path) && within(path,p->root) && !blocked(p,path);
}
int32_t zarya_root(void) {
    int fd=open(".",O_RDONLY|O_DIRECTORY|O_CLOEXEC|O_NOFOLLOW);
    if (fd < 0) return -1;
    struct policy p;
    if (!policy_root(fd,&p)) { close(fd); return -1; }
    return fd;
}
int32_t zarya_release(int32_t fd) { return close(fd) == 0 ? 0 : -1; }

struct walk { int fd[Z_DEPTH_MAX+1]; char name[Z_DEPTH_MAX][256]; size_t count; };
static void close_walk(struct walk *w) { while (w->count) close(w->fd[--w->count]); }
static int walk_ok(const struct walk *w) {
    for (size_t i=1; i<w->count; i++) {
        struct stat a,b;
        if (fstat(w->fd[i],&a) || fstatat(w->fd[i-1],w->name[i-1],&b,AT_SYMLINK_NOFOLLOW) || !same_id(&a,&b)) return 0;
    }
    return 1;
}
static int descend(struct walk *w, const char *p, size_t n, int folder) {
    if (w->count > Z_DEPTH_MAX || !component(p,n) || !utf8((const unsigned char *)p,n)) return 0;
    memcpy(w->name[w->count-1],p,n); w->name[w->count-1][n]=0;
    int fd=open_child(w->fd[0],w->fd[w->count-1],w->name[w->count-1],folder);
    if (fd < 0) return 0;
    w->fd[w->count++]=fd;
    return walk_ok(w);
}
static int64_t read_file(int fd, uint8_t *out, size_t cap) {
    struct stat before,after;
    if (fstat(fd,&before) || !S_ISREG(before.st_mode) || before.st_nlink != 1 || before.st_size < 0) return -1;
    if ((uint64_t)before.st_size > cap) return -2;
    size_t used=0;
    while (used < cap) {
        ssize_t n=read(fd,out+used,cap-used);
        if (n < 0) { if (errno==EINTR) continue; return -1; }
        if (!n) break;
        used+=(size_t)n;
    }
    unsigned char extra;
    ssize_t n;
    do { n=read(fd,&extra,1); } while (n<0 && errno==EINTR);
    if (n<0) return -1;
    if (n>0) return -2;
    if (fstat(fd,&after) || !unchanged(&before,&after) || (uint64_t)after.st_size != used) return -1;
    return (int64_t)used;
}
static int64_t list_dir(int root, int dir, uint8_t *out, size_t cap, const struct policy *policy) {
    struct stat before,after;
    if (fstat(dir,&before) || !S_ISDIR(before.st_mode)) return -1;
    // A new open file description: dup() would share and advance root's offset.
    int copy=open_child(root,dir,".",1);
    if (copy<0) return -1;
    DIR *d=fdopendir(copy);
    if (!d) { close(copy); return -1; }
    size_t used=0, scanned=0; int64_t result=-1;
    for (;;) {
        errno=0; struct dirent *e=readdir(d);
        if (!e) { if (errno) goto done; break; }
        if (++scanned > Z_ENTRIES_MAX) { result=-2; goto done; }
        size_t len=strlen(e->d_name);
        if (!component(e->d_name,len) || !utf8((const unsigned char *)e->d_name,len)) continue;
        struct stat info;
        if (fstatat(dir,e->d_name,&info,AT_SYMLINK_NOFOLLOW)) goto done;
        int folder=S_ISDIR(info.st_mode);
        if (!folder && (!S_ISREG(info.st_mode) || info.st_nlink != 1)) continue;
        int child=open_child(root,dir,e->d_name,folder);
        if (child<0) continue;
        struct stat got;
        int ok=!fstat(child,&got) && same_id(&got,&info);
        int allowed=ok && policy_fd(policy,child);
        close(child);
        if (!ok) goto done;
        if (!allowed) continue;
        size_t needed=len+(size_t)folder+1;
        if (needed > cap-used) { result=-2; goto done; }
        memcpy(out+used,e->d_name,len); used+=len;
        if (folder) out[used++]='/';
        out[used++]=0;
    }
    if (fstat(dir,&after) || !unchanged(&before,&after)) goto done;
    result=(int64_t)used;
done:
    closedir(d); return result;
}
int64_t zarya_inspect(int32_t root, uint32_t mode, const uint8_t *path, uint64_t path_len, uint8_t *out, uint64_t cap) {
    if (mode>3 || !path || !path_len || path_len>Z_PATH_MAX || cap>SIZE_MAX || cap>INT64_MAX || (!out && cap)) return -1;
    struct policy policy;
    if (!policy_root(root,&policy)) return -1;
    struct walk w={0};
    // open_child accepts "." only internally. It anchors an independent fd.
    int base=open_child(root,root,".",1);
    if (base<0) return -1;
    w.fd[w.count++]=base;
    int64_t result=-1;
    if (mode==3) {
        // Only the two fixed root guides have a distinguishable missing
        // result. Any unsafe object or changed identity denies the request.
        const char *name = path_len==9 && !memcmp(path,"AGENTS.md",9) ? "AGENTS.md" :
                           path_len==9 && !memcmp(path,"CLAUDE.md",9) ? "CLAUDE.md" : NULL;
        if (!name) goto done;
        struct stat found;
        if (fstatat(base,name,&found,AT_SYMLINK_NOFOLLOW)) { if (errno==ENOENT) result=-3; goto done; }
        int file=open_child(base,base,name,0);
        if (file<0) goto done;
        struct stat a,b;
        if (policy_fd(&policy,file) && fstat(file,&a)==0 && same_id(&found,&a)) {
            result=read_file(file,out,(size_t)cap);
            if (fstatat(base,name,&b,AT_SYMLINK_NOFOLLOW) || !same_id(&a,&b)) result=-1;
        }
        close(file);
        if (!walk_ok(&w) || !policy_fd(&policy,base)) result=-1;
        goto done;
    }
    if (!(path_len==1 && path[0]=='.')) {
        size_t begin=0;
        for (size_t i=0; i<=path_len; i++) {
            if (i<path_len && path[i]!='/') continue;
            int folder=(i<path_len || mode!=0);
            if (!descend(&w,(const char *)path+begin,i-begin,folder)) goto done;
            if (!policy_fd(&policy,w.fd[w.count-1])) goto done;
            begin=i+1;
        }
    } else if (mode==0) goto done;
    if (!walk_ok(&w)) goto done;
    if (mode==1) result=list_dir(w.fd[0],w.fd[w.count-1],out,(size_t)cap,&policy);
    else if (mode==0) result=read_file(w.fd[w.count-1],out,(size_t)cap);
    else {
        int file=open_child(w.fd[0],w.fd[w.count-1],".gitignore",0);
        if (file<0) { if (errno==ENOENT) result=-3; goto done; }
        struct stat a,b;
        if (policy_fd(&policy,file) && fstat(file,&a)==0) {
            result=read_file(file,out,(size_t)cap);
            if (fstatat(w.fd[w.count-1],".gitignore",&b,AT_SYMLINK_NOFOLLOW) || !same_id(&a,&b)) result=-1;
        }
        close(file);
    }
    if (!walk_ok(&w) || !policy_fd(&policy,w.fd[0])) result=-1;
done:
    close_walk(&w); return result;
}

#include "project_publish.c"

// Profiles come only from explicitly named, external, operator-owned
// directories. Keep the directory open throughout enumeration and copying.
static int profile_order(const void *a, const void *b) {
    return strcmp(*(const char *const *)a, *(const char *const *)b);
}
int64_t zarya_profiles(int root, const char *src, uint64_t len, char *out, uint64_t cap) {
    char path[Z_PATH_MAX+1], cwd[Z_PATH_MAX+1], actual[Z_PATH_MAX+1];
    if (!src || !out || !len || len>Z_PATH_MAX || memchr(src,0,len) || !fd_path(root,cwd)) return -1;
    memcpy(path,src,len); path[len]=0;
    if (!clean_absolute(path)) return -1;
    int fd=open("/", O_RDONLY|O_CLOEXEC|O_DIRECTORY);
    if (fd<0) return -1;
    struct stat dir={0}, check, project;
    if (fstat(root,&project)) { close(fd); return -1; }
    char *save=NULL;
    for (char *p=strtok_r(path+1,"/",&save); p; p=strtok_r(NULL,"/",&save)) {
        int next=openat(fd,p,O_RDONLY|O_DIRECTORY|O_NOFOLLOW|O_CLOEXEC);
        close(fd);
        if (next<0) return -1;
        fd=next;
        if (fstat(fd,&dir) || same_id(&dir,&project) || (dir.st_uid && dir.st_uid!=geteuid()) ||
            ((dir.st_mode&0022) && !(dir.st_mode&S_ISVTX))) { close(fd); return -1; }
    }
    if (dir.st_uid!=geteuid() || (dir.st_mode&0022) || !fd_path(fd,actual) ||
        within(cwd,actual) || within(actual,cwd)) { close(fd); return -1; }
    DIR *d=fdopendir(fd);
    if (!d) { close(fd); return -1; }
    int64_t status=-1;
    char *names[32];
    size_t count=0, scanned=0, used=0;
    for (;;) {
        errno=0;
        struct dirent *e=readdir(d);
        if (!e) { if (errno) goto done; break; }
        if (++scanned>16384) goto done;
        size_t n=strlen(e->d_name);
        if (n<4 || strcmp(e->d_name+n-4,".lua")) continue;
        if (count==32 || !(names[count]=strdup(e->d_name))) goto done;
        ++count;
    }
    qsort(names,count,sizeof names[0],profile_order);
    for (size_t i=0;i<count;i++) {
        struct stat a,b;
        if (fstatat(fd,names[i],&a,AT_SYMLINK_NOFOLLOW) || !S_ISREG(a.st_mode) || a.st_nlink!=1 ||
            a.st_uid!=geteuid() || (a.st_mode&0022) || a.st_size<0 || a.st_size>131072 ||
            (uint64_t)a.st_size>=cap-used) goto done;
        int file=openat(fd,names[i],O_RDONLY|O_NONBLOCK|O_CLOEXEC|O_NOFOLLOW);
        if (file<0) goto done;
        if (fstat(file,&b) || !unchanged(&a,&b)) { close(file); goto done; }
        size_t left=(size_t)a.st_size;
        while (left) {
            ssize_t got=read(file,out+used,left);
            if (got<0 && errno==EINTR) continue;
            if (got<=0 || memchr(out+used,0,(size_t)got)) { close(file); goto done; }
            used+=(size_t)got; left-=(size_t)got;
        }
        int ok=!fstat(file,&b) && unchanged(&a,&b);
        close(file);
        if (!ok) goto done;
        out[used++]=0;
    }
    if (!fstat(fd,&check) && unchanged(&dir,&check) && fd_path(fd,path) && !strcmp(path,actual))
        status=(int64_t)used;
done:
    for (size_t i=0;i<count;i++) free(names[i]);
    closedir(d);
    return status;
}
