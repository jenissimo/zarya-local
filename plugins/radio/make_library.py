"""Grow the hand-written seeds of styles.h into the pattern library of the radio.

Every group ends up with at least fifty different one-bar phrases, and never fewer
than ten for each seed. A new phrase is a seed after a few musical edits. It must keep the
anchors of its genre (the backbeat, the four on the floor, the root on one), stay
in the range of density and syncopation of the seeds, and differ from everything
already chosen. Seeds come first in each group: the engine prefers them.
"""
import argparse
from itertools import product
from pathlib import Path
import random
import re

HERE=Path(__file__).resolve().parent
TIMES,LEAST=10,50
STEPS=16
HITS='Xxo?:'
WEIGHT=[5,1,3,1,4,1,3,1,5,1,3,1,4,1,3,1]       # metrical strength of a sixteenth
FAMILIES=('CLUB','BAND','DRIFT')
SCENES=('READ','THINK','ANSWER','CODE','TOOL','HOLD','FOLD')


def parse(text):
    """The C tables are the only source of the seeds."""
    text=re.sub(r'/\*.*?\*/','',text,flags=re.S)
    macros=dict(re.findall(r'#define (\w+)\s+("[^"]+")',text))
    names=[x.strip() for x in re.search(r'enum \{ (SYNTHWAVE[^}]*),STYLES \}',text)[1].split(',')]
    quality=[x.strip() for x in re.search(r'enum \{ (MIN,[^}]*),QUALITIES \}',text)[1].split(',')]
    rows=re.search(r'tones\[QUALITIES\]\[5\]=\{(.*?)\n\};',text,re.S)[1]
    tones={q:[int(n) for n in row.split(',') if int(n)>=0]
           for q,row in zip(quality,re.findall(r'\{([-\d,]+)\}',rows))}
    progs={}
    for name,body in re.findall(r'static const Prog (\w+)\[\]=\{(.*?)\};',text,re.S):
        progs[name]=[(int(s),tuple((int(r),q) for r,q in re.findall(r'\{(\d+),(\w+)\}',c)))
                     for s,n,c in re.findall(r'\{(\d+),(\d),\{((?:\{\d+,\w+\},?)+)\}\}',body)]
    def strings(chunk):
        for k,v in macros.items(): chunk=re.sub(rf'\b{k}\b',v,chunk)
        found=re.findall(r'"([^"]*)"',chunk)
        return list(dict.fromkeys(found))
    def table(name):
        body=re.search(rf'static const \w+ {name}\[STYLES\]=\{{(.*?)\n\}};',text,re.S)[1]
        return dict(re.findall(r'\[(\w+)\]=(\{.*?\})(?=,\n(?:\[|$)|,$)',body,re.S))
    styles,parts=table('styles'),table('parts')
    assert list(styles)==names and list(parts)==names,(list(styles),list(parts))
    result=[]
    for name in names:
        body=styles[name]
        lines=[(d,l,strings(p)) for d,l,p in re.findall(r'\{(\w+),(L\w),[^{}]*\{([^}]*)\}\}',body)]
        rhythm=strings(re.search(r'\.rhythm=\{([^}]*)\}',body)[1])
        pitched={}
        for role in ('comp','stab','arp','bass'):
            pitched[role]=strings(re.search(rf'\.{role}=\{{(.*?)\}}\}}',parts[name],re.S)[1])
        for p in [x for _,_,l in lines for x in l]+rhythm+sum(pitched.values(),[]):
            assert len(p)==STEPS,(name,p,len(p))
        result.append(dict(name=name,family=re.search(r'\.form=(\w+)',body)[1],scale=re.search(r'\.scale=(\w+)',body)[1],
                           lines=lines,rhythm=rhythm,progs=progs[re.search(r'PROGS\((\w+)\)',body)[1]],**pitched))
    return result,tones


def quota(seeds): return max(LEAST,TIMES*len(seeds))


