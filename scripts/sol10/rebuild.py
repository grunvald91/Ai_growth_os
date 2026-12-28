"""Local SOL-06 repair executors. No reference master, control key or expected output."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile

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
        if cat=='dial_pixels':
            return 'detail_insert'
        if cat in ('ground','crouch','slide','joint','glide','teleport','penetration','object_jump',
                   'closed_gate','grip','lost_contact','boarding','seat','cabin'):
            return 'solve_motion'
        if cat in ('missing','omitted','ignition','handoff','order'):
            return 'stage_event'
        if cat in ('inside','hidden','camera_jump'):
            return 'frame_subject'
        if cat in ('voice','flat_delivery','wav_changed','clipped') and self.model:
            return 'synthesize_line'
        if cat in ('missing_effect','extra','masking','mix_shift','delivery_difference','offset','inaudible'):
            return 'remix'
        if cat=='container':
            return 'remux'
        if cat=='empty':
            return 'render_span'

    def outputs(self,issue,current):
        method = self.recipe(issue)
        if method not in ('render_span','remux','remix','release_handle','detail_insert'):
            return set()
        keys = {k for k in current if k=='container' or k.startswith(('pixels/','media/decoded/'))}
        if method in ('release_handle','detail_insert','render_span'):
            keys.update(k+'/'+issue['scene_id'] for k in ('motion','view','mouths','events'))
        if method=='remix':
            keys.update(k+'/'+issue['scene_id'] for k in ('media/actions','media/atmosphere','cues'))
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
        kind = {'solve_motion':'motion','stage_event':'events','frame_subject':'view'}[method]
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
        details = []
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
            if t['mouths']!=mouths[i][1] or t['actions']!=events[i]['actions']:
                raise ValueError('unapproved mouth or action edit')
            motion[i].update(select(t,'physical parcel parcelProbe boardingProbe objects'))
            view[i].update(select(t['camera'],'review position collision fov'))
            events[i].update(select(t,'objects actions parcel watch_readout'))
            if method=='detail_insert' and (not t['camera']['review']['visible'] or bool(t['watch_readout'])!=(t['f'] in hold)):
                raise ValueError('lost dial witness')
        for field,data in [('view',view),('events',events),('motion',motion)]:
            patch[field+'/'+s] = self.film.put(data)
        src = self.film.root/json.loads(self.film.read(current['container']))['sha256']
        dest = path/'candidate.mp4'
        splice(src,path,[[lo,hi]],dest)
        probes = [select(t,'f watch_readout keyEvents') for t in rows if t['watch_readout']]
        probes += [r for r in self.film.dial_probes if not lo<=r['f']<hi]
        self.film.master(dest.read_bytes(),patch,probes=sorted(probes,key=lambda t:t['f']))
        self.log.append(dict(method=method,start=lo,end_exclusive=hi,issue=issue['issue_id'],
                             audio='unchanged',frames=hi-lo))
        return dest

    def remix(self,method,scene,patch):
        # SOL-05 builds fresh effect waveforms and the bus from contact-linked
        # decisions, staged dialogue and the silent video. Never read final/.
        if self.mix is None:
            target = self.work/'mix'
            subprocess.run([sys.executable,'-m','scripts.sol10.remix',self.source,target],
                           check=True,stdout=subprocess.DEVNULL,timeout=240)
            self.mix = target
            self.log.append(dict(method='sol05.work',inputs=['mix-input','mix-settings','dialogue','silent_video']))
        if method=='remix':
            start,end = self.bounds[scene]
            for stem in ('actions','atmosphere'):
                x = media.pcm((self.mix/(stem+'.wav')).read_bytes())
                patch['media/'+stem+'/'+scene] = self.film.put(media.wav(x[start*2000:end*2000]))
            patch['cues/'+scene] = self.film.put([c for c in read(self.mix/'synchronization.json')['cues']
                if c['role']=='actions' and start<=c['frame']<end])
        # Copy encoded picture; rebuild AAC from the regenerated mix.
        dest = self.work/'repaired.mp4'
        media.ff('-i',self.source/'ServGo-SOL-04.mp4','-i',self.mix/'mix-full.wav',
                 '-map','0:v:0','-map','1:a:0','-c:v','copy','-c:a','aac','-b:a','256k','-movflags','+faststart',dest)
        self.log.append(dict(method=method,scene=scene,picture='stream_copy',audio='aac'))
        return dest

    async def build(self,issue,current):
        method = self.recipe(issue)
        if method in ('solve_motion','stage_event','frame_subject'):
            return self.project(issue,current,method)
        if method=='synthesize_line':
            return await self.speak(issue,current)
        patch = {}
        try:
            if method in ('release_handle','detail_insert','render_span'):
                self.render(issue,current,patch)
            else:
                target = self.remix(method,issue['scene_id'],patch)
                self.film.master(target.read_bytes(),patch)
        except subprocess.SubprocessError as exc:
            raise RuntimeError('media rebuild failed') from exc
        return {k:v for k,v in patch.items() if v!=current[k]}
