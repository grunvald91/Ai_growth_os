"""Actions-only fixture/live evidence. Writes synthetic inputs and sanitized reports."""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import replace
import json
import os
from pathlib import Path
from types import SimpleNamespace

from app.content.sol06.contracts import ROLES, make_demo
from app.content.sol06.engine import Orchestrator, Step

ROOT=Path(__file__).resolve().parents[2]


def dump(path,value):
    path.write_text(json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False)+'\n',encoding='utf-8')


async def demonstrate(doc,out,state):
    demo=make_demo(doc)
    common={k:demo[k] for k in ('tenant_id','project_id','inputs')}
    plan=[Step(**s) for s in demo['steps']]
    calls=[]
    active=peak=0
    bad=True
    async def stub(role,payload):
        nonlocal active,peak,bad
        active+=1;peak=max(peak,active)
        calls.append({'role':role.role,'model':role.model,'repair':payload.get('repair'),
                      'dependency_keys':sorted(payload['dependencies']),'projected_keys':sorted(payload['context'])})
        try:
            await asyncio.sleep(.018)
            raw=json.dumps({role.output_field:{'text':f'Тестовый артефакт {role.role}.','object_ids':[]}},ensure_ascii=False)
            if role.role=='dialogue_writer' and bad:
                raw='{"invalid":'
                bad=False
            return {'output':raw,'provider':role.provider,'model':role.model,'tokens':None}
        finally:
            active-=1
    fresh=lambda: Orchestrator(state,stub,max_parallel=4)
    first=await fresh().run(revision=1,passport=doc,steps=plan,**common)
    count=len(calls)
    repeated=await fresh().run(revision=1,passport=doc,steps=plan,**common)
    assert len(calls)==count and all(x['status']=='cached' for x in repeated['steps'].values())
    changed=json.loads(json.dumps(common))
    changed['inputs']['music_editor']['music_brief']='Новое настроение музыки, без изменений картинки.'
    affected=await fresh().run(revision=2,passport=doc,steps=plan,**changed)
    assert {k for k,v in affected['steps'].items() if v['status']=='complete'}=={'music_editor','qa_sound'}
    changed_doc=json.loads(json.dumps(doc))
    line=next(x for x in changed_doc['dialogue']['speech'] if x['id']=='clock-line')
    line['text']='Это изменённая тестовая реплика для проверки графа.'
    dialogue=make_demo(changed_doc)
    dialogue['inputs']['music_editor']=changed['inputs']['music_editor']
    revoiced=await fresh().run(revision=3,passport=changed_doc,steps=plan,
                              **{k:dialogue[k] for k in ('tenant_id','project_id','inputs')})
    for role in ('screenwriter','director','environment_artist','character_designer','prop_designer','animator','music_editor'):
        assert revoiced['steps'][role]['status']=='cached', role
    for role in ('dialogue_writer','facial_artist','voice_director','picture_editor'):
        assert revoiced['steps'][role]['status']=='complete', role
    assert first['status']==affected['status']==revoiced['status']=='complete' and peak>=2
    assert [r['status'] for r in first['journal'] if r['step']=='dialogue_writer']==['running','retry','running','complete']

    # A deliberately interrupted wave leaves completed upstream work and one ambiguous stub attempt.
    stop=True
    async def interrupted(role,payload):
        nonlocal stop
        if role.role=='dialogue_writer' and stop:
            stop=False
            raise asyncio.CancelledError
        return await stub(role,payload)
    recovery_plan=[Step('story','screenwriter',demo['project_id']),
                   Step('dialogue','dialogue_writer',demo['project_id'],('story',))]
    jobs=dict(tenant_id=demo['tenant_id'],project_id='sol06-recovery',revision=1,
              passport=doc,steps=[replace(s,item_id='sol06-recovery') for s in recovery_plan],inputs={})
    try:
        await Orchestrator(state,interrupted).run(**jobs)
    except asyncio.CancelledError:
        pass
    recovered=await Orchestrator(state,interrupted).run(**jobs)
    assert recovered['steps']['story']['status']=='cached'
    assert recovered['steps']['dialogue']['attempt']==2
    assert recovered['status']=='complete'
    dump(out/'fixture-demonstration.json',{'mode':'stub_only','peak_parallel':peak,'calls':calls,
         'first':first,'repeat':repeated,'music_only_edit':affected,'dialogue_only_edit':revoiced,'after_restart':recovered,
         'selected_model_config':{r.role:{'provider':r.provider,'model':r.model,'version':r.version,
         'timeout_seconds':r.timeout_seconds,'retry_limit':r.retries} for r in ROLES.values()}})


async def live(doc,out,state):
    from app.content.sol06.providers import GATEWAY, LiveModelAdapter, valid_model

    models=[os.getenv('SOL06_MODEL_A',''),os.getenv('SOL06_MODEL_B','')]
    credential=os.getenv('SOL06_TEST_KEY','')
    if not credential or len(set(models))!=2 or not all(valid_model(m) for m in models):
        dump(out/'live-evidence.json',{'mode':'live','status':'not_run',
            'reason':'trusted test credential and two different explicit model IDs required','calls':0})
        return
    roles=dict(ROLES)
    project='sol06-live-synthetic'
    role_names=('screenwriter','sound_designer')
    for role,model in zip(role_names,models):
        roles[role]=replace(roles[role],provider='claudehub',model=model,retries=0,timeout_seconds=30)
    transport=LiveModelAdapter(SimpleNamespace(xai_base_url=GATEWAY,xai_api_key=credential),allowed_models=models)
    steps=[Step('story','screenwriter',project),Step('sound','sound_designer',doc['camera']['shots'][0]['id'])]
    result=await Orchestrator(state,transport,roles=roles,max_calls=2,max_parallel=2,run_timeout=40).run(
         tenant_id='sol06-live-fixture',project_id=project,revision=1,passport=doc,steps=steps,
         inputs={'story':{'topic':'Тест: шар катится по полу'},'sound':{'observed_contacts':{'available':False}}})
    # Never place provider bodies/artifacts or credentials in the workflow export.
    dump(out/'live-evidence.json',{'mode':'live','status':result['status'],'selected':models,'journal':result['journal']})
    if result['status']!='complete':
        raise RuntimeError('No confirmed successful responses from both named models')


if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--out',type=Path,required=True)
    p.add_argument('--state',type=Path,required=True)
    p.add_argument('--live',action='store_true')
    a=p.parse_args()
    a.out.mkdir(parents=True,exist_ok=True)
    a.state.mkdir(parents=True,exist_ok=True)
    doc=json.loads((ROOT/'scripts/sol02/fixtures/not-today.json').read_text(encoding='utf-8'))
    if a.live:
        asyncio.run(live(doc,a.out,a.state))
    else:
        asyncio.run(demonstrate(doc,a.out,a.state))
        dump(a.out/'live-evidence.json',{'mode':'live','status':'not_run','reason':'standard PR CI has no approved test provider credentials','calls':0})
