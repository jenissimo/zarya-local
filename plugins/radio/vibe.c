/* Windows host for the opt-in Zarya extension. Only the audio worker touches
   the sequencers or WinMM. Atomic words coalesce transient UI updates.
   Styles 0 and 1 are the Classic score, the others belong to the live engine.
   No threads call Lua. Offline instances render synchronously without WinMM. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <mmsystem.h>
#include <avrt.h>
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <wchar.h>
#include "engine.h"
#include "score.h"

#define API __declspec(dllexport)
enum { RATE=48000, FRAMES=960, BUFFERS=5, BLOCK_MS=1000*FRAMES/RATE };
enum { CLASSIC=2, MIXED=240 };
/* Eight octave bands of the rendered stereo PCM, four bits each. The UI
   reads one atomic word. It never touches the ring buffers or clocks audio. */
typedef struct { float first[2][7],second[2][7]; } Meter;
static LONG spectrum(Meter *m,const short *pcm,unsigned frames) {
    /* Two-pole low-pass differences, crossovers 85 Hz through 5.44 kHz. */
    static const float alpha[]={.011065f,.022008f,.043529f,.085165f,.163073f,.299563f,.509388f};
    float power[8]={0};
    if (!frames) return 0;
    for (unsigned n=0;n<frames;n++) for (unsigned ch=0;ch<2;ch++) {
        float sample=pcm[2*n+ch],previous=0;
        for (unsigned i=0;i<7;i++) {
            float a=m->first[ch][i],b=m->second[ch][i];
            a+=(sample-a)*alpha[i];
            b+=(a-b)*alpha[i];
            m->first[ch][i]=a;
            m->second[ch][i]=b;
            float band=b-previous;
            power[i]+=band*band;
            previous=b;
        }
        power[7]+=(sample-previous)*(sample-previous);
    }
    unsigned word=0;
    for (unsigned i=0;i<8;i++) {
        float mean=power[i]/(2.f*frames);
        /* Log scale with a gentle high-frequency lift. Ignore dither. */
        int height=mean>16.f ? (int)(log2f(mean)-5.f+.4f*i) : 0;
        if (height>0) word|=(unsigned)(height>15 ? 15 : height)<<(4*i);
    }
    return (LONG)word;
}
typedef struct {
    void *score,*engine;
    const void *bank;
    HMODULE pin;
    HANDLE quit, wake, start;
    volatile LONG params, scene, now, error, heartbeat, underruns;
    volatile LONG levels;
    Meter meter;
    LONG previous, seen;
    float gain;
    unsigned noise;
    float mixed[MIXED*2];
    int offline;
    short pcm[BUFFERS][FRAMES*2];
    WAVEHDR headers[BUFFERS];
} Voice;

