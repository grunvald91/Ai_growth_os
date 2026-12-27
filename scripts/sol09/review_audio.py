"""Produce real, paired WAVs and measure the pinned model's controls."""
import argparse
from array import array
import asyncio
import hashlib
import json
from pathlib import Path
import tempfile

import numpy as np
from scipy.signal import correlate, find_peaks

from app.content.sol09.contracts import ROLES
from scripts.sol04.performance import ff_samples, write_wav
from scripts.sol04.voice import STRESS, SileroSpeechProvider
from scripts.sol09._baseline_speech import SpeechCache as BaselineCache
from scripts.sol09.demo import FixtureRoles, cue_input, sol05
from scripts.sol09.speech import SpeechCache, write_json

# The first five are excerpted from the approved demonstration scenarios.
EXCERPTS = [
    ('clock', 'Чёрт, уже девять!', 'испуг', 'ru_dmitriy', 'alert'),
    ('setback', 'Ну только не сегодня…', 'разочарование', 'ru_dmitriy', 'sigh'),
    ('promise', 'Успею!', 'решительность', 'ru_dmitriy', 'alert'),
    ('arrival', 'Успел!', 'облегчение', 'ru_dmitriy', 'sigh'),
    ('thanks', 'Спасибо!', 'радость', 'ru_ramilia', 'neutral'),
]
NEW = [
    ('ordinary', 'Книга лежит на верхней полке.', 'нейтральность'),
    ('unexpected', 'Как ты здесь оказался?', 'удивление'),
    ('waiting', 'Почему они всё ещё молчат?', 'тревога'),
    ('boundary', 'Хватит перебивать меня.', 'раздражение'),
    ('remains', 'У меня совсем не осталось сил.', 'усталость'),
    ('goodbye', 'Мне будет тебя не хватать.', 'грусть'),
    ('found', 'Мы нашли пропавшие ключи!', 'радость'),
]


def waveform_metrics(values):
    signal=np.asarray(values,dtype=float)
    peak=np.max(np.abs(signal))
    pitched=[]
    for start in range(0,len(signal)-1920,960):
        window=signal[start:start+1920]
        if np.sqrt(np.mean(window**2)) < .045*peak:
            continue
        window=(window-window.mean())*np.hanning(len(window))
        ac=correlate(window,window)[len(window)-1:]
        peaks,_=find_peaks(ac[96:690],height=.45*ac[0])
        if len(peaks):
            lag=int(peaks[0])+96
            pitched.append(48000/lag)
    return {'seconds':len(values)/48000,'voiced_median_hz':float(np.median(pitched)) if pitched else None,
            'voiced_windows':len(pitched),'peak_pcm':int(peak)}


