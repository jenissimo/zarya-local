/* Classic live score. All timing is in output frames. Only the audio owner
   touches this state. No file I/O, callbacks, allocations or locks here. */
#include "score.h"
#include <stdint.h>
#include <string.h>

enum { RATE=48000, PATCHES=92, VOICES=48 };
enum { REST, WORK, WRITE, ERROR_PHASE, DONE };
enum {
    KICK=0, SNARE=1, HAT=2, TOM=7, CLAP=11, PRESS=12,
    IRON=19, RUMBLE=24, RISE=25, PAD=27, BASS=41, GLASS=55,
    LEAD=70, STAB=81, ACID=86
};

typedef struct {
    const short *pcm;
    unsigned length, channels;
    float gain;
} Patch;

typedef struct {
    const Patch *patch;
    int index;
    unsigned count, release;
    float left, right, duck;
} Voice;

typedef struct {
    Patch patches[PATCHES];
    Voice notes[VOICES];
    unsigned used, rng, step, until, row, ending, fade, pump;
    int style, phase, accent, playing;
    float level, target, energy, duck, duck_applied;
} Song;

size_t score_size(void) { return sizeof(Song); }

static unsigned word(const unsigned char *p) {
    uint32_t value;
    memcpy(&value,p,4);
    return value;
}

int score_init(void *state, const void *bank, size_t bytes, unsigned seed) {
    Song *s=(Song *)state;
    const unsigned char *p=(const unsigned char *)bank;
    size_t offset=12+PATCHES*12;
    unsigned i;
    if (!s || !p || ((uintptr_t)p&1) || bytes<offset || memcmp(p,"VB02",4) ||
        word(p+4)!=RATE || word(p+8)!=PATCHES) return 0;
    memset(s,0,sizeof(*s));
    s->rng=seed ? seed : 41;
    s->step=7500;
    p+=12;
    for (i=0;i<PATCHES;i++,p+=12) {
        Patch *v=s->patches+i;
        size_t n;
        v->length=word(p);
        v->channels=word(p+4);
        memcpy(&v->gain,p+8,4);
        if (!(v->gain>=1.f && v->gain<=8.f) || v->channels<1 ||
            v->channels>2 || !v->length || v->length>4*RATE) return 0;
        n=(size_t)v->channels*v->length*2;
        if (n>bytes-offset) return 0;
        v->pcm=(const short *)((const unsigned char *)bank+offset);
        v->gain*=1.f/32768.f;
        offset+=n;
    }
    return offset==bytes;
}

static void release_all(Song *s) {
    unsigned i=0;
    while (i<s->used) {
        Voice *v=s->notes+i;
        if (v->index<0) { *v=s->notes[--s->used]; continue; }
        if (v->count>(unsigned)v->index+5400) {
            v->count=(unsigned)v->index+5400;
            v->release=5400;
        }
        i++;
    }
}

void score_set(void *state, int style, int activity, int phase) {
    Song *s=(Song *)state;
    int previous=s->phase;
    if (phase<REST || phase>DONE) phase=REST;
    s->target=activity<=0 ? 0.f : activity>=100 ? 1.f : activity*.01f;
    if (!phase) {
        if (previous && s->playing) s->fade=RATE/3;
        s->phase=REST;
        return;
    }
    if (phase==DONE && previous==DONE) return;
    style=(style==1);
    if (style!=s->style || previous==REST || previous==DONE) {
        release_all(s);
        s->style=style;
        s->step=style ? 5000 : 7500;
        s->until=s->row=s->ending=s->fade=s->pump=0;
        s->duck=0;
        s->playing=1;
        s->accent=0;
    }
    if (phase!=previous && phase>=WRITE) s->accent=phase;
    s->phase=phase;
}

