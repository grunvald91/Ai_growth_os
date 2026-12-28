"""Blind MP4 mutations and interrupted multi-defect transactions."""
import json
from pathlib import Path
import subprocess
import numpy as np
from app.content.sol10 import media
from app.content.sol10.pipeline import read
from .insert import splice


def source(film,assets):
    return film.root/json.loads(film.read(assets['container']))['sha256']


def stereo(path):
    raw=media.ff('-i',path,'-map','0:a:0','-ac','2','-ar','48000','-f','f32le','-')
    return np.frombuffer(raw,'<f4').reshape(-1,2).copy()


def isolated_step(events,lines):
    # A missing step is independent of speech: do not choose a cue whose
    # onset overlaps any utterance that a combined scenario can also mutate.
    return next(e for e in events if e['kind']=='footstep' and all(
        e['frame']*2000+4800<=l['startSample'] or e['frame']*2000>=l['endSample'] for l in lines))


def edit_audio(film,assets,folder,change):
    src=source(film,assets)
    y=stereo(src)
    bed=stereo(film.builder.source/'final/atmosphere.wav')
    y=y[:len(bed)]
    lines=read(film.builder.source/'dialogue/speech-timeline.json')['lines']
    events=read(film.builder.source/'observed-events.json')['events']
    first=lines[0]
    lo,hi=first['startSample'],first['endSample']
    if change=='tail':
        a=max(0,lo-3600)
        y[a:]=bed[a:]
    elif change=='all':
        for x in lines:
            a,b=x['startSample'],x['endSample']
            y[a:b]=bed[a:b]
    elif change=='one':
        y[lo:hi]=bed[lo:hi]
    elif change=='other':
        other=lines[1]
        replacement=y[other['startSample']:other['endSample']].copy()
        n=min(len(replacement),hi-lo)
        y[lo:hi]=bed[lo:hi]
        y[lo:lo+n]=replacement[:n]
    elif change=='end':
        a=first['audibleStartSample']
        b=first['audibleEndSample']
        cut=a+int((b-a)*.64)
        y[cut:hi]=bed[cut:hi]
    elif change=='begin':
        cut=lo+int((hi-lo)*.36)
        y[lo:cut]=bed[lo:cut]
    elif change=='quiet':
        y[lo:hi]=bed[lo:hi]+.08*(y[lo:hi]-bed[lo:hi])
    elif change=='shift':
        n=8000
        y[lo:hi]=np.vstack([bed[lo:lo+n],y[lo:hi-n]])
    elif change=='motor':
        e=next(e for e in events if e['kind']=='starter-decay')
        a=e['frame']*2000
        b=min(len(y),a+48000)
        t=np.arange(b-a)/48000
        # A sustained regular motor effect replaces the failed-start release.
        tone=.17*np.sin(2*np.pi*43*t)+.06*np.sin(2*np.pi*86*t)+.04*np.sin(2*np.pi*129*t)
        y[a:b]=np.clip(y[a:b]+tone[:,None],-.95,.95)
    elif change=='step':
        e=isolated_step(events,lines)
        a=e['frame']*2000
        b=a+4800
        y[a:b]=bed[a:b]
    else:
        raise ValueError(change)
    raw=folder/'altered.f32'
    raw.write_bytes(y.astype('<f4').tobytes())
    dest=folder/'altered.mp4'
    media.ff('-i',src,'-f','f32le','-ar','48000','-ac','2','-i',raw,'-map','0:v:0','-map','1:a:0',
             '-c:v','copy','-c:a','aac','-b:a','256k',dest)
    raw.unlink()
    return dest.read_bytes()


