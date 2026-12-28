/* Sounds, harmony and rhythm of every radio style. Data only. All patterns are
   original and one bar long: sixteen sixteenths.
   Drums:  X accent, x hit, o soft, ? ghost (more likely in a busy stream),
           : two thirty-seconds, . rest.
   Bass:   r root, o octave, f fifth, t third, s seventh, u fifth below,
           a approach to the next root, - hold. A capital letter is an accent.
   Chords: X x o as for drums, - hold. */
#ifndef ZARYA_LIVE_STYLES_H
#define ZARYA_LIVE_STYLES_H
#include "synth.h"

enum {
    PAD_WARM, PAD_SILK, PAD_GLASS, STRINGS, SPICCATO, HORNS, BRASS, CHOIR,
    SUPER, SUPER_LEAD, PLUCK, ARP, NEON_LEAD, NEON_BASS, ACID, DARK_STAB,
    RUMBLE, ORGAN_BASS, TINES, DUSTY_TINES, ORGAN_STAB, HOUSE_PIANO, SUB,
    REESE, BELL, VIBES, WOBBLE, GROWL, CHIP_LEAD, CHIP_ARP, CHIP_BASS,
    COWBELL, B808, UPRIGHT, ROUND_BASS, MUTED_HORN, CLAV, SLAP, DISCO_BASS,
    DUB_BASS, SKANK, MELODICA, CHUG, OPEN_GUITAR, LEAD_GUITAR, GRIT_BASS,
    BREATH, PATCHES
};

