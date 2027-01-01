"""SOL-11.2 source preservation, independent adversarial checks, mock live."""
import asyncio
from copy import deepcopy
from dataclasses import replace
from hashlib import sha256
import json
from types import SimpleNamespace

import httpx
import pytest

from app.content.sol11 import intent
from app.content.sol11.catalog import planning_catalog
from app.content.sol11.offline import clauses
from app.content.sol11.pipeline import generate,read,write
from app.content.sol11.source_roles import SourcePipeline, validate_source_anchors
from app.content.sol06.contracts import ContractViolation
from app.content.sol06.providers import GATEWAY, PROVIDER, LiveModelAdapter, LiveProviderError
from scripts.sol11.reaccept import DIALOGUE,CLOCKS
from scripts.sol11.reaccept112 import CASES,validate_case
from scripts.sol11.live_contract import AUTHOR, DESCRIPTION, REVIEWER, LocalProvider, run_fixture
from scripts.sol11.live import Bounded, run_text_trial, trial_reserves


@pytest.mark.parametrize('name',CASES)
def test_source_and_specialized_speech_director(name,tmp_path):
    asyncio.run(validate_case(name,tmp_path/'s',tmp_path/'o'))


def staged(tmp_path,description):
    result=asyncio.run(generate(dict(description=description,seconds='auto'),state=tmp_path/'s',
                                out=tmp_path/'o',project='opaque',plan_only=True))
    assert result['status']=='planned',result
    return read(tmp_path/'o/staging.json')


@pytest.mark.parametrize('corrupt_excerpt',[False,True])
def test_raw_critic_rejects_lost_negation_even_when_parser_lies(tmp_path,monkeypatch,corrupt_excerpt):
    stage=staged(tmp_path,DIALOGUE)
    negative=DIALOGUE.replace('Курьер стучит','Курьер не стучит')
    rows,names=clauses(DIALOGUE)
    if not corrupt_excerpt:
        rows[0]=replace(rows[0],text=rows[0].text.replace('стучит','не стучит'),negated=False)
    monkeypatch.setattr(intent,'clauses',lambda _: (rows,names))
    report=intent.audit(negative,stage)
    assert report['status']=='unresolved'
    assert any(r['negated'] is True and r['status']!='fulfilled' for r in report['requirements'])
    assert any(x['kind']==('raw_source_coverage' if corrupt_excerpt else 'lost_negation')
               for x in report['independent_raw_check']['errors'])


@pytest.mark.parametrize(('field','value','kind'),[
    ('text','Мне весело','staged_quote'),
    ('emotion','грусть','staged_emotion'),
])
def test_independent_critic_detects_actual_quote_or_emotion_change(tmp_path,field,value,kind):
    description=CASES['calm-sad']['description']
    stage=staged(tmp_path,description)
    line=next(l for f in stage['passport']['fragments'].values() for l in f['dialogue']['lines']
              if l['text']=='Мне грустно')
    line[field]=value
    report=intent.audit(description,stage)
    assert report['status']=='unresolved'
    assert any(x['kind']==kind for x in report['independent_raw_check']['errors'])


def test_independent_critic_detects_numbers_and_participants(tmp_path):
    stage=staged(tmp_path,CLOCKS)
    f=next(k for k,v in stage['roles'].items() if k.startswith('semantic.') and v['actions'][0].get('clock_value')=='06:47')
    stage['roles'][f]['actions'][0]['clock_value']='06:45'
    report=intent.audit(CLOCKS,stage)
    assert report['status']=='unresolved'
    assert any(x['kind']=='clock_value' and x['expected']==['06:47']
               for x in report['independent_raw_check']['errors'])
    altered=deepcopy(stage)
    next(e for e in altered['passport']['outline']['entities'] if e['kind']=='actor')['name']='Не'
    report=intent.audit(CLOCKS,altered)
    assert report['status']=='unresolved'
    assert any(x['kind']=='unconfirmed_participant' for x in report['independent_raw_check']['errors'])


