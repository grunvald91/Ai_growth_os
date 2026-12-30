"""Frame numbers are zero based. Distances use SOL-03 scene units."""
from math import dist
import re


def issue(category,f,expected,observed,owner='motion_planner',level='P1',action=None):
    return category,f,expected,observed,owner,level,action


def dot(x,y):
    return sum(a*b for a,b in zip(x,y))


def cross(x,y):
    return [x[i-2]*y[i-1]-x[i-1]*y[i-2] for i in range(3)]


def penetration(a,b):
    delta = [x-y for x,y in zip(a['center'],b['center'])]
    depth = float('inf')
    for axis in a['axes']+b['axes']+[cross(u,v) for u in a['axes'] for v in b['axes']]:
        length = dot(axis,axis)**.5
        if length<1e-8:
            continue
        overlap = sum(h*abs(dot(axis,u)) for box in (a,b)
                      for h,u in zip(box['half'],box['axes']))-abs(dot(axis,delta))
        if overlap<=0:
            return 0
        depth = min(depth,overlap/length)
    return depth


def interpolate(a,b,t):
    def lerp(x,y):
        return [v+t*(w-v) for v,w in zip(x,y)]
    axes = []
    for u,v in zip(a['axes'],b['axes']):
        z = lerp(u,v)
        length = dot(z,z)**.5
        axes.append([x/length for x in z] if length else u)
    return dict(center=lerp(a['center'],b['center']),half=lerp(a['half'],b['half']),axes=axes)


def sweep(a,b,old_a,old_b):
    depth = penetration(a,b)
    if old_a and old_b:
        travel = sum(dist(x['center'],y['center'])+sum(h*dist(u,v) for h,u,v in
                     zip(x['half'],x['axes'],y['axes'])) for x,y in ((a,old_a),(b,old_b)))
        steps = min(128,1+int(travel/.025))
        for i in range(1,steps):
            depth = max(depth,penetration(interpolate(old_a,a,i/steps),interpolate(old_b,b,i/steps)))
    return depth


