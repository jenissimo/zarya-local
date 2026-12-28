/* The live composer. It writes a new piece from a seed: key, tempo, harmony,
   two themes, one set of patterns and slightly retuned instruments. What the
   agent does decides the arrangement: a scene can change on every bar line. */
#include "engine.h"
#include "library.h"
#include <xmmintrin.h>

enum { REST, WORK, WRITE, ERROR_PHASE, DONE };
enum { READ, THINK, ANSWER, CODE, TOOL, HOLD, FOLD, SCENES };
enum { COMP, STAB, LINE, LOW, ROLES };

/* Hooks of the offline bench, see lab.c. */
#ifndef RADIO_NOTE
#define RADIO_NOTE(e,id,note,level) ((void)0)
#define RADIO_LAYERS(e) ((void)0)
#endif

/* Integrated loudness at full volume, and how far each scene stays below it. */
#define LOUDNESS -16.f
static const float quieter[SCENES]={2.5f,2.f,.5f,-.5f,.8f,5.f,3.f};
static const float bias[SCENES]={1,1,1,1.5f,.9f,1.3f,1.2f};

typedef struct { int n,alt,seq; unsigned char at[24],len[24]; signed char deg[24]; } Motif;
typedef struct { unsigned short a,b; } Slot;
typedef struct { float b0,b1,b2,a1,a2; } Biquad;

typedef struct {
    Patch sound[PATCHES];
    float trim[PATCHES],peak[DRUMS];
    Note notes[NOTES];
    Hit hits[HITS];
    int used,struck;
    Mix mix;
    Hall hall;
    Echo echo;
    Chorus chorus;
    Worn worn;
    Limiter limit;

    /* The request of the host. */
    int asked,phase,scene_in,track,mixtape;
    float activity;

    /* The piece. */
    uint32_t plan,dust;
    int style,playing,bpm,step,root,row,until,at,bars;
    int loop[2],which,key_minor;
    Slot line[9],role[ROLES];
    unsigned char voice[6];
    Motif motif[2];
    Chord chord,next;
    int changed,left;                 /* chord started now, steps it still has */
    int stack[5],tall;                /* the current voicing, low to high */
    int last,low,solo_note,solo_way,solo_from,solo_to;

    /* The arrangement. */
    float share[SCENES],energy,heat,tense,chance;
    int scene,scene_bar,script,layers,entered,fill,fill_from,build,pending,accent,glitch,skip;

    /* The master. */
    float duck,duck_now,lp,hp,lp_goal,hp_goal,level,fold;
    int pump,ending,fade,have;
    float zlp[2][2],zhp[2][2],zm[2][2],zlow[2][2],zhigh[2],env,comp,det,k1[2][2],k2[2][2],loud,ride;
    float ready[2*Q];
} Engine;

static unsigned chord_mask(const Engine *e);
static unsigned scale_mask(const Engine *e,int bare);

size_t engine_size(void) { return sizeof(Engine); }
int engine_playing(const void *state) {
    const Engine *e=(const Engine *)state;
    return e->playing || e->have;
}
unsigned engine_now(const void *state) {
    const Engine *e=(const Engine *)state;
    return (unsigned)e->style|(unsigned)e->bpm<<5|(unsigned)e->root<<13|(unsigned)e->key_minor<<17|
           (unsigned)e->scene<<18|(unsigned)(e->row/16&511)<<21;
}

/* ---- instruments -------------------------------------------------------- */

/* Measure a patch once per piece. Levels in the arrangement are then real
   loudness, whatever its oscillators, filter and saturation do. */
static void level_patch(Engine *e,int id) {
    Note v;
    Mix m;
    const Patch *p=e->sound+id;
    int i,q,blocks=p->a>.1f ? 1100 : 420;
    float sum=0.f,best=1e-9f,low1=0.f,low2=0.f;
    note_start(&v,p,p->ref,1.f,0.f,0,(int)(p->a>.1f ? RATE*.7f : RATE*.24f),977u);
    v.rate=p->wob>0.f ? 4.f : 0.f;
    for (q=1;q<=blocks;q++) {
        memset(&m,0,sizeof(m));
        if (!note_run(&v,&m,0.f)) q=blocks+1;
        for (i=0;i<Q;i++) {
            float l=p->low ? m.bl[i] : m.ml[i],r=p->low ? m.br[i] : m.mr[i];
            /* The ear discounts what is below 200 Hz in a chord or a lead. */
            if (!p->low) { low1+=(l-low1)*.026f; low2+=(r-low2)*.026f; l-=low1; r-=low2; }
            sum+=(l*l+r*r)*.5f;
        }
        if (q%120==0 || q>=blocks) { best=fmaxf(best,sum/(120*Q)); sum=0.f; }
    }
    e->trim[id]=fminf(1.f/sqrtf(best),40.f);
}
static void level_drum(Engine *e,int id) {
    Hit v;
    Mix m;
    int i,q;
    float peak=1e-4f;
    hit_start(&v,drums+id,1.f,0.f,0,1.f,1237u);
    if (v.attack>.1f) v.attack=.02f;
    for (q=0;q<300;q++) {
        int alive;
        memset(&m,0,sizeof(m));
        alive=hit_run(&v,&m);
        for (i=0;i<Q;i++) peak=fmaxf(peak,fmaxf(fabsf(m.dl[i]),fabsf(m.dr[i])));
        if (!alive) break;
    }
    e->peak[id]=1.f/peak;
}

static Note *sing(Engine *e,int id,float note,float level,float pan,int delay,float gate) {
    Note *v=e->notes;
    int i;
    if (id==NONE || level<=0.f) return NULL;
    RADIO_NOTE(e,id,note,level);
    if (e->trim[id]<=0.f) level_patch(e,id);
    if (e->used<NOTES) v=e->notes+e->used++;
    else {
        float quiet=1e9f;
        for (i=0;i<NOTES;i++) {
            const Note *n=e->notes+i;
            float loud=n->delay>0 ? 1e6f : n->env*n->level/fmaxf(e->trim[n->p-e->sound],.01f);
            if (loud<quiet) { quiet=loud; v=e->notes+i; }
        }
    }
    note_start(v,e->sound+id,note,level*e->trim[id],pan,delay,(int)gate,roll(&e->dust));
    return v;
}
static Hit *strike(Engine *e,int id,float level,float pan,int delay,float tune) {
    Hit *v=e->hits;
    int i;
    if (e->peak[id]<=0.f) level_drum(e,id);
    if (e->struck<HITS) v=e->hits+e->struck++;
    else for (i=1;i<HITS;i++) if (e->hits[i].age>v->age) v=e->hits+i;
    hit_start(v,drums+id,level*e->peak[id],pan,delay,tune,roll(&e->dust));
    return v;
}
/* Noise that grows until the given moment and stops there. */
static void rise(Engine *e,float level,int frames,float octaves) {
    Hit *v=strike(e,RISER,level,0.f,e->at,1.f);
    float seconds=(float)frames/RATE;
    v->attack=fmaxf(.05f,seconds);
    v->bend=octaves*.6931f/fmaxf(.05f,seconds);
    v->left=frames;
}
static void hush(Engine *e,float seconds) {
    int i;
    for (i=0;i<e->used;i++) note_release(e->notes+i,seconds);
}

