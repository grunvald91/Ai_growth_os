import asyncio
from copy import deepcopy
from collections import Counter
import json

import pytest
from jsonschema import Draft202012Validator

from app.content.sol06.store import StaleRevision
from app.content.sol07.contracts import Brief, LOCAL_ROLES, PLAN_ROLES
from app.content.sol07.pipeline import ScenarioPipeline
from scripts.sol07.fixtures import FixtureAdapter, not_today, courier, bottle, traffic, no_sources


def run(root,case,adapter=None,*,tenant='test-company',revision=1,brief=None):
    a=adapter or FixtureAdapter(case)
    return asyncio.run(ScenarioPipeline(root,a).run(tenant_id=tenant,project_id='story-project',
        revision=revision,brief=brief or case['brief'],evidence=case['sources']))


@pytest.mark.parametrize('maker',[not_today,courier,bottle,traffic])
def test_four_topic_acceptance(tmp_path,maker):
    c=maker();a=FixtureAdapter(c)
    out=run(tmp_path,c,a)
    assert out['status']=='complete',out.get('passport') or out['planning']['steps']
    p=out['passport']
    assert p['handoff_ready'] and not p['issues']
    assert len(p['fragments'])==5 and p['timing_status']=='preliminary_sol09_pending'
    assert all(r['scene']['action']==r['event']['action'] for r in p['fragments'].values())
    assert p['objects'] and p['speech_action'] and p['estimated_seconds']>0
    assert 'camera' not in p and 'world' not in p
    if c['brief']['genre']=='fiction':
        assert p['research']['status']=='skipped'
        assert not any(x[0]=='researcher' for x in a.calls)
    else:
        timeline=p['timeline']
        assert p['research']['status']=='supported'
        assert next(i for i,t in enumerate(timeline) if t['kind']=='cta')<next(i for i,t in enumerate(timeline) if t['fragment_id']=='s4')
        assert p['estimated_seconds']<=c['brief']['duration']
    if c['name']=='not-today':
        actual={x['id']:x['text'] for r in p['fragments'].values() for x in r['dialogue']['lines']}
        for row in c['brief']['approved_lines']:
            assert actual[row['id']]==row['text']
        assert 'стартер' in p['fragments']['s4']['scene']['action']
        assert 'не запускается' in p['fragments']['s4']['scene']['action']
    before=len(a.calls)
    same=run(tmp_path,c,a)
    assert same['status']=='complete' and same['passport']==p
    assert len(a.calls)==before


@pytest.mark.parametrize('defect,code,agent',[
    ('missing_action','missing_action','director'),
    ('contradiction','state_transition','screenwriter'),
    ('long_line','dialogue_length','dialogue_writer'),
    ('approved_line','approved_line','dialogue_writer'),
    ('unknown_object','unknown_object','director'),
])
def test_local_repairs_and_independent_cache(tmp_path,defect,code,agent):
    c=not_today();a=FixtureAdapter(c,[defect])
    out=run(tmp_path,c,a)
    assert out['status']=='complete',out.get('passport')
    p=out['passport']
    assert len(p['corrections'])==1
    assert any(x['code']==code and x['agent']==agent for x in p['corrections'][0]['issues'])
    assert set(p['corrections'][0]['targets'])=={'s2'}
    assert not p['issues']
    calls=Counter((field,fid) for _,field,fid,_ in a.calls)
    assert calls['outline','story-project']==1 and calls['dramaturgy','story-project']==1
    assert all(n==1 for (_,fid),n in calls.items() if fid!='s2')
    assert all(row['status']=='cached' for step,row in out['fragments']['steps'].items() if not step.startswith('s2.'))
    # Fresh runner + adapter use the persisted round; no repeated model dispatch.
    restarted=FixtureAdapter(c,[defect])
    resumed=run(tmp_path,c,restarted)
    assert resumed['passport']==p and restarted.calls==[]


def test_max_two_repairs_and_nonblocking_style(tmp_path):
    c=courier();a=FixtureAdapter(c,['missing_action'],persistent=True)
    out=run(tmp_path,c,a)
    assert out['status']=='needs_review' and not out['passport']['handoff_ready']
    assert len(out['passport']['corrections'])==2
    assert sum(field=='scene' and fid=='s2' for _,field,fid,_ in a.calls)==3
    a=FixtureAdapter(c,['style'])
    good=run(tmp_path/'style',c,a)
    assert good['status']=='complete'
    assert not good['passport']['corrections'] and good['passport']['issues'][0]['severity']=='advisory'


