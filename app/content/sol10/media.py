"""Decode the delivery, not the renderer preview. Optional dependencies of the SOL-09 runner."""
import io
import json
import subprocess
import tempfile
import warnings
from hashlib import sha256
from pathlib import Path

import numpy as np
from scipy.io import wavfile
from scipy.signal import correlate
from PIL import Image

from .checks import issue


def wav(samples):
    buf = io.BytesIO()
    wavfile.write(buf,48000,(np.clip(samples,-1,1)*32767).astype('<i2'))
    return buf.getvalue()


def pcm(data):
    with warnings.catch_warnings():
        warnings.simplefilter('ignore',wavfile.WavFileWarning)
        rate,x = wavfile.read(io.BytesIO(data))
    if rate!=48000:
        raise ValueError('SOL-09 clock required')
    scale = 2**(x.dtype.itemsize*8-1) if x.dtype.kind=='i' else 1
    x = x.astype(float)/scale
    return x.mean(axis=1) if x.ndim==2 else x


def ff(*args):
    return subprocess.check_output(['ffmpeg','-v','error','-xerror','-nostdin','-y',*args],
                                   stderr=subprocess.PIPE,timeout=120)


def decode_audio(path):
    # The WAV critic uses the arithmetic channel mean. FFmpeg's automatic
    # stereo-to-mono downmix can use 0.707 per channel (+3.01 dB for speech).
    # Decode both channels and use the exact same projection as pcm().
    stereo = np.frombuffer(ff('-i',path,'-map','0:a:0','-ac','2','-ar','48000','-f','f32le','-'),'<f4')
    return stereo.reshape(-1,2).mean(axis=1)

def decode(raw):
    with tempfile.TemporaryDirectory() as work:
        path = Path(work)/'master.mp4'
        path.write_bytes(raw)
        try:
            meta = json.loads(subprocess.check_output(['ffprobe','-v','error','-show_entries',
                'stream=codec_type,r_frame_rate,start_time','-of','json',path],stderr=subprocess.PIPE,timeout=30))
            streams = {s['codec_type']:s for s in meta['streams']}
            frames = np.frombuffer(ff('-i',path,'-map','0:v:0','-vf','scale=288:512','-vsync','0',
                                      '-pix_fmt','rgb24','-f','rawvideo','-'),np.uint8).reshape(-1,512,288,3)
            audio = decode_audio(path)
            return dict(frames=len(frames),samples=len(audio),fps=streams['video']['r_frame_rate'],
                        skew=float(streams['audio']['start_time'])-float(streams['video']['start_time'])),frames,audio
        except (KeyError,ValueError,subprocess.SubprocessError):
            return {'error':'decode_failed'},[],np.array([])


