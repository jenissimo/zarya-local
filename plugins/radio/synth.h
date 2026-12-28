/* Voices and effects of the live radio engine. Everything is computed from
   oscillators and noise. No samples, allocations, locks or I/O here. Work is
   always done in blocks of Q frames, so the sound cannot depend on the size
   of the device buffer. */
#ifndef ZARYA_LIVE_SYNTH_H
#define ZARYA_LIVE_SYNTH_H
#include <math.h>
#include <stdint.h>
#include <string.h>

enum { RATE=48000, Q=32, NOTES=72, HITS=32 };
#define TAU 6.2831853f
#define BLOCK_S ((float)Q/(float)RATE)
typedef float Block[Q];

static float clampf(float x,float lo,float hi) { return x<lo ? lo : x>hi ? hi : x; }
static float soft(float x) {
    x=clampf(x,-3.f,3.f);
    return x*(27.f+x*x)/(27.f+9.f*x*x);
}
/* Argument in cycles. The ninth-order series is exact to about -105 dB. */
static float sine(float x) {
    float y;
    x-=(float)(int)(x+(x<0.f ? -.5f : .5f));
    if (x>.25f) x=.5f-x; else if (x<-.25f) x=-.5f-x;
    y=x*x;
    return x*(6.2831853f+y*(-41.341702f+y*(81.605249f+y*(-76.705859f+y*42.058694f))));
}
static uint32_t roll(uint32_t *s) {
    uint32_t x=*s;
    x^=x<<13; x^=x>>17; x^=x<<5;
    return *s=x;
}
static float unit(uint32_t *s) { return (float)(roll(s)>>8)*(1.f/16777216.f); }
static float white(uint32_t *s) { return (float)(int32_t)roll(s)*(1.f/2147483648.f); }
static float hertz(float note) { return 440.f*exp2f((note-69.f)*(1.f/12.f)); }
/* Per-sample multiplier of an exponential with the given time constant. */
static float fall(float seconds) { return seconds>0.f ? expf(-1.f/(seconds*RATE)) : 0.f; }

/* Two-sample polynomial correction of a saw reset. */
static float blep(float t,float dt) {
    if (t<dt) { t/=dt; return t+t-t*t-1.f; }
    if (t>1.f-dt) { t=(t-1.f)/dt; return t*t+t+t+1.f; }
    return 0.f;
}

/* Trapezoidal state-variable filter. k is damping, 1/Q. */
typedef struct { float a,b,c,k; } Cut;
static Cut cutoff(float hz,float k) {
    Cut f;
    float g=tanf(TAU*.5f*clampf(hz,14.f,20000.f)/RATE);
    f.a=1.f/(1.f+g*(g+k)); f.b=g*f.a; f.c=g*f.b; f.k=k;
    return f;
}
static float low(float *z,float x,const Cut *f,float *band) {
    float v3=x-z[1], v1=f->a*z[0]+f->b*v3, v2=z[1]+f->b*z[0]+f->c*v3;
    z[0]=2.f*v1-z[0]; z[1]=2.f*v2-z[1];
    *band=v1;
    return v2;
}
static float lowpass(float *z,float x,const Cut *f) { float b; return low(z,x,f,&b); }
static float highpass(float *z,float x,const Cut *f) {
    float b,l=low(z,x,f,&b);
    return x-f->k*b-l;
}

/* ---- pitched voices --------------------------------------------------- */

enum { SAWS, PULSE, FM, ORGAN, TRI, CHIP, POWER };
enum { LP2, LP4, BP, HP2 };

typedef struct {
    unsigned char osc, n, mode, low; /* low: bass bus, always centred */
    float ref;                       /* note used to level the patch */
    float det, wide;                 /* cents, 0..1 */
    float pw, sub, air;
    float ratio, index, mdec, floor; /* modulator, its decay and rest level */
    float ratio2, amp2, dec2;        /* a second partial, e.g. a tine */
    float cut, q, fe, fa, fd, key;   /* Hz, damping, octaves, s, s, 0..1 */
    float a, d, s, r;
    float drive, post, vib, pe, pt, wob; /* wob: octaves of swept filter */
    float rev, dly, cho;
} Patch;