static const Patch patches[PATCHES]={
[PAD_WARM]={.osc=SAWS,.n=5,.ref=60,.det=13,.wide=.8f,.cut=620,.q=1.2f,.fe=1.4f,.fa=.5f,.fd=2.4f,.key=.35f,
    .a=.2f,.d=2,.s=.82f,.r=.7f,.rev=.3f,.cho=.5f},
[PAD_SILK]={.osc=SAWS,.n=6,.ref=62,.det=11,.wide=.95f,.cut=1350,.q=1.3f,.fe=.7f,.fa=.4f,.fd=1.6f,.key=.3f,
    .a=.14f,.d=1.5f,.s=.8f,.r=.5f,.rev=.34f,.cho=.35f},
[PAD_GLASS]={.osc=FM,.ref=64,.ratio=2.002f,.index=1.5f,.mdec=2.6f,.floor=.35f,.ratio2=3.004f,.amp2=.16f,.dec2=2.4f,
    .cut=2600,.key=.2f,.a=.7f,.d=3,.s=.75f,.r=1.6f,.rev=.55f,.dly=.12f,.cho=.6f},
[STRINGS]={.osc=SAWS,.n=7,.ref=67,.det=16,.wide=.9f,.cut=2300,.q=1.3f,.fe=.6f,.fa=.16f,.fd=1.2f,.key=.4f,
    .a=.075f,.d=1,.s=.85f,.r=.32f,.vib=.07f,.rev=.42f,.cho=.15f},
[SPICCATO]={.osc=SAWS,.n=5,.ref=62,.det=12,.wide=.7f,.cut=1300,.q=1.1f,.fe=1.9f,.fd=.09f,.key=.5f,
    .a=.005f,.d=.15f,.s=.03f,.r=.09f,.rev=.32f},
[HORNS]={.osc=SAWS,.n=4,.ref=55,.det=8,.wide=.5f,.cut=430,.q=1.05f,.fe=2.2f,.fa=.08f,.fd=.8f,.key=.5f,
    .a=.045f,.d=.7f,.s=.8f,.r=.22f,.rev=.42f},
[BRASS]={.osc=SAWS,.n=4,.ref=64,.det=11,.wide=.7f,.cut=760,.q=.95f,.fe=2.5f,.fa=.02f,.fd=.24f,.key=.4f,
    .a=.008f,.d=.28f,.s=.62f,.r=.09f,.post=1.2f,.rev=.2f,.dly=.08f},
[CHOIR]={.osc=SAWS,.n=6,.ref=64,.det=18,.wide=.9f,.air=.12f,.cut=880,.q=.42f,.key=.12f,
    .a=.26f,.d=2,.s=.9f,.r=.6f,.vib=.1f,.rev=.6f,.cho=.4f},
[SUPER]={.osc=SAWS,.n=7,.ref=64,.det=27,.wide=1,.cut=2300,.q=1.15f,.fe=1.7f,.fd=.4f,.key=.4f,
    .a=.004f,.d=.5f,.s=.75f,.r=.18f,.rev=.32f,.dly=.12f},
[SUPER_LEAD]={.osc=SAWS,.n=7,.ref=74,.det=22,.wide=.85f,.cut=3900,.q=1.1f,.fe=.9f,.fd=.5f,.key=.4f,
    .a=.005f,.d=.6f,.s=.8f,.r=.2f,.vib=.1f,.rev=.34f,.dly=.34f},
[PLUCK]={.osc=SAWS,.n=3,.ref=72,.det=10,.wide=.6f,.mode=LP4,.cut=520,.q=.8f,.fe=3.5f,.fd=.12f,.key=.5f,
    .a=.002f,.d=.2f,.s=.02f,.r=.1f,.rev=.24f,.dly=.36f},
[ARP]={.osc=PULSE,.ref=72,.pw=.42f,.mode=LP4,.cut=720,.q=.7f,.fe=2.7f,.fd=.14f,.key=.5f,
    .a=.002f,.d=.2f,.s=.12f,.r=.07f,.rev=.16f,.dly=.3f,.cho=.25f},
[NEON_LEAD]={.osc=SAWS,.n=3,.ref=74,.det=8,.wide=.35f,.cut=1900,.q=.85f,.fe=1.1f,.fd=.35f,.key=.4f,
    .a=.012f,.d=.5f,.s=.78f,.r=.16f,.vib=.22f,.rev=.3f,.dly=.32f},
[NEON_BASS]={.osc=SAWS,.n=2,.low=1,.ref=36,.det=7,.sub=.55f,.mode=LP4,.cut=190,.q=.75f,.fe=3.2f,.fd=.14f,.key=.3f,
    .a=.003f,.d=.3f,.s=.55f,.r=.035f,.post=1.6f},
[ACID]={.osc=SAWS,.ref=48,.mode=LP4,.cut=260,.q=.15f,.fe=3.1f,.fd=.15f,.key=.25f,
    .a=.002f,.d=.3f,.s=.5f,.r=.03f,.post=2.8f,.rev=.07f,.dly=.14f},
[DARK_STAB]={.osc=SAWS,.n=4,.ref=58,.det=9,.wide=.8f,.cut=600,.q=.5f,.fe=2.3f,.fd=.12f,.key=.3f,
    .a=.002f,.d=.15f,.s=.01f,.r=.12f,.drive=1.4f,.rev=.34f,.dly=.5f},
[RUMBLE]={.osc=FM,.low=1,.ref=34,.ratio=1,.index=1.2f,.mdec=.08f,.floor=.5f,.mode=LP4,.cut=130,.q=1,
    .a=.014f,.d=.12f,.s=.35f,.r=.045f,.drive=2.2f},
[ORGAN_BASS]={.osc=FM,.low=1,.ref=38,.ratio=2,.index=1.8f,.mdec=.08f,.floor=.3f,.cut=700,.q=1,.fe=1,.fd=.09f,
    .a=.003f,.d=.3f,.s=.6f,.r=.035f,.post=1.5f},
[TINES]={.osc=FM,.ref=64,.ratio=1,.index=1.25f,.mdec=.5f,.floor=.22f,.ratio2=14,.amp2=.13f,.dec2=.045f,
    .cut=3800,.key=.2f,.a=.002f,.d=1.3f,.s=.1f,.r=.17f,.rev=.18f,.dly=.08f,.cho=.45f},
[DUSTY_TINES]={.osc=FM,.ref=62,.ratio=1,.index=1.1f,.mdec=.6f,.floor=.25f,.ratio2=14,.amp2=.08f,.dec2=.04f,
    .cut=1300,.key=.25f,.a=.003f,.d=1.5f,.s=.14f,.r=.22f,.post=1.2f,.rev=.16f,.cho=.5f},
[ORGAN_STAB]={.osc=ORGAN,.ref=62,.ratio2=.8f,.amp2=.7f,.dec2=.05f,.cut=2500,.q=1.1f,
    .a=.003f,.d=.4f,.s=.6f,.r=.05f,.post=1.4f,.rev=.18f,.dly=.16f,.cho=.5f},
[HOUSE_PIANO]={.osc=FM,.ref=64,.ratio=1,.index=2.5f,.mdec=.2f,.floor=.2f,.ratio2=3.01f,.amp2=.3f,.dec2=.16f,
    .cut=4300,.fe=.5f,.fd=.2f,.a=.001f,.d=.7f,.s=0,.r=.12f,.post=1.2f,.rev=.2f,.cho=.2f},
[SUB]={.osc=FM,.low=1,.ref=34,.cut=260,.q=1.3f,.a=.006f,.d=1,.s=.95f,.r=.035f,.post=1.3f},
[REESE]={.osc=SAWS,.n=3,.low=1,.ref=36,.det=27,.sub=1.2f,.mode=LP4,.cut=330,.q=.8f,.fe=1,.fd=.5f,
    .a=.008f,.d=1,.s=.9f,.r=.05f,.drive=1.5f,.post=1.7f,.cho=.3f},
[BELL]={.osc=FM,.ref=80,.ratio=3.5f,.index=1.6f,.mdec=.45f,.floor=.05f,.ratio2=7.13f,.amp2=.12f,.dec2=.1f,
    .cut=8000,.a=.001f,.d=.7f,.s=0,.r=.6f,.rev=.45f,.dly=.42f},
[VIBES]={.osc=FM,.ref=72,.ratio=4,.index=.8f,.mdec=.1f,.floor=.04f,.ratio2=10,.amp2=.06f,.dec2=.025f,
    .cut=4500,.a=.002f,.d=.9f,.s=0,.r=.3f,.rev=.24f,.dly=.1f,.cho=.35f},
[WOBBLE]={.osc=SAWS,.n=3,.ref=41,.det=15,.wide=.45f,.mode=LP4,.cut=120,.q=.36f,.key=.3f,.wob=4.4f,
    .a=.004f,.d=1,.s=1,.r=.025f,.drive=1.7f,.post=3.4f,.rev=.05f},
[GROWL]={.osc=FM,.ref=41,.ratio=1,.index=9,.floor=1,.cut=1300,.q=.4f,.wob=1.6f,
    .a=.004f,.d=1,.s=1,.r=.025f,.post=3.6f,.rev=.08f,.cho=.3f},
[CHIP_LEAD]={.osc=CHIP,.ref=76,.pw=.25f,.cut=11000,.a=.002f,.d=.35f,.s=.68f,.r=.025f,.vib=.2f,.dly=.3f,.rev=.05f},
[CHIP_ARP]={.osc=CHIP,.ref=68,.pw=.5f,.cut=9000,.a=.002f,.d=.2f,.s=.45f,.r=.02f,.dly=.12f,.rev=.04f},
[CHIP_BASS]={.osc=TRI,.n=4,.low=1,.ref=40,.cut=6000,.a=.002f,.d=1,.s=.9f,.r=.012f},
[COWBELL]={.osc=CHIP,.n=2,.ref=74,.pw=.5f,.det=340,.wide=.3f,.mode=BP,.cut=1500,.q=.9f,.key=.7f,
    .a=.001f,.d=.13f,.s=.02f,.r=.1f,.drive=1.8f,.post=2.2f,.rev=.14f,.dly=.16f},
[B808]={.osc=FM,.low=1,.ref=34,.cut=1500,.a=.002f,.d=.9f,.s=.4f,.r=.09f,.pe=13,.pt=.016f,.post=3},
[UPRIGHT]={.osc=FM,.low=1,.ref=38,.ratio=1,.index=1.6f,.mdec=.12f,.floor=.12f,.ratio2=3,.amp2=.12f,.dec2=.035f,
    .cut=620,.q=1.1f,.fe=1.1f,.fd=.07f,.key=.3f,.a=.006f,.d=.45f,.s=.25f,.r=.06f},
[ROUND_BASS]={.osc=TRI,.low=1,.ref=38,.cut=360,.q=1.1f,.fe=.7f,.fd=.1f,.a=.008f,.d=.6f,.s=.6f,.r=.06f,.post=1.3f},
[MUTED_HORN]={.osc=PULSE,.ref=72,.pw=.2f,.air=.05f,.cut=1450,.q=.5f,.fe=.6f,.fa=.05f,.fd=.4f,.key=.5f,
    .a=.018f,.d=.3f,.s=.75f,.r=.06f,.vib=.24f,.rev=.26f,.dly=.08f},
[CLAV]={.osc=PULSE,.ref=66,.pw=.2f,.mode=BP,.cut=1150,.q=.75f,.fe=1.4f,.fd=.05f,.key=.5f,
    .a=.001f,.d=.11f,.s=.05f,.r=.035f,.post=1.6f,.rev=.1f,.dly=.05f,.cho=.2f},
[SLAP]={.osc=SAWS,.low=1,.ref=38,.sub=.6f,.mode=LP4,.cut=270,.q=.55f,.fe=3.9f,.fd=.045f,
    .a=.001f,.d=.3f,.s=.4f,.r=.025f,.post=2},
[DISCO_BASS]={.osc=PULSE,.low=1,.ref=38,.pw=.4f,.sub=.6f,.mode=LP4,.cut=310,.q=.8f,.fe=2.3f,.fd=.08f,
    .a=.002f,.d=.3f,.s=.5f,.r=.03f,.post=1.6f},
[DUB_BASS]={.osc=FM,.low=1,.ref=34,.ratio=2,.index=.5f,.mdec=.3f,.floor=.4f,.cut=230,.q=1.1f,
    .a=.008f,.d=.7f,.s=.75f,.r=.05f,.post=1.7f},
[SKANK]={.osc=PULSE,.n=2,.ref=66,.pw=.36f,.det=6,.wide=.5f,.mode=BP,.cut=1050,.q=.95f,.key=.4f,
    .a=.002f,.d=.065f,.s=.02f,.r=.03f,.post=1.4f,.rev=.3f,.dly=.5f},
[MELODICA]={.osc=PULSE,.ref=72,.pw=.3f,.air=.04f,.cut=1500,.q=.9f,.fa=.04f,.fe=.5f,.fd=1,.key=.4f,
    .a=.03f,.d=.4f,.s=.85f,.r=.07f,.vib=.22f,.rev=.3f,.dly=.5f},
[CHUG]={.osc=POWER,.ref=40,.mode=LP4,.cut=2500,.q=1.1f,.a=.001f,.d=.075f,.s=.02f,.r=.018f,.drive=13,.post=1.2f,.rev=.03f},
[OPEN_GUITAR]={.osc=POWER,.ref=44,.mode=LP4,.cut=3100,.q=1.05f,.a=.001f,.d=1.6f,.s=.6f,.r=.04f,.drive=11,.post=1.2f,.rev=.09f},
[LEAD_GUITAR]={.osc=SAWS,.n=2,.ref=74,.det=4,.mode=LP4,.cut=3300,.q=.8f,.key=.2f,
    .a=.005f,.d=.8f,.s=.9f,.r=.07f,.drive=5,.vib=.28f,.rev=.2f,.dly=.3f},
[GRIT_BASS]={.osc=SAWS,.low=1,.ref=36,.sub=.6f,.cut=620,.q=1,.fe=1.4f,.fd=.05f,
    .a=.001f,.d=.3f,.s=.6f,.r=.02f,.post=2.4f},
[BREATH]={.osc=FM,.ref=74,.ratio=1,.index=.5f,.floor=1,.air=.1f,.cut=2100,.key=.5f,
    .a=.09f,.d=1,.s=.8f,.r=.4f,.vib=.14f,.rev=.5f,.dly=.42f,.cho=.3f},
};

enum {
    KICK_ROUND, KICK_DEEP, KICK_HARD, KICK_TIGHT, KICK_BREAK, KICK_DUST, KICK_FAT, KICK_NEON,
    KICK_FELT, KICK_METAL, KICK_CHIP, TAIKO, SNARE_NEON, SNARE_BREAK, SNARE_BIG,
    SNARE_DUST, SNARE_ROCK, SNARE_CHIP, CLAP, RIM, BRUSH, HAT, HAT_OPEN, HAT_SOFT,
    HAT_CHIP, RIDE, CRASH, SHAKER, TOM, CONGA, ANVIL, RISER, IMPACT, WIND, DRUMS
};

