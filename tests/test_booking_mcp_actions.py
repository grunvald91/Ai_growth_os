"""Structured MCP approvals use the existing persisted dispatcher card."""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import time
from unittest.mock import AsyncMock
from uuid import uuid4

import jwt
import pytest

from app.api import admin_schedule_dispatch as api
from app.core.config import Settings
from app.dispatcher import booking_mcp_actions as actions, booking_mcp_client as transport, service
from app.models.domain import Product
from app.sso.models import StudioBusinessLink
from app.sso import access

READ_KEY="r"*40
APPROVAL_KEY="a"*40


async def context(db,monkeypatch):
    product=Product(name="MCP salon",slug="mcp-salon-"+uuid4().hex)
    db.add(product);db.flush()
    db.add(StudioBusinessLink(product_id=product.id,servgo_business_id=17))
    db.commit()
    cfg=Settings(_env_file=None,servgo_booking_read_transport="mcp",
                 servgo_booking_mcp_prepare_enabled=True,
                 servgo_booking_mcp_signing_key=READ_KEY,
                 servgo_booking_mcp_approval_key=APPROVAL_KEY)
    monkeypatch.setattr(access,"servgo_role",lambda *a,**k:"administrator")
    body=api.Surface(user_id=7,business_id=17,session_id=uuid4())
    return await api.context(db,cfg,body),body


def make_case(capability):
    day=(datetime.now(ZoneInfo("Europe/Moscow")).date()+timedelta(days=2)).isoformat()
    base={"business_id":17,"timezone":"Europe/Moscow","expires_at":int(time.time())+600,
          "operation_ref":"sealed_test_ref"}
    visit={"booking_id":9,"client_name":"Марина","service_id":4,"service_name":"Стрижка",
           "resource_id":5,"resource_name":"Алексей","day":day,"time":"12:00",
           "duration_minutes":60,"status":"confirmed","version":1}
    if capability=="create_booking":
        selection={"contact_key":"m:3","service_id":4,"resource_id":5,"day":day,"time":"12:00"}
        preview={**base,**selection,"business_name":"Салон","client_name":"Марина","phone_hint":"•••• 1234",
                 "service_name":"Стрижка","resource_name":"Алексей","duration_minutes":60,"price":1500}
    elif capability=="move_booking":
        selection={"booking_id":9,"resource_id":6,"day":day,"time":"14:00"}
        preview={**base,"old":visit,"new":{**selection,"resource_name":"Иван"}}
    elif capability=="cancel_booking":
        selection={"booking_id":9}
        preview={**base,"old":visit,"new_status":"cancelled"}
    else:
        selection={"booking_id":9,"service_id":8}
        preview={**base,"old":{**visit,"price":1500,"estimated_price":1500},
                 "new":{**selection,"service_name":"Массаж","duration_minutes":30,"price":900}}
    return selection,preview


async def prepare(db,ctx,capability,selection):
    response=await service.handle_message(db,ctx,None,text="",client_key=uuid4().hex,
        chip={"label":"Подготовить","capability":capability,"params":{k:str(v) for k,v in selection.items()}})
    return next(b for b in response["messages"][-1]["blocks"] if b["type"]=="confirm")


@pytest.mark.asyncio
@pytest.mark.parametrize("capability",list(actions.OPERATIONS))
async def test_mcp_prepare_confirm_and_receipt(db,monkeypatch,capability):
    ctx,body=await context(db,monkeypatch)
    selection,preview=make_case(capability)
    operation,_,_,flag=actions.OPERATIONS[capability]
    tool=AsyncMock(return_value=(200,preview))
    monkeypatch.setattr(transport,"prepare_tool",tool)
    receipt={"business_id":17,"request_id":"a"*32,"booking_id":9,flag:True}
    approval=AsyncMock(return_value=(200,receipt))
    monkeypatch.setattr(actions,"_approval_http",approval)
    card=await prepare(db,ctx,capability,selection)
    assert card["booking_preview"]==preview and card["booking_operation"]==operation
    assert tool.await_args.args[1:]==(7,17,operation,selection)
    approval.assert_not_awaited()
    cid=card["confirmation_id"]
    for kwargs in ({"via":"voice","revision":0,"booking_display":preview},
                   {"revision":0},{"revision":1,"booking_display":preview},
                   {"revision":0,"booking_display":{**preview,"operation_ref":"altered"}}):
        with pytest.raises(PermissionError):
            await service.confirm(db,ctx,cid,accept=True,**kwargs)
        db.rollback()
    waiting=await service.recover_mcp_booking(db,ctx,cid)
    assert waiting["recovery_state"]=="not_accepted" and not waiting["ok"]
    approval.assert_not_awaited()
    other=await api.context(db,ctx.settings,body.model_copy(update={"session_id":uuid4()}))
    with pytest.raises(LookupError):
        await service.recover_mcp_booking(db,other,cid)
    response=await service.confirm(db,ctx,cid,accept=True,revision=0,booking_display=preview)
    assert response["booking_receipt"]==receipt
    assert approval.await_args.args[1:]==((7,17),preview,"confirm")
    replay=await service.confirm(db,ctx,cid,accept=True,revision=0,booking_display=preview)
    assert replay["replayed"] and approval.await_count==1
    recovered=await service.recover_mcp_booking(db,ctx,cid)
    assert recovered["booking_receipt"]==receipt and recovered["ok"]
    assert approval.await_args.args[1:]==((7,17),preview,"result")


