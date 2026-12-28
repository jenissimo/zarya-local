"""Fit the master tone of every style to the target spectrum of its genre.

Rewrites the table `tone` in styles.h, rebuilds the bench and measures again.
The targets are shares of the energy per band in dB, full arrangement.
"""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
import subprocess
import tempfile

import numpy as np

import test_radio as t

#          sub  bass  low mid  mid  presence  air
CLUB=     (-5.0,-4.3,-8.0,-10.8,-15.5,-19.0)
TARGET=dict(
    synthwave=(-7.0,-4.0,-6.0,-10.0,-15.5,-19.5), techno=(-4.3,-4.3,-9.0,-11.5,-15.5,-18.0), house=CLUB, trance=(-5.5,-4.6,-7.5,-10.0,-14.5,-18.0),
    dnb=(-5.0,-4.8,-7.5,-10.5,-14.0,-17.5), dubstep=(-4.5,-5.5,-7.0,-10.5,-14.5,-18.5), lofi=(-7.5,-4.0,-5.5,-9.5,-18.5,-33.0),
    ambient=(-12.0,-8.0,-4.5,-5.0,-17.0,-26.0), chiptune=(-8.0,-5.0,-6.5,-8.5,-12.0,-16.0), phonk=(-4.5,-4.5,-8.5,-10.5,-15.5,-22.0),
    jazz=(-10.0,-5.0,-5.5,-8.5,-15.0,-18.0), funk=(-7.5,-4.5,-6.0,-10.0,-14.0,-17.5), disco=(-6.5,-4.3,-6.5,-10.0,-14.5,-18.0),
    dub=(-5.0,-4.0,-8.0,-10.0,-17.0,-26.0), cinematic=(-7.5,-5.0,-6.0,-9.0,-17.0,-24.0), metal=(-9.0,-5.0,-5.5,-9.5,-12.0,-17.0))
LIMIT=np.array([[-5,4],[-4,9],[-3,8]])


def measure(folder):
    def one(i):
        # Different pieces of one style must share the setting.
        found=[t.balance(t.render(folder/f'{i}-{s}.wav',i,40,seed=s)) for s in (41,52,63)]
        return np.mean([list(b.values()) for b in found],axis=0)
    with ThreadPoolExecutor(12) as pool: return np.array(list(pool.map(one,range(len(t.NAMES)))))


def write(tone):
    path=t.HERE/'styles.h'
    text=path.read_text(encoding='utf-8')
    rows=['{'+','.join(f'{v:.1f}f' for v in row)+'}' for row in tone]
    body='\n'.join('    '+','.join(rows[i:i+4])+(',' if i<12 else '') for i in range(0,16,4))
    text,n=re.subn(r'(tone\[STYLES\]\[3\]=\{\n).*?(\n\};)',lambda m:m[1]+body+m[2],text,flags=re.S)
    assert n==1
    path.write_text(text,encoding='utf-8',newline='\n')
    subprocess.run(['cmd','/c',str(t.HERE/'lab.cmd')],check=True,stdout=subprocess.DEVNULL)


def main():
    target=np.array([TARGET[n] for n in t.NAMES])
    text=(t.HERE/'styles.h').read_text(encoding='utf-8')
    block=re.search(r'tone\[STYLES\]\[3\]=\{(.*?)\n\};',text,re.S)[1]
    tone=np.array([float(x) for x in re.findall(r'-?\d+(?:\.\d+)?',re.sub(r'(\d)f',r'\1',block))]).reshape(-1,3)
    subprocess.run(['cmd','/c',str(t.HERE/'lab.cmd')],check=True,stdout=subprocess.DEVNULL)
    with tempfile.TemporaryDirectory() as tmp:
        folder=Path(tmp)
        for step in range(6):
            error=target-measure(folder)
            print(f'round {step}: mean error {np.abs(error[:,:5]).mean():.2f} dB, worst {np.abs(error[:,:5]).max():.1f} dB',flush=True)
            if step==5: break
            bass=error[:,1:2]
            # Everything is relative to the bass band, which no control moves alone.
            move=np.column_stack([error[:,0],.35*error[:,2]+.65*error[:,3],.65*error[:,4]+.35*np.clip(error[:,5],-6,6)])-bass
            move[:,2]-=move[:,1]*.75
            tone=np.clip(tone+.6*move,LIMIT[:,0],LIMIT[:,1])
            write(tone)
    for name,row,e in zip(t.NAMES,tone,error): print(f'{name:10}',np.round(row,1),'left',np.round(e,1))


if __name__=='__main__': main()
