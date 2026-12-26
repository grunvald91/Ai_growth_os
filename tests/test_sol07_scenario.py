import asyncio
from copy import deepcopy
from collections import Counter
import json

import pytest
from jsonschema import Draft202012Validator

from app.content.sol06.store import StaleRevision
from app.content.sol07.contracts import Brief, LOCAL_ROLES, PLAN_ROLES, FACT_ROLES, AUDIT_ROLES, CTA_ROLES, Outline, Dramaturgy
from app.content.sol07.pipeline import ScenarioPipeline, ALL_ROLES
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
    assert all(n==1 for (field,fid),n in calls.items() if fid!='s2' and field not in ('topic_review','boundary_review'))
    assert all(row['status']=='cached' for step,row in out['fragments']['steps'].items() if not step.startswith('s2.'))
    # Fresh runner + adapter use the persisted round; no repeated model dispatch.
    restarted=FixtureAdapter(c,[defect])
    resumed=run(tmp_path,c,restarted)
    assert resumed['passport']==p and restarted.calls==[]


def test_max_two_repairs_and_nonblocking_style(tmp_path):
    c=courier();a=FixtureAdapter(c,['missing_action'],persistent=True)
    out=run(tmp_path,c,a)
    assert out['status']=='needs_review' and not out['passport']['handoff_ready']
    assert len(out['passport']['corrections'])==1  # identical ineffective feedback is never resubmitted
    assert sum(field=='scene' and fid=='s2' for _,field,fid,_ in a.calls)==2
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
    assert blocked['status']=='complete'
    research=blocked['passport']['research']
    assert research['facts'][0]['verdict']=='unverified'
    assert blocked['passport']['evidence_warnings'] and research['status']=='partial'
    assert bad['research']['facts'][0]['claim'] not in blocked['passport']['voiceover_text']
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
    for cfg in list(PLAN_ROLES.values())+list(LOCAL_ROLES.values())+list(FACT_ROLES.values())+list(AUDIT_ROLES.values())+list(CTA_ROLES.values()):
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
    assignments={r:('fixture-live','fixture-'+r) for r in ALL_ROLES}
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


def test_true_quote_irrelevant_claim_is_excluded_but_confirmed_story_survives(tmp_path):
    c=bottle();a=FixtureAdapter(c,['semantic_mismatch'])
    out=run(tmp_path,c,a)
    assert out['status']=='complete' and out['passport']['handoff_ready']
    p=out['passport']
    assert p['fact_checks']['f-sun']['verdict']=='insufficient'
    fake=next(x for x in p['research']['facts'] if x['id']=='f-sun')
    assert fake['verdict']=='unverified' and fake['claim'] not in p['voiceover_text']
    assert p['research']['status']=='partial' and p['evidence_warnings']
    assert all(f['claim'] in p['voiceover_text'] for f in c['research']['facts'])
    assert sum(field=='fact_check' for _,field,_,_ in a.calls)==3


def test_topic_mismatch_blocks_handoff_with_actual_content(tmp_path):
    c=courier();a=FixtureAdapter(c)
    out=run(tmp_path,c,a,brief={'topic':'Приготовление хлеба','genre':'fiction'})
    assert out['status']=='needs_review' and not out['passport']['handoff_ready']
    assert out['passport']['topic_review']['verdict']=='mismatch'
    assert any(x['code']=='topic_drift' for x in out['passport']['issues'])
    assert not out['passport']['corrections']


def test_semantic_boundary_contradiction_even_with_identical_state_tokens(tmp_path):
    c=courier();a=FixtureAdapter(c,['broken_parcel'])
    out=run(tmp_path,c,a)
    p=out['passport']
    assert out['status']=='complete' and p['handoff_ready']
    assert p['corrections'][0]['targets']=={'s4':['director']}
    assert any('разбилась' in x['message'] for x in p['corrections'][0]['issues'])
    assert all(x['verdict']=='consistent' for x in p['boundary_reviews'])
    assert p['state_changes']['s4']
    assert all(row['status']=='cached' for step,row in out['fragments']['steps'].items() if not step.startswith('s4.'))


