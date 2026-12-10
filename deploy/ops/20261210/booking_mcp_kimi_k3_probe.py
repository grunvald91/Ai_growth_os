"""Read-only live native-tool compatibility check, with redacted diagnostics."""
import asyncio
from datetime import datetime
import json
import re
import time
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo
import httpx

from app.core.config import get_settings
from app.api.dispatcher import get_dispatcher_llm
from app.dispatcher.booking_native_tools import native_tools, native_prompt, native_message, native_decision
from app.llm.schemas import LLMRequest, LLMMessage
from app.llm.router_store import effective_router_settings
from app.llm.model_router import ModelRouter, BudgetExceeded, RoutingError
from app.llm.model_catalog import list_gateway_models, is_text_model
from app.llm.errors import ProviderEmptyResponseError, ProviderMalformedResponseError
from app.llm import xai

ID = re.compile(r"[A-Za-z0-9._:/-]{1,120}")
original_post = httpx.AsyncClient.post
calls = 0
last_http = None
MAX_REQUESTS = 8

async def observed_post(self, url, *args, **kwargs):
    global calls, last_http
    # The diagnostic process sends no user data. Limit actual inference
    # requests including provider retries; never log raw payloads or bodies.
    if str(url).endswith("chat/completions"):
        if calls >= MAX_REQUESTS:
            raise RuntimeError("diagnostic_request_limit")
        calls += 1
        response = await original_post(self, url, *args, **kwargs)
        last_http = response.status_code
        payload = kwargs.get("json", {})
        report = {"http": response.status_code, "max_tokens": payload.get("max_completion_tokens")}
        if response.status_code == 200:
            try:
                choice = response.json()["choices"][0]
                finish = choice.get("finish_reason")
                report["finish"] = finish if finish in ("tool_calls","stop","length","content_filter","function_call") else "other"
                result = choice["message"].get("tool_calls")
                report["tool_count"] = len(result) if isinstance(result, list) else 0
                if isinstance(result,list) and len(result)==1:
                    name = result[0].get("function",{}).get("name")
                    report["tool"] = name if name in {t.name for t in native_tools()} else "unknown"
            except (ValueError, KeyError, TypeError, IndexError, AttributeError):
                report["shape"] = "invalid"
        else:
            report["ceiling_rejected"] = xai.rejects_ceiling(response.status_code, response.text)
        print("provider_response="+json.dumps(report,ensure_ascii=True),flush=True)
        return response
    return await original_post(self, url, *args, **kwargs)

httpx.AsyncClient.post = observed_post
# Allow one ceiling adjustment/retry, not four retries per probe.
xai._RETRY_DELAYS_SECONDS = (0.25,)

def classify(exc):
    if isinstance(exc, httpx.HTTPStatusError):
        return "http_"+str(exc.response.status_code)
    if isinstance(exc, BudgetExceeded): return "budget_rejected"
    if isinstance(exc, RoutingError): return "routing_rejected"
    if isinstance(exc, ProviderEmptyResponseError): return "empty_response"
    if isinstance(exc, ProviderMalformedResponseError):
        msg = str(exc)
        return msg if msg in {"provider_invalid_json","provider_missing_assistant_content","provider_unexpected_tool_calls","provider_invalid_tool_call"} else "malformed_response"
    if isinstance(exc, (TimeoutError,httpx.TimeoutException)): return "timeout"
    if isinstance(exc, httpx.TransportError): return "transport_error"
    # Output exception class only, never raw exception text or response.
    return type(exc).__name__