typedef struct {
    const Patch *p;
    int delay, gate, stage, age, arp[3], fresh;
    float note, slide, penv, env, fenv, menv, env2;
    float ka, kd, kr, kf, km, k2, kp;
    float ph[7], ratio[7], left[7], right[7], mod, mod2, wob, slow, vibe;
    float z[8], level, pl, pr, rate, depth, bright, send;
    Cut f;
    uint32_t rng;
} Note;

/* Mix buses for one block: drums, bass, music and three sends. */
typedef struct { Block dl,dr,bl,br,ml,mr,rl,rr,el,er,cl,cr; } Mix;

static void note_start(Note *v,const Patch *p,float note,float level,float pan,
                       int delay,int gate,uint32_t seed) {
    static const float spot[7]={0.f,-1.f,1.f,-.61f,.64f,-.29f,.26f};
    static const float side[7]={0.f,.92f,-.92f,-.63f,.63f,.84f,-.84f};
    int k,n=p->n ? p->n : 1;
    float norm=1.f/sqrtf((float)n);
    memset(v,0,sizeof(*v));
    v->p=p;
    v->rng=seed|1u;
    v->delay=delay<0 ? 0 : delay;
    v->gate=gate<1 ? 1 : gate;
    v->note=note;
    v->fresh=1;
    v->level=level;
    v->send=1.f;
    v->depth=p->wob;
    v->penv=v->menv=v->env2=1.f;
    v->fenv=p->fa>0.f ? 0.f : 1.f;
    v->ka=1.f/((p->a>.0008f ? p->a : .0008f)*RATE);
    v->kd=1.f-fall(p->d>0.f ? p->d : 1.f);
    v->kr=fall(p->r>.004f ? p->r : .004f);
    v->kf=expf(-BLOCK_S/(p->fd>0.f ? p->fd : .2f));
    v->kp=expf(-BLOCK_S/(p->pt>0.f ? p->pt : .02f));
    v->km=fall(p->mdec>0.f ? p->mdec : .2f);
    v->k2=fall(p->dec2>0.f ? p->dec2 : .1f);
    v->slow=unit(&v->rng);
    for (k=0;k<n;k++) {
        /* An even stack has no centre voice, so it stays balanced. */
        int i=n%2 ? k : k+1;
        float x=n==1 ? 0.f : side[i]*p->wide;
        v->ph[k]=unit(&v->rng);
        v->ratio[k]=n==1 ? 1.f : exp2f(spot[i]*p->det*(1.f/1200.f));
        v->left[k]=norm*sqrtf(1.f-x);
        v->right[k]=norm*sqrtf(1.f+x);
    }
    if (p->osc!=SAWS || n==1) v->ph[0]=0.f;
    if (p->osc==POWER) {
        static const float chord[4]={1.f,1.4983f,2.0041f,.9971f};
        for (k=0;k<4;k++) { v->ratio[k]=chord[k]; v->left[k]=v->right[k]=k==2 ? .3f : .55f; }
    }
    pan=clampf(p->low ? 0.f : pan,-1.f,1.f);
    v->pl=sqrtf(1.f-pan);
    v->pr=sqrtf(1.f+pan);
}

static void note_release(Note *v,float seconds) {
    if (v->delay>=Q) v->level=0.f;
    if (v->gate>1) v->gate=1;
    v->kr=fminf(v->kr,fall(seconds));
}