/* ---- the piece ---------------------------------------------------------- */

static float dice(Engine *e) { return unit(&e->plan); }
static int draw(Engine *e,int n) { return n>0 ? (int)(dice(e)*(float)n)%n : 0; }
static int pick(Engine *e,Range r) {
    return r.first+(dice(e)<.35f ? draw(e,r.seeds) : draw(e,r.count));
}
/* The answer to a pattern is its nearest relative, so a bar of variation
   still sounds like the same player. */
static int relative(Engine *e,Range r,int a) {
    int i,k,best=1000,found=a;
    for (i=0;i<r.count;i++) {
        int n=r.first+(i+draw(e,3))%r.count,d=0;
        if (n==a) continue;
        for (k=0;k<16;k++) d+=cells[n][k]!=cells[a][k];
        if (d && d<best) { best=d; found=n; }
    }
    return found;
}
static Slot slot(Engine *e,Range r) {
    Slot s={0,0};
    if (r.count) {
        int a=pick(e,r);
        s.a=(unsigned short)a;
        s.b=(unsigned short)relative(e,r,a);
    }
    return s;
}

static void write_motif(Engine *e,Motif *m) {
    static const signed char walk[12]={-1,1,-1,1,1,-1,0,2,-2,1,3,-3};
    Range r=rhythm_lib[e->style];
    int bar,j,deg=draw(e,3)-1,step=0,n=0,cell=pick(e,r),i;
    for (bar=0;bar<2;bar++) {
        for (j=0;j<16 && n<24;j++) if (cells[cell][j]!='.' && cells[cell][j]!='-') {
            m->at[n]=(unsigned char)(bar*16+j);
            m->deg[n++]=(signed char)deg;
            /* A leap is answered by a step back, a high place pulls down. */
            if (step>1 || step<-1) step=step>0 ? -1 : 1;
            else step=walk[draw(e,12)];
            if (deg+step>4) step=-1-draw(e,2);
            if (deg+step<-4) step=1+draw(e,2);
            deg+=step;
        }
        if (dice(e)<.5f) cell=relative(e,r,cell);
    }
    m->n=n;
    for (i=0;i<n;i++) {
        int until=i+1<n ? m->at[i+1] : 32;
        m->len[i]=(unsigned char)(until-m->at[i]>8 ? 8 : until-m->at[i]);
    }
    m->alt=draw(e,2) ? 1+draw(e,2) : -1-draw(e,2);
    m->seq=draw(e,3) ? 1+draw(e,2) : -1;
}

static void compose(Engine *e) {
    static const unsigned char modulate[6]={5,7,2,10,3,9};
    const Style *s;
    const Parts *p;
    int i,major;
    if (e->mixtape && e->bars) e->style=(e->style+1+draw(e,STYLES-1))%STYLES;
    s=styles+e->style; p=parts+e->style;
    e->bpm=s->slow+(int)((float)(s->fast-s->slow)*clampf(dice(e)*.7f+.4f*e->heat,0.f,1.f)+.5f);
    e->step=RATE*15/e->bpm;
    e->root=e->bars ? (e->root+modulate[draw(e,6)])%12 : draw(e,12);
    major=scales[s->scale]>>4&1;
    e->key_minor=!major;
    e->loop[0]=pick(e,prog_lib[e->style]);
    e->loop[1]=dice(e)<.45f ? e->loop[0] : pick(e,prog_lib[e->style]);
    e->which=0;
    for (i=0;i<9;i++) e->line[i]=slot(e,line_lib[e->style][i]);
    e->role[COMP]=slot(e,comp_lib[e->style]);
    e->role[STAB]=slot(e,stab_lib[e->style]);
    e->role[LINE]=slot(e,arp_lib[e->style]);
    e->role[LOW]=slot(e,bass_lib[e->style]);
    e->voice[0]=p->pad.patch[draw(e,3)];
    e->voice[1]=p->comp.patch[draw(e,3)];
    e->voice[2]=p->stab.patch[draw(e,3)];
    e->voice[3]=p->arp.patch[draw(e,3)];
    e->voice[4]=p->bass.patch[draw(e,3)];
    e->voice[5]=p->lead.patch[draw(e,3)];
    write_motif(e,e->motif);
    write_motif(e,e->motif+1);
    /* No two pieces have quite the same instruments. */
    for (i=0;i<PATCHES;i++) {
        Patch *v=e->sound+i;
        *v=patches[i];
        v->cut*=exp2f(dice(e)*.6f-.3f);
        v->det*=v->osc==CHIP ? 1.f : .8f+.45f*dice(e);
        v->fd*=.8f+.45f*dice(e);
        v->index*=.85f+.3f*dice(e);
        if (v->osc==PULSE) v->pw=clampf(v->pw+dice(e)*.12f-.06f,.12f,.5f);
        e->trim[i]=0.f;
    }
    hall_set(&e->hall,s->hall,s->air);
    e->echo.goal=clampf(s->tap*(float)e->step,400.f,(float)TAPE-4000.f);
    if (e->echo.time<=0.f) e->echo.time=e->echo.goal;
    e->row=0; e->bars=1;
    e->tall=0; e->last=0; e->low=0;
    e->solo_note=0; e->fill=e->pending=-1; e->build=0; e->skip=0;
}

static void enter(Engine *e,int scene) {
    int from=e->scene;
    const Style *s=styles+e->style;
    Range r=scene_lib[s->form][scene];
    e->scene=scene;
    e->scene_bar=0;
    e->script=pick(e,r);
    e->entered=1;
    e->build=0;
    if (e->row && s->form!=DRIFT) {
        if (scene==CODE || from==TOOL) {
            strike(e,CRASH,scene==CODE ? .34f : .22f,.2f,e->at,1.f);
            if (scene==CODE && s->form==CLUB) strike(e,IMPACT,.42f,0.f,e->at,1.f);
        } else if (from==CODE) {
            Hit *v=strike(e,CRASH,.24f,-.2f,e->at,1.f);
            v->bend=-1.1f;
            v->echo=2.f;
        }
    }
}

void engine_init(void *state,unsigned seed) {
    Engine *e=(Engine *)state;
    memset(e,0,sizeof(*e));
    e->plan=(seed ? seed : 41u)*2654435761u|1u;
    e->dust=e->plan^0x5bd1e995u;
    e->worn.rng=0x1234567u;
    e->asked=-1;
    e->fill=e->pending=-1;
}

static void clear_effects(Engine *e) {
    memset(&e->mix,0,sizeof(e->mix));
    memset(&e->hall,0,sizeof(e->hall));
    memset(&e->echo,0,sizeof(e->echo));
    memset(&e->chorus,0,sizeof(e->chorus));
    memset(e->worn.l,0,sizeof(e->worn.l)); memset(e->worn.r,0,sizeof(e->worn.r));
    memset(e->worn.zl,0,sizeof(e->worn.zl)); memset(e->worn.zr,0,sizeof(e->worn.zr));
    memset(e->zlp,0,sizeof(e->zlp)); memset(e->zhp,0,sizeof(e->zhp)); memset(e->zm,0,sizeof(e->zm));
    memset(e->zlow,0,sizeof(e->zlow)); memset(e->zhigh,0,sizeof(e->zhigh));
    memset(e->k1,0,sizeof(e->k1)); memset(e->k2,0,sizeof(e->k2));
    limiter_init(&e->limit);
    e->used=e->struck=e->have=0;
    e->env=e->det=e->duck=e->duck_now=0.f;
    e->comp=1.f;
    e->loud=0.f;
}

