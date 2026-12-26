"""Public synthetic acceptance evidence, NOT neural generation."""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from app.content.sol07.pipeline import ScenarioPipeline
from scripts.sol07.fixtures import FixtureAdapter, not_today, courier, bottle, traffic


async def main(state,out):
    out.mkdir(parents=True,exist_ok=True)
    summary=[]
    for maker in (not_today,courier,bottle,traffic):
        c=maker()
        adapter=FixtureAdapter(c,['missing_action','style'])
        pipeline=ScenarioPipeline(state,adapter)
        result=await pipeline.run(tenant_id='public-fixture',project_id=c['name'],revision=1,
                                  brief=c['brief'],evidence=c['sources'])
        assert result['status']=='complete',result.get('passport')
        p=result['passport']
        assert len(p['corrections'])==1 and p['handoff_ready']
        count=len(adapter.calls)
        replay=await pipeline.run(tenant_id='public-fixture',project_id=c['name'],revision=1,
                                  brief=c['brief'],evidence=c['sources'])
        assert len(adapter.calls)==count and replay['passport']==p
        evidence={'mode':'hand_authored_synthetic_adapter_not_neural_generation',
                  'source_topic':c['brief'],'planning_agent_results':result['planning']['results'],
                  'scenario_passport':p,'adapter_calls':adapter.calls,
                  'cached_repeat_calls':len(adapter.calls)-count}
        (out/(c['name']+'.json')).write_text(json.dumps(evidence,ensure_ascii=False,indent=2)+'\n')
        summary.append({'case':c['name'],'estimated_seconds':p['estimated_seconds'],'calls':count,
                        'repairs':len(p['corrections']),'cached_repeat_calls':len(adapter.calls)-count,
                        'research':p['research']['status']})
    (out/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2)+'\n')
    print(json.dumps(summary,ensure_ascii=False))


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--state',type=Path,required=True)
    parser.add_argument('--out',type=Path,required=True)
    args=parser.parse_args()
    asyncio.run(main(args.state,args.out))
