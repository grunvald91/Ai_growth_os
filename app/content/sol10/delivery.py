"""Measurements on delivery samples and staged picture. No ASR or model calls."""
import gzip
import numpy as np
from scipy.signal import correlate, butter, sosfiltfilt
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


# A speech-band witness is less sensitive to phase and high-frequency losses
# introduced by tandem AAC. Evaluate full bandwidth as a separate witness;
# when the band carries little signal, do not discard high-frequency sound.
SPEECH_BAND = butter(4,[100,5500],btype='bandpass',fs=48000,output='sos')

def band(signal):
    return sosfiltfilt(SPEECH_BAND,signal) if len(signal)>64 else signal

def speech_features(s,x,y):
    m=features(x,y)
    g=float(x@s)/max(1e-12,float(s@s))
    if g>.05:
        target=g*s
        delivered=y-(x-target)
        f=features(target,delivered)
        m.update(speech_gain=f['gain'],speech_correlation=f['correlation'],
                 speech_spectrum=f['spectrum'],speech_relative_error=f['relative_error'])
    return m

def lost(m):
    return ((m.get('speech_gain',1)<.45 and m.get('speech_relative_error',0)>.55)
        or m['gain']<.55 or m['correlation']<.78 or m['relative_error']>.48 or m['spectrum']<.78)

def broad_loss(m):
    return m['relative_error']>.65 and (m['correlation']<.75 or m['gain']<.55 or m['gain']>1.5)

def speech_delivery(lines,start,speech,mix,decoded):
    s,x,y=map(pcm,(speech,mix,decoded))
    if len(y)<len(x)-HOP:
        return  # container checks and broad AV repair handle truncated stream
    bs,bx,by=map(band,(s,x,y))
    for line in lines:
        lo=max(0,line['audibleStartSample']-start*HOP)
        hi=min(len(s),line['audibleEndSample']-start*HOP)
        if hi<=lo:
            continue
        # A matching background-only mix is not proof of speech delivery.
        # Independently require coherence with the authenticated dry line.
        a,b,c=bs[lo:hi],bx[lo:hi],by[lo:hi]
        if rms(a)>.001:
            staged,delivered=features(a,b),features(a,c)
            if (staged['gain']<.18 or staged['correlation']<.35) and (
                    delivered['gain']<.18 or delivered['correlation']<.35):
                evidence=dict(approved_speech_in_mix=staged,approved_speech_in_delivery=delivered)
                for f in (start+lo//HOP,start+(hi-1)//HOP):
                    yield issue('speech_delivery',f,'authenticated speech present in mix and MP4',
                                evidence,'mixer',action=line['lineId'])
                continue
        bad=[]
        active=[]
        threshold=max(.001,rms(s[lo:hi])*.10)
        # 20ms windows, including partially audible boundaries. Keep the
        # original sensitivity on coherent speech in the encoded audio.
        for p in range(lo,hi,960):
            q=min(p+960,hi)
            if q-p<240 or rms(s[p:q])<threshold:
                continue
            raw=speech_features(s[p:q],x[p:q],y[p:q])
            filtered=speech_features(bs[p:q],bx[p:q],by[p:q])
            fraction=rms(bs[p:q])/max(1e-7,rms(s[p:q]))
            m=raw if fraction<.15 else filtered
            active.append(p)
            # A genuine high-frequency disappearance must also remain visible
            # in the full-band spectrum (not just a codec phase difference).
            high_loss=fraction<.6 and raw['gain']<.55 and raw['spectrum']<.75
            if lost(m) or high_loss:
                bad.append((p,dict(**m,band_fraction=fraction,full_band=raw,speech_band=filtered)))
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
    bx,by=map(band,(x,y))
    for p in range(0,len(x)-HOP+1,HOP):
        a,b=x[p:p+HOP],y[p:p+HOP]
        # Include unexpected sound in quiet intervals, and all intervals without events.
        if max(rms(a),rms(b))<.003:
            continue
        m=features(a,b)
        filtered=features(bx[p:p+HOP],by[p:p+HOP])
        fraction=rms(bx[p:p+HOP])/max(1e-7,rms(a))
        if broad_loss(m) and (broad_loss(filtered) or fraction<.15 or m['spectrum']<.70):
            yield issue('audio_delivery',plan['start']+p//HOP,'decoded audio matches staged mix',
                        dict(**m,band_fraction=fraction,speech_band=filtered),'mixer')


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
