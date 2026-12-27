"""CI acceptance runner. Local speech is real; role decisions are synthetic."""
from __future__ import annotations

import argparse
import asyncio
from collections import defaultdict
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

from app.content.sol07.verify import WORDS
from app.content.sol09.contracts import AudioPlan
from app.content.sol09.pipeline import Pipeline
from scripts.sol04.voice import LICENSE_URL, MODEL_URL, MODEL_SHA256, VOICES
from scripts.sol09.speech import SpeechCache, stage_dialogue, write_json

REPO=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(REPO/'scripts/sol05'))
import mix as sol05
from synth import select


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def run(*args):
    subprocess.run([str(x) for x in args],cwd=REPO,check=True,timeout=2400)


class FixtureRoles:
    """A transparent adapter for SOL-06 validation, locality and cache tests."""
    def __init__(self):
        self.calls=[]

    async def __call__(self,role,payload):
        ctx=payload['context']
        kind=role.output_field
        self.calls.append({'role':role.role,'scope':payload['scope_id']})
        if kind=='voice':
            chosen=ctx['preference'] or ctx['available'][0]
            value=dict(voice=chosen,age='adult',character='calm' if ctx['speaker']=='narrator' else 'direct',
                       pace='normal',pronunciation='ru-standard',
                       emotions=['neutral','surprised','afraid','disappointed','relieved','determined'])
        elif kind=='performance':
            tone=ctx['cue']['emotion'].casefold()
            text=ctx['cue']['text']
            if ctx['cue']['speaker']=='narrator':
                emotion,style='neutral','narrate'
            elif 'девять' in text.lower() and 'Чёрт' in text:
                emotion,style='afraid','alert'
            elif 'сегодня' in text.lower():
                emotion,style='disappointed','sigh'
            elif text=='Успею!':
                emotion,style='determined','alert'
            elif 'облегч' in tone or text in ('Всё целое!','Успел!'):
                emotion,style='relieved','sigh'
            else:
                emotion,style='neutral','neutral'
            if ctx['preference']:
                style=ctx['preference']
            value=dict(emotion=emotion,intensity=.72,style=style,pace='fast' if style=='alert' else 'normal',
                       emphasis=[],pause_policy='approved',attack='immediate',ending='falling',delay_frames=0)
        elif kind=='effect':
            value=dict(asset=ctx['catalog'][0],variant=ctx['preference'] or 0,gain=.82,character='natural',
                       condition='confirmed_event')
        elif kind=='atmosphere':
            value=dict(profile=ctx['profile'],gain=ctx['preference'] or .85)
        elif kind=='music':
            value=dict(theme='music',mood=ctx['preference'] or 'urgency',gain=.75,start='opening',
                       accent='physical_payoff',silence='during_ignition',ending='fade')
        else:
            value=dict(policy='settled_tail' if ctx['boundaries']['settled_terminal'] else 'preserve',pause='natural')
        return {'model':role.model,'provider':role.provider,'output':json.dumps({kind:value},ensure_ascii=False)}


async def decide(root,name,phase,tasks,revision=1):
    adapter=FixtureRoles()
    runner=Pipeline(root,adapter)
    args=dict(tenant='public-fixture',project=name+'-'+phase,revision=revision,tasks=tasks)
    first=await runner.run(**args)
    if first['status']!='complete':
        raise ValueError(f'Role phase {phase} failed: {first["steps"]}')
    initial=adapter.calls[:]
    adapter=FixtureRoles()
    replay=await Pipeline(root,adapter).run(**args)
    if adapter.calls or replay['results']!=first['results']:
        raise ValueError('Role replay called provider or changed results')
    return {k:next(iter(v.values())) for k,v in first['results'].items()},{
        'provider':'synthetic_fixture','phase':phase,'initial_calls':initial,'reopened_calls':adapter.calls}


def approved_lines(passport):
    return {line['id']:{**line,'fragment':fid} for fid,row in passport['fragments'].items()
            for line in row['dialogue']['lines']}


def cue_input(cue,approved):
    return {'id':cue['id'],'speaker':cue['speaker'].removeprefix('voice-'),'text':cue['text'],
            'emotion':approved.get('emotion','neutral'),'pauses':approved.get('pauses',[]),
            'pace':approved.get('pace','normal'),'addressee':approved.get('addressee'),
            'word_count':len(WORDS.findall(cue['text']))}


def sound_task(events):
    first=events[0]
    asset=select(first['kind'],first.get('surface'))
    context={'action':{k:first.get(k) for k in ('kind','surface','gait','actor_id','object_id')},
             'catalog':[asset],'preference':None}
    return ('effect-'+first['kind']+'-'+(first.get('surface') or 'any'),'action_sound_designer',
            'effect-'+first['kind']+'-'+(first.get('surface') or 'any'),context)


