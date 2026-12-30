"""CI acceptance runner. Local speech is real; role decisions are synthetic."""
from __future__ import annotations

import argparse
import asyncio
import csv
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time
import shutil
from tempfile import TemporaryDirectory

from app.content.sol07.verify import WORDS
from app.content.sol09.contracts import AudioPlan
from app.content.sol09.pipeline import Pipeline
from app.content.sol09.prosody import EMOTIONS, STYLES, approved_emotion
from scripts.sol04.voice import LICENSE_URL, MODEL_URL, MODEL_SHA256, VOICES
from scripts.sol09.speech import SpeechCache, stage_dialogue, write_json
from scripts.sol09.locality import compare_revision
from scripts.sol09.media_cache import MediaCache, checksum, implementation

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
                       emotions=list(EMOTIONS))
        elif kind=='performance':
            cue = ctx['cue']
            emotion = approved_emotion(cue['emotion']) or 'neutral'
            style, pace = STYLES[emotion]
            if emotion == 'neutral' and cue['speaker'] == 'narrator':
                style = 'narrate'
            if cue['pace'] != 'normal':
                pace = cue['pace']
            if ctx['preference']:
                style = ctx['preference']
                pace = 'slow' if style == 'weary' else 'fast'
            emphasized = {word.replace('+','').casefold() for word in cue.get('stress', [])}
            emphasis = [i for i, word in enumerate(WORDS.findall(cue['text']), 1)
                        if word.casefold() in emphasized]
            value=dict(emotion=emotion,intensity=max(.15, cue.get('intensity', 70)/100),
                       style=style,pace=pace,emphasis=emphasis,pause_policy='approved',
                       attack='immediate',ending='falling',delay_frames=0)
        elif kind=='effect':
            value=dict(asset=ctx['catalog'][0],variant=ctx['preference'] or 0,gain=.82,character='natural',
                       condition='confirmed_event')
        elif kind=='atmosphere':
            value=dict(profile=ctx['profile'],gain=ctx['preference'] or .85)
        elif kind=='music':
            theme='music-relief' if ctx['preference']=='quiet' else ctx['catalog'][0]
            value=dict(theme=theme,mood=ctx['preference'] or 'urgency',gain=.75,start='opening',
                       accent='physical_payoff',silence='during_ignition',ending='fade')
        else:
            value=dict(policy='settled_tail' if ctx['boundaries']['settled_terminal'] else 'preserve',pause='natural')
        return {'model':role.model,'provider':role.provider,'output':json.dumps({kind:value},ensure_ascii=False)}


async def decide(root,name,phase,tasks,revision=1,execution=None):
    adapter,assignments=execution.select('audio',FixtureRoles()) if execution else (FixtureRoles(),None)
    runner=Pipeline(root,adapter,assignments=assignments)
    args=dict(tenant='public-fixture',project=name+'-'+phase,revision=revision,tasks=tasks)
    first=await runner.run(**args)
    if first['status']!='complete':
        raise ValueError(f'Role phase {phase} failed: {first["steps"]}')
    initial=getattr(adapter,'calls',[])[:]
    adapter,assignments=execution.select('audio',FixtureRoles()) if execution else (FixtureRoles(),None)
    before=len(getattr(adapter,'calls',[]))
    replay=await Pipeline(root,adapter,assignments=assignments).run(**args)
    reopened=getattr(adapter,'calls',[])[before:]
    if reopened or replay['results']!=first['results']:
        raise ValueError('Role replay called provider or changed results')
    return {k:next(iter(v.values())) for k,v in first['results'].items()},{
        'provider':'synthetic_fixture','phase':phase,'initial_calls':initial,'reopened_calls':reopened}


def approved_lines(passport):
    return {line['id']:{**line,'fragment':fid} for fid,row in passport['fragments'].items()
            for line in row['dialogue']['lines']}


