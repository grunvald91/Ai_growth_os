import asyncio
from copy import deepcopy

import pytest

from app.content.sol08.pipeline import Pipeline, validate_handoff
from scripts.sol08.demo import SyntheticRoles, source
from scripts.sol07.fixtures import bottle, courier, not_today
from scripts.sol08.semantic_fixtures import homecoming, PARAPHRASES, COMPOUND, phrased


def test_rejects_nonapproved_and_conflicting_handoff(tmp_path):
    _,p=asyncio.run(source(tmp_path,courier))
    validate_handoff(p)
    for change in (
        lambda q:q.update(handoff_ready=False),
        lambda q:q['outline']['fragments'][1]['after'][0].update(value='lost forever'),
        lambda q:q['state_changes']['s2'].clear(),
        lambda q:q['issues'].append({'severity':'blocking'}),
        lambda q:q['timeline'].reverse(),
        lambda q:q.update(voiceover_text='modified'),
    ):
        q=deepcopy(p);change(q)
        with pytest.raises(ValueError):validate_handoff(q)


@pytest.mark.parametrize('maker',[not_today,courier,homecoming])
def test_local_role_cache_and_isolation(tmp_path,maker):
    async def scenario():
        name,p=await source(tmp_path/'source',maker)
        a=SyntheticRoles();runner=Pipeline(tmp_path/'work',a)
        args=dict(tenant_id='test-company',project_id=name,passport=p)
        one=await runner.run(**args,revision=1)
        assert one['status']=='planned',one
        n=len(a.calls)
        assert n>0
        assert (await Pipeline(tmp_path/'work',a).run(**args,revision=1))['roles']==one['roles']
        assert len(a.calls)==n
        await runner.run(**args,revision=2,camera_edits={'s1':'alternate'})
        assert [x['role'] for x in a.calls[n:]]==['camera_operator'];n=len(a.calls)
        await runner.run(**args,revision=3,camera_edits={'s1':'alternate'},
                         light_edits={p['outline']['fragments'][0]['location']:'alternate'})
        assert [x['role'] for x in a.calls[n:]]==['lighting_designer'];n=len(a.calls)
        await runner.run(**{**args,'tenant_id':'other-company'},revision=1)
        assert len(a.calls)>n
    asyncio.run(scenario())


@pytest.mark.parametrize('phrase', [*PARAPHRASES,COMPOUND])
def test_semantic_translation_fixture_variants(tmp_path,phrase):
    async def scenario():
        name,p=await source(tmp_path/'source',phrased(phrase,'phrase'))
        r=await Pipeline(tmp_path/'work',SyntheticRoles()).run(tenant_id='test',project_id=name,revision=1,passport=p)
        if phrase==COMPOUND:
            assert r['status']=='unsupported'
            assert any(x['action']=='сальто' for x in r['unsupported'])
        else:
            assert r['status']=='planned'
            assert [x['action_type'] for x in r['roles']['semantic.s2']['actions']]==['trip_on']
    asyncio.run(scenario())


def test_independent_audit_detects_missing_action(tmp_path):
    import json
    class DroppedClause(SyntheticRoles):
        async def __call__(self,role,payload):
            result=await super().__call__(role,payload)
            if role.output_field=='semantic' and payload['scope_id']=='s1':
                obj=json.loads(result['output'])
                obj['semantic']['actions'].pop()
                result['output']=json.dumps(obj,ensure_ascii=False)
            return result
    async def scenario():
        name,p=await source(tmp_path/'source',not_today)
        r=await Pipeline(tmp_path/'work',DroppedClause()).run(tenant_id='test',project_id=name,revision=1,passport=p)
        assert r['status']=='unsupported'
        assert any(x['missing']=='semantic_coverage' for x in r['unsupported'])
    asyncio.run(scenario())


def test_information_cannot_reveal_before_approved_cta(tmp_path):
    _,p=asyncio.run(source(tmp_path,bottle))
    validate_handoff(p)
    before=p['timeline'][0]['fragment_id']
    next(b for b in p['dramaturgy']['beats'] if b['fragment_id']==before)['reveals_answer']=True
    with pytest.raises(ValueError,match='answer precedes CTA'):
        validate_handoff(p)