@pytest.mark.asyncio
async def test_superseded_preview_cannot_be_confirmed(db,monkeypatch):
    ctx,_=await context(db,monkeypatch)
    selection,preview=make_case("create_booking")
    tool=AsyncMock(side_effect=[(200,preview),(200,{**preview,"operation_ref":"new_ref"})])
    monkeypatch.setattr(transport,"prepare_tool",tool)
    approval=AsyncMock()
    monkeypatch.setattr(actions,"_approval_http",approval)
    old=await prepare(db,ctx,"create_booking",selection)
    await prepare(db,ctx,"create_booking",selection)
    with pytest.raises(PermissionError):
        await service.confirm(db,ctx,old["confirmation_id"],accept=True,revision=0,booking_display=preview)
    approval.assert_not_awaited()


@pytest.mark.asyncio
async def test_abandon_unaccepted_card_blocks_delayed_approval(db,monkeypatch):
    ctx,_=await context(db,monkeypatch)
    selection,preview=make_case("create_booking")
    monkeypatch.setattr(transport,"prepare_tool",AsyncMock(return_value=(200,preview)))
    approval=AsyncMock()
    monkeypatch.setattr(actions,"_approval_http",approval)
    card=await prepare(db,ctx,"create_booking",selection)
    cid=card["confirmation_id"]
    waiting=await service.recover_mcp_booking(db,ctx,cid)
    assert waiting["recovery_state"]=="not_accepted"
    cancelled=await service.recover_mcp_booking(db,ctx,cid,abandon=True)
    assert cancelled["recovery_state"]=="declined" and not cancelled["ok"]
    delayed=await service.confirm(db,ctx,cid,accept=True,revision=0,booking_display=preview)
    assert delayed["replayed"]
    assert (await service.recover_mcp_booking(db,ctx,cid))["recovery_state"]=="declined"
    approval.assert_not_awaited()


@pytest.mark.asyncio
async def test_abandon_never_cancels_accepted_booking(db,monkeypatch):
    ctx,_=await context(db,monkeypatch)
    selection,preview=make_case("create_booking")
    monkeypatch.setattr(transport,"prepare_tool",AsyncMock(return_value=(200,preview)))
    approval=AsyncMock(return_value=(503,None))
    monkeypatch.setattr(actions,"_approval_http",approval)
    card=await prepare(db,ctx,"create_booking",selection)
    cid=card["confirmation_id"]
    await service.confirm(db,ctx,cid,accept=True,revision=0,booking_display=preview)
    result=await service.recover_mcp_booking(db,ctx,cid,abandon=True)
    assert result["recovery_state"]=="unknown"
    assert [call.args[-1] for call in approval.await_args_list]==["confirm","result"]


@pytest.mark.asyncio
async def test_new_user_turn_invalidates_older_mcp_approval(db,monkeypatch):
    ctx,_=await context(db,monkeypatch)
    selection,preview=make_case("create_booking")
    monkeypatch.setattr(transport,"prepare_tool",AsyncMock(return_value=(200,preview)))
    approval=AsyncMock()
    monkeypatch.setattr(actions,"_approval_http",approval)
    card=await prepare(db,ctx,"create_booking",selection)
    conversation=service.open_conversation(db,ctx.product.id,ctx.account)
    service._add_committed(db,conversation,role="user",input_mode="voice",
                           text="Измени время",client_key=uuid4().hex)
    with pytest.raises(PermissionError):
        await service.confirm(db,ctx,card["confirmation_id"],accept=True,revision=0,booking_display=preview)
    approval.assert_not_awaited()


def test_approval_token_attests_original_display_and_exact_scope():
    cfg=Settings(_env_file=None,servgo_booking_mcp_signing_key=READ_KEY,
                 servgo_booking_mcp_approval_key=APPROVAL_KEY)
    _,preview=make_case("create_booking")
    token=actions._approval_token(cfg,(7,17),preview,"confirm")
    claims=jwt.decode(token,APPROVAL_KEY,algorithms=["HS256"],audience="servgo-booking-approval",issuer=transport.ISSUER)
    assert claims["sub"]=="7" and claims["biz"]==17 and claims["action"]=="confirm"
    assert claims["display"]==actions._digest({k:v for k,v in preview.items() if k!="operation_ref"})
    result=jwt.decode(actions._approval_token(cfg,(7,17),preview,"result"),APPROVAL_KEY,
                      algorithms=["HS256"],audience="servgo-booking-approval",issuer=transport.ISSUER)
    assert result["action"]=="result" and "display" not in result
    assert result["ref"]==claims["ref"]
    with pytest.raises(ValueError):
        actions._approval_token(cfg.model_copy(update={"servgo_booking_mcp_approval_key":cfg.servgo_booking_mcp_signing_key}),
                               (7,17),preview,"confirm")