def cue_input(cue,approved):
    return {'id':cue['id'],'speaker':cue['speaker'].removeprefix('voice-'),'text':cue['text'],
            'emotion':approved.get('emotion','neutral'),'pauses':approved.get('pauses',[]),
            'intensity':approved.get('intensity',70),'stress':approved.get('stress',[]),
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


def table(path,rows,fields):
    with path.open('w',encoding='utf-8',newline='') as stream:
        writer=csv.DictWriter(stream,fieldnames=fields,extrasaction='ignore')
        writer.writeheader()
        writer.writerows(rows)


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


async def edit_timing(root,name,out,bundle,measure,performance,observations,revision,execution=None):
    cues=bundle['timing']['cues']
    by_id={s['id']:s for s in bundle['project']['dialogue']['speech']}
    tasks=[]
    anchors={}
    final=bundle['project']['staging']['actions'][-1]
    settled=final['type'] in ('parcel-transfer','set-gate') or (
        final['type']=='pose' and final.get('to') in ('stand','seated-gesture'))
    for i,scene in enumerate(bundle['fragments']):
        fid=scene['fragment_id']
        contact=[e for e in observations['events'] if e['fragment_id']==fid]
        local=[]
        for c in cues:
            ident=c['line_id']
            if c['fragment_id']!=fid and c.get('after_fragment_id')!=fid:
                continue
            cue=by_id[ident]
            samples=measure[ident]['samples']
            local.append({'line_id':ident,'samples_48k':samples})
            if c['kind']!='line':
                continue
            roles=performance['line-'+ident]
            if cue['speaker']=='voice-narrator':
                continue
            anchor=scene['start']
            watch=observations['anchors']['watch']
            transfer=observations['anchors']['transferred']
            if watch and watch['fragment_id']==fid and len([x for x in cues if x['fragment_id']==fid])==1:
                anchor=max(anchor,watch['frame'])
            if transfer and transfer['fragment_id']==fid:
                anchor=max(anchor,transfer['frame'])
            anchors[ident]=anchor+roles['delay_frames']
        tasks.append(('edit-'+fid,'audiovisual_editor',fid,{'scene':fid,
            'boundaries':{'start':scene['start'],'end':scene['end'],
                          'settled_terminal':settled and i==len(bundle['fragments'])-1,
                          'camera':[s for s in bundle['project']['camera']['shots'] if s['id']=='shot-'+fid]},
            'speech':local,'protected':contact+bundle['timing']['protected_intervals']}))
    decisions,journal=await decide(root,name,'edit',tasks,revision,execution)
    final_key='edit-'+bundle['fragments'][-1]['fragment_id']
    path=out/'edit-timing.json'
    write_json(path,{'anchors':anchors,'terminalPolicy':decisions[final_key]['policy'],'decisions':decisions})
    return path,journal,tasks


async def build(args, *, change=None, revision=1, roles_root=None, music_enabled=True, frame_cache=False,execution=None):
    started=time.perf_counter()
    name,inbox,out,root=args.name,args.inputs,args.out,args.state
    roles_root=roles_root or root
    media=MediaCache(root/'media','public-fixture',name)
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
        if change=='voice' and not cast_tasks:
            voice='ru_roman'
        cast_tasks.append(('voice-'+actor,'voice_casting_director',actor,
                           {'speaker':actor,'character':speaker['kind'],'available':sorted(VOICES),'preference':voice}))
    cast,cast_log=await decide(roles_root,name,'cast',cast_tasks,revision,execution)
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
        if change=='intonation' and not perf_tasks:
            context['preference']='alert'
        elif change=='cta-duration' and ident=='line-cta':
            context['preference']='weary'
        perf_tasks.append(('line-'+ident,'speech_performance_director',ident,context))
    performance,perf_log=await decide(roles_root,name,'speech',perf_tasks,revision,execution)
    cache=SpeechCache(root/'pcm',args.model,'public-fixture',name)
    async def get_line(cue,checkpoint):
        ident=cue['id']
        return await checkpoint.line(cue,cast[cue['speaker']],performance['line-'+ident],approved.get(ident,{}),
                                     speechdir/('line-'+ident+'.wav'))
    seeded=0
    if name=='courier-cta' and revision==1:
        # The two original lines are the prior revision. The CTA revision
        # must retain their exact cached PCM and synthesize only its new cue.
        old=read(inbox/'courier-base-bundle.json')['project']['dialogue']['speech']
        old_text={c['id']:c['text'] for c in old}
        for cue in line_defs:
            if cue['id'] in old_text:
                assert old_text[cue['id']]==cue['text']
                await get_line(cue,cache)
        seeded=cache.synth_calls
    measure={cue['id']:await get_line(cue,cache) for cue in line_defs}
    if name=='courier-cta' and revision==1 and (cache.synth_calls-seeded!=1 or cache.hits!=len(line_defs)-1):
        raise ValueError('CTA revision invalidated an existing speech WAV')
    write_json(out/'voice-measurements.json',measure)
    measurements=out/'voice-measurements.json'
    measured=out/(name+'-base-bundle.json')
    probe_dir=out/'preflight'
    probe_dir.mkdir(exist_ok=True)
    probe_bundle=probe_dir/(name+'-base-bundle.json')
    write_json(probe_bundle,{**bundle,'captureAudio':True})
    probe_events=probe_dir/'events.json'
    trace_name=name+'-trace.json'
    render_version=implementation(REPO,'scripts/sol02','scripts/sol03','scripts/sol04','scripts/sol08')
    probe_inputs={'bundle':checksum(probe_bundle),'renderer':render_version,
                  'events':checksum(REPO/'scripts/sol09/events.mjs')}
    physical_name=name+'-physical-bundle.json'
    clearance_name=name+'-carry-clearance.json'
    required_probe={trace_name,'events.json',physical_name,name+'-foot-support.json'}
    if any(p['kind']=='parcel' for p in bundle['visual']['props'].values()):
        required_probe.add(clearance_name)
    def probe_stage():
        run('node','scripts/sol08/render.mjs',probe_dir,'--project',name,'--trace-only')
        run('node','scripts/sol09/events.mjs',probe_dir/physical_name,probe_dir/trace_name,probe_events)
        return required_probe
    preflight=media.materialize('preflight',probe_inputs,probe_dir,required_probe,probe_stage)
    bundle=read(probe_dir/physical_name)
    edit_file,edit_log,_=await edit_timing(roles_root,name,out,bundle,measure,performance,read(probe_events),revision,execution)
    run('node','scripts/sol09/retime.mjs',probe_dir/physical_name,planfile,measurements,measured,edit_file)
    bundle=read(measured)
    if bundle.get('status')=='timing_conflict':
        raise ValueError(json.dumps(bundle,ensure_ascii=False))
    lips,manifest=stage_dialogue(bundle,measure,speechdir)
    bundle['speechPerformance']=lips
    bundle['reviewCamera']=True
    bundle['measuredDialogue']=[{'line':r['lineId'],'actor':r['actor'],'start':r['audibleStartSample']//2000,
                                 'end':(r['audibleEndSample']+1999)//2000} for r in manifest['lines'] if r['actor'] is not None]
    write_json(out/'final-reaction.json',bundle['timing']['final_reaction'])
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

    picture_files={name+'.mp4',trace_name,name+'-contact-sheet.png',name+'-visibility-review.json',
                   physical_name,name+'-foot-support.json'}
    if clearance_name in required_probe:
        picture_files.add(clearance_name)
    render_inputs={'world':bundle['project']['world'],'staging':bundle['project']['staging'],
                   'camera':bundle['project']['camera'],'frames':bundle['project']['frames'],'visual':bundle['visual'],
                   'measured_dialogue':bundle['measuredDialogue'],'mouths':lips,'renderer':render_version,
                   'camera_review_policy':bundle.get('cameraReviewPolicy','accepted-v1')}
    if frame_cache:
        picture_files.add(name+'-frame-cache.json')
        render_inputs['frame_cache']=True
    def picture_stage():
        extra=['--frame-cache',str(media.scope/'lossless-frames')] if frame_cache else []
        run('node','scripts/sol08/render.mjs',out,'--project',name,*extra)
        return picture_files
    picture_receipt=media.materialize('picture',render_inputs,out,picture_files,picture_stage)
    tracefile=out/trace_name
    eventsfile=out/'observed-events.json'
    run('node','scripts/sol09/events.mjs',measured,tracefile,eventsfile)
    trace=read(tracefile)
    comparison=read(probe_dir/trace_name)
    motion_fields=('physical','parcel','objects','actions')
    for rendered,reference in zip(trace,comparison):
        if any(rendered[field]!=reference[field] for field in motion_fields):
            raise ValueError(f'Camera or dialogue changed approved action at frame {rendered["f"]}')
    write_json(out/'unchanged-motion.json',{'checked_frames':min(len(trace),len(comparison)),
                                            'fields':motion_fields,'baseline':'SOL-08 compiled staging'})
    phys=read(eventsfile)
    actions,labels=build_sound_tasks(phys['events'])
    ambient=next(iter(bundle['visual']['locations'].values()))['kind']
    exterior=ambient if ambient in ('yard','street') else 'yard'
    zones=list(dict.fromkeys((ambient,exterior)))
    if any(bundle['visual']['props'][p]['kind']=='door' for p in bundle['visual']['props']):
        zones.extend([] if 'room' in zones else ['room'])
    if any(bundle['visual']['props'][p]['kind']=='car' for p in bundle['visual']['props']):
        zones.extend([] if 'car' in zones else ['car'])
    ambience=[('ambience-'+zone,'ambience_designer',zone,{'location':zone,'profile':zone,'preference':None})
              for zone in zones]
    music=[('score','music_editor',name+'-mix',{'beats':passport['dramaturgy']['beats'],'catalog':['music-relief','music'] if name=='homecoming' else ['music','music-relief'],'preference':None})]
    if change=='effect':
        actions[0][3]['preference']=2
    if change=='ambience':
        ambience[0][3]['preference']=.55
    if change=='music':
        music[0][3]['preference']='quiet' if music[0][3]['catalog'][0]=='music' else 'light'
        if music[0][3]['preference']=='light':
            music[0][3]['catalog'].reverse()
    decisions,mix_log=await decide(roles_root,name,'mix',actions+ambience+(music if music_enabled else []),revision,execution)
    # A standard no-music alternative and identical replay read the already
    # materialized PCM/events. They are data projections, not new tasks.
    mixout=out/'final'
    mixout.mkdir(exist_ok=True)
    picture=out/(name+'.mp4')
    previous_picture=out/'ServGo-SOL-04.mp4'
    previous_picture.unlink(missing_ok=True)
    previous_picture.hardlink_to(picture)
    cues=[]
    for e in phys['events']:
        choice=decisions[labels[e['id']]]
        cues.append({**e,'gain':choice['gain'],'asset':choice['asset'],'variant':choice['variant']})
    score=decisions.get('score',{'silence':'never','accent':'none','gain':0.,'theme':'music','mood':'quiet'})
    motor=[e for e in phys['events'] if e['kind']=='starter']
    start=0
    score_anchors=[]
    for e in motor if score['silence']=='during_ignition' else ():
        if e['frame']>start:score_anchors.append((start,e['frame']))
        start=e['endFrame']
    if music_enabled and start<phys['frames']:score_anchors.append((start,phys['frames']))
    for i,(begin,end) in enumerate(score_anchors):
        cues.append(dict(id=f'score-{i}',kind='score-bed',frame=begin,endFrame=end,gain=score['gain']))
    accents=[]
    for e in phys['events']:
        if score['accent']=='physical_payoff' and e['kind'] in ('parcel-catch','starter-decay'):
            cue=dict(id='accent-'+e['id'],kind='comic-sting',frame=e['frame'],gain=.55)
            cues.append(cue)
            accents.append(dict(id=cue['id'],asset=cue['kind'],gain=cue['gain'],link=link(e),
                                end_frame=min(phys['frames'],e['frame']+21)))
    mixer=dict(version=1,fps=phys['fps'],frames=phys['frames'],listenerFrames=phys['listenerFrames'],cues=cues,
               ambienceGains={z:decisions['ambience-'+z]['gain'] for z in zones},
               ambienceSeed=sol05.seed('sol09.1:'+name),ambienceExterior=exterior,musicAsset=score['theme'],
               **({'musicEnabled':False} if not music_enabled else {}))
    settings={'music':{'music':{'urgency':1.,'light':.87,'relief':.74,'quiet':.60}[score['mood']]}}
    write_json(out/'mix-input.json',mixer)
    write_json(out/'mix-settings.json',settings)
    mix_inputs={'plan':mixer,'settings':settings,'speech':checksum(speechdir/'dialogue-mix.wav'),
                'subtitles':checksum(speechdir/'subtitles-ru.srt'),
                'timeline':manifest,
                'picture':picture_receipt['artifacts'][name+'.mp4'],
                'implementation':implementation(REPO,'scripts/sol05')}
    # Synthesis reporting can differ on a cache hit, but PCM and actual timing
    # completely determine the mix.
    def mix_stage():
        sol05.work(out,out/'mix-input.json',mixout,out/'mix-settings.json',target_lufs=-15,music_enabled=music_enabled)
        return {p.name for p in mixout.iterdir() if p.is_file()}
    mix_required={'ServGo-SOL-05.mp4','ServGo-SOL-05-no-music.mp4','mix-full.wav','mix-no-music.wav',
                  'speech.wav','music.wav','actions.wav','atmosphere.wav','synchronization.json',
                  'loudness-and-verification.json','ambience-profile.json','foley-masking.json'}
    mix_receipt=media.materialize('mix',mix_inputs,mixout,mix_required,mix_stage)
    check=validate_sync(mixout,phys['events'],trace,bundle,manifest)
    table(out/'speech-times.csv',manifest['lines'],('lineId','text','speaker','voice','startSample','endSample',
        'audibleStartSample','audibleEndSample','durationSeconds','cacheKey'))
    table(out/'physical-and-audio-events.csv',read(mixout/'synchronization.json')['cues'],
        ('id','kind','fragment_id','action_id','actor_id','object_id','contact_id','frame','plannedSample',
         'onsetSample','onsetOffsetMs','asset','sourceWaveformSha256'))
    check['decoded_loudness']=read(mixout/'loudness-and-verification.json')['metrics']['mp4-full']
    if name=='doorstep':
        assert sum(e['kind']=='knock' for e in phys['events'])==3
        assert trace[-1]['parcel']['holder']=='customer'
        assert len({r['voice'] for r in manifest['lines']})==2
    if name.startswith('courier') and any(e['kind']=='parcel-drop' for e in phys['events']):
        raise ValueError('A captured parcel does not hit the ground')
    ambient_assets=read(mixout/'ambience-profile.json')['assets']
    id_tags={x['asset'] for x in cues if 'asset' in x}|set(ambient_assets)|({score['theme']} if music_enabled else set())|{x['kind'] for x in cues if x['kind']=='comic-sting'}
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
                  link=dict(fragment_id=bundle['fragments'][0]['fragment_id'],frame=0)) for k in ambient_assets]
    music_cues=[dict(id=f'score-{i}',asset=score['theme'],end_frame=end,gain=score['gain'],
                     link=dict(fragment_id=fragment_at(begin),frame=begin)) for i,(begin,end) in enumerate(score_anchors)]
    transitions=[]
    for f,row in enumerate(phys['listenerFrames'][1:],1):
        previous=phys['listenerFrames'][f-1]['zone']
        if previous==row['zone']:
            continue
        atom=next((e for e in reversed(phys['events']) if e['frame']<=f and e['fragment_id']==fragment_at(f)),None)
        transitions.append({'source_zone':previous,'target_zone':row['zone'],
            'link':{'fragment_id':fragment_at(f),'frame':f,'actor_id':bundle['visual']['lead'],
                    'action_id':atom['action_id'] if atom else None}})
    audio=AudioPlan(project_id=name,revision=1,fps=phys['fps'],duration_frames=phys['frames'],
        voice_profiles=cast,speech_cues=speech_cues,action_sound_cues=effects,atmosphere_cues=weather,
        music_cues=music_cues+accents,acoustic_transitions=transitions,mix_settings={'music_enabled':music_enabled},
        synchronization_links=[x['link'] for x in [*speech_cues,*effects,*weather,*music_cues,*accents]],
        asset_references=catalog(mixout,id_tags,manifest['lines']),
        diagnostics=['Local Silero preset prosody; semantic emotion labels are direction, not acoustic validation.',
                     'Acoustic SOL-04 mouth shapes and approximate phrase activity; word alignment unavailable.',
                     'Protected action timelines preserved; only settled terminal extension permitted.'])
    write_json(out/'audio-plan.json',audio.model_dump())
    no_music=audio.model_dump()
    no_music['mix_settings']['music_enabled']=False
    no_music['music_cues']=[]
    no_music['synchronization_links']=[x['link'] for x in [*speech_cues,*effects,*weather]]
    no_music['asset_references']=[x for x in no_music['asset_references'] if x['id'] not in {'music','music-relief','comic-sting'}]
    write_json(out/'audio-plan-no-music.json',AudioPlan.model_validate(no_music).model_dump())
    write_json(out/'role-journal.json',{'logs':[cast_log,perf_log,edit_log,mix_log],'decisions':{**cast,**performance,**read(edit_file)['decisions'],**decisions}})
    write_json(out/'cache-and-sync.json',{**check,'initial_syntheses':cache.synth_calls,
        'initial_wav_hits':cache.hits,'cta_reused_original_lines':seeded,
        'syntheses_after_cta_edit':cache.synth_calls-seeded if seeded else None,'restart_syntheses':resumed.synth_calls,'restart_wav_hits':resumed.hits,
        'music_off_synthesis':0,'music_off_roles':0,'seconds':time.perf_counter()-started,'manual_edits':[]})
    (mixout/'ServGo-SOL-05.mp4').replace(mixout/(name+'.mp4'))
    (mixout/'ServGo-SOL-05-no-music.mp4').replace(mixout/(name+'-no-music.mp4'))
    selected=name+('-no-music' if change=='music-off' else '')+'.mp4'
    evidence={'provider_calls':[call for log in (cast_log,perf_log,edit_log,mix_log) for call in log['initial_calls']],
        'syntheses':cache.synth_calls,'lines':{r['lineId']:r['sha256'] for r in manifest['lines']},
        'speech_durations':{r['lineId']:r['durationSeconds'] for r in manifest['lines']},
        'render':picture_receipt,'mix':mix_receipt,'preflight':preflight,
        'selected_master':selected,'selected_master_sha256':checksum(mixout/selected)}
    write_json(out/'media-checkpoints.json',evidence)
    return evidence


async def acceptance(args):
    original=await build(args)
    if not args.exercise_cache:
        return
    cases=('cta-duration',) if args.name=='courier-cta' else (
        'voice','intonation','effect','ambience','music','music-off','repeat')
    results=[]
    for case in cases:
        print(f'Validating media rebuild: {case}',flush=True)
        with TemporaryDirectory() as work:
            folder=Path(work)
            shutil.copytree(args.state/'sol09-decisions',folder/'roles'/'sol09-decisions')
            edit=argparse.Namespace(**{**vars(args),'out':folder/'render'})
            current=await build(edit,change=case,revision=2,roles_root=folder/'roles')
        results.append(compare_revision(case,original,current))
        write_json(args.out/'revision-locality.json',results)



if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--name',required=True)
    for field in ('inputs','out','state','model'):
        p.add_argument('--'+field,type=Path,required=True)
    p.add_argument('--exercise-cache', action='store_true')
    asyncio.run(acceptance(p.parse_args()))

