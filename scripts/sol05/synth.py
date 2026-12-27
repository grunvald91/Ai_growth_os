"""Original seeded Foley and light instrumental score; no sampled media."""
import math
from zlib import crc32
import numpy as np
import starter

RATE=48000
TAU=2*math.pi
GROUPS={
'actions': {
'step-asphalt':(.20,'Rubber heel and asphalt grit'), 'step-walkway':(.19,'Shoe on paving stone'),
'step-interior':(.16,'Muffled carpet footfall'), 'step-other':(.2,'Shoe on packed ground'),
'house-latch':(.14,'Wooden door latch'), 'house-door-open':(.35,'Wooden hinge'),
'house-door-close':(.33,'Wooden door at jamb'), 'car-latch':(.12,'Metal door catch'),
'car-door-open':(.29,'Car hinge in motion'), 'car-handle-pull':(.14,'Interior return spring'),
'car-door-close':(.32,'Car door strikes rubber seal'), 'seat-contact':(.24,'Seat fabric and cushion'),
'key-turn':(.14,'Ignition contacts click'), 'starter':(.9,'Unlit starter continuously cranking'),
'starter-decay':(.45,'Unsuccessful starter winds down'), 'run-breath':(.64,'Short winded breaths'),
'knock':(.18,'Knuckles on wooden panel'), 'obstacle-hit':(.18,'Toe strikes curb'),
'parcel-rustle':(.23,'Cardboard moving through clothing'), 'parcel-catch':(.21,'Hands arrest cardboard'),
'parcel-transfer':(.24,'Cardboard changes grip'), 'run-cloth':(.53,'Clothes rustle while running'), 'board-cloth':(.42,'Sleeve and trousers brush cabin')},
'music':{'watch-sting':(.63,'Bright clock discovery'), 'comic-sting':(.85,'Descending comic resolution'),
         'music':(15.,'Scurrying pizzicato suspense'), 'music-relief':(15.,'Quiet returning-home motif')},
'atmosphere':{'wind':(15.,'Soft irregular wind'), 'city':(15.,'Distant street traffic'),
              'birds':(15.,'Sparse quiet birds'), 'room-air':(15.,'Unvoiced still interior air'),
              'cabin-air':(15.,'Quiet closed-cabin diffusion without an engine')}}
CATALOG={k:dict(id=k,role=role,seconds=duration,title=title,author='ServGo SOL-05 procedural synthesis',
                source='scripts/sol05/synth.py',url=None,license='Original project material; no third-party media.')
         for role,data in GROUPS.items() for k,(duration,title) in data.items()}

def select(cue,surface=None):
    if cue=='footstep':
        return {'asphalt':'step-asphalt','walkway':'step-walkway','concrete':'step-walkway',
                'car-floor':'step-interior','interior':'step-interior'}.get(surface,'step-other')
    if cue not in CATALOG:
        raise KeyError(cue)
    return cue

def search(query, role=None):
    return [k for k,m in sorted(CATALOG.items()) if (role is None or m['role']==role) and
            all(q in (k+' '+m['title']).lower() for q in query.lower().split())]

def provenance():
    external=starter.metadata()
    assets={k:{**v,**(external if k in ('starter','starter-decay') else {})} for k,v in CATALOG.items()}
    return dict(schemaVersion=1,rate=RATE,externalMedia=True,score='Original procedural composition',assets=assets)


def ambience_layer(asset, count, seed):
    """Sparse stochastic beds without regularly spaced accents or engine state."""
    r=np.random.default_rng(seed)
    t=np.arange(count)/RATE
    events=[]
    if asset=='wind':
        gust=noise(r,count,.10,.9)
        out=(.039*noise(r,count,165,770)+.054*noise(r,count,420,2450))*(.64+.23*np.tanh(gust))
    elif asset=='city':
        out=.034*noise(r,count,155,470)+.025*noise(r,count,390,1250)
        at=r.uniform(.9,3.8)
        while at<t[-1]:
            width=r.uniform(.65,1.9)
            level=r.uniform(.013,.029)
            out+=level*np.exp(-((t-at)/width)**2)*noise(r,count,230,940)
            events.append({'at':round(at,4),'width':round(width,4),'level':round(level,5)})
            at+=r.uniform(4.0,9.5)
    elif asset=='birds':
        out=np.zeros(count)
        at=r.uniform(2.0,6.8)
        while at<t[-1]:
            count_calls=int(r.integers(1,4))
            level=r.uniform(.012,.035)
            base=r.uniform(1500,3000)
            step=r.uniform(.10,.23)
            for i in range(count_calls):
                start=at+i*step
                width=r.uniform(.055,.122)
                glide=r.uniform(-820,750)
                u=np.clip((t-start)/width,0,1)
                phase=TAU*width*(base*u+glide*u*u*.5)
                out+=level*(np.sin(phase)+.10*np.sin(phase*2.013))*np.sin(math.pi*u)**2
            events.append({'at':round(at,4),'calls':count_calls,'level':round(level,5),'pitch':round(base,2)})
            at+=r.uniform(6.7,14.4)
    elif asset=='room-air':
        out=.035*noise(r,count,180,425)+.014*noise(r,count,340,960)
    elif asset=='cabin-air':
        out=.048*noise(r,count,112,330)+.012*noise(r,count,280,620)
    else:
        raise ValueError(f'Unsupported ambience layer {asset}')
    return out,events