static const Drum drums[DRUMS]={
[KICK_ROUND]={.f=53,.s1=1.1f,.t1=.03f,.s2=3.4f,.t2=.004f,.body=1,.bd=.135f,.click=.22f,.drive=1.7f},
[KICK_DEEP]={.f=50,.s1=.9f,.t1=.034f,.s2=2.2f,.t2=.005f,.body=1,.bd=.155f,.click=.14f,.drive=1.5f},
[KICK_HARD]={.f=51,.s1=1.7f,.t1=.027f,.s2=5,.t2=.0045f,.body=1,.bd=.145f,.h2=.22f,.r2=2.02f,.d2=.05f,.click=.4f,.drive=3.4f},
[KICK_TIGHT]={.f=54,.s1=2.1f,.t1=.022f,.s2=6.5f,.t2=.0035f,.body=1,.bd=.11f,.click=.45f,.drive=2.1f},
[KICK_BREAK]={.f=63,.s1=.8f,.t1=.02f,.s2=3.2f,.t2=.004f,.body=1,.bd=.08f,.h2=.3f,.r2=1.72f,.d2=.045f,.click=.4f,.drive=1.9f},
[KICK_DUST]={.f=59,.s1=.7f,.t1=.026f,.s2=1.4f,.t2=.006f,.body=1,.bd=.1f,.ns=.16f,.nf=700,.nd=.02f,.click=.14f,.drive=1.4f},
[KICK_FAT]={.f=49,.s1=1.9f,.t1=.032f,.s2=5,.t2=.005f,.body=1,.bd=.19f,.click=.35f,.drive=5},
[KICK_NEON]={.f=55,.s1=1,.t1=.024f,.s2=3,.t2=.003f,.body=1,.bd=.1f,.h2=.24f,.r2=1.86f,.d2=.045f,.ns=.2f,.nf=1500,.nd=.006f,.click=.3f,.drive=1.6f},
[KICK_FELT]={.f=61,.s1=.4f,.t1=.03f,.body=1,.bd=.11f,.ns=.12f,.nf=500,.nd=.016f},
[KICK_METAL]={.f=58,.s1=1,.t1=.016f,.s2=9,.t2=.003f,.body=1,.bd=.075f,.ns=.6f,.nf=3600,.nd=.006f,.click=.9f,.drive=1.8f},
[KICK_CHIP]={.f=52,.s1=4.5f,.t1=.018f,.body=1,.bd=.07f,.drive=5},
[TAIKO]={.f=57,.s1=.4f,.t1=.055f,.body=1,.bd=.4f,.h2=.42f,.r2=1.53f,.d2=.19f,.ns=.35f,.nf=420,.nd=.035f,.click=.15f,.drive=1.5f,.rev=.5f},
[SNARE_NEON]={.f=178,.s1=.25f,.t1=.018f,.body=.8f,.bd=.1f,.h2=.42f,.r2=1.49f,.d2=.07f,.ns=1,.nf=1900,.nk=1.2f,.nd=.15f,.mode=BP,.click=.35f,.drive=1.6f,.wide=1,.rev=.55f},
[SNARE_BREAK]={.f=205,.s1=.3f,.t1=.01f,.body=.7f,.bd=.06f,.h2=.4f,.r2=1.66f,.d2=.035f,.ns=1,.nf=3300,.nk=1.5f,.nd=.085f,.mode=BP,.click=.6f,.drive=1.8f,.wide=.4f,.rev=.12f},
[SNARE_BIG]={.f=186,.s1=.45f,.t1=.016f,.body=1,.bd=.12f,.h2=.4f,.r2=1.5f,.d2=.06f,.ns=1.1f,.nf=2500,.nk=1.5f,.nd=.16f,.mode=BP,.click=.6f,.drive=2.4f,.wide=.8f,.rev=.32f},
[SNARE_DUST]={.f=184,.s1=.2f,.t1=.012f,.body=.8f,.bd=.07f,.ns=.7f,.nf=2300,.nk=1.4f,.nd=.095f,.mode=BP,.click=.2f,.drive=1.4f,.wide=.4f,.rev=.12f},
[SNARE_ROCK]={.f=196,.s1=.3f,.t1=.012f,.body=.9f,.bd=.09f,.h2=.5f,.r2=1.78f,.d2=.06f,.ns=1,.nf=3700,.nk=1.6f,.nd=.13f,.mode=BP,.click=.7f,.drive=2,.wide=.7f,.rev=.22f},
[SNARE_CHIP]={.f=220,.s1=1,.t1=.02f,.body=.4f,.bd=.03f,.ns=1,.nf=2600,.nk=1.8f,.nd=.085f,.mode=BP,.drive=2},
[CLAP]={.ns=1,.nf=1300,.nk=.85f,.nd=.1f,.mode=BP,.bursts=3,.drive=1.7f,.wide=1,.rev=.3f},
[RIM]={.f=490,.body=1,.bd=.014f,.h2=.8f,.r2=3.42f,.d2=.008f,.click=.35f,.drive=1.5f,.rev=.14f,.dly=.18f},
[BRUSH]={.ns=1,.nf=3300,.nk=1.8f,.nd=.075f,.na=.012f,.mode=BP,.wide=.8f,.rev=.12f},
[HAT]={.ns=.5f,.nf=9000,.nk=1.2f,.nd=.017f,.mode=HP2,.ml=1,.mf=560,.mh=7600,.md=.021f,.wide=.3f},
[HAT_OPEN]={.ns=.5f,.nf=8200,.nk=1.2f,.nd=.12f,.mode=HP2,.ml=1,.mf=545,.mh=7000,.md=.15f,.wide=.5f,.rev=.04f},
[HAT_SOFT]={.ns=1,.nf=6400,.nk=1.4f,.nd=.024f,.mode=BP,.ml=.4f,.mf=430,.mh=5600,.md=.02f,.wide=.4f},
[HAT_CHIP]={.ns=1,.nf=7000,.nk=1.4f,.nd=.014f,.mode=HP2},
[RIDE]={.f=3900,.body=.1f,.bd=.05f,.ns=.2f,.nf=7200,.nk=1.2f,.nd=.28f,.mode=HP2,.ml=.8f,.mf=620,.mh=5200,.md=.42f,.wide=.5f,.rev=.08f},
[CRASH]={.ns=1,.nf=4600,.nk=1.3f,.nd=.7f,.mode=HP2,.ml=.8f,.mf=475,.mh=4100,.md=.85f,.wide=1,.rev=.32f},
[SHAKER]={.ns=1,.nf=6300,.nk=1.1f,.nd=.024f,.na=.013f,.mode=BP,.wide=.4f},
[TOM]={.f=100,.s1=.55f,.t1=.045f,.body=1,.bd=.18f,.h2=.2f,.r2=1.58f,.d2=.06f,.ns=.2f,.nf=1200,.nd=.018f,.click=.2f,.drive=1.5f,.rev=.3f},
[CONGA]={.f=232,.s1=.2f,.t1=.011f,.body=1,.bd=.085f,.h2=.25f,.r2=1.62f,.d2=.03f,.click=.14f,.rev=.16f},
[ANVIL]={.f=742,.body=.8f,.bd=.05f,.h2=.8f,.r2=2.71f,.d2=.04f,.ns=.3f,.nf=5200,.nd=.01f,.mode=BP,.drive=2.2f,.rev=.2f,.dly=.3f},
[RISER]={.ns=1,.nf=420,.nk=.4f,.nd=.05f,.na=2,.mode=BP,.wide=1,.rev=.35f},
[IMPACT]={.f=37,.s1=2.4f,.t1=.09f,.body=1,.bd=.6f,.ns=.5f,.nf=520,.nk=1.2f,.nd=.45f,.mode=LP2,.drive=1.6f,.rev=.8f,.wide=1},
[WIND]={.ns=1,.nf=460,.nk=.5f,.nd=2.6f,.na=3,.mode=BP,.wide=1,.rev=.5f},
};