/* Delayed attacks stay on the sample clock even across render boundaries. */
static void note(Song *s, unsigned sample, float gain, float pan,
                 unsigned delay, unsigned gate) {
    Voice *v;
    const Patch *p=s->patches+sample;
    if (s->used>=VOICES) return;
    v=s->notes+s->used++;
    v->patch=p;
    v->index=-(int)delay;
    v->count=p->length;
    v->release=0;
    if (gate && gate+3200<v->count) {
        v->count=gate+3200;
        v->release=3200;
    }
    v->left=gain*p->gain*(1.f-.56f*pan);
    v->right=gain*p->gain*(1.f+.56f*pan);
    v->duck=(sample==RUMBLE || (sample>=BASS && sample<GLASS)) ? 1.f :
            (sample>=PAD ? (s->style ? .61f : .29f) : 0.f);
}

static void hit(Song *s, unsigned sample, float gain, float pan) {
    note(s,sample,gain,pan,0,0);
}

static void kick(Song *s, float volume) {
    hit(s,s->style ? PRESS : KICK,volume,0.f);
    if (s->style) hit(s,RUMBLE,volume*.72f,0.f);
    s->pump=2496;
    s->duck=volume*(s->style ? .95f : .78f);
}

static float random_unit(Song *s) {
    unsigned x=s->rng;
    x^=x<<13; x^=x>>17; x^=x<<5;
    s->rng=x;
    return (float)(x>>8)*(1.f/16777216.f);
}

/* F#m7 Dmaj7 Aadd9 Eadd9 E/G# Bm7 C#7. The indices correspond to
   the single-note ranges in make_bank.py, not prearranged audio clips. */
static const unsigned char pads[7][4]={
    {7,9,13,3},{5,7,11,1},{6,7,9,5},{4,6,11,2},
    {6,9,11,4},{5,8,11,6},{6,10,12,0}
};
static const unsigned char plucks[7][5]={
    {3,8,9,11,12},{1,5,7,9,11},{5,10,11,12,14},{2,5,7,8,10},
    {2,5,7,10,12},{4,9,10,11,13},{0,3,6,8,10}
};
static const unsigned char melody[7][4]={
    {4,8,9,10},{2,4,6,8},{3,4,6,9},{1,3,6,8},
    {1,3,6,9},{0,2,3,5},{1,3,4,7}
};
static void pad(Song *s,unsigned chord,float gain,unsigned length) {
    unsigned k;
    for (k=0;k<4;k++) note(s,PAD+pads[chord][k],gain*(k==3 ? .67f : 1.f),0.f,128*k,length);
}