async def main(model,out):
    out.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory() as work:
        root=Path(work)
        before=BaselineCache(root/'old',model,'public-fixture','voice-review')
        after=SpeechCache(root/'new',model,'public-fixture','voice-review')
        adapter=FixtureRoles()
        rows=[]
        for ident,text,emotion,voice,style in EXCERPTS+[(i,t,e,'ru_dmitriy','neutral') for i,t,e in NEW]:
            cue={'id':ident,'speaker':'voice-reader','text':text}
            approved={'emotion':emotion,'pauses':[]}
            role=ROLES['speech_performance_director']
            response=await adapter(role,{'scope_id':ident,'context':{'cue':cue_input(cue,approved),'preference':None}})
            direction=json.loads(response['output'])['performance']
            old_path,new_path=out/(ident+'-before.wav'),out/(ident+'-after.wav')
            old=await before.line(cue,{'voice':voice},{'style':style},approved,old_path)
            new=await after.line(cue,{'voice':voice},direction,approved,new_path)
            assert old['text']==new['text']==text
            rows.append({'id':ident,'text':text,'source':'approved_excerpt' if ident in {q[0] for q in EXCERPTS} else 'new',
                'requested_emotion':emotion,'mapped_emotion':new['emotion'],'applied_controls':new['prosody'],
                'unsupported':new['unsupported'],'before':{'file':old_path.name,'sha256':old['sha256'],
                **waveform_metrics(ff_samples(old_path))},'after':{'file':new_path.name,'sha256':new['sha256'],
                **waveform_metrics(ff_samples(new_path))}})
        provider=SileroSpeechProvider(model)
        probe='Мы узнали новости только вчера.'
        controls={}
        for label,rate,pitch,emphasis in [
            ('neutral','medium','medium',()),('speed-slow','slow','medium',()),('speed-fast','fast','medium',()),
            ('pitch-low','medium','low',()),('pitch-high','medium','high',()),('word-pitch','medium','medium',((3,9),)),
            ('lexical-plain','medium','medium',()),('lexical-marked','medium','medium',()),
        ]:
            provider.torch.manual_seed(733)
            text=STRESS['Чёрт, уже девять!'] if label=='lexical-marked' else 'Чёрт, уже девять!' if label=='lexical-plain' else probe
            pcm=await provider.synthesize(text,language='ru',voice='ru_dmitriy',rate=rate,pitch=pitch,emphasis=emphasis)
            path=out/('control-'+label+'.wav')
            path.write_bytes(pcm)
            controls[label]={'applied':provider.applied_prosody,'sha256':hashlib.sha256(pcm).hexdigest(),
                             **waveform_metrics(ff_samples(path))}
        base={'id':'pause','speaker':'voice-reader','text':'Подожди здесь, я сейчас вернусь.'}
        pause_path=out/'control-pcm-pause.wav'
        unpaused=await after.line(base,{'voice':'ru_dmitriy'},{'style':'neutral'},{},out/'control-pcm-no-pause.wav')
        paused=await after.line(base,{'voice':'ru_dmitriy'},{'style':'neutral'},
                               {'pauses':[{'after_word':2,'ms':450}]},pause_path)
        pcm=np.asarray(ff_samples(pause_path))
        mandatory=21600
        assert np.any(np.convolve((pcm[::100]!=0).astype(int),np.ones(mandatory//100,dtype=int),mode='valid')==0)
        observed={
            'rate_direction_measured':controls['speed-slow']['seconds']>controls['speed-fast']['seconds'],
            'pitch_direction_measured':controls['pitch-high']['voiced_median_hz']>controls['pitch-low']['voiced_median_hz'],
            'word_pitch_changed_signal':controls['word-pitch']['sha256']!=controls['neutral']['sha256'],
            'lexical_hint_changed_signal':controls['lexical-marked']['sha256']!=controls['lexical-plain']['sha256'],
            'inserted_pcm_pause_ms':450,'pcm_pause_changed_signal':paused['sha256']!=unpaused['sha256'],
        }
        write_json(out/'voice-comparison.json',{'pairs':rows,'model_controls':controls,'observed':observed,
            'notes':['Same checkpoint and seed used for controlled SSML probes.',
                     'F0 estimated from voiced windows. Lexical and contrastive accent changes need listening review.',
                     'Native emotion, controllable attack and release, and arbitrary lexical alignment are unavailable.']})
        assert observed['rate_direction_measured'] and observed['pitch_direction_measured']
        assert observed['word_pitch_changed_signal'] and observed['pcm_pause_changed_signal']

    samples=sol05.RATE*12
    clock=np.arange(samples)/sol05.RATE*24
    frames=np.arange(12*24)
    previews={}
    for zone in sol05.AMBIENCE_PROFILES:
        args=([zone]*len(frames),{zone:.85},samples,clock,frames)
        tone,info=sol05.profile_ambience(*args,715)
        duplicate,_=sol05.profile_ambience(*args,715)
        alternate,_=sol05.profile_ambience(*args,716)
        assert np.array_equal(tone,duplicate) and not np.array_equal(tone,alternate)
        pcm=np.int16(np.clip(tone.mean(axis=1)*32768,-32768,32767))
        write_wav(out/('ambience-'+zone+'.wav'),array('h',pcm.tolist()))
        spectrum=abs(np.fft.rfft(tone.mean(axis=1)))**2
        previews[zone]={'rms':sol05.rms(tone),'fraction_below_120_hz':float(sum(spectrum[:1440])/sum(spectrum)),**info}
    write_json(out/'ambience-comparison.json',previews)

    # A quiet bed and sparse high-frequency transients exercise the actual
    # loudness search and intersample headroom under the same mixer.
    master_dir=out/'mastering'
    master_dir.mkdir(exist_ok=True)
    seed=sol05.seed('mastering-regression')
    room,_=sol05.profile_ambience(['room']*len(frames),{'room':.55},samples,clock,frames,seed)
    track=room.copy()
    for excerpt,at in [('promise',.8),('arrival',3.3),('thanks',9.4)]:
        signal=np.asarray(ff_samples(out/(excerpt+'-after.wav')))/32768
        offset=round(at*48000)
        track[offset:offset+len(signal)]+=signal[:,None]
    pulse=np.sin(np.arange(32)*2.12)*.72*np.hanning(32)
    track[17333:17365]+=pulse[:,None]
    raw_path=master_dir/'unmastered.wav'
    sol05.wav(raw_path,track)
    raw=sol05.metrics(raw_path)
    gain,calibration=sol05.master_to_target(track,raw['integrated_lufs'],-15,master_dir/'scratch.wav')
    result=track*gain[:,None]
    path=master_dir/'mastered.wav'
    sol05.wav(path,result)
    measured=sol05.metrics(path)
    measured['oversampled_peak_dbtp']=sol05.db(sol05.oversampled_peak(result))
    write_json(master_dir/'regression.json',{'raw':raw,'mastered':measured,'calibration':calibration})
    assert -16<=measured['integrated_lufs']<=-14 and measured['oversampled_peak_dbtp']<=-1.3

    from foley_balance import balance, foreground_gain
    # Controlled synthetic impact underneath an actual profile. This checks
    # broadband and dominant-band recovery as well as distance perspective.
    start=48000
    rise=np.arange(7200)/48000
    impulse=.020*np.sin(2*np.pi*840*rise)*np.exp(-rise/.045)
    reference=np.zeros((samples,2))
    reference[start:start+len(impulse)]=impulse[:,None]
    kind='footstep'
    near=foreground_gain(kind,2.,'walk')
    far=foreground_gain(kind,7.,'walk')
    action=reference*near
    _,balance_report=balance(room*2,reference,action,action,
      [{'id':'sampled-step','kind':kind,'frame':24,'plannedSample':start,'onsetSample':start,'sourceDistance':2.}],48000)
    row=balance_report['events'][0]
    assert 1<far<near<foreground_gain(kind,2.,'run')
    assert row['after']['broadband_margin_db']>row['before']['actions_dbfs']-row['before']['atmosphere_dbfs']
    assert row['after']['band_margin_db']>row['before']['band_margin_db']
    assert balance_report['masked_count']==0
    write_json(out/'foley-regression.json',balance_report)




if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--model',type=Path,required=True)
    parser.add_argument('--out',type=Path,required=True)
    args=parser.parse_args()
    asyncio.run(main(args.model,args.out))