/* Intervals of up to five chord tones above the chord root. */
enum { MIN,MAJ,MIN7,MAJ7,DOM7,MIN9,MAJ9,DOM9,ADD9,MADD9,SUS2,SUS4,HALFDIM,FLAT9,THIRTEEN,MIN6,DIM,MIN11,QUALITIES };
static const signed char tones[QUALITIES][5]={
    {0,3,7,-1,-1},{0,4,7,-1,-1},{0,3,7,10,-1},{0,4,7,11,-1},{0,4,7,10,-1},
    {0,3,7,10,14},{0,4,7,11,14},{0,4,7,10,14},{0,4,7,14,-1},{0,3,7,14,-1},
    {0,2,7,-1,-1},{0,5,7,-1,-1},{0,3,6,10,-1},{0,4,7,10,13},{0,4,10,14,21},
    {0,3,7,9,-1},{0,3,6,9,-1},{0,3,10,14,17}
};
enum { MINOR,MAJOR,DORIAN,PHRYGIAN,MIXOLYDIAN,HARMONIC,LYDIAN };
/* Bit n is set when n semitones above the tonic belong to the scale. */
static const unsigned short scales[]={0x5ad,0xab5,0x6ad,0x5ab,0x6b5,0x9ad,0xad5};
static const unsigned short pentatonic[]={0x4a9,0x295,0x4a9,0x4a9,0x295,0x4a9,0x295};

typedef struct { signed char root; unsigned char q; } Chord;
typedef struct { unsigned char steps,n; Chord c[8]; } Prog;

/* Which parts play. */
enum { LK=1,LS=2,LH=4,LP=8,LB=16,LC=32,LA=64,LL=128,LT=256,ALL=511 };
/* Families of arrangements, one script per state of the agent, see library.h. */
enum { CLUB,BAND,DRIFT };

typedef struct {
    unsigned char drum; unsigned short layer;
    float gain,pan;
    const char *p[3];
} Line;
enum { NO_FILL,ROLL,TOMS,CHOP };

typedef struct {
    const char *name;
    unsigned char form,slow,fast,scale,penta,swung,fill,progs;
    float swing,loose;                    /* share of a sixteenth, seconds */
    const Prog *prog;
    Line line[9];
    float hall,air,wet;                   /* seconds, damping, return */
    float tap,back,echo;                  /* sixteenths, feedback, return */
    float dip,push,breathe;               /* ducking of bass and music, seconds */
    float drive,worn,band;                /* master saturation, tape, Hz */
    float centre;                         /* register of the melody */
    float trim;
    const char *rhythm[6];                /* cells for melodic motifs */
} Style;

#define FOUR "X...x...x...x..."
#define BACK "....X.......X..."
#define OFF8 "..x...x...x...x."
#define PROGS(x) .prog=(x),.progs=sizeof(x)/sizeof(*(x))

static const Prog neon_p[]={
    {16,4,{{0,MIN7},{8,MAJ7},{3,ADD9},{10,ADD9}}},{16,4,{{8,MAJ7},{10,ADD9},{0,MADD9},{0,MIN7}}},
    {16,4,{{0,MADD9},{5,MIN7},{8,MAJ7},{10,SUS4}}},{16,8,{{0,MIN7},{7,MIN7},{8,MAJ7},{3,ADD9},{5,MIN9},{0,MIN7},{8,MAJ7},{10,ADD9}}}};
static const Prog tide_p[]={
    {32,2,{{0,MIN},{1,MAJ}}},{64,1,{{0,MIN7}}},{32,4,{{0,MIN},{0,MIN},{10,MIN},{1,MAJ}}},{32,2,{{0,MIN},{3,MIN}}}};
static const Prog house_p[]={
    {16,4,{{0,MIN9},{5,MIN9},{0,MIN9},{7,MIN7}}},{16,4,{{0,MIN9},{8,MAJ9},{5,MIN9},{7,MIN7}}},
    {16,4,{{5,MIN9},{7,MIN7},{0,MIN9},{3,MAJ9}}},{16,4,{{8,MAJ9},{7,MIN7},{0,MIN9},{0,MIN11}}}};
static const Prog trance_p[]={
    {16,4,{{0,MIN},{8,MAJ},{3,MAJ},{10,MAJ}}},{16,4,{{8,MAJ},{10,MAJ},{0,MIN},{3,MAJ}}},
    {16,4,{{0,MADD9},{10,MAJ},{8,ADD9},{5,MIN7}}},{16,8,{{0,MIN},{3,MAJ},{10,MAJ},{5,MIN},{8,MAJ},{3,MAJ},{10,SUS4},{10,MAJ}}}};
static const Prog liquid_p[]={
    {32,4,{{0,MIN9},{8,MAJ9},{3,MAJ9},{10,ADD9}}},{32,4,{{5,MIN9},{0,MIN9},{8,MAJ9},{7,MIN7}}},
    {32,4,{{8,MAJ9},{10,ADD9},{0,MIN9},{0,MIN11}}}};
static const Prog weight_p[]={
    {32,2,{{0,MIN},{8,MAJ}}},{32,4,{{0,MIN},{0,MIN},{8,MAJ},{7,MIN}}},{32,2,{{0,MADD9},{1,MAJ}}},{16,4,{{0,MIN},{3,MAJ},{8,MAJ},{10,MAJ}}}};
static const Prog lofi_p[]={
    {16,4,{{2,MIN9},{7,THIRTEEN},{0,MAJ9},{9,MIN9}}},{16,4,{{5,MAJ9},{4,MIN7},{2,MIN9},{0,MAJ9}}},
    {16,4,{{5,MAJ9},{5,MIN6},{4,MIN7},{9,MIN9}}},{16,4,{{0,MAJ9},{4,MIN7},{5,MAJ9},{7,DOM9}}},
    {16,4,{{0,MAJ9},{9,FLAT9},{2,MIN9},{7,THIRTEEN}}}};
static const Prog drift_p[]={
    {64,4,{{0,MAJ9},{5,MAJ9},{9,MIN9},{7,SUS4}}},{64,4,{{0,ADD9},{2,DOM9},{5,MAJ9},{0,ADD9}}},
    {64,4,{{9,MIN11},{5,MAJ9},{0,MAJ9},{4,MIN7}}},{64,2,{{0,MAJ9},{2,SUS2}}}};
static const Prog chip_p[]={
    {16,4,{{0,MIN},{8,MAJ},{10,MAJ},{0,MIN}}},{16,4,{{0,MIN},{10,MAJ},{8,MAJ},{7,MAJ}}},
    {16,4,{{0,MIN},{3,MAJ},{8,MAJ},{10,MAJ}}},{8,8,{{0,MIN},{7,MIN},{8,MAJ},{3,MAJ},{5,MIN},{0,MIN},{8,MAJ},{10,MAJ}}}};
static const Prog drag_p[]={
    {32,2,{{0,MIN},{1,MAJ}}},{16,4,{{0,MIN},{0,MIN},{8,MAJ},{7,MIN}}},{32,2,{{0,MIN},{10,MIN}}},{16,4,{{0,MIN},{3,MAJ},{1,MAJ},{0,MIN}}}};
static const Prog jazz_p[]={
    {16,4,{{2,MIN9},{7,THIRTEEN},{0,MAJ9},{9,FLAT9}}},
    {16,8,{{9,MIN9},{2,DOM9},{7,MIN9},{0,THIRTEEN},{5,MAJ9},{5,MIN6},{4,MIN7},{9,FLAT9}}},
    {16,8,{{2,MIN9},{7,THIRTEEN},{0,MAJ9},{5,MAJ9},{11,HALFDIM},{4,FLAT9},{9,MIN9},{9,MIN6}}},
    {8,8,{{0,MAJ9},{9,FLAT9},{2,MIN9},{7,THIRTEEN},{4,MIN7},{9,FLAT9},{2,MIN9},{7,FLAT9}}}};
static const Prog funk_p[]={
    {32,2,{{0,MIN9},{5,DOM9}}},{16,4,{{0,MIN9},{0,MIN9},{5,DOM9},{3,MAJ9}}},{16,4,{{0,MIN9},{10,ADD9},{5,DOM9},{0,MIN11}}},{64,1,{{0,DOM9}}}};
