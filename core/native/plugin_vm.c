// SPDX-License-Identifier: Apache-2.0
// LuaJIT profile VM. The caller must serialize access and pass only handles
// returned by zpl_open. The trusted adapter must sandbox each plugin and must
// propagate hook errors out of coroutine.resume; see the contract below.
#ifndef _WIN32
#define _POSIX_C_SOURCE 200809L
#endif
#include <stdint.h>
#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
static uint64_t z_ticks(void) { return GetTickCount64(); }
#else
#include <time.h>
static uint64_t z_ticks(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) return UINT64_MAX;
    return (uint64_t)t.tv_sec * 1000 + (uint64_t)t.tv_nsec / 1000000;
}
#endif
#include <stddef.h>
#include <stdlib.h>
#include <string.h>

// LuaJIT 2.1 Lua 5.1 ABI; statically linked by the host.
typedef struct lua_State lua_State;
typedef struct lua_Debug lua_Debug;
typedef void *(*lua_Alloc)(void *, void *, size_t, size_t);
typedef int (*lua_CFunction)(lua_State *);
typedef void (*lua_Hook)(lua_State *, lua_Debug *);
extern lua_State *lua_newstate(lua_Alloc, void *);
extern void lua_close(lua_State *);
extern int lua_cpcall(lua_State *, lua_CFunction, void *);
extern void *lua_touserdata(lua_State *, int);
extern lua_Alloc lua_getallocf(lua_State *, void **);
extern void luaL_openlibs(lua_State *);
extern int luaL_loadbufferx(lua_State *, const char *, size_t, const char *, const char *);
extern int luaL_ref(lua_State *, int);
extern void lua_rawgeti(lua_State *, int, int);
extern void lua_pushlstring(lua_State *, const char *, size_t);
extern void lua_pushboolean(lua_State *, int);
extern void lua_call(lua_State *, int, int);
extern int lua_error(lua_State *);
extern int lua_type(lua_State *, int);
extern const char *lua_tolstring(lua_State *, int, size_t *);
extern int lua_sethook(lua_State *, lua_Hook, int, int);
extern int luaJIT_setmode(lua_State *, int, int);

#define Z_REGISTRY (-10000)
#define Z_TSTRING 4
#define Z_TFUNCTION 6
#define Z_MASKCOUNT 8
#define Z_JIT_ENGINE 0
#define Z_JIT_OFF 0
#define Z_MEMORY (16u * 1024u * 1024u)
#define Z_ADAPTER_MAX (1024u * 1024u)
#define Z_SOURCE_MAX (8u * 1024u * 1024u)
#define Z_OUTPUT_MAX (8u * 1024u * 1024u)
#define Z_HOOK_COUNT 1000
#define Z_INSTRUCTION_TICKS 5000u
#define Z_DEADLINE_MS 2000u

typedef struct {
    lua_State *L;
    size_t used;
    int dispatcher;
    int bad;
    unsigned ticks;
    uint64_t started;
} ProfileVM;

typedef struct {
    ProfileVM *vm;
    const uint8_t *adapter;
    size_t size;
} OpenArgs;

typedef struct {
    ProfileVM *vm;
    const uint8_t *op, *name, *data;
    size_t olen, nlen, dlen;
    uint8_t *output;
    size_t cap;
    int64_t result;
} StepArgs;

// Lua may pass a type tag as oldsize for a NULL pointer; ignore it there.
// A failed realloc leaves its original block accounted for and poisons the VM.
static void *z_alloc(void *ud, void *ptr, size_t oldsize, size_t newsize) {
    ProfileVM *vm = (ProfileVM *)ud;
    size_t prior = ptr ? oldsize : 0;
    if (prior > vm->used) { vm->bad = 1; return NULL; }
    if (!newsize) {
        free(ptr);
        vm->used -= prior;
        return NULL;
    }
    if (newsize > Z_MEMORY || vm->used - prior > Z_MEMORY - newsize) {
        vm->bad = 1;
        return NULL;
    }
    void *next = realloc(ptr, newsize);
    if (!next) { vm->bad = 1; return NULL; }
    vm->used = vm->used - prior + newsize;
    return next;
}

// LuaJIT keeps hook state on global_State, so this hook covers coroutines in
// the same VM. A boolean error avoids allocating while already at cap.
static void z_hook(lua_State *L, lua_Debug *ar) {
    (void)ar;
    void *ud = NULL;
    (void)lua_getallocf(L, &ud);
    ProfileVM *vm = (ProfileVM *)ud;
    if (!vm) return;
    vm->ticks++;
    if (vm->bad || vm->ticks >= Z_INSTRUCTION_TICKS ||
        z_ticks() - vm->started >= Z_DEADLINE_MS) {
        vm->bad = 1;
        lua_pushboolean(L, 0);
        (void)lua_error(L);
    }
}

