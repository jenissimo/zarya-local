"""Measure every radio style offline: loudness, peaks, balance, harmony, library.

Needs build/lab/lab.exe (run lab.cmd first), NumPy and FFmpeg. No sound device is
opened. With --keep the WAV files stay in build/lab for listening.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import subprocess
import tempfile
import wave

import numpy as np

HERE=Path(__file__).resolve().parent
LAB=HERE/'build/lab/lab.exe'
NAMES=re.findall(r'\[\w+\]=\{\.name="(\w+)"',(HERE/'styles.h').read_text(encoding='utf-8'))
READ,THINK,ANSWER,CODE,TOOL,HOLD,FOLD=range(7)
BANDS={'sub':(25,60),'bass':(60,150),'low mid':(150,500),'mid':(500,2000),'presence':(2000,6000),'air':(6000,16000)}


def render(path,style,seconds,seed=41,scene=CODE,activity=85,layers=0):
    subprocess.run([LAB,'render',path,str(style),str(seconds),str(seed),str(scene),str(activity),str(layers)],check=True)
    with wave.open(str(path)) as f:
        return np.frombuffer(f.readframes(f.getnframes()),'<i2').reshape(-1,2)/32768


def loudness(path):
    text=subprocess.run(['ffmpeg','-hide_banner','-nostats','-i',path,'-af','ebur128=peak=true','-f','null','-'],
                        capture_output=True,text=True,encoding='utf-8',errors='replace',check=True).stderr
    text=text[text.rindex('Summary:'):]
    return tuple(float(re.search(p,text)[1]) for p in (r'I:\s+(-?[\d.]+)',r'LRA:\s+(-?[\d.]+)',r'Peak:\s+(-?[\d.]+)'))


def balance(x):
    """Share of every band in dB, relative to the whole."""
    mono=x.mean(axis=1)
    n=8192
    frames=np.lib.stride_tricks.sliding_window_view(mono,n)[::n//2]*np.hanning(n)
    power=(np.abs(np.fft.rfft(frames,axis=1))**2).mean(axis=0)
    f=np.fft.rfftfreq(n,1/48000)
    return {k:10*np.log10(power[(f>=a)&(f<b)].sum()/power.sum()+1e-9) for k,(a,b) in BANDS.items()}


def stereo(x):
    """Correlation of the channels above 300 Hz and below 120 Hz."""
    n=len(x)//2*2
    s=np.fft.rfft(x[:n],axis=0); f=np.fft.rfftfreq(n,1/48000)
    def corr(mask):
        l,r=s[mask,0],s[mask,1]
        return float((l*r.conj()).real.sum()/np.sqrt((abs(l)**2).sum()*(abs(r)**2).sum()))
    return corr(f>300),corr((f>0)&(f<120))


def harmony(style,seed):
    """How many notes belong to the scale and how many to the chord of the moment."""
    text=subprocess.run([LAB,'notes',str(style),'90',str(seed)],capture_output=True,text=True,check=True).stdout
    rows=np.array([line.split() for line in text.splitlines()],float)
    note=np.rint(rows[:,3]).astype(int); scale=rows[:,5].astype(int); chord=rows[:,6].astype(int)
    return float(((scale>>(note%12))&1).mean()),float(((chord>>(note%12))&1).mean()),len(rows)/90,note.min(),note.max()


def study(i,folder):
    path=folder/f'{NAMES[i]}.wav'
    x=render(path,i,90)
    code=loudness(path)
    result=dict(name=NAMES[i],lufs=code[0],lra=code[1],peak=code[2],bands=balance(x),stereo=stereo(x))
    result['crest']=float(20*np.log10(np.abs(x).max()/np.sqrt((x**2).mean())))
    result['scenes']={}
    for name,scene,activity in (('read',READ,0),('think',THINK,60),('answer',ANSWER,60),('tool',TOOL,0),('hold',HOLD,0)):
        p=folder/f'{NAMES[i]}-{name}.wav'
        render(p,i,40,scene=scene,activity=activity)
        result['scenes'][name]=loudness(p)[0]
        p.unlink()
    p=folder/f'{NAMES[i]}-story.wav'
    render(p,i,'story')
    result['story']=loudness(p)
    result['harmony']=[harmony(i,s) for s in (41,42,43)]
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--keep',action='store_true')
    parser.add_argument('--only',help='one style')
    args=parser.parse_args()
    ids=[NAMES.index(args.only)] if args.only else range(len(NAMES))
    with tempfile.TemporaryDirectory() as tmp:
        folder=HERE/'build/lab' if args.keep else Path(tmp)
        with ThreadPoolExecutor(8) as pool: results=list(pool.map(lambda i:study(i,folder),ids))
    print(f"{'style':10} LUFS  LRA  peak crest | "+' '.join(f'{b:>8}' for b in BANDS)+' | wide  low |  read think answr  tool  hold | story LUFS/LRA/peak | scale chord n/s low high')
    bad=[]
    for r in results:
        h=np.array(r['harmony'])
        print(f"{r['name']:10}{r['lufs']:6.1f}{r['lra']:5.1f}{r['peak']:6.1f}{r['crest']:6.1f} | "+' '.join(f'{v:8.1f}' for v in r['bands'].values())+
              f" |{r['stereo'][0]:5.2f}{r['stereo'][1]:5.2f} |"+''.join(f'{v:6.1f}' for v in r['scenes'].values())+
              f" | {r['story'][0]:.1f} {r['story'][1]:.1f} {r['story'][2]:.1f} | {h[:,0].mean():.2f} {h[:,1].mean():.2f} {h[:,2].mean():4.1f} {h[:,3].min():.0f} {h[:,4].max():.0f}")
        rules={'loudness':abs(r['lufs']+15.5)<=1.2,'true peak':max(r['peak'],r['story'][2])<=-1,
               'story loudness':abs(r['story'][0]+16.5)<=2,'mono bass':r['stereo'][1]>.9,'mono fold-down':r['stereo'][0]>.1,
               'waiting is quieter':r['scenes']['hold']<r['lufs']-3,'in key':h[:,0].min()>.93}
        bad+=[f"{r['name']}: {k}" for k,ok in rules.items() if not ok]
    (HERE/'build/lab/report.json').write_text(json.dumps(results,indent=1,default=float),encoding='utf-8')
    if bad: raise SystemExit('FAILED\n  '+'\n  '.join(bad))
    print('PASS')


if __name__=='__main__': main()