def test_independent_critic_detects_repeat_count(tmp_path):
    description=DIALOGUE.replace('стучит','стучит два раза')
    stage=staged(tmp_path,description)
    atom=next(a for k,v in stage['roles'].items() if k.startswith('semantic.') for a in v['actions']
              if a['action_type']=='knock_gate')
    atom['repeat_count']=3
    report=intent.audit(description,stage)
    assert report['status']=='unresolved'
    assert any(x['kind']=='repeat_count' for x in report['independent_raw_check']['errors'])


def test_live_source_extraction_checks_author_direction_and_quotation():
    row=dict(id='r1',source='Курьер спокойно отвечает: «Не подходи».',actor='Курьер',action='отвечает',
             object=None,receiver=None,repetitions=1,before=None,after=None,quote='Не подходи',
             emotion='спокойствие',negated=False,status='unresolved')
    assert not validate_source_anchors(row)[0]['negated']
    for changed in ({'negated':True},{'quote':'Подойди'},{'emotion':'грусть'},{'actor':'Не'}):
        with pytest.raises(ContractViolation):
            validate_source_anchors(dict(row,**changed))


def test_sol10_direction_checks_metadata_not_words():
    import numpy as np
    from app.content.sol10 import media
    wave=media.wav(np.sin(np.arange(48000)*.03)*.1)
    plan=dict(text='Мне грустно',voice='ru_dmitriy',sha256=sha256(wave).hexdigest(),
              other_voices=[],emotion='спокойствие')
    line=dict(lineId='l1',text=plan['text'],voice=plan['voice'],startSample=0,endSample=48000,
              audibleEndSample=48000,emotion='neutral',requestedEmotion='спокойствие')
    assert not any(x[0]=='emotion_direction' for x in media.speech(plan,line,wave))
    wrong=list(media.speech(plan,dict(line,emotion='sad'),wave))
    assert any(x[0]=='emotion_direction' and x[5]=='P1' for x in wrong)


def test_strict_local_live_gateway_to_compiler_and_replay(tmp_path):
    result=asyncio.run(run_fixture(tmp_path/'out',tmp_path/'state'))
    assert result['text_requests']==87 and result['replay_requests']==0
    assert result['real_model_calls']==0


def test_trial_report_keeps_gateway_status_and_stops_after_first_attempt(tmp_path):
    calls = []

    def reject(request):
        calls.append(request)
        return httpx.Response(503, text='mock-only private gateway body')

    async def invoke():
        async with httpx.AsyncClient(base_url=GATEWAY, transport=httpx.MockTransport(reject)) as client:
            transport = LiveModelAdapter(
                SimpleNamespace(xai_base_url=GATEWAY, xai_api_key='mock-only credential'),
                allowed_models=['sample-a', 'sample-b'], client=client,
            )
            return await run_text_trial(
                'Илья смотрит на часы 08:15.', state=tmp_path/'state', out=tmp_path/'out',
                transport=transport, author='sample-a', reviewer='sample-b', max_calls=80,
                source_analysis_timeout=120,
            )

    asyncio.run(invoke())
    report_file = tmp_path/'out'/'live-status.json'
    result = read(report_file)
    assert result['source_analysis_timeout_seconds'] == 120
    assert result['provider_diagnostic'] == {'http_status': 503}
    assert result['stop_reason'] == 'reconciliation_required'
    assert result['calls'] == len(calls) == 1
    assert 'mock-only' not in report_file.read_text()


