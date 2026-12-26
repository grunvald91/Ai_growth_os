import asyncio
from copy import deepcopy

import pytest

from app.content.sol08.pipeline import Pipeline, validate_handoff
from scripts.sol08.demo import SyntheticRoles, source
from scripts.sol07.fixtures import courier, not_today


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


@pytest.mark.parametrize('maker',[not_today,courier])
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
