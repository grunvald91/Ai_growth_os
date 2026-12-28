"""Independent delivery checks over accepted local patches and the final MP4."""
from math import dist
import json
from pathlib import Path
import subprocess

from app.content.sol10.dial import inspect_dials
from app.content.sol10.media import decode,ff
from app.content.sol10.pipeline import read


def peak(rows,actor,hand,first,end):
    return max(step(rows,actor,hand,i) for i in range(max(first,1),end))


def step(rows,actor,hand,i):
    def point(r):
        return next(x['hands'][hand] for x in r['physical'] if x['id']==actor)
    return dist(point(rows[i-1]),point(rows[i]))


def verify(film,source,out,state,after):
    builder = film.builder
    folder = out/'repairs'/film.project
    folder.mkdir(parents=True,exist_ok=True)
    master = folder/'candidate.mp4'
    original = source/'final'/(film.project+'.mp4')
    fixed = json.loads(film.read(state['head']))
    master.write_bytes(film.read(json.loads(film.read(fixed['container']))['sha256']))
    base,_,audio = decode(original.read_bytes())
    meta,_,actual = decode(master.read_bytes())
    assert meta==base and audio.tobytes()==actual.tobytes()
    initial = read(source/(film.project+'-trace.json'))
    rows = initial.copy()
    checks = []
    for row in state['history']:
        if row['result']!='accepted':
            continue
        path = builder.work/('frames-'+row['issue'])/'trace.json'
        if not path.exists():
            continue
        render = read(path)
        lo,hi = render[0]['f'],render[-1]['f']+1
        assert all(x['doors']==initial[x['f']]['doors'] and x['mouths']==initial[x['f']]['mouths']
                   and x['actions']==initial[x['f']]['actions'] for x in render)
        rows[lo:hi] = render
        check = dict(method=row['method'],start=lo,end_exclusive=hi,frames=len(render))
        if row['method']=='release_handle':
            driven = [x for x in render if any(d['driven'] for d in x['doors'].values())]
            assert driven
            contact = [(a['id'],i) for a in driven[0]['physical'] for i,c in enumerate(a['contacts'])
                       if c and c['kind']=='handle' and c['weight']>.95]
            assert len(contact)==1
            who,hand = contact[0]
            max_error = max(next(a for a in x['physical'] if a['id']==who)['contacts'][hand]['distance']
                            for x in driven)
            event = max(range(max(1,lo),hi),key=lambda f:step(initial,who,hand,f))
            check.update(actor=who,hand=hand,frame=event,driven_frames=len(driven),max_handle_error=max_error,
                         old_delta=step(initial,who,hand,event),new_delta=step(rows,who,hand,event),
                         peak_delta=peak(rows,who,hand,lo,min(hi+1,len(rows))))
            assert max_error<=.03 and check['peak_delta']<.25 and check['new_delta']<check['old_delta']
        if row['method']=='detail_insert':
            held = [x['f'] for x in render if x['watch_readout']]
            cuts = [b['f'] for a,b in zip(render,render[1:]) if
                    dist(a['camera']['position'],b['camera']['position'])>1.5 or
                    abs(a['camera']['fov']-b['camera']['fov'])>4]
            assert cuts==[min(held),max(held)+1] and len(held)==cuts[1]-cuts[0]
            assert all(x['camera']['review']['visible'] and not x['camera']['collision'] for x in render)
            check.update(cuts=cuts,held_frames=len(held))
        checks.append(check)
    path = builder.work/'rechecked.json'
    path.write_text(json.dumps(rows))
    events = folder/'observed-events.json'
    subprocess.run(['node','scripts/sol09/events.mjs',builder.bundle,path,events],check=True)
    def clock(f):
        return [(x['kind'],x['frame'],x['actor_id'],x['object_id']) for x in read(f)['events']]
    assert clock(events)==clock(source/'observed-events.json')
    readings = inspect_dials(master,rows)
    if any(x['method']=='detail_insert' for x in checks):
        assert readings and all(x['rendered'] and not x['rendered']['inverted'] and
            x['rendered']['reading']==rows[x['f']]['watch_readout'] for x in readings)
    for check in checks:
        start,end = check['start'],check['end_exclusive']
        center = check.get('frame',(start+end)//2)
        samples = sorted({f for f in (start-2,start-1,start,start+1,center-1,center,center+1,end-2,end-1,end,end+1)
                          if 0<=f<len(rows)})
        if 'cuts' in check:
            samples = sorted({center} | {c+i for c in check['cuts'] for i in range(-3,3)})
        expr = '+'.join(f'eq(n,{f})' for f in samples)
        for tag,video in [('before',original),('after',master)]:
            ff('-i',video,'-vf',f"select='{expr}',scale=225:400,tile={len(samples)}x1",
               '-frames:v','1',folder/(check['method']+'-'+tag+'.png'))
        check['sheet_frames'] = samples
    result = dict(status=after['status'],remaining=after['issues'],missing=after['missing'],
                  checks=checks,readings=readings,decoded=meta,unchanged_audio=True,
                  confirmed_events=len(clock(events)),history=state['history'],previous=state['initial'],head=state['head'])
    (folder/'candidate.json').write_text(json.dumps(result,ensure_ascii=False,indent=2))
    (folder/'CREDITS.txt').write_bytes((source/'final/CREDITS.txt').read_bytes())
    return result,fixed

