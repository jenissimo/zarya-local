/* Offline bench of the composer. It never opens a sound device.
   lab check [STYLE]                 invariants of every style, or of one
   lab render OUT.wav STYLE [SECONDS|story] [SEED] [SCENE] [ACTIVITY] [LAYERS]
   lab notes  STYLE SECONDS SEED     every note as text, for the harmony test */
#include <stdio.h>
#include <stdlib.h>
static FILE *notes_log;
static void log_note(int style,int row,int id,float note,float level,unsigned scale,unsigned chord);
#define RADIO_NOTE(e,id,note,level) log_note((e)->style,(e)->row,id,note,level,(e)->tall ? scale_mask(e,0) : 0xfffu,(e)->tall ? chord_mask(e) : 0xfffu)
#define RADIO_LAYERS(e) if (forced) (e)->layers&=forced
static int forced;
#include "engine.c"
static void log_note(int style,int row,int id,float note,float level,unsigned scale,unsigned chord) {
    if (id==COWBELL) note-=3.4f;
    if (notes_log) fprintf(notes_log,"%d %d %d %.2f %.4f %u %u\n",style,row,id,note,level,scale,chord);
}
#define WIN32_LEAN_AND_MEAN
#define NOGDI
#include <windows.h>

#define CHECK(x) do { if (!(x)) { fprintf(stderr,"failed at %d: %s (style %d)\n",__LINE__,#x,style); exit(1); } } while (0)
typedef struct { float from; int scene,activity,phase; } Moment;
/* One plausible turn of an agent: it reads, thinks, calls tools, writes code,
   makes a mistake, asks, answers and finishes. */
static const Moment story[]={
    {0,READ,0,WORK},{5,THINK,55,WORK},{17,TOOL,0,WORK},{25,THINK,80,WORK},{29,CODE,95,WORK},
    {49,TOOL,0,WRITE},{50.6f,TOOL,0,WORK},{55,TOOL,0,ERROR_PHASE},{56.6f,THINK,60,WORK},{64,CODE,70,WORK},
    {76,HOLD,0,WORK},{83,ANSWER,85,WORK},{95,ANSWER,30,DONE},{1e9f,0,0,0}
};

static void header(FILE *f,unsigned frames) {
    unsigned char h[44]="RIFF....WAVEfmt ";
    unsigned v[7]={16,2u<<16|1,RATE,RATE*4,16u<<16|4,0,frames*4},size=36+frames*4;
    memcpy(h+4,&size,4);
    memcpy(h+16,v,20);
    memcpy(h+36,"data",4); memcpy(h+40,&v[6],4);
    fwrite(h,1,44,f);
}
static float *render(int style,float seconds,unsigned seed,int scene,int activity,unsigned step,unsigned *frames) {
    Engine *e=calloc(1,engine_size());
    int told=seconds<=0.f,k=0;
    unsigned n=(unsigned)((told ? 99.f : seconds)*RATE),i;
    float *out=malloc((size_t)n*2*sizeof(float));
    engine_init(e,seed);
    if (!told) engine_set(e,style,activity,WORK,scene,0,0);
    for (i=0;i<n;) {
        unsigned m=n-i<step ? n-i : step;
        if (told) {
            while ((float)i/RATE>=story[k+1].from) k++;
            engine_set(e,style,story[k].activity,story[k].phase,story[k].scene,0,0);
        }
        engine_render(e,out+2*i,m);
        i+=m;
    }
    free(e);
    *frames=n;
    return out;
}
static double now(void) {
    LARGE_INTEGER a,b;
    QueryPerformanceCounter(&a); QueryPerformanceFrequency(&b);
    return (double)a.QuadPart/(double)b.QuadPart;
}

static void advance(Engine *e,int style,int rows) {
    int target=e->row+rows;
    float out[2*Q];
    while (e->row<target) {
        engine_render(e,out,Q);
        CHECK(e->playing && !e->ending && !e->fade);
    }
    CHECK(e->row==target);
}

/* A short shell command should open up the music within the same bar.
   A hold may last indefinitely. Neither one should restart the piece. */
static void phases(int style) {
    Engine *e=calloc(1,engine_size());
    int step;
    engine_init(e,41);
    engine_set(e,style,30,WORK,THINK,0,0);
    advance(e,style,3);
    step=e->step;
    engine_set(e,style,95,WORK,CODE,0,0);
    advance(e,style,2);
    CHECK(e->scene==CODE && (e->layers&LK));
    engine_set(e,style,0,WORK,TOOL,0,0);
    advance(e,style,1);
    CHECK(e->scene==TOOL && e->layers==LC);
    advance(e,style,7);
    CHECK(e->layers==LC);
    engine_set(e,style,20,ERROR_PHASE,THINK,0,0);
    advance(e,style,2);
    CHECK(e->scene==THINK && e->glitch>0);
    engine_set(e,style,55,PASS_PHASE,ANSWER,0,0);
    advance(e,style,1);
    CHECK(!e->glitch && !e->accent);
    engine_set(e,style,65,PASS_PHASE,ANSWER,0,0);
    CHECK(!e->accent);
    advance(e,style,2);
    engine_set(e,style,0,WORK,HOLD,0,0);
    advance(e,style,1);
    CHECK(e->scene==HOLD && e->layers==LC);
    advance(e,style,21);
    CHECK(e->scene==HOLD && e->energy<.05f && e->lp_goal<1500.f);
    engine_set(e,style,90,WORK,CODE,0,0);
    advance(e,style,2);
    CHECK(e->scene==CODE && e->step==step && e->row==42);
    free(e);
}

