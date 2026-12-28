"""Instruments of the Classic bank: drums, basses, pads and leads, all synthesized."""
import math
import numpy as np
from scipy import signal

RATE=48_000
F = np.float32
PI2 = 2 * np.pi


def clock(seconds):
    return np.arange(round(seconds * RATE),dtype=F) / RATE


def filt(x,hz,mode='low',order=2):
    sos=signal.butter(order,hz,mode,fs=RATE,output='sos').astype(F)
    return signal.sosfilt(sos,x,axis=0)


def noise(rng,n):
    return rng.standard_normal(n,dtype=F)


def pan(x,pos):
    return x[:,None]*np.array([math.sqrt(1-pos),math.sqrt(1+pos)],dtype=F)


def hall(x,rng,seconds):
    t=clock(seconds)
    env=np.exp(-6.25*t/seconds)*np.minimum(1,t/.034)
    result=np.empty_like(x)
    for i in range(2):
        impulse=filt(filt(noise(rng,len(t)),240,'high'),4600)*env
        impulse[:950]=0
        impulse/=np.linalg.norm(impulse)
        result[:,i]=signal.oaconvolve(x[:,i]*.76+x[:,1-i]*.24,impulse)[:len(x)]
    return result


def double(x,depth):
    """Two slightly different tape delays. Keep a solid center for mono playback."""
    t=clock(len(x)/RATE)
    y=pan(x,0)*.56
    index=np.arange(len(x),dtype='i')
    for c,phase in enumerate([0.,3.14]):
        for lag,hz in [(12.,.33),(21.,.19)]:
            m=(lag+depth*np.sin((hz*PI2)*t+phase+lag))*RATE/1000
            j=m.astype('i')
            frac=m-j.astype(F)
            src=np.maximum(1,index-j)
            y[:,c]+=.31*(x[src]*(1-frac)+x[src-1]*frac)
        y[:1400,c]*=np.linspace(0,1,1400,dtype=F)
    return y


def chorus(x):
    left=double(x[:,0],3.2)
    right=double(x[:,1],3.9)
    return .38*x+.39*left+.39*right


def hz(note):
    index='C D EF G A B'.index(note[0])+(1 if '#' in note else 0)+12*(int(note[-1])+1)
    return 440*2**((index-69)/12)


def env(t,attack,release,start):
    return np.minimum(1,t/attack)*np.exp(-np.maximum(t-start,0)/release)


def finish(a,level,tail=.008):
    n=min(len(a),int(RATE*tail))
    a[-n:]*=np.linspace(1,0,n,dtype=F).reshape((n,)+(1,)*(a.ndim-1))
    return a*(level/max(float(np.abs(a).max()),1e-6))


def ep(t,frequency,*falls):
    """Phase in cycles for a tone with a stack of exponentially falling pitch transients."""
    return frequency*t+sum(delta*tau*(1-np.exp(-t/tau)) for delta,tau in falls)


def digital(x):
    """Band-limit then compand an original hit to give it some early drum-ROM grain."""
    a=signal.resample_poly(x,13,24)
    a=np.clip(a,-1,1)
    y=np.rint(127*np.sign(a)*np.log1p(31*np.abs(a))/np.log(32))/127
    b=np.sign(y)*np.expm1(np.abs(y)*np.log(32))/31
    return signal.resample_poly(b.astype(F),24,13)[:len(x)]


def drum_kick(rng):
    t=clock(.35)
    deep=np.sin(PI2*ep(t,52,(63,.023),(198,.0019))+.18)*np.exp(-t/.081)
    skin=np.sin(PI2*ep(t,97,(49,.026))+.4)*np.exp(-t/.044)
    tick=filt(noise(rng,len(t)),[740,4100],'band')*np.exp(-t/.004)
    air=filt(noise(rng,len(t)),[185,1040],'band')*np.exp(-t/.032)
    x=(deep+.29*skin+.42*tick+.17*air)*np.minimum(1,t/.00055)
    return finish(digital(np.tanh(1.46*x)),.95,.06)


def gated_snare(rng):
    t=clock(.46)
    drum=np.zeros_like(t)
    for f,amp,tau in [(176,1.18,.089),(259,.73,.053),(344,.44,.065),(505,.25,.042),(726,.17,.029)]:
        drum+=amp*np.sin(PI2*ep(t,f,(f*.17,.016)))*np.exp(-t/tau)
    noisebed=noise(rng,len(t))
    snap=filt(noisebed,[790,9600],'band')*(.29*np.exp(-t/.116)+.40*np.exp(-t/.036))
    wires=filt(noisebed,[2450,6120],'band')*env(t,.009,.075,.049)
    stick=filt(noisebed,[490,3600],'band')*np.exp(-t/.005)
    skin=.45*np.sin(PI2*ep(t,925,(1450,.0017)))*np.exp(-t/.012)
    x=np.tanh((drum+snap+.38*wires+stick+skin)*1.33)*np.minimum(1,t/.00043)
    x=digital(x)
    plate=pan(x,0)
    # The noise response grows behind the hit, then the gate falls in 43 ms.
    for i in range(2):
        ir=filt(noise(rng,len(t)),[266,5500],'band')
        ir*=np.clip((t-.016)/.044,0,1)*np.exp(-t/.207)
        ir/=np.linalg.norm(ir)
        tail=signal.fftconvolve(x,ir)[:len(x)]
        gate=np.clip((.257-t)/.043,0,1)
        plate[:,i]+=.56*np.tanh(tail*1.83)*gate
    return finish(plate,.97,.022)


