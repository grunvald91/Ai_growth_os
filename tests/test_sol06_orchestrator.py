import asyncio
from dataclasses import replace
import json
from pathlib import Path

import pytest

from app.content.sol06.contracts import ROLES
from app.content.sol06.engine import Orchestrator, Step, ProviderUnavailable
from app.content.sol06.store import StaleRevision, StoreBusy

FIX=Path(__file__).resolve().parents[1]/'scripts/sol02/fixtures/not-today.json'
P='prop_designer'
A='character_designer'


def passport():
    return json.loads(FIX.read_text(encoding='utf-8'))


def reply(cfg,text='fixture',refs=(),raw=None,model=None):
    if raw is None:
        raw=json.dumps({cfg.output_field:{'text':text,'object_ids':list(refs)}})
    return {'output':raw,'provider':cfg.provider,'model':cfg.model if model is None else model}


def call(runner,steps,rev=1,tenant='company-a',inputs=None,approvals=None,doc=None):
    return runner.run(tenant_id=tenant,project_id='fixture',revision=rev,passport=doc or passport(),
                      steps=steps,inputs=inputs or {},approvals=approvals or {})


def statuses(out):
    return {k:v['status'] for k,v in out['steps'].items()}


def shot():
    return passport()['camera']['shots'][0]['id']


def test_reopen_same_company_and_company_isolation(tmp_path):
    c=[]
    async def adapter(cfg,payload):
        c.append(cfg.role)
        return reply(cfg,text=f'Private {len(c)}',refs=['house'])
    steps=[Step('design',P,'house')]
    async def scenario():
        a=await call(Orchestrator(tmp_path,adapter),steps)
        same=await call(Orchestrator(tmp_path,adapter),steps)
        b=await call(Orchestrator(tmp_path,adapter),steps,tenant='company-b')
        assert statuses(a)==statuses(b)=={'design':'complete'}
        assert statuses(same)=={'design':'cached'}
        assert a['results']==same['results']!=b['results']
    asyncio.run(scenario())
    assert c==[P,P]


@pytest.mark.parametrize('bad,reason', [
    ('{partial','invalid_json'),
    ('{"prop_plan":1,"prop_plan":2}','invalid_json'),
    ('{"prop_plan":{"text":"bad","object_ids":["not-present"]}}','unknown_object'),
    ('{"prop_plan":{"text":"bad","object_ids":["street"]}}','scope_mismatch'),
    ('{"character_plan":{"text":"wrong","object_ids":["house"]}}','forbidden_output'),
])
def test_bad_answer_does_not_unlock_child_or_restart_attempt_budget(tmp_path,bad,reason):
    c=[]
    async def adapter(cfg,payload):
        assert cfg.role==P
        c.append(payload.get('repair'))
        return reply(cfg,raw=bad)
    steps=[Step('design',P,'house'),Step('child',A,'hero',('design',))]
    async def scenario():
        for _ in range(2):
            out=await call(Orchestrator(tmp_path,adapter),steps)
            assert statuses(out)=={'design':'failed','child':'blocked'}
            assert out['steps']['design']['error']==reason
            assert not out['results']
    asyncio.run(scenario())
    assert len(c)==3 and c[0] is None and c[-1]['previous_error']==reason


@pytest.mark.parametrize('substitution',[True,False])
def test_fail_closed_provider_identity(tmp_path,substitution):
    c=[]
    async def adapter(cfg,payload):
        c.append(cfg.model)
        if substitution:
            return reply(cfg,model='not-selected')
        raise ProviderUnavailable()
    out=asyncio.run(call(Orchestrator(tmp_path,adapter),[Step('design',P,'house')]))
    assert statuses(out)=={'design':'failed'} and len(c)==1
    assert out['steps']['design']['error']==('model_identity_mismatch' if substitution else 'provider_unavailable')