def hits(p): return [i for i,c in enumerate(p) if c not in '.-']
def syncopation(p):
    """Longuet-Higgins and Lee: onsets followed by a stronger empty step."""
    on=set(hits(p))
    return sum(max(0,WEIGHT[(i+1)%STEPS]-WEIGHT[i]) for i in on if (i+1)%STEPS not in on)
def distance(a,b): return sum((x!=y)*(2 if (x in '.-')!=(y in '.-') else 1) for x,y in zip(a,b))


def spread(seeds,pool,count,least):
    """Farthest-point sampling. Keeps the set varied, not only distinct."""
    chosen=list(seeds)
    pool=[p for p in dict.fromkeys(pool) if p not in chosen]
    near={p:min(distance(p,q) for q in chosen) for p in pool}
    while len(chosen)<count and pool:
        # Familiar phrases first among equally different ones.
        best=max(pool,key=lambda p:(min(near[p],6),-near[p]))
        if near[best]<least: break
        pool.remove(best)
        chosen.append(best)
        for p in pool: near[p]=min(near[p],distance(p,best))
    return chosen


def grow_hits(rng,seeds,kind,model,snare):
    """Drums and melodic rhythm cells."""
    on=[set(hits(p)) for p in seeds]
    anchors=set.intersection(*on) & {i for i in range(STEPS) if WEIGHT[i]>=(3 if kind=='LH' else 4)}
    four=kind=='LK' and all(p==seeds[0] for p in seeds) and on[0]=={0,4,8,12}
    if kind=='LS': anchors=set.intersection(*on)
    if kind=='LK' and not anchors: anchors=set.intersection(*on) or {min(on[0])}
    # A kick on the backbeat is wrong unless the genre itself puts one there.
    if kind=='LK': snare=snare-set.union(*on)
    dense=[len(o) for o in on]
    least,most=max(1,min(dense)-1),min(STEPS,max(dense)+(3 if kind in ('LP','LT','LH','LS') else 2))
    sync=[syncopation(p) for p in seeds]
    levels=''.join(dict.fromkeys(''.join(seeds).replace('.','').replace('-','')))
    if kind in ('LP','LH','LT') and ':' not in levels: levels=''.join(dict.fromkeys(levels+'xo?'))
    if kind=='LK': levels='xo'
    if kind=='LS': levels='?o'
    if kind=='cell': levels='x'
    pool=[]
    for _ in range(4000):
        p=list(rng.choice(seeds).replace('-','.'))
        for _ in range(rng.randint(1,5)):
            busy=[i for i in range(STEPS) if p[i]!='.' and i not in anchors]
            free=[i for i in range(STEPS) if p[i]=='.']
            op=rng.random()
            if op<.4 and free:
                i=rng.choices(free,[model[k]+.04 for k in free])[0]
                p[i]=rng.choice(levels)
            elif op<.6 and busy: p[rng.choice(busy)]='.'
            elif op<.85 and busy:
                i=rng.choice(busy); j=(i+rng.choice([-2,-1,1,2]))%STEPS
                if p[j]=='.': p[i],p[j]='.',p[i]
            elif busy and kind!='cell': p[rng.choice(busy)]=rng.choice(levels)
        p=''.join(p)
        h=hits(p)
        if not least<=len(h)<=most or not anchors<=set(h): continue
        if kind=='LK' and snare & set(h): continue
        if four and any(p[i]!=seeds[0][i] for i in (0,4,8,12)): continue
        if kind=='LK' and any(b-a==1 and a-1 in h for a,b in zip(h,h[1:])): continue
        if kind=='cell' and (not set(h)&{0,1,2,4} or len(h)<2): continue
        if p.count(':')>2: continue
        if not min(sync)-3<=syncopation(p)<=max(sync)+4: continue
        pool.append(p)
    return pool


def events(p):
    result=[]
    for i,c in enumerate(p):
        if c=='.': continue
        if c=='-': result[-1][1]+=1
        else: result.append([i,1,c])
    return result
def write(ev):
    p=['.']*STEPS
    for i,n,c in sorted(ev):
        p[i]=c
        for k in range(i+1,min(STEPS,i+n)):
            if p[k]=='.': p[k]='-'
    # A neighbour cuts a held note short.
    out=''.join(p)
    return re.sub(r'\.-+',lambda m:'.'*len(m[0]),out)