static const Prog disco_p[]={
    {16,4,{{0,MIN9},{5,MIN9},{10,DOM9},{3,MAJ9}}},{16,4,{{8,MAJ9},{7,MIN7},{5,MIN9},{0,MIN9}}},
    {16,4,{{0,MIN9},{10,ADD9},{8,MAJ9},{7,FLAT9}}},{16,4,{{5,MIN9},{10,DOM9},{0,MIN9},{0,MIN9}}}};
static const Prog dub_p[]={
    {32,2,{{0,MIN7},{5,MIN7}}},{16,4,{{0,MIN7},{0,MIN7},{10,MAJ},{10,MAJ}}},{16,4,{{0,MIN},{8,MAJ},{5,MIN},{7,MIN}}}};
static const Prog epic_p[]={
    {16,4,{{0,MIN},{8,MAJ},{3,MAJ},{10,MAJ}}},{16,4,{{0,MIN},{8,MAJ},{5,MIN},{7,MAJ}}},
    {16,4,{{0,MADD9},{3,ADD9},{10,SUS4},{8,MAJ7}}},{16,8,{{0,MIN},{5,MIN},{8,MAJ},{10,MAJ},{0,MIN},{3,MAJ},{8,MAJ},{7,MAJ}}}};
static const Prog metal_p[]={
    {32,2,{{0,MIN},{1,MAJ}}},{16,4,{{0,MIN},{0,MIN},{8,MAJ},{10,MAJ}}},{16,4,{{0,MIN},{3,MAJ},{1,MAJ},{0,MIN}}},{32,2,{{0,MIN},{6,MAJ}}}};

enum { SYNTHWAVE,TECHNO,HOUSE,TRANCE,DNB,DUBSTEP,LOFI,AMBIENT,CHIPTUNE,PHONK,JAZZ,FUNK,DISCO,DUB,CINEMATIC,METAL,STYLES };