def test_timeout_and_budget(tmp_path):
    c=[]
    roles=dict(ROLES)
    roles[P]=replace(roles[P],timeout_seconds=.03,retries=0)
    async def adapter(cfg,payload):
        c.append(cfg.role)
        if cfg.role==P:
            await asyncio.sleep(10)
        return reply(cfg)
    steps=[Step('design',P,'house'),Step('independent',A,'hero')]
    out=asyncio.run(call(Orchestrator(tmp_path,adapter,roles,max_parallel=1,max_calls=1),steps))
    assert statuses(out)=={'design':'failed','independent':'blocked'}
    assert out['steps']['design']['error']=='timeout' and len(c)==1


def test_stale_and_mutated_revision(tmp_path):
    c=[]
    async def adapter(cfg,payload):
        c.append(cfg.role)
        return reply(cfg)
    steps=[Step('design',P,'house')]
    async def scenario():
        await call(Orchestrator(tmp_path,adapter),steps,rev=2)
        with pytest.raises(StaleRevision):
            await call(Orchestrator(tmp_path,adapter),steps,rev=1)
        with pytest.raises(StaleRevision):
            await call(Orchestrator(tmp_path,adapter),steps,rev=2,approvals={'changed':True})
    asyncio.run(scenario())
    assert c==[P]


def test_music_change_reuses_geometry_and_keeps_private_context_out(tmp_path):
    c=[]
    steps=[Step('geometry',P,'house'),Step('music','music_editor',shot()),
           Step('review','qa_sound',shot(),('music','geometry'))]
    async def adapter(cfg,payload):
        c.append((cfg.role,payload))
        if cfg.role=='qa_sound':
            assert list(payload['dependencies'])==['music']
        return reply(cfg)
    async def scenario():
        await call(Orchestrator(tmp_path,adapter),steps,inputs={'music':{'music_brief':'calm'}},
                   approvals={'internal':'PRIVATE-sentinel'})
        changed=await call(Orchestrator(tmp_path,adapter),steps,rev=2,
                           inputs={'music':{'music_brief':'energetic'}},approvals={'internal':'PRIVATE-sentinel'})
        assert statuses(changed)=={'geometry':'cached','music':'complete','review':'complete'}
        assert all('PRIVATE-sentinel' not in json.dumps(v) for _,v in c)
    asyncio.run(scenario())
    assert len(c)==5


def test_parallel_ceiling_and_owned_lock(tmp_path):
    async def scenario():
        entered=asyncio.Event()
        release=asyncio.Event()
        active=peak=0
        async def adapter(cfg,payload):
            nonlocal active,peak
            active+=1;peak=max(peak,active)
            if active==2:entered.set()
            try:
                await release.wait()
                return reply(cfg)
            finally:active-=1
        steps=[Step('fx','sound_designer',shot()),Step('music','music_editor',shot()),Step('geometry',P,'house')]
        task=asyncio.create_task(call(Orchestrator(tmp_path,adapter,max_parallel=2),steps))
        try:
            await asyncio.wait_for(entered.wait(),4)
            assert peak==2
            with pytest.raises(StoreBusy):
                await call(Orchestrator(tmp_path,adapter),steps)
        finally:
            release.set()
        assert (await asyncio.wait_for(task,4))['status']=='complete' and peak==2
    asyncio.run(scenario())


def test_cancellation_prevents_late_commit(tmp_path):
    async def scenario():
        entered=asyncio.Event()
        stopped=asyncio.Event()
        async def adapter(cfg,payload):
            entered.set()
            try:
                await asyncio.sleep(10)
            finally:
                stopped.set()
        steps=[Step('design',P,'house'),Step('actor',A,'hero',('design',))]
        runner=Orchestrator(tmp_path,adapter)
        task=asyncio.create_task(call(runner,steps))
        await asyncio.wait_for(entered.wait(),4)
        Orchestrator(tmp_path,adapter).cancel('company-a','fixture',1)
        out=await asyncio.wait_for(task,2)
        assert stopped.is_set() and out['status']=='cancelled' and not out['results']
        again=await call(Orchestrator(tmp_path,adapter),steps)
        assert again['status']=='cancelled' and not again['results']
    asyncio.run(scenario())


