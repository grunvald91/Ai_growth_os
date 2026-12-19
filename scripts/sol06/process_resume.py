"""Actions crash/restart proof with a fresh process, no provider or product state."""
import argparse
from dataclasses import replace
import asyncio
import json
import os
from pathlib import Path

from app.content.sol06.contracts import ROLES
from app.content.sol06.engine import Orchestrator, ProviderUnavailable, Step

FIXTURE=Path(__file__).resolve().parents[2]/'scripts/sol02/fixtures/not-today.json'


async def main(mode,state,out):
    first_marker=out/'interrupted-process.json'
    pid=os.getpid()
    async def probe(role,payload):
        if mode=='crash' and role.role=='dialogue_writer':
            first_marker.write_text(json.dumps({'pid':pid,'exit_code':73,'phase':'durable Running already written'})+'\n')
            os._exit(73)
        assert mode=='crash' or role.role=='dialogue_writer', 'upstream model call unexpectedly repeated'
        if mode=='resume':
            assert payload['repair']=={'previous_error':'missing_completion','attempt':2}
        return {'output':json.dumps({role.output_field:{'text':'process recovery fixture','object_ids':[]}}),
                'provider':role.provider,'model':role.model}

    project='sol06-crash-lab'
    graph=[Step('story','screenwriter',project),Step('dialogue','dialogue_writer',project,('story',))]
    result=await Orchestrator(state,probe).run(tenant_id='fixture-company',project_id=project,revision=1,
        passport=json.loads(FIXTURE.read_text()),steps=graph,inputs={})
    assert mode=='resume','crash fixture exited normally'
    marker=json.loads(first_marker.read_text())
    assert marker['pid']!=pid
    assert result['status']=='complete'
    assert result['steps']['story']['status']=='cached'
    assert result['steps']['dialogue']['attempt']==2
    assert any(e['status']=='interrupted' for e in result['journal'])
    (out/'process-recovery.json').write_text(json.dumps({'terminated':marker,'resumed_pid':pid,
        'status':result['status'],'steps':result['steps'],'journal':result['journal']},indent=2)+'\n')


async def provider_recovery(mode,state,out):
    """Two independent OS processes; no live provider call, same revision and context."""
    offline=mode=='before-send'
    marker=out/'provider-unavailable-process.json'
    pid=os.getpid()
    sent=[]
    roles=dict(ROLES)
    roles['screenwriter']=replace(roles['screenwriter'],provider='fixture-live',model='fixture-recovery',retries=1)

    async def probe(role,payload):
        if role.role=='screenwriter' and offline:
            raise ProviderUnavailable()
        assert offline or role.role=='screenwriter', 'independent completed work repeated'
        sent.append(role.role)
        return {'output':json.dumps({role.output_field:{'text':'process recovery fixture','object_ids':[]}}),
                'provider':role.provider,'model':role.model}

    project='sol06-provider-recovery'
    graph=[Step('story','screenwriter',project),Step('independent','researcher',project)]
    result=await Orchestrator(state,probe,roles=roles).run(
        tenant_id='fixture-company',project_id=project,revision=1,
        passport=json.loads(FIXTURE.read_text()),steps=graph,inputs={})
    row=result['steps']['story']
    if offline:
        assert row['outcome']=='not_sent' and row['attempt']==1
        assert sent==['researcher']
        marker.write_text(json.dumps({'mode':'synthetic_adapter','pid':pid,'operation':row['operation_id'],'payload_hash':row['payload_hash'],
                                     'fixture_dispatches':0,'steps':result['steps']},indent=2)+'\n')
        return
    before=json.loads(marker.read_text())
    assert before['pid']!=pid and before['operation']==row['operation_id']
    assert before['payload_hash']==row['payload_hash']
    assert result['status']=='complete' and result['steps']['independent']['status']=='cached'
    assert row['attempt']==2 and row['outcome']=='succeeded' and sent==['screenwriter']
    (out/'provider-recovery.json').write_text(json.dumps({'mode':'synthetic_adapter','before':before,'resumed_pid':pid,
        'fixture_dispatches':1,'steps':result['steps'],'status':result['status']},indent=2)+'\n')


if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('mode',choices=('crash','resume','before-send','recover-provider'))
    p.add_argument('--state',required=True,type=Path)
    p.add_argument('--out',required=True,type=Path)
    a=p.parse_args()
    run=main if a.mode in ('crash','resume') else provider_recovery
    asyncio.run(run(a.mode,a.state,a.out))
