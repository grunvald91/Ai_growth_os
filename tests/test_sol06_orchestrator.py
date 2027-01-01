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


@pytest.mark.parametrize('bad,reason,detail', [
    ('{mock-only private fragment','invalid_json','syntax_error'),
    ('```json\n{}\n```','invalid_json','markdown_fence'),
    ('{} extra text','invalid_json','trailing_data'),
    ('{"prop_plan":1,"prop_plan":2}','invalid_json','duplicate_key'),
    ('{"prop_plan":NaN}','invalid_json','non_finite_number'),
    (' '*12_001,'invalid_json','output_size'),
    ('{"prop_plan":{"text":"bad","object_ids":["not-present"]}}','unknown_object',None),
    ('{"prop_plan":{"text":"bad","object_ids":["street"]}}','scope_mismatch',None),
    ('{"character_plan":{"text":"wrong","object_ids":["house"]}}','forbidden_output',None),
])
def test_bad_answer_does_not_unlock_child_or_restart_attempt_budget(tmp_path,bad,reason,detail):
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
            assert out['steps']['design'].get('json_error')==detail
            assert 'mock-only' not in json.dumps(out)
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


def many_objects():
    doc=passport()
    template=doc['world']['objects'][0]
    doc['world']['objects'].extend({**template,'id':f'extra-{i}'} for i in range(50))
    steps=[Step(f'object-{i}',P,f'extra-{i}') for i in range(50)]
    return doc,steps


def test_five_edits_fifty_objects_with_pin_and_restart(tmp_path):
    from app.content.sol06.store import ProjectStore
    doc,steps=many_objects()
    seen=[]
    async def adapter(cfg,payload):
        ctx=payload['context']
        assert ctx['object_spec']['id']==payload['scope_id']
        seen.append((payload['scope_id'],ctx['style_reference']))
        return reply(cfg,text=ctx['style_reference'])
    async def scenario():
        pin=None
        for rev in range(1,6):
            args=dict(rev=rev,doc=doc,
                      approvals={'retained_result_keys':[pin]} if pin else {},
                      inputs={s.id:{'style_reference':f'v{rev}'} for s in steps})
            out=await call(Orchestrator(tmp_path,adapter,max_parallel=6),steps,**args)
            assert out['status']=='complete' and len(out['results'])==50
            assert set(statuses(out).values())=={'complete'}
            if pin is None:
                pin=out['steps']['object-0']['input_hash']
        state=ProjectStore(tmp_path,'company-a','fixture').read()
        assert len(state['cache'])==150 and pin in state['cache']
        assert state['cache'][pin]['value']['prop_plan']['text']=='v1'
        assert sum(entry['revision']==1 for entry in state['cache'].values())<50
        reopened=await call(Orchestrator(tmp_path,adapter),steps,**args)
        assert len(seen)==250 and set(statuses(reopened).values())=={'cached'}
        await call(Orchestrator(tmp_path,adapter),steps,tenant='company-b',doc=doc,
                   inputs=args['inputs'])
        assert len(seen)==300
        other=ProjectStore(tmp_path,'company-b','fixture').read()
        assert pin not in other['cache'] and not other['pins']
    asyncio.run(scenario())


def test_canonical_motion_audio_and_role_isolation(tmp_path):
    seen={r:[] for r in ('animator','sound_designer','prop_designer')}
    async def adapter(cfg,request):
        seen[cfg.role].append(request)
        return reply(cfg)
    doc=passport()
    next(x for x in doc['world']['objects'] if x['id']=='hero')['material']='leather'
    steps=[Step('run','animator','run-to-car'),Step('footfall','sound_designer','run-footfall-a'),
           Step('geometry',P,'house')]
    async def scenario():
        await call(Orchestrator(tmp_path,adapter),steps,doc=doc)
        run=next(x for x in doc['staging']['actions'] if x['id']=='run-to-car')
        run['start']+=2
        run['to'][2]=-1.3
        out=await call(Orchestrator(tmp_path,adapter),steps,rev=2,doc=doc)
        assert statuses(out)=={'run':'complete','footfall':'complete','geometry':'cached'}
    asyncio.run(scenario())
    old,new=[x['context']['action_spec'] for x in seen['animator']]
    assert new['time']['start_frame']==old['time']['start_frame']+2
    assert new['performer']=='hero' and new['initial_state']['hero']['position']==[-2,0,-1]
    assert new['required_final_state']['hero']['position']==[4.15,0,-1.3]
    assert 'run' in new['available_movements'] and 'actor_grounded' in new['physical_constraints']['checks']
    assert 'passport' not in seen['animator'][1]['context']
    before,after=[x['context']['sound_event'] for x in seen['sound_designer']]
    assert after['time']['start_frame']==before['time']['start_frame']+2
    assert after['time']['seconds']==122/24 and after['linked_action']['start']==122
    assert after['source']['object']=='hero' and after['position']==[-2,0,-1] and after['material']=='leather'


