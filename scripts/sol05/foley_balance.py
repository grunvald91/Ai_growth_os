"""Foreground action balance on the actual arrival clock, ahead of mastering."""
import numpy as np
from scipy.signal import butter, sosfilt

# Analysis bands spanning audible transients, sole impact and handling noise.
BANDS=((150,550),(550,1600),(1600,4800))
WINDOW=.150
IMPORTANT={
    'footstep','knock','house-latch','house-door-open','house-door-close',
    'car-latch','car-door-open','car-door-close','car-handle-pull','seat-contact',
    'key-turn','starter','starter-decay','obstacle-hit','parcel-rustle','parcel-catch','parcel-transfer',
}


def _db(samples):
    return float(20*np.log10(max(1e-10,np.sqrt(np.mean(np.square(samples))))))


def _event_band(samples, boxes):
    levels=[_db(sosfilt(box,samples,axis=0)) for box in boxes]
    return int(np.argmax(levels)),levels


def foreground_gain(kind, distance, gait):
    """Keep perspective, timbre and gait dynamics. A nearby contact has a
    stronger direct component, and quiet textures retain their original gain."""
    if kind not in IMPORTANT:
        return 1.
    close=1/(1+(distance/5.5)**1.4)
    if kind=='footstep':
        return 1+close*(1.85 if gait=='run' else 1.50)
    if kind in {'parcel-rustle','parcel-transfer','house-door-open','car-door-open'}:
        return 1+.85*close
    return 1+.48*close


def balance(atmosphere, reference, actions, guide, events, rate):
    """Give each significant voice-independent action a short spectral opening.

    Floors and release times bound the attenuation. Overlapping events take
    the deepest local gain, rather than multiplying envelopes indefinitely.
    """
    boxes=[butter(2,b,fs=rate,btype='bandpass',output='sos') for b in BANDS]
    broadband=np.ones(len(atmosphere))
    bands=np.ones((len(boxes),len(atmosphere)))
    reduced=atmosphere*.57
    bed_bands=[sosfilt(box,reduced,axis=0) for box in boxes]
    report=[]
    for event in events:
        start=event.get('onsetSample')
        if event['kind'] not in IMPORTANT or start is None:
            continue
        end=min(len(atmosphere),start+round(WINDOW*rate))
        if end-start<round(.05*rate):
            continue
        window=slice(start,end)
        anchor=event['plannedSample']
        duck_end=min(len(atmosphere),anchor+round(WINDOW*rate))
        control=slice(anchor,duck_end)
        distance=event['sourceDistance']
        # A long shot is allowed a quieter direct-to-ambient balance.
        perspective=min(1.,distance/8.)
        target_broad=1.-6*perspective
        target_band=4.-5*perspective
        dominant,levels=_event_band(guide[control],boxes)
        raw=_db(guide[control])-_db(reduced[control])
        spectral=levels[dominant]-_db(bed_bands[dominant][control])
        broad_db=max(-10.,min(0.,raw-target_broad))
        selective_db=max(-12.,min(0.,spectral-broad_db-target_band))
        begin=max(0,anchor-round(.014*rate))
        release=min(len(atmosphere),duck_end+round(.25*rate))
        attack=np.sin(np.linspace(0,np.pi/2,anchor-begin))**2
        fall=np.cos(np.linspace(0,np.pi/2,release-duck_end))**2
        gate=np.concatenate((attack,np.ones(duck_end-anchor),fall))
        for curve,db in [(broadband,broad_db),(bands[dominant],selective_db)]:
            curve[begin:release]=np.minimum(curve[begin:release],10**(db*gate/20))
        report.append({'id':event['id'],'kind':event['kind'],'frame':event['frame'],'distance':distance,
            'window_ms':round(1000*(end-start)/rate,3),'dominant_band_hz':BANDS[dominant],
            'broadband_duck_db':broad_db,'spectral_duck_db':selective_db,'_window':window,'_band':dominant,
            'before':{'actions_dbfs':_db(reference[window]),'atmosphere_dbfs':_db(atmosphere[window]),
                      'band_margin_db':_db(sosfilt(boxes[dominant],reference[window],axis=0))-
                                       _db(sosfilt(boxes[dominant],atmosphere[window],axis=0))}})
    shaped=(reduced+sum(bed*(curve[:,None]-1) for bed,curve in zip(bed_bands,bands)))*broadband[:,None]
    for event in report:
        w=event.pop('_window')
        j=event.pop('_band')
        foreground,background=_db(actions[w]),_db(shaped[w])
        margin=_db(sosfilt(boxes[j],actions[w],axis=0))-_db(sosfilt(boxes[j],shaped[w],axis=0))
        event['after']={'actions_dbfs':foreground,'atmosphere_dbfs':background,
                        'broadband_margin_db':foreground-background,'band_margin_db':margin}
        event['masked']=foreground-background<-9. and margin<-6.
    return shaped,{'window_ms':150,'bed_trim_db':20*np.log10(.57),'events':report,
                   'masked_count':sum(e['masked'] for e in report)}
