"""Private per-attempt transport evidence; no request payloads or raw errors."""
from __future__ import annotations

import asyncio
import re
from contextvars import ContextVar
from time import monotonic

import httpx

attempts: ContextVar[list[dict] | None] = ContextVar('whiteboard_provider_attempts', default=None)
_ID_HEADERS = ('x-request-id', 'request-id', 'x-upstream-request-id', 'x-provider-request-id', 'cf-ray')
_EXPLICIT_CODES = {
    'model_unavailable': 'model_unavailable_reported',
    'model_not_available': 'model_unavailable_reported',
    'model_not_found': 'model_not_found_reported',
    'upstream_timeout': 'upstream_timeout_reported',
    'gateway_timeout': 'upstream_timeout_reported',
}
_TRANSPORT = (
    (httpx.PoolTimeout, 'client_pool_timeout'),
    (httpx.ConnectTimeout, 'client_connect_timeout'),
    (httpx.ConnectError, 'client_connect_error'),
    (httpx.ReadTimeout, 'client_read_timeout'),
    (httpx.WriteTimeout, 'client_write_timeout'),
    (httpx.TransportError, 'client_transport_error'),
    (asyncio.CancelledError, 'client_cancelled'),
)
_MAX_ATTEMPTS = 24


def _safe_id(value):
    # Treat a correlation ID as opaque. Never keep strings of free-form text,
    # URLs, JWTs, or values with common API credential prefixes.
    if (isinstance(value, str) and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{5,127}', value)
            and not value.lower().startswith(('sk-', 'sk_', 'bearer', 'ghp_', 'github_pat_', 'akia'))):
        return value
    return None


def _response_evidence(response):
    status = response.status_code
    reason = {502: 'bad_gateway_cause_unknown', 503: 'service_unavailable_cause_unknown',
              504: 'gateway_timeout_reported'}.get(status, 'http_error' if status >= 400 else 'response_received')
    ids = {name: value for name in _ID_HEADERS if (value := _safe_id(response.headers.get(name)))}
    evidence = {'http_status': status, 'reason': reason, 'response_ids': ids}
    if status < 400:
        # Only numeric usage from structured responses; image/audio payloads
        # and arbitrary provider text never enter the trace.
        if len(response.content) <= 1_000_000 and 'json' in response.headers.get('content-type',''):
            try:
                body = response.json()
                usage = body.get('usage',{})
                # Speechify's documented response field is a billed count,
                # not an estimate from private narration. The existing JSON
                # size bound above remains unchanged.
                count = body.get('billable_characters_count')
                if type(count) is int and 0 <= count <= 2000:
                    try:
                        url = response.request.url
                        if url.host == 'api.speechify.ai' and url.path.rstrip('/') == '/v1/audio/speech':
                            evidence['billable_characters_count'] = count
                    except RuntimeError:
                        pass
                if isinstance(usage,dict):
                    nums = [usage.get('prompt_tokens'),usage.get('completion_tokens')]
                    # Retain only numeric provider totals by direction, so a
                    # completed vision review can be priced from the actual
                    # model's catalogue tariffs without guessing token mix.
                    for field, number in zip(('prompt_tokens', 'completion_tokens'), nums):
                        if type(number) is int and number >= 0:
                            evidence[field] = number
                    total = usage.get('total_tokens')
                    if type(total) is not int and all(type(n) is int and n >= 0 for n in nums):
                        total = sum(nums)
                    if type(total) is int and total >= 0:
                        evidence['total_tokens']=total
            except (ValueError,TypeError,AttributeError,RecursionError,RuntimeError):
                pass
        return evidence
    if len(response.content) > 16_384:
        return evidence
    try:
        body = response.json()
    except (ValueError, RecursionError):
        return evidence
    if isinstance(body, dict):
        error = body.get('error')
        for field in (error, body):
            if isinstance(field, dict):
                for key in ('code', 'type'):
                    code = field.get(key)
                    if isinstance(code, str) and code in _EXPLICIT_CODES:
                        evidence.update(reason=_EXPLICIT_CODES[code], provider_code=code)
                        break
                else:
                    continue
                break
        if request_id := _safe_id(body.get('request_id')):
            ids['body.request_id'] = request_id
    return evidence


async def traced_post(client, endpoint, **kwargs):
    """Observe actual POSTs, including fallback calls hidden inside an adapter."""
    events = attempts.get()
    if events is None:
        return await client.post(endpoint, **kwargs)
    started = monotonic()
    payload = kwargs.get('json')
    model = payload.get('model') if isinstance(payload, dict) else None
    model_evidence = (
        {'requested_model': model} if isinstance(model, str)
        and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_./:-]{0,127}', model) else {}
    )

    def record(values):
        event = {'kind': 'whiteboard_provider_attempt', 'attempt': 1 + (events[-1]['attempt'] if events else 0),
                 'elapsed_ms': round((monotonic() - started) * 1000), **model_evidence, **values}
        # Preserve early evidence and the last attempts even on a long fallback chain.
        if len(events) >= _MAX_ATTEMPTS:
            del events[_MAX_ATTEMPTS // 2]
        events.append(event)

    try:
        response = await client.post(endpoint, **kwargs)
    except (httpx.HTTPError, asyncio.CancelledError) as exc:
        reason = next((name for cls, name in _TRANSPORT if isinstance(exc, cls)), 'client_http_error')
        record({'reason': reason})
        raise
    record(_response_evidence(response))
    return response