static int cap(int n,int hi) { return n<0 ? 0 : n>hi ? hi : n; }
static LONG current(Voice *v) { return InterlockedCompareExchange(&v->params,0,0); }
static int phase(LONG value) { return (value>>8)&7; }
/* Fade if the host stops emitting UI events, e.g. on extension removal. */
static LONG live_word(Voice *v) {
    LONG word=current(v);
    DWORD then=(DWORD)InterlockedCompareExchange(&v->heartbeat,0,0);
    if (GetTickCount()-then>15000) word&=~(7<<8);
    return word;
}
static void render(Voice *v,short *out,unsigned frames,LONG value) {
    const float goal=(float)((value>>12)&127)/100.0f;
    const LONG scene=InterlockedCompareExchange(&v->scene,0,0);
    if (value!=v->previous || scene!=v->seen) {
        const int style=(value>>19)&31,activity=(value>>1)&127,step=phase(value);
        /* The player that is not selected fades out, so styles overlap. */
        if (v->score && value!=v->previous) score_set(v->score,style,activity,style<CLASSIC ? step : 0);
        engine_set(v->engine,style<CLASSIC ? 0 : style-CLASSIC,activity,style<CLASSIC ? 0 : step,
                   scene&7,(scene>>4)&255,(scene>>3)&1);
        v->previous=value;
        v->seen=scene;
    }
    if (v->score) score_render(v->score,out,frames);
    else memset(out,0,2*frames*sizeof(*out));
    while (frames) {
        const unsigned n=frames<MIXED ? frames : MIXED;
        const int live=engine_playing(v->engine);
        if (live) {
            engine_render(v->engine,v->mixed,n);
            InterlockedExchange(&v->now,(LONG)engine_now(v->engine));
        }
        for (unsigned i=0;i<2*n;i+=2) {
            v->gain+=(goal-v->gain)*.003f;
            if (!live) {
                out[i]=(short)(out[i]*v->gain);
                out[i+1]=(short)(out[i+1]*v->gain);
            } else for (unsigned c=i;c<i+2;c++) {
                /* Quiet playback keeps its reverb tails: triangular dither. */
                float x=(out[c]+v->mixed[c]*32767.f)*v->gain;
                v->noise=v->noise*1664525u+1013904223u;
                x+=(float)((int)(v->noise>>16&255)-(int)(v->noise>>24))*(1.f/256.f);
                x=x>32767.f ? 32767.f : x<-32767.f ? -32767.f : x;
                out[c]=(short)(x<0.f ? x-.5f : x+.5f);
            }
        }
        out+=2*n;
        frames-=n;
    }
}
static WAVEFORMATEX format(void) {
    WAVEFORMATEX f={WAVE_FORMAT_PCM,2,RATE,RATE*4,4,16,0};
    return f;
}
API unsigned zv_device_query(void) {
    WAVEFORMATEX f=format();
    return waveOutOpen(NULL,WAVE_MAPPER,&f,0,0,WAVE_FORMAT_QUERY);
}
static void release(Voice *v) {
    if (v->bank) UnmapViewOfFile(v->bank);
    if (v->wake) CloseHandle(v->wake);
    if (v->start) CloseHandle(v->start);
    if (v->quit) CloseHandle(v->quit);
    free(v->score);
    free(v->engine);
    free(v);
}
/* Leave queued samples alone. Append a 15 ms fade to the actual end of
   the queue, then let the driver finish that block. A disconnected device
   must not keep the DLL pinned indefinitely. Only the worker waits here. */
