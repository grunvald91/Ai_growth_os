"""Generate three deliberately different takes per line with SOL-04's exact hero voice."""
import argparse
from array import array
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import wave
from xml.sax.saxutils import escape

import numpy as np
from scipy.signal import butter,sosfilt,resample_poly

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'sol04'))
import voice
import performance

RATE=performance.SR
HERO='ru_dmitriy'
CUES={
 'clock-line':('Чёрт, уже девять!','Ч+ёрт, уж+е','д+евять!',[
 ('startled-emphasis','x-fast','high','fast','high',.035,0,1.),
 ('sharp-release','fast','x-high','x-fast','high',.026,0,1.),
 ('contained-urgency','fast','high','medium','high',.021,0,1.)]),
 'closing-line':('Ну только не сегодня…','Ну','т+олько не сег+одня…',[
 ('resigned-fall','fast','medium','medium','low',.170,.125,.89),
 ('wry-exhale','fast','low','fast','low',.113,.095,.92),
 ('weary-pause','medium','medium','fast','low',.215,.105,.87)])}

def need(cond,msg):
    if not cond: raise ValueError(msg)
def sha(f):
    return hashlib.sha256(f.read_bytes()).hexdigest()
def zeros(s):
    return np.zeros(round(s*RATE))
def peak(x):
    return max(1e-8,float(np.max(np.abs(x))))
def decode(raw):
    with wave.open(io.BytesIO(raw),'rb') as f:
        need(f.getnchannels()==1 and f.getsampwidth()==2 and RATE%f.getframerate()==0,'bad stage PCM')
        n=RATE//f.getframerate()
        x=np.frombuffer(f.readframes(f.getnframes()),'<i2').astype('float64')/32768
    return resample_poly(x,n,1) if n!=1 else x
def finish(x,factor):
    if factor==1:return x
    a=max(0,len(x)-round(.30*RATE))
    pos=np.arange(round(len(x)/factor)+2)
    u=np.clip((pos-a)/max(1,len(x)-a),0,1)
    phase=np.r_[0,np.cumsum((1-(1-factor)*u**1.25)[:-1])]
    y=np.interp(phase[phase<len(x)-1],np.arange(len(x)),x)
    u=np.clip((np.arange(len(y))-a)/max(1,len(y)-a-1),0,1)
    return y*(1-.26*u**1.5)
def tempo_preserve_pitch(clip,factor):
    # Pitch-preserving acceleration of the exclamation pickup, not of emphasized «девять».
    raw=subprocess.run(['ffmpeg','-nostdin','-v','error','-f','f64le','-ar',str(RATE),'-ac','1',
      '-i','pipe:0','-af',f'atempo={factor}', '-f','f64le','pipe:1'],
      input=np.ascontiguousarray(clip,dtype='<f8').tobytes(),capture_output=True,check=True,timeout=20).stdout
    out=np.frombuffer(raw,'<f8').copy()
    need(len(out)>RATE*.15,'tempo filter clipped the exclamation')
    return out

def breath(seconds,r):
    n=round(seconds*RATE)
    if not n:return np.empty(0)
    air=sosfilt(butter(2,(380,1850),btype='bandpass',fs=RATE,output='sos'),np.random.default_rng(r).standard_normal(n))
    t=np.linspace(0,1,n)
    return air*.11/peak(air)*np.sin(np.pi*t)**1.5*(1-.48*t)