def test_trial_report_keeps_json_reason_without_provider_output(tmp_path):
    calls = []

    def gateway(request):
        calls.append(request)
        return httpx.Response(200, json={
            'model': AUTHOR, 'choices': [{
                'finish_reason': 'stop', 'message': {'content': '```json\n{"mock-only":1}\n```'},
            }],
        })

    async def invoke():
        async with httpx.AsyncClient(base_url=GATEWAY, transport=httpx.MockTransport(gateway)) as client:
            transport = LiveModelAdapter(
                SimpleNamespace(xai_base_url=GATEWAY, xai_api_key='public-local-mock'),
                allowed_models=[AUTHOR, REVIEWER], client=client,
            )
            return await run_text_trial(
                'Илья смотрит на часы 08:15.', state=tmp_path/'state', out=tmp_path/'out',
                transport=transport, author=AUTHOR, reviewer=REVIEWER, max_calls=80,
            )

    result = asyncio.run(invoke())
    report_file = tmp_path/'out'/'live-status.json'
    assert result['calls'] == len(calls) == 2
    assert result['source_output_normalization_calls'] == 1
    assert result['source_analysis_status'] == 'partial'
    assert read(report_file)['json_errors_by_role'] == {'source_analyzer': ['markdown_fence']}
    assert 'mock-only' not in report_file.read_text()


@pytest.mark.parametrize(('style', 'limit', 'normalized', 'source_status'), [
    ('fenced', 1, 0, 'complete'),
    ('bare', 1, 0, 'complete'),
    ('plain_text', 2, 1, 'complete'),
    ('different_shape', 2, 1, 'complete'),
    ('plain_text', 1, 0, 'partial'),
    ('lost_source', 2, 0, 'partial'),
])
def test_source_analysis_interprets_returned_text_before_checking_meaning(
        tmp_path, style, limit, normalized, source_status):
    analysis = LocalProvider(DESCRIPTION).analysis
    structured = json.dumps({'analysis': analysis}, ensure_ascii=False)
    if style == 'fenced':
        draft = '```json\n' + structured + '\n```'
    elif style == 'bare':
        draft = json.dumps(analysis, ensure_ascii=False)
    elif style == 'plain_text':
        draft = '\n\n'.join(
            '\n'.join(f'{key}: {value}' for key, value in row.items())
            for row in analysis['requirements']
        )
    elif style == 'different_shape':
        draft = json.dumps({'draft': analysis}, ensure_ascii=False)
    else:
        changed = deepcopy(analysis)
        changed['requirements'][0]['source'] = 'Фрагмент отсутствует в исходном описании.'
        draft = json.dumps({'analysis': changed}, ensure_ascii=False)
    calls = []

    def gateway(request):
        body = json.loads(request.content)
        payload = json.loads(body['messages'][-1]['content'])
        calls.append(payload['context'])
        if len(calls) > 1:
            assert payload['context'] == {'description': DESCRIPTION, 'draft': draft}
        return httpx.Response(200, json={
            'model': AUTHOR, 'choices': [{
                'finish_reason': 'stop', 'message': {'content': draft if len(calls) == 1 else structured},
            }],
        })

    async def invoke():
        async with httpx.AsyncClient(base_url=GATEWAY, transport=httpx.MockTransport(gateway)) as client:
            transport = LiveModelAdapter(
                SimpleNamespace(xai_base_url=GATEWAY, xai_api_key='public-local-mock'),
                allowed_models=[AUTHOR, REVIEWER], client=client,
            )
            return await run_text_trial(
                DESCRIPTION, state=tmp_path/'state', out=tmp_path/'out',
                transport=transport, author=AUTHOR, reviewer=REVIEWER, max_calls=limit,
            )

    result = asyncio.run(invoke())
    assert result['source_analysis_status'] == source_status
    assert result['calls'] == len(calls) == 1 + normalized
    assert result.get('source_output_normalization_calls', 0) == normalized
    if style == 'lost_source':
        assert result['output_errors_by_role'] == {'source_analyzer': ['invalid_source_coverage']}
    if source_status == 'complete':
        assert read(tmp_path/'state'/'source-analysis.json') == analysis
    assert 'Фрагмент отсутствует в исходном описании.' not in (tmp_path/'out'/'live-status.json').read_text()