def test_question_with_unverified_presupposition(tmp_path):
    c=bottle();a=FixtureAdapter(c,['false_question'])
    out=run(tmp_path,c,a)
    assert out['status']=='complete'
    assert 'солнечного света' not in out['passport']['voiceover_text']
    assert any(x['code']=='unsupported_fact' for x in out['passport']['corrections'][0]['issues'])


def test_dramaturgy_empty_fragment_before_cta(tmp_path):
    c=bottle();a=FixtureAdapter(c,['empty_fragment'])
    out=run(tmp_path,c,a)
    assert out['status']=='complete' and out['passport']['handoff_ready']
    assert out['passport']['corrections'][0]['targets']=={'s2':['dramaturge']}
    assert any(x['code']=='cta_timing' for x in out['passport']['corrections'][0]['issues'])


def test_duration_initial_plan_repair_not_director(tmp_path):
    c=courier(30)
    c['outline']['fragments'][1]['action_seconds']=25.0
    a=FixtureAdapter(c)
    out=run(tmp_path,c,a)
    p=out['passport']
    assert out['status']=='complete' and p['estimated_seconds']<=30
    assert p['corrections'][0]['targets']=={'s2':['screenwriter']}
    assert p['initial_outline']['fragments'][1]['action_seconds']==25
    assert p['outline']['fragments'][1]['action_seconds']==2


@pytest.mark.parametrize('defect,agent',[('scene_duration','director'),('pause_duration','dialogue_writer')])
def test_duration_routes_to_real_constraint(tmp_path,defect,agent):
    c=courier(30);a=FixtureAdapter(c,[defect])
    out=run(tmp_path,c,a)
    assert out['status']=='complete'
    assert any(x['code']=='duration' and x['agent']==agent for x in out['passport']['corrections'][0]['issues'])


def test_contract_minimum_agrees_with_required_phases():
    assert Outline.model_json_schema()['properties']['fragments']['minItems']==5
    assert Dramaturgy.model_json_schema()['properties']['beats']['minItems']==5


def test_supported_question_with_claim_is_distinguished_from_open_question(tmp_path):
    from scripts.sol07.fixtures import source, fact, line
    c=bottle()
    src=source('pressure','https://doi.org/10.3139/217.1693','PET bottle contains pressurized liquid')
    f=fact('f-pressure','В бутылке находится жидкость под давлением.',src)
    c['sources'].append(src)
    c['research']['facts'].append(f)
    c['outline']['fragments'][1]['facts']=[f['id']]
    c['local']['s2']['event']['facts']=[f['id']]
    text='Если жидкость под давлением, как изменится донышко?'
    c['local']['s2']['dialogue']['lines']=[line('s2',1,text,facts=[f['id']])]
    result=run(tmp_path,c)
    assert result['status']=='complete'
    checks=result['passport']['fragments']['s2']['review']['speech_checks']
    assert checks[0]['kind']=='question_with_claim' and checks[0]['verdict']=='supported'
    assert text in result['passport']['voiceover_text']


def test_owner_cta_alone_exceeds_duration_no_artist_retry(tmp_path):
    c=courier(30);c['brief']['cta_position']='middle';c['brief']['cta']='а '*100
    a=FixtureAdapter(c)
    result=run(tmp_path,c,a)
    assert result['status']=='needs_review'
    p=result['passport']
    assert any(x['agent']=='owner' and x['code']=='duration' and x['severity']=='blocking' for x in p['issues'])
    assert not p['corrections']
    assert next(t['text'] for t in p['timeline'] if t['kind']=='cta')==c['brief']['cta']