def tom(rng,freq):
    t=clock(.52)
    p=ep(t,freq,(freq*.27,.018),(freq*.072,.089))
    head=np.sin(PI2*p)*np.exp(-t/.153)
    rim=.37*np.sin(PI2*(p*1.61+.21))*np.exp(-t/.106)
    shell=.27*np.sin(PI2*p*2.14)*np.exp(-t/.131)+.21*np.sin(PI2*p*3.22)*np.exp(-t/.073)
    slap=filt(noise(rng,len(t)),[410,6100],'band')*np.exp(-t/.012)
    x=(head+rim+shell+.64*slap)*np.minimum(1,t/.00068)
    return finish(digital(np.tanh(x*1.38)),.86,.048)


def cymbal(rng,decay,grit=False):
    t=clock(min(1.7,5.4*decay+.009))
    # Inharmonic clusters with independent phases, plus the noisy closing tick.
    metal=noise(rng,len(t))*.58
    for a,b in [(4213,1923),(6391,2331),(8167,971),(9257,1331),(5869,721),(10981,661)]:
        metal+=.27*np.sin(PI2*a*t+rng.random()*PI2+2*np.sin(PI2*b*t))
    tin=filt(metal,[5300 if grit else 6700,15300 if grit else 12700],'band')
    tin+=.28*filt(metal,[3510,5500],'band')
    x=tin*env(t,.0007,decay,.002)*(.85+.53*np.exp(-t/.009))
    return finish(np.tanh(x*1.46),.52)


def clap(rng):
    t=clock(.33)
    bursts=sum(np.where(t>=d,np.exp(-np.maximum(0,t-d)/.009),0) for d in (0,.012,.019,.032))
    spread=[]
    for _ in range(2):
        wire=filt(noise(rng,len(t)),[880,6700],'band')
        slap=filt(wire,[1020,1860],'band')+wire*.34
        spread.append(np.tanh(2*slap*(bursts+.73*np.exp(-t/.11))))
    return finish(np.stack(spread,axis=1),.53,.058)


def furnace_kick(rng):
    """Fast pitch drop and two stages of saturated body, oversampled at 4x."""
    t=clock(.49*4)/4
    p=ep(t,46.25,(216,.0024),(93,.012),(10,.083))
    carrier=np.sin(PI2*p)
    rattle=.17*np.sin(PI2*4.1*p+2.4*carrier)*np.exp(-t/.031)
    thud=.32*np.sin(PI2*(p*2+.08))*np.exp(-t/.075)
    attack=.63*np.sin(PI2*ep(t,712,(2900,.002)))*np.exp(-t/.0041)
    punch=carrier+rattle+thud+attack
    grind=np.tanh((punch+.09)*4.91)-.14
    grit=np.tanh((punch+.37*grind)*2.3)*np.exp(-t/.161)
    sub=carrier*np.exp(-t/.227)
    scrape=np.sin(PI2*(p*6.82+104*t)+3.1*np.sin(PI2*p*2.31))
    edge=np.tanh(6.5*(carrier+.14*scrape+.45*attack))*np.exp(-t/.087)
    x=(.58*grit+.40*sub+.36*edge)*np.minimum(1,t/.00054)
    x=signal.resample_poly(x,1,4)
    t=clock(.49)
    x+=.30*filt(noise(rng,len(t)),[1500,8100],'band')*np.exp(-t/.010)
    bite=filt(x,[265,1740],'band')
    x=.8*x+.44*np.tanh(3.8*bite)
    return finish(filt(filt(x,32,'high'),10900),1,.12)


def pressure(rng,kick,beat):
    """The low tail is a processed send from the distorted kick itself."""
    t=clock(beat*2.3)
    ir=filt(noise(rng,len(t)),[33,178],'band')
    ir*=env(t,.048,.127,.095)
    ir/=np.linalg.norm(ir)
    body=filt(signal.fftconvolve(kick,ir)[:len(t)],[36,161],'band')
    body/=np.max(np.abs(body))
    # A pair of displaced reflections gives the return its offbeat gallop.
    for offset,level in [(.43,.57),(.73,.28)]:
        lag=round(beat*RATE*offset)
        body[lag:lag+len(kick)]+=level*filt(kick,166)
    x=filt(np.tanh(3.9*body),286)
    x+=.42*filt(x,[89,218],'band')
    return finish(filt(x,33,'high'),.69,.14)