static const Style styles[STYLES]={
[SYNTHWAVE]={.name="synthwave",.form=BAND,.slow=92,.fast=112,.scale=MINOR,.fill=TOMS,PROGS(neon_p),.line={
    {KICK_NEON,LK,.86f,0,{"X.......x.......","X.....x.x.......",FOUR}},{SNARE_NEON,LS,.62f,0,{BACK}},
    {CLAP,LT,.26f,0,{BACK}},{HAT,LH,.13f,-.2f,{"x.o.x.o.x.o.x.o.","xoxoxoxoxoxoxoxo","x.x?x.x?x.x?x.x?"}},
    {HAT_OPEN,LH,.11f,-.15f,{"..............x.","......x.......x."}},{SHAKER,LP,.07f,.3f,{"o?x?o?x?o?x?o?x?"}}},
    .hall=2.6f,.air=.55f,.wet=.5f,.tap=3,.back=.42f,.echo=.42f,.dip=.6f,.push=.34f,.breathe=.17f,.drive=1.15f,.centre=74,
    .rhythm={"x.....x...x.....","x...x.x.......x.","x-..x...x.x.....","..x...x.x.....x.","x.......x..x..x."}},
[TECHNO]={.name="techno",.form=CLUB,.slow=130,.fast=142,.scale=PHRYGIAN,.fill=ROLL,PROGS(tide_p),.swing=.05f,.line={
    {KICK_HARD,LK,1,0,{FOUR}},{CLAP,LS,.36f,0,{BACK}},{HAT_OPEN,LH,.19f,.1f,{OFF8}},
    {HAT,LH,.1f,-.25f,{"x?x?x?x?x?x?x?x?","xoxxxoxxxoxxxoxx",".xx?.xx?.xx?.xx?"}},
    {ANVIL,LP,.14f,.4f,{"...x..x....x..x.","..x..x.x..x..x.x","x..x..x..x..x..."}},
    {RIM,LP,.15f,-.4f,{".x..x..x.x..x..x","..x.....x..x...."}},{RIDE,LT,.12f,.2f,{"x.x.x.x.x.x.x.x.",OFF8}},
    {TOM,LP,.2f,-.15f,{"...?..?...?..?.?"}}},
    .hall=2,.air=.42f,.wet=.4f,.tap=3,.back=.5f,.echo=.4f,.dip=.85f,.push=.5f,.breathe=.12f,.drive=1.5f,.centre=69,
    .rhythm={"x..x..x.........","..x..x....x.....","x.....x....x...."}},
[HOUSE]={.name="house",.form=CLUB,.slow=119,.fast=126,.scale=DORIAN,.fill=ROLL,PROGS(house_p),.swing=.17f,.loose=.002f,.line={
    {KICK_DEEP,LK,.95f,0,{FOUR}},{CLAP,LS,.45f,0,{BACK}},{HAT_OPEN,LH,.17f,.12f,{OFF8}},
    {HAT,LH,.1f,-.22f,{"x.ox.xox.xox.xox","?xo??xo??xo??xo?"}},{SHAKER,LP,.09f,.35f,{"oxxooxxooxxooxxo"}},
    {CONGA,LP,.18f,-.35f,{"..x..x....x..x.o","...x..x.x..x..x.",".x..x.....x.xx.."}},{RIM,LP,.13f,.3f,{"...x......x.....","......x..x......"}},
    {RIDE,LT,.08f,.2f,{OFF8,"x.x.x.x.x.x.x.x."}}},
    .hall=1.7f,.air=.5f,.wet=.36f,.tap=3,.back=.36f,.echo=.32f,.dip=.7f,.push=.44f,.breathe=.13f,.drive=1.15f,.centre=72,
    .rhythm={"..x..x....x.....","x..x..x...x..x..","..x...xx....x...","x.....x..x......"}},
[TRANCE]={.name="trance",.form=CLUB,.slow=134,.fast=140,.scale=MINOR,.fill=ROLL,PROGS(trance_p),.line={
    {KICK_TIGHT,LK,1,0,{FOUR}},{CLAP,LS,.42f,0,{BACK}},{HAT_OPEN,LH,.2f,.05f,{OFF8}},
    {HAT,LH,.1f,-.2f,{"xoxxxoxxxoxxxoxx","x.ooo.ooo.ooo.oo"}},{SHAKER,LP,.07f,.35f,{"oxoxoxoxoxoxoxox"}},
    {RIDE,LT,.12f,.2f,{"x...x...x...x...",OFF8}},{TOM,LP,.12f,-.3f,{"......?..?....?."}}},
    .hall=2.9f,.air=.6f,.wet=.46f,.tap=3,.back=.46f,.echo=.42f,.dip=.8f,.push=.56f,.breathe=.13f,.drive=1.25f,.centre=76,
    .rhythm={"x..x..x..x..x.x.","x..x..x.x..x..x.","x...x..x..x.x...","x.x..x.x..x..x.."}},
[DNB]={.name="dnb",.form=CLUB,.slow=172,.fast=176,.scale=MINOR,.fill=CHOP,PROGS(liquid_p),.loose=.001f,.line={
    {KICK_BREAK,LK,.95f,0,{"X.........x.....","X.x.......x.....","X.........x..x.."}},{SNARE_BREAK,LS,.62f,0,{BACK}},
    {SNARE_DUST,LP,.16f,.2f,{".......x.x.....?","..?....x.x....xo",".......o.x.o..?x"}},
    {HAT,LH,.14f,-.2f,{"x.xox.xox.xox.xo","x.x.x.x.x.x.x.x.","xoxoxoxoxoxoxoxo"}},{HAT_OPEN,LH,.1f,.2f,{"......x.........","..............x."}},
    {SHAKER,LP,.08f,.4f,{"oxoxoxoxoxoxoxox"}},{RIDE,LT,.12f,.25f,{"x...x...x...x...","x.x.x.x.x.x.x.x."}}},
    .hall=2.3f,.air=.55f,.wet=.42f,.tap=6,.back=.4f,.echo=.36f,.dip=.6f,.push=.3f,.breathe=.09f,.drive=1.25f,.centre=74,
    .rhythm={"x.....x.....x...","x...x.....x.....","..x.....x..x....","x.......x.x....."}},
[DUBSTEP]={.name="dubstep",.form=CLUB,.slow=138,.fast=142,.scale=HARMONIC,.fill=ROLL,PROGS(weight_p),.line={
    {KICK_FAT,LK,1,0,{"X.........x.....","X.....x.........","X..x......x....."}},{SNARE_BIG,LS,.85f,0,{"........X......."}},
    {CLAP,LT,.32f,0,{"........X......."}},{HAT,LH,.12f,-.2f,{"x.x.xxx.x.x.x.:.","x..x..x.x..x..x.","x.x.x.:.x.xxx.x."}},
    {HAT_OPEN,LH,.1f,.2f,{"....x.......x..."}},{RIM,LP,.14f,.35f,{"...x......x...x.","......x......x.."}},{SHAKER,LP,.06f,.4f,{"o?o?o?o?o?o?o?o?"}}},
    .hall=2.4f,.air=.5f,.wet=.42f,.tap=3,.back=.42f,.echo=.38f,.dip=.75f,.push=.5f,.breathe=.12f,.drive=1.6f,.centre=74,
    .rhythm={"x.....x.....x...","x..x..x.........","....x.....x.x..."}},
[LOFI]={.name="lofi",.form=BAND,.slow=74,.fast=86,.scale=MAJOR,.penta=1,PROGS(lofi_p),.swing=.24f,.loose=.007f,.line={
    {KICK_DUST,LK,.82f,0,{"X......x..x.....","X..x......x.....","X.......x.x....."}},{SNARE_DUST,LS,.5f,.05f,{BACK,"....X..?....X..."}},
    {HAT_SOFT,LH,.12f,-.2f,{"x.o.x.o.x.o.x.oo","x.xox.o.x.xox.o."}},{RIM,LP,.09f,.35f,{"..........o.....","...o.......o...."}},
    {SHAKER,LP,.05f,.3f,{".?o?.?o?.?o?.?o?"}},{HAT_OPEN,LT,.05f,-.2f,{"..............o."}}},
    .hall=1.3f,.air=.3f,.wet=.3f,.tap=3,.back=.3f,.echo=.22f,.dip=.35f,.push=.24f,.breathe=.16f,.drive=1.35f,.worn=1,.band=6200,.centre=72,
    .rhythm={"x..x..x.........","....x.x...x.....","x.......x..x....","..x..x......x..."}},
[AMBIENT]={.name="ambient",.form=DRIFT,.slow=62,.fast=72,.scale=LYDIAN,.penta=1,PROGS(drift_p),.loose=.02f,.line={
    {TAIKO,LK,.24f,0,{"o...............","o.........o....."}},{SHAKER,LT,.03f,.4f,{"..o...o...o...o."}}},
    .hall=6.5f,.air=.45f,.wet=.85f,.tap=6,.back=.6f,.echo=.6f,.breathe=.3f,.drive=1,.centre=76,
    .rhythm={"x...........x...","x.......x.......","....x.......x..."}},
[CHIPTUNE]={.name="chiptune",.form=BAND,.slow=138,.fast=164,.scale=MINOR,.fill=ROLL,PROGS(chip_p),.line={
    {KICK_CHIP,LK,.72f,0,{FOUR,"X..x..x.X..x..x.","X.....x.X.x....."}},{SNARE_CHIP,LS,.42f,0,{BACK,"....X..?....X..x"}},
    {HAT_CHIP,LH,.13f,0,{"x.x.x.x.x.x.x.x.","xoxxxoxxxoxxxoxx"}},{SNARE_CHIP,LT,.12f,0,{"..o...o...o...o."}}},
    .hall=.8f,.air=.7f,.wet=.14f,.tap=3,.back=.36f,.echo=.42f,.dip=.3f,.push=.1f,.breathe=.07f,.drive=1.05f,.centre=76,
    .rhythm={"x.x.x..x..x.x...","x..x..x.x.x.x...","x...x.x.x..x..x.","x.xxx...x.xxx...","x..x..x..x..x.x."}},
[PHONK]={.name="phonk",.form=CLUB,.trim=-3.f,.slow=126,.fast=142,.scale=PHRYGIAN,.penta=1,.fill=ROLL,PROGS(drag_p),.line={
    {KICK_FAT,LK,1,0,{FOUR,"X..x..x...x..x..","X.....x.X.....x."}},{CLAP,LS,.55f,0,{BACK}},{SNARE_DUST,LT,.24f,0,{BACK}},
    {HAT,LH,.13f,-.15f,{"x.x.x.x.x.x.x.::","x.xxx.x.x.xx:.x.","x.x.:.x.x.x.x:x."}},{HAT_OPEN,LH,.14f,.15f,{OFF8,"......x.......x."}},
    {RIM,LP,.12f,.35f,{"...x..x....x..x."}}},
    .hall=1.5f,.air=.4f,.wet=.3f,.tap=3,.back=.32f,.echo=.26f,.dip=.75f,.push=.4f,.breathe=.1f,.drive=2.1f,.worn=.35f,.band=11500,.centre=74,
    .rhythm={"x..x..x.x..x..x.","x..x..x...x.x.x.","x.x..x..x.x..x..","x..xx..xx..xx..."}},
[JAZZ]={.name="jazz",.form=BAND,.slow=112,.fast=148,.scale=MAJOR,.swung=1,PROGS(jazz_p),.loose=.006f,.line={
    {KICK_FELT,LK,.3f,0,{"o...o...o...o...","o.........o.....","o...o..?o...o..."}},{HAT_SOFT,LH,.12f,-.3f,{BACK}},
    {RIDE,LH,.17f,.3f,{"X...x.o.X...x.o.","X...x.o.X.o.x.o."}},{BRUSH,LS,.16f,.1f,{"o...x...o...x...","o...x..?o.?.x..."}},
    {SNARE_DUST,LP,.11f,.05f,{"......?.....?...","..?.......?...?.","......?...?....."}},{TOM,LT,.13f,-.3f,{"..............?.","..........?....."}}},
    .hall=1.2f,.air=.4f,.wet=.3f,.tap=4,.back=.2f,.echo=.12f,.drive=1.05f,.centre=73,
    .rhythm={"x.....x...x.....","..x.x.x...x.....","x...x.x.....x...","x.x.x.....x.x..."}},
[FUNK]={.name="funk",.form=BAND,.slow=100,.fast=112,.scale=DORIAN,.penta=1,.fill=CHOP,PROGS(funk_p),.swing=.1f,.loose=.003f,.line={
    {KICK_ROUND,LK,.9f,0,{"X..x......x..x..","X.x....x..x.....","X......x.xx....."}},{SNARE_ROCK,LS,.58f,0,{"....X..?.?..X..?","....X..?....X.?."}},
    {HAT,LH,.13f,-.25f,{"xoxoxoxoxoxoxoxo","x.xxx.xxx.xxx.xx"}},{HAT_OPEN,LH,.1f,-.2f,{"......x.........","..............x."}},
    {CONGA,LP,.2f,.35f,{"..x..xx...x..xx.","x..x..x.x..xx..."}},{SHAKER,LT,.08f,.3f,{"xoxoxoxoxoxoxoxo"}},{CLAP,LT,.2f,0,{BACK}}},
    .hall=1,.air=.5f,.wet=.26f,.tap=3,.back=.24f,.echo=.18f,.dip=.35f,.push=.14f,.breathe=.09f,.drive=1.3f,.centre=73,
    .rhythm={"x..x..x...x.....","..xx..x...x.x...","x.x..x....xx....","....x.xx..x....."}},
[DISCO]={.name="disco",.form=CLUB,.slow=115,.fast=124,.scale=MINOR,.fill=TOMS,PROGS(disco_p),.swing=.05f,.loose=.002f,.line={
    {KICK_ROUND,LK,.95f,0,{FOUR}},{SNARE_ROCK,LS,.38f,0,{BACK}},{CLAP,LS,.28f,0,{BACK}},{HAT_OPEN,LH,.2f,.1f,{OFF8}},
    {HAT,LH,.11f,-.2f,{"xx.xxx.xxx.xxx.x","xo.oxo.oxo.oxo.o"}},{CONGA,LP,.17f,.35f,{"..xx..x...xx..x.","x..x..xxx..x..x."}},
    {SHAKER,LT,.08f,-.35f,{"xoxoxoxoxoxoxoxo"}}},
    .hall=1.8f,.air=.55f,.wet=.36f,.tap=3,.back=.3f,.echo=.24f,.dip=.6f,.push=.38f,.breathe=.12f,.drive=1.2f,.centre=74,
    .rhythm={"x.....x.x...x...","x.x...x...x.....","..x.x...x.....x.","x..x..x.....x.x."}},
[DUB]={.name="dub",.form=BAND,.slow=68,.fast=78,.scale=MINOR,.penta=1,.swung=1,PROGS(dub_p),.loose=.005f,.line={
    {KICK_DEEP,LK,.95f,0,{"........X.......","........X.......",FOUR}},{RIM,LS,.4f,.05f,{"........X......."}},
    {HAT_SOFT,LH,.13f,-.25f,{"x.x.x.x.x.x.x.x.","x...x.x.x...x.x."}},{HAT_OPEN,LH,.07f,-.2f,{"......x.......x."}},
    {CONGA,LP,.15f,.4f,{"......?...?...x.","..?...x.......?."}},{SNARE_DUST,LT,.16f,-.1f,{"..............?.","......?........."}}},
    .hall=2.6f,.air=.32f,.wet=.5f,.tap=3,.back=.66f,.echo=.75f,.dip=.35f,.push=.12f,.breathe=.16f,.drive=1.3f,.worn=.3f,.band=10500,.centre=70,
    .rhythm={"x...x.x.........","....x.x.x.......","x.....x.x...x..."}},
[CINEMATIC]={.name="cinematic",.form=BAND,.slow=84,.fast=104,.scale=HARMONIC,.fill=TOMS,PROGS(epic_p),.loose=.004f,.line={
    {TAIKO,LK,.85f,0,{"X..x..x.x..x..x.","X.....x.X...x.x.","X..x..x.X.xx..x."}},{TOM,LS,.42f,.3f,{"....x.....x.x...","..x...x...x..xx."}},
    {SNARE_DUST,LP,.12f,-.25f,{"x.xxx.xxx.xxx.xx","xo.oxo.oxo.oxo.o"}},{SHAKER,LH,.07f,.3f,{"xoxoxoxoxoxoxoxo"}},{IMPACT,LT,.34f,0,{"X..............."}}},
    .hall=3.6f,.air=.5f,.wet=.6f,.tap=4,.back=.25f,.echo=.14f,.dip=.3f,.push=.16f,.breathe=.16f,.drive=1.25f,.centre=72,
    .rhythm={"x.......x...x...","x.....x.x.......","x...x...x.......","x...........x.x."}},
[METAL]={.name="metal",.form=BAND,.slow=146,.fast=172,.scale=PHRYGIAN,.fill=TOMS,PROGS(metal_p),.loose=.001f,.line={
    {SNARE_ROCK,LS,.75f,0,{BACK,BACK,"........X......."}},{HAT_OPEN,LH,.15f,-.25f,{"x...x...x...x...","x.x.x.x.x.x.x.x."}},
    {RIDE,LT,.15f,.3f,{"x.x.x.x.x.x.x.x.",FOUR}},{TOM,LP,.2f,.3f,{"..............?."}}},
    .hall=1.1f,.air=.5f,.wet=.22f,.tap=3,.back=.28f,.echo=.22f,.dip=.25f,.push=.08f,.breathe=.06f,.drive=1.4f,.centre=74,
    .rhythm={"x..x..x.x..x..x.","x.x.x.x.x...x...","x...x..x..x.x...","xxx.xxx.x...x..."}},
};

