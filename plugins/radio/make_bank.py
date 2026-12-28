"""Bake only single hits and individual notes from the original Classic synth."""
import os
from pathlib import Path
import struct
import sys

for name in ('OPENBLAS_NUM_THREADS','MKL_NUM_THREADS','OMP_NUM_THREADS'):
    os.environ[name]='1'
sys.dont_write_bytecode=True
HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
import numpy as np
import voices as v
from voices import RATE, chorus, filt, hall, pan


def instruments():
    # The order is part of the VB02 ABI in score.c. No external recordings.
    for hard in [False,True]:
        rng=np.random.default_rng(41+113*int(hard))
        kick=v.furnace_kick(rng) if hard else v.drum_kick(rng)
        yield kick
        yield v.clap(rng) if hard else v.gated_snare(rng)
        for d in (.021,.034,.075,.135,.41):
            yield v.cymbal(rng,d,hard)
        if hard:
            drone=v.pressure(rng,kick,60/144)
            for p in [(177,.085,1.432),(369.99,.10,2.276),(261,.06,3.177),
                      (731,.032,2.636),(536,.22,1.322)]:
                yield v.metal(rng,*p)
            yield drone
        else:
            for f in (195,150,111,83):
                yield v.tom(rng,f)
            yield v.clap(rng)
    yield v.rise(rng,.625)
    yield v.rise(rng,60/144)
    for note in 'C#3 D3 E3 F#3 G#3 A3 B3 C#4 D4 E4 F4 F#4 G#4 A4'.split():
        x=chorus(v.velvet(rng,v.hz(note),2.48,.66))
        yield filt(x+.28*hall(x,rng,1.61),105,'high')
    for octave in (1,2):
        for note in 'F#1 D2 A1 E2 G#1 B1 C#2'.split():
            yield v.analog_bass(v.hz(note)*octave,.234,.75)
    for note in 'G#3 A3 B3 C#4 D4 E4 F4 F#4 G#4 A4 B4 C#5 E5 F#5 G#5'.split():
        yield v.glass(v.hz(note),.68)
    for note in 'F#4 G#4 A4 B4 C#5 D5 E5 F5 F#5 G#5 A5'.split():
        p=v.hz(note)
        mono=v.solo(p,p,.60)
        x=pan(mono,0)
        yield x+.22*hall(x,rng,1.2)
    for note in 'F#2 G2 E2 C#3 F#3'.split():
        yield v.rave(v.hz(note),.86)
    for note in 'F#2 F#3 G2 C#3 A2 E2'.split():
        yield v.acid(v.hz(note),.84)


def build(out):
    if RATE!=48000: raise ValueError('score requires 48 kHz')
    entries=bytearray()
    pcm=bytearray()
    for item in instruments():
        x=np.array(item,dtype='f',copy=True)
        channels=x.shape[1] if x.ndim==2 else 1
        if channels not in (1,2) or not np.isfinite(x).all(): raise ValueError('invalid patch')
        # Keep relative levels even for patches that exceed full scale.
        gain=max(1.,float(np.abs(x).max())*1.001)
        taper=np.linspace(0,1,128,dtype='f').reshape((128,)+(1,)*(x.ndim-1))
        x[:16]*=taper[::8]
        x[-128:]*=taper[::-1]
        entries.extend(struct.pack('<IIf',len(x),channels,gain))
        pcm.extend(np.rint(32767*x/gain).astype('<i2').tobytes())
    if len(entries)!=92*12: raise ValueError('score ABI mismatch')
    data=struct.pack('<4sII',b'VB02',RATE,92)+entries+pcm
    out.parent.mkdir(parents=True,exist_ok=True)
    tmp=out.with_suffix('.tmp')
    tmp.write_bytes(data)
    tmp.replace(out)
    print('Classic VB02: 92 patches,',len(data),'bytes ->',out)


if __name__=='__main__':
    build(Path(sys.argv[1]) if len(sys.argv)>1 else HERE/'build/bank.bin')
