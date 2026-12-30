import asyncio
import json

import pytest

from app.content.sol11.offline import make_plan, Unsupported
from app.content.sol11.pipeline import generate
from scripts.sol11.cases import BASE, VARIATIONS, LIMITS, RENDER, request


@pytest.mark.parametrize('name',RENDER)
def test_new_descriptions_pass_existing_compiler(name,tmp_path):
    r=asyncio.run(generate(request(name),state=tmp_path/'state',out=tmp_path/'out',project='opaque',plan_only=True))
    req=request(name)
    if r['status']=='duration_unachievable':
        assert r['duration']['estimated_deviation']>.10 or r['duration'].get('actual_deviation',0)>.10
        req=dict(req,seconds='auto')
        r=asyncio.run(generate(req,state=tmp_path/'state',out=tmp_path/'out',project='opaque-auto',plan_only=True))
        project='opaque-auto'
    else:
        project='opaque'
    assert r['status']=='planned',r
    assert not r['publish_allowed'] and not r['semantic_quality_confirmed'] and r['real_model_calls']==0
    replay=asyncio.run(generate(req,state=tmp_path/'state',out=tmp_path/'repeat',project=project,plan_only=True))
    assert replay['role_calls']==0
    assert json.loads((tmp_path/f'out/inputs/sol11-{project}-base-bundle.json').read_text())==json.loads(
        (tmp_path/f'repeat/inputs/sol11-{project}-base-bundle.json').read_text())


@pytest.mark.parametrize('name',['forgotten','meeting',*LIMITS])
def test_unrecognized_does_not_render(name,tmp_path):
    result=asyncio.run(generate(request(name),state=tmp_path/'state',out=tmp_path/'out',project='opaque',plan_only=True))
    assert result['status']=='unsupported_capability' and not result['publish_allowed']
    assert not (tmp_path/'out/inputs').exists()


def test_time_and_speech_follow_new_inputs():
    a=make_plan(VARIATIONS['last-second-1'][0])
    b=make_plan(VARIATIONS['last-second-2'][0])
    assert (a['clock'],b['clock'])==('07:35','15:20')
    assert a['outline']['entities'][1]['name']=='Игорь' and b['outline']['entities'][1]['name']=='Сергей'
    a=make_plan(VARIATIONS['wrong-door-1'][0])
    b=make_plan(VARIATIONS['wrong-door-2'][0])
    assert [l['text'] for l in a['lines']]!=[l['text'] for l in b['lines']]
    assert a['actions'][-1]['emotion']=='спокойствие' and b['actions'][-1]['emotion']=='грусть'


def test_revision_music_only_preserves_assembly(tmp_path):
    req=request('wrong-door')
    args=dict(state=tmp_path/'state',project='opaque',plan_only=True)
    first=asyncio.run(generate(req,out=tmp_path/'first',**args))
    second=asyncio.run(generate(dict(req,music=True),out=tmp_path/'second',revision=2,**args))
    assert first['status']==second['status']=='planned' and second['role_calls']==0
    assert (tmp_path/'first/inputs/sol11-opaque-base-bundle.json').read_bytes()==(tmp_path/'second/inputs/sol11-opaque-base-bundle.json').read_bytes()
    with pytest.raises(ValueError,match='immutable'):
        asyncio.run(generate(req,out=tmp_path/'third',revision=2,**args))


def test_unsupported_format(tmp_path):
    r=asyncio.run(generate(dict(request('wrong-door'),aspect='16:9'),state=tmp_path/'s',out=tmp_path/'o',project='p',plan_only=True))
    assert r['status']=='unsupported_capability' and r['limitations'][0]['missing']=='aspect'


def test_local_approved_line_edit_preserves_other_scope(tmp_path):
    req=request('wrong-door')
    args=dict(state=tmp_path/'state',project='opaque',plan_only=True)
    first=asyncio.run(generate(req,out=tmp_path/'first',**args))
    second=asyncio.run(generate(dict(req,line_edit={'before':'Ой, точно','after':'Понятно.'}),
                                out=tmp_path/'second',revision=2,**args))
    assert first['status']==second['status']=='planned'
    a=json.loads((tmp_path/'first/composed-plan.json').read_text())
    b=json.loads((tmp_path/'second/composed-plan.json').read_text())
    assert a['lines'][0]==b['lines'][0]
    assert b['lines'][-1]['text']=='Понятно.'
    assert 0<second['role_calls']<first['role_calls']
    assert a['typed']==b['typed']


def test_held_prop_attention_requires_visible_object():
    from app.content.sol10.checks import story
    action=dict(id='look',type='pose',to='look-at-parcel',actor='a',start=0,end=30)
    plan=dict(event={'after':[],'objects':[]},actions=[action])
    rows=[dict(f=i,actions=['look'],objects={},prop_attention=dict(actor='a',holder='a',
                      angle_degrees=12,visible=False)) for i in range(30)]
    assert [finding[0] for finding in story(plan,rows,[])]==['prop_attention']
    for row in rows:
        row['prop_attention']['visible']=True
    assert not list(story(plan,rows,[]))


def test_repeat_one_action_preserves_earlier_typed_events():
    req=request('last-second')
    before=make_plan(req['description'])
    after=make_plan(req['description'].replace('проверяет часы','проверяет часы, затем проверяет часы'))
    assert [a['action_type'] for a in after['actions']]==[
        'run_toward_vehicle','trip_on','regain_balance','observe_time','observe_time','approach_vehicle']
    assert after['typed'][:4]==before['typed'][:4]
    assert before['clock']==after['clock']

