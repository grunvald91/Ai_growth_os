"""Measured local SOL-04 speech with resumable, scoped content-addressed WAVs."""
from array import array
from contextlib import redirect_stdout, redirect_stderr
import fcntl
import hashlib
import io
import json
from pathlib import Path
import tempfile

import numpy as np

from app.content.sol06.store import digest
from app.content.sol09.prosody import approved_emotion
from app.content.sol07.verify import WORDS
from scripts.sol04 import performance as sol04
from scripts.sol04.voice import MODEL_SHA256, PRESETS, STRESS, SileroSpeechProvider, read_plan

RATE=sol04.SR


def write_json(path,value):
    Path(path).write_text(json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False)+'\n',encoding='utf-8')


def pronunciation_for(text, stress):
    supplied = {hint.replace('+', '').casefold():hint.index('+') for hint in stress
                if hint.count('+') == 1 and hint.index('+')+1 < len(hint)
                and hint[hint.index('+')+1].casefold() in 'аеёиоуыэюя'}
    if not supplied:
        return STRESS.get(text, text)
    def mark(match):
        word=match.group()
        at=supplied.get(word.casefold())
        return word if at is None else word[:at]+'+'+word[at:]
    return WORDS.sub(mark,text)


def speech_parts(request):
    plain = request['text']
    marked = request['pronunciation']
    words = list(WORDS.finditer(plain))
    breaks = {x['after_word']: x['ms'] for x in request['pauses']}
    if any(i < 1 or i > len(words) for i in breaks):
        raise ValueError('Approved pause refers to a missing lexical word')
    marks = [i for i, char in enumerate(marked) if char != '+'] + [len(marked)]
    # Include any accent marker immediately before a span.
    def offset(i):
        return marks[i] - (i < len(plain) and marks[i] > 0 and marked[marks[i]-1] == '+')
    def part(start, end, pause):
        left, right = offset(start), offset(end)
        spans = tuple((offset(w.start())-left, offset(w.end())-left)
                      for i, w in enumerate(words, 1)
                      if i in request['emphasis'] and start <= w.start() < end)
        return marked[left:right], pause, spans
    start = 0
    for index, pause in sorted(breaks.items()):
        end = words[index-1].end()
        while end < len(plain) and plain[end] in ' .,!?…:;—–':
            end += 1
        yield part(start, end, pause)
        start = end
    if start < len(plain):
        yield part(start, len(plain), 0)


class SpeechCache:
    def __init__(self,root,model,tenant,project):
        self.cache=Path(root)/digest([tenant,project])
        self.cache.mkdir(parents=True,exist_ok=True)
        self.model=model
        self.provider=None
        self.synth_calls=0
        self.hits=0

    async def line(self,cue,voice,choice,approved,destination):
        style = choice['style']
        default_rate, pitch = PRESETS[style]
        rate = {'normal': 'medium', 'slow': 'slow', 'fast': 'fast'}.get(choice.get('pace'), default_rate)
        request={'voice':voice['voice'],'style':style,'text':cue['text'],'rate':rate,'pitch':pitch,
                 'emphasis':sorted(set(choice.get('emphasis', []))),
                 'pauses':approved.get('pauses',[]),'pronunciation':pronunciation_for(cue['text'],approved.get('stress',[]))}
        acoustic_request = {k:v for k,v in request.items() if k != 'style'}
        key=digest(['sol09-wav-v2',MODEL_SHA256,acoustic_request])
        path=self.cache/(key+'.wav')
        with (self.cache/(key+'.lock')).open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            checksum=path.with_suffix('.sha256')
            if path.exists() and checksum.exists() and hashlib.sha256(path.read_bytes()).hexdigest()==checksum.read_text():
                self.hits+=1
                reused=True
            else:
                reused=False
                with tempfile.TemporaryDirectory(dir=self.cache) as tmp:
                    temp=Path(tmp)
                    validated=temp/'voice.json'
                    line=dict(id=cue['id'],speaker=cue['speaker'],**{k:request[k] for k in ('voice','style','text','pronunciation')})
                    write_json(validated,{'lines':[line]})
                    read_plan(validated)
                    if self.provider is None:
                        with redirect_stdout(io.StringIO()),redirect_stderr(io.StringIO()):
                            self.provider=SileroSpeechProvider(self.model)
                    self.provider.preset=choice['style']
                    self.provider.torch.manual_seed(int(key[:8],16))
                    samples=array('h')
                    for text,pause,spans in speech_parts(request):
                        with redirect_stdout(io.StringIO()),redirect_stderr(io.StringIO()):
                            pcm=await self.provider.synthesize(text,language='ru',voice=voice['voice'],
                                                               rate=rate,pitch=pitch,emphasis=spans)
                        work=temp/'part.wav'
                        work.write_bytes(pcm)
                        samples.extend(sol04.ff_samples(work))
                        samples.extend(array('h',[0])*round(RATE*pause/1000))
                    self.synth_calls+=1
                    target=temp/'assembled.wav'
                    sol04.write_wav(target,sol04.gain(samples,peak_target=18400))
                    hashfile=temp/'checksum'
                    hashfile.write_text(hashlib.sha256(target.read_bytes()).hexdigest())
                    target.replace(path)
                    hashfile.replace(checksum)
            clip=path.read_bytes()
        destination.write_bytes(clip)
        samples=sol04.ff_samples(destination)
        features=sol04.visemes(samples)
        # Phrase activity is estimated from decoded PCM, not provider words.
        active=[i for i,f in enumerate(features) if f['mouth']!='closed']
        if not active:
            raise ValueError('No audible speech in '+cue['id'])
        return {'samples':len(samples),'asset':destination.name,'key':key,'cache_hit':reused,
                'sha256':hashlib.sha256(clip).hexdigest(),'voice':voice['voice'],
                'style':style,'prosody':{'rate':rate,'pitch':pitch,'pitch_emphasis_word_indices':request['emphasis'],
                                     'lexical_stress_supplied':request['pronunciation']!=cue['text']},
                'requested_emotion':approved.get('emotion','neutral'),'emotion':choice.get('emotion','neutral'),
                'unsupported':(['unknown_approved_emotion'] if approved_emotion(approved.get('emotion','neutral')) is None else [])
                              + ['native_emotion','independent_attack_and_ending','emotion_intensity','automatic_lexical_stress','word_alignment'],
                'pauses':request['pauses'],'text':cue['text'],'word_timings':None,
                'audible_start':active[0]*sol04.SPF,'audible_end':min(len(samples),(active[-1]+1)*sol04.SPF),
                'mouths':features}