/* Returns 0 when the voice has died away. */
static int note_run(Note *v,Mix *m,float bright) {
    const Patch *p=v->p;
    Block l,r,e;
    int a=v->delay,i,k,stereo=0,n=p->n ? p->n : 1;
    float env=v->env,semis,inc,hz,x,w,g;
    Cut f,step;
    if (a>=Q) { v->delay-=Q; return v->level>0.f; }
    v->delay=0;
    for (i=0;i<Q;i++) l[i]=r[i]=e[i]=0.f;
    for (i=a;i<Q;i++) {
        if (v->gate>0) {
            v->gate--;
            if (!v->stage) { env+=v->ka; if (env>=1.f) { env=1.f; v->stage=1; } }
            else env+=(p->s-env)*v->kd;
        } else env*=v->kr;
        e[i]=env;
    }
    v->env=env;

    /* Control rate: 1.5 kHz for pitch, filter and modulation. */
    v->age++;
    v->vibe+=5.3f*BLOCK_S; if (v->vibe>=1.f) v->vibe-=1.f;
    v->slow+=.13f*BLOCK_S; if (v->slow>=1.f) v->slow-=1.f;
    v->wob+=v->rate*BLOCK_S; if (v->wob>=1.f) v->wob-=1.f;
    v->slide*=.978f;
    semis=v->note+v->slide+p->pe*v->penv;
    if (p->vib>0.f) semis+=p->vib*clampf(((float)v->age*BLOCK_S-.16f)*3.f,0.f,1.f)*sine(v->vibe);
    if (v->arp[1] || v->arp[2]) semis+=(float)v->arp[(v->age/25)%3];
    v->penv*=v->kp;
    inc=hertz(semis)/RATE;
    if (inc>.45f) inc=.45f;
    w=v->depth>0.f ? .5f-.5f*sine(v->wob+.25f) : 0.f;

    switch (p->osc) {
    case SAWS: case POWER:
        if (p->osc==POWER) n=4;
        for (k=0;k<n;k++) {
            float t=v->ph[k],dt=inc*v->ratio[k],gl=v->left[k],gr=v->right[k];
            for (i=a;i<Q;i++) {
                t+=dt; if (t>=1.f) t-=1.f;
                x=2.f*t-1.f-blep(t,dt);
                l[i]+=x*gl; r[i]+=x*gr;
            }
            v->ph[k]=t;
        }
        stereo=n>1 && p->wide>0.f;
        break;
    case PULSE: case CHIP:
        for (k=0;k<n;k++) {
            float t=v->ph[k],dt=inc*v->ratio[k],gl=v->left[k],gr=v->right[k],u;
            float duty=p->osc==CHIP ? p->pw : clampf(p->pw+.16f*sine(v->slow*3.f),.06f,.94f);
            for (i=a;i<Q;i++) {
                t+=dt; if (t>=1.f) t-=1.f;
                u=t+duty; if (u>=1.f) u-=1.f;
                x=(2.f*t-blep(t,dt))-(2.f*u-blep(u,dt));
                l[i]+=x*gl; r[i]+=x*gr;
            }
            v->ph[k]=t;
        }
        stereo=n>1 && p->wide>0.f;
        break;
    case TRI: {
        float t=v->ph[0];
        for (i=a;i<Q;i++) {
            t+=inc; if (t>=1.f) t-=1.f;
            x=t<.5f ? 4.f*t-1.f : 3.f-4.f*t;
            /* A stepped triangle, as on early sound chips. */
            if (p->n==4) x=(float)(int)(x*7.5f+8.f)*(1.f/7.5f)-1.f;
            l[i]=x;
        }
        v->ph[0]=t;
        break;
    }
    case ORGAN: {
        float t=v->ph[0];
        for (i=a;i<Q;i++) {
            t+=inc; if (t>=2.f) t-=2.f;
            l[i]=.52f*sine(t)+.46f*sine(t*2.f)+.31f*sine(t*3.f)*p->ratio2+
                 .23f*sine(t*4.f)*p->amp2+.30f*sine(t*.5f)+.1f*sine(t*6.f)*p->amp2*v->env2;
            v->env2*=v->k2;
        }
        v->ph[0]=t;
        break;
    }
    default: {
        float t=v->ph[0],m1=v->mod,m2=v->mod2,me=v->menv,e2=v->env2;
        float d1=inc*p->ratio,d2=inc*p->ratio2,deep=p->index*(v->depth>0.f ? .15f+w : 1.f);
        for (i=a;i<Q;i++) {
            t+=inc; if (t>=1.f) t-=1.f;
            m1+=d1; if (m1>=1.f) m1-=(float)(int)m1;
            m2+=d2; if (m2>=1.f) m2-=(float)(int)m2;
            x=sine(t+(1.f/TAU)*deep*(p->floor+(1.f-p->floor)*me)*sine(m1));
            if (p->amp2>0.f) x+=p->amp2*e2*sine(m2);
            l[i]=x;
            me*=v->km; e2*=v->k2;
        }
        v->ph[0]=t; v->mod=m1; v->mod2=m2; v->menv=me; v->env2=e2;
    }}
    if (p->sub>0.f) {
        float t=v->mod2,dt=inc*(p->low ? 1.f : .5f);
        for (i=a;i<Q;i++) {
            t+=dt; if (t>=1.f) t-=1.f;
            x=p->sub*sine(t);
            l[i]+=x; r[i]+=x;
        }
        v->mod2=t;
    }
    if (p->air>0.f) for (i=a;i<Q;i++) {
        x=p->air*white(&v->rng);
        l[i]+=x; r[i]+=x;
    }

    /* Filter. Coefficients are interpolated to avoid steps in fast sweeps. */
    if (p->fa>0.f && v->stage>=0 && v->fenv<1.f && (float)v->age*BLOCK_S<p->fa*1.2f)
        v->fenv=fminf(1.f,v->fenv+BLOCK_S/p->fa);
    else v->fenv*=v->kf;
    hz=p->cut*exp2f(p->fe*v->fenv+p->key*(v->note-60.f)*(1.f/12.f)+bright+v->bright+
                    v->depth*w+.22f*sine(v->slow));
    f=cutoff(hz,p->q>0.f ? p->q : 1.2f);
    if (v->fresh) { v->f=f; v->fresh=0; }
    step.a=(f.a-v->f.a)*(1.f/Q); step.b=(f.b-v->f.b)*(1.f/Q); step.c=(f.c-v->f.c)*(1.f/Q);
    v->f.k=f.k;
    g=v->level;
    for (k=0;k<=stereo;k++) {
        float *buf=k ? r : l,*z=v->z+4*k;
        Cut now=v->f;
        for (i=a;i<Q;i++) {
            float band;
            now.a+=step.a; now.b+=step.b; now.c+=step.c;
            x=buf[i];
            if (p->osc==POWER) x*=e[i];
            if (p->drive>0.f) x=soft(x*p->drive);
            if (p->mode==LP2) x=lowpass(z,x,&now);
            else if (p->mode==LP4) x=lowpass(z+2,lowpass(z,x,&now),&now);
            else {
                float lo=low(z,x,&now,&band);
                x=p->mode==BP ? band*now.k : x-now.k*band-lo;
            }
            if (p->post>0.f) x=soft(x*p->post);
            buf[i]=x*g*(p->osc==POWER ? fminf(1.f,e[i]*9.f) : e[i]);
        }
    }
    v->f=f;
    {
        const float *right=stereo ? r : l;
        float *ol=p->low ? m->bl : m->ml,*or=p->low ? m->br : m->mr;
        float rev=p->rev*v->send,dly=p->dly*v->send,cho=p->cho;
        for (i=a;i<Q;i++) {
            float x0=l[i]*v->pl,x1=right[i]*v->pr;
            ol[i]+=x0; or[i]+=x1;
            m->rl[i]+=x0*rev; m->rr[i]+=x1*rev;
            m->el[i]+=x0*dly; m->er[i]+=x1*dly;
            m->cl[i]+=x0*cho; m->cr[i]+=x1*cho;
        }
    }
    return v->gate>0 ? v->stage==0 || p->s>.0005f || env>.0002f : env>.0002f;
}