def metal(rng,f,tail,ratio):
    t=clock(.48)
    attack=np.exp(-t/.046)
    strain=np.sin(PI2*f*t*1.36+.3)*np.exp(-t/.082)
    mod=np.sin(PI2*f*ratio*t+3.7*strain)
    shell=np.sin(PI2*f*t+(7.1*attack+1.1)*mod)
    shell+=.53*np.sin(PI2*3.396*f*t+2.25*mod)+.27*np.sin(PI2*5.1*f*t)
    shell+=.35*filt(noise(rng,len(t)),[2800,9800],'band')*np.exp(-t/.008)
    x=filt(np.tanh(2.3*shell),[340,8600],'band')*env(t,.00072,tail,.004)
    return finish(x,.72,.046)


def rise(rng,length):
    t=clock(length)
    u=t/length
    x=noise(rng,len(t))
    source=filt(x,[820,3100],'band')*(1-u)+filt(x,[3600,11200],'band')*u
    return finish(source*u**1.8,.37,.073)


def osc(phase,freq):
    """Band-limit the reset edge of a saw with a two-sample polyBLEP."""
    u=phase-np.floor(phase)
    x=2*u-1
    width=freq/RATE
    x+=np.minimum(u/width-1,0)**2
    x-=np.maximum((u-1)/width+1,0)**2
    return x


def sweep(x,start,top,bright):
    # Interpolate between three cutoff bands at the note envelope rate.
    mid=np.sqrt(start*top)
    return (filt(x,start)*(1-bright)**2+filt(x,mid)*2*bright*(1-bright)+
            filt(x,top)*bright**2)


def analog_bass(f,length,accent):
    t=clock(length+.091)
    p=f*t
    pulse=osc(2*p+.18,2*f)-osc(2*p+.58+.035*np.sin(PI2*1.55*t),2*f)
    source=.42*osc(p+.48,f)+.24*osc(p*2.004+.34,2*f)+.24*pulse
    cut=np.exp(-t/.082)*(.54+.46*accent)
    voice=sweep(source,168,2470,cut)+.46*np.sin(PI2*p)
    return np.tanh(voice*1.73)*env(t,.004,.023,length)*(.86+.14*np.exp(-t/.048))


def velvet(rng,f,length,brightness):
    t=clock(length+.75)
    voices=np.zeros((len(t),2),dtype=F)
    for detune,pos in [(-10,-.74),(-3,.45),(4,-.37),(11,.71)]:
        p=f*2**(detune/1200)*t+rng.random()+.056*np.sin(PI2*rng.uniform(.25,.42)*t)
        saw=osc(p,f)
        if detune in (-3,4):
            extra=osc(p+.37+np.sin(PI2*.28*t)*.06,f)
            saw=.83*saw-.46*extra
        voices+=pan(saw,pos)
    opening=(.26+.55*brightness)*np.minimum(1,t/.31)*np.exp(-t/3.8)
    return sweep(voices*.29,555,3500,opening[:,None])*env(t,.12,.242,length)[:,None]


def solo(f,previous,length):
    t=clock(length+.31)
    # Inertia between adjacent notes and delayed vibrato soften the attack.
    delta=max(-.085*f,min(.085*f,previous-f))
    p=ep(t,f,(delta,.024))+.055*np.sin(PI2*5.13*t)*np.clip((t-.12)/.31,0,1)
    saw=.42*osc(p-.0027*f*t,f)+.44*osc(p+.0037*f*t+.23,f)+.47*osc(p+.94,f)
    saw+=.21*np.sin(PI2*.5*p+.1)
    opening=.38+.53*np.exp(-t/.091)
    x=sweep(saw,880,3920,opening)
    return x*env(t,.017,.079,length)*(.79+.21*np.exp(-t/.151))


def glass(f,strength):
    t=clock(.62)
    mod=np.sin(PI2*(f*2.005)*t)*np.exp(-t/.063)
    x=np.sin(PI2*f*t+(1.46*strength+.23)*mod)
    x+=.27*np.sin(PI2*f*1.005*t+.4)+.13*np.sin(PI2*3*f*t)*np.exp(-t/.087)
    return x*env(t,.004,.111,.009)


def rave(f,accent):
    t=clock(.43)
    p=ep(t,f,(.23*f,.019))
    pair=osc(p,f)+.82*osc(p*1.007+.22,f)+.79*osc(p*1.502+.48,f*1.5)
    fm=.72*np.sin(PI2*p*2.012+3.1*np.sin(PI2*p*3.9)*np.exp(-t/.07))
    attack=np.exp(-t/.079)
    x=sweep(np.tanh(2*(pair+fm)),350,4300,attack*(.62+.38*accent))
    return x*env(t,.002,.094,.024)


def acid(f,amount):
    t=clock(.22)
    p=f*t
    raw=osc(p+.3,f)+.23*osc(p*2.01,2*f)
    e=np.exp(-t/.061)*(.38+.62*amount)
    tone=sweep(raw,240,3740,e)
    resonance=np.sin(PI2*ep(t,352,(1800*(.3+.7*amount),.038)))
    return np.tanh(2.3*tone+.63*resonance*e)*env(t,.003,.044,.036)
