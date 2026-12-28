import asyncio
import json

import httpx
import pytest

from app.content.whiteboard.provider_trace import attempts, traced_post


@pytest.mark.asyncio
async def test_records_only_bounded_evidence_and_distinguishes_known_and_unknown_errors():
    responses = iter([
        httpx.Response(502, headers={'cf-ray': '12345678abc-DE1', 'x-request-id': 'req-first-123',
                                     'set-cookie': 'SECRET_COOKIE'}),
        httpx.Response(503, json={'error': {'code': 'model_unavailable', 'message': 'SECRET_RESPONSE'},
                                   'request_id': 'req-json-123'}, headers={'x-request-id': 'sk-secret-key'}),
        httpx.Response(504, json={'error': {'code': {'malformed': True}}}),
        httpx.Response(200, json={'content': 'SECRET_COMPLETION'}, headers={'x-request-id': 'req-last-123'}),
    ])
    trace = []
    token = attempts.set(trace)
    try:
        async with httpx.AsyncClient(base_url='https://gateway.test',
                                     transport=httpx.MockTransport(lambda req: next(responses))) as client:
            for n in range(4):
                await traced_post(client, '/generate', headers={'Authorization': 'SECRET_BEARER'},
                                  json={'model': f'provider/model{n}', 'prompt': 'SECRET_PROMPT'})
    finally:
        attempts.reset(token)
    assert [row['reason'] for row in trace] == [
        'bad_gateway_cause_unknown', 'model_unavailable_reported', 'gateway_timeout_reported', 'response_received']
    assert [row['attempt'] for row in trace] == [1, 2, 3, 4]
    assert trace[0]['response_ids'] == {'x-request-id': 'req-first-123', 'cf-ray': '12345678abc-DE1'}
    assert trace[1]['response_ids'] == {'body.request_id': 'req-json-123'}
    assert trace[3]['requested_model'] == 'provider/model3'
    encoded = json.dumps(trace)
    assert 'SECRET' not in encoded and 'sk-secret-key' not in encoded


@pytest.mark.asyncio
async def test_actual_client_timeouts_are_distinct_and_separate_between_tasks():
    async def probe(error_class):
        trace = []
        token = attempts.set(trace)
        async def handler(request):
            await asyncio.sleep(0)
            raise error_class('would expose the URL', request=request)
        try:
            async with httpx.AsyncClient(base_url='https://gateway.test',
                                         transport=httpx.MockTransport(handler)) as client:
                with pytest.raises(error_class):
                    await traced_post(client, '/generate')
        finally:
            attempts.reset(token)
        return trace

    connect, read = await asyncio.gather(probe(httpx.ConnectTimeout), probe(httpx.ReadTimeout))
    assert connect[0]['reason'] == 'client_connect_timeout'
    assert read[0]['reason'] == 'client_read_timeout'
    assert connect[0]['attempt'] == read[0]['attempt'] == 1
    assert 'http_status' not in read[0]
    assert 'would expose' not in json.dumps(read)

@pytest.mark.asyncio
async def test_numeric_prompt_and_completion_usage_are_retained_without_payload_or_billing_guess():
    responses = iter([
        httpx.Response(200, json={'usage': {'prompt_tokens':176, 'completion_tokens':53,
            'total_tokens':229, 'provider_private': 'SECRET', 'cost': 'SECRET'}}),
        httpx.Response(200, json={'usage': {'prompt_tokens':6370, 'completion_tokens':357}}),
        httpx.Response(200, json={'usage': {'prompt_tokens':True, 'completion_tokens':-1, 'total_tokens':42}}),
    ])
    trace=[]
    token=attempts.set(trace)
    try:
        async with httpx.AsyncClient(base_url='https://gateway.test',
                transport=httpx.MockTransport(lambda req:next(responses))) as client:
            for model in ('gpt-6.2-sol','gemini-4-argon','invalid'):
                await traced_post(client,'/chat/completions',json={'model':model,'prompt':'SECRET'})
    finally:
        attempts.reset(token)
    assert (trace[0]['prompt_tokens'],trace[0]['completion_tokens'],trace[0]['total_tokens'])==(176,53,229)
    assert (trace[1]['prompt_tokens'],trace[1]['completion_tokens'],trace[1]['total_tokens'])==(6370,357,6727)
    assert trace[2]['total_tokens']==42 and 'prompt_tokens' not in trace[2] and 'completion_tokens' not in trace[2]
    assert all('cost' not in row for row in trace)
    assert 'SECRET' not in json.dumps(trace)

@pytest.mark.asyncio
async def test_speechify_billed_characters_only_from_documented_response_and_small_json():
    rows=iter([42,True,-1,2001,43])
    trace=[]
    token=attempts.set(trace)
    try:
        transport=httpx.MockTransport(lambda req:httpx.Response(200,json={
            'audio_data':'SECRET_AUDIO','billable_characters_count':next(rows)}))
        async with httpx.AsyncClient(base_url='https://api.speechify.ai/v1/',transport=transport) as client:
            for _ in range(4):
                await traced_post(client,'audio/speech',json={'model':'simba-3.5'})
        async with httpx.AsyncClient(base_url='https://gateway.test/',transport=transport) as client:
            await traced_post(client,'audio/speech',json={'model':'other'})
    finally:
        attempts.reset(token)
    assert trace[0]['billable_characters_count']==42
    assert all('billable_characters_count' not in row for row in trace[1:])
    assert 'SECRET' not in json.dumps(trace)