/* ---- drums ------------------------------------------------------------- */

/* One model covers skins, noise and metal. Zero levels cost nothing. */
typedef struct {
    float f, s1, t1, s2, t2, body, bd;     /* swept sine: ratios and times */
    float h2, r2, d2;                      /* second mode */
    float ns, nf, nk, nd, na;              /* noise: level, Hz, damping, decay, attack */
    unsigned char mode, bursts;
    float ml, mf, mh, md;                  /* metal: level, Hz, high-pass, decay */
    float click, drive, wide, rev, dly;
} Drum;

typedef struct {
    const Drum *d;
    int delay, age, left;
    float t, u, sweep1, sweep2, eb, e2, en, em, ec, tune, bend, nf, attack;
    float k1, k2, kb, kh, kn, kq, km;
    float zl[2], zr[2], zm[4], met[6], pl, pr, level, send, echo, choke;
    uint32_t rng;
} Hit;

static void hit_start(Hit *v,const Drum *d,float level,float pan,int delay,float tune,uint32_t seed) {
    int k;
    memset(v,0,sizeof(*v));
    v->d=d;
    v->rng=seed|1u;
    v->delay=delay<0 ? 0 : delay;
    v->level=level;
    v->tune=tune;
    v->sweep1=d->s1; v->sweep2=d->s2;
    v->eb=v->e2=v->en=v->em=v->ec=1.f;
    v->k1=fall(d->t1); v->k2=fall(d->t2);
    v->kb=fall(d->bd); v->kh=fall(d->d2);
    v->kn=fall(d->nd); v->kq=fall(.0065f);
    v->km=fall(d->md);
    v->nf=d->nf;
    v->attack=d->na;
    v->send=v->echo=1.f;
    v->choke=1.f;
    v->t=d->s1>0.f ? 0.f : .08f;
    for (k=0;k<6;k++) v->met[k]=unit(&v->rng);
    pan=clampf(pan,-1.f,1.f);
    v->pl=sqrtf(1.f-pan); v->pr=sqrtf(1.f+pan);
    v->left=RATE*8;
}