void engine_set(void *state,int style,int activity,int phase,int scene,int track,int mixtape) {
    Engine *e=(Engine *)state;
    int previous=e->phase,start;
    if (style<0 || style>=STYLES) style=0;
    if (phase<REST || phase>DONE) phase=REST;
    if (scene<0 || scene>=SCENES) scene=ANSWER;
    e->activity=clampf((float)activity*.01f,0.f,1.f);
    e->mixtape=mixtape!=0;
    if (!phase) {
        if (previous && e->playing) e->fade=RATE/3;
        e->phase=REST;
        e->track=track;
        return;
    }
    if (phase==DONE && previous==DONE) return;
    e->scene_in=scene;
    start=previous==REST || previous==DONE || !e->playing;
    if (start || style!=e->asked) {
        if (style!=e->asked || !e->bars) { e->style=style; e->bars=0; }
        e->asked=style;
        if (!e->playing) {
            clear_effects(e);
            e->lp=600.f; e->hp=20.f; e->lp_goal=19000.f; e->hp_goal=20.f;
            e->energy=e->heat=e->activity;
            e->level=0.f;
        } else hush(e,.05f);
        e->fade=e->ending=0;
        e->pump=0;
        e->accent=0;
        e->glitch=0;
        compose(e);
        memset(e->share,0,sizeof(e->share));
        e->share[scene]=1.f;
        e->until=0;
        e->at=0;
        enter(e,scene);
        e->playing=1;
    } else if (track!=e->track) e->skip=1;
    e->track=track;
    if (phase!=previous && phase>=WRITE) e->accent=phase;
    e->phase=phase;
}

/* ---- harmony ------------------------------------------------------------ */

static int wrap(int n) { return ((n%12)+12)%12; }
static int has(unsigned mask,int n) { return (int)(mask>>wrap(n)&1u); }
static unsigned chord_mask(const Engine *e) {
    unsigned m=0;
    int k;
    for (k=0;k<5 && tones[e->chord.q][k]>=0;k++) m|=1u<<wrap(e->root+e->chord.root+tones[e->chord.q][k]);
    return m;
}
/* The scale of the moment: a borrowed chord tone replaces its neighbours. */
static unsigned scale_mask(const Engine *e,int bare) {
    const Style *s=styles+e->style;
    unsigned set=(bare && s->penta ? pentatonic : scales)[s->scale],chord=chord_mask(e),m=0;
    int n;
    for (n=0;n<12;n++) if (set>>n&1) m|=1u<<wrap(n+e->root);
    for (n=0;n<12;n++) if ((chord>>n&1) && !(m>>n&1)) {
        m|=1u<<n;
        if (!has(chord,n+1)) m&=~(1u<<wrap(n+1));
        if (!has(chord,n-1)) m&=~(1u<<wrap(n-1));
    }
    return m;
}
static int nearest(unsigned mask,int n) {
    int d;
    for (d=0;d<7;d++) {
        if (has(mask,n-d)) return n-d;
        if (has(mask,n+d)) return n+d;
    }
    return n;
}
static int climb(unsigned mask,int n,int steps) {
    int guard=0,way=steps<0 ? -1 : 1;
    while (steps && guard++<60) { n+=way; if (has(mask,n)) steps-=way; }
    return n;
}

/* Close position with the least total movement from the previous chord. */
static void voice_chord(Engine *e) {
    int pc[5],n=0,k,i,start,best[5]={0},count,turn;
    float least=1e9f;
    const signed char *t=tones[e->chord.q];
    for (k=0;k<5 && t[k]>=0;k++) n++;
    /* In five-note chords the bass already has the root. */
    count=n>4 ? 4 : n;
    for (k=0;k<count;k++) pc[k]=wrap(e->root+e->chord.root+t[n>4 ? k+1 : k]);
    for (turn=0;turn<count;turn++) for (start=50;start<64;start++) {
        int note[5],at=start;
        float cost=0.f,mean=0.f;
        if (wrap(start)!=pc[turn]) continue;
        note[0]=start;
        for (i=1;i<count;i++) {
            int want=pc[(turn+i)%count];
            do at++; while (wrap(at)!=want);
            note[i]=at;
        }
        for (i=0;i<count;i++) mean+=(float)note[i]/(float)count;
        cost=fabsf(mean-61.f)*(e->tall ? .45f : 1.f);
        if (note[count-1]-note[0]>17) cost+=6.f;
        if (note[1]-note[0]<3 && note[0]<56) cost+=3.f;
        for (i=0;i<e->tall;i++) {
            int near=99;
            for (k=0;k<count;k++) { int d=note[k]-e->stack[i]; if (d<0) d=-d; if (d<near) near=d; }
            cost+=(float)near;
        }
        if (cost<least) { least=cost; for (i=0;i<count;i++) best[i]=note[i]; }
    }
    for (i=0;i<count;i++) {
        /* Insertion keeps the stack ordered when tones wrap an octave. */
        for (k=i;k>0 && best[k-1]>best[k];k--) { int x=best[k]; best[k]=best[k-1]; best[k-1]=x; }
    }
    for (i=0;i<count;i++) e->stack[i]=best[i];
    e->tall=count;
}

static void harmony(Engine *e) {
    const Prog *p=loops+e->loop[e->which];
    int at=e->row%(p->steps*p->n),k=at/p->steps;
    if (at==0 && e->row%64==0) {
        e->which=e->scene==CODE;
        p=loops+e->loop[e->which];
        at=e->row%(p->steps*p->n); k=at/p->steps;
    }
    e->changed=at%p->steps==0 || !e->tall;
    e->left=p->steps-at%p->steps;
    e->chord=p->c[k];
    e->next=p->c[(k+1)%p->n];
    if (e->changed) voice_chord(e);
}

/* ---- players ------------------------------------------------------------- */

static int when(Engine *e,int j) {
    const Style *s=styles+e->style;
    float late=0.f;
    if (s->swung) late=j%4==2 ? .62f : j%2 ? .32f : 0.f;
    else if (j%2) late=s->swing;
    return e->at+(int)(late*(float)e->step+s->loose*RATE*unit(&e->dust));
}
static char cell(const Engine *e,Slot s,int j) {
    int bar=e->row/16;
    return cells[bar%4==3 || (bar%8==5) ? s.b : s.a][j];
}
static int held(const Engine *e,Slot s,int j) {
    int n=1;
    while (j+n<16 && cell(e,s,j+n)=='-') n++;
    return n;
}
static float touch(Engine *e,float spread) { return 1.f+spread*(unit(&e->dust)-.5f); }