static int returned(Voice *v,WAVEHDR *h,DWORD since) {
    while (h->dwFlags & WHDR_INQUEUE) {
        if (GetTickCount()-since>=300 ||
            WaitForSingleObject(v->wake,BLOCK_MS)==WAIT_FAILED) return 0;
    }
    return 1;
}
static void fade_out(Voice *v,HWAVEOUT audio,WAVEHDR *h,WAVEHDR *last) {
    DWORD since=GetTickCount();
    if (!last || !returned(v,h,since) || !(last->dwFlags & WHDR_INQUEUE)) return;
    short *pcm=(short *)h->lpData;
    enum { FADE=RATE*15/1000 };
    render(v,pcm,FRAMES,v->previous);
    for (unsigned i=0;i<FADE;i++) {
        float level=(float)(FADE-1-i)/(FADE-1);
        pcm[2*i]=(short)(pcm[2*i]*level);
        pcm[2*i+1]=(short)(pcm[2*i+1]*level);
    }
    memset(pcm+2*FADE,0,2*(FRAMES-FADE)*sizeof(*pcm));
    if (waveOutWrite(audio,h,sizeof(*h))==MMSYSERR_NOERROR)
        returned(v,h,since);
}
static MMRESULT play(Voice *v) {
    HWAVEOUT audio=NULL;
    WAVEFORMATEX f=format();
    HANDLE events[]={v->quit,v->wake};
    MMRESULT rc=waveOutOpen(&audio,WAVE_MAPPER,&f,(DWORD_PTR)v->wake,0,CALLBACK_EVENT);
    if (rc) return rc;
    unsigned prepared=0, next=0, tail=0;
    WAVEHDR *last=NULL;
    DWORD submitted=0;
    int prev_phase=-1;
    LONG pending[BUFFERS]={0};
    memset(&v->meter,0,sizeof(v->meter));
    for (;prepared<BUFFERS;prepared++) {
        WAVEHDR *h=v->headers+prepared;
        memset(h,0,sizeof(*h));
        h->lpData=(LPSTR)v->pcm[prepared];
        h->dwBufferLength=sizeof(v->pcm[prepared]);
        rc=waveOutPrepareHeader(audio,h,sizeof(*h));
        if (rc) goto done;
    }
    for (;;) {
        WAVEHDR *h=v->headers+next;
        if (WaitForSingleObject(v->quit,0)==WAIT_OBJECT_0) {
            fade_out(v,audio,h,last);
            break;
        }
        if (h->dwFlags & WHDR_INQUEUE) {
            /* Completion events can coalesce. Poll at most a block later,
               and bound a stall even if the driver sends spurious wakes. */
            if (GetTickCount()-submitted>=1000 ||
                WaitForMultipleObjects(2,events,FALSE,BLOCK_MS)==WAIT_FAILED) {
                rc=MMSYSERR_ERROR;
                break;
            }
            continue;
        }
        /* Publish on completion, not when rendering up to 100 ms ahead. */
        InterlockedExchange(&v->levels,pending[next]);
        LONG word=live_word(v);
        int p=phase(word);
        if (prev_phase!=p) {prev_phase=p; tail=0;}
        if (p==4 || p==0) {
            if (tail>=(p==4?RATE*5u:RATE/2u)) break;
            tail+=FRAMES;
        }
        render(v,v->pcm[next],FRAMES,word);
        pending[next]=spectrum(&v->meter,v->pcm[next],FRAMES);
        /* FIFO: if even the newest submitted block has returned, no
           queued audio remains. One observation per drain, not per slot. */
        if (last && !(last->dwFlags & WHDR_INQUEUE)) InterlockedIncrement(&v->underruns);
        rc=waveOutWrite(audio,h,sizeof(*h));
        if (rc) break;
        last=h;
        submitted=GetTickCount();
        next=(next+1)%BUFFERS;
    }
done:
    InterlockedExchange(&v->levels,0);
    waveOutReset(audio);
    for (unsigned i=0;i<prepared;i++)
        waveOutUnprepareHeader(audio,v->headers+i,sizeof(WAVEHDR));
    waveOutClose(audio);
    return rc;
}
static DWORD WINAPI worker(void *p) {
    Voice *v=(Voice *)p;
    HANDLE events[]={v->quit,v->start};
    while (WaitForMultipleObjects(2,events,FALSE,INFINITE)==WAIT_OBJECT_0+1) {
        int before=phase(live_word(v));
        if (!before || before==4) continue;
        DWORD task=0;
        HANDLE scheduling=AvSetMmThreadCharacteristicsW(L"Audio",&task);
        MMRESULT result=play(v);
        if (scheduling) AvRevertMmThreadCharacteristics(scheduling);
        InterlockedExchange(&v->error,(LONG)result);
    }
    HMODULE pin=v->pin;
    release(v);
    if (pin) FreeLibraryAndExitThread(pin,0);
    return 0;
}
static int load_bank(Voice *v,unsigned seed) {
    wchar_t path[32768];
    DWORD n=GetModuleFileNameW(v->pin,path,32768);
    if (!n || n>=32768) return 0;
    wchar_t *name=wcsrchr(path,L'\\');
    if (!name || name-path>32754) return 0;
    wcscpy_s(name+1,32768-(size_t)(name+1-path),L"bank.bin");
    HANDLE fd=CreateFileW(path,GENERIC_READ,FILE_SHARE_READ,NULL,OPEN_EXISTING,FILE_FLAG_OPEN_REPARSE_POINT,NULL);
    if (fd==INVALID_HANDLE_VALUE) return 0;
    BY_HANDLE_FILE_INFORMATION info;
    if (GetFileType(fd)!=FILE_TYPE_DISK || !GetFileInformationByHandle(fd,&info) ||
        (info.dwFileAttributes&(FILE_ATTRIBUTE_DIRECTORY|FILE_ATTRIBUTE_REPARSE_POINT)) ||
        info.nNumberOfLinks!=1) {
        CloseHandle(fd);
        return 0;
    }
    LARGE_INTEGER size;
    HANDLE map=NULL;
    if (GetFileSizeEx(fd,&size) && size.QuadPart>0 && size.QuadPart<=64*1024*1024)
        map=CreateFileMappingW(fd,NULL,PAGE_READONLY,0,0,NULL);
    CloseHandle(fd);
    if (!map) return 0;
    v->bank=MapViewOfFile(map,FILE_MAP_READ,0,0,0);
    CloseHandle(map);
    return v->bank && score_init(v->score,v->bank,(size_t)size.QuadPart,seed);
}
API int zv_classic(Voice *v) { return v && v->score; }
API unsigned zv_abi(void) { return 2; }
API unsigned zv_styles(void) { return CLASSIC+ENGINE_STYLES; }
/* What the live engine plays, see engine_now. */
API unsigned zv_now(Voice *v) { return v ? (unsigned)InterlockedCompareExchange(&v->now,0,0) : 0; }
API unsigned zv_levels(Voice *v) { return v ? (unsigned)InterlockedCompareExchange(&v->levels,0,0) : 0; }
API unsigned zv_underruns(Voice *v) {
    return v ? (unsigned)InterlockedCompareExchange(&v->underruns,0,0) : 0;
}
API Voice *zv_open(int offline,unsigned seed) {
#ifdef ZARYA_LINKED_RADIO
    /* Keep silent diagnostics off WinMM even if a caller missed the flag. */
    wchar_t flag[2];
    if (GetEnvironmentVariableW(L"ZARYA_VIBE_OFFLINE",flag,2)==1 && flag[0]==L'1') offline=1;
#endif
    Voice *v=calloc(1,sizeof(*v));
    if (!v) return NULL;
    v->offline=offline;
    v->previous=v->seen=-1;
    /* Only the separate DLL needs a loader reference while the worker runs. */
#ifndef ZARYA_LINKED_RADIO
    if (!GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS,(LPCWSTR)&zv_open,&v->pin)) goto fail;
