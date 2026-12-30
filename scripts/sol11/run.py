"""Single operator entry point; no UI, paid provider or alternative renderer."""
import argparse
import asyncio
import json
from pathlib import Path

from app.content.sol11.pipeline import generate
from app.content.sol11.modes import Execution


def main():
    p=argparse.ArgumentParser()
    p.add_argument('--description',required=True)
    p.add_argument('--language',default='ru')
    p.add_argument('--seconds',type=lambda x: 'auto' if x=='auto' else int(x),default=18)
    p.add_argument('--aspect',default='9:16')
    p.add_argument('--music',action='store_true')
    p.add_argument('--cta',default='')
    p.add_argument('--style',default='voxel')
    p.add_argument('--state',type=Path,required=True)
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--project',required=True)
    p.add_argument('--revision',type=int,default=1)
    p.add_argument('--model',type=Path)
    p.add_argument('--replace-line',nargs=2,metavar=('BEFORE','AFTER'))
    p.add_argument('--plan-only',action='store_true')
    p.add_argument('--executor-mode',choices=['offline','simulated'],default='offline')
    args=p.parse_args()
    req={k:getattr(args,k) for k in ('description','language','seconds','aspect','music','cta','style')}
    if args.replace_line:req['line_edit']={'before':args.replace_line[0],'after':args.replace_line[1]}
    result=asyncio.run(generate(req,state=args.state,out=args.out,project=args.project,
                               revision=args.revision,model=args.model,plan_only=args.plan_only,execution=Execution(args.executor_mode)))
    print(json.dumps({k:v for k,v in result.items() if k not in ('compiler','limitations')},ensure_ascii=False))


if __name__=='__main__':
    main()