async def check(s, model, scenario):
    global last_http
    last_http = None
    before = calls
    stage = "build_provider"
    started = time.monotonic()
    report = {"model":model,"scenario":scenario}
    try:
        candidate = s.model_copy(update={"dispatcher_llm_model":model})
        llm = get_dispatcher_llm(candidate)
        if llm is None:
            # get_dispatcher_llm suppresses ValueError; retrieve safe class.
            from app.core.composition import build_dispatcher_provider
            build_dispatcher_provider(candidate)
            raise RuntimeError("provider_not_configured")
        context = {"surface":"admin_schedule",
                   "today":datetime.now(ZoneInfo("Europe/Moscow")).date().isoformat(),
                   "selection":{"selected_date":None,"employee_id":None},
                   "pending_booking_cards":[],"pending_draft":None,"recent_booking_choices":[]}
        text = "Покажи список услуг"
        if scenario=="draft_edit":
            context["pending_draft"]={"client_name":"Тестовый клиент","service_query":"Стрижка","time":"14:00"}
            text="Нет, лучше в 15:30"
        request = LLMRequest(system_prompt=native_prompt(),
            messages=[LLMMessage(role="user",content=native_message(context,text))],
            model=model,max_tokens=900,tools=native_tools(),
            metadata={"team_role":"dispatcher","task_type":"dispatcher","reasoning_effort":"low"})
        stage = "generate"
        reply=await asyncio.wait_for(llm.generate(request),timeout=45)
        stage = "native_decision"
        report["tool_count"]=len(reply.tool_calls)
        report["tool"]=reply.tool_calls[0].name if len(reply.tool_calls)==1 and reply.tool_calls[0].name in {t.name for t in native_tools()} else "none_or_unknown"
        decision=native_decision(reply,context)
        stage = "semantic_check"
        if scenario=="read":
            assert report["tool"]=="booking_options" and decision.intent=="execute" and decision.capability=="find_booking_options" and not decision.params
        else:
            assert report["tool"]=="edit_booking_draft" and decision.intent=="execute" and decision.capability=="prepare_admin_booking_draft"
            assert decision.params.get("time")=="15:30" and decision.params.get("client_name")=="Тестовый клиент" and decision.params.get("service_query")=="Стрижка"
        report["result"]="pass"
        if reply.usage:
            report["input_tokens"]=reply.usage.input_tokens
            report["output_tokens"]=reply.usage.output_tokens
        if reply.estimated_cost_usd is not None:
            report["estimated_cost_usd"]=str(reply.estimated_cost_usd)
    except Exception as exc:
        report["result"]="fail"
        report["stage"]=stage
        report["reason"]=classify(exc)
    report["http"]=last_http
    report["requests"]=calls-before
    report["elapsed_ms"]=round((time.monotonic()-started)*1000)
    print("model_probe="+json.dumps(report,ensure_ascii=True),flush=True)
    return report["result"]=="pass"

async def main():
    s=get_settings()
    assert s.llm_provider=="xai" and s.servgo_booking_read_transport=="mcp"
    assert not s.servgo_booking_mcp_prepare_enabled and not s.servgo_booking_native_tools_enabled
    assert ID.fullmatch(s.dispatcher_llm_model)
    url=urlsplit(s.xai_base_url)
    assert url.scheme=="https" and url.hostname=="api.claudehub.fun" and url.port in (None,443) and url.path.rstrip("/") == "/v1" and not (url.username or url.password or url.query or url.fragment)
    effective=effective_router_settings(s)
    profiles=ModelRouter(profiles_json=effective.model_router_profiles).profiles
    print("active_model="+s.dispatcher_llm_model+";router_enabled="+str(effective.model_router_enabled).lower(),flush=True)
    try:
        remote=set(await list_gateway_models(base_url=s.xai_base_url,api_key=s.xai_api_key))
        print("gateway_catalog=ok",flush=True)
    except Exception as exc:
        remote=None
        print("gateway_catalog=unavailable:"+type(exc).__name__,flush=True)
    # Explicitly compare the requested newer candidate with the verified
    # baseline. Do not silently enable a disabled profile or bypass the
    # owner's price ceiling. Never infer provider IDs from marketing names.
    def is_k3(model):
        return bool(re.fullmatch(r"kimi[-_.]?k?3(?:[-_.][a-z0-9]+)*", model, re.I))
    matching=[p for p in profiles if ID.fullmatch(p.model) and is_k3(p.model)]
    listed=sorted(m for m in (remote or set()) if ID.fullmatch(m) and is_k3(m))
    print("kimi_k3_catalog="+json.dumps({"listed":listed,
        "profiles":[{"model":p.model,"enabled":p.enabled,"tier":p.tier,
                     "input_usd_per_million":str(p.input_usd_per_million) if p.input_usd_per_million is not None else None,
                     "output_usd_per_million":str(p.output_usd_per_million) if p.output_usd_per_million is not None else None}
                    for p in matching]}),flush=True)
    candidates=[p for p in matching if p.enabled and remote is not None and p.model in remote]
    candidates.sort(key=lambda p:(p.model.lower()!="kimi-k3",p.priority,p.model))
    if not candidates:
        print("kimi_k3_comparison=blocked;reason=no_enabled_listed_profile;configuration_changed=false",flush=True)
        return
    chosen=candidates[0].model
    results={}
    for model in (chosen,"kimi-2.7"):
        profile=next((p for p in profiles if p.model==model and p.enabled),None)
        if profile is None or model not in remote:
            results[model]="not_eligible"
            continue
        read=await check(s,model,"read")
        edit=await check(s,model,"draft_edit") if read and calls<MAX_REQUESTS else False
        results[model]="pass" if read and edit else "fail"
    print("kimi_k3_comparison="+json.dumps({"results":results,"requests":calls,
        "configuration_changed":False,"tools_executed":0}),flush=True)
    if results.get(chosen)!="pass": raise SystemExit(1)

if __name__=="__main__":
    try:
        asyncio.run(main())
    except Exception as exc:
        print("diagnostic_failure="+classify(exc),flush=True)
        raise SystemExit(1) from None