static void night(Song *s,unsigned bar,unsigned j,float chance) {
    static const unsigned char path[16]={0,1,2,4,0,1,5,6,0,2,1,3,5,1,4,6};
    static const unsigned char wheel[8]={0,2,1,3,4,3,2,1};
    static const unsigned char melody_row[4][4]={
        {0,5,9,12},{2,6,11,14},{1,4,7,11},{0,6,10,13}
    };
    static const unsigned char motion[4][4]={
        {1,2,0,1},{0,1,2,1},{3,2,1,0},{0,2,1,0}
    };
    unsigned c=path[bar%16],i=j/2,k;
    int intense=s->phase==WRITE;
    int turn=bar%4==3, lift=s->phase==ERROR_PHASE;
    float e=s->energy;
    if (!j) {
        pad(s,c,.197f+.06f*e,0);
        if (bar%4==0) hit(s,HAT+4,.32f,.26f);
    }
    if (!j || j==8 || (!turn && ((intense && j%4==0) ||
         (bar%2 && (j==7 || j==11)) || (!(bar%2) && (j==6 || (j==14 && bar))))))
        kick(s,j%4 ? .69f : .94f);
    if (j==4 || (j==12 && !turn)) {
        note(s,SNARE,.52f,0.f,288,0);
        if (intense || e>.7f) note(s,CLAP,.21f,.15f,960,0);
    }
    if (turn && j>=12) {
        hit(s,TOM+j-12,j==14 ? .43f : .54f,.39f-.26f*(j-12));
    } else if (!(j%2)) {
        unsigned hat=(j==14 && (bar%2 || intense)) ? 3 : (j%4 ? 1 : 0);
        hit(s,HAT+hat,j%4 ? .28f+.15f*e : .21f,-.2f);
    } else if (chance<.36f*e && !lift) note(s,HAT,.15f+.08f*e,.22f,637,0);
    if (!(j%2) && !(turn && j>=14)) {
        unsigned octave=(j==6 || j==14) && (bar%2 || intense);
        note(s,BASS+c+octave*7,j%4 ? .392f : .48f,0.f,0,j%4 ? 9000 : 0);
        if (i%2 || intense || (e>.65f && chance<.6f)) {
            unsigned tone=GLASS+plucks[c][wheel[i]];
            hit(s,tone,.072f+.064f*e,i%2 ? -.31f : .31f);
            note(s,tone,.041f,i%2 ? .45f : -.45f,3*s->step,0);
        }
    }
    if (bar%8<2 && !intense && !lift) return;
    for (k=0;k<4;k++) {
        unsigned shape=(bar/2+(lift ? 2 : 0))%4;
        if (j!=melody_row[bar%4][k] || (bar%4==3 && k==3)) continue;
        if (!intense && (k==1 || k==3) && chance>.28f+e*.56f) continue;
        unsigned pitch=LEAD+melody[c][motion[shape][k]];
        unsigned length=k==0 ? 20200 : 12800;
        note(s,pitch,intense ? .34f : .285f,.05f,0,length);
        note(s,pitch,.087f,k%2 ? -.51f : .51f,3*s->step,length);
    }
}

static void press(Song *s,unsigned bar,unsigned j,float chance) {
    static const unsigned char seq[16]={0,1,0,2,0,3,0,4,0,1,5,0,0,2,0,1};
    int peak=s->phase==WRITE, gap=s->phase==ERROR_PHASE && bar%2==0;
    float e=s->energy;
    if (!j && !(bar%4)) {
        hit(s,PRESS+6,.46f,.3f);
        hit(s,IRON+4,.38f,.08f);
    }
    if ((!gap || j>=8) && !(j%4)) kick(s,j ? .96f : 1.f);
    if (j==14 && (bar%4)==3) kick(s,.56f);
    if ((j==4 || j==12) && (bar%4 || peak)) note(s,PRESS+1,.61f,0.f,192,0);
    if (j%4==2) hit(s,PRESS+(peak ? 5 : 4),.39f+.17f*e,-.16f);
    if (j%4==1 || (j%4==3 && (chance<e || peak)))
        note(s,PRESS+2+(j%3==0),.24f+.23f*e,.27f,523,0);
    if ((bar%2 ? 0x4892u : 0x2524u) & (1u<<j)) {
        hit(s,IRON+(bar+j)%4,(.22f+.24f*e)*(peak ? 1.22f : 1.f),bar%2 ? -.35f : .26f);
    }
    if (peak && (j==6 || j==15)) note(s,IRON+1,.31f,-.33f,480,0);
    if ((bar%2 ? 0x4048u : 0x824u) & (1u<<j) || (peak && (j==8 || j==13))) {
        unsigned n=j==11 ? 1 : j==6 ? 2 : j==14 ? 3 : j==8 ? 4 : 0;
        hit(s,STAB+n,.235f+.086f*e,-.1f);
        note(s,STAB+n,.086f,.55f,3*s->step,0);
    }
    if ((j%2 || j==10) && j!=11 && (peak || (bar%8>1 && chance<.44f+.54f*e))) {
        unsigned n=ACID+seq[j];
        hit(s,n,.14f+.106f*e,j%3 ? .21f : -.2f);
        note(s,n,.052f,-.35f,3*s->step,0);
    }
    if (bar%8==7 && j==12) hit(s,RISE+1,.39f,.13f);
}