/* Master tone in dB: low shelf, level of the music against drums and bass, high
   shelf. Fitted to a target spectrum of each genre by tune_radio.py. */
static const float tone[STYLES][3]={
    {-5.0f,-1.6f,0.5f},{-5.0f,7.7f,1.9f},{-5.0f,4.3f,6.6f},{-5.0f,3.6f,4.8f},
    {4.0f,4.7f,-0.2f},{-5.0f,2.5f,2.8f},{1.8f,3.3f,8.0f},{4.0f,2.6f,8.0f},
    {-5.0f,6.0f,2.6f},{-5.0f,9.0f,3.0f},{-3.4f,6.4f,-2.2f},{-5.0f,1.3f,-3.0f},
    {-5.0f,4.2f,1.9f},{-5.0f,3.2f,8.0f},{-1.8f,6.7f,8.0f},{-0.8f,5.3f,1.5f}
};

/* The pitched parts. Up to three interchangeable sounds and the seeds of the
   pattern library, see make_library.py. Levels are RMS of the whole part. */
enum { NONE=255 };
typedef struct { unsigned char patch[3]; float level; const char *p[6]; } Part;
typedef struct { Part pad,comp,stab,arp,bass,lead; } Parts;
#define ONE(a) {a,a,a}
static const Parts parts[STYLES]={
[SYNTHWAVE]={.pad={{PAD_WARM,PAD_WARM,PAD_SILK},.075f,{0}},.comp={ONE(NONE),0,{0}},
    .stab={{BRASS,BRASS,SUPER},.085f,{"X.....X.........","X..X....X..X....","....X.....X.X...","X-....X-....X-.."}},
    .arp={{ARP,ARP,PLUCK},.05f,{"0123432101234321","0.2.1.3.4.3.2.1.","0213243502132435","0..2..4..2..1..3"}},
    .bass={ONE(NEON_BASS),.129f,{"r.r.r.r.r.r.r.o.","r.rrr.rrr.rrr.ro","rrrrrrrrrrrrrrrr","r.ror.ror.ror.of","r.r.r.r.o.r.f.s."}},
    .lead={{NEON_LEAD,NEON_LEAD,SUPER_LEAD},.085f,{0}}},
[TECHNO]={.pad={{PAD_GLASS,PAD_SILK,CHOIR},.045f,{0}},.comp={{DARK_STAB,DARK_STAB,ORGAN_STAB},.07f,{"..x..x..........","...x......x.....","x..x..x.........",".......x..x....."}},
    .stab={ONE(NONE),0,{0}},
    .arp={ONE(ACID),.075f,{"r.ro.rrb.r.osr.r","rr.r.or.r.rb.ro.","r..rr.o.rs.r.bo.","r-r.b.r.o-r.s.r."}},
    .bass={ONE(RUMBLE),.144f,{".rrr.rrr.rrr.rrr","..r...r...r...r.",".rr..rr..rr..rr.","..rr..rr..rr..rs"}},
    .lead={{PLUCK,DARK_STAB,BELL},.05f,{0}}},
[HOUSE]={.pad={{PAD_SILK,PAD_WARM,STRINGS},.05f,{0}},.comp={{HOUSE_PIANO,ORGAN_STAB,TINES},.09f,{"x..x..x....x..x.","..x..x....x..x..","x..x...x..x.....","..x-..x...x-..x."}},
    .stab={ONE(NONE),0,{0}},
    .arp={{PLUCK,VIBES,ARP},.045f,{"0..2..1...3..2..","..2.4.2...2.4.2.","0.3..2..4..1..2."}},
    .bass={{ORGAN_BASS,ORGAN_BASS,DISCO_BASS},.137f,{"r..r..o...r.s.a.","R-..r..r..s-..o.","..r...r.f.r...sa","r-.r..s...r..oa."}},
    .lead={{VIBES,MUTED_HORN,NEON_LEAD},.07f,{0}}},
[TRANCE]={.pad={{PAD_SILK,SUPER,PAD_WARM},.06f,{0}},.comp={ONE(NONE),0,{0}},
    .stab={ONE(SUPER),.12f,{"X.XX.XX.X.XX.XX.","X..X..X..X..X.X.","X-.X-.X-X-.X-.X-","..XX..XX..XX..XX"}},
    .arp={{PLUCK,PLUCK,ARP},.055f,{"0120120120120123","0242135302421353","4.2.0.4.2.0.4.2.","0.23.02.30.23.4."}},
    .bass={{NEON_BASS,NEON_BASS,DISCO_BASS},.129f,{"..r...r...r...r.",".rrr.rrr.rrr.rrr","..ro..ro..ro..rf",".rro.rro.rro.rrf"}},
    .lead={{SUPER_LEAD,SUPER_LEAD,PLUCK},.1f,{0}}},
[DNB]={.pad={{PAD_SILK,PAD_GLASS,STRINGS},.065f,{0}},.comp={{TINES,TINES,ORGAN_STAB},.07f,{"x-----......x---","..x.....x.......","x---....x.x.....","....x-....x-...."}},
    .stab={ONE(NONE),0,{0}},
    .arp={{PLUCK,BELL,TINES},.045f,{"0.2.4.2.1.3.4.1.","0..3..2..4..1..2","4.2.3.1.2.0....."}},
    .bass={{REESE,REESE,SUB},.144f,{"r---------..r---","r-----..r-..s-f-","r-..r-----..o-a-","r-------..r-..f-"}},
    .lead={{BREATH,NEON_LEAD,VIBES},.075f,{0}}},
[DUBSTEP]={.pad={{CHOIR,PAD_GLASS,PAD_SILK},.05f,{0}},.comp={{BELL,PLUCK,TINES},.05f,{"x-......x-......","x...............","......x...x....."}},
    .stab={ONE(SUPER),.08f,{"X-------........","X-..X-..........","X-----..X-......"}},
    .arp={{BELL,PLUCK,BELL},.035f,{"0...2...1...3...","4.3.2.0.4.3.2.1.","0..2..3...1..4.."}},
    .bass={ONE(SUB),.152f,{"r-------........","r-----..r-..s-..","r-----------f---","r---..r-----..a-"}},
    .lead={{BREATH,SUPER_LEAD,CHOIR},.06f,{0}}},
[LOFI]={.pad={{PAD_WARM,PAD_SILK,PAD_GLASS},.03f,{0}},.comp={{DUSTY_TINES,DUSTY_TINES,TINES},.1f,{"x-------..x-....","x-----x---------","x---..x-----....","..x-----..x-----"}},
    .stab={ONE(NONE),0,{0}},
    .arp={{CLAV,VIBES,PLUCK},.03f,{"0.1.2.3.4...3...","..1.3.2...1.4.2.","0...3..2....1..."}},
    .bass={{ROUND_BASS,UPRIGHT,ROUND_BASS},.129f,{"r-----..f-..r-a-","r---..r-..f---a-","r--r------f-..s-"}},
    .lead={{VIBES,MUTED_HORN,BREATH},.065f,{0}}},
[AMBIENT]={.pad={{PAD_GLASS,PAD_SILK,CHOIR},.1f,{0}},.comp={ONE(NONE),0,{0}},.stab={ONE(NONE),0,{0}},
    .arp={{BELL,VIBES,PLUCK},.035f,{"0.....2.....4...","..1.....3.....2.","0.......4..2...."}},
    .bass={ONE(SUB),.076f,{"r---------------","r-----------f---"}},
    .lead={{BREATH,BREATH,CHOIR},.055f,{0}}},
[CHIPTUNE]={.pad={ONE(NONE),0,{0}},.comp={ONE(CHIP_ARP),.055f,{"x.xxx.xxx.xxx.xx","x---x---x---x---","x.x.x.x.x.x.x.x."}},
    .stab={ONE(NONE),0,{0}},
    .arp={ONE(CHIP_ARP),.04f,{"0120120120120120","0123012301230123","0202131302021313","0.2.4.2.0.2.4.3."}},
    .bass={ONE(CHIP_BASS),.129f,{"r.r.o.r.r.r.o.o.","r.o.r.o.r.o.r.o.","r..r..o.r..r..f.","r.r.f.r.o.r.f.s."}},
    .lead={ONE(CHIP_LEAD),.09f,{0}}},
[PHONK]={.pad={{CHOIR,PAD_WARM,PAD_GLASS},.045f,{0}},.comp={{DARK_STAB,ORGAN_STAB,CHOIR},.06f,{"x...............","..x..x..........","x-----..x-----.."}},
    .stab={ONE(NONE),0,{0}},
    .arp={{PLUCK,BELL,PLUCK},.03f,{"0..0..0.0..0..0.","0.2.0.3.0.2.0.1.","4..3..2.4..3..1."}},
    .bass={ONE(B808),.175f,{"R---..r-..r---..","R-----r-..r-s-a-","..r-..r-..r-..s-","R--r--r-..R--r--"}},
    .lead={ONE(COWBELL),.135f,{0}}},
[JAZZ]={.pad={ONE(NONE),0,{0}},.comp={{TINES,HOUSE_PIANO,VIBES},.07f,{"x-....x-........","..x...x-........","......x-......x-","x-........x-...."}},
    .stab={ONE(NONE),0,{0}},
    .arp={{VIBES,VIBES,TINES},.025f,{"......4...2.....","..3.......1.....","....2.....4..3.."}},
    .bass={ONE(UPRIGHT),.129f,{"r---f---r---a---","r---t---f---a---"}},
    .lead={{MUTED_HORN,VIBES,TINES},.08f,{0}}},
[FUNK]={.pad={{ORGAN_STAB,PAD_SILK,STRINGS},.025f,{0}},.comp={ONE(CLAV),.07f,{"..x.xx..x..x.xx.","x.x..x.xx.x..x..","..xx..x...xx..x.",".x.xx..x.x.xx..x"}},
    .stab={ONE(BRASS),.09f,{"X.......X.X.....","..X..X..........","X-........X.X...","......X.X......."}},
    .arp={{TINES,VIBES,ARP},.04f,{"0.0...3.0..2..4.","..4..4....3..3..","0..2...4..2....."}},
    .bass={ONE(SLAP),.165f,{"R..o..r.s.r.o.fa","R.r...s.o..r.f..","R..r.o.s...r.sra","R.......r.o.sf.a"}},
    .lead={{NEON_LEAD,MUTED_HORN,VIBES},.08f,{0}}},
[DISCO]={.pad={{STRINGS,STRINGS,PAD_SILK},.055f,{0}},.comp={{CLAV,CLAV,TINES},.05f,{"..xx..xx..xx..xx","x.xx.xx.x.xx.xx.","..x...x...x...x."}},
    .stab={ONE(BRASS),.08f,{"X-....X.........","......X.X.......","X..X..X........."}},
    .arp={{STRINGS,PLUCK,STRINGS},.045f,{"0.1.2.3.4.3.2.1.","0...4...3...2...","4.3.2.1.0......."}},
    .bass={ONE(DISCO_BASS),.137f,{"r.o.r.o.r.o.r.o.","r.o.r.oor.o.f.o.","r..or.o.r..os.oa"}},
    .lead={{STRINGS,NEON_LEAD,SUPER_LEAD},.085f,{0}}},
[DUB]={.pad={{ORGAN_STAB,PAD_WARM,PAD_SILK},.025f,{0}},.comp={{SKANK,SKANK,ORGAN_STAB},.08f,{"..x...x...x...x.","....x.......x...","..xx..xx..xx..xx"}},
    .stab={ONE(NONE),0,{0}},
    .arp={{PLUCK,CLAV,BELL},.03f,{"..2...4...2...1.","0...2...4.......","......3..2..0..."}},
    .bass={ONE(DUB_BASS),.175f,{"R---..r-f-..r---","..r-r-..f---s-..","R-----..s-f-r-..","R---r---..f-u-.."}},
    .lead={ONE(MELODICA),.075f,{0}}},
[CINEMATIC]={.pad={{STRINGS,CHOIR,STRINGS},.075f,{0}},.comp={ONE(NONE),0,{0}},
    .stab={ONE(HORNS),.11f,{"X-------X-------","X-----------X---","X---X-------X-X-"}},
    .arp={ONE(SPICCATO),.075f,{"0.000.202.000.20","0.0.2.0.3.0.2.0.","0012001300120014","0.02.03.0.02.04."}},
    .bass={{HORNS,SUB,HORNS},.114f,{"R-------------..","R-----R-R-----..","R---R---R---R-R-"}},
    .lead={{HORNS,STRINGS,CHOIR},.1f,{0}}},
[METAL]={.pad={ONE(CHOIR),.03f,{0}},.comp={ONE(NONE),0,{0}},.stab={ONE(NONE),0,{0}},
    .arp={{LEAD_GUITAR,PLUCK,LEAD_GUITAR},.05f,{"0123432101234321","0240240240240242","0.2.4.2.1.3.4.3."}},
    .bass={ONE(GRIT_BASS),.099f,{"r.rrr.rrR-..r.rr","rrr.rrr.rrr.R-a-","r..r..r..r..R-o-","rrrrR---rrrrs---","r.rr.rr.r.R-R-b-"}},
    .lead={ONE(LEAD_GUITAR),.09f,{0}}},
};
#endif