/* Long kicks and big drums sit on the tonic of the piece. */
static float tuned(const Engine *e,int id) {
    float want;
    if (id>KICK_CHIP && id!=TAIKO && id!=IMPACT) return 1.f;
    if (id==KICK_FELT || id==KICK_METAL || id==KICK_CHIP) return 1.f;
    want=hertz((float)(24+e->root));
    while (want<drums[id].f*.72f) want*=2.f;
    while (want>drums[id].f*1.44f) want*=.5f;
    /* Too far for a good kick: take the fifth of the key instead. */
    if (want>drums[id].f*1.2f) want*=.75f; else if (want<drums[id].f*.83f) want*=1.5f;
    return want;
}
static float tune_of(const Engine *e,int id) {
    float want=tuned(e,id);
    return want==1.f ? 1.f : clampf(want/drums[id].f,.8f,1.25f);
}
static void kick(Engine *e,int id,float level,int delay) {
    strike(e,id,level,0.f,delay,tune_of(e,id));
    e->pump=RATE*3/100+delay;
    e->duck=fmaxf(e->duck,clampf(level*1.15f,0.f,1.f));
}

static void drum_lines(Engine *e,int j) {
    const Style *s=styles+e->style;
    int k,mute=e->fill>=0 && j>=e->fill_from,busy=e->glitch>8;
    for (k=0;k<9 && s->line[k].p[0];k++) {
        const Line *l=s->line+k;
        float level,pan=l->pan,tune=1.f;
        int at;
        char c;
        if (!(e->layers&l->layer) || (busy && l->layer!=LH) || (mute && (l->layer==LS || l->layer==LP))) continue;
        c=cell(e,e->line[k],j);
        if (c=='.') continue;
        level=c=='X' ? 1.f : c=='o' ? .46f : c=='?' ? .34f : .76f;
        if (c=='?' && e->chance>.12f+.65f*e->energy) continue;
        /* A slow stream thins the weak sixteenths out. */
        if (j%2 && c!='X' && l->layer!=LK && e->energy<.3f && unit(&e->dust)>.25f+2.5f*e->energy) continue;
        level*=l->gain*touch(e,.16f);
        if (l->layer==LH || l->layer==LT) level*=.8f+.35f*e->energy;
        if (e->scene==THINK && l->layer!=LK) level*=.8f;
        at=when(e,j);
        if (l->layer==LK) { kick(e,l->drum,level,at); continue; }
        if (l->drum==TOM) { tune=.85f+.17f*(float)((j*5+e->row/16)%5); pan=.5f-.25f*(float)((j*5)%5); }
        if (l->drum==CONGA) tune=(j*7)%5<2 ? 1.33f : 1.f;
        if (l->drum==ANVIL) tune=1.f+.12f*(float)((j*3)%4);
        if (l->drum==IMPACT) tune=tune_of(e,IMPACT);
        {
            Hit *v=strike(e,l->drum,level,pan,at,tune);
            /* In dub the engineer opens the echo on a few chosen strokes. */
            if (e->style==DUB && (l->layer&(LS|LP)) && e->chance<.3f) v->echo=9.f;
        }
        if (c==':') strike(e,l->drum,level*.72f,pan,at+e->step/2,tune);
        if (c==':' && e->energy>.75f) strike(e,l->drum,level*.6f,pan,at+e->step/4,tune);
    }
}

static int part_drum(const Style *s,int layer,int otherwise) {
    int k;
    for (k=0;k<9 && s->line[k].p[0];k++) if (s->line[k].layer==layer) return s->line[k].drum;
    return otherwise;
}
static void play_fill(Engine *e,int j) {
    const Style *s=styles+e->style;
    int snare=part_drum(s,LS,SNARE_DUST),at=when(e,j);
    float grow=.5f+.5f*(float)j/15.f;
    char c=cells[e->fill][j];
    switch (c) {
    case 'S': strike(e,snare,.62f*grow,0.f,at,1.f); break;
    case 's': strike(e,snare,.44f*grow,0.f,at,1.f); break;
    case 'g': strike(e,snare,.2f*grow,.1f,at,1.04f); break;
    case 'c': strike(e,CLAP,.4f*grow,0.f,at,1.f); break;
    case 'k': kick(e,part_drum(s,LK,KICK_ROUND),.7f,at); break;
    case 'h': strike(e,TOM,.5f*grow,.45f,at,1.55f); break;
    case 'm': strike(e,TOM,.54f*grow,0.f,at,1.15f); break;
    case 'l': strike(e,TOM,.6f*grow,-.45f,at,.84f); break;
    default: break;
    }
}
/* Two bars that wind up to the next downbeat, with a breath before it. */
static void play_build(Engine *e,int j) {
    const Style *s=styles+e->style;
    int snare=part_drum(s,LS,CLAP),late=e->build==1;
    float up=((late ? 16.f : 0.f)+(float)j)/32.f;
    if (late && j>=13) return;
    if (!late ? j%4==0 || (j>=8 && j%2==0) : 1) strike(e,snare,(.16f+.3f*up)*(j%4 ? .8f : 1.f),0.f,when(e,j),1.f+.3f*up);
    if (late && j>=8) strike(e,snare,.16f+.2f*up,0.f,when(e,j)+e->step/2,1.f+.32f*up);
    if (!late && j%4==0) kick(e,part_drum(s,LK,KICK_ROUND),.7f,when(e,j));
}

static void chord(Engine *e,int id,float level,int delay,float gate,int strum,int up) {
    int k,n=e->tall;
    float each=level/sqrtf((float)n);
    if (id==CHIP_ARP) {
        /* The only way one square wave can play a chord. */
        Note *v=sing(e,id,(float)(e->stack[0]+up),level,0.f,delay,gate);
        if (v) { v->arp[1]=e->stack[1]-e->stack[0]; v->arp[2]=e->stack[2]-e->stack[0]; }
        return;
    }
    for (k=0;k<n;k++)
        sing(e,id,(float)(e->stack[k]+up),each*touch(e,.1f),.34f*((float)k-.5f*(float)(n-1)),delay+k*strum,gate);
}
static void play_pad(Engine *e,int j) {
    const Part *p=&parts[e->style].pad;
    if (!e->changed && !e->entered) return;
    chord(e,e->voice[0],p->level*(e->scene==CODE ? .9f : 1.1f),when(e,j),(float)(e->left*e->step)*.99f,90,0);
    if (e->style==AMBIENT && e->row%128==0) strike(e,WIND,.09f,.2f,e->at,1.f)->bend=.12f;
}
static void play_comp(Engine *e,int j,int role,int id,const Part *p) {
    char c=cell(e,e->role[role],j);
    int strum=styles[e->style].loose>.004f ? 260 : 24,n;
    float level;
    if (id==NONE || c=='.' || c=='-') return;
    n=held(e,e->role[role],j);
    level=p->level*(c=='X' ? 1.15f : c=='o' ? .6f : .92f)*touch(e,.12f);
    chord(e,id,level,when(e,j),(float)(n*e->step)*(n>1 ? .95f : .62f),strum,e->style==CINEMATIC ? -12 : 0);
}