def build_sound_tasks(events):
    families=defaultdict(list)
    for event in events:
        # Keep each decision in the scope of one typed action and one
        # physical event family. Timestamp data never enters the request.
        families[event['action_id'],event['kind'],event.get('surface','any')].append(event)
    tasks=[]
    labels={}
    for i,group in enumerate(families.values()):
        label=f'effect-{group[0]["action_id"]}-{group[0]["kind"]}-{group[0].get("surface","any")}'
        _,role,_,ctx=sound_task(group)
        tasks.append((label,role,label,ctx))
        for event in group:
            labels[event['id']]=label
    return tasks,labels


def link(e):
    return {k:e.get(k) for k in ('fragment_id','action_id','actor_id','object_id','contact_id','frame')}


def catalog(out,tags,speech):
    report=read(out/'sound-catalog.json')
    assets=[]
    source_sha=hashlib.sha256((REPO/'scripts/sol05/synth.py').read_bytes()).hexdigest()
    for key in sorted(tags):
        v=report['library']['assets'][key]
        external=v.get('externalMedia',False)
        assets.append(dict(id=key,title=v.get('sourceTitle',v['title']),source=v['source'],url=v['url'],author=v['author'],
            license=v['license'],commercial_use='CC BY 4.0 with attribution' if external else 'Original project procedural asset',
            attribution=v.get('attribution','ServGo SOL-05'),edits=v.get('edit','Generated with seeded variation and mixed'),
            sha256=v.get('sourceSha256',source_sha)))
    for row in speech:
        assets.append(dict(id=row['wav'],title=row['lineId'],source=MODEL_URL,url=LICENSE_URL,
            author='Silero Team',license='MIT (checkpoint metadata from SOL-04)',commercial_use='Per pinned SOL-04 model license',
            attribution='Silero Team, copyright 2025-present',edits='Local synthesis of approved text, PCM resampling and gain',
            sha256=row['sha256']))
    return assets


def validate_sync(out,events,trace,bundle,manifest):
    sync=read(out/'synchronization.json')
    expected={e['id']:e for e in events}
    matched=set()
    for cue in sync['cues']:
        if cue['id'] not in expected:
            continue
        observed=expected[cue['id']]
        if cue['frame']!=observed['frame'] or cue['onsetOffsetMs'] is None or abs(cue['onsetOffsetMs'])>1000/bundle['project']['fps']:
            raise ValueError('Audible transient beyond sampled contact tolerance: '+cue['id'])
        matched.add(cue['id'])
    if matched!=expected.keys():
        raise ValueError('A verified contact disappeared from the mix')
    lines={r['lineId']:r for r in manifest['lines']}
    counts=defaultdict(int)
    for frame in trace:
        for actor,mouth in frame['mouths'].items():
            if mouth['mouth']=='closed':
                continue
            spoken=lines.get(mouth['lineId'])
            if spoken is None or spoken['actor']!=actor or not spoken['startSample']//2000<=frame['f']<(spoken['endSample']+1999)//2000:
                raise ValueError('Non-speaking actor animated or clip mouth escaped its window')
            counts[mouth['lineId']]+=1
    if any(not counts[r['lineId']] for r in lines.values() if r['actor']):
        raise ValueError('Missing audible actor mouth track')
    return {'matched_events':len(matched),'mouth_samples_by_line':dict(counts),
            'maximum_offset_ms':max((abs(x['onsetOffsetMs']) for x in sync['cues'] if x['id'] in matched),default=0)}