#endif
    v->score=calloc(1,score_size());
    v->engine=calloc(1,engine_size());
    if (!v->engine) goto fail;
    if (!v->score || !load_bank(v,seed)) {
#ifdef ZARYA_LINKED_RADIO
        /* All procedural styles work without the optional Classic bank. */
        free(v->score);
        v->score=NULL;
#else
        goto fail;
#endif
    }
    engine_init(v->engine,seed);
    if (offline) return v;
    v->quit=CreateEventW(NULL,TRUE,FALSE,NULL);
    v->wake=CreateEventW(NULL,FALSE,FALSE,NULL);
    v->start=CreateEventW(NULL,FALSE,FALSE,NULL);
    if (!v->quit || !v->wake || !v->start) goto fail;
    HANDLE thread=CreateThread(NULL,0,worker,v,0,NULL);
    if (!thread) goto fail;
    CloseHandle(thread);
    return v;
fail:
    if (v->pin) FreeLibrary(v->pin);
    release(v);
    return NULL;
}
/* Caller owns the handle. No further access once zv_close returns. */
API unsigned zv_max_phase(void) { return 5; }
API int zv_set(Voice *v,int style,int activity,int step,int volume) {
    if (!v) return -1;
    if (step==5 && style<CLASSIC) step=2;
    LONG word=(cap(style,CLASSIC+ENGINE_STYLES-1)<<19)|(cap(activity,100)<<1)|(cap(step,5)<<8)|(cap(volume,100)<<12);
    DWORD now=GetTickCount();
    DWORD last=(DWORD)InterlockedExchange(&v->heartbeat,(LONG)now);
    LONG old=InterlockedExchange(&v->params,word);
    if (!v->offline && (phase(old)!=phase(word) || now-last>15000)) SetEvent(v->start);
    return (int)InterlockedCompareExchange(&v->error,0,0);
}
/* scene: what the agent does, see engine.h. Another track number asks for the
   next piece. A mixtape changes the style with every new piece. */
API void zv_scene(Voice *v,int scene,int track,int mixtape) {
    if (v) InterlockedExchange(&v->scene,cap(scene,7)|((mixtape!=0)<<3)|((track&255)<<4));
}
API int zv_pull(Voice *v,short *out,unsigned frames) {
    if (!v || !v->offline || !out || frames>RATE*10) return 0;
    render(v,out,frames,current(v));
    InterlockedExchange(&v->levels,spectrum(&v->meter,out,frames));
    return 1;
}
API void zv_close(Voice *v) {
    if (!v) return;
    if (v->offline) {
        if (v->pin) FreeLibrary(v->pin);
        release(v);
    } else SetEvent(v->quit);
}