def test_two_different_local_repairs_allowed_but_never_third(tmp_path):
    c=courier()
    a=FixtureAdapter(c)
    async def adapter(role,payload):
        response=await a(role,payload)
        if role.output_field=='scene' and payload['scope_id']=='s2':
            item=json.loads(response['output'])
            feedback=payload['context'].get('feedback',[])
            if not feedback:
                item['scene']['action']='Статичное окружение.'
            elif feedback[0]['round']==1:
                item['scene']['objects'].append('invented')
            else:
                item['scene']['result']='Иной результат, не соответствующий событию.'
            response['output']=json.dumps(item,ensure_ascii=False)
        return response
    result=run(tmp_path,c,adapter)
    p=result['passport']
    assert result['status']=='needs_review' and len(p['corrections'])==2
    assert sum(field=='scene' and fid=='s2' for _,field,fid,_ in a.calls)==3
    assert p['corrections'][0]['targets']==p['corrections'][1]['targets']=={'s2':['director']}
    assert any(x['code']=='contradiction' for x in p['issues'])



@pytest.mark.parametrize('text,position,field,code',[
    ('Выступы защищают газировку от солнечного света. Подпишись!', 'middle','facts','unsupported_fact'),
    ('Почему эти ножки не дают напитку выцветать?', 'middle','premises','unsupported_fact'),
    ('Подпишись: благодаря ножкам ёмкость не деформируется и стоит ровно.', 'middle','early_reveal','early_reveal'),
    ('Лепестки сохраняют форму основания и дают устойчивую опору. Лайк!', 'end','repeats_answer','duplicate_answer'),
    ('Посмотри, как бутылка в конце падает и разбивается. Подпишись!', 'middle','consistency','contradiction'),
])
def test_custom_cta_independent_check_uses_final_speech_and_position(tmp_path,text,position,field,code):
    c=bottle();a=FixtureAdapter(c)
    brief={**c['brief'],'cta':text,'cta_position':position}
    async def adapter(role,payload):
        response=await a(role,payload)
        if role.output_field=='cta_review':
            ctx=payload['context']
            assert ctx['cta']['text']==text and ctx['cta']['position']==position
            assert ctx['cta']['before_reveal']==(position=='middle')
            assert ctx['cta']['after_fragment']==('s2' if position=='middle' else 's5')
            assert ctx['sequence_actual'][3]['speech'][0]['text']==c['research']['facts'][0]['claim']
            assert ctx['sequence_actual'][3]['action']==c['local']['s4']['scene']['action']
            assert ctx['research']['answer_fact_ids']==['f1','f2']
            result=json.loads(response['output'])
            result['cta_review'][field]={'verdict':'violation','explanation':'Контрольный независимый ответ: '+text}
            response['output']=json.dumps(result,ensure_ascii=False)
        return response
    out=run(tmp_path,c,adapter,brief=brief)
    p=out['passport']
    assert out['status']=='needs_review' and not p['handoff_ready']
    assert p['cta_audit']['review'][field]['verdict']=='violation'
    assert any(x['agent']=='owner' and x['fragment_id']=='cta' and x['code']==code for x in p['issues'])
    assert not p['corrections']
    assert next(t['text'] for t in p['timeline'] if t['kind']=='cta')==text
    assert text in p['voiceover_text'] and text in p['narrator_text']
    assert sum(field=='cta_review' for _,field,_,_ in a.calls)==1
    assert all(not repair for _,_,_,repair in a.calls)


@pytest.mark.parametrize('position,code',[('middle','early_reveal'),('end','duplicate_answer')])
def test_literal_cta_answer_cannot_be_approved_by_erroneous_critic(tmp_path,position,code):
    c=bottle();a=FixtureAdapter(c)  # intentionally returns clear for every CTA check
    text=c['research']['facts'][0]['claim']
    out=run(tmp_path,c,a,brief={**c['brief'],'cta':text,'cta_position':position})
    assert out['status']=='needs_review' and not out['passport']['handoff_ready']
    assert any(i['agent']=='owner' and i['code']==code for i in out['passport']['issues'])
    assert not out['passport']['corrections']


