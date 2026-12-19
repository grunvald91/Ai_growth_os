"""Recorded CC BY 4.0 no-start attempt positioned by ignition and power state, not film timecodes."""
from functools import lru_cache
import hashlib
import os
from pathlib import Path
import subprocess
import numpy as np

RATE=48000
PLATFORM='https://freesound.org/people/lonemonk/sounds/123684/'
PREVIEW='https://cdn.freesound.org/previews/123/123684_230160-hq.mp3'
LICENSE='https://creativecommons.org/licenses/by/4.0/'
SOURCE_OFF=2.19
CREDIT=f'“Chev 350 failed start.wav” by lonemonk | {PLATFORM} | CC BY 4.0 {LICENSE} | excerpted, downmixed, resampled, edited in time and mixed.'

@lru_cache(maxsize=1)
def source():
    raw=Path(os.environ['SOL05_STARTER_RECORDING']).read_bytes()
    digest=hashlib.sha256(raw).hexdigest()
    pin=os.environ.get('SOL05_STARTER_SOURCE_SHA256')
    if pin and digest!=pin:
        raise ValueError('Starter asset SHA-256 mismatch')
    p=subprocess.run(['ffmpeg','-nostdin','-v','error','-i','pipe:0','-ac','1','-ar',str(RATE),
                      '-f','f32le','pipe:1'],input=raw,capture_output=True,check=True,timeout=30)
    x=np.frombuffer(p.stdout,'<f4').copy()
    if not 3.02<len(x)/RATE<3.23 or not np.isfinite(x).all() or np.max(np.abs(x))<.07:
        raise ValueError('Recording does not match the licensed source')
    x-=np.mean(x,dtype=np.float64)
    x*=.75/max(.001,float(np.max(np.abs(x))))
    return x,digest

def metadata():
    return dict(author='lonemonk',source=PLATFORM,url=PLATFORM,previewURL=PREVIEW,
                sourceSha256=source()[1],license='CC BY 4.0',licenseURL=LICENSE,
                sourceTitle='Chev 350 failed start.wav',attribution=CREDIT,externalMedia=True,
                edit='48 kHz mono; short equal-power splice of no-start engagement and last crank cycles; real release')

def real(asset,seconds=None):
    x,_=source()
    off=round(SOURCE_OFF*RATE)
    if asset=='starter-decay':
        y=x[off:off+round(.45*RATE)].copy()
        taper=round(.14*RATE)
        y[-taper:]*=np.linspace(1,0,taper)
        return y
    n=round((.90 if seconds is None else seconds)*RATE)
    if not .2*RATE<=n<=round(2.15*RATE):
        raise ValueError('No-start crank length outside recording range')
    skip=round(.063*RATE)
    overlap=min(round(.036*RATE),n//8)
    lead=min(round(.57*RATE),n//2)
    a=x[skip:skip+lead]
    b=x[off-(n-lead+overlap):off]
    u=np.linspace(0,np.pi/2,overlap)
    y=np.r_[a[:-overlap],np.cos(u)*a[-overlap:]+np.sin(u)*b[:overlap],b[overlap:]]
    y[:48]*=np.linspace(0,1,48)
    return y.astype(np.float32)