def pulse(t, at, attack, decay):
    d=np.maximum(t-at,0)
    return -np.expm1(-d/attack)*np.exp(-d/decay)

def ring(t, at, f, decay, sweep=0):
    d=np.maximum(t-at,0)
    return np.sin(TAU*(f*d+.5*sweep*d*d))*pulse(t,at,.0008,decay)

def noise(rng,n,lo,hi):
    f=np.fft.rfftfreq(n,1/RATE)
    s=np.fft.rfft(rng.standard_normal(n))
    s*=f*f/(lo*lo+f*f)/(1+(f/hi)**4)
    a=np.fft.irfft(s,n=n)
    return a/max(np.sqrt(np.mean(a*a)),1e-8)

def pluck(t, at, midi, level, decay=.13, bell=False):
    f=440*2**((midi-69)/12)
    return level*(ring(t,at,f,decay)+.32*ring(t,at,f*(2.95 if bell else 2.003),decay*.59)+
                  .12*ring(t,at,f*(4.12 if bell else 3.004),decay*.35))

def synth(t,r,k):
    n=len(t)
    if k.startswith('step-'):
        f,hi,grit,tail={'step-asphalt':(105,3300,.23,.033),'step-walkway':(128,1900,.14,.026),
            'step-interior':(71,620,.07,.043),'step-other':(83,1660,.16,.041)}[k]
        f*=r.uniform(.88,1.12)
        toe=r.uniform(.020,.034)
        return (.28*ring(t,0,f,tail,-f)+.13*ring(t,toe,1.5*f,tail*.7)+
                noise(r,n,hi*.21,hi)*1.25*grit*(pulse(t,0,.0036,tail*.63)+.65*pulse(t,toe,.005,tail)))
    if k in ('watch-sting','comic-sting'):
        notes=([0,.103,.214],[81,88,86]) if k=='watch-sting' else ([0,.127,.252],[74,72,69])
        y=sum(pluck(t,a,m,.30,.15,k=='watch-sting') for a,m in zip(*notes))
        return y + (pluck(t,.252,45,.18,.18) if k=='comic-sting' else 0)
    if k in ('music','music-relief'):
        quiet=k=='music-relief'
        h=60/(104 if quiet else 132)/2
        bass=(48,48,43,43,45,45,41,43) if quiet else (45,45,48,47,45,50,47,43)
        melody=(72,None,67,None,69,None,65,None,67,None,64,None,62,None,67,None) if quiet else (
            69,72,None,76,77,74,None,71,72,76,None,79,77,74,None,72)
        y=np.zeros(n)
        for i in range(math.ceil((t[-1]+1/RATE)/h)):
            offset=i*h
            if i%2==0:
                y+=pluck(t,offset,bass[i//2%len(bass)],.18,.16)
            m=melody[i%len(melody)]
            if m:
                y+=pluck(t,offset+.024,m,.16*r.uniform(.88,1.12),.10)
            if i%4==3:
                y+=pluck(t,offset+.013,55,.09,.055)
        return y
    if k=='wind':
        sway=.67+.26*np.sin(TAU*.29*t+1)+.14*np.sin(TAU*.67*t)
        return sway*(.28*noise(r,n,48,440)+.074*noise(r,n,180,1180))
    if k=='city':
        body=.17*noise(r,n,38,195)+.035*noise(r,n,64,680)
        y=body*(.78+.21*np.sin(TAU*.16*t))
        for center in np.arange(.8,max(.81,t[-1]+.5),3.7):
            dt=t-center+r.uniform(-.26,.26)
            y+=np.exp(-dt*dt/.62)*(.05*np.sin(TAU*(81*t-8*np.logaddexp(0,dt*2)))+.25*body)
        return y
    if k=='room-air':
        return .25*noise(r,n,33,280)+.045*noise(r,n,210,760)
    if k=='birds':
        y=np.zeros(n)
        for at in np.arange(.12,max(.13,t[-1]),2.5):
            at+=r.uniform(0,.48)
            for i in range(r.integers(2,4)):
                width=r.uniform(.056,.097)
                u=np.clip((t-at-i*.098)/width,0,1)
                f=r.uniform(1750,2520)
                ph=TAU*width*(f*u+650*(u*u-u**3))
                y+=(.22*np.sin(ph)+.033*np.sin(2.03*ph))*np.sin(math.pi*u)**2
        return y
    if k in ('run-breath','run-cloth','board-cloth','seat-contact'):
        lo,hi,gap,tail,mag={'run-breath':(160,1330,.43,.075,.28),'run-cloth':(530,2500,.20,.035,.20),
            'board-cloth':(295,1900,.19,.059,.25),'seat-contact':(55,480,.31,.053,.31)}[k]
        mod=np.zeros(n)
        for at in np.arange(0,t[-1]+.001,gap):
            mod+=pulse(t,at+(0 if at==0 else r.uniform(0,.015)),.009,tail)
        return mag*noise(r,n,lo,hi)*mod+(.13*ring(t,0,73,.045) if k=='seat-contact' else 0)
    if k in ('knock','obstacle-hit'):
        fundamental,upper=(139,1050) if k=='knock' else (91,1500)
        return (.48*ring(t,0,fundamental*r.uniform(.94,1.06),.039)
                +.16*ring(t,0,upper,.017)+.18*noise(r,n,250,2600)*pulse(t,0,.001,.025))
    if k in ('parcel-rustle','parcel-catch','parcel-transfer'):
        impact=.24 if k=='parcel-catch' else .08
        return (impact*ring(t,0,121,.041)+.18*noise(r,n,170,2100)*pulse(t,0,.004,.046)
                +.075*noise(r,n,360,3600)*pulse(t,.029,.006,.062))
    bright=noise(r,n,760,3700)
    bass=noise(r,n,38,420)
    f=r.uniform(.93,1.07)
    def click(at):
        return .19*bright*pulse(t,at,.0006,.012)+.23*ring(t,at,1060*f,.015)+.07*ring(t,at,1670*f,.01)
    if k in ('key-turn','house-latch','car-latch','car-handle-pull'):
        return click(0)+(.67 if k=='key-turn' else .29)*click(.033)
    if k=='house-door-open':
        return .16*ring(t,0,242*f,.11,183)+.069*bass*pulse(t,0,.013,.105)
    if k=='car-door-open':
        return .15*ring(t,0,197*f,.088,162)+.20*bass*pulse(t,0,.012,.075)+.09*ring(t,.012,940*f,.055)
    car=k=='car-door-close'
    return (.53*ring(t,0,(63 if car else 112)*f,.071)+.19*ring(t,.002,(145 if car else 195)*f,.05)
            +.33*bass*pulse(t,0,.001,.052)+.65*click(.013))

def render(asset_id, seed=0, seconds=None):
    default=CATALOG[asset_id]['seconds']
    seconds=default if seconds is None else seconds
    if type(seconds) not in (int,float) or not math.isfinite(seconds) or not .02<=seconds<=120:
        raise ValueError('duration outside supported range')
    if type(seed) is not int or not 0<=seed<=0xffffffff:
        raise ValueError('invalid asset seed')
    if asset_id in ('starter','starter-decay'):
        return starter.real(asset_id,seconds)
    r=np.random.default_rng(np.random.SeedSequence([seed,crc32(asset_id.encode())]))
    t=np.arange(round(seconds*RATE),dtype=np.float64)/RATE
    y=synth(t,r,asset_id)
    fade1=max(2,min(len(y)//4,48))
    fade2=max(2,min(len(y)//4,336))
    y[:fade1]*=np.linspace(0,1,fade1)
    y[-fade2:]*=np.linspace(1,0,fade2)
    return (y*min(1,.90/max(np.max(np.abs(y)),1e-9))).astype(np.float32)