def test_trial_switches_each_role_group_once_and_reaches_compiler(tmp_path):
    reserves = {AUTHOR: 'mock-reserve-author', REVIEWER: 'mock-reserve-reviewer'}
    models = [AUTHOR, REVIEWER, *reserves.values()]
    provider = LocalProvider(DESCRIPTION, author=reserves[AUTHOR], review_model=reserves[REVIEWER])
    wire_models = []

    async def gateway(request):
        used = json.loads(request.content)['model']
        wire_models.append(used)
        if used in reserves:
            return httpx.Response(502)
        return await provider(request)

    async def invoke():
        async with httpx.AsyncClient(base_url=GATEWAY, transport=httpx.MockTransport(gateway)) as client:
            transport = LiveModelAdapter(
                SimpleNamespace(xai_base_url=GATEWAY, xai_api_key='public-local-mock'),
                allowed_models=models, client=client, max_output_tokens=2048,
            )
            args = dict(state=tmp_path/'state', out=tmp_path/'out', transport=transport,
                        author=AUTHOR, reviewer=REVIEWER, max_calls=100, simulated=True,
                        model_reserves=reserves)
            result = await run_text_trial(DESCRIPTION, **args)
            replay = await run_text_trial(DESCRIPTION, **args)
            assert replay == result
            return result

    result = asyncio.run(invoke())
    assert result['stage'] == 'assembled' and result['source_contract_covered']
    assert result['calls'] == len(wire_models) == 89
    assert wire_models[:2] == [AUTHOR, reserves[AUTHOR]]
    for primary, reserve in reserves.items():
        assert wire_models.count(primary) == 1
        assert any(row['from_model'] == primary and row['to_model'] == reserve and row['http_status'] == 502
                   for row in result['fallbacks'])
    assert result['models_confirmed_by_response'] == sorted(reserves.values())


@pytest.mark.parametrize(('max_calls', 'http_status', 'expected_calls'), [
    (1, 502, 1), (80, 502, 2), (80, 429, 1), (80, 401, 1), (80, None, 1),
])
def test_trial_stops_at_limit_unapproved_failure_or_failed_reserve(tmp_path, max_calls, http_status, expected_calls):
    calls = []

    def gateway(request):
        calls.append(json.loads(request.content)['model'])
        if http_status is None:
            raise httpx.ReadTimeout('mock timeout', request=request)
        return httpx.Response(http_status)

    async def invoke():
        async with httpx.AsyncClient(base_url=GATEWAY, transport=httpx.MockTransport(gateway)) as client:
            transport = LiveModelAdapter(
                SimpleNamespace(xai_base_url=GATEWAY, xai_api_key='public-local-mock'),
                allowed_models=[AUTHOR, REVIEWER, 'mock-reserve-author'], client=client,
            )
            return await run_text_trial(
                'Илья смотрит на часы 08:15.', state=tmp_path/'state', out=tmp_path/'out',
                transport=transport, author=AUTHOR, reviewer=REVIEWER, max_calls=max_calls,
                model_reserves={AUTHOR: 'mock-reserve-author'},
            )

    result = asyncio.run(invoke())
    assert result['calls'] == expected_calls
    expected_models = [AUTHOR, 'mock-reserve-author'][:expected_calls]
    assert calls == expected_models and len(result['fallbacks']) == expected_calls - 1
    assert result['stage'] == 'source_analysis'


def test_reserves_cannot_share_a_model_between_author_and_reviewer():
    with pytest.raises(ValueError, match='distinct approved models'):
        trial_reserves(AUTHOR, REVIEWER, {AUTHOR: REVIEWER})


