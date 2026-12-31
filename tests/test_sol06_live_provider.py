import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest

from app.content.sol06.providers import GATEWAY, LiveModelAdapter, LiveProviderError


def setting(key='fixture-key',url=GATEWAY):
    return SimpleNamespace(xai_base_url=url,xai_api_key=key)


def role(model='sample-a',provider='claudehub',retries=0):
    return SimpleNamespace(model=model,provider=provider,retries=retries,instruction='Return JSON.')


def reply(model='sample-a',usage=None):
    value={'choices':[{'message':{'content':'{"value":1}'},'finish_reason':'stop'}]}
    if model is not None:value['model']=model
    if usage is not None:value['usage']=usage
    return value


def run(handler,fun,cap=96):
    calls=[]
    def mock(req):
        calls.append((str(req.url),json.loads(req.content)))
        return handler(req)
    async def scenario():
        async with httpx.AsyncClient(base_url=GATEWAY,transport=httpx.MockTransport(mock)) as client:
            return await fun(LiveModelAdapter(setting(),allowed_models=['sample-a','sample-b'],client=client,max_output_tokens=cap))
    return asyncio.run(scenario()),calls


def test_wire_exact_model_once_without_tools():
    async def invoke(a):
        return await a(role(),{'source':'Authorization: Bearer synthetic_secret'})
    result,calls=run(lambda _:httpx.Response(200,json=reply(usage={'prompt_tokens':14,'completion_tokens':5})),invoke)
    [(url,wire)]=calls
    assert url==GATEWAY+'/chat/completions'
    assert wire['model']=='sample-a' and wire['max_completion_tokens']==96
    assert wire['response_format']=={'type':'json_object'} and 'tools' not in wire
    assert 'synthetic_secret' not in wire['messages'][-1]['content']
    assert result=={'provider':'claudehub','model':'sample-a','output':'{"value":1}',
                   'tokens':{'input_tokens':14,'output_tokens':5}}


@pytest.mark.parametrize('upstream',[None,'substituted-model'])
def test_unreported_or_wrong_model_without_fallback(upstream):
    async def invoke(a):
        with pytest.raises(LiveProviderError,match='strict_model_identity_unconfirmed') as err:
            await a(role(),{})
        assert err.value.sent and not err.value.retryable
    _,calls=run(lambda _:httpx.Response(200,json=reply(upstream)),invoke)
    assert len(calls)==1


@pytest.mark.parametrize('status',[422,429,503])
def test_transport_does_not_retry(status):
    async def invoke(a):
        with pytest.raises(LiveProviderError) as err:
            await a(role(),{})
        assert err.value.sent and not err.value.retryable
        assert err.value.confirmed_error is (status==422)
        assert err.value.diagnostic == {'http_status': status}
    _,calls=run(lambda _:httpx.Response(status,json={'error':'temporary or ceiling'}),invoke)
    assert len(calls)==1


@pytest.mark.parametrize(('handler', 'error_type'), [
    (lambda _: httpx.Response(200, text='unreadable private fixture'), 'invalid_json'),
    (lambda _: httpx.Response(200, json={'model': 'sample-a'}), 'invalid_response'),
])
def test_invalid_gateway_response_diagnostic(handler, error_type):
    async def invoke(a):
        with pytest.raises(LiveProviderError, match='live_provider_outcome_unknown') as err:
            await a(role(), {})
        assert err.value.diagnostic == {'error_type': error_type}
    _, calls = run(handler, invoke)
    assert len(calls) == 1


@pytest.mark.parametrize('error_class', [httpx.ConnectError, httpx.ReadTimeout])
def test_transport_diagnostic_does_not_export_exception_text(error_class):
    def handler(req):
        raise error_class('mock-only credential in raw exception', request=req)

    async def invoke(a):
        with pytest.raises(LiveProviderError, match='live_provider_outcome_unknown') as err:
            await a(role(), {})
        assert err.value.diagnostic == {'error_type': error_class.__name__}
        assert 'mock-only' not in str(err.value)
    _, calls = run(handler, invoke)
    assert len(calls) == 1


def test_bad_configuration_and_missing_usage():
    with pytest.raises(LiveProviderError,match='live_credential_missing'):
        LiveModelAdapter(setting(key=''),allowed_models=['sample-a'])
    with pytest.raises(LiveProviderError,match='live_endpoint_not_allowlisted'):
        LiveModelAdapter(setting(url='https://api.claudehub.fun.example/v1'),allowed_models=['sample-a'])
    async def invoke(a):
        for config in (role('unapproved'),role(provider='other'),role(retries=1)):
            with pytest.raises(LiveProviderError) as err:
                await a(config,{})
            assert not err.value.sent
        return await a(role(),{})
    result,calls=run(lambda _:httpx.Response(200,json=reply(usage={'prompt_tokens':4})),invoke)
    assert result['tokens'] is None and len(calls)==1


def test_opt_in_transport_still_makes_one_request_per_reconciled_attempt():
    calls=[]
    def mock(req):
        calls.append(req)
        return httpx.Response(200,json=reply())
    async def invoke():
        async with httpx.AsyncClient(base_url=GATEWAY,transport=httpx.MockTransport(mock)) as client:
            adapter=LiveModelAdapter(setting(),allowed_models=['sample-a'],client=client,
                                     allow_reconciled_attempts=True)
            return await adapter(role(retries=2),{'repair':{'previous_error':'operator_confirmed_no_result','attempt':2}})
    assert asyncio.run(invoke())['model']=='sample-a'
    assert len(calls)==1