@pytest.mark.parametrize('steps,inputs',[
    ([Step('design',P,'house',('missing',))],{}),
    ([Step('design',P,'house',('actor',)),Step('actor',A,'hero',('design',))],{}),
    ([Step('design',P,'house'),Step('dupe',P,'house')],{}),
    ([Step('design',P,'house')],{'design':{'unowned':'secret'}}),
    ([Step('design',P,'house')],{'design':{'object_spec':{'history':['secret']}}}),
    ([Step('design',P,'invalid')],{}),
])
def test_invalid_or_overbroad_plan_before_provider(tmp_path,steps,inputs):
    async def adapter(*_,**__):
        pytest.fail('must not call model')
    with pytest.raises(ValueError):
        asyncio.run(call(Orchestrator(tmp_path,adapter),steps,inputs=inputs))


def test_partial_restart_keeps_success_and_resumes_interrupted_stub(tmp_path):
    steps=[Step('design',P,'house'),Step('actor',A,'hero',('design',))]
    async def init(cfg,payload):
        if cfg.role==A:
            raise asyncio.CancelledError
        return reply(cfg)
    async def restart(cfg,payload):
        assert cfg.role==A and payload['repair']['attempt']==2
        return reply(cfg)
    async def scenario():
        with pytest.raises(asyncio.CancelledError):
            await call(Orchestrator(tmp_path,init),steps)
        out=await call(Orchestrator(tmp_path,restart),steps)
        assert statuses(out)=={'design':'cached','actor':'complete'}
        assert any(e['status']=='interrupted' for e in out['journal'])
    asyncio.run(scenario())


def test_narrow_action_sound_and_speechScopes(tmp_path):
    doc=passport()
    steps=[Step('motion','animator',doc['staging']['actions'][0]['id']),
           Step('sound','sound_designer',doc['sound']['cues'][0]['id']),
           Step('voice','voice_director',doc['dialogue']['speech'][0]['id'])]
    async def adapter(cfg,payload):
        return reply(cfg)
    assert asyncio.run(call(Orchestrator(tmp_path,adapter),steps,doc=doc))['status']=='complete'


def test_claimed_task_requires_existing_product_and_running_status():
    from uuid import uuid4
    from app.models.domain import Task, TaskStatus
    from app.content.sol06.job import ASSIGNED_ROLE, run_claimed_task
    tenant=uuid4()
    task=Task(id=uuid4(),product_id=tenant,title='fixture',assigned_agent=ASSIGNED_ROLE,status=TaskStatus.RUNNING)
    class Runner:
        async def run(self,**kwargs):
            return kwargs
    shared=dict(runner=Runner(),revision=1,passport=passport(),steps=[],inputs={})
    async def scenario():
        with pytest.raises(PermissionError):
            await run_claimed_task(task,product_id=uuid4(),**shared)
        seen=await run_claimed_task(task,product_id=tenant,**shared)
        assert seen['tenant_id']==str(tenant) and seen['project_id']==str(task.id)
        task.status=TaskStatus.QUEUED
        with pytest.raises(ValueError):
            await run_claimed_task(task,product_id=tenant,**shared)
    asyncio.run(scenario())


def test_independent_results_survive_permanent_peer_failure(tmp_path):
    async def adapter(cfg,payload):
        if cfg.role==P:
            return reply(cfg,raw='malformed')
        return reply(cfg)
    steps=[Step('broken',P,'house'),Step('blocked','qa_motion',shot(),('broken',)),Step('character',A,'hero')]
    out=asyncio.run(call(Orchestrator(tmp_path,adapter),steps))
    assert statuses(out)=={'broken':'failed','blocked':'blocked','character':'complete'}
    assert set(out['results'])=={'character'}