static void check(int only) {
    int style,scene;
    unsigned n,m,i;
    printf("state %.2f MB\n",(double)engine_size()/1048576);
    for (style=only<0 ? 0 : only;style<(only<0 ? STYLES : only+1);style++) {
        phases(style);
        double t=now(),worst=0;
        float *a=render(style,0,7,0,0,960,&n),*b,peak=0.f,wide=0.f;
        t=now()-t;
        for (i=0;i<2*n;i++) { CHECK(a[i]==a[i]); peak=fmaxf(peak,fabsf(a[i])); }
        for (i=0;i<n;i++) wide=fmaxf(wide,fabsf(a[2*i]-a[2*i+1]));
        CHECK(peak>.2f && peak<.86f && wide>.02f);
        /* The end of the turn is followed by true silence. */
        for (i=(unsigned)(98.6f*RATE)*2;i<2*n;i++) CHECK(a[i]==0.f);
        /* Rendering cannot depend on the device, the seed must matter. */
        b=render(style,20,7,CODE,80,960,&m); free(a);
        a=render(style,20,7,CODE,80,7163,&m);
        CHECK(!memcmp(a,b,(size_t)m*8)); free(b);
        b=render(style,20,8,CODE,80,960,&m);
        CHECK(memcmp(a,b,(size_t)m*8)); free(a); free(b);
        for (scene=0;scene<SCENES;scene++) {
            /* Two minutes of coding and ten seconds of anything else. */
            Engine *e=calloc(1,engine_size());
            float out[1920];
            int q,sound=0;
            engine_init(e,(unsigned)(style*7+scene+1));
            for (q=0;q<(scene==CODE ? 6000 : 500);q++) {
                double s=now();
                engine_set(e,style,q/200%2 ? 100 : 0,WORK,scene,q/2500,0);
                engine_render(e,out,960);
                s=now()-s; if (s>worst) worst=s;
                for (i=0;i<1920;i++) { CHECK(out[i]==out[i] && fabsf(out[i])<.99f); if (out[i]!=0.f) sound=1; }
                CHECK(e->used<=NOTES && e->struck<=HITS && e->tall>=3-(loops[e->loop[e->which]].c[0].q>QUALITIES));
            }
            CHECK(sound);
            engine_set(e,style,0,REST,0,0,0);
            for (q=0;q<20;q++) engine_render(e,out,960);
            for (i=0;i<1920;i++) CHECK(out[i]==0.f);
            free(e);
        }
        printf("%-10s peak %.2f  %5.2f%% of a core, worst 20 ms block %.2f ms\n",styles[style].name,peak,100*t/99,worst*1000);
    }
    if (only<=0) {
        /* Endless mixtape with impatient switching. */
        Engine *e=calloc(1,engine_size());
        float out[2*777];
        unsigned seen=0;
        style=-1;
        engine_init(e,3);
        for (i=0;i<12000;i++) {
            engine_set(e,0,(int)(i*7%101),i%2000>1800 ? DONE : 1+(int)(i/90%3),(int)(i/60%SCENES),(int)(i/110),1);
            engine_render(e,out,777);
            for (m=0;m<2*777;m++) CHECK(out[m]==out[m] && fabsf(out[m])<.99f);
            seen|=1u<<(engine_now(e)&31);
        }
        CHECK(seen==0xffffu);
        free(e);
    }
    puts("PASS: silence, block size, seeds, scenes, phase timing, voices, mixtape");
}

int main(int argc,char **argv) {
    int style=argc>3 ? atoi(argv[3]) : 0;
    if (argc>1 && !strcmp(argv[1],"check")) { check(argc>2 ? atoi(argv[2]) : -1); return 0; }
    if (argc>3 && !strcmp(argv[1],"render")) {
        unsigned n,i;
        float seconds=argc>4 && strcmp(argv[4],"story") ? (float)atof(argv[4]) : 0.f;
        FILE *f;
        float *x;
        if (argc>8) forced=atoi(argv[8]);
        x=render(style,seconds,argc>5 ? (unsigned)atoi(argv[5]) : 41u,argc>6 ? atoi(argv[6]) : CODE,argc>7 ? atoi(argv[7]) : 85,960,&n);
        if (fopen_s(&f,argv[2],"wb")) return 1;
        header(f,n);
        for (i=0;i<2*n;i++) { short s=(short)lrintf(x[i]*32767.f); fwrite(&s,2,1,f); }
        fclose(f); free(x);
        return 0;
    }
    if (argc>4 && !strcmp(argv[1],"notes")) {
        unsigned n;
        notes_log=stdout;
        free(render(atoi(argv[2]),(float)atof(argv[3]),(unsigned)atoi(argv[4]),argc>5 ? atoi(argv[5]) : CODE,90,960,&n));
        return 0;
    }
    fprintf(stderr,"lab check | render OUT.wav STYLE [SECONDS|story] [SEED] [SCENE] [ACTIVITY] [LAYERS] | notes STYLE SECONDS SEED [SCENE]\n");
    return 2;
}
