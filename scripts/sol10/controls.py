"""Blind mutations of real SOL-09 deliverables. Only the harness knows case numbers."""
import json
from pathlib import Path
import numpy as np
from app.content.sol10.media import pcm,wav,ff


def cases(film,out):
    base = film.assets
    def raw(k):
        return film.read(base[k])
    def data(k):
        return json.loads(raw(k))
    def change(n,cat,k,value):
        return n,cat,{**base,k:film.put(value)},k
    def video(n,cat,filters,extra=None):
        folder = out/str(n)
        folder.mkdir(exist_ok=True)
        master = film.read(data('container')['sha256'])
        source = folder/'source.mp4'
        source.write_bytes(master)
        before = folder/'before.mp4'
        if filters:
            ff('-i',source,*filters,before)
        else:
            before.write_bytes(master[:512])
        source.unlink()
        assets = dict(base)
        film.master(before.read_bytes(),assets)
        if extra:
            k,value = extra
            assets[k] = film.put(value)
        return n,cat,assets,'container'
    if film.project=='not-today':
        rows = data('events/s2')
        next(r for r in rows if r['watch_readout'])['watch_readout']='07:15'
        yield change(1,'clock','events/s2',rows)
        rows = data('motion/s3')
        foot = next(x for r in rows for x in r['physical'][0]['feet'] if (x['plant'] or '').startswith('cabin-'))
        foot['sole'] -= .22
        foot['point'][1] -= .22
        yield change(2,'ground','motion/s3',rows)
        rows = data('motion/s3')
        for r in rows[:90]:
            for x in r['physical'][0]['feet']:
                x['knee']=62.
        yield change(3,'crouch','motion/s3',rows)
        rows = data('motion/s3')
        for r in rows[:85]:
            for x in r['physical'][0]['feet']:
                if x['plant']:
                    x['point'][0] += .04*(r['f']-rows[0]['f'])
        yield change(4,'slide','motion/s3',rows)
        rows = data('events/s2')
        del rows[12]['objects']['watch']
        yield change(6,'missing','events/s2',rows)
        rows = data('events/s4')
        for r in rows[20:]:
            r['objects']['car']['power']='on'
        yield change(19,'ignition','events/s4',rows)
    if film.project=='doorstep':
        rows = data('motion/s4')
        p = rows[62]['parcelProbe']
        p['box']['center']=p['actors'][1]['torso']['center']
        yield change(5,'penetration','motion/s4',rows)
        yield video(7,'empty',['-vf',"drawbox=color=gray:t=fill:enable='between(n,12,35)'",
                    '-c:v','libx264','-preset','veryfast','-c:a','copy'])
        rows = data('view/s5')
        for r in rows:
            r['review']['speaker'].update(visible=False,mouth_visible=False,face_points=0)
        yield change(8,'hidden','view/s5',rows)
        rows = data('view/s2')
        rows[10]['collision']=True
        yield change(9,'inside','view/s2',rows)
        rows = data('motion/s1')
        rows[16]['physical'][0]['hips'][0]+=2
        yield change(10,'teleport','motion/s1',rows)
        edge = data('right/s2')
        edge['entry-door.openness']='open'
        yield change(11,'continuity','right/s2',edge)
        edge = data('right/s2')
        edge['courier.jacket']='red'
        yield change(12,'continuity','right/s2',edge)
        k = 'media/line/s5-line-1'
        wrong = data('line/s5-line-1')
        wrong['voice'] = data('line/s5-line-2')['voice']
        yield 13,'voice',{**base,k:base['media/line/s5-line-2'],'line/s5-line-1':film.put(wrong)},k
        x = pcm(raw(k))
        y = x.copy()
        for i in range(0,len(y)-959,960):
            part = y[i:i+960]
            if np.std(part)>.001:
                part *= .04/np.sqrt(np.mean(part**2))
        yield change(14,'flat_delivery',k,wav(y))
        yield change(15,'clipped',k,wav(x[:len(x)//2]))
        rows = data('mouths/s5')
        for f,actors in rows:
            if actors['courier']['mouth']!='closed':
                actors['customer'],actors['courier']=actors['courier'],actors['customer']
        yield change(16,'mouth','mouths/s5',rows)
        a = pcm(raw('media/actions/s1'))
        b = a.copy()
        b[26000:34000]=0
        yield video(17,'missing_effect',['-af',"volume=0:enable='between(t,0.50,0.73)'",'-c:v','copy',
                    '-c:a','aac','-b:a','256k'],('media/actions/s1',wav(b)))
        cues = data('cues/s1')
        cues.append(dict(id='impact',frame=5,kind='parcel-drop'))
        yield video(18,'extra',['-f','lavfi','-i','sine=frequency=110:duration=0.11',
                    '-filter_complex','[1:a]adelay=208:all=1[hit];[0:a][hit]amix=inputs=2:normalize=0[a]',
                    '-map','0:v','-map','[a]','-c:v','copy','-c:a','aac','-b:a','256k'],('cues/s1',cues))
        yield video(20,'mix_shift',['-af','adelay=125:all=1,atrim=end_sample=818000','-c:v','copy',
                    '-c:a','aac','-b:a','256k'])
        bed = pcm(raw('media/atmosphere/s1'))
        bed[26000:33000] = np.random.default_rng(42).uniform(-.9,.9,7000)
        yield video(21,'masking',['-f','lavfi','-i','anoisesrc=duration=0.15:seed=42',
                    '-filter_complex','[1:a]adelay=541:all=1[bed];[0:a][bed]amix=inputs=2:normalize=0[a]',
                    '-map','0:v','-map','[a]','-c:v','copy','-c:a','aac','-b:a','256k'],
                    ('media/atmosphere/s1',wav(bed)))
        subs = data('subtitles/s5')
        subs['s5-line-1']='Опоздал!'
        yield change(22,'subtitle','subtitles/s5',subs)
        yield video(24,'container',None)
        line=data('line/s5-line-1')
        lo,hi=line['audibleStartSample']//2000,(line['audibleEndSample']+1999)//2000
        rows=data('mouths/s5')
        for f,actors in rows:
            if lo<=f<hi and f!=lo+3:
                actors[line['actor']]=dict(mouth='closed',lineId=None)
        yield change(39,'silent_mouth','mouths/s5',rows)
        rows=data('view/s5')
        for r in rows:
            if lo<=r['f']<hi and r['f']!=lo+3:
                r['review']['speaker'].update(visible=False,mouth_visible=False,face_points=0)
        yield change(40,'hidden','view/s5',rows)
    if film.project=='courier-cta':
        edits = data('edit/s5')
        cta = next(x for x in data('edit/s3') if x['cta'])
        edits.append(dict(cta,start=295,end=320))
        yield change(23,'cta','edit/s5',edits)

