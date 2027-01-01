// SPDX-License-Identifier: Apache-2.0
// Private reader-state CAS test, with a disposable project and home.
#define _GNU_SOURCE 1
#ifdef __APPLE__
#define _DARWIN_C_SOURCE 1
#endif
#include <assert.h>
#include "../posix/session_store.c"

int main(void) {
    char temp[]="/tmp/zarya-reader-store-XXXXXX";
    assert(mkdtemp(temp));
    char project[512], moved[512], state[512], sessions[512], store[SESSION_PATH];
    assert(snprintf(project,sizeof project,"%s/project",temp)>0);
    assert(snprintf(moved,sizeof moved,"%s/moved",temp)>0);
    assert(snprintf(state,sizeof state,"%s/state",temp)>0);
    assert(!mkdir(project,0700) && !mkdir(state,0700));
    assert(!setenv("ZARYA_HOME",state,1) && !chdir(project));
    int root=open(".",O_RDONLY|O_DIRECTORY|O_CLOEXEC);
    uint8_t cwd[SESSION_PATH], out[READER_LIMIT];
    assert(root>=0 && zarya_reader_store_load(root,out,sizeof out)==0);
    assert(zarya_reader_store_save(root,NULL,0,NULL,0)==-1);
    assert(!zarya_reader_store_save(root,NULL,0,(const uint8_t *)"one",3));
    assert(zarya_reader_store_load(root,out,sizeof out)==3 && !memcmp(out,"one",3));
    assert(zarya_reader_store_save(root,NULL,0,(const uint8_t *)"bad",3)==-1);
    assert(zarya_reader_store_load(root,out,sizeof out)==3 && !memcmp(out,"one",3));
    assert(!zarya_reader_store_save(root,(const uint8_t *)"one",3,(const uint8_t *)"two",3));
    assert(zarya_reader_store_load(root,out,sizeof out)==3 && !memcmp(out,"two",3));
    int dir=zarya_session_dir(root,0,cwd,sizeof cwd);
    assert(dir>=0 && descriptor_path(dir,store));
    int lock=reader_lock(dir,0);
    assert(lock>=0 && zarya_reader_store_load(root,out,sizeof out)==-1);
    assert(zarya_reader_store_save(root,(const uint8_t *)"two",3,(const uint8_t *)"no",2)==-1);
    assert(!close(lock));
    assert(!linkat(dir,READER_FILE,dir,"link",0));
    assert(zarya_reader_store_load(root,out,sizeof out)==-1);
    assert(zarya_reader_store_save(root,(const uint8_t *)"two",3,(const uint8_t *)"no",2)==-1);
    assert(!unlinkat(dir,"link",0));
    assert(!rename(project,moved));
    assert(zarya_reader_store_load(root,out,sizeof out)==-1);
    assert(!rename(moved,project));
    assert(zarya_reader_store_load(root,out,sizeof out)==3 && !memcmp(out,"two",3));
    assert(!unlinkat(dir,READER_FILE,0) && !symlinkat("elsewhere",dir,READER_FILE));
    assert(zarya_reader_store_load(root,out,sizeof out)==-1);
    assert(!unlinkat(dir,READER_FILE,0) && !unlinkat(dir,READER_LOCK,0));
    assert(!close(dir) && !close(root) && !chdir("/"));
    assert(snprintf(sessions,sizeof sessions,"%s/sessions",state)>0);
    assert(!rmdir(store) && !rmdir(sessions) && !rmdir(state) && !rmdir(project) && !rmdir(temp));
    return 0;
}