static int hit_run(Hit *v,Mix *m) {
    static const float ring[6]={1.f,1.4826f,1.8003f,2.5461f,2.6303f,3.8967f};
    const Drum *d=v->d;
    const float tiny=.00016f;
    int i,k,a=v->delay,burst=(int)(.0105f*RATE);
    float base=d->f*v->tune/RATE,rise=v->attack>0.f ? 1.f/(v->attack*RATE) : 1.f;
    float rev=d->rev*v->send,dly=d->dly*v->echo;
    Cut fn=cutoff(v->nf,d->nk>0.f ? d->nk : 1.f),fm=cutoff(d->mh,1.f);
    if (a>=Q) { v->delay-=Q; return 1; }
    v->delay=0;
    for (i=a;i<Q;i++) {
        float x=0.f,l,r;
        if (d->body>0.f && v->eb>tiny) {
            float w=base*(1.f+v->sweep1+v->sweep2);
            v->t+=w; if (v->t>=1.f) v->t-=1.f;
            x=d->body*v->eb*sine(v->t);
            if (d->h2>0.f) {
                v->u+=w*d->r2; if (v->u>=1.f) v->u-=1.f;
                x+=d->h2*v->e2*sine(v->u);
                v->e2*=v->kh;
            }
            v->sweep1*=v->k1; v->sweep2*=v->k2; v->eb*=v->kb;
        }
        if (d->click>0.f) { x+=d->click*v->ec*white(&v->rng); v->ec*=.985f; }
        l=r=x;
        if (d->ns>0.f && v->en>tiny) {
            float up=v->attack>0.f ? fminf(1.f,(float)v->age*rise) : 1.f;
            float g=d->ns*v->en*up*up,nl=white(&v->rng),nr,b,s;
            nr=d->wide>0.f ? nl+d->wide*(white(&v->rng)-nl) : nl;
            if (d->mode==HP2) { l+=g*highpass(v->zl,nl,&fn); r+=g*highpass(v->zr,nr,&fn); }
            else if (d->mode==LP2) { l+=g*lowpass(v->zl,nl,&fn); r+=g*lowpass(v->zr,nr,&fn); }
            else {
                s=low(v->zl,nl,&fn,&b); l+=g*(b*fn.k*1.6f+.1f*s);
                s=low(v->zr,nr,&fn,&b); r+=g*(b*fn.k*1.6f+.1f*s);
            }
            /* Several hands never land together. */
            if (d->bursts && v->age<d->bursts*burst) {
                v->en*=v->kq;
                if ((v->age+1)%burst==0) v->en=1.f;
            } else if (v->attack<=0.f || (float)v->age*rise>=1.f) v->en*=v->kn;
        }
        if (d->ml>0.f && v->em>tiny) {
            float s=0.f;
            for (k=0;k<6;k++) {
                v->met[k]+=d->mf*v->tune*ring[k]/RATE;
                if (v->met[k]>=1.f) v->met[k]-=1.f;
                s+=v->met[k]<.5f ? .3f : -.3f;
            }
            s=highpass(v->zm+2,highpass(v->zm,s,&fm),&fm)*d->ml*v->em;
            l+=s; r+=s;
            v->em*=v->km;
        }
        if (d->drive>0.f) { l=soft(l*d->drive); r=soft(r*d->drive); }
        v->age++;
        l*=v->level*v->pl; r*=v->level*v->pr;
        m->dl[i]+=l; m->dr[i]+=r;
        m->rl[i]+=l*rev; m->rr[i]+=r*rev;
        m->el[i]+=l*dly; m->er[i]+=r*dly;
        v->level*=v->choke;
    }
    v->nf=clampf(v->nf*(1.f+v->bend*BLOCK_S),30.f,17000.f);
    v->left-=Q-a;
    if (v->left<=0 || v->level<.00005f) return 0;
    return (d->body>0.f && v->eb>tiny) || (d->ns>0.f && v->en>tiny) ||
           (d->ml>0.f && v->em>tiny);
}

