"""Owner-approved real-model integration; no prepared adapter replies."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

from app.content.sol06.providers import GATEWAY, PROVIDER, LiveModelAdapter, valid_model
from app.content.sol07.pipeline import ALL_ROLES, CHECKERS, ScenarioPipeline

TOPICS=[
    ('not-today','Ну только не сегодня…','fiction','auto','off'),
    ('courier','Курьер торопится доставить посылку, спотыкается, но успевает её поймать','fiction','auto','off'),
    ('bottle','Почему у пластиковой бутылки газировки пять выступов на дне?','information',30,'middle'),
    ('traffic','Почему в одних странах правостороннее движение, а в других левостороннее?','information',60,'middle'),
]


async def main(state,out):
    out.mkdir(parents=True,exist_ok=True)
    author=os.getenv('SOL07_AUTHOR_MODEL','')
    reviewer=os.getenv('SOL07_REVIEW_MODEL','')
    key=os.getenv('SOL07_TEST_KEY','')
    novel=os.getenv('SOL07_NOVEL_TOPIC','').strip()
    if (not key or not valid_model(author) or not valid_model(reviewer) or author==reviewer or
        not novel or len(novel)>400 or novel.casefold() in {t[1].casefold() for t in TOPICS}):
        (out/'summary.json').write_text(json.dumps({'mode':'real_model_integration','status':'not_run',
              'reason':'missing distinct models, dedicated key or new public topic'})+'\n')
        raise SystemExit(2)
    adapter=LiveModelAdapter(SimpleNamespace(xai_base_url=GATEWAY,xai_api_key=key),
                             allowed_models=[author,reviewer],max_output_tokens=2048)
    assignments={r:(PROVIDER,reviewer if r in CHECKERS else author) for r in ALL_ROLES}
    pipeline=ScenarioPipeline(state,adapter,assignments=assignments,max_parallel=3)
    ids=str(UUID('a8c21f49-32dc-4511-9af7-415d1b045a8a'))
    results=[]
    for name,topic,genre,duration,cta in TOPICS+[('novel',novel,'auto','auto','off')]:
        brief={'topic':topic,'genre':genre,'duration':duration,'cta_position':cta}
        result=await pipeline.run(tenant_id=ids,project_id=name,revision=1,brief=brief)
        p=result.get('passport')
        evidence={'mode':'real_model_integration','brief':brief,'status':result['status'],
                  'passport':p,'model_assignments':assignments,
                  'stages':{k:v.get('steps',{}) for k,v in result.items() if isinstance(v,dict) and 'steps' in v}}
        (out/(name+'.json')).write_text(json.dumps(evidence,ensure_ascii=False,indent=2)+'\n')
        results.append({'case':name,'status':result['status'],'handoff_ready':bool(p and p['handoff_ready'])})
        (out/'summary.json').write_text(json.dumps({'mode':'real_model_integration','cases':results},indent=2)+'\n')
    print(json.dumps(results))
    if not all(r['handoff_ready'] for r in results):
        raise SystemExit(1)


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--state',type=Path,required=True)
    parser.add_argument('--out',type=Path,required=True)
    args=parser.parse_args()
    asyncio.run(main(args.state,args.out))
