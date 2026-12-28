"""Local SOL-06 repair executors. No reference master, control key or expected output."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import shutil
import wave
from hashlib import sha256
from app.content.sol06.store import digest
from app.content.sol10 import delivery

from app.content.sol10 import media
from app.content.sol10.pipeline import read, select


class Rebuild:
    def __init__(self,film,source,model=None):
        self.film = film
        self.source = Path(source)
        self.model = Path(model) if model else None
        self.bundle = self.source/(film.project+'-base-bundle.json')
        self.bounds = {r['fragment_id']:(r['start'],r['end']) for r in film.fragments}
        self.tmp = tempfile.TemporaryDirectory(dir=film.root)
        self.work = Path(self.tmp.name)
        self.sampler = None
        self.speech = None
        self.mix = None
        self.log = []

    def close(self):
        if self.sampler:
            self.sampler.stdin.close()
            try:
                self.sampler.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.sampler.kill()
                self.sampler.wait()
        self.tmp.cleanup()

    def recipe(self,issue):
        cat = issue['category']
        if cat=='limb_jump':
            return 'release_handle'
        if cat in ('dial_pixels','unreadable_dial','unreadable_time'):
            return 'detail_insert'
        if cat in ('ground','crouch','slide','joint','glide','teleport','penetration','object_jump',
                   'closed_gate','grip','lost_contact','boarding','seat','cabin'):
            return 'solve_motion'
        if cat in ('missing','omitted','ignition','handoff','order'):
            return 'stage_event'
        if cat in ('silent_mouth','static_mouth','mouth_pause'):
            return 'restore_articulation'
        if cat in ('inside','hidden','camera_jump'):
            return 'frame_subject'
        if cat in ('voice','flat_delivery','wav_changed','clipped') and self.model:
            return 'synthesize_line'
        if cat in ('missing_effect','extra','masking','mix_shift','delivery_difference','offset','inaudible','speech_delivery','audio_delivery'):
            return 'remix'
        if cat=='container':
            return 'remux'
        if cat in ('empty','picture_delivery'):
            return 'render_span'

    def outputs(self,issue,current):
        method = self.recipe(issue)
        visual = method in ('render_span','release_handle','detail_insert')
        if not visual and method not in ('remix','remux'):
            return set()
        keys = {k for k in current if k=='container' or k.startswith(('pixels/','media/decoded/','media/video/','dial_probes/'))}
        keys.add('picture_source')
        if visual:
            keys.update(k+'/'+issue['scene_id'] for k in ('motion','view','mouths','events','trace','render_plan','media/staged_visual'))
            keys.update(k for k in current if k.startswith('trace/'))
        if method in ('remix','remux') or visual:
            keys.update(k for k in current if k.startswith(('media/actions/','media/atmosphere/','media/music/','media/mix-full/',
                        'media/speech/','cues/','contacts/','zones/','media/line/','line/')))
            keys.add('audio_plan')
        return keys

    def sample(self,start,end):
        if self.sampler is None:
            self.sampler = subprocess.Popen(['node','--no-warnings','--experimental-loader',
                './scripts/sol10/three-loader.mjs','scripts/sol10/resample.mjs',self.bundle],
                stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True)
        path = self.work/'sample.json'
        self.sampler.stdin.write(json.dumps(dict(start=start,end=end,output=str(path)))+'\n')
        self.sampler.stdin.flush()
        if self.sampler.stdout.readline().strip()!='sampled':
            raise RuntimeError('SOL-08 resampling failed')
        rows = read(path)
        if [x['f'] for x in rows]!=list(range(start,end)):
            raise ValueError('incomplete sample')
        return rows

    def project(self,issue,current,method):
        s = issue['scene_id']
        kind = {'solve_motion':'motion','stage_event':'events','frame_subject':'view','restore_articulation':'mouths'}[method]
        key = kind+'/'+s
        rows = json.loads(self.film.read(current[key]))
        lo,hi = self.bounds[s]
        # A gait/stance error can precede its threshold crossing. Re-evaluate the
        # physical unit, including its whole support interval, rather than one point.
        if method=='solve_motion':
            actions = read(self.bundle)['project']['staging']['actions']
            affected = [a for a in actions if a['start']<=issue['frame_end'] and a['end']>issue['frame_start']]
            if affected:
                lo = max(lo,min(a['start'] for a in affected))
                hi = min(hi,max(a['end'] for a in affected))
        fresh = self.sample(lo,hi)
        for t in fresh:
            row = rows[t['f']-self.bounds[s][0]]
            if kind=='view':
                row.update(select(t['camera'],'review position collision fov'))
            elif kind=='motion':
                row.update(select(t,'physical parcel parcelProbe boardingProbe objects'))
            elif kind=='mouths':
                rows[t['f']-self.bounds[s][0]]=[t['f'],t['mouths']]
            else:
                row.update(select(t,'objects actions parcel watch_readout'))
        self.log.append(dict(method=method,start=lo,end_exclusive=hi))
        return {key:self.film.put(rows)}

    async def speak(self,issue,current):
        from scripts.sol09.speech import SpeechCache
        line = issue['action_id']
        k = 'line/'+line
        meta = json.loads(self.film.read(current[k]))
        approved = json.loads(self.film.read(current['approved/'+k]))
        cue = next(x for x in read(self.bundle)['project']['dialogue']['speech'] if x['id']==line)
        profile = read(self.source/'role-journal.json')['decisions']
        if cue['text']!=approved['text'] or profile[cue['speaker']]['voice']!=approved['voice']:
            raise ValueError('approval mismatch')
        if self.speech is None:
            self.speech = SpeechCache(self.work/'pcm',self.model,self.film.tenant,self.film.project)
        path = self.work/'new.wav'
        result = await self.speech.line(cue,profile[cue['speaker']],profile['line-'+line],approved,path)
        if result['samples']!=meta['endSample']-meta['startSample']:
            raise ValueError('line requires retiming')
        meta['voice'] = result['voice']
        from app.content.sol10.pcm_compare import line_window,compare_pcm
        window = line_window(self.source/'dialogue/dialogue-mix.wav',meta['startSample'],meta['endSample'])
        measured = compare_pcm(path.read_bytes(),window,approved['sha256'])
        self.log.append(dict(method='synthesize_line',line=line,cache_hit=result['cache_hit'],
                             sha256=result['sha256'],samples=result['samples'],pcm_comparison=measured))
        return {k:self.film.put(meta),'media/'+k:self.film.put(path.read_bytes())}

    def render(self,issue,current,patch):
        from .insert import splice
        method = self.recipe(issue)
        s = issue['scene_id']
        def asset(field):
            return json.loads(self.film.read(current[field+'/'+s]))
        lo,hi = issue['frame_start'],issue['frame_end']+1
        start,end = self.bounds[s]
        bundle = read(self.bundle)
        details = json.loads(self.film.read(current['render_plan/'+s]))
        if method=='release_handle':
            action = next((a for a in bundle['project']['staging']['actions']
                           if a['type']=='set-gate' and a['to']=='open' and a['start']<=lo<a['end']),None)
            if not action:
                raise ValueError('unsupported limb discontinuity')
            # Regenerate the contact and its exit together, preserving the gate clock.
            lo,hi = action['start'],action['end']
        if method=='detail_insert':
            action = next((a for a in bundle['project']['staging']['actions']
                           if a.get('to')=='look-at-wrist' and a['start']<=lo<a['end']),None)
            if not action:
                raise ValueError('missing wrist action')
            if action['id'] not in details:
                details.append(action['id'])
            hold = [x['f'] for x in asset('events') if x['watch_readout'] and action['id'] in x['actions']]
            if not hold:
                raise ValueError('no readable hold')
            lo,hi = action['start'],action['end']
        if not start<=lo<hi<=end:
            raise ValueError('outside scene')
        path = self.work/('frames-'+issue['issue_id'])
        path.mkdir(exist_ok=True)
        request = dict(bundle=str(self.bundle),spans=[[lo,hi]],detailInserts=details)
        (path/'request.json').write_text(json.dumps(request))
        subprocess.run(['node','scripts/sol10/render.mjs','--request',path],check=True,timeout=420)
        rows = read(path/'trace.json')
        if [r['f'] for r in rows]!=list(range(lo,hi)):
            raise ValueError('missing rendered frames')
        motion,view,mouths,events = map(asset,('motion','view','mouths','events'))
        for t in rows:
            i = t['f']-start
            if t['actions']!=events[i]['actions']:
                raise ValueError('unapproved mouth or action edit')
            mouths[i]=[t['f'],t['mouths']]
            motion[i].update(select(t,'physical parcel parcelProbe boardingProbe objects'))
            view[i].update(select(t['camera'],'review position collision fov'))
            events[i].update(select(t,'objects actions parcel watch_readout'))
            if method=='detail_insert' and (not t['camera']['review']['visible'] or bool(t['watch_readout'])!=(t['f'] in hold)):
                raise ValueError('lost dial witness')
        for field,data in [('view',view),('events',events),('motion',motion),('mouths',mouths)]:
            patch[field+'/'+s] = self.film.put(data)
        src = self.film.root/json.loads(self.film.read(current['container']))['sha256']
        dest = path/'candidate.mp4'
        splice(src,path,[[lo,hi]],dest)
        # Persist the accepted camera recipe, independent staged picture, and
        # exact probes in the manifest, not in mutable process state.
        patch['render_plan/'+s]=self.film.put(details)
        trace=asset('trace')
        trace[lo-start:hi-start]=rows
        patch['trace/'+s]=self.film.put(trace)
        probes=[select(t,'f watch_readout keyEvents') for t in trace if t['watch_readout']]
        patch['dial_probes/'+s]=self.film.put(probes)
        staged=self.film.root/json.loads(self.film.read(current['picture_source']))
        expected=path/'staged.mp4'
        splice(staged,path,[[lo,hi]],expected,silent=True)
        patch['picture_source']=self.film.put(self.film.put(expected.read_bytes()))
        reference=delivery.video_frames(expected)
        patch['media/staged_visual/'+s]=self.film.put(delivery.pack(reference[start:end]))
        # Recompute physical observations using actual rendered trace. A changed
        # contact must be propagated into the existing mix plan.
        combined=[]
        for frag in self.film.fragments:
            k='trace/'+frag['fragment_id']
            combined.extend(json.loads(self.film.read(patch.get(k,current[k]))))
        tracefile=path/'all-trace.json'
        tracefile.write_text(json.dumps(combined))
        eventfile=path/'observed-events.json'
        subprocess.run(['node','scripts/sol09/events.mjs',self.bundle,tracefile,eventfile],check=True)
        changed=self.update_events(current,patch,read(eventfile))
        merged={**current,**patch}
        if changed:
            dest=self.remix('remix',s,merged,patch,picture=dest)
            merged.update(patch)
        self.film.master(dest.read_bytes(),merged)
        patch.update({k:v for k,v in merged.items() if v!=current[k]})
        self.log.append(dict(method=method,start=lo,end_exclusive=hi,issue=issue['issue_id'],
                             audio='rebuilt' if changed else 'unchanged',frames=hi-lo,
                             operations=['geometry','render','observe_events','decode','recheck'],
                             event_digest=digest(read(eventfile)['events'])))
        return dest

    def update_events(self,current,patch,observed):
        plan=json.loads(self.film.read(current['audio_plan']))
        previous={e['id']:e for s in self.bounds for e in json.loads(
            self.film.read(current['contacts/'+s]))['events']}
        actual={e['id']:e for e in observed['events']}
        if previous==actual:
            return False
        # Preserve the approved sound choice. Changed identities require a new
        # sound-design decision; no guessed asset or score is substituted.
        if set(previous)!=set(actual) or any(previous[k]['kind']!=v['kind'] for k,v in actual.items()):
            raise ValueError('changed event identity requires sound-design review')
        for cue in plan['cues']:
            if cue['id'] in actual:
                cue.update(actual[cue['id']])
        for s,(lo,hi) in self.bounds.items():
            contacts=json.loads(self.film.read(current['contacts/'+s]))
            contacts['events']=[e for e in observed['events'] if lo<=e['frame']<hi]
            patch['contacts/'+s]=self.film.put(contacts)
        patch['audio_plan']=self.film.put(plan)
        return True

    def remix(self,method,scene,current,patch,picture=None):
        # Build from the latest accepted components, never from a cached master.
        # The independent staged picture is reserved for technical recovery.
        src=self.film.root/json.loads(self.film.read(current['container']))['sha256']
        if method=='remux':
            src=self.film.root/json.loads(self.film.read(current['picture_source']))
        if picture is not None:
            src=picture
        plan=current['audio_plan']
        lines=sorted(k for k in current if k.startswith('media/line/'))
        cache_key=digest([plan,[(k,current[k]) for k in lines]])
        target=self.work/('mix-'+cache_key)
        if not (target/'synchronization.json').exists():
            staged=self.work/('stage-'+cache_key)
            staged.mkdir(exist_ok=True)
            folder=staged/'dialogue'
            folder.mkdir(exist_ok=True)
            (staged/'mix-input.json').write_bytes(self.film.read(plan))
            shutil.copyfile(self.source/'mix-settings.json',staged/'mix-settings.json')
            shutil.copyfile(self.source/'dialogue/subtitles-ru.srt',folder/'subtitles-ru.srt')
            timeline=read(self.source/'dialogue/speech-timeline.json')
            signal=bytearray(timeline['durationFrames']*4000)
            for x in timeline['lines']:
                k='media/line/'+x['lineId']
                with wave.open(__import__('io').BytesIO(self.film.read(current[k])),'rb') as w:
                    if (w.getframerate(),w.getnchannels(),w.getsampwidth(),w.getnframes())!=(48000,1,2,x['endSample']-x['startSample']):
                        raise ValueError('repair line before remix')
                    signal[x['startSample']*2:x['endSample']*2]=w.readframes(w.getnframes())
            with wave.open(str(folder/'dialogue-mix.wav'),'wb') as w:
                w.setparams((1,2,48000,0,'NONE','not compressed'))
                w.writeframes(signal)
            (folder/'speech-timeline.json').write_text(json.dumps(timeline))
            # SOL-05 uses this name for its picture input. Its stream is the
            # current revision, including any earlier accepted local renders.
            shutil.copyfile(src,staged/'ServGo-SOL-04.mp4')
            subprocess.run([sys.executable,'-m','scripts.sol10.remix',staged,target],
                           check=True,stdout=subprocess.DEVNULL,timeout=240)
            self.log.append(dict(method='sol05.work',inputs=['current_audio_plan','current_dialogue','current_picture'],key=cache_key))
        sync=read(target/'synchronization.json')['cues']
        for s,(start,end) in self.bounds.items():
            for stem in ('actions','atmosphere','music','speech','mix-full'):
                x=media.pcm((target/(stem+'.wav')).read_bytes())
                patch['media/'+stem+'/'+s]=self.film.put(media.wav(x[start*2000:end*2000]))
            patch['cues/'+s]=self.film.put([c for c in sync if c['role']=='actions' and start<=c['frame']<end])
        dest=self.work/('remixed-'+cache_key+'.mp4')
        media.ff('-i',src,'-i',target/'mix-full.wav','-map','0:v:0','-map','1:a:0',
                 '-c:v','copy','-c:a','aac','-b:a','256k','-movflags','+faststart',dest)
        def picture_hash(path):
            return sha256(media.ff('-i',path,'-map','0:v:0','-c:v','copy','-f','h264','-')).hexdigest()
        before,after=picture_hash(src),picture_hash(dest)
        if before!=after:
            raise ValueError('picture stream changed during audio repair')
        self.log.append(dict(method=method,scene=scene,picture='stream_copy',audio='aac',picture_before=before,picture_after=after,
                             operations=['mix','mux','decode','recheck']))
        return dest

    async def build(self,issue,current):
        method = self.recipe(issue)
        if method in ('solve_motion','stage_event','frame_subject','restore_articulation'):
            return self.project(issue,current,method)
        if method=='synthesize_line':
            return await self.speak(issue,current)
        patch = {}
        try:
            if method in ('release_handle','detail_insert','render_span'):
                self.render(issue,current,patch)
            else:
                target = self.remix(method,issue['scene_id'],current,patch)
                merged={**current,**patch}
                self.film.master(target.read_bytes(),merged)
                patch.update({k:v for k,v in merged.items() if v!=current[k]})
        except subprocess.SubprocessError as exc:
            raise RuntimeError('media rebuild failed') from exc
        return {k:v for k,v in patch.items() if v!=current[k]}

