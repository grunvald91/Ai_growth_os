"""Native tool calls exercise the same dispatcher and MCP preparation path."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.dispatcher import booking_native_tools as native, booking_mcp_client as transport, service
from app.llm.schemas import LLMRequest, LLMMessage, LLMResponse, LLMToolCall
from app.llm.xai import XAIProvider
from app.llm.errors import ProviderMalformedResponseError
from uuid import uuid4
from app.api import admin_schedule_dispatch as api
from app.core.config import Settings
from app.models.domain import Product
from app.sso.models import StudioBusinessLink
from app.sso import access


async def context(db, monkeypatch):
    product = Product(name="Native tool salon", slug="native-"+uuid4().hex)
    db.add(product)
    db.flush()
    db.add(StudioBusinessLink(product_id=product.id, servgo_business_id=17))
    db.commit()
    cfg=Settings(_env_file=None, llm_provider="xai", servgo_booking_read_transport="mcp",
                 servgo_booking_mcp_prepare_enabled=True, servgo_booking_native_tools_enabled=True,
                 servgo_booking_mcp_signing_key="r"*40, servgo_booking_mcp_approval_key="a"*40)
    monkeypatch.setattr(access,"servgo_role",lambda *a,**k:"administrator")
    body=api.Surface(user_id=7,business_id=17,session_id=uuid4())
    return await api.context(db,cfg,body),body


def reply(name,arguments,*,stop="tool_calls"):
    return LLMResponse(content="",model="fixture",stop_reason=stop,
        tool_calls=[LLMToolCall(id="call_1",name=name,arguments=json.dumps(arguments))])


def test_native_catalogue_has_no_commit_or_private_contact_tool():
    tools={t.name:t for t in native.native_tools()}
    assert {"booking_options","find_contacts","list_bookings","prepare_admin_booking_draft",
            "prepare_reschedule","prepare_cancellation","prepare_service_change",
            "edit_booking_draft","edit_booking_card","clarify_booking"} <= tools.keys()
    assert not any("confirm" in n or "result" in n or n=="prepare_booking" for n in tools)
    for tool in tools.values():
        assert not {"business_id","user_id","phone","request_id","fingerprint","operation_ref"} & tool.parameters["properties"].keys()
    assert "contact_key" not in tools["prepare_admin_booking_draft"].parameters["properties"]
    assert tools["booking_options"].parameters["additionalProperties"] is False
    assert native.native_decision(reply("booking_options",{"resource_id":5}),{}).params=={"resource_id":"5"}


@pytest.mark.parametrize("name,args",[
    ("confirm_booking",{}),
    ("prepare_booking",{}),
    ("booking_options",{"business_id":17}),
    ("booking_options",{"resource_id":"5"}),
    ("booking_options",{"resource_id":True}),
    ("prepare_admin_booking_draft",{"contact_key":"m:3"}),
    ("edit_booking_draft",{"contact_key":"m:3"}),
    ("prepare_cancellation",{"booking_id":9}),
])
def test_native_rejects_untrusted_calls(name,args):
    with pytest.raises(ValueError):
        native.native_decision(reply(name,args),{})


def test_native_edit_keeps_selected_contact_and_checks_duplicate_args():
    ctx={"pending_draft":{"client_name":"Марина","contact_key":"m:3","time":"12:00"}}
    assert native.native_decision(reply("edit_booking_draft",{"time":"13:00"}),ctx).params=={
        **ctx["pending_draft"],"time":"13:00"}
    d=native.native_decision(reply("prepare_admin_booking_draft",{"client_name":"Ирина"}),ctx)
    assert d.params=={"client_name":"Ирина"}
    malformed=LLMResponse(content="",model="fixture",stop_reason="tool_calls",tool_calls=[
        LLMToolCall(id="call",name="booking_options",arguments='{"resource_id":1,"resource_id":2}')])
    with pytest.raises(ValueError):
        native.native_decision(malformed,ctx)
    with pytest.raises(ValueError):
        native.native_decision(LLMResponse(content='{"intent":"execute"}',model="fixture"),ctx)


@pytest.mark.asyncio
async def test_real_native_provider_wire(monkeypatch):
    captured=[]
    raw={"id":"call_1","type":"function","function":{"name":"booking_options","arguments":"{}"}}
    payload={"model":"fixture","choices":[{"message":{"content":None,"tool_calls":[raw]},"finish_reason":"tool_calls"}],
             "usage":{"prompt_tokens":10,"completion_tokens":8}}
    class Client:
        def __init__(self,**kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self,*args): pass
        async def post(self,path,**kwargs):
            captured.append(kwargs["json"])
            return SimpleNamespace(raise_for_status=lambda:None,json=lambda:payload)
    monkeypatch.setattr("app.llm.xai.httpx.AsyncClient",Client)
    request=LLMRequest(messages=[LLMMessage(role="user",content="Покажи услуги")],tools=native.native_tools())
    provider=XAIProvider(api_key="test-key")
    answer=await provider.generate(request)
    assert answer.tool_calls[0].name=="booking_options" and answer.usage.output_tokens==8
    sent=captured[-1]
    assert sent["tool_choice"]=="auto" and sent["parallel_tool_calls"] is False
    assert "response_format" not in sent
    assert sent["tools"][0]["type"]=="function"
    payload["choices"][0]["message"]["tool_calls"]=[raw,raw]
    with pytest.raises(ProviderMalformedResponseError):
        await provider.generate(request)
    payload["choices"][0]["message"]["tool_calls"]=[{**raw,"function":{"name":"confirm_booking","arguments":"{}"}}]
    with pytest.raises(ProviderMalformedResponseError):
        await provider.generate(request)


@pytest.mark.asyncio
async def test_native_dispatcher_read_uses_mcp_without_json_fallback(db,monkeypatch):
    ctx,_=await context(db,monkeypatch)
    ctx.settings.servgo_booking_native_tools_enabled=True
    monkeypatch.setattr(service,"record_llm_cost",lambda *a,**k:None)
    read=AsyncMock(return_value=(200,{"business_id":17,"today":"2026-12-04","timezone":"Europe/Moscow",
        "day":None,"service_id":None,"services":[{"id":11,"name":"Массаж","duration_minutes":60,"price_estimate":1500}],
        "resources":[],"slots":[],"prepayment_enabled":False,"business_type":"salon"}))
    monkeypatch.setattr(transport,"read_tool",read)
    class Model:
        async def generate(self,request,**kwargs):
            assert request.tools and request.response_schema is None
            return reply("booking_options",{})
    result=await service.handle_message(db,ctx,Model(),text="Покажи услуги",client_key="native-read")
    assert result["messages"][-1]["intent"]=="execute"
    assert read.await_count==1 and read.await_args.args[1:4]==(7,17,"booking_options")
    class Legacy:
        async def generate(self,request,**kwargs):
            assert request.tools and request.response_schema is None
            return LLMResponse(content='{"intent":"execute","capability":"find_booking_options"}',model="fixture")
    before=read.await_count
    await service.handle_message(db,ctx,Legacy(),text="Покажи услуги ещё раз",client_key="native-no-fallback")
    assert read.await_count==before


@pytest.mark.asyncio
async def test_partial_native_draft_from_recognized_voice_and_customer_edit(db, monkeypatch):
    from datetime import datetime, timedelta
    from zoneinfo import ZoneInfo
    ctx, _ = await context(db, monkeypatch)
    monkeypatch.setattr(service, "record_llm_cost", lambda *a, **k: None)
    day = (datetime.now(ZoneInfo("Europe/Moscow")).date() + timedelta(days=1)).isoformat()
    catalogue = {"business_id":17,"today":day,"timezone":"Europe/Moscow",
        "day":None,"service_id":None,"services":[{"id":11,"name":"Замена масла","duration_minutes":30}],
        "resources":[{"id":22,"name":"Илья"}],"slots":[],"prepayment_enabled":False,"business_type":"auto"}
    live = {**catalogue,"day":day,"service_id":11,"slots":[{"resource_id":22,"times":["09:15","09:30"]}]}
    contact = {"business_id":17,"page":1,"has_more":False,"contacts":[
        {"key":"m:3","name":"Александр","phone_hint":"•••• 0001","has_phone":True,"stage":"new"}]}
    read=AsyncMock(side_effect=[(200,catalogue),(200,live),(200,catalogue),(200,contact),(200,live)])
    monkeypatch.setattr(transport,"read_tool",read)
    class Model:
        async def generate(self,request,**kwargs):
            assert request.tools and request.response_schema is None
            assert '"resources": ["Илья"]' in request.messages[-1].content
            assert '"services": ["Замена масла"]' in request.messages[-1].content
            assert '"timezone": "Europe/Moscow"' in request.messages[-1].content
            if "pending_draft" in request.messages[-1].content and request.messages[-1].content.endswith("Александр"):
                return reply("edit_booking_draft",{"client_name":"Александр"})
            assert "Не вызывай два инструмента" in request.system_prompt
            return reply("prepare_admin_booking_draft",{"service_query":"Замена масла","resource_query":"Илья","day":day,"time":"9:15"})
    result=await service.handle_message(db,ctx,Model(),text="Запиши на завтрак Илье, на замену масла, на 9:15.",client_key="native-partial",mode="voice")
    answer=result["messages"][-1]
    draft=next(b for b in answer["blocks"] if b["type"]=="admin_booking_draft")
    assert draft["missing"]==["contact_key"]
    assert draft["params"]=={"service_query":"Замена масла","resource_query":"Илья","day":day,"time":"09:15","service_id":"11","resource_id":"22"}
    assert draft["availability"]=="available"
    assert "Кого записать?" in answer["text"]
    assert not any(b["type"]=="confirm" for b in answer["blocks"])
    assert read.await_count==2
    result=await service.handle_message(db,ctx,Model(),text="Александр",client_key="native-client-edit",mode="voice")
    edited=next(b for b in result["messages"][-1]["blocks"] if b["type"]=="admin_booking_draft")
    assert edited["params"]=={**draft["params"],"client_name":"Александр"}
    assert edited["missing"]==["contact_key"] and edited["contacts"][0]["key"]=="m:3"
    assert read.await_count==5
    assert not any(b["type"]=="confirm" for b in result["messages"][-1]["blocks"])


def test_native_draft_time_normalization_does_not_weaken_other_validation():
    assert native.native_decision(reply("prepare_admin_booking_draft",{"time":"9:15"}),{}).params=={"time":"09:15"}
    assert native.native_decision(reply("edit_booking_draft",{"time":"9:15"}),{"pending_draft":{"service_query":"Замена масла","time":"10:00"}}).params=={"service_query":"Замена масла","time":"09:15"}
    for invalid in ("9:99","25:15","9:5","завтра"):
        with pytest.raises(ValueError):
            native.native_decision(reply("prepare_admin_booking_draft",{"time":invalid}),{})