def test_stale_sound_ref_and_out_of_range_anchors_fail_before_request(tmp_path):
    from copy import deepcopy
    seen=[]
    async def adapter(cfg,request):
        seen.append(request)
        return reply(cfg)
    original=passport()
    doc=deepcopy(original)
    cue=next(x for x in doc['sound']['cues'] if x['id']=='starter-winds-down')
    cue['duration']=121  # start at 240, cannot run beyond frame 360
    steps=[Step('fx','sound_designer','starter-winds-down')]
    with pytest.raises(ValueError,match='SOL-02 rejected'):
        asyncio.run(call(Orchestrator(tmp_path,adapter),steps,doc=doc))
    cue['duration']=44
    cue['start']['action']='removed-action'
    with pytest.raises(ValueError,match='SOL-02 rejected'):
        asyncio.run(call(Orchestrator(tmp_path,adapter),steps,doc=doc))
    assert seen==[]


def test_music_revision_does_not_repeat_uncertain_call_and_resolution_keeps_cap(tmp_path):
    from app.content.sol06.store import ProjectStore
    n=0
    roles=dict(ROLES)
    roles['screenwriter']=replace(ROLES['screenwriter'],provider='real-fixture',model='strict-demo',
                                   timeout_seconds=.02,retries=1)
    steps=[Step('script','screenwriter','fixture'),Step('music','music_editor',shot())]
    async def adapter(cfg,request):
        nonlocal n
        if cfg.role=='screenwriter':
            n+=1
            if n>1:
                assert request['repair']=={'previous_error':'operator_confirmed_no_result','attempt':2}
            await asyncio.sleep(.2)
        return reply(cfg)
    async def scenario():
        make=lambda: Orchestrator(tmp_path,adapter,roles)
        async def edit(rev):
            return await call(make(),steps,rev=rev,inputs={'music':{'music_brief':f'music-{rev}'}})
        first=await edit(1)
        op=first['steps']['script']['operation_id']
        assert first['steps']['script']['error']=='timeout'
        second=await edit(2)
        assert n==1 and second['steps']['script']['operation_id']==op
        assert second['steps']['music']['status']=='complete'
        resolve=dict(project_id='fixture',operation_id=op,resolution='confirmed_not_completed')
        with pytest.raises(ValueError):
            make().resolve_operation(tenant_id='company-b',**resolve)
        make().resolve_operation(tenant_id='company-a',**resolve)
        third=await edit(3)
        assert n==2 and third['steps']['script']['attempt']==2
        make().resolve_operation(tenant_id='company-a',**resolve)
        exhausted=await edit(4)
        assert n==2 and exhausted['steps']['script']['error']=='attempts_exhausted'
        op_record=ProjectStore(tmp_path,'company-a','fixture').read()['operations'][op]
        assert op_record['attempt']==2 and op_record['limit']==2
        assert [x['error'] for x in op_record['history'].values()]==['timeout','timeout']
    asyncio.run(scenario())


