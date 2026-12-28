"""Measurements on delivery samples and staged picture. No ASR or model calls."""
import gzip
import numpy as np
from scipy.signal import correlate
from .checks import issue
from .media import pcm, rms, ff

HOP = 2000

def active_frames(signal):
    levels = np.array([rms(signal[i:i+HOP]) for i in range(0,len(signal),HOP)])
    if not len(levels):
        return []
    return (levels >= max(.001, float(np.max(levels))*.065)).tolist()


def features(expected, observed):
    # Compare like-for-like decoded mono in fixed time windows. Correlation
    # ignores harmless codec gain; residual and gain retain attenuation evidence.
    a,b = expected,observed
    if len(a)!=len(b) or not len(a):
        return dict(correlation=0.,gain=0.,relative_error=1.,spectrum=0.)
    power = float(a@a)
    actual = float(b@b)
    cross = float(a@b)
    spec = [np.abs(np.fft.rfft(x*np.hanning(len(x)))) for x in (a,b)]
    return dict(correlation=cross/max(1e-12,(power*actual)**.5),
                gain=cross/max(1e-12,power),
                relative_error=rms(b-a)/max(1e-7,rms(a)),
                spectrum=float(spec[0]@spec[1])/max(1e-12,float(np.linalg.norm(spec[0])*np.linalg.norm(spec[1]))))


def longest(values):
    run=peak=0
    for v in values:
        run=run+1 if v else 0
        peak=max(peak,run)
    return peak


def speech_delivery(lines,start,speech,mix,decoded):
    s,x,y=map(pcm,(speech,mix,decoded))
    if len(y)<len(x)-HOP:
        return  # container checks and broad AV repair handle truncated stream
    for line in lines:
        lo=max(0,line['audibleStartSample']-start*HOP)
        hi=min(len(s),line['audibleEndSample']-start*HOP)
        if hi<=lo:
            continue
        bad=[]
        active=[]
        threshold=max(.001,rms(s[lo:hi])*.10)
        # 20ms windows, including partially audible boundaries.
        for p in range(lo,hi,960):
            q=min(p+960,hi)
            if q-p<240 or rms(s[p:q])<threshold:
                continue
            m=features(x[p:q],y[p:q])
            # Estimate the portion of the approved mix coherent with the
            # independent speech stem. Subtract the corresponding background
            # from both sides, then measure whether that speech survives AAC.
            speech_window=s[p:q]
            speech_gain=float(x[p:q]@speech_window)/max(1e-12,float(speech_window@speech_window))
            if speech_gain>.05:
                target=speech_gain*speech_window
                delivered=y[p:q]-(x[p:q]-target)
                speech_features=features(target,delivered)
                m.update(speech_gain=speech_features['gain'],speech_correlation=speech_features['correlation'],
                         speech_spectrum=speech_features['spectrum'],speech_relative_error=speech_features['relative_error'])
            active.append(p)
            if (m.get('speech_gain',1)<.45 and m.get('speech_relative_error',0)>.55) or m['gain']<.55 or m['correlation']<.78 or m['relative_error']>.48 or m['spectrum']<.78:
                bad.append((p,m))
        if not active:
            continue
        if bad:
            # One strongly attenuated 20ms window or two discrepant windows.
            severe=any(m['gain']<.25 or m['correlation']<.40 for _,m in bad)
            if severe or len(bad)>=2:
                evidence=dict(active_windows=len(active),failed_windows=len(bad),
                              first_sample=start*HOP+bad[0][0],last_sample=start*HOP+bad[-1][0],
                              worst=min((m for _,m in bad),key=lambda p:p['correlation']))
                # Estimate clock error independently, with normalized sliding correlation.
                a=max(0,lo-9600); b=min(len(y),hi+9600); ref=x[lo:hi]
                search=y[a:b]
                if len(search)>=len(ref)>0:
                    power=np.cumsum(np.r_[0.,search**2])
                    c=correlate(search,ref,mode='valid',method='fft')/np.sqrt(
                      np.maximum(power[len(ref):]-power[:-len(ref)],1e-12)*max(1e-12,float(ref@ref)))
                    evidence.update(best_lag_samples=int(np.argmax(c))+a-lo,best_correlation=float(np.max(c)))
                for f in sorted({start+bad[0][0]//HOP,start+bad[-1][0]//HOP}):
                    yield issue('speech_delivery',f,'audible line matching timed mix',evidence,'mixer',action=line['lineId'])


def audio_delivery(plan,mix,decoded):
    x,y=map(pcm,(mix,decoded))
    if len(y)<len(x)-HOP:
        return
    for p in range(0,len(x)-HOP+1,HOP):
        a,b=x[p:p+HOP],y[p:p+HOP]
        # Include unexpected sound in quiet intervals, and all intervals without events.
        if max(rms(a),rms(b))<.003:
            continue
        m=features(a,b)
        if m['relative_error']>.65 and (m['correlation']<.75 or m['gain']<.55 or m['gain']>1.5):
            yield issue('audio_delivery',plan['start']+p//HOP,'decoded audio matches staged mix',m,'mixer')


SHAPE=(512,288,3)

def video_frames(path):
    raw=ff('-i',path,'-map','0:v:0','-vf','scale=288:512','-vsync','0','-pix_fmt','rgb24','-f','rawvideo','-')
    return np.frombuffer(raw,np.uint8).reshape((-1,*SHAPE))


def pack(frames):
    return gzip.compress(np.asarray(frames,dtype=np.uint8).tobytes(),compresslevel=1,mtime=0)


def unpack(blob):
    return np.frombuffer(gzip.decompress(blob),np.uint8).reshape((-1,*SHAPE))


def picture_measure(expected,actual):
    diff=np.abs(expected.astype(np.int16)-actual.astype(np.int16)).mean(axis=2)
    fine=diff.reshape(128,4,72,4).mean(axis=(1,3))
    blocks=diff.reshape(64,8,36,8).mean(axis=(1,3))
    row,col=np.unravel_index(int(np.argmax(fine)),fine.shape)
    return dict(mean=float(diff.mean()),local=float(blocks.max()),fine=float(fine.max()),
                worst_region=[int(col)*4,int(row)*4,4,4],changed_blocks=int((blocks>8).sum()))


def picture_check(start,expected,actual):
    first,second=unpack(expected),unpack(actual)
    if len(first)!=len(second):
        return
    for n,(a,b) in enumerate(zip(first,second)):
        m=picture_measure(a,b)
        if m['mean']>4 or m['local']>10 or m['fine']>14:
            yield issue('picture_delivery',start['start']+n,'rendered frame matches staged picture',m,'camera_director')
