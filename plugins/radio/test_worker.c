/* Silent test of the real worker, timers, parameter exchange and render path.
   WinMM is replaced at compile time. The test thread clocks one completion
   at a time to exercise a real full queue, sleep, wake and asynchronous quit. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <mmsystem.h>
#include <stdio.h>
#include <stdlib.h>

#define CHECK(x) do { if (!(x)) { fprintf(stderr,"failed at %d: %s\n",__LINE__,#x); abort(); } } while (0)

#define QUEUE 5
static struct {
    HANDLE ready, closed, wake, thread;
    WAVEHDR *slots[QUEUE];
    unsigned opens, closes, prepared, unprepared, writes, silent, stereo, ringing;
    int reset, faded, drained;
} device;

static MMRESULT mock_open(HWAVEOUT *audio, UINT id, const WAVEFORMATEX *f,
                          DWORD_PTR callback, DWORD_PTR instance, DWORD flags) {
    CHECK(id==WAVE_MAPPER && !instance && f->wFormatTag==WAVE_FORMAT_PCM);
    CHECK(f->nChannels==2 && f->nSamplesPerSec==48000 && f->wBitsPerSample==16);
    CHECK(f->nBlockAlign==4 && f->nAvgBytesPerSec==192000);
    if (flags==WAVE_FORMAT_QUERY) { CHECK(!audio); return MMSYSERR_NOERROR; }
    CHECK(device.opens==device.closes && flags==CALLBACK_EVENT && callback);
    if (!device.thread) {
        CHECK(DuplicateHandle(GetCurrentProcess(),GetCurrentThread(),GetCurrentProcess(),
                              &device.thread,SYNCHRONIZE,FALSE,0));
    }
    *audio=(HWAVEOUT)&device;
    device.wake=(HANDLE)callback;
    device.prepared=device.unprepared=device.writes=device.silent=0;
    device.ringing=device.stereo=0;
    device.reset=device.faded=device.drained=0;
    device.opens++;
    return MMSYSERR_NOERROR;
}

static MMRESULT mock_prepare(HWAVEOUT audio, WAVEHDR *h, UINT size) {
    CHECK(audio==(HWAVEOUT)&device && size==sizeof(*h) && device.prepared<QUEUE);
    CHECK(h->lpData && !h->dwFlags && h->dwBufferLength==960*4);
    device.slots[device.prepared++]=h;
    h->dwFlags=WHDR_PREPARED;
    return MMSYSERR_NOERROR;
}

static MMRESULT mock_write(HWAVEOUT audio, WAVEHDR *h, UINT size) {
    CHECK(audio==(HWAVEOUT)&device && size==sizeof(*h) && device.prepared==QUEUE);
    CHECK(!device.reset && h==device.slots[device.writes%QUEUE]);
    CHECK((h->dwFlags & (WHDR_PREPARED|WHDR_INQUEUE))==WHDR_PREPARED);
    const short *p=(const short *)h->lpData;
    int left=0,right=0,wide=0,tail=0;
    for (unsigned i=0;i<960;i++) {
        left|=p[2*i]; right|=p[2*i+1];
        wide|=p[2*i]!=p[2*i+1];
        if (i>=720) tail|=p[2*i]|p[2*i+1];
    }
    if (left && right) device.ringing++;
    if (wide) device.stereo++;
    device.silent=left||right ? 0 : device.silent+1;
    device.faded=left && right && !tail;
    h->dwFlags|=WHDR_INQUEUE;
    ++device.writes;
    if (device.slots[device.writes%QUEUE]->dwFlags & WHDR_INQUEUE)
        CHECK(SetEvent(device.ready));
    return MMSYSERR_NOERROR;
}

static MMRESULT mock_reset(HWAVEOUT audio) {
    CHECK(audio==(HWAVEOUT)&device && device.prepared==QUEUE && !device.reset);
    device.reset=1;
    device.drained=1;
    for (unsigned i=0;i<QUEUE;i++) {
        if (device.slots[i]->dwFlags & WHDR_INQUEUE) device.drained=0;
        device.slots[i]->dwFlags=WHDR_PREPARED|WHDR_DONE;
    }
    return MMSYSERR_NOERROR;
}

static MMRESULT mock_unprepare(HWAVEOUT audio,WAVEHDR *h,UINT size) {
    CHECK(audio==(HWAVEOUT)&device && device.reset && size==sizeof(*h));
    CHECK(h==device.slots[device.unprepared++] && h->dwFlags==(WHDR_PREPARED|WHDR_DONE));
    h->dwFlags=0;
    return MMSYSERR_NOERROR;
}

static MMRESULT mock_close(HWAVEOUT audio) {
    CHECK(audio==(HWAVEOUT)&device && device.unprepared==QUEUE && device.reset);
    device.closes++;
    CHECK(SetEvent(device.closed));
    return MMSYSERR_NOERROR;
}

#define waveOutOpen mock_open
#define waveOutPrepareHeader mock_prepare
#define waveOutWrite mock_write
#define waveOutReset mock_reset
#define waveOutUnprepareHeader mock_unprepare
#define waveOutClose mock_close
#include "vibe.c"

/* The real worker now waits for WHDR_INQUEUE to clear on the oldest slot. */
static int retire(unsigned blocks,int signal) {
    /* Clear the head last to let the worker observe a single batch. */
    unsigned head=device.writes%QUEUE;
    CHECK(blocks>0 && blocks<=QUEUE);
    while (blocks) {
        WAVEHDR *h=device.slots[(head+--blocks)%QUEUE];
        CHECK(h->dwFlags & WHDR_INQUEUE);
        InterlockedAnd((volatile LONG *)&h->dwFlags,~(LONG)WHDR_INQUEUE);
    }
    if (signal) CHECK(SetEvent(device.wake));
    HANDLE events[]={device.ready,device.closed};
    DWORD rc=WaitForMultipleObjects(2,events,FALSE,2000);
    CHECK(rc==WAIT_OBJECT_0 || rc==WAIT_OBJECT_0+1);
    return rc==WAIT_OBJECT_0;
}
static int next(void) { return retire(1,1); }