/* Sound systems go down to F1, everybody else stays above G1. */
static int low_note(const Engine *e,int root) {
    int base=e->style==DUBSTEP || e->style==PHONK || e->style==DUB || e->style==DNB ? 29 : e->style==METAL ? 28 : 31;
    return base+wrap(e->root+root-base);
}
/* One letter of a bass pattern as a pitch. */
static int bass_pitch(const Engine *e,char c) {
    int r=low_note(e,e->chord.root),n=low_note(e,e->next.root),third=tones[e->chord.q][1],fifth=tones[e->chord.q][2];
    if (fifth>8 || fifth<6) fifth=7;
    switch (c|32) {
    case 'o': return r+12;
    case 'f': return r+fifth;
    case 't': return r+(third<3 || third>4 ? 5 : third);
    case 's': return has(scale_mask(e,0),r+10) ? r+10 : r+11;
    case 'u': return r-5>=28 ? r-5 : r+7;
    case 'b': return r+1;
    case 'a': return n==r ? r+(has(scale_mask(e,0),r+10) ? 10 : 7) : n>r ? n-1 : n+1;
    default: return r;
    }
}
static void play_bass(Engine *e,int j) {
    const Part *p=&parts[e->style].bass;
    Slot s=e->role[LOW];
    char c=cell(e,s,j);
    int n,note;
    float level=p->level,gate;
    Note *v;
    if (c=='.' || c=='-') return;
    n=held(e,s,j);
    note=bass_pitch(e,c);
    gate=(float)(n*e->step)*(n>1 ? .97f : .74f);
    if (c<'a') level*=1.12f;
    if (e->style==CINEMATIC && e->voice[4]==HORNS) sing(e,SUB,(float)note,level*.6f,0.f,when(e,j),gate);
    if (e->style==CINEMATIC && e->voice[4]==HORNS) { note+=12; level*=.6f; }
    v=sing(e,e->voice[4],(float)note,level*touch(e,.08f),0.f,when(e,j),gate);
    if (v && e->low && (e->style==PHONK || e->style==DUB) && n>1) v->slide=clampf((float)(e->low-note),-12.f,12.f)*.8f;
    if (v) v->bright=e->style==TECHNO ? .3f*e->energy : 0.f;
    e->low=note;
}
/* Half-time bass music: the filter speaks in divisions of the beat. */
static void play_wobble(Engine *e,int j) {
    static const float speed[8]={1.f,2.f,3.f,4.f,2.f,6.f,1.5f,8.f};
    Slot s=e->role[LOW];
    char c=cell(e,s,j);
    int n,note,at=when(e,j),kind;
    Note *v;
    if (c=='.' || c=='-') {
        /* The second half of the bar answers when the line leaves it empty. */
        if (j!=8 && j!=11 && j!=14) return;
        if (c=='-' || e->row/16%2==0) return;
        c='r';
    }
    n=held(e,s,j); if (n<3) n=3; if (n>8) n=8;
    note=bass_pitch(e,c);
    kind=(e->row/16+j/4)%3==2 ? GROWL : WOBBLE;
    sing(e,SUB,(float)note,.14f,0.f,at,(float)(n*e->step)*.95f);
    v=sing(e,kind,(float)(note+12),.15f,0.f,at,(float)(n*e->step)*.93f);
    if (v) {
        v->rate=speed[(e->row/16*3+j/2+draw(e,2))&7]*(float)e->bpm/60.f;
        v->bright=.5f*e->energy-.1f;
    }
}
/* Guitars, bass and the double kick are one instrument here. */
static void play_riff(Engine *e,int j) {
    Slot s=e->role[LOW];
    char c=cell(e,s,j);
    int n,note,at=when(e,j),open;
    float gate;
    if (c=='.' || c=='-') return;
    n=held(e,s,j);
    open=c<'a' || n>1;
    note=bass_pitch(e,c);
    gate=(float)(n*e->step)*(open ? .96f : .6f);
    if (e->layers&LB) {
        sing(e,GRIT_BASS,(float)note,.1f,0.f,at,gate);
        /* Two takes, left and right, never exactly together. */
        sing(e,open ? OPEN_GUITAR : CHUG,(float)(note+12)+.03f,.085f,-.86f,at,gate);
        sing(e,open ? OPEN_GUITAR : CHUG,(float)(note+12)-.03f,.085f,.86f,at+190+(int)(160.f*unit(&e->dust)),gate);
    }
    if ((e->layers&LK) && !(e->fill>=0 && j>=e->fill_from) && e->glitch<=8) kick(e,KICK_METAL,c<'a' ? .85f : .7f,at);
}
static void play_walk(Engine *e,int j) {
    static const char lines[6][4]={"rtf","rfo","rtu","rft","rso","rut"};
    int beat=j/4,note,n=low_note(e,e->next.root);
    char c;
    if (j%4) {
        if (j==14 && e->chance<.12f+.2f*e->energy) sing(e,UPRIGHT,(float)e->low,.07f,0.f,when(e,j),(float)e->step*.8f);
        return;
    }
    c=lines[(e->row/16*5+e->loop[0])%6][beat%3];
    if (e->left<=4) note=n+(e->low>n || (e->low==n && e->chance<.5f) ? 1 : -1);
    else if (e->changed) note=bass_pitch(e,'r');
    else note=bass_pitch(e,c);
    while (note-e->low>9 && e->low) note-=12;
    while (note<28) note+=12;
    sing(e,e->voice[4],(float)note,parts[JAZZ].bass.level*touch(e,.14f),0.f,when(e,j),(float)e->step*3.7f);
    e->low=note;
}

static void play_line(Engine *e,int j) {
    const Part *p=&parts[e->style].arp;
    Slot s=e->role[LINE];
    char c=cell(e,s,j);
    float level=p->level*(.72f+.5f*e->energy)*touch(e,.14f);
    if (c=='.' || c=='-') return;
    if (c>='0' && c<='9') {
        int d=c-'0',up=e->style==CINEMATIC || e->style==CHIPTUNE || e->style==LOFI ? 0 : 12;
        int note=e->stack[d%e->tall]+12*(d/e->tall)+up;
        if (j%2 && e->energy<.35f && unit(&e->dust)>.3f+2.f*e->energy) return;
        sing(e,e->voice[3],(float)note,level*(j%4 ? .85f : 1.05f),j%4<2 ? -.38f : .38f,when(e,j),
             (float)e->step*(e->style==AMBIENT ? 5.f : .8f));
    } else {
        int n=held(e,s,j),note=bass_pitch(e,c)+12;
        Note *v=sing(e,e->voice[3],(float)note,level*(c<'a' ? 1.2f : 1.f),.12f,when(e,j),(float)(n*e->step)*(n>1 ? 1.02f : .6f));
        if (v) {
            v->bright=1.3f*e->energy-.5f+(j%4==3 ? .5f : 0.f);
            if (n>1 && e->solo_note) v->slide=clampf((float)(e->solo_note-note),-12.f,12.f);
        }
        e->solo_note=note;
    }
}