def grow_notes(rng,seeds,kind):
    """Bass lines, riffs and chord rhythms. Lengths matter here."""
    letters={'bass':'rrrofts','comp':'xxo','acid':'rrrosbf'}[kind]
    used=set(''.join(seeds).lower())
    letters=[c for c in letters if c in used or c in 'rox'] or list(letters)
    if kind=='comp' and 'x' not in used: letters=['x']
    held=any('-' in p for p in seeds)
    first=kind=='bass' and all(p[0] in 'rR' for p in seeds)
    gap=kind=='bass' and all(p[0]=='.' for p in seeds)
    dense=[len(events(p)) for p in seeds]
    sync=[syncopation(p) for p in seeds]
    pool=[]
    for _ in range(4000):
        ev=[list(e) for e in events(rng.choice(seeds))]
        upper=any(e[2].isupper() for e in ev)
        for _ in range(rng.randint(1,4)):
            op=rng.random()
            e=rng.choice(ev) if ev else None
            if op<.28 and e and kind!='comp':
                e[2]=rng.choice(letters)
                if upper and rng.random()<.3: e[2]=e[2].upper()
            elif op<.5 and e:
                i=(e[0]+rng.choice([-2,-1,1,2]))
                if 0<=i<STEPS and all(i!=x[0] for x in ev): e[0]=i
            elif op<.68:
                i=rng.randrange(STEPS)
                if all(i!=x[0] for x in ev):
                    c=rng.choice(letters)
                    ev.append([i,rng.choice([1,2,2,4]) if held else 1,c.upper() if upper and rng.random()<.3 else c])
            elif op<.82 and len(ev)>1 and e: ev.remove(e)
            elif held and e: e[1]=max(1,e[1]+rng.choice([-2,-1,1,2,4]))
            if kind=='bass' and rng.random()<.12: ev=[x for x in ev if x[0]<14]+[[14,2 if held else 1,'a']]
        p=write(ev)
        h=hits(p)
        if not max(1,min(dense)-1)<=len(h)<=min(STEPS,max(dense)+2): continue
        if first and p[0] not in 'rR': continue
        if gap and p[0]!='.': continue
        if kind!='comp' and sum(p[i] in 'rRoO' for i in h)*2<len(h): continue
        if not min(sync)-3<=syncopation(p)<=max(sync)+4: continue
        pool.append(p)
    return pool


def grow_arps(rng,seeds):
    top=max(int(c) for p in seeds for c in p if c.isdigit())
    dense=[len(hits(p)) for p in seeds]
    floor=min(len(set(p)-{'.'}) for p in seeds)
    pool=[]
    for _ in range(4000):
        p=list(rng.choice(seeds))
        for _ in range(rng.randint(1,3)):
            op=rng.randrange(6)
            h=hits(p)
            if op==0: p=p[8:]+p[:8]
            elif op==1:
                values=[p[i] for i in h][::-1]
                for i,c in zip(h,values): p[i]=c
            elif op==2: p=[str(top-int(c)) if c.isdigit() else c for c in p]
            elif op==3 and h:
                i=rng.choice(h); p[i]=str(max(0,min(top,int(p[i])+rng.choice([-1,1,2]))))
            elif op==4 and len(h)>3: p[rng.choice(h)]='.'
            else:
                i=rng.randrange(STEPS)
                if p[i]=='.': p[i]=str(rng.randint(0,top))
        p=''.join(p)
        if not max(2,min(dense)-1)<=len(hits(p))<=max(dense)+2: continue
        if len(set(p)-{'.'})<min(3,floor): continue
        pool.append(p)
    return pool


def lead(a,b,tones):
    """Smallest total movement between two chords, by voices of the smaller one."""
    x=[(a[0]+t)%12 for t in tones[a[1]]]; y=[(b[0]+t)%12 for t in tones[b[1]]]
    return sum(min(min((p-q)%12,(q-p)%12) for q in y) for p in x)/len(x)