/* ---- effects ------------------------------------------------------------ */

/* Eight-line feedback delay network with a Hadamard matrix. */
typedef struct {
    float line[8][8192], ap[4][1024], damp[8], dc[8], gain[8], hf, phase;
    unsigned w;
} Hall;

static const int hall_length[8]={1789,2003,2339,2567,2819,3001,3271,3499};
static void hall_set(Hall *h,float seconds,float hf) {
    int k;
    for (k=0;k<8;k++) h->gain[k]=powf(10.f,-3.f*(float)hall_length[k]/(seconds*RATE));
    h->hf=hf;
}
static float diffuse(float *buf,unsigned w,unsigned n,float x) {
    float d=buf[(w-n)&1023],y=d-.62f*x;
    buf[w&1023]=x+.62f*y;
    return y;
}
static void hall_run(Hall *h,const float *il,const float *ir,float *ol,float *or) {
    int i,k,n;
    for (i=0;i<Q;i++) {
        float x[8],l,r,shift;
        unsigned w=h->w++;
        l=diffuse(h->ap[1],w,347,diffuse(h->ap[0],w,229,il[i]));
        r=diffuse(h->ap[3],w,419,diffuse(h->ap[2],w,173,ir[i]));
        h->phase+=.61f/RATE; if (h->phase>=1.f) h->phase-=1.f;
        shift=9.f+8.f*sine(h->phase);
        for (k=0;k<8;k++) {
            unsigned at=w-(unsigned)hall_length[k];
            float y;
            if (k==2 || k==5) {
                float s=k==2 ? shift : 18.f-shift;
                int whole=(int)s;
                float frac=s-(float)whole;
                y=h->line[k][(at+(unsigned)whole)&8191]*(1.f-frac)+
                  h->line[k][(at+(unsigned)whole+1u)&8191]*frac;
            } else y=h->line[k][at&8191];
            h->damp[k]+=(y-h->damp[k])*h->hf;
            h->dc[k]+=(h->damp[k]-h->dc[k])*.016f;
            x[k]=(h->damp[k]-h->dc[k])*h->gain[k];
        }
        ol[i]=.42f*(x[0]-x[2]+x[4]-x[6]);
        or[i]=.42f*(x[1]-x[3]+x[5]-x[7]);
        for (n=1;n<8;n*=2) for (k=0;k<8;k++) if (!(k&n)) {
            float p=x[k],q=x[k+n];
            x[k]=p+q; x[k+n]=p-q;
        }
        for (k=0;k<8;k++) h->line[k][w&8191]=x[k]*.35355339f+(k%2 ? r : l)*.5f;
    }
}