static void speak(Engine *e,int note,float level,int j,float steps) {
    const Part *p=&parts[e->style].lead;
    int id=e->voice[5];
    float n=(float)note;
    Note *v;
    if (id==COWBELL) n+=3.4f;              /* its lower square carries the tune */
    v=sing(e,id,n,p->level*level,.06f,when(e,j),steps*(float)e->step);
    if (v && e->last && (id==NEON_LEAD || id==MELODICA || id==LEAD_GUITAR || id==MUTED_HORN))
        v->slide=clampf((float)(e->last-note),-4.f,4.f)*.7f;
    if (e->scene==CODE && (id==SUPER_LEAD || id==STRINGS || id==LEAD_GUITAR || id==HORNS))
        sing(e,id,n+(id==LEAD_GUITAR ? (float)(climb(scale_mask(e,0),note,2)-note) : 12.f),
             p->level*level*.45f,-.2f,when(e,j)+110,steps*(float)e->step);
    e->last=note;
}
/* Eight bars: statement, altered answer, sequence, and a close that rests. */
static void play_theme(Engine *e,int j) {
    const Motif *m=e->motif+(e->scene==CODE);
    int bar=e->row/16,unit2=bar%8/2,at=bar%2*16+j,i,centre=(int)styles[e->style].centre;
    float level=e->scene==THINK ? .75f : 1.f;
    if (e->scene==THINK && unit2%2) return;
    for (i=0;i<m->n;i++) if (m->at[i]==at) {
        unsigned all=scale_mask(e,1),chordal=chord_mask(e);
        int deg=m->deg[i],len=m->len[i],last=i==m->n-1,note,strong;
        if (unit2==1 && at>=16) deg+=m->alt;
        if (unit2==2) deg+=m->seq;
        if (unit2==3 && at>=16) {
            if (at>24) return;
            deg/=2;
            if (last || m->at[i+1]>24) { last=1; len=32-at>12 ? 12 : 32-at; }
        }
        strong=at%8==0 || len>=4 || last;
        note=climb(all,nearest(chordal,centre),deg);
        if (strong) note=nearest(chordal,note);
        while (e->last && note-e->last>9) note-=12;
        while (e->last && e->last-note>9) note+=12;
        while (note>centre+12) note-=12;
        while (note<centre-10) note+=12;
        speak(e,note,level*(strong ? 1.05f : .88f)*touch(e,.1f),j,(float)len*(len>2 ? .9f : .75f));
        return;
    }
}
/* Improvised eighths: chord tones on the beat, steps and enclosures between. */
static void play_solo(Engine *e,int j) {
    unsigned all=scale_mask(e,1),chordal=chord_mask(e);
    int at=e->row%32,centre=(int)styles[e->style].centre,note=e->solo_note,fast=e->style==METAL || e->energy>.8f;
    if (at==0 || !note) {
        e->solo_from=draw(e,3)*2;
        e->solo_to=e->solo_from+14+draw(e,14);
        if (!note) { note=nearest(chordal,centre); e->solo_way=1; }
    }
    if (at<e->solo_from || at>e->solo_to || (j%2 && !(fast && e->chance<.45f))) return;
    if (unit(&e->dust)<.16f) return;
    if (note>centre+10) e->solo_way=-1;
    else if (note<centre-7) e->solo_way=1;
    else if (unit(&e->dust)<.2f) e->solo_way=-e->solo_way;
    if (j%8==0) note=nearest(chordal,note+e->solo_way*2);
    else if (j%8==6 && e->style==JAZZ && e->chance<.4f) note=nearest(chordal,note+e->solo_way*2)-e->solo_way;
    else note=climb(all,note,e->chance<.12f ? e->solo_way*2 : e->solo_way);
    e->solo_note=note;
    speak(e,note,(j%4==2 ? 1.f : .84f)*touch(e,.2f),j,j%2 || fast ? .9f : at+2>e->solo_to ? 5.f : 1.8f);
}

static void play(Engine *e,int j) {
    const Parts *p=parts+e->style;
    int layers=e->layers,block=e->scene_bar/4;
    if (e->build) {
        play_build(e,j);
        if (e->build==1 && j>=13) { if (j==13) hush(e,.03f); return; }
        layers&=LC|LA;
    } else {
        drum_lines(e,j);
        if (e->fill>=0 && j>=e->fill_from) play_fill(e,j);
    }
    if (layers&LC) { play_pad(e,j); play_comp(e,j,COMP,e->voice[1],&p->comp); }
    if ((layers&LT) || (e->scene==CODE && (layers&LC) && e->style==TRANCE)) play_comp(e,j,STAB,e->voice[2],&p->stab);
    if (layers&LA) play_line(e,j);
    if (e->style==METAL) { if (!e->build) play_riff(e,j); }
    else if (layers&LB) {
        if (e->style==JAZZ) play_walk(e,j);
        else if (e->style==DUBSTEP && e->scene==CODE) play_wobble(e,j);
        else play_bass(e,j);
    }
    if (layers&LL) {
        int solo=(e->style==JAZZ && block%2) || ((e->style==FUNK || e->style==METAL) && e->scene==CODE && block%4>1);
        if (solo) play_solo(e,j); else play_theme(e,j);
    }
}

/* ---- the conductor -------------------------------------------------------- */

static int wanted(const Engine *e) {
    int k,best=e->scene;
    float most=-1.f;
    for (k=0;k<SCENES;k++) {
        float x=e->share[k]*bias[k]+(k==e->scene ? .15f : 0.f);
        if (x>most) { most=x; best=k; }
    }
    return best;
}
static void bar_line(Engine *e) {
    const Style *s=styles+e->style;
    int bar=e->row/16,next=wanted(e),stay=e->scene==CODE ? 4 : e->bpm>130 ? 4 : 2;
    e->fill=-1;
    e->entered=0;
    if (e->row) e->scene_bar++;
    if (e->build && !--e->build) {
        strike(e,CRASH,.4f,.2f,e->at,1.f);
        strike(e,IMPACT,.5f,0.f,e->at,tune_of(e,IMPACT));
        e->script=pick(e,scene_lib[s->form][e->scene]);
    }
    if (next!=e->scene && !e->build && (e->scene_bar>=stay || (next==CODE && e->scene_bar>0) || next==HOLD || e->scene==HOLD)) enter(e,next);
    else if (e->scene_bar && e->scene_bar%16==0) { e->script=pick(e,scene_lib[s->form][e->scene]); e->entered=1; }
    /* Long coding gets a second climax instead of a plateau. */
    if (e->scene==CODE && s->form==CLUB && e->scene_bar%32==30 && !e->build) {
        e->build=2;
        rise(e,.2f,e->step*29,3.2f);
    }
    if (e->bars && bar>=96 && bar%16==0 && !e->build) {
        /* A new piece starts where a phrase has ended. */
        hush(e,.25f);
        strike(e,CRASH,.3f,-.2f,e->at,1.f);
        compose(e);
        enter(e,e->scene);
        e->scene_bar=0;
    } else if (bar && bar%4==0 && dice(e)<.6f) {
        /* The band keeps its identity and changes one habit at a time. */
        int k=draw(e,9);
        if (line_lib[e->style][k].count) e->line[k].b=(unsigned short)relative(e,line_lib[e->style][k],e->line[k].b);
        if (dice(e)<.5f) e->role[LINE]=slot(e,arp_lib[e->style]);
        if (dice(e)<.35f && comp_lib[e->style].count) e->role[COMP].b=(unsigned short)pick(e,comp_lib[e->style]);
        if (dice(e)<.3f) e->role[LOW].b=(unsigned short)relative(e,bass_lib[e->style],e->role[LOW].b);
    }
    e->layers=scripts[e->script][e->scene_bar/4%4];
    if (s->fill && e->row/16%4==3 && (e->layers&LS) && !e->build && dice(e)<(e->row/16%8==7 ? .9f : .45f)) {
        e->fill=pick(e,fill_lib[s->fill-1]);
        e->fill_from=8;
    }
    e->pending=-1;
}
/* A change of scene is announced as soon as it is known. */
static void announce(Engine *e,int j) {
    const Style *s=styles+e->style;
    int next=wanted(e);
    if (e->pending>=0 || e->build || next==e->scene || j>12 || e->scene_bar<1) return;
    e->pending=next;
    if (next!=CODE && next!=ANSWER) return;
    if (s->fill && e->fill<0) {
        e->fill=pick(e,fill_lib[s->fill-1]);
        e->fill_from=j>8 ? j : 8;
    }
    if (next==CODE && s->form==CLUB) rise(e,.13f,(16-j)*e->step,2.2f);
}