// Called only by lua_cpcall. In particular, opening libraries, compiling,
// allocating Lua values, invocation and registry writes are all protected.
static int z_open_call(lua_State *L) {
    OpenArgs *a = (OpenArgs *)lua_touserdata(L, 1);
    ProfileVM *vm = a->vm;
    luaL_openlibs(L);
    // luaopen_jit enables trace compilation while registering the libraries.
    // Disable it afterwards so a hot loop cannot skip count hooks.
    if (!luaJIT_setmode(L, 0, Z_JIT_ENGINE | Z_JIT_OFF)) return lua_error(L);
    (void)lua_sethook(L, z_hook, Z_MASKCOUNT, Z_HOOK_COUNT);
    if (luaL_loadbufferx(L, (const char *)a->adapter, a->size, "=trusted-adapter", "t") != 0)
        return lua_error(L);
    lua_call(L, 0, 1);
    if (lua_type(L, -1) != Z_TFUNCTION) {
        lua_pushboolean(L, 0);
        return lua_error(L);
    }
    vm->dispatcher = luaL_ref(L, Z_REGISTRY);
    return 0;
}

static int z_step_call(lua_State *L) {
    StepArgs *a = (StepArgs *)lua_touserdata(L, 1);
    lua_rawgeti(L, Z_REGISTRY, a->vm->dispatcher);
    lua_pushlstring(L, (const char *)a->op, a->olen);
    lua_pushlstring(L, (const char *)a->name, a->nlen);
    if (a->olen == 4 && !memcmp(a->op, "load", 4)) {
        if (luaL_loadbufferx(L, (const char *)a->data, a->dlen, "=profile-plugin", "t") != 0)
            return lua_error(L);
    } else {
        lua_pushlstring(L, (const char *)a->data, a->dlen);
    }
    lua_call(L, 3, 1);
    if (lua_type(L, -1) != Z_TSTRING) {
        lua_pushboolean(L, 0);
        return lua_error(L);
    }
    size_t n = 0;
    const char *text = lua_tolstring(L, -1, &n);
    if (!text || n > a->cap || n > Z_OUTPUT_MAX) {
        lua_pushboolean(L, 0);
        return lua_error(L);
    }
    if (n) memcpy(a->output, text, n);
    a->result = (int64_t)n;
    return 0;
}

uint64_t zpl_open(const uint8_t *trusted_adapter, uint64_t size) {
    if (!trusted_adapter || !size || size > Z_ADAPTER_MAX) return 0;
    ProfileVM *vm = (ProfileVM *)calloc(1, sizeof(*vm));
    if (!vm) return 0;
    vm->L = lua_newstate(z_alloc, vm);
    if (!vm->L || vm->bad) {
        if (vm->L) lua_close(vm->L);
        free(vm);
        return 0;
    }
    vm->started = z_ticks();
    OpenArgs args = {vm, trusted_adapter, (size_t)size};
    int status = lua_cpcall(vm->L, z_open_call, &args);
    if (status || vm->bad || z_ticks() - vm->started >= Z_DEADLINE_MS) {
        lua_close(vm->L);
        free(vm);
        return 0;
    }
    return (uint64_t)(uintptr_t)vm;
}

int64_t zpl_step(uint64_t handle, const uint8_t *op, uint64_t olen,
                 const uint8_t *name, uint64_t nlen, const uint8_t *data, uint64_t dlen,
                 uint8_t *output, uint64_t cap) {
    ProfileVM *vm = (ProfileVM *)(uintptr_t)handle;
    static const uint8_t empty = 0;
    if (!vm || vm->bad) return -1;
    if (!op || !olen || olen > 128 || (!name && nlen) || nlen > 4096 ||
        (!data && dlen) || dlen > Z_SOURCE_MAX || (!output && cap) || cap > Z_OUTPUT_MAX) {
        vm->bad = 1;
        return -1;
    }
    StepArgs args = {vm, op, name ? name : &empty, data ? data : &empty,
                     (size_t)olen, (size_t)nlen, (size_t)dlen,
                     output, (size_t)cap, -1};
    vm->ticks = 0;
    vm->started = z_ticks();
    int status = lua_cpcall(vm->L, z_step_call, &args);
    if (status || vm->bad || z_ticks() - vm->started >= Z_DEADLINE_MS) {
        vm->bad = 1;
        return -1;
    }
    return args.result;
}

void zpl_close(uint64_t handle) {
    ProfileVM *vm = (ProfileVM *)(uintptr_t)handle;
    if (!vm) return;
    lua_close(vm->L);
    free(vm);
}

// Security contract: plugin environments must omit raw pcall/xpcall,
// coroutine/require/load/debug/io/ffi/jit/os, environment and metatable
// escape hatches. The trusted dispatcher may use coroutine.resume only if it
// propagates errors immediately and never retries a failed resume. A Lua hook
// error is catchable: giving plugins an unwrapped catcher defeats the limit.
// Hooks cannot interrupt a long-running native function. Handles are opaque,
// single-owner, non-reentrant and must not be used after close.