def frame_rows(frames):
    rows = []
    prev = None
    for i,img in enumerate(frames):
        gray = img.mean(axis=2)
        row = dict(contrast=round(float(gray.std()),3),delta=round(float(abs(gray-prev).mean()),3) if i else 0,
                   sha256=sha256(img.tobytes()).hexdigest())
        if i in (0,len(frames)//2,len(frames)-1):
            buf = io.BytesIO()
            Image.fromarray(img).save(buf,'JPEG',quality=84)
            row['jpeg_hex'] = buf.getvalue().hex()
        rows.append(row)
        prev = gray
    return rows


def container(expected,actual):
    if (actual.get('frames')!=expected or abs(actual.get('samples',0)-expected*2000)>2000 or
            actual.get('fps')!='24/1' or abs(actual['skew'])>1/24):
        yield issue('container',0,dict(frames=expected,samples=expected*2000),actual,'assembler','P0')


def rms(x):
    return float(np.mean(x*x)**.5) if len(x) else 0.


def speech(plan,line,raw,*,equivalent=False):
    f = line['startSample']//2000
    def report(cat,x,y,level='P1'):
        return issue(cat,f,x,y,'speech_director',level,line['lineId'])
    sha = sha256(raw).hexdigest()
    x = pcm(raw)
    if line['voice']!=plan['voice'] or sha in plan['other_voices']:
        yield report('voice',plan['voice'],[line['voice'],sha])
    if line['text']!=plan['text']:
        yield report('script_text',plan['text'],line['text'])
    # Verify the approved direction against the specialized SOL-09 decision,
    # not sentiment words inside the spoken text. This is a contract check,
    # not a claim that the acoustic emotion was recognized.
    from app.content.sol09.prosody import approved_emotion
    expected=approved_emotion(plan.get('emotion') or '')
    if expected is not None and (line.get('emotion')!=expected
            or approved_emotion(line.get('requestedEmotion') or '')!=expected):
        yield report('emotion_direction',expected,
                     {'directed':line.get('emotion'),'requested':line.get('requestedEmotion')})
    if len(x)<line['audibleEndSample']-line['startSample'] or rms(x)<.0001:
        yield report('clipped',line['audibleEndSample']-line['startSample'],len(x))
    if sha!=plan['sha256'] and not equivalent:
        yield report('wav_changed',plan['sha256'],sha)
    envelope = np.array([rms(x[i:i+960]) for i in range(0,len(x)-959,960)])
    active = envelope[envelope>.001]
    if len(active)>10:
        variation = float(20*np.log10(np.percentile(active,90)/np.percentile(active,10)))
        if variation<1:
            yield report('flat_delivery','amplitude variation',variation,'P2')
    rate = len(plan['text'].split())*48000/max(1,len(x))
    if rate>6:
        yield report('pace','<= 6 words/s',rate,'P2')
    if line.get('transcript') and line['transcript'].casefold()!=plan['text'].casefold():
        yield report('asr_disagreement',plan['text'],line['transcript'],'P2')


def sound(plan,cues,zones,action,bed,music,mix,decoded):
    if zones!=plan['zones']:
        yield issue('acoustics',plan['start'],sorted(set(plan['zones'])),sorted(set(zones)),'sound_designer')
    expected = {e['id']:e for e in plan['events']}
    heard = set()
    for c in cues:
        f,k = c['frame'],c['id']
        if k not in expected or k in heard:
            yield issue('extra',f,'one effect per contact',c['kind'],'sound_designer',action=k)
            continue
        heard.add(k)
        e = expected[k]
        fields = ('kind','surface','position')
        if any(c.get(field)!=e.get(field) for field in fields):
            yield issue('source',f,[e.get(x) for x in fields],[c.get(x) for x in fields],'sound_designer',action=k)
        if c['onsetSample'] is None or abs(c['onsetSample']-e['frame']*2000)>2000:
            yield issue('offset',f,e['frame']*2000,c['onsetSample'],'editor',action=k)
    a,b,m,x,y = map(pcm,(action,bed,music,mix,decoded))
    for k,e in expected.items():
        f = e['frame']
        start = (f-plan['start'])*2000
        region = slice(start,start+4800)
        levels = dict(action=rms(a[region]),bed=rms(b[region]),music=rms(m[region]),decoded=rms(y[region]))
        if k not in heard or levels['action']<1e-6 or levels['decoded']<1e-6:
            yield issue('missing_effect',f,e['kind'],levels,'sound_designer',action=k)
        elif max(levels['bed'],levels['music'])>levels['action']*10:
            yield issue('masking',f,'bed/action <= 20 dB',levels,'mixer',action=k)
        lo = max(0,start-10000)
        if len(y[lo:start+15000])>=len(x[region])>500:
            search = y[lo:start+15000]
            energy = np.cumsum(np.r_[0.,search**2])
            n = len(x[region])
            corr = correlate(search,x[region],mode='valid',method='fft') / np.sqrt(
                np.maximum(energy[n:]-energy[:-n],1e-12)*max(1e-12,np.sum(x[region]**2)))
            lag = int(np.argmax(corr))+lo-start
            if abs(lag)>2000 and max(corr)>.55:
                yield issue('mix_shift',f,'+/-2000 samples',lag,'editor',action=k)

            elif rms(x[region])>.0003 and len(y[region])==len(x[region]):
                residual = rms(y[region]-x[region])/rms(x[region])
                if residual>.55:
                    yield issue('delivery_difference',f,'mix matches AAC',residual,'mixer',action=k)


def offline_recognizer():
    # An installed library without weights must not start a network download.
    import os
    from importlib.util import find_spec
    if not find_spec('whisper'):
        return None
    configured = os.environ.get('SOL10_WHISPER_WEIGHTS')
    candidates = [Path(configured)] if configured else [
        Path.home()/'.cache'/'whisper'/(name+'.pt') for name in ('small','base','tiny')]
    weights = next((p for p in candidates if p.is_file()),None)
    if not weights:
        return None
    import whisper
    model = whisper.load_model(str(weights),device='cpu')
    def transcribe(raw):
        from scipy.signal import resample_poly
        audio = resample_poly(pcm(raw),1,3).astype('float32')
        return model.transcribe(audio,language='ru',fp16=False)['text'].strip()
    return transcribe