def grow_progs(rng,seeds,tones,scale):
    """Loops over the chords of the style, by the root motion of its own seeds."""
    chords=list(dict.fromkeys(c for _,p in seeds for c in p))
    firsts={p[0] for _,p in seeds}
    quality={}
    for r,q in chords: quality.setdefault(r,[]).append(q)
    minor=scale not in ('MAJOR','LYDIAN','MIXOLYDIAN')
    rich=any(len(tones[q])>4 for _,q in chords); seventh=any(len(tones[q])>3 for _,q in chords)
    pick=lambda three,four,five: five if rich else four if seventh else three
    low,high=pick('MIN','MIN7','MIN9'),pick('MAJ','MAJ7','MAJ9')
    # Common diatonic neighbours the seeds may not have used.
    extra=[(0,low),(3,high),(5,low),(7,low),(8,high),(10,pick('MAJ','ADD9','ADD9'))] if minor else \
          [(0,high),(2,low),(4,'MIN7' if seventh else 'MIN'),(5,high),(7,'SUS4'),(9,low)]
    if scale=='PHRYGIAN': extra=[(0,'MIN'),(1,'MAJ'),(3,'MAJ'),(8,'MAJ'),(10,'MIN'),(5,'MIN')]
    chords+=[c for c in extra if c[0] not in quality]
    steps=[s for s,_ in seeds]
    pool,score=[],{}
    for _ in range(20000):
        s,base=rng.choice(seeds)
        n=len(base)
        if n<4 and rng.random()<.6: n=4 if s<=32 else 2
        p=list((base*4)[:n])
        for _ in range(rng.randint(1,3)): p[rng.randrange(n)]=rng.choice(chords)
        if rng.random()<.25: p=p[n//2:]+p[:n//2]
        p=tuple(p)
        if n>1 and len(set(p))<2: continue
        if p[0] not in firsts and p[0][0]!=0: continue
        if not any(c[0]==0 for c in p) and not any(c[0]==0 for c in base): continue
        if any(p[i]==p[(i+1)%n]==p[(i+2)%n] for i in range(n)) and n>2: continue
        roots=[(p[(i+1)%n][0]-p[i][0])%12 for i in range(n)]
        # Tritone jumps only where the seeds have them. The loop must lead back.
        if any(m==6 for m in roots) and not any((b[(i+1)%len(b)][0]-b[i][0])%12==6 for _,b in seeds for i in range(len(b))): continue
        if roots[-1] in (1,4) and p[-1][0]!=11: continue
        move=sum(lead(p[i],p[(i+1)%n],tones) for i in range(n))/n
        if move>2.5: continue
        good=sum(m in (5,7,2,10,9,3,8) for m in roots)/n
        if good<.5 and scale!='PHRYGIAN': continue
        pool.append((s if n==len(base) or n==4 and s==32 else 16 if n==4 else s,p))
        score[pool[-1]]=good-move*.2
    pool=sorted(set(pool)-set(seeds),key=lambda x:(-score[x],x))
    chosen,seen=list(seeds),{p for _,p in seeds}
    # Best first, but take turns between opening chords.
    lanes={}
    for item in pool: lanes.setdefault(item[1][0],[]).append(item)
    while len(chosen)<quota(seeds) and any(lanes.values()):
        for lane in lanes.values():
            while lane:
                item=lane.pop(0)
                if item[1] in seen: continue
                chosen.append(item); seen.add(item[1])
                break
            if len(chosen)>=quota(seeds): break
    return chosen


# What plays while the agent is in one state: four blocks of four bars.
SCRIPTS={
 'CLUB':{
  'READ':('HC HCP KHCP KHCPB','C CP CPH CPHA','KH KHP KHPC KHPCB'),
  'THINK':('C CA CAH CAHB','CL CLA CAP CAPH','CA CAL KCA KCAHB'),
  'ANSWER':('KSHBC KSHBCL KSHPBCL KSHPBCAL','KHBCL KSHBCL KSHPBCL KSHBCAL','KSHPB KSHPBC KSHPBCL KSHPBCL'),
  'CODE':('KSHPBCALT KSHPBCALT KSHPBCAT KSHPBCALT','KSHPBCLT KSHPBCALT KSHPBAT KSHPBCALT','KSHPBCAT KSHPBCLT KSHPBCALT KSHPBCALT'),
  'TOOL':('KHPB KHPBA KSHPBA KSHPBAT','KPB KHPB KSHPB KSHPBC','HPBA KHPBA KHPBAC KSHPBAC'),
  'HOLD':('C C CA C','C CP C CP','A CA C CA'),
  'FOLD':('C CH CA CHA','CA CA CAH CAH','C CP CPA CPA')},
 'BAND':{
  'READ':('HC HCB HCB HCBP','C CH CHB CHBP','CB CBH CBHK CBHKP'),
  'THINK':('C CA CAB CABH','CB CBL CBLH CBAH','CL CLA CLAB CABH'),
  'ANSWER':('KSHBC KSHBCL KSHPBCL KSHPBCAL','KSHBCL KSHBC KSHPBCL KSHBCAL','KSHB KSHBC KSHBCL KSHPBCL'),
  'CODE':('KSHPBCALT KSHPBCALT KSHPBCAT KSHPBCALT','KSHPBCLT KSHPBCALT KSHPBCLT KSHPBCALT','KSHPBCAT KSHPBCLT KSHPBCALT KSHPBCALT'),
  'TOOL':('KSHB KSHPB KSHPBA KSHPBAC','HPB KHPB KSHPB KSHPBC','KHB KHPB KSHPBA KSHPBAT'),
  'HOLD':('C CA C CA','CB C CB C','C CP CP C'),
  'FOLD':('CB CBH CB CBA','C CA CA CAB','CH CHB CHB CHBA')},
 'DRIFT':{
  'READ':('C CP CP CPB','C C CA CAP','CB CB CBP CBPA'),
  'THINK':('CA CAB CAB CABP','CL CLB CLAB CLAB','C CA CAL CALB'),
  'ANSWER':('CBL CBLA CBLA CBLAP','CBA CBAL CBAL CBALP','CL CLB CLBA CLBAP'),
  'CODE':('KSHPBCALT KPBCALT KPBCALT KSHPBCALT','KPBCALT KPBCALT KSHPBCALT KSHPBCALT','KBCALT KPBCALT KPBCALT KSHPBCALT'),
  'TOOL':('CBA CBAP KCBAP KCBAPT','CB CBP CBPA KCBPA','BA BAP CBAP KCBAP'),
  'HOLD':('C C CA C','CB C CB C','C CP C CP'),
  'FOLD':('C CB CB CBA','CA CA CAB CAB','CB CBP CBP CBPA')}}


def grow_scripts(rng,seeds,scene,count):
    order='KSHPBCALT'
    clean=lambda b:''.join(c for c in order if c in b)
    seeds=[tuple(clean(b) for b in s.split()) for s in seeds]
    allowed=set(''.join(sum(seeds,())))
    base=set.intersection(*[set(b) for s in seeds for b in s])
    low=min(len(b) for s in seeds for b in s); high=max(len(b) for s in seeds for b in s)
    chosen=list(seeds); tries=0
    while len(chosen)<count:
        tries+=1
        assert tries<200000,(scene,len(chosen))
        s=[set(b) for b in rng.choice(seeds)]
        for _ in range(rng.randint(1,4)): s[rng.randrange(4)]^={rng.choice(sorted(allowed-base))}
        if rng.random()<.3: i,j=rng.sample(range(4),2); s[i]=set(s[j])
        size=[len(b) for b in s]
        if min(size)<low or max(size)>high: continue
        if scene in ('READ','TOOL') and size!=sorted(size): continue
        if scene=='CODE' and (size[0]<high-2 or size[3]<high-1 or min(size)<high-3): continue
        if scene=='CODE' and not all({'K','B'}<=b for b in s): continue
        if scene=='THINK' and ('K' in s[0] or any('S' in b for b in s)): continue
        if scene=='ANSWER' and sum('L' in b for b in s)<2: continue
        if any('S' in b and 'K' not in b for b in s): continue
        item=tuple(clean(b) for b in s)
        if item not in chosen: chosen.append(item)
    return chosen


# S accent, s snare, g ghost, h m l toms from high to low, k kick, c clap.
FILLS={
 'ROLL':('............s.ss','........s.s.ssss','s...s...s.s.ssss','........s..s..ss','..........c.c.cc','............gsSS'),
 'TOMS':('..........hhm.ml','............hmml','........h.h.m.l.','..........h.m.ll','........s.shhmml','............h.ml'),
 'CHOP':('........s..s.kss','..........sks.ss','........k.sgksgs','............s.gs','..........s..s.s','........sgksgksS')}


def grow_fills(rng,seeds):
    letters=sorted(set(''.join(seeds))-{'.'})
    pool=[]
    for _ in range(4000):
        p=list(rng.choice(seeds))
        for _ in range(rng.randint(1,4)):
            i=rng.randrange(6,STEPS); op=rng.random()
            if op<.45: p[i]=rng.choice(letters)
            elif op<.65: p[i]='.'
            else: j=rng.randrange(6,STEPS); p[i],p[j]=p[j],p[i]
        toms=[('hml').index(c) for c in p if c in 'hml']
        if toms!=sorted(toms): continue                       # toms walk down
        if p[15]=='.' and p[14]=='.': continue                # lead into the next bar
        late=sum(c!='.' for c in p[12:]); early=sum(c!='.' for c in p[4:8])
        if late<2 or late<early or not 3<=sum(c!='.' for c in p)<=10: continue
        pool.append(''.join(p))
    return pool


def build(source,room=False):
    styles,tones=parse(source)
    cells,progs,report=[],[],{}
    def store(items,seeds,what):
        if room:
            if len(items)<quota(seeds): print('short:',what,len(items),'of',quota(seeds),seeds)
            return ''
        assert len(items)>=quota(seeds) and len(set(items))==len(items),(what,len(items),len(seeds))
        first=len(cells); cells.extend(items)
        kind=what.split()[-1]
        a,b=report.get(kind,(0,0)); report[kind]=(a+len(seeds),b+len(items))
        return f'{{{first},{len(items)},{len(seeds)}}}'
    # How often a step is used by each kind of part, over all styles.
    model={}
    for s in styles:
        for _,l,seeds in s['lines']+[(0,'cell',s['rhythm'])]:
            for p in seeds:
                m=model.setdefault(l,[0]*STEPS)
                for i in hits(p): m[i]+=1
    model={k:[x/max(v) for x in v] for k,v in model.items()}
    out=dict(line=[],rhythm=[],comp=[],stab=[],arp=[],bass=[],prog=[])
    for s in styles:
        rng=random.Random('zarya radio '+s['name'])
        snare=set()
        for d,l,seeds in s['lines']:
            if l=='LS': snare|=set.intersection(*[set(i for i in hits(p) if p[i] in 'Xx') for p in seeds])
        row=[]
        for d,l,seeds in s['lines']:
            what=f"{s['name']} {d} drums"
            pool=grow_hits(rng,seeds,l,model[l],snare)
            row.append(store(spread(seeds,pool,quota(seeds),1),seeds,what))
        out['line'].append('{'+','.join(row+['{0,0,0}']*(9-len(row)))+'}')
        out['rhythm'].append(store(spread(s['rhythm'],grow_hits(rng,s['rhythm'],'cell',model['cell'],set()),
                                          quota(s['rhythm']),2),s['rhythm'],s['name']+' motifs'))
        for role in ('comp','stab','arp','bass'):
            seeds=s[role]
            if not seeds: out[role].append('{0,0,0}'); continue
            if role=='arp' and any(c in 'rR' for c in seeds[0]): pool=grow_notes(rng,seeds,'acid')
            elif role=='arp': pool=grow_arps(rng,seeds)
            else: pool=grow_notes(rng,seeds,'bass' if role=='bass' else 'comp')
            out[role].append(store(spread(seeds,pool,quota(seeds),1),seeds,f"{s['name']} {role}"))
        grown=grow_progs(rng,s['progs'],tones,s['scale'])
        if room and len(grown)<quota(s['progs']): print('short:',s['name'],'progressions',len(grown))
        assert room or len(grown)>=quota(s['progs']) and len(set(grown))==len(grown),(s['name'],len(grown),len(s['progs']))
        a,b=report.get('progressions',(0,0)); report['progressions']=(a+len(s['progs']),b+len(grown))
        out['prog'].append(f"{{{len(progs)},{len(grown)},{len(s['progs'])}}}")
        progs.extend(grown)
    fills=[]
    for name,seeds in FILLS.items():
        rng=random.Random('zarya fill '+name)
        fills.append(store(spread(seeds,grow_fills(rng,seeds),quota(seeds),2),seeds,name+' fills'))
    scripts,where=[],[]
    for family in FAMILIES:
        row=[]
        for scene in SCENES:
            seeds=SCRIPTS[family][scene]
            grown=grow_scripts(random.Random(f'zarya scene {family} {scene}'),seeds,scene,quota(seeds))
            row.append(f'{{{len(scripts)},{len(grown)},{len(seeds)}}}')
            scripts.extend(grown)
            a,b=report.get('scenes',(0,0)); report['scenes']=(a+len(seeds),b+len(grown))
        where.append('{'+','.join(row)+'}')
    bits={c:1<<i for i,c in enumerate('KSHPBCALT')}
    text=['/* Generated by make_library.py from styles.h. Do not edit. */',
          '#ifndef ZARYA_LIVE_LIBRARY_H','#define ZARYA_LIVE_LIBRARY_H','#include "styles.h"',
          'typedef struct { unsigned short first,count,seeds; } Range;',
          f'static const char cells[{len(cells)}][17]={{']
    text+=['    '+','.join(f'"{p}"' for p in cells[i:i+6])+',' for i in range(0,len(cells),6)]
    # "??" could start a trigraph in strict C modes.
    text=[line.replace('??','?\\?') for line in text]
    text+=['};',f'static const Prog loops[{len(progs)}]={{']
    text+=[f"    {{{s},{len(p)},{{{','.join(f'{{{r},{q}}}' for r,q in p)}}}}}," for s,p in progs]
    text+=['};',f'static const unsigned short scripts[{len(scripts)}][4]={{']
    text+=['    '+','.join('{'+','.join(str(sum(bits[c] for c in b)) for b in s)+'}' for s in scripts[i:i+5])+','
           for i in range(0,len(scripts),5)]
    text+=['};']
    for name,rows in out.items():
        size='[STYLES][9]' if name=='line' else '[STYLES]'
        text+=[f'static const Range {name}_lib{size}={{','    '+',\n    '.join(rows),'};']
    text+=['static const Range fill_lib[3]={'+','.join(fills)+'};',
           'static const Range scene_lib[3][7]={'+',\n    '.join(where)+'};','#endif','']
    return '\n'.join(text),report


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--room',action='store_true',help='show how many candidates each group has')
    parser.add_argument('--check',action='store_true',help='only compare library.h with a fresh build')
    args=parser.parse_args()
    if args.room: raise SystemExit(build((HERE/'styles.h').read_text(encoding='utf-8'),True) and None)
    text,report=build((HERE/'styles.h').read_text(encoding='utf-8'))
    path=HERE/'library.h'
    if args.check:
        if path.read_text(encoding='utf-8')!=text: raise SystemExit('library.h is stale. Run make_library.py')
    else: path.write_text(text,encoding='utf-8',newline='\n')
    for kind,(seeds,total) in sorted(report.items()): print(f'{kind:13} {seeds:4} seeds -> {total:5} phrases')
    print(f"{'total':13} {sum(a for a,_ in report.values()):4} seeds -> {sum(b for _,b in report.values()):5} phrases")
