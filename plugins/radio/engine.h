#ifndef ZARYA_LIVE_ENGINE_H
#define ZARYA_LIVE_ENGINE_H
#include <stddef.h>
/* A composer, sixteen styles and a synthesizer in one block of memory.
   One owner, no allocations, files, locks or callbacks.
   phase: 0 rest, 1 working, 2 file written, 3 error, 4 final cadence, 5 test passed.
   scene: 0 reading, 1 thinking, 2 answering, 3 coding, 4 tool, 5 waiting for
   the user, 6 folding the memory. activity: 0..100, the speed of the stream.
   track: another number asks for the next piece. mixtape: every new piece may
   be in another style. */
enum { ENGINE_STYLES=16 };
size_t engine_size(void);
void engine_init(void *state,unsigned seed);
void engine_set(void *state,int style,int activity,int phase,int scene,int track,int mixtape);
int engine_playing(const void *state);
/* style | bpm<<5 | tonic<<13 | minor<<17 | scene<<18 | bar<<21, bar modulo 512 */
unsigned engine_now(const void *state);
/* 48 kHz interleaved stereo, within -1..1. */
void engine_render(void *state,float *out,unsigned frames);
#endif