enum { TAPE=1<<17 };
typedef struct {
    float l[TAPE], r[TAPE], time, goal, back, fl, fr, gl, gr;
    unsigned w;
} Echo;
static float tape(const float *b,unsigned w,float back) {
    int whole=(int)back;
    float frac=back-(float)whole;
    return b[(w-(unsigned)whole)&(TAPE-1)]*(1.f-frac)+b[(w-(unsigned)whole-1u)&(TAPE-1)]*frac;
}
static void echo_run(Echo *e,const float *il,const float *ir,float *ol,float *or) {
    int i;
    for (i=0;i<Q;i++) {
        float x=.5f*(il[i]+ir[i]),side=.5f*(il[i]-ir[i]),l,r;
        /* Tempo changes bend the tape instead of cutting it. */
        e->time+=(e->goal-e->time)*.00012f;
        l=tape(e->l,e->w,e->time); r=tape(e->r,e->w,e->time);
        e->fl+=(l-e->fl)*.34f; e->fr+=(r-e->fr)*.34f;
        e->gl+=(e->fl-e->gl)*.028f; e->gr+=(e->fr-e->gr)*.028f;
        ol[i]=l=e->fl-e->gl; or[i]=r=e->fr-e->gr;
        e->l[e->w&(TAPE-1)]=soft(x+side*.4f+r*e->back);
        e->r[e->w&(TAPE-1)]=soft(-side*.4f+l*(.35f+.65f*e->back));
        e->w++;
    }
}

typedef struct { float l[4096], r[4096], a, b, hl, hr; unsigned w; } Chorus;
static float wobble(const float *b,unsigned w,float back) {
    int whole=(int)back;
    float frac=back-(float)whole;
    return b[(w-(unsigned)whole)&4095]*(1.f-frac)+b[(w-(unsigned)whole-1u)&4095]*frac;
}
static void chorus_run(Chorus *c,const float *il,const float *ir,float *ol,float *or) {
    int i;
    for (i=0;i<Q;i++) {
        c->hl+=(il[i]-c->hl)*.026f; c->hr+=(ir[i]-c->hr)*.026f;
        c->l[c->w&4095]=il[i]-c->hl; c->r[c->w&4095]=ir[i]-c->hr;
        c->a+=.37f/RATE; if (c->a>=1.f) c->a-=1.f;
        c->b+=.59f/RATE; if (c->b>=1.f) c->b-=1.f;
        ol[i]+=.72f*wobble(c->l,c->w,560.f+150.f*sine(c->a))+.45f*wobble(c->r,c->w,910.f+120.f*sine(c->b));
        or[i]+=.72f*wobble(c->r,c->w,640.f-150.f*sine(c->a+.21f))+.45f*wobble(c->l,c->w,840.f-120.f*sine(c->b+.3f));
        c->w++;
    }
}