def edit_visual(film,assets,folder,change):
    src=source(film,assets)
    lines=read(film.builder.source/'dialogue/speech-timeline.json')['lines']
    first=next(x for x in lines if x['actor'])
    lo=first['audibleStartSample']//2000
    hi=(first['audibleEndSample']+1999)//2000
    path=folder/'mutation'
    path.mkdir(exist_ok=True)
    details=[i for k,v in assets.items() if k.startswith('render_plan/') for i in json.loads(film.read(v))]
    if change=='clock':
        probes=[p for k,v in assets.items() if k.startswith('dial_probes/') for p in json.loads(film.read(v))]
        lo,hi=probes[0]['f'],probes[-1]['f']+1
    elif change in ('parcel','penetration'):
        trace=read(film.builder.source/(film.project+'-trace.json'))
        valid=[x['f'] for x in trace if x['parcelProbe'] and x['parcel'] and x['parcel'].get('grip')=='transferred']
        lo=valid[0];hi=min(lo+10,valid[-1]+1)
        if change=='penetration':
            lo=next(f['start'] for f in film.fragments if f['fragment_id']=='s4')+62
            hi=lo+3
    if change=='freeze':
        media.ff('-i',src,'-vf',f"select='eq(n,{lo})'",'-frames:v','1',path/(str(lo)+'.png'))
        for f in range(lo+1,hi):
            (path/(str(f)+'.png')).write_bytes((path/(str(lo)+'.png')).read_bytes())
    else:
        req=dict(bundle=str(film.builder.bundle),detailInserts=details,lo=lo,hi=hi,
                 actor=first['actor'],change=change)
        (path/'request.json').write_text(json.dumps(req))
        subprocess.run(['node','scripts/sol10/mutate.mjs',path],check=True,timeout=420)
    dest=folder/'altered.mp4'
    splice(src,path,[[lo,hi]],dest)
    return dest.read_bytes()


def mutation(film,assets,folder,domain,change):
    folder.mkdir(parents=True,exist_ok=True)
    raw=(edit_audio if domain=='audio' else edit_visual)(film,assets,folder,change)
    updated=dict(assets)
    film.master(raw,updated)
    return updated


def cases(film,out):
    tests=[]
    if film.project=='doorstep':
        tests=[(25,'audio','tail'),(26,'audio','one'),(27,'audio','other'),(28,'audio','end'),
               (29,'visual','mouth'),(30,'visual','actor'),(32,'visual','parcel'),
               (34,'audio','step'),(35,'visual','freeze'),(36,'audio','shift'),
               (37,'audio','begin'),(38,'audio','quiet')]
    elif film.project=='not-today':
        tests=[(31,'visual','clock'),(33,'audio','motor')]
    for n,domain,change in tests:
        f=out/str(n)
        a=mutation(film,film.assets,f,domain,change)
        (f/'altered.mp4').replace(f/'before.mp4')
        expected='speech_delivery' if domain=='audio' and change not in ('motor','step') else (
            'audio_delivery' if domain=='audio' else 'picture_delivery')
        yield n,expected,a,'container'