def timestamp(n):
    ms=round(n*1000/RATE)
    s,m=divmod(ms,1000)
    minutes,s=divmod(s,60)
    return f'{minutes//60:02}:{minutes%60:02}:{s:02},{m:03}'


def stage_dialogue(bundle,measure,out):
    project=bundle['project']
    count=project['frames']*sol04.SPF
    if project['fps']!=sol04.FPS:
        raise ValueError('SOL-04 mouth analysis requires 24 fps')
    waveform=np.zeros(count,dtype=np.int16)
    speakers={s['id']:s for s in project['dialogue']['speakers']}
    tracks={s['actor']:[{'mouth':'closed','strength':0,'lineId':None,'emotion':'neutral',
                        'intensity':0,'blink':0,'gaze':[0,0]} for _ in range(project['frames'])]
            for s in speakers.values() if s['kind']=='actor'}
    rows=[]
    previous=0
    for cue in project['dialogue']['speech']:
        item=measure[cue['id']]
        actor=speakers[cue['speaker']].get('actor')
        begin=cue['start']*sol04.SPF
        samples=sol04.ff_samples(out/item['asset'])
        end=begin+len(samples)
        if begin<previous or end>count or end>cue['end']*sol04.SPF or len(samples)!=item['samples']:
            raise ValueError('Measured cue outside scheduled frame window')
        previous=end
        waveform[begin:end]=samples
        start_audible=begin+item['audible_start']
        end_audible=begin+item['audible_end']
        if not begin<=start_audible<end_audible<=end:
            raise ValueError('Invalid activity envelope')
        rows.append(dict(lineId=cue['id'],text=cue['text'],speaker=cue['speaker'],actor=actor,
            startSample=begin,endSample=end,audibleStartSample=start_audible,audibleEndSample=end_audible,
            durationSeconds=len(samples)/RATE,voice=item['voice'],wordTimings=None,
            wav=item['asset'],sha256=item['sha256'],cacheKey=item['key'],pauses=item['pauses'],
            prosody=item['prosody'],emotion=item['emotion'],requestedEmotion=item['requested_emotion'],
            unsupported=item['unsupported']))
        if actor is not None:
            for f,mouth in enumerate(item['mouths'],cue['start']):
                if mouth['mouth']!='closed':
                    tracks[actor][f]={**tracks[actor][f],'mouth':mouth['mouth'],'strength':mouth['strength'],'lineId':cue['id']}
    sol04.write_wav(out/'dialogue-mix.wav',array('h',waveform.tolist()))
    listing='\n'.join(f"{i}\n{timestamp(r['audibleStartSample'])} --> {timestamp(r['audibleEndSample'])}\n{r['text']}\n"
                      for i,r in enumerate(rows,1))
    (out/'subtitles-ru.srt').write_text(listing,encoding='utf-8')
    manifest={'fps':project['fps'],'durationFrames':project['frames'],'sampleRate':RATE,'lines':rows,
              'mouthTimingSource':'SOL-04 decoded PCM acoustic shapes, without phoneme or word alignment'}
    write_json(out/'speech-timeline.json',manifest)
    return {'version':1,'fps':project['fps'],'frames':tracks},manifest
