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
int qe_w2_storage(void* engine, unsigned long long* values, int n);
int qe_w2_stats(void* engine, unsigned long long* counts, int n);
#ifdef __cplusplus
}
#endif