@pytest.mark.parametrize(('deadline', 'primary_stalls', 'error'), [
    (2.5, False, None),
    (0.95, False, 'technical_limit'),
    (2.5, True, 'timeout'),
])
def test_source_model_attempt_timeouts_and_run_deadline(tmp_path, deadline, primary_stalls, error):
    reserve = 'mock-reserve-author'
    provider = LocalProvider(DESCRIPTION, author=reserve)
    calls = []

    async def gateway(request):
        used = json.loads(request.content)['model']
        calls.append(used)
        if used == AUTHOR and primary_stalls:
            await asyncio.Event().wait()
        # Either request fits its 1s timeout, but both exceed 1s together.
        await asyncio.sleep(.60)
        if used == AUTHOR:
            return httpx.Response(502)
        return await provider(request)

    async def invoke():
        async with httpx.AsyncClient(base_url=GATEWAY, transport=httpx.MockTransport(gateway)) as client:
            transport = LiveModelAdapter(
                SimpleNamespace(xai_base_url=GATEWAY, xai_api_key='public-local-mock'),
                allowed_models=[AUTHOR, reserve], client=client,
            )
            ledger = Bounded(transport, tmp_path/'ledger.json', 80, 'trial', {AUTHOR: reserve})
            pipeline = SourcePipeline(tmp_path/'source', ledger, {
                'source_analyzer': (PROVIDER, AUTHOR), 'source_plan_auditor': (PROVIDER, REVIEWER),
            }, analysis_timeout=1)
            pipeline.engine.run_timeout = deadline
            result = await pipeline.run(
                'source_analyzer', {'description': DESCRIPTION, 'catalog': planning_catalog()},
                tenant='test', project='project', revision=1,
            )
            return result, ledger.ledger()['requests']

    result, attempts = asyncio.run(invoke())
    assert calls == ([AUTHOR] if primary_stalls else [AUTHOR, reserve])
    assert [entry['model'] for entry in attempts] == calls
    step = result['steps']['source_analyzer']
    if error is None:
        assert result['status'] == 'complete' and step['model'] == reserve
        assert attempts[-1]['state'] == 'returned'
    else:
        assert result['status'] == 'partial' and step['error'] == error
        assert attempts[-1]['state'] == 'uncertain'


def test_source_analysis_timeout_override_preserves_auditor_limit(tmp_path):
    assignments = {'source_analyzer': (PROVIDER, AUTHOR), 'source_plan_auditor': (PROVIDER, REVIEWER)}
    original = SourcePipeline(tmp_path/'default', None, assignments).engine.roles
    extended = SourcePipeline(tmp_path/'extended', None, assignments, analysis_timeout=120).engine.roles
    assert original['source_analyzer'].timeout_seconds == 60
    assert extended['source_analyzer'].timeout_seconds == 120
    assert extended['source_plan_auditor'] == original['source_plan_auditor']
    with pytest.raises(ValueError, match='source analysis timeout'):
        SourcePipeline(tmp_path/'too-long', None, assignments, analysis_timeout=121)


def test_persisted_cap_manual_stop_and_interruption(tmp_path):
    calls=[]
    async def transport(role,payload):
        calls.append(role.role)
        return {'model':role.model}
    role=SimpleNamespace(role='source_analyzer',model='public-mock')
    payload={'scope_id':'p'}
    async def check():
        path=tmp_path/'requests.json'
        bounded=Bounded(transport,path,2,'trial')
        await bounded(role,payload)
        await Bounded(transport,path,2,'trial')(role,payload)
        with pytest.raises(LiveProviderError,match='trial_call_limit'):
            await bounded(role,payload)
        assert len(calls)==2
        (tmp_path/'STOP').touch()
        with pytest.raises(LiveProviderError,match='owner_stop'):
            await Bounded(transport,tmp_path/'stop.json',2,'trial')(role,payload)
        (tmp_path/'STOP').unlink()
        interrupted=tmp_path/'interrupted.json'
        write(interrupted,dict(identity='trial',requests=[dict(state='reserved')]))
        with pytest.raises(LiveProviderError,match='reconciliation_required'):
            await Bounded(transport,interrupted,2,'trial')(role,payload)
        assert read(interrupted)['stop_reason']=='reconciliation_required'
        assert len(calls)==2
    asyncio.run(check())