def physics(rows,prior,certificate):
    bends,plants = {},{}
    if not certificate['support'] or certificate['carry'] not in (None,'accepted'):
        yield issue('clearance',rows[0]['f'],'SOL-08 clearance',certificate)
    for r in rows:
        f = r['f']
        old = {a['id']:a for a in prior['physical']} if prior else {}
        for a in r['physical']:
            who = a['id']
            p = old.get(who)
            if p:
                jump = dist(a['hips'],p['hips'])
                if jump>.55:
                    yield issue('teleport',f,'hips delta <= .55',jump,action=who)
                for x,y in zip(a['hands']+[v['joint'] for v in a['feet']],
                               p['hands']+[v['joint'] for v in p['feet']]):
                    if dist(x,y)>.65:
                        yield issue('limb_jump',f,'delta <= .65',dist(x,y),action=who)
            for i,foot in enumerate(a['feet']):
                plant = foot['plant']
                floor = 0
                if plant and plant.startswith('cabin-') and r['boardingProbe']:
                    surface = next(s for s in r['boardingProbe']['solids'] if s['kind']=='floor')
                    floor = surface['center'][1]+surface['half'][1]
                    if any(abs(foot['point'][j]-surface['center'][j])>surface['half'][j] for j in (0,2)):
                        yield issue('cabin',f,'inside floor',foot['point'],action=who)
                if foot['sole']<floor-.008:
                    yield issue('ground',f,floor,foot['sole'],action=who)
                if not 0<=foot['knee']<=160:
                    yield issue('joint',f,'0..160 degrees',foot['knee'],action=who)
                if not p or not plant or p['feet'][i]['plant']!=plant:
                    plants[who,i] = foot['point']
                drift = dist(plants.setdefault((who,i),p['feet'][i]['point'] if p else foot['point']),foot['point'])
                if plant and drift>.025:
                    yield issue('slide',f,'plant drift <= .025',drift,action=who)
            moving = p and dist(p['hips'],a['hips'])>.012 and not (a['seat'] or a['boarding'])
            bent = moving and who in r['gait'] and min(x['knee'] for x in a['feet'])>37
            bends[who] = bends.get(who,0)+1 if bent else 0
            if bends[who]>=10:
                yield issue('crouch',f,'leg extension during gait',bends[who],action=who)
            if moving and who in r['gait'] and dist(p['hips'],a['hips'])>.12 and all(
                    dist(x['point'],y['point'])<.0001 for x,y in zip(a['feet'],p['feet'])):
                yield issue('glide',f,'moving feet','fixed feet',action=who)
            if a['seat'] and r['objects'].get(a['seat'],{}).get('occupant')!=who:
                yield issue('seat',f,who,r['objects'].get(a['seat']),action=who)
            for c in a['contacts']:
                if c and c['weight']>.98 and c['distance']>.10:
                    yield issue('lost_contact',f,c['kind'],c['distance'],action=who)
        probe = r['boardingProbe']
        if probe:
            parts = [('pelvis',probe['pelvis'])]+[(str(i)+'-'+str(j),box)
                     for i,leg in enumerate(probe['legs']) for j,box in enumerate(leg)]
            for solid in probe['solids']:
                for part,box in parts:
                    if solid['kind']=='seat-pad' and (part=='pelvis' or part.endswith(('-0','-2'))):
                        continue
                    depth = penetration(box,solid)
                    if depth>.008:
                        yield issue('boarding',f,'clearance >= -.008',depth,action=solid['name'])
        for gate in r['crossings']:
            door = r['objects'].get(gate['gate'],{})
            if door.get('openness')!='open':
                yield issue('closed_gate',f,'open',door.get('openness'),action=gate['id'])
        held = r['parcel']
        if held and held['grip'] in ('held','transferred'):
            hands = [c for a in r['physical'] if a['id']==held['holder'] for c in a['contacts']
                     if c and c['kind']=='parcel' and c['weight']>=.999 and c['distance']<=.03]
            required = 1 if r['knocking']==held['holder'] else 2
            if len(hands)<required:
                yield issue('grip',f,dict(hands=required,max_cm=3),len(hands),action=held['holder'])
        parcel = r['parcelProbe']
        if parcel:
            prev = prior and prior['parcelProbe']
            for subject in parcel['actors']:
                before = prev and next((x['torso'] for x in prev['actors'] if x['id']==subject['id']),None)
                depth = sweep(parcel['box'],subject['torso'],prev and prev['box'],before)
                if depth>.008:
                    yield issue('penetration',f,'<= .008',depth,action=subject['id'])
            if prev and dist(prev['box']['center'],parcel['box']['center'])>.7:
                yield issue('object_jump',f,'continuous parcel',parcel['box']['center'])
        prior = r