def create(a):
    rows={r['id']:r for r in voice.read_plan(a.script)}
    need(set(rows)=={'opening-line',*CUES} and rows['opening-line']['text']=='В тот день он ещё не знал, что опоздает…','unexpected dialogue')
    need(all(rows[k]['text']==CUES[k][0] and rows[k]['voice']==HERO for k in CUES),'hero identity or speech changed')
    p=voice.SileroSpeechProvider(a.model)
    a.out.mkdir(exist_ok=True,parents=True);a.evidence.mkdir(exist_ok=True,parents=True)
    shutil.copyfile(a.narrator,a.out/'opening-line.wav')
    report={'voice':HERO,'narratorSha256':sha(a.narrator),'model':voice.MODEL,'modelSha256':voice.MODEL_SHA256,
            'license':'MIT','sampleRate':RATE,'reviewedByEar':False,'selection':'First designed take that fits; not an auditory ranking.','lines':{}}
    def part(text,rate,pitch):
        markup=f'<speak><prosody rate="{rate}" pitch="{pitch}">{escape(text.replace("…","..."))}</prosody></speak>'
        with p.torch.inference_mode():
            sig=p.model.apply_tts(ssml_text=markup,speaker=HERO,sample_rate=voice.SAMPLE_RATE)
        x=decode(voice.encode_pcm(p.torch,sig)[0])
        ids=np.flatnonzero(np.abs(x)>max(.0008,.0025*peak(x)))
        need(len(ids)>10,'voiceless fragment')
        y=x[max(0,ids[0]-816):min(len(x),ids[-1]+817)].copy()
        n=min(144,len(y)//4)
        y[:n]*=np.linspace(0,1,n);y[-n:]*=np.linspace(1,0,n)
        return y
    for k,(_,first,second,takes) in CUES.items():
        variants=[]
        limit=(rows[k]['window'][1]-rows[k]['window'][0])*performance.SPF
        for i,(name,rate1,pitch1,rate2,pitch2,pause,air,fall) in enumerate(takes):
            x=part(first,rate1,pitch1)
            pickup_tempo=(1.27,1.15,1.04)[i] if k=='clock-line' else 1.
            if pickup_tempo!=1:x=tempo_preserve_pitch(x,pickup_tempo)
            x*=.63/peak(x)
            y=part(second,rate2,pitch2)
            y*= (.89 if k=='clock-line' else .66)/peak(y)
            y=finish(y,fall)
            pieces=[('exhale',breath(air,141+i)),('breath-gap',zeros(.026 if air else 0)),
                    ('first',x),('acting-pause',zeros(pause)),('end',y)]
            pcm=np.concatenate([v for _,v in pieces])
            bounds=[];pos=0
            for label,v in pieces:
                if len(v):bounds.append({'kind':label,'start':pos,'end':pos+len(v)})
                pos+=len(v)
            f=a.evidence/f'{k}-{name}.wav'
            performance.write_wav(f,array('h',np.round(np.clip(pcm,-.92,.92)*32767).astype('<i2').tolist()))
            variants.append({'name':name,'file':f.name,'sha256':sha(f),'samples':len(pcm),
                'fits':len(pcm)<=limit,'pauseMs':pause*1000,'exhaleMs':air*1000,'sections':bounds,
                'prosody':[[rate1,pitch1],[rate2,pitch2]],'pickupTempo':pickup_tempo,'finalPitchContour':fall})
        chosen=next((v for v in variants if v['fits']),None)
        if chosen:shutil.copyfile(a.evidence/chosen['file'],a.out/f'{k}.wav')
        report['lines'][k]={'takes':variants,'selected':chosen,'windowSamples':limit}
    performance.json_write(a.evidence/'acting-selection.json',report)
    need(all(r['selected'] for r in report['lines'].values()),'no untruncated take fits the SOL-04 voice window')

def audit(a):
    report=json.loads((a.evidence/'acting-selection.json').read_text())
    lines={r['lineId']:r for r in json.loads((a.staged/'speech-timeline.json').read_text())['lines']}
    face=json.loads((a.staged/'facial-performance.json').read_text())['frames']['hero']
    need(lines['opening-line']['providerWavSha256']==report['narratorSha256'],'narrator source changed')
    for k in CUES:
        node=report['lines'][k];taken=node['selected'];row=lines[k]
        need(len({r['sha256'] for r in node['takes']})==3 and
             row['providerWavSha256']==taken['sha256'] and row['atempo']==1.,'retakes not distinct or selected waveform changed')
        clip=performance.ff_samples(a.staged/f'line-{k}.wav')
        visemes=performance.visemes(clip)
        need(all(face[f]['lineId']==k and face[f]['mouth']==s['mouth'] for f,s in enumerate(visemes,row['startFrame'])),'visemes do not match selected take')
        p=next(x for x in taken['sections'] if x['kind']=='acting-pause')
        begin,end=(row['startSample']+p[i] for i in ('start','end'))
        closed=[f for f in range((begin+performance.SPF-1)//performance.SPF,end//performance.SPF) if face[f]['mouth']=='closed']
        need(k!='closing-line' or bool(closed),'agreed pause not visible')
        node['verified']={'mouthFrames':len(visemes),'pauseSamples':[begin,end],'closedFrames':closed}
    performance.json_write(a.evidence/'acting-sync-proof.json',report)

if __name__=='__main__':
    p=argparse.ArgumentParser()
    for k in ('script','narrator','model','out','evidence','staged'):
        p.add_argument('--'+k,type=Path,required=k in ('out','evidence'))
    a=p.parse_args()
    audit(a) if a.staged else create(a)