/* Worn tape: slow wow, faster flutter, band limit and surface noise. */
typedef struct { float l[4096], r[4096], wow, flutter, pop, zl[2], zr[2], hiss; unsigned w; uint32_t rng; } Worn;
static void worn_run(Worn *t,float *l,float *r,float amount,const Cut *f) {
    int i;
    for (i=0;i<Q;i++) {
        float back,n;
        t->l[t->w&4095]=l[i]; t->r[t->w&4095]=r[i];
        t->wow+=.47f/RATE; if (t->wow>=1.f) t->wow-=1.f;
        t->flutter+=6.1f/RATE; if (t->flutter>=1.f) t->flutter-=1.f;
        back=420.f+amount*(120.f*sine(t->wow)+4.5f*sine(t->flutter));
        l[i]=lowpass(t->zl,wobble(t->l,t->w,back),f);
        r[i]=lowpass(t->zr,wobble(t->r,t->w,back+3.f),f);
        t->w++;
        if (unit(&t->rng)<.00016f) t->pop=(.3f+unit(&t->rng))*.055f*(roll(&t->rng)&1 ? 1.f : -1.f);
        t->pop*=.86f;
        t->hiss+=(white(&t->rng)-t->hiss)*.25f;
        n=amount*(t->pop+.0032f*t->hiss);
        l[i]+=n; r[i]+=n*.8f;
    }
}

/* Look-ahead limiter. It also watches the wave halfway between samples, where a
   converter can overshoot. Every gain in the window already covers the peak it
   protects, so averaging them cannot let the peak through. */
enum { AHEAD=6 };
typedef struct { Block l[AHEAD], r[AHEAD]; float peak[AHEAD], gain[AHEAD], past[2][7], hold, last; int at; } Limiter;
static void limiter_init(Limiter *m) {
    int i;
    memset(m,0,sizeof(*m));
    for (i=0;i<AHEAD;i++) m->gain[i]=1.f;
    m->hold=m->last=1.f;
}
static float crest(float *past,const float *x) {
    float s[Q+7],peak=0.f;
    int i;
    memcpy(s,past,7*sizeof(float)); memcpy(s+7,x,Q*sizeof(float)); memcpy(past,x+Q-7,7*sizeof(float));
    for (i=0;i<Q;i++) {
        const float *p=s+i;
        /* Lanczos, four samples on each side. */
        float mid=fabsf(.6204f*(p[3]+p[4])-.1664f*(p[2]+p[5])+.0599f*(p[1]+p[6])-.0127f*(p[0]+p[7])),now=fabsf(p[7]);
        if (now>peak) peak=now;
        if (mid>peak) peak=mid;
    }
    return peak;
}
static void limiter_run(Limiter *m,const float *il,const float *ir,float *ol,float *or,float ceiling) {
    int i,at=m->at,oldest=(at+1)%AHEAD;
    float peak=fmaxf(crest(m->past[0],il),crest(m->past[1],ir)),need,mean=0.f;
    memcpy(m->l[at],il,sizeof(Block)); memcpy(m->r[at],ir,sizeof(Block));
    m->peak[at]=peak;
    for (i=0;i<AHEAD;i++) if (m->peak[i]>peak) peak=m->peak[i];
    need=peak>ceiling ? ceiling/peak : 1.f;
    m->hold=need<m->hold ? need : m->hold+(need-m->hold)*.0085f;
    m->gain[at]=m->hold;
    /* The four newest windows all contain the block that leaves next. */
    for (i=0;i<4;i++) mean+=m->gain[(at+AHEAD-i)%AHEAD]*.25f;
    for (i=0;i<Q;i++) {
        float g=m->last+(mean-m->last)*((float)(i+1)*(1.f/Q));
        ol[i]=clampf(m->l[oldest][i]*g,-.985f,.985f);
        or[i]=clampf(m->r[oldest][i]*g,-.985f,.985f);
    }
    m->last=mean;
    m->at=oldest;
}
#endif