async def combined(film,original,out):
    from .rebuild import Rebuild
    from .report import write
    if film.project not in ('not-today','doorstep'):
        return []
    results=[]
    for label in ('A','C') if film.project=='not-today' else ('B',):
        folder=out/('combined-'+label)
        folder.mkdir(exist_ok=True)
        log_start=len(film.builder.log)
        a=dict(original if label=='C' else film.assets)
        if label=='A':
            a=mutation(film,a,folder/'1','visual','clock')
            a=mutation(film,a,folder/'2','audio','step')
            # Component and delivered speech independently damaged.
            line=read(film.builder.source/'dialogue/speech-timeline.json')['lines'][0]
            key='media/line/'+line['lineId']
            x=media.pcm(film.read(a[key]))
            a[key]=film.put(media.wav(x[:len(x)//2]))
            a=mutation(film,a,folder/'3','audio','one')
            categories={'picture_delivery','audio_delivery','clipped','speech_delivery'}
        elif label=='B':
            a=mutation(film,a,folder/'1','visual','actor')
            rows=json.loads(film.read(a['motion/s4']))
            p=rows[62]['parcelProbe']
            p['box']['center']=p['actors'][1]['torso']['center']
            a['motion/s4']=film.put(rows)
            a=mutation(film,a,folder/'parcel','visual','penetration')
            a=mutation(film,a,folder/'2','audio','shift')
            categories={'picture_delivery','penetration','speech_delivery'}
        else:
            a=mutation(film,a,folder/'1','audio','all')
            categories={'limb_jump','dial_pixels','speech_delivery'}
        rev=7000+ord(label)*100
        before=await film.inspect(a,rev)
        seen={x['category'] for x in before['issues'].values()}
        def found(cat,*,action=None,frame=None):
            return any(x['category']==cat and (action is None or x['action_id']==action) and
                       (frame is None or x['frame_start']<=frame<=x['frame_end']) for x in before['issues'].values())
        timeline=read(film.builder.source/'dialogue/speech-timeline.json')['lines']
        if label=='A':
            step=isolated_step(read(film.builder.source/'observed-events.json')['events'],timeline)
            clock=next(p['f'] for k,v in a.items() if k.startswith('dial_probes/') for p in json.loads(film.read(v)))
            independent_evidence=dict(clock=found('picture_delivery',frame=clock),
                step=found('audio_delivery',frame=step['frame']) or found('delivery_difference',action=step['id']),
                line=found('clipped',action=timeline[0]['lineId']) and found('speech_delivery',action=timeline[0]['lineId']))
        elif label=='B':
            spoken=next(l for l in timeline if l['actor'])
            first=(spoken['audibleStartSample']//2000)
            penetration=next(f['start'] for f in film.fragments if f['fragment_id']=='s4')+62
            independent_evidence=dict(hidden=found('picture_delivery',frame=first),
                penetration=found('penetration',frame=penetration) and found('picture_delivery',frame=penetration),
                shifted_line=found('speech_delivery',action=spoken['lineId']))
        else:
            independent_evidence=dict(hand=found('limb_jump'),clock=found('dial_pixels'),
                speech=all(found('speech_delivery',action=l['lineId']) for l in timeline))
        checkpoint,_=await film.repair(a,{},rev,budget=1)
        previous=checkpoint['head']
        logs=film.builder.log[log_start:]
        source_dir,model=film.builder.source,film.builder.model
        film.builder.close()
        from .run import load
        reopened=load(source_dir.parent,film.root.parent,film.project)
        reopened.builder=Rebuild(reopened,source_dir,model)
        film.builder=reopened.builder
        state,after=await reopened.repair(a,{},rev,budget=12)
        restored=state['history'][0]==checkpoint['history'][0] and len(state['history'])>=2 and state['history'][1]['before']==previous
        fixed=json.loads(film.read(state['head']))
        preserves=[]
        for item in state['history']:
            if item.get('result')=='accepted' and item['method']=='remix':
                old=json.loads(film.read(item['before']))
                new=json.loads(film.read(item['candidate']))
                keys=[k for k in old if k.startswith('media/video/') or k=='picture_source']
                preserves.append(all(old[k]==new[k] for k in keys))
        ok=categories<=seen and all(independent_evidence.values()) and restored and not after['issues'] and all(preserves) and any(preserves) and all(x['result']=='accepted' for x in state['history'])
        for tag,doc in [('before',a),('after',fixed)]:
            p=folder/(tag+'.mp4')
            p.write_bytes(source(film,doc).read_bytes())
            media.ff('-i',p,'-vn','-ar','48000',folder/(tag+'.wav'))
        write(folder/'before-review.json',before)
        write(folder/'after-review.json',after)
        record=dict(id=label,project=film.project,detected=sorted(seen),expected=sorted(categories),
                    verified=ok,resumed=restored,independent_evidence=independent_evidence,audio_preserved_picture=preserves,checkpoint=previous,head=state['head'],history=state['history'],
                    operations=logs+film.builder.log,initial=state['initial'])
        write(folder/'result.json',record)
        results.append(record)
        print('combined',label,ok,seen,[x['category'] for x in after['issues'].values()],state.get('errors'),flush=True)
    return results