def test_byte_pressure_recovery_preserves_current_dependencies_and_running(tmp_path, monkeypatch):
    from app.content.sol06 import store as storage
    monkeypatch.setattr(storage,'MAX_STATE',112_000)
    store=storage.ProjectStore(tmp_path,'company-a','fixture')
    base=[Step('base',P,'house'),Step('child',A,'hero',('base',))]
    async def adapter(cfg,payload):
        return reply(cfg,text='Я'*1600)
    async def scenario():
        for rev in range(1,23):
            steps=base[:1]
            out=await call(Orchestrator(tmp_path,adapter,max_parallel=1),steps,rev=rev,
                           inputs={'base':{'style_reference':f'revision {rev}'}})
            assert out['status']=='complete'
        prior=len(store.read()['cache'])
        assert 1<prior<22  # evicted on bytes, not on the 150 entry limit
        async def crash(cfg,payload):
            if cfg.role==A:
                raise asyncio.CancelledError
            return await adapter(cfg,payload)
        inputs={'base':{'style_reference':'revision 22'}}
        with pytest.raises(asyncio.CancelledError):
            await call(Orchestrator(tmp_path,crash,max_parallel=1),base,rev=23,inputs=inputs)
        state=store.read()
        op=next(iter(state['operations'].values()))
        assert op['state']=='running' and op['attempt']==1
        async def restore(cfg,payload):
            assert cfg.role==A and payload['repair']['attempt']==2
            return await adapter(cfg,payload)
        final=await call(Orchestrator(tmp_path,restore,max_parallel=1),base,rev=23,inputs=inputs)
        assert statuses(final)=={'base':'cached','child':'complete'}
        state=store.read()
        cached=state['cache'][final['steps']['child']['input_hash']]
        assert cached['dependencies']['base'] in state['cache']
        assert (store.directory/'sol06-manifest.json').stat().st_size<=storage.MAX_STATE
    asyncio.run(scenario())


def test_manifest_cannot_exceed_limit_even_when_manifest_is_all_protected(tmp_path, monkeypatch):
    from app.content.sol06 import store as storage
    monkeypatch.setattr(storage,'MAX_STATE',28_000)
    async def forbidden(*_):
        pytest.fail('must reserve capacity before calling provider')
    out=asyncio.run(call(Orchestrator(tmp_path,forbidden,max_parallel=1),[Step('base',P,'house')]))
    assert out['steps']['base']['error']=='protected_checkpoint_capacity'
    state=storage.ProjectStore(tmp_path,'company-a','fixture')
    assert (state.directory/'sol06-manifest.json').stat().st_size<storage.MAX_STATE
    assert state.read()['calls']==0


def test_unresolved_call_retains_transitive_dependencies_during_compaction(monkeypatch):
    from app.content.sol06 import retention
    monkeypatch.setattr(retention,'MAX_CACHE',5)
    state={
        'cache':{str(i):{'revision':i,'dependencies':{'base':'0'} if i==1 else {}} for i in range(5)},
        'heads':{'latest':'4'},'pins':['3'],'journal':[],
        'operations':{'ambiguous':{'state':'uncertain','dependencies':{'input':'1'}}},
    }
    assert retention.compact(state,additional=1)
    assert set(state['cache'])=={'0','1','3','4'}
    assert not retention.compact(state,additional=2)
    assert set(state['cache'])=={'0','1','3','4'}
    state['operations']['ambiguous']['state']='terminal'
    assert retention.compact(state,additional=2)
    assert set(state['cache'])=={'1','3','4'}


def test_canonical_music_timeline_does_not_invalidate_effects(tmp_path):
    doc=passport()
    steps=[Step('music','music_editor',shot()), Step('effects','sound_designer',shot())]
    captured={}
    async def adapter(cfg,request):
        captured[cfg.role]=request['context']['sound_events']
        return reply(cfg)
    async def scenario():
        make=lambda: Orchestrator(tmp_path,adapter)
        await call(make(),steps,doc=doc)
        assert {x['layer'] for x in captured['music_editor']}=={'music'}
        assert {x['layer'] for x in captured['sound_designer']}=={'effect'}
        cue=next(x for x in doc['sound']['cues'] if x['id']=='background-music')
        cue['gain']=0.35
        out=await call(make(),steps,doc=doc,rev=2)
        assert statuses(out)=={'music':'complete','effects':'cached'}
        assert captured['music_editor'][0]['gain']==0.35
    asyncio.run(scenario())


