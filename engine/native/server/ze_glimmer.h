// The supported extension surface in addition to QEngine's optional groups.
#pragma once
#include "qe_capi.h"

#ifdef __cplusplus
extern "C" {
#endif
int ze_abi(void);
const char* ze_cuda_archs(void);
int glimmer_has_drafter(void* engine);
const char* glimmer_gsq_variant(void* engine);
// Concurrent text request with its own sampler and no shared prefix. Use the
// regular slot prefill, batch step and release operations on the returned slot.
int ze_glimmer_start_isolated(void* engine, const int* ids, int n,
                              float temperature, float top_p, int top_k,
                              float min_p, unsigned long long seed);
int qe_w2_storage(void* engine, unsigned long long* values, int n);
int qe_w2_stats(void* engine, unsigned long long* counts, int n);
#ifdef __cplusplus
}
#endif
