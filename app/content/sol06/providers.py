"""Strict opt-in adapter over ServGo's existing privacy and gateway mechanisms."""
from __future__ import annotations

import json
import re
from urllib.parse import urlsplit

import httpx

from app.content.whiteboard.runtime import ReadinessError, SingleCallStoryboardLLM
from app.llm.schemas import LLMMessage, LLMRequest
from app.llm.service import LLMService
from app.privacy import PrivacyGateway

GATEWAY='https://api.claudehub.fun/v1'
PROVIDER='claudehub'
MODEL=re.compile(r'[A-Za-z0-9][A-Za-z0-9_.:/-]{0,119}\Z')
HTTPX_ERROR_TYPES = (
    httpx.ConnectTimeout, httpx.ReadTimeout, httpx.WriteTimeout, httpx.PoolTimeout,
    httpx.ConnectError, httpx.ReadError, httpx.WriteError, httpx.ProxyError,
    httpx.ProtocolError, httpx.DecodingError, httpx.TimeoutException, httpx.HTTPError,
)
DIAGNOSTIC_ERROR_TYPES = frozenset(cls.__name__ for cls in HTTPX_ERROR_TYPES) | {
    'invalid_json', 'invalid_response',
}


def safe_provider_diagnostic(value):
    """Keep only an HTTP status or an allowlisted failure type."""
    if not isinstance(value, dict):
        return {}
    status = value.get('http_status')
    if type(status) is int and 100 <= status <= 599:
        return {'http_status': status}
    error_type = value.get('error_type')
    if isinstance(error_type, str) and error_type in DIAGNOSTIC_ERROR_TYPES:
        return {'error_type': error_type}
    return {}


class LiveProviderError(RuntimeError):
    retryable=False
    def __init__(self,code,*,sent,confirmed_error=False,http_status=None,error_type=None):
        super().__init__(code)
        self.code,self.sent=code,sent
        self.confirmed_error=confirmed_error
        self.diagnostic = safe_provider_diagnostic({'http_status': http_status, 'error_type': error_type})


def valid_model(value):
    return isinstance(value,str) and MODEL.fullmatch(value) and not value.lower().startswith(('sk-','sk_','ghp_','github_pat_'))


def trusted(url):
    try:
        p=urlsplit(url)
        return (p.scheme=='https' and p.hostname=='api.claudehub.fun' and p.port in (None,443)
                and p.path.rstrip('/')=='/v1' and not (p.username or p.password or p.query or p.fragment))
    except (ValueError,TypeError):
        return False


class LiveModelAdapter:
    def __init__(self,settings,*,allowed_models,max_output_tokens=512,client=None,
                 allow_reconciled_attempts=False):
        models=tuple(allowed_models) if not isinstance(allowed_models,str) else ()
        if not 1<=len(models)<=16 or not all(valid_model(x) for x in models) or len(set(models))!=len(models):
            raise LiveProviderError('live_models_not_explicitly_configured',sent=False)
        if type(max_output_tokens) is not int or not 32<=max_output_tokens<=2048:
            raise LiveProviderError('live_output_cap_invalid',sent=False)
        k=getattr(settings,'xai_api_key',None)
        if not isinstance(k,str) or not k.strip():
            raise LiveProviderError('live_credential_missing',sent=False)
        if not trusted(getattr(settings,'xai_base_url',None)) or (client is not None and not trusted(str(client.base_url))):
            raise LiveProviderError('live_endpoint_not_allowlisted',sent=False)
        self.allow_reconciled_attempts=allow_reconciled_attempts is True
        self.models=frozenset(models)
        self.ceiling=max_output_tokens
        self.service=LLMService(privacy_gateway=PrivacyGateway(allowed_context_fields=set()),
            provider=SingleCallStoryboardLLM(settings,client=client,allow_fallback=False,
                                              allow_ceiling_retry=False,strict_one_call=True))

    async def __call__(self,role,payload):
        if role.provider!=PROVIDER or role.model not in self.models:
            raise LiveProviderError('live_role_model_not_allowlisted',sent=False)
        if role.retries!=0 and not self.allow_reconciled_attempts:
            raise LiveProviderError('live_retries_must_be_disabled',sent=False)
        if type(payload) is not dict:
            raise LiveProviderError('live_payload_not_an_object',sent=False)
        try:
            body=json.dumps(payload,ensure_ascii=False,allow_nan=False,sort_keys=True,separators=(',',':'))
        except (ValueError,TypeError,RecursionError):
            raise LiveProviderError('live_payload_not_finite_json',sent=False) from None
        if not body or len(body.encode())>48_000 or not 1<=len(role.instruction)<=12_000:
            raise LiveProviderError('live_payload_exceeds_limit',sent=False)
        request=LLMRequest(model=role.model,max_tokens=self.ceiling,system_prompt=role.instruction,
                           messages=[LLMMessage(role='user',content=body)],
                           response_schema=getattr(role,'response_schema',None))
        try:
            reply=await self.service.generate(request,review_enabled=False)
        except ReadinessError as e:
            safe={'strict_model_identity_unconfirmed','strict_completion_not_final','storyboard_empty'}
            raise LiveProviderError(str(e) if str(e) in safe else 'live_provider_rejected',
                                    sent=True,confirmed_error=str(e) in safe) from None
        except httpx.HTTPStatusError as e:
            rejected=e.response.status_code in {400,401,403,404,405,413,415,422}
            raise LiveProviderError('live_provider_rejected' if rejected else 'live_provider_outcome_unknown',
                                    sent=True,confirmed_error=rejected,http_status=e.response.status_code) from None
        except httpx.HTTPError as e:
            error_type = next(cls.__name__ for cls in HTTPX_ERROR_TYPES if isinstance(e, cls))
            raise LiveProviderError('live_provider_outcome_unknown',sent=True,error_type=error_type) from None
        except (ValueError,TypeError,AttributeError,KeyError,IndexError,RecursionError) as e:
            error_type = 'invalid_json' if isinstance(e, json.JSONDecodeError) else 'invalid_response'
            raise LiveProviderError('live_provider_outcome_unknown',sent=True,error_type=error_type) from None
        if reply.model!=role.model or reply.tool_calls:
            raise LiveProviderError('strict_model_identity_unconfirmed',sent=True,confirmed_error=True)
        if not 1<=len(reply.content.encode())<=12_000:
            raise LiveProviderError('live_reply_exceeds_limit',sent=True,confirmed_error=True)
        return {'output':reply.content,'model':reply.model,'provider':PROVIDER,
                'tokens':reply.usage.model_dump() if reply.usage is not None else None}
