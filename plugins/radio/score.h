#ifndef ZARYA_LIVE_SCORE_H
#define ZARYA_LIVE_SCORE_H
#include <stddef.h>
#ifdef __cplusplus
extern "C" {
#endif
/* Single-owner score. Keep bank alive, immutable and 16-bit aligned. */
size_t score_size(void);
int score_init(void *state, const void *bank, size_t bytes, unsigned seed);
/* style: 0 Night Shift, 1 Hydraulic Press. 0..100 activity.
   phase: 0 rest, 1 working, 2 writing, 3 error, 4 final cadence. */
void score_set(void *state, int style, int activity, int phase);
/* 48 kHz interleaved signed 16-bit stereo. */
void score_render(void *state, short *out, unsigned frames);
#ifdef __cplusplus
}
#endif
#endif