static void listen(Engine *e) {
    static const float floor_of[SCENES]={.22f,.12f,.25f,.5f,.42f,.04f,.15f};
    float dt=(float)e->step/RATE,k=1.f-expf(-dt/1.5f),want;
    int i;
    for (i=0;i<SCENES;i++) e->share[i]+=((i==e->scene_in ? 1.f : 0.f)-e->share[i])*k;
    e->tense=e->scene==TOOL ? clampf((float)e->scene_bar/12.f,0.f,1.f) : 0.f;
    want=fmaxf(e->activity,floor_of[e->scene]+.35f*e->tense);
    if (e->scene==HOLD) want*=.4f;
    e->energy+=(want-e->energy)*.3f;
    e->heat+=(e->activity-e->heat)*.01f;
}
static void set_filters(Engine *e,int j) {
    float in=(float)e->scene_bar+(float)j/16.f;
    e->lp_goal=19500.f; e->hp_goal=20.f;
    switch (e->scene) {
    case READ: e->lp_goal=1300.f*exp2f(clampf(in*.55f,0.f,3.6f)); break;
    case THINK: e->lp_goal=5200.f*exp2f(1.4f*e->energy); break;
    case HOLD: e->lp_goal=1150.f; break;
    case FOLD: e->lp_goal=2600.f; break;
    case TOOL: e->hp_goal=20.f+55.f*e->tense; break;
    default: break;
    }
    if (e->build) e->hp_goal=30.f+330.f*(e->build==1 ? .5f+(float)j/32.f : (float)j/32.f);
    if (e->glitch) { e->glitch--; if (e->glitch>3) e->lp_goal=520.f; }
}

static void cadence(Engine *e) {
    const Style *s=styles+e->style;
    const Parts *p=parts+e->style;
    const Prog *g=loops+e->loop[0];
    int k,drum=part_drum(s,LK,e->style==METAL ? KICK_METAL : TAIKO);
    float gate=(float)RATE*2.2f;
    hush(e,.07f);
    e->chord.root=0;
    e->chord.q=e->key_minor ? MADD9 : ADD9;
    for (k=0;k<g->n;k++) if (!g->c[k].root) { e->chord=g->c[k]; break; }
    e->next=e->chord;
    voice_chord(e);
    e->build=0;
    kick(e,drum,.62f,e->at);
    strike(e,CRASH,s->form==DRIFT ? .08f : .26f,.2f,e->at,1.f);
    if (e->voice[0]!=NONE) chord(e,e->voice[0],p->pad.level*1.25f,e->at,gate*.7f,90,0);
    if (e->voice[1]!=NONE) chord(e,e->voice[1],p->comp.level*1.1f,e->at,gate*.6f,420,0);
    if (e->voice[2]!=NONE) chord(e,e->voice[2],p->stab.level*.8f,e->at,gate*.25f,60,0);
    if (e->style==METAL) {
        float n=(float)(low_note(e,0)+12);
        sing(e,OPEN_GUITAR,n+.03f,.09f,-.86f,e->at,gate*.8f);
        sing(e,OPEN_GUITAR,n-.03f,.09f,.86f,e->at+240,gate*.8f);
        sing(e,GRIT_BASS,n-12.f,.12f,0.f,e->at,gate*.8f);
    } else sing(e,e->style==CINEMATIC ? SUB : e->voice[4],(float)low_note(e,0),p->bass.level,0.f,e->at,gate*.55f);
    /* Three rising notes say that the turn is over, in every style. */
    for (k=0;k<3;k++)
        sing(e,e->style==CHIPTUNE ? CHIP_LEAD : BELL,(float)(e->stack[k%e->tall]+12+12*(k/e->tall)),.05f,
             -.3f+.3f*(float)k,e->at+k*e->step*2,(float)e->step*(k==2 ? 8.f : 2.f));
    e->ending=RATE*3;
    e->accent=0;
    e->lp_goal=16000.f; e->hp_goal=20.f;
}

static void tick(Engine *e,int at) {
    int j=e->row%16,k;
    e->at=at;
    e->chance=unit(&e->dust);
    listen(e);
    if (e->phase==DONE) { cadence(e); return; }
    if (e->skip && j%4==0) {
        hush(e,.12f);
        strike(e,CRASH,.3f,.2f,at,1.f);
        compose(e);
        e->scene_bar=0;
        enter(e,e->scene);
        j=0;
    }
    if (!j) bar_line(e); else { e->entered=0; announce(e,j); }
    harmony(e);
    if (e->accent==WRITE) {
        for (k=0;k<3;k++) sing(e,e->style==CHIPTUNE ? CHIP_LEAD : BELL,(float)(e->stack[k%e->tall]+24),.036f,
                               .4f-.4f*(float)k,at+k*e->step,(float)e->step);
    } else if (e->accent==ERROR_PHASE) {
        for (k=0;k<2;k++) sing(e,e->style==CHIPTUNE ? CHIP_LEAD : BELL,(float)(e->stack[1]+12-k),.045f,
                               .3f-.6f*(float)k,at+k*e->step*2,(float)e->step*2.f);
        e->glitch=16;
    }
    e->accent=0;
    set_filters(e,j);
    RADIO_LAYERS(e);
    play(e,j);
    e->row++;
}

/* ---- the master ----------------------------------------------------------- */

static float biquad(float *z,float x,const Biquad *b) {
    float y=b->b0*x+z[0];
    z[0]=b->b1*x-b->a1*y+z[1];
    z[1]=b->b2*x-b->a2*y;
    return y;
}