def test_cta_only_edit_reuses_all_creative_work_even_after_repair(tmp_path):
    c=bottle();a=FixtureAdapter(c,['missing_action'])
    first=run(tmp_path,c,a)
    assert first['status']=='complete' and first['passport']['corrections']
    assert first['passport']['cta_audit']['mode']=='neutral_template'
    assert not any(field=='cta_review' for _,field,_,_ in a.calls)
    before=len(a.calls)
    text='Если интересна такая демонстрация, подпишись.'
    second=run(tmp_path,c,a,revision=2,brief={**c['brief'],'cta':text})
    assert second['status']=='complete'
    assert [field for _,field,_,_ in a.calls[before:]]==['cta_review']
    assert second['passport']['fragments']==first['passport']['fragments']
    assert second['passport']['outline']==first['passport']['outline']
    assert second['passport']['corrections']==first['passport']['corrections']
    restart=FixtureAdapter(c,['missing_action'])
    assert run(tmp_path,c,restart,revision=2,brief={**c['brief'],'cta':text})['passport']==second['passport']
    assert not restart.calls
    third=run(tmp_path,c,restart,revision=3,brief={**c['brief'],'cta':'Подпишись на канал.'})
    assert third['status']=='complete' and third['passport']['cta_audit']['mode']=='neutral_template'
    assert not restart.calls


def test_cta_only_time_overrun_is_owner_issue_not_artist_repair(tmp_path):
    c=bottle();a=FixtureAdapter(c)
    first=run(tmp_path,c,a)
    assert first['status']=='complete'
    before=len(a.calls)
    text='Подпишись, чтобы узнать больше. '+'ещё '*25
    out=run(tmp_path,c,a,revision=2,brief={**c['brief'],'cta':text})
    assert out['status']=='needs_review' and not out['passport']['handoff_ready']
    assert any(i['agent']=='owner' and i['code']=='duration' for i in out['passport']['issues'])
    assert out['passport']['corrections']==[]
    assert [field for _,field,_,_ in a.calls[before:]]==['cta_review']


def test_cta_missing_independent_result_fails_closed(tmp_path):
    c=bottle();a=FixtureAdapter(c)
    async def adapter(role,payload):
        response=await a(role,payload)
        if role.output_field=='cta_review':
            response['output']='{}'
        return response
    out=run(tmp_path,c,adapter,brief={**c['brief'],'cta':'Можешь подписаться.'})
    p=out['passport']
    assert out['status']=='needs_review' and not p['handoff_ready']
    assert p['cta_audit']['review'] is None
    assert any(x['agent']=='owner' and x['fragment_id']=='cta' for x in p['issues'])
    assert not p['corrections']


@pytest.mark.parametrize('side,bad',[('after','посылка потеряна навсегда'),('before','коробка уже у получателя')])
def test_outline_only_state_conflict_cannot_handoff(tmp_path,side,bad):
    c=courier()
    f=c['outline']['fragments'][1]
    f[side]=deepcopy(f[side])  # mutate ONLY outline, not shared fixture states
    next(x for x in f[side] if x['object_id']=='parcel')['value']=bad
    a=FixtureAdapter(c)
    out=run(tmp_path,c,a)
    p=out['passport']
    assert out['status']=='needs_review' and not p['handoff_ready']
    assert p['initial_outline']['fragments'][1][side]==f[side]
    assert p['fragments']['s2']['event'][side]==p['fragments']['s2']['scene'][side]
    assert any(x['agent']=='screenwriter' and x['fragment_id']=='s2' and x['code']=='state_transition'
               and 'outline.'+side in x['message'] for x in p['issues'])
    assert len(p['corrections'])==1 and p['corrections'][0]['targets']=={'s2':['screenwriter']}
    assert all(row['status']=='cached' for step,row in out['fragments']['steps'].items() if not step.startswith('s2.'))