@pytest.mark.parametrize('next_revision,legacy',[(1,False),(2,False),(2,True)])
def test_pre_dispatch_unavailable_recovery_same_context(tmp_path,next_revision,legacy):
    from app.content.sol06.store import ProjectStore
    roles=dict(ROLES)
    roles[P]=replace(roles[P],provider='fixture-live',model='checked-model',retries=1)
    steps=[Step('design',P,'house'),Step('independent',A,'hero')]
    calls=[]
    ready=False

    async def adapter(cfg,payload):
        calls.append((cfg.role,payload))
        if cfg.role==P and not ready:
            raise ProviderUnavailable()
        return reply(cfg)

    async def scenario():
        nonlocal ready
        first=await call(Orchestrator(tmp_path,adapter,roles),steps)
        failed=first['steps']['design']
        assert failed['error']=='provider_unavailable' and failed['outcome']=='not_sent' and failed['attempt']==1
        assert statuses(first)=={'design':'failed','independent':'complete'}
        assert [x[0] for x in calls].count(P)==1  # no retry loop in this run
        store=ProjectStore(tmp_path,'company-a','fixture')
        state=store.read()
        op=state['operations'][failed['operation_id']]
        assert op['state']=='unavailable' and op['history']['1']['outcome']=='not_sent'
        if legacy:
            # Recreate the prior version's terminal marker on disk.
            op['state']='terminal'
            del op['outcome']
            del op['history']['1']['outcome']
            store.save(state)
        ready=True
        second=await call(Orchestrator(tmp_path,adapter,roles),steps,rev=next_revision)
        completed=second['steps']['design']
        assert statuses(second)=={'design':'complete','independent':'cached'}
        assert completed['attempt']==2 and completed['outcome']=='succeeded'
        assert completed['operation_id']==failed['operation_id']
        assert completed['payload_hash']==failed['payload_hash']
        assert calls[-1]==calls[0]  # same payload: no invented model repair or extra context
        assert len(calls)==3
    asyncio.run(scenario())


@pytest.mark.parametrize('kind,expected_calls,expected_outcome',[
    ('unavailable',3,'not_sent'),
    ('unknown',1,'unknown'),
    ('configuration',1,'not_sent'),
    ('confirmed_error',1,'confirmed_error'),
])
def test_failure_kinds_and_original_retry_cap(tmp_path,kind,expected_calls,expected_outcome):
    from app.content.sol06.providers import LiveProviderError
    from app.content.sol06.store import ProjectStore
    roles=dict(ROLES)
    roles[P]=replace(roles[P],provider='fixture-live',model='checked-model',retries=2)
    steps=[Step('design',P,'house'),Step('independent',A,'hero')]
    calls=[]
    async def adapter(cfg,payload):
        calls.append(cfg.role)
        if cfg.role!=P:
            return reply(cfg)
        if kind=='unavailable':
            raise ProviderUnavailable()
        if kind=='unknown':
            raise TimeoutError()
        if kind=='configuration':
            raise LiveProviderError('bad_credentials',sent=False)
        return reply(cfg,raw='malformed final JSON')

    async def scenario():
        ids=set()
        for rev in range(1,6):
            out=await call(Orchestrator(tmp_path,adapter,roles),steps,rev=rev)
            ids.add(out['steps']['design']['operation_id'])
            assert out['steps']['design']['outcome']==expected_outcome
            assert out['steps']['independent']['status']==('complete' if rev==1 else 'cached')
            assert calls.count(P)==min(rev,expected_calls)
        assert len(ids)==1
        op=ProjectStore(tmp_path,'company-a','fixture').read()['operations'][ids.pop()]
        assert op['attempt']==expected_calls and op['limit']==3
        assert op['state']==('uncertain' if kind=='unknown' else 'terminal')
        assert len(op['history'])==expected_calls
        assert all(x['outcome']==expected_outcome for x in op['history'].values())
    asyncio.run(scenario())
