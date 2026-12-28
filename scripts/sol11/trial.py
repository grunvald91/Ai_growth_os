"""Public integration harness; does not pass expectations or case labels to critics."""
from __future__ import annotations
import argparse
import asyncio
import json
from pathlib import Path
import subprocess
import sys
import signal

from app.content.sol11.pipeline import generate, read, write
from scripts.sol11.cases import BASE, VARIATIONS, LIMITS, RENDER, request


async def run(args):
    args.out.mkdir(parents=True,exist_ok=True)
    (args.out/'source-sha.txt').write_text(subprocess.check_output(['git','rev-parse','HEAD'],text=True))
    names=[args.case] if args.case else [*BASE,*VARIATIONS,*LIMITS]
    results=[]
    for i,name in enumerate(names):
        req=request(name)
        # IDs are opaque and carry no expected action or defect. Same scope for replay.
        project='trial-'+str(list(dict.fromkeys([*BASE,*VARIATIONS,*LIMITS])).index(name)+1)
        out=args.out/name
        recovered=None
        if not args.plan_only:
            # Kill a separate process at a durable assembly checkpoint, then
            # resume the identical scoped request in this process.
            worker='''import asyncio,json,os,signal,sys
from pathlib import Path
from app.content.sol11.pipeline import generate
r=asyncio.run(generate(json.loads(sys.stdin.read()),state=Path(sys.argv[1]),out=Path(sys.argv[2]),project=sys.argv[3],plan_only=True))
if r["status"]!="planned":sys.exit(2)
os.kill(os.getpid(),signal.SIGKILL)
'''
            killed=subprocess.run([sys.executable,'-c',worker,str(args.state),str(out/'interrupted'),project],
                                  input=json.dumps(req),text=True,timeout=120)
            assert killed.returncode==-signal.SIGKILL,killed.returncode
            recovered=read(out/'interrupted/result.json')
            assert recovered['status']=='planned'
        result=await generate(req,state=args.state,out=out,project=project,model=args.model,plan_only=args.plan_only)
        print(name,result['status'],result.get('stage'),result.get('limitations'),result.get('reason'),flush=True)
        record=dict(case=name,**result)
        if recovered:
            record['recovery']=dict(exit='SIGKILL after durable assembly',checkpoint=recovered,resume_role_calls=result['role_calls'])
            assert result['role_calls']==0
        if args.plan_only and result['status']=='planned':
            repeated=await generate(req,state=args.state,out=out/'replay',project=project,plan_only=True)
            record['replay_calls']=repeated['role_calls']
            assert repeated['role_calls']==0, name
        if not args.plan_only and result.get('mp4'):
            replay=await generate(req,state=args.state,out=out/'replay',project=project,model=args.model)
            record['replay']=replay
            journal=read(out/'replay/cache.json')
            assert not journal['scenario_calls'] and not journal['staging_calls']
            assert journal['media']['syntheses']==0 and not journal['media']['render']['executed'] and not journal['media']['preflight']['executed']
            assert not journal['media']['mix']['executed']
            assert (out/'result.mp4').read_bytes()==(out/'replay/result.mp4').read_bytes()
            if name=='wrong-door':
                changed=await generate(dict(req,music=True),state=args.state,out=out/'music-revision',project=project,
                                       model=args.model,revision=2)
                record['music_revision']=changed
                if changed.get('mp4'):
                    j=read(out/'music-revision/cache.json')
                    assert not j['scenario_calls'] and not j['staging_calls']
                    assert j['media']['syntheses']==0 and not j['media']['render']['executed'] and not j['media']['preflight']['executed']
                    assert j['media']['mix']['executed'] and j['media']['lines']==journal['media']['lines']
                    assert j['media']['render']['artifacts']==journal['media']['render']['artifacts']
                spoken=read(out/'composed-plan.json')['lines']
                edit=dict(before=spoken[-1]['text'],after='Теперь ясно.')
                line_rev=await generate(dict(req,music=True,line_edit=edit),state=args.state,out=out/'speech-revision',
                                       project=project,model=args.model,revision=3)
                record['speech_revision']=line_rev
                if line_rev.get('mp4'):
                    j=read(out/'speech-revision/cache.json')
                    assert j['media']['syntheses']==1
                    keys=[l['id'] for l in spoken[:-1]]
                    assert all(j['media']['lines'][k]==journal['media']['lines'][k] for k in keys)
                    stats=read(out/'speech-revision/media'/('sol11-'+project+'-frame-cache.json'))
                    record['speech_revision_picture_scope']=dict(rendered=len(stats['rendered']),reused=len(stats['reused']),
                                                                verified=stats['validated_reuse'],from_prior=len(stats['from_prior']),
                                                                verified_prior=stats['validated_prior'])
                    assert stats['from_prior'] and stats['validated_prior']
            if name=='last-second':
                # Change one approved action detail (watch readout), leaving
                # all other clauses intact. Record actual invalidations.
                edited=req['description'].replace('проверяет часы','проверяет часы 08:15')
                action_rev=await generate(dict(req,description=edited),state=args.state,out=out/'action-revision',
                                          project=project,model=args.model,revision=2)
                record['action_revision']=action_rev
                if action_rev.get('mp4'):
                    assert read(out/'action-revision/composed-plan.json')['clock']=='08:15'
                    j=read(out/'action-revision/cache.json')
                    stats=read(out/'action-revision/media'/('sol11-'+project+'-frame-cache.json'))
                    record['action_revision_picture_scope']=dict(rendered=len(stats['rendered']),reused=len(stats['reused']),
                                                                 verified=stats['validated_reuse'],from_prior=len(stats['from_prior']),
                                                                verified_prior=stats['validated_prior'])

        results.append(record)
        write(args.out/'trials.json',results)
    if args.plan_only:
        assert all(r['status']=='planned' if r['case'] in RENDER else r['status']=='unsupported_capability' for r in results),results
    else:
        # Distinguish an actual assembled master from a blocked generation.
        assert all(r.get('mp4') and (args.out/r['case']/r['mp4']).is_file() for r in results),results
        # A master with unresolved deterministic blocking issues is not a pass.
        assert all(r.get('blocking')==0 for r in results),results
        assert all(r.get(k,{'blocking':0}).get('blocking')==0 for r in results
                   for k in ('music_revision','speech_revision','action_revision')),results


if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--state',type=Path,required=True)
    p.add_argument('--case',choices=[*BASE,*VARIATIONS,*LIMITS])
    p.add_argument('--model',type=Path)
    p.add_argument('--plan-only',action='store_true')
    asyncio.run(run(p.parse_args()))