static void tick(Song *s) {
    unsigned bar=s->row/16,j=s->row%16;
    float chance=random_unit(s);
    s->energy+=(s->target-s->energy)*.35f;
    if (s->phase==DONE) {
        release_all(s);
        kick(s,.66f);
        if (s->style) {
            hit(s,STAB,.36f,0.f);
            note(s,IRON+1,.32f,.28f,2*s->step,0);
            note(s,IRON+1,.17f,-.34f,5*s->step,0);
            note(s,IRON+4,.1f,.41f,8*s->step,0);
        } else {
            pad(s,0,.21f,0);
            hit(s,BASS,.41f,0.f);
            note(s,GLASS+11,.2f,-.25f,0,0);
            note(s,GLASS+13,.19f,.28f,s->step,0);
            note(s,LEAD+8,.23f,.03f,2*s->step,0);
            note(s,GLASS+13,.09f,.41f,5*s->step,0);
        }
        s->ending=RATE*3;
        s->accent=0;
        return;
    }
    if (s->accent==WRITE) hit(s,s->style ? IRON+4 : TOM,.37f,.35f);
    if (s->accent==ERROR_PHASE) {
        unsigned a=s->style ? IRON+2 : TOM+2;
        hit(s,a,.34f,.3f);
        note(s,a+1,.28f,-.3f,s->step,0);
    }
    s->accent=0;
    if (s->style) press(s,bar,j,chance); else night(s,bar,j,chance);
    s->row++;
    s->until=s->step;
}

static short bus(float x) {
    /* Keep ordinary mixtures linear. A unity-slope knee at 80% catches
       rare coincident attacks, leaving 7% headroom for reconstruction. */
    float y=x*16000.f, a=y<0.f ? -y : y;
    const float knee=32768.f*.8f, room=32768.f*.13f;
    if (a>knee) {
        float excess=a-knee;
        a=knee+excess/(1.f+excess/room);
        y=y<0.f ? -a : a;
    }
    return (short)y;
}

void score_render(void *state, short *out, unsigned frames) {
    Song *s=(Song *)state;
    for (;frames;frames--,out+=2) {
        float l=0.f,r=0.f,master;
        unsigned i=0;
        if (!s->playing) {
            memset(out,0,(size_t)frames*2*sizeof(short));
            return;
        }
        if (!s->until && !s->ending && !s->fade) tick(s);
        if (s->until) s->until--;
        /* The kick moves a target, never the gain of a sounding note
           in one sample. 10% to 90% takes about 3 ms at 48 kHz. */
        s->duck_applied+=(s->duck-s->duck_applied)*.015f;
        while (i<s->used) {
            Voice *v=s->notes+i;
            int index=v->index++;
            if (index>=0) {
                const Patch *p=v->patch;
                const short *x=p->pcm+(unsigned)index*p->channels;
                float level=1.f-s->duck_applied*v->duck;
                unsigned left=v->count-(unsigned)index;
                if (left<v->release) level*=(float)left/(float)v->release;
                l+=x[0]*v->left*level;
                r+=x[p->channels-1]*v->right*level;
                if (left==1) { *v=s->notes[--s->used]; continue; }
            }
            i++;
        }
        if (s->pump) s->pump--;
        else if (s->duck>.00001f) s->duck*=s->style ? .999743f : .999835f;
        if (s->fade) s->level*=((float)s->fade-1.f)/(float)s->fade;
        else if (s->ending && s->ending<RATE*2) s->level*=((float)s->ending-1.f)/(float)s->ending;
        else if (s->level<1.f) {
            s->level+=1.f/360.f;
            if (s->level>1.f) s->level=1.f;
        }
        master=s->level*(s->style ? .92f : 1.1f);
        out[0]=bus(l*master);
        out[1]=bus(r*master);
        if ((s->fade && !--s->fade) || (s->ending && !--s->ending)) {
            s->used=s->playing=0;
            s->level=0;
        }
    }
}
