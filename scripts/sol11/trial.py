"""Public integration harness; does not pass expectations or case labels to critics."""
from __future__ import annotations
import argparse
import asyncio
import json
from pathlib import Path
import subprocess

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
        result=await generate(req,state=args.state,out=out,project=project,model=args.model,plan_only=args.plan_only)
        print(name,result['status'],result.get('stage'),result.get('limitations'),result.get('reason'),flush=True)
        record=dict(case=name,**result)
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
        results.append(record)
        write(args.out/'trials.json',results)
    if args.plan_only:
        assert all(r['status']=='planned' if r['case'] in RENDER else r['status']=='unsupported_capability' for r in results),results
    else:
        # Distinguish an actual assembled master from a blocked generation.
        assert all(r.get('mp4') and (args.out/r['case']/r['mp4']).is_file() for r in results),results


if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--state',type=Path,required=True)
    p.add_argument('--case',choices=[*BASE,*VARIATIONS,*LIMITS])
    p.add_argument('--model',type=Path)
    p.add_argument('--plan-only',action='store_true')
    asyncio.run(run(p.parse_args()))