static void block(Engine *e) {
    /* ITU-R BS.1770 weighting at 48 kHz. */
    static const Biquad shelf={1.53512486f,-2.69169619f,1.19839281f,-1.69065929f,.73248077f};
    static const Biquad high={1.f,-2.f,1.f,-1.99004745f,.99007225f};
    const Style *s=styles+e->style;
    Mix *m=&e->mix;
    Block hl,hr,el,er,l,r,duck,ol,or;
    Cut lp,hp,mid,band,deep;
    const float *eq=tone[e->style];
    float low_gain=powf(10.f,eq[0]*.05f)-1.f,music=powf(10.f,eq[1]*.05f),high_gain=powf(10.f,eq[2]*.05f)-1.f;
    float bright=.8f*e->energy-.4f,sum=0.f,k,goal,fall_by,worn,press,g0,g1,energy=0.f;
    int i;
    while (e->until<Q && !e->ending && !e->fade) { tick(e,e->until); if (!e->ending) e->until+=e->step; }
    e->until-=Q;
    memset(m,0,sizeof(*m));
    for (i=0;i<e->used;) if (note_run(e->notes+i,m,bright)) i++; else e->notes[i]=e->notes[--e->used];
    for (i=0;i<e->struck;) if (hit_run(e->hits+i,m)) i++; else e->hits[i]=e->hits[--e->struck];

    /* The kick makes room. The gain moves within 2 ms and never jumps. */
    fall_by=expf(-1.f/(s->breathe*RATE));
    for (i=0;i<Q;i++) {
        if (e->pump>0) e->pump--; else e->duck*=fall_by;
        e->duck_now+=(e->duck-e->duck_now)*(e->duck>e->duck_now ? .012f : .004f);
        duck[i]=e->duck_now;
    }
    goal=e->glitch>4 ? fminf(.82f,s->back+.3f) : s->back;
    e->echo.back+=(goal-e->echo.back)*.01f;
    echo_run(&e->echo,m->el,m->er,el,er);
    for (i=0;i<Q;i++) {
        m->rl[i]+=el[i]*.22f; m->rr[i]+=er[i]*.22f;
    }
    hall_run(&e->hall,m->rl,m->rr,hl,hr);
    chorus_run(&e->chorus,m->cl,m->cr,m->ml,m->mr);
    e->lp*=exp2f(log2f(e->lp_goal/e->lp)*.0045f);
    e->hp*=exp2f(log2f(e->hp_goal/e->hp)*.0045f);
    lp=cutoff(e->lp,1.25f); hp=cutoff(e->hp,1.3f); mid=cutoff(105.f,1.41f); deep=cutoff(72.f,1.41f);
    for (i=0;i<Q;i++) {
        float d=duck[i],room=1.f-d*s->push,low_room=1.f-d*s->dip,b=(m->bl[i]+m->br[i])*.5f*low_room;
        float a=(m->ml[i]+s->echo*el[i])*room+s->wet*hl[i]*(1.f-.8f*d*s->push);
        float c=(m->mr[i]+s->echo*er[i])*room+s->wet*hr[i]*(1.f-.8f*d*s->push);
        /* Below 105 Hz only drums and bass may speak. */
        a=highpass(e->zm[0],a,&mid); c=highpass(e->zm[1],c,&mid);
        a=a*music+m->dl[i]+b; c=c*music+m->dr[i]+b;
        /* The tone of the genre: a low shelf at 72 Hz, a high one at 3 kHz. */
        a+=low_gain*lowpass(e->zlow[0],a,&deep); c+=low_gain*lowpass(e->zlow[1],c,&deep);
        e->zhigh[0]+=(a-e->zhigh[0])*.325f; e->zhigh[1]+=(c-e->zhigh[1])*.325f;
        a+=high_gain*(a-e->zhigh[0]); c+=high_gain*(c-e->zhigh[1]);
        a=highpass(e->zhp[0],lowpass(e->zlp[0],a,&lp),&hp);
        c=highpass(e->zhp[1],lowpass(e->zlp[1],c,&lp),&hp);
        l[i]=soft(a*s->drive*.8f); r[i]=soft(c*s->drive*.8f);
    }
    e->fold+=((e->scene==FOLD ? 1.f : 0.f)-e->fold)*.001f;
    worn=fmaxf(s->worn,e->fold);
    if (worn>.01f) {
        band=cutoff(s->worn>0.f ? s->band : 9000.f,1.35f);
        worn_run(&e->worn,l,r,worn,&band);
    }

    /* Glue: about 2:1 above -19 dBFS RMS, deaf to the kick itself. */
    for (i=0;i<Q;i++) {
        float x=.5f*(l[i]+r[i]),y;
        e->det+=(x-e->det)*.014f;
        y=x-e->det;
        sum+=y*y;
    }
    sum/=Q;
    e->env+=(sum-e->env)*(sum>e->env ? .055f : .0042f);
    press=e->env>.0126f ? powf(.0126f/e->env,.27f) : 1.f;
    g0=e->comp; g1=e->comp=press;

    /* Loudness rider. Slow enough to keep the scenes different on purpose. */
    for (i=0;i<Q;i++) {
        float g=g0+(g1-g0)*((float)i*(1.f/Q)),a,c;
        l[i]*=g; r[i]*=g;
        a=biquad(e->k2[0],biquad(e->k1[0],l[i],&shelf),&high);
        c=biquad(e->k2[1],biquad(e->k1[1],r[i],&shelf),&high);
        energy+=a*a+c*c;
    }
    energy/=Q;
    if (!e->ending && !e->fade) {
        float want;
        e->loud+=(energy-e->loud)*(e->loud<=0.f ? 1.f : BLOCK_S/2.6f);
        want=LOUDNESS-quieter[e->scene]-(-.691f+10.f*log10f(e->loud+1e-7f));
        want=clampf(want,s->trim-4.5f,s->trim+4.5f);
        if (e->row<=2 && e->bars==1 && e->level<=0.f) e->ride=s->trim-quieter[e->scene];
        e->ride+=(want-e->ride)*(BLOCK_S/3.5f);
    }
    k=powf(10.f,e->ride*.05f);
    for (i=0;i<Q;i++) {
        float g=k;
        if (e->fade) { e->level*=((float)e->fade-1.f)/(float)e->fade; if (!--e->fade) { e->playing=0; e->level=0.f; } }
        else if (e->ending) {
            if (e->ending<RATE*17/10) e->level*=((float)e->ending-1.f)/(float)e->ending;
            if (!--e->ending) { e->playing=0; e->level=0.f; }
        } else if (e->playing && e->level<1.f) e->level=fminf(1.f,e->level+1.f/480.f);
        g*=e->level;
        l[i]*=g; r[i]*=g;
    }
    limiter_run(&e->limit,l,r,ol,or,.79f);
    for (i=0;i<Q;i++) { e->ready[2*i]=ol[i]; e->ready[2*i+1]=or[i]; }
    e->have=Q;
}

void engine_render(void *state,float *out,unsigned frames) {
    Engine *e=(Engine *)state;
    /* Decaying filters would otherwise run into slow denormal numbers. */
    unsigned mode=_mm_getcsr();
    _mm_setcsr(mode|0x8040u);
    while (frames) {
        unsigned n;
        if (!e->have) {
            if (!e->playing) { memset(out,0,(size_t)frames*2*sizeof(*out)); break; }
            block(e);
        }
        n=(unsigned)e->have<frames ? (unsigned)e->have : frames;
        memcpy(out,e->ready+2*(Q-e->have),n*2*sizeof(*out));
        e->have-=(int)n; frames-=n; out+=2*n;
    }
    _mm_setcsr(mode);
}
