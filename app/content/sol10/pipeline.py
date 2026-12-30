"""Project SOL-07, SOL-08 and SOL-09 deliverables onto independent SOL-06 tasks."""
import json
from pathlib import Path
from . import checks, media
from .engine import Review, Unit


def read(path):
    return json.loads(path.read_bytes())


def select(row,fields):
    return {k:row[k] for k in fields.split()}


def stills(rows):
    return [bytes.fromhex(x['jpeg_hex']) for x in rows if 'jpeg_hex' in x]


def edges(frame,visual):
    result = {k+'.'+field:v for k,obj in frame['objects'].items() for field,v in obj.items()
              if field in ('position','openness','power','owner','color','size')}
    result.update({k+'.'+field:v for group in ('actors','props') for k,x in visual[group].items()
                   for field,v in x.items() if field not in ('facing',)})
    if frame['parcel']:
        result['holder'] = frame['parcel']['holder']
    if 'watch_state' in frame:
        result['watch.clock']=frame['watch_state']
    result['time'] = {k:v['light']['time'] for k,v in visual['locations'].items()}
    return result


class Film(Review):
    builder = None

    def can_rebuild(self,issue):
        return self.builder is not None and bool(self.builder.recipe(issue))

    def derive(self,issue):
        # Reconstruct unambiguous fields using only this unit's evidence.
        # Unknown changes, ambiguous ownership and physical motion need a trusted source.
        local = issue['evidence']['hashes']
        scene = issue['scene_id']
        def value(k):
            return json.loads(self.read(local[k+'/'+scene]))
        cat = issue['category']
        if cat=='clock' and len(issue['expected'])==1:
            events = value('events')
            for event in events:
                if event['watch_readout']:
                    event['watch_readout'] = issue['expected'][0]
            return {'events/'+scene:self.put(events)}
        if cat=='continuity':
            field = issue['action_id']
            if field not in value('approved/change')['approved'] and field.endswith(('.jacket','.openness')):
                after = value('right')
                before = value('left')
                if field in before:
                    after[field] = before[field]
                    return {'right/'+scene:self.put(after)}
        if cat=='cta':
            windows = value('edit')
            authorized = value('approved/intent')['cta_slots']
            if authorized and any(x['cta'] for x in windows):
                restored = [x for x in windows if not x['cta']]
                restored.extend(x for x in authorized if x['start']<value('approved/intent')['end']
                                and x['end']>value('approved/intent')['start'])
                return {'edit/'+scene:self.put(sorted(restored,key=lambda x:x['start']))}
        if cat=='subtitle':
            subs = value('subtitles')
            subs[issue['action_id']] = issue['expected']
            return {'subtitles/'+scene:self.put(subs)}
        if cat=='mouth':
            mouths = value('mouths')
            lines = {x['lineId']:x for x in value('lines')}
            for f,actors in mouths:
                for who,m in list(actors.items()):
                    if m['mouth']=='closed':
                        continue
                    line = lines.get(m['lineId'])
                    speaker = line and line['actor']
                    if speaker!=who:
                        if speaker in actors and actors[speaker]['mouth']=='closed' and (
                                line['startSample']//2000<=f<(line['endSample']+1999)//2000):
                            actors[speaker] = m
                        actors[who] = {'lineId':None,'mouth':'closed'}
            return {'mouths/'+scene:self.put(mouths)}
        return {}

    def dependencies(self,current,patch,reference):
        if any(k=='container' or k.startswith(('pixels/','media/decoded/')) for k in patch):
            raw = self.read(json.loads(self.read(reference['container']))['sha256'])
            delivery = {}
            self.master(raw,delivery)
            patch.update({k:v for k,v in delivery.items() if v!=current[k]})
        return patch

    def master(self,raw,assets,*,probes=None):
        from .delivery import pack
        if probes is None:
            probes = [p for k,v in assets.items() if k.startswith('dial_probes/') for p in json.loads(self.read(v))]
            if not probes and not any(k.startswith('dial_probes/') for k in assets):
                probes = self.dial_probes
        probes = sorted(probes,key=lambda x:x['f'])
        h = self.put(raw)
        from app.content.sol06.store import digest
        cache = self.root/('decoded-'+digest(['sol10.1-288-equal-channel',h,self.fragments,probes])+'.json')
        if cache.exists():
            assets.update(read(cache))
            return
        meta,frames,samples = media.decode(raw)
        from .dial import inspect_dials
        readings = inspect_dials(self.root/h,probes) if 'error' not in meta else []
        changes = {'container':self.put(dict(meta,sha256=h))}
        for fragment in self.fragments:
            scene,start,end = (fragment[k] for k in ('fragment_id','start','end'))
            pixels = media.frame_rows(frames[start:end])
            for measurement in readings:
                if start<=measurement['f']<start+len(pixels):
                    pixels[measurement['f']-start]['dial'] = measurement
            changes['pixels/'+scene] = self.put(pixels)
            changes['media/video/'+scene] = self.put(pack(frames[start:end]))
            changes['media/decoded/'+scene] = self.put(media.wav(samples[start*2000:end*2000]))
        from app.content.checkpoint_io import atomic_write
        from app.content.sol06.store import encode
        atomic_write(self.root,cache,encode(changes))
        assets.update(changes)

    def load(self,approved,out,recognize=None):
        name = self.project
        bundle = read(out/(name+'-base-bundle.json'))
        trace = read(out/(name+'-trace.json'))
        project = bundle['project']
        self.fragments = bundle['fragments']
        self.dial_probes = [select(r,'f watch_readout keyEvents') for r in trace if r['watch_readout']]
        final = out/'final'
        from . import delivery
        staged = delivery.video_frames(out/'ServGo-SOL-04.mp4')
        if len(staged)!=project['frames']:
            raise ValueError('incomplete staged picture')
        for frag in self.fragments:
            scene,start,end = (frag[k] for k in ('fragment_id','start','end'))
            self.add('media/staged_visual/'+scene,delivery.pack(staged[start:end]))
            self.add('dial_probes/'+scene,[r for r in self.dial_probes if start<=r['f']<end])
            self.add('render_plan/'+scene,[])
            self.add('trace/'+scene,trace[start:end])
        self.add('audio_plan',read(out/'mix-input.json'))
        self.add('picture_source',self.put((out/'ServGo-SOL-04.mp4').read_bytes()))
        self.master((final/(name+'.mp4')).read_bytes(),self.assets)
        self.units['container'] = Unit('av','delivery',(self.add('approved/frames',project['frames']),'container'),
                                       media.container)
        timeline = read(out/'dialogue/speech-timeline.json')['lines']
        profiles = read(out/'audio-plan.json')['voice_profiles']
        script = {x['id']:x for scene in approved['fragments'].values() for x in scene['dialogue']['lines']}
        cta = approved['cta_audit'].get('context',{}).get('text')
        schedule = project['dialogue']['speech']
        blocks = (final/'subtitles-ru.srt').read_text().strip().split('\n\n')
        subtitles = [x.split('\n',2)[-1] for x in blocks]
        if recognize is None:
            recognize = media.offline_recognizer()
        self.asr = 'unavailable' if not recognize else 'local'
        from .pcm_compare import line_window,compare_pcm
        def check_line(plan,line,raw):
            from hashlib import sha256
            equivalent = False
            if sha256(raw).hexdigest()!=plan['sha256']:
                window = line_window(out/'dialogue/dialogue-mix.wav',line['startSample'],line['endSample'])
                if sha256(window).hexdigest()==plan['window_hash']:
                    measurement = compare_pcm(raw,window,plan['sha256'])
                    equivalent = bool(measurement and measurement['equivalent'])
            if recognize:
                from hashlib import sha256
                from app.content.checkpoint_io import atomic_write
                # Bind the transcript to the current PCM, including repairs.
                cache = self.root/('asr-'+sha256(raw).hexdigest()+'.json')
                try:
                    if not cache.exists():
                        atomic_write(self.root,cache,json.dumps(recognize(raw)).encode())
                    transcript = read(cache)
                    if not isinstance(transcript,str) or not transcript.strip():
                        raise ValueError('empty transcript')
                    line = dict(line,transcript=transcript)
                except Exception as exc:
                    yield checks.issue('asr_error',line['startSample']//2000,'transcription',
                                       type(exc).__name__,'reviewer','P2',line['lineId'])
            yield from media.speech(plan,line,raw,equivalent=equivalent)
        from hashlib import sha256
        staged_dialogue=out/'dialogue/dialogue-mix.wav'
        for line in timeline:
            window=line_window(staged_dialogue,line['startSample'],line['endSample'])
            if sha256(window).hexdigest()!=line['sha256']:
                raise ValueError('independent approved speech window does not authenticate')
            k = line['lineId']
            scene = trace[line['startSample']//2000]['fragment']
            plan = dict(script.get(k,{'text':cta}),voice=profiles[line['speaker']]['voice'],sha256=line['sha256'],
                        other_voices=[],asr=self.asr)
            raw = (out/'dialogue'/Path(line['wav']).name).read_bytes()
            from hashlib import sha256
            plan['window_hash'] = sha256(line_window(out/'dialogue/dialogue-mix.wav',
                line['startSample'],line['endSample'])).hexdigest()
            fingerprint = sha256(raw).hexdigest()
            if any(x['sha256']==fingerprint and x['voice']!=line['voice'] for x in timeline):
                plan['other_voices'] = [fingerprint]
            self.units['speech-'+k] = Unit('speech',scene,(self.add('approved/line/'+k,plan),
                self.add('line/'+k,line),self.add('media/line/'+k,raw)),check_line,
                lambda p,l,w:dict(reference=p['text'],stress=p.get('stress'),emotion=p.get('emotion'),wav=w))
        physical = read(out/'observed-events.json')
        observed = physical['events']
        listener = read(final/'engine-audio-plan.json')['listenerFrames']
        sync = read(final/'synchronization.json')['cues']
        tracks = {k:media.pcm((final/(k+'.wav')).read_bytes()) for k in
                  ('actions','atmosphere','music','mix-full','speech')}
        approved_dialogue=media.pcm(staged_dialogue.read_bytes())
        carry = out/(name+'-carry-clearance.json')
        certificate = self.add('clearance',dict(support=read(out/(name+'-foot-support.json'))['passed'],
                                 carry=read(carry)['status'] if carry.exists() else None))
        previous = None
        for frag in self.fragments:
            s,start,end = (frag[k] for k in ('fragment_id','start','end'))
            rows = trace[start:end]
            source = approved['fragments'][s]
            actions = [a for a in project['staging']['actions'] if start<=a['start']<end]
            lines = [x for x in timeline if x['startSample']<end*2000 and x['endSample']>start*2000]
            pix = 'pixels/'+s
            decoded = 'media/decoded/'+s
            def add(k,value):
                return self.add(k+'/'+s,value)
            def unit(role,inputs,fn,excerpt):
                self.units[role+'-'+s] = Unit(role,s,inputs,fn,excerpt)
            def geometry(r):
                return dict(select(r,'f physical parcel parcelProbe boardingProbe objects'),
                    knocking=next((a.get('actor') for a in actions if a['id'] in r['actions'] and a['type']=='knock'),None),
                    crossings=[a for a in actions if a['type']=='pass' and a['id'] in r['actions']],gait=[a.get('actor') for a in actions
                    if a['type'] in ('move','pass') and a['id'] in r['actions']])
            unit('physics',(add('motion',[geometry(r) for r in rows]),
                 add('prior',geometry(trace[start-1]) if start else None),certificate),checks.physics,
                 lambda motion,*_: [r['physical'] for r in motion[:12]])
            plan = dict(event=source['event'],dialogue=source['dialogue'],actions=actions)
            unit('story',(add('approved/story',plan),add('events',[dict(select(r,'f actions watch_readout objects parcel'),
                      **({k:r[k] for k in ('prop_attention','watch_state') if k in r})) for r in rows]),pix),checks.story,lambda p,r,x:dict(scene=p,frames=stills(x),
                 actual=[r[0],r[len(r)//2],r[-1]]))
            views = add('view',[dict(f=r['f'],insert=any(a.get('to')=='look-at-wrist'
                and a['id'] in r['actions'] for a in actions),readout=r['watch_readout'],
                **select(r['camera'],'review position collision fov')) for r in rows])
            # Approved watch poses request a prop insert; actor-less narration has
            # no visual speaker. An actual review record cannot grant exemptions.
            exceptions={f:'approved visible watch insert' for a in actions if a.get('to')=='look-at-wrist'
                        for f in range(a['start'],a['end']) if trace[f]['watch_readout']}
            for line in lines:
                approved_line=script.get(line['lineId'],{})
                if not approved_line.get('listener_reaction') or not approved_line.get('addressee'):
                    continue
                for shot in project['camera']['shots']:
                    if shot['subject']==approved_line['addressee'] and shot['focus']=='face':
                        for f in range(max(start,shot['start'],line['audibleStartSample']//2000),
                                       min(end,shot['end'],(line['audibleEndSample']+1999)//2000)):
                            exceptions[f]='approved listener reaction'
            intent = dict(lines=[dict(line=l['lineId'],actor=l['actor'],start=l['audibleStartSample']//2000,
                         end=(l['audibleEndSample']+1999)//2000) for l in lines],
                         offscreen=sorted(exceptions),exceptions={str(k):v for k,v in exceptions.items()})
            unit('camera',(views,pix,add('approved/visibility',intent)),checks.camera,
                 lambda v,x,p:dict(purpose=v[len(v)//2]['review'],frames=stills(x),approved=p))
            self.units['picture-'+s] = Unit('camera',s,(add('approved/frame_start',dict(start=start)),
                'media/staged_visual/'+s,'media/video/'+s),delivery.picture_check)
            if previous:
                before = edges(trace[start-1],bundle['visual'])
                after = edges(rows[0],bundle['visual'])
                changes = dict(source.get('approved_changes',{}))
                approved_clock=[x['value'] for x in source['event']['after'] if x['object_id']=='watch']
                if approved_clock and source['event']['before']!=source['event']['after']:
                    old_clock=[x['value'] for x in source['event']['before'] if x['object_id']=='watch']
                    if old_clock!=approved_clock:changes['watch.clock']=approved_clock
                for a in project['staging']['actions']:
                    if a['end']==start and a['type']=='set-gate':
                        changes[a['gate']+'.openness'] = [a['to']]
                    if a['type']=='attempt-start' and start in (a['start'],a['end']):
                        changes[a['assembly']+'.power'] = ['starting' if start==a['start'] else a['outcome']]
                    if a['start']==start and a['type'] in ('parcel-release','parcel-catch'):
                        changes['holder'] = [None if a['type']=='parcel-release' else a['actor']]
                unit('continuity',(add('left',before),add('right',after),add('approved/change',
                      dict(frame=start,approved=changes))),checks.continuity,
                      lambda a,b,c:dict(before=a,after=b,changes=c))
            previous = s
            zones = [a['zone'] for a in physical['listenerFrames'][start:end]]
            rendered_zones = [a['zone'] for a in listener[start:end]]
            cues = [c for c in sync if c['role']=='actions' and start<=c['frame']<end]
            events = [e for e in observed if start<=e['frame']<end]
            stems = [add('media/'+k,media.wav(x[start*2000:end*2000])) for k,x in tracks.items()]
            unit('sound',(add('contacts',dict(start=start,events=events,zones=zones)),add('cues',cues),add('zones',rendered_zones),*stems[:4],decoded),
                 media.sound,lambda p,c,z,a,b,m,x,y:dict(events=p,actions=a,ambience=b,delivery=y))
            self.units['audio-delivery-'+s] = Unit('sound',s,('approved/frame_start/'+s,stems[3],decoded),delivery.audio_delivery)
            self.units['speech-delivery-'+s] = Unit('speech',s,(add('delivery_lines',lines),'approved/frame_start/'+s,
                    add('media/approved/speech',media.wav(approved_dialogue[start*2000:end*2000])),stems[3],decoded),
                    lambda l,p,w,m,d: delivery.speech_delivery(l,p['start'],w,m,d))
            sub = {l['lineId']:subtitles[i] for i,l in enumerate(timeline) if l in lines and i<len(subtitles)}
            timings = {l['lineId']:blocks[i].split('\n')[1] for i,l in enumerate(timeline)
                       if l in lines and i<len(blocks) and '\n' in blocks[i]}
            unit('av',(add('mouths',[(r['f'],r['mouths']) for r in rows]),add('lines',lines),
                 add('subtitles',sub),add('timings',timings),views,pix,stems[-1],decoded),checks.av,
                 lambda m,l,t,b,v,x,w,y:dict(lines=l,subtitles=t,frames=stills(x),delivery=y))
            protected = [[a['start'],a['end']] for a in actions if a['type'] in ('parcel-transfer','attempt-start')]
            intent = dict(start=start,end=end,cta_slots=[dict(id=x['id'],start=x['start'],end=x['end'],cta=True)
                          for x in schedule if cta and x['text']==cta],genre=approved['genre'],beat=source['beat']['role'],
                          reaction=read(out/'final-reaction.json')['duration_seconds'] if end==len(trace) else None,
                          protected=protected,hold=bool(source['scene'].get('reaction')))
            windows = [dict(id=a['id'],start=a['start'],end=a['end'],cta=a['text']==cta)
                       for a in schedule if a['start']<end and a['end']>start]
            unit('pacing',(add('approved/intent',intent),add('edit',windows),pix),checks.pacing,
                 lambda p,w,x:dict(intent=p,edits=w,frames=stills(x)))
        return self