async def build(args):
    started=time.perf_counter()
    name,inbox,out,root=args.name,args.inputs,args.out,args.state
    out.mkdir(parents=True,exist_ok=True)
    speechdir=out/'dialogue'
    speechdir.mkdir(exist_ok=True)
    source=inbox/('courier-cta-bundle.json' if name=='courier-cta' else name+'-base-bundle.json')
    bundle=read(source)
    planfile=inbox/(name+('-base' if name in ('not-today','courier','homecoming') else '')+'-plan.json')
    passport=read(planfile)['passport']
    approved=approved_lines(passport)
    seed_project=bundle['project']
    line_defs=seed_project['dialogue']['speech']
    cast_tasks=[]
    assignments=iter(['ru_dmitriy','ru_ramilia','ru_igor','ru_roman'])
    for speaker in seed_project['dialogue']['speakers']:
        actor=speaker.get('actor','narrator')
        voice='ru_zhadyra' if actor=='narrator' else next(assignments)
        cast_tasks.append(('voice-'+actor,'voice_casting_director',actor,
                           {'speaker':actor,'character':speaker['kind'],'available':sorted(VOICES),'preference':voice}))
    cast,cast_log=await decide(root,name,'cast',cast_tasks)
    if len({v['voice'] for v in cast.values()})!=len(cast):
        raise ValueError('Distinct available cast required for controls')
    scene_by_line={c['line_id']:c for c in bundle['timing']['cues']}
    perf_tasks=[]
    for cue in line_defs:
        ident=cue['id']
        line=approved.get(ident,{})
        fid=scene_by_line[ident]['fragment_id']
        scene=passport['fragments'].get(fid,{}).get('event',{})
        previous=next((x for x in reversed(bundle['fragments']) if x['end']<=scene_by_line[ident]['start']),None)
        preceding=passport['fragments'].get(previous['fragment_id'],{}).get('event',{}).get('result') if previous else None
        context={'cue':cue_input(cue,line),'voice':cast[cue['speaker']],
                 'scene':{'fragment':fid,'cause':scene.get('cause'),'action':scene.get('action'),
                          'preceding_event':preceding,'window':scene_by_line[ident]},'preference':None}
        perf_tasks.append(('line-'+ident,'speech_performance_director',ident,context))
    performance,perf_log=await decide(root,name,'speech',perf_tasks)
    cache=SpeechCache(root/'pcm',args.model,'public-fixture',name)
    measure={}
    for cue in line_defs:
        ident=cue['id']
        measure[ident]=await cache.line(cue,cast[cue['speaker']],performance['line-'+ident],approved.get(ident,{}),
                                       speechdir/('line-'+ident+'.wav'))
    write_json(out/'voice-measurements.json',measure)
    measurements=out/'voice-measurements.json'
    measured=out/(name+'-base-bundle.json')
    run('node','scripts/sol09/retime.mjs',source,planfile,measurements,measured)
    bundle=read(measured)
    if bundle.get('status')=='timing_conflict':
        raise ValueError(json.dumps(bundle,ensure_ascii=False))
    lips,manifest=stage_dialogue(bundle,measure,speechdir)
    bundle['speechPerformance']=lips
    write_json(measured,bundle)
    resumed=SpeechCache(root/'pcm',args.model,'public-fixture',name)
    for cue in line_defs:
        ident=cue['id']
        again=await resumed.line(cue,cast[cue['speaker']],performance['line-'+ident],approved.get(ident,{}),
                                 speechdir/('line-'+ident+'.wav'))
        if again['sha256']!=measure[ident]['sha256']:
            raise ValueError('Resumed WAV differs')
    if resumed.synth_calls:
        raise ValueError('Unchanged restart synthesized speech again')

    run('node','scripts/sol08/render.mjs',out,'--project',name)
    tracefile=out/(name+'-trace.json')
    eventsfile=out/'observed-events.json'
    run('node','scripts/sol09/events.mjs',measured,tracefile,eventsfile)
    trace=read(tracefile)
    phys=read(eventsfile)
    actions,labels=build_sound_tasks(phys['events'])
    ambient=next(iter(bundle['visual']['locations'].values()))['kind']
    zones=[ambient]
    if any(bundle['visual']['props'][p]['kind']=='door' for p in bundle['visual']['props']):
        zones.append('room')
    if any(bundle['visual']['props'][p]['kind']=='car' for p in bundle['visual']['props']):
        zones.append('car')
    ambience=[('ambience-'+zone,'ambience_designer',zone,{'location':zone,'profile':zone,'preference':None})
              for zone in zones]
    music=[('score','music_editor',name+'-mix',{'beats':passport['dramaturgy']['beats'],'catalog':['music'],'preference':None})]
    editors=[]
    for index,f in enumerate(bundle['fragments']):
        fid=f['fragment_id']
        editors.append(('edit-'+fid,'audiovisual_editor',fid,{'scene':fid,
            'boundaries':{'start':f['start'],'end':f['end'],'settled_terminal':index==len(bundle['fragments'])-1,
                          'camera':[s for s in bundle['project']['camera']['shots'] if s['id']=='shot-'+fid]},
            'speech':[r for r in manifest['lines'] if scene_by_line[r['lineId']]['fragment_id']==fid],
            'protected':[e for e in phys['events'] if e['fragment_id']==fid]}))
    decisions,mix_log=await decide(root,name,'mix',actions+ambience+music+editors)
    # A standard no-music alternative and identical replay read the already
    # materialized PCM/events. They are data projections, not new tasks.
    mixout=out/'final'
    mixout.mkdir(exist_ok=True)
    picture=out/(name+'.mp4')
    (out/'ServGo-SOL-04.mp4').hardlink_to(picture) if not (out/'ServGo-SOL-04.mp4').exists() else None
    cues=[]
    for e in phys['events']:
        choice=decisions[labels[e['id']]]
        cues.append({**e,'gain':choice['gain'],'asset':choice['asset'],'variant':choice['variant']})
    score=decisions['score']
    motor=[e for e in phys['events'] if e['kind']=='starter']
    start=0
    score_anchors=[]
    for e in motor if score['silence']=='during_ignition' else ():
        if e['frame']>start:score_anchors.append((start,e['frame']))
        start=e['endFrame']
    if start<phys['frames']:score_anchors.append((start,phys['frames']))
    for i,(begin,end) in enumerate(score_anchors):
        cues.append(dict(id=f'score-{i}',kind='score-bed',frame=begin,endFrame=end,gain=score['gain']))
    for e in phys['events']:
        if score['accent']=='physical_payoff' and e['kind'] in ('parcel-catch','starter-decay'):
            cues.append(dict(id='accent-'+e['id'],kind='comic-sting',frame=e['frame'],gain=.55))
    mixer=dict(version=1,fps=phys['fps'],frames=phys['frames'],listenerFrames=phys['listenerFrames'],cues=cues)
    settings={'atmosphere':{k:decisions['ambience-'+ambient]['gain'] for k in ('wind','city','birds')},
              'music':{'music':score['gain']}}
    write_json(out/'mix-input.json',mixer)
    write_json(out/'mix-settings.json',settings)
    sol05.work(out,out/'mix-input.json',mixout,out/'mix-settings.json',target_lufs=-15)
    check=validate_sync(mixout,phys['events'],trace,bundle,manifest)
    if name=='doorstep':
        assert sum(e['kind']=='knock' for e in phys['events'])==3
        assert trace[-1]['parcel']['holder']=='customer'
        assert len({r['voice'] for r in manifest['lines']})==2
    if name.startswith('courier') and any(e['kind']=='parcel-drop' for e in phys['events']):
        raise ValueError('A captured parcel does not hit the ground')
    id_tags={x['asset'] for x in cues if 'asset' in x}|{'wind','city','birds','music'}|{x['kind'] for x in cues if x['kind']=='comic-sting'}
    speech_cues=[]
    for r in manifest['lines']:
        cue=scene_by_line[r['lineId']]
        speech_cues.append(dict(id=r['lineId'],text=r['text'],voice=r['voice'],
            link=dict(fragment_id=cue['fragment_id'],line_id=r['lineId'],actor_id=r['actor'],frame=r['startSample']//2000),
            start_sample=r['startSample'],end_sample=r['endSample'],audible_start_sample=r['audibleStartSample'],
            audible_end_sample=r['audibleEndSample'],asset=r['wav']))
    effects=[dict(id=e['id'],kind=e['kind'],link=link(e),asset=e['asset'],gain=e['gain']) for e in cues if 'asset' in e]
    def fragment_at(f):
        return next(x['fragment_id'] for x in bundle['fragments'] if x['start']<=f<x['end'])
    weather=[dict(id='ambience-'+k,asset=k,end_frame=phys['frames'],gain=decisions['ambience-'+ambient]['gain'],
                  link=dict(fragment_id=bundle['fragments'][0]['fragment_id'],frame=0)) for k in ('wind','city','birds')]
    music_cues=[dict(id=f'score-{i}',asset='music',end_frame=end,gain=score['gain'],
                     link=dict(fragment_id=fragment_at(begin),frame=begin)) for i,(begin,end) in enumerate(score_anchors)]
    audio=AudioPlan(project_id=name,revision=1,fps=phys['fps'],duration_frames=phys['frames'],
        voice_profiles=cast,speech_cues=speech_cues,action_sound_cues=effects,atmosphere_cues=weather,
        music_cues=music_cues,mix_settings={'music_enabled':True},
        synchronization_links=[x['link'] for x in [*speech_cues,*effects,*weather,*music_cues]],
        asset_references=catalog(mixout,id_tags,manifest['lines']),
        diagnostics=['Local Silero preset prosody; semantic emotion labels are direction, not acoustic validation.',
                     'Acoustic SOL-04 mouth shapes and approximate phrase activity; word alignment unavailable.',
                     'Protected action timelines preserved; only settled terminal extension permitted.'])
    write_json(out/'audio-plan.json',audio.model_dump())
    write_json(out/'role-journal.json',{'logs':[cast_log,perf_log,mix_log],'decisions':{**cast,**performance,**decisions}})
    write_json(out/'cache-and-sync.json',{**check,'initial_syntheses':cache.synth_calls,
        'initial_wav_hits':cache.hits,'restart_syntheses':resumed.synth_calls,'restart_wav_hits':resumed.hits,
        'music_off_synthesis':0,'music_off_roles':0,'seconds':time.perf_counter()-started,'manual_edits':[]})
    (mixout/'ServGo-SOL-05.mp4').replace(mixout/(name+'.mp4'))
    (mixout/'ServGo-SOL-05-no-music.mp4').replace(mixout/(name+'-no-music.mp4'))


if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--name',required=True)
    for field in ('inputs','out','state','model'):
        p.add_argument('--'+field,type=Path,required=True)
    asyncio.run(build(p.parse_args()))