def story(plan,rows,pixels):
    event = plan['event']
    expected = [x['id'] for x in plan['actions']]
    actual = list(dict.fromkeys(k for r in rows for k in r['actions'] if k in expected))
    for a in plan['actions']:
        if a['id'] not in actual:
            yield issue('omitted',a['start'],a['id'],actual,action=a['id'])
        if a['type']=='attempt-start' and a['outcome']=='off':
            car = a['assembly']
            for r in rows:
                obj = r['objects'].get(car,{})
                if obj.get('power') not in ('off','starting') or obj.get('position')!=rows[0]['objects'][car]['position']:
                    yield issue('ignition',r['f'],'off, stationary',obj,action=a['id'])
        if a['type']=='pose' and a.get('to')=='look-at-parcel':
            active=[r.get('prop_attention') for r in rows if a['id'] in r['actions']]
            readable=[x for x in active if x and x['actor']==a['actor'] and x['holder']==a['actor']
                      and x['angle_degrees']<=36 and x['visible']]
            if len(readable)<max(6,len(active)//3):
                yield issue('prop_attention',a['start'],{'visible_aligned_frames':max(6,len(active)//3)},
                            {'visible_aligned_frames':len(readable)},'action_animator',action=a['id'])
        if a['type']=='parcel-transfer' and (rows[-1]['parcel'] or {}).get('holder')!=a['receiver']:
            yield issue('handoff',rows[-1]['f'],a['receiver'],rows[-1]['parcel'],action=a['id'])
    times = [s['value'] for s in event['after'] if re.fullmatch(r'\d\d:\d\d',s['value'])]
    for pixel in pixels:
        if not times or 'dial' not in pixel:
            continue
        d = pixel['dial']
        value = d['rendered']
        if not value or '?' in value['reading']:
            yield issue('unreadable_dial',d['f'],times,value,'camera_director','P2')
        elif value['reading'] not in times or value['inverted']:
            yield issue('dial_pixels',d['f'],times,value,'camera_director')
    if any(a.get('to')=='look-at-wrist' for a in plan['actions']) and not any(r['watch_readout'] for r in rows):
        yield issue('unreadable_time',rows[0]['f'],times,'no readout','camera_director')
    for r in rows:
        if times and 'watch_state' in r and r['watch_state'] not in times:
            yield issue('clock_state',r['f'],times,r['watch_state'],'prop_designer')
        if times and r['watch_readout'] and r['watch_readout'] not in times:
            yield issue('clock',r['f'],times,r['watch_readout'],'prop_designer')
        for obj in set(event['objects'])-set(r['objects']):
            yield issue('missing',r['f'],obj,'absent','prop_designer',action=obj)
    first = {k:next(r['f'] for r in rows if k in r['actions']) for k in actual}
    for a in plan['actions']:
        for b in plan['actions']:
            if a['end']<=b['start'] and first.get(a['id'],-1)>first.get(b['id'],10**6):
                yield issue('order',rows[0]['f'],[a['id'],b['id']],actual)


def continuity(left,right,changes):
    for k in sorted(left.keys()|right.keys()):
        if k in changes['approved'] and right.get(k) in changes['approved'][k]:
            continue
        a,b = left.get(k),right.get(k)
        if a!=b and not (k.endswith('.position') and a and b and dist(a,b)<.45):
            yield issue('continuity',changes['frame'],a,b,'continuity_editor',action=k)


def longest(values):
    run=peak=0
    for v in values:
        run=run+1 if v else 0
        peak=max(peak,run)
    return peak


def camera(rows,pixels,authorization=None):
    empty = 0
    portraits,shots = {},[]
    for i,r in enumerate(rows):
        f,view = r['f'],r['review']
        if r['collision']:
            yield issue('inside',f,'free camera',r['position'],'camera_director')
        empty = empty+1 if not view['visible'] else 0
        if empty>=12 or i<len(pixels) and pixels[i]['contrast']<2:
            yield issue('empty',f,'readable action',dict(empty_frames=empty,
                        contrast=pixels[i]['contrast'] if i<len(pixels) else None),'camera_director')
        if not shots or shots[-1][0]!=view['shot']:
            shots.append((view['shot'],f))
        elif dist(rows[i-1]['position'],r['position'])>1.5 and not (
                r.get('insert') and any(p.get('readout') for p in rows[max(0,i-6):i+7])
                and abs(rows[i-1]['fov']-r['fov'])>4):
            yield issue('camera_jump',f,'continuous shot',r['position'],'camera_director')
        speaker = view['speaker']
        allowed = (authorization or {}).get('offscreen', [])
        required = next((x for x in (authorization or {}).get('lines',[]) if
                          x['actor'] and x['start']<=f<x['end']),None)
        if f not in allowed and (required or authorization is None and speaker['actor']):
            valid=not required or (speaker['actor'],speaker['line'])==(required['actor'],required['line'])
            face=valid and bool(speaker['visible']) and speaker.get('face_points',1)>0
            mouth=valid and bool(speaker.get('mouth_visible',face))
            portraits.setdefault(required['line'] if required else speaker['line'],[]).append((f,face,mouth))
    for line,samples in portraits.items():
        n=len(samples)
        face=sum(x[1] for x in samples)/n
        mouth=sum(x[2] for x in samples)/n
        occlusion=longest(not (x[1] and x[2]) for x in samples)
        if face<.65 or mouth<.55 or occlusion>=min(8,max(3,n//2)):
            for f in (samples[0][0],samples[-1][0]):
                yield issue('hidden',f,'visible face and mouth during speech',
                    dict(frames=n,face_fraction=face,mouth_fraction=mouth,occluded_frames=occlusion),
                    'camera_director',action=line)
    if any(b[1]-a[1]<12 for a,b in zip(shots,shots[3:])):
        yield issue('rapid_cuts',shots[0][1],'readable shots',shots,'editor','P2')


def av(mouths,lines,subtitles,timings,views,pixels,speech,decoded):
    from .media import pcm,rms
    src,mix = pcm(speech),pcm(decoded)
    for line in lines:
        lo = max(0,line['audibleStartSample']-mouths[0][0]*2000)
        hi = min(len(src),line['audibleEndSample']-mouths[0][0]*2000)
        if hi-lo>2000 and (rms(src[lo:hi])<1e-5 or rms(mix[lo:hi])<1e-5):
            yield issue('inaudible',mouths[0][0]+lo//2000,'speech in stem and delivery','silent','mixer',action=line['lineId'])
    from .delivery import active_frames
    by_frame = dict(mouths)
    for f,actors in mouths:
        for actor,m in actors.items():
            if m['mouth']=='closed':
                continue
            line = next((x for x in lines if x['startSample']//2000<=f<(x['endSample']+1999)//2000
                           and x['lineId']==m['lineId']),None)
            if line is None or line['actor']!=actor:
                yield issue('mouth',f,line and line['actor'],actor,'facial_artist',action=m['lineId'])
    for i,x in enumerate(lines):
        k,f = x['lineId'],x['startSample']//2000
        if x['actor']:
            start=max(mouths[0][0],x['audibleStartSample']//2000)
            end=min(mouths[-1][0]+1,(x['audibleEndSample']+1999)//2000)
            segment=range(start,end)
            offset=(start-mouths[0][0])*2000
            active=active_frames(src[offset:offset+(end-start)*2000])
            act=[n for n in segment if n-start<len(active) and active[n-start]]
            def state(n):
                mouth=by_frame[n].get(x['actor'],{})
                return mouth.get('mouth','closed') if mouth.get('lineId')==k else 'closed'
            if act:
                opened=[state(n)!='closed' for n in act]
                fraction=sum(opened)/len(opened)
                closed_run=longest(not v for v in opened)
                shapes={state(n) for n in act}
                if fraction<.60 or closed_run>=min(7,max(3,len(act)//2)):
                    for n in (act[0],act[-1]):
                        yield issue('silent_mouth',n,'articulation over active speech',
                        dict(active=len(act),open_fraction=fraction,closed_active_run=closed_run),'facial_artist',action=k)
                elif len(act)>=10 and len(shapes)==1 and 'closed' not in shapes:
                    yield issue('static_mouth',act[0],'varying articulation',sorted(shapes),'facial_artist',action=k)
                scheduled=range(max(mouths[0][0],x['startSample']//2000),
                                min(mouths[-1][0]+1,(x['endSample']+1999)//2000))
                moving=[n for n in scheduled if state(n)!='closed']
                if moving and (abs(moving[0]-act[0])>3 or abs(moving[-1]-act[-1])>3):
                    yield issue('articulation_offset',min(moving[0],act[0]),'speech and mouth boundaries within 3 frames',
                        dict(active=[act[0],act[-1]],mouth=[moving[0],moving[-1]]),'facial_artist',action=k)
                quiet=[n for n in scheduled if n not in act and state(n)!='closed']
                if longest(n in quiet for n in scheduled)>=7:
                    yield issue('mouth_pause',quiet[0],'closed during sustained pause',len(quiet),'facial_artist',action=k)
        if i and lines[i-1]['endSample']>x['startSample']:
            yield issue('overlap',f,lines[i-1]['endSample'],x['startSample'],'editor',action=k)
        times = re.findall(r'(\d+):(\d+):(\d+),(\d+)',timings.get(k,''))
        stamps = [((int(h)*60+int(m))*60+int(s))*48000+int(ms)*48 for h,m,s,ms in times]
        expected = [x['audibleStartSample'],x['audibleEndSample']]
        if len(stamps)!=2 or any(abs(a-b)>2000 for a,b in zip(stamps,expected)):
            yield issue('subtitle_timing',f,expected,stamps,'editor',action=k)
        if subtitles.get(k)!=x['text']:
            yield issue('subtitle',f,x['text'],subtitles.get(k),'editor',action=k)


def pacing(intent,windows,pixels):
    for x in windows:
        if x['cta'] and any(x['start']<end and x['end']>start for start,end in intent['protected']):
            yield issue('cta',x['start'],'outside payoff',x,'editor',action=x['id'])
    if intent.get('reaction') is not None and intent['reaction']<.25:
        yield issue('reaction',intent['start'],'>= .25 s',intent['reaction'],'editor','P2')
    if not intent['hold']:
        still = 0
        for i,p in enumerate(pixels):
            still = still+1 if p['delta']<.1 else 0
            if still==48:
                yield issue('static',intent['start']+i,'visible progress',still,'editor','P3')