def test_unconfirmed_sources_and_no_loop(tmp_path):
    c=no_sources();a=FixtureAdapter(c)
    out=run(tmp_path,c,a)
    assert out['status']=='complete',out.get('passport')
    assert out['passport']['research']['status']=='unverified'
    assert 'Надёжного подтверждения ответа пока нет.' in out['passport']['voiceover_text']
    assert sum(f=='research' for _,f,_,_ in a.calls)==1
    bad=bottle();evil=FixtureAdapter(bad,['fabricated_source'])
    blocked=run(tmp_path/'fabricated',bad,evil)
    assert blocked['status']=='partial' and blocked['passport'] is None
    research=blocked['planning']['results']['researcher']['research']
    assert research['facts'][0]['verdict']=='unverified'
    assert sum(f=='research' for _,f,_,_ in evil.calls)==1


@pytest.mark.parametrize('defect,code',[('early_reveal','early_reveal'),('unverified_fact','unsupported_fact')])
def test_information_errors_corrected_before_handoff(tmp_path,defect,code):
    c=bottle();a=FixtureAdapter(c,[defect])
    result=run(tmp_path,c,a)
    assert result['status']=='complete',result.get('passport')
    assert any(x['code']==code for x in result['passport']['corrections'][0]['issues'])
    assert result['passport']['handoff_ready']


def test_duration_actual_content_and_modes(tmp_path):
    totals=[]
    for mode in ('auto',30,60):
        c=courier(mode)
        p=run(tmp_path/str(mode),c)['passport']
        assert p['duration_mode']==mode and p['estimated_seconds']==sum(x['seconds'] for x in p['timeline'])
        totals.append(p['estimated_seconds'])
    assert totals[0]==totals[1]==totals[2]<30  # do not pad
    c=courier(30)
    for row in c['local'].values(): row['scene']['seconds']=30.0
    out=run(tmp_path/'overlong',c)
    assert out['status']=='needs_review' and any(x['code']=='duration' for x in out['passport']['issues'])


def test_tenant_namespace_revision_and_schema(tmp_path):
    c=courier();a=FixtureAdapter(c)
    first=run(tmp_path,c,a)
    count=len(a.calls)
    assert run(tmp_path,c,a,revision=2)['passport']==first['passport']
    assert len(a.calls)==count
    run(tmp_path,c,a,tenant='another-company')
    assert len(a.calls)==count*2
    with pytest.raises(StaleRevision):
        run(tmp_path,c,a,revision=1)
    for cfg in list(PLAN_ROLES.values())+list(LOCAL_ROLES.values()):
        Draft202012Validator.check_schema(cfg.response_schema)
        assert cfg.response_schema['additionalProperties'] is False
        assert 'text' not in cfg.response_schema['properties']


def test_source_script_without_topic_and_no_geometry(tmp_path):
    c=courier()
    brief=Brief(source_script=c['brief']['topic']).model_dump()
    out=run(tmp_path,c,brief=brief)
    assert out['status']=='complete'
    assert out['passport']['topic']==brief['source_script']


def test_unknown_provider_outcome_never_replayed(tmp_path):
    from dataclasses import replace
    c=courier();base=FixtureAdapter(c)
    assignments={r:('fixture-live','fixture-'+r) for r in set(PLAN_ROLES)|set(LOCAL_ROLES)}
    n=0
    async def adapter(role,payload):
        nonlocal n
        if role.output_field=='scene' and payload['scope_id']=='s2':
            n+=1
            raise TimeoutError
        return await base(role,payload)
    async def scenario():
        runner=ScenarioPipeline(tmp_path,adapter,assignments=assignments)
        args=dict(tenant_id='test-company',project_id='story-project',brief=c['brief'],evidence=[])
        a=await runner.run(**args,revision=1)
        assert a['status']=='partial'
        b=await runner.run(**args,revision=2)
        assert b['status']=='partial'
        assert n==1 and b['fragments']['steps']['s2.director']['outcome']=='unknown'
    asyncio.run(scenario())


@pytest.mark.parametrize('maker',[bottle,traffic])
def test_topic_only_information_detected_without_genre(tmp_path,maker):
    c=maker()
    a=FixtureAdapter(c)
    brief={'topic':c['brief']['topic'],'cta_position':c['brief']['cta_position'],'cta':c['brief']['cta']}
    result=run(tmp_path,c,a,brief=brief)
    assert result['status']=='complete'
    assert result['passport']['genre']=='information'
    assert sum(field=='research' for _,field,_,_ in a.calls)==1


def test_genre_explicit_override_and_automatic_fiction():
    assert Brief(topic='Курьер ловит посылку').genre=='fiction'
    assert Brief(topic='Почему небо голубое?').genre=='information'
    assert Brief(topic='Почему герой ушёл?',genre='fiction').genre=='fiction'