def test_scene_duplicate_state_and_changes_fail_closed(tmp_path):
    c=courier()
    c['local']['s2']['scene']['after']=deepcopy(c['local']['s2']['scene']['after'])
    c['local']['s2']['scene']['after'].append(deepcopy(c['local']['s2']['scene']['after'][0]))
    out=run(tmp_path,c)
    assert out['status']=='needs_review' and not out['passport']['handoff_ready']
    assert any(x['agent']=='director' and x['code']=='state_transition' for x in out['passport']['issues'])


def test_approved_passport_has_one_state_chain_and_identical_transitions(tmp_path):
    from app.content.sol07.domain import state_map, transitions
    p=run(tmp_path,courier())['passport']
    previous={}
    for f in p['outline']['fragments']:
        r=p['fragments'][f['id']]
        for side in ('before','after'):
            assert state_map(f[side])==state_map(r['event'][side])==state_map(r['scene'][side])
        for oid,value in state_map(f['before']).items():
            assert oid not in previous or previous[oid]==value
        previous.update(state_map(f['after']))
        assert p['state_changes'][f['id']]==transitions(f['before'],f['after'])


def test_alternate_semantic_fact_error_uses_explicit_critic_response(tmp_path):
    # No 'солнечн' keyword: the stub supplies a predefined independent verdict,
    # demonstrating routing/filtering, NOT the semantic abilities of a model.
    c=bottle();a=FixtureAdapter(c)
    claim='Рельеф донышка сохраняет цвет напитка при ярком освещении.'
    async def adapter(role,payload):
        response=await a(role,payload)
        field=role.output_field
        item=json.loads(response['output'])
        if field=='research':
            false=deepcopy(item[field]['facts'][0])
            false.update(id='f-alt',claim=claim)
            item[field]['facts'].append(false)
            item[field]['answer_fact_ids'].append('f-alt')
        elif field=='fact_check' and payload['scope_id']=='f-alt':
            assert payload['context']['candidate']['claim']==claim
            assert payload['context']['candidate']['evidence_quote']==c['sources'][0]['claim']
            item[field].update(verdict='insufficient',conclusion='Цитата относится к механике опоры.',
                               explanation='Причина сохранения цвета в цитате отсутствует.')
        response['output']=json.dumps(item,ensure_ascii=False)
        return response
    p=run(tmp_path,c,adapter)['passport']
    assert p['handoff_ready'] and claim not in p['voiceover_text']
    assert p['fact_checks']['f-alt']['verdict']=='insufficient' and p['evidence_warnings']


def test_alternate_boundary_critic_verdict_routes_only_responsible_scene(tmp_path):
    c=courier();a=FixtureAdapter(c)
    wrong='Картон рассыпался на части, содержимое осталось на асфальте.'
    async def adapter(role,payload):
        response=await a(role,payload)
        field=role.output_field
        item=json.loads(response['output'])
        if field=='scene' and payload['scope_id']=='s4' and not payload['context'].get('feedback'):
            item[field]['result']+=' '+wrong
        elif field=='boundary_review':
            left,right=payload['context']['left'],payload['context']['right']
            if left['id']=='s4' and wrong in left['scene']['result']:
                assert left['event']['after']==left['scene']['after']
                assert left['planned_after']==left['event']['after']
                assert 'Доставка завершена' in right['scene']['result']
                item[field].update(verdict='contradicted',issues=[{'fragment_id':'s4','agent':'director',
                    'code':'contradiction','severity':'blocking','message':'Содержимое осталось на асфальте, целая посылка не могла быть вручена.'}])
        response['output']=json.dumps(item,ensure_ascii=False)
        return response
    p=run(tmp_path,c,adapter)['passport']
    assert p['handoff_ready'] and p['corrections'][0]['targets']=={'s4':['director']}
    assert wrong not in p['fragments']['s4']['scene']['result']