static void start(Voice *v,int style) {
    CHECK(zv_set(v,style,75,1,60)==0);
    CHECK(WaitForSingleObject(device.ready,2000)==WAIT_OBJECT_0);
    CHECK(device.writes==QUEUE);
    /* All five blocks were rendered, but the device has played none yet. */
    CHECK(zv_levels(v)==0);
    unsigned heard=0;
    for (unsigned i=0;i<24;i++) {
        CHECK(next());
        heard|=zv_levels(v);
    }
    CHECK(heard!=0);
    CHECK(device.ringing>=20 && device.stereo);
}

static void tail(unsigned blocks,unsigned quiet) {
    unsigned n=device.writes;
    unsigned heard=device.ringing;
    for (unsigned i=0;i<blocks;i++) CHECK(next());
    CHECK(!next());
    CHECK(device.writes==n+blocks && device.closes==device.opens);
    CHECK(device.ringing>heard && device.silent>=quiet);
}

static void test_meter(void) {
    Meter meter={0};
    short pcm[FRAMES*2]={0};
    CHECK(spectrum(&meter,pcm,FRAMES)==0 && zv_levels(NULL)==0);
    /* Opposite polarities must not cancel. */
    for (unsigned i=0;i<FRAMES;i++) {
        pcm[2*i]=(short)(600.f*sinf(6.2831853f*50.f*i/RATE));
        pcm[2*i+1]=(short)-pcm[2*i];
    }
    unsigned low=(unsigned)spectrum(&meter,pcm,FRAMES);
    memset(&meter,0,sizeof(meter));
    for (unsigned i=0;i<FRAMES;i++) {
        pcm[2*i]=(short)(600.f*sinf(6.2831853f*10000.f*i/RATE));
        pcm[2*i+1]=(short)-pcm[2*i];
    }
    unsigned high=(unsigned)spectrum(&meter,pcm,FRAMES);
    CHECK((low&15)>8 && (low>>28)<=2);
    CHECK((high>>28)>8 && (high&15)<=2);
}

int main(void) {
    test_meter();
    _Static_assert(QUEUE==BUFFERS,"mock and player must use the same queue depth");
    device.ready=CreateEventW(NULL,FALSE,FALSE,NULL);
    device.closed=CreateEventW(NULL,FALSE,FALSE,NULL);
    CHECK(device.ready && device.closed && zv_device_query()==0);
    Voice *v=zv_open(0,41);
    CHECK(v && !device.opens && zv_underruns(v)==0 && zv_underruns(NULL)==0);
    start(v,0);
    CHECK(retire(1,0)); /* A lost wake is recovered before a full drain. */
    CHECK(retire(QUEUE-1,1));
    CHECK(zv_underruns(v)==0);
    CHECK(retire(QUEUE,1));
    CHECK(zv_underruns(v)==1);
    CHECK(next() && zv_underruns(v)==1);
    CHECK(retire(QUEUE,1));
    CHECK(zv_underruns(v)==2);
    CHECK(zv_set(v,0,0,0,60)==0);
    tail(25,5);
    CHECK(!zv_levels(v));
    start(v,1);
    CHECK(zv_set(v,1,0,4,60)==0);
    tail(250,80);
    start(v,0);
    InterlockedExchange(&v->heartbeat,(LONG)(GetTickCount()-16000u));
    tail(25,5);
    start(v,1);
    CHECK(zv_underruns(v)==2);
    unsigned written=device.writes;
    zv_close(v); /* While all buffers are pending. */
    CHECK(next() && device.faded && device.writes==written+1);
    CHECK(!retire(QUEUE,1) && device.drained);
    CHECK(WaitForSingleObject(device.thread,2000)==WAIT_OBJECT_0);
    CHECK(device.opens==4 && device.closes==4);
    CloseHandle(device.thread);
    device.thread=NULL;
    CHECK(WaitForSingleObject(device.closed,0)==WAIT_TIMEOUT);
    v=zv_open(0,41);
    CHECK(v);
    start(v,0);
    zv_close(v); /* A driver that never releases a slot cannot hang close. */
    CHECK(WaitForSingleObject(device.thread,2000)==WAIT_OBJECT_0);
    CHECK(device.opens==5 && device.closes==5 && !device.drained);
    CloseHandle(device.thread);
    device.thread=NULL;
    CHECK(WaitForSingleObject(device.closed,0)==WAIT_OBJECT_0);
    /* The live engine behind the same worker: change of style, rest, coda. */
    v=zv_open(0,41);
    CHECK(v);
    zv_scene(v,3,0,0);
    start(v,2);
    CHECK(((zv_now(v)>>5)&255)>60);
    CHECK(zv_set(v,10,75,1,60)==0);
    for (unsigned i=0;i<100;i++) CHECK(next());
    CHECK((zv_now(v)&31)==8 && device.silent==0);
    CHECK(zv_set(v,10,0,4,60)==0);
    tail(250,1);
    start(v,17);
    CHECK(zv_set(v,17,0,0,60)==0);
    tail(25,1);
    zv_close(v);
    CHECK(WaitForSingleObject(device.thread,2000)==WAIT_OBJECT_0);
    CloseHandle(device.thread);
    CloseHandle(device.ready);
    CloseHandle(device.closed);
    puts("PASS: silent worker, lost event, queue drains, idle fade, coda, stale heartbeat, restart, smooth and stalled close, live styles");
    return 0;
}
