import json
import time
from datetime import datetime,timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest

from app.core.config import Settings
from app.dispatcher import service,booking_edit
from app.dispatcher.decision import DispatcherDecision
from app.dispatcher.outcome import Context
from app.models.domain import Product
from app.sso import access
from app.sso.models import StudioBusinessLink


@pytest.mark.asyncio
async def test_voice_booking_edit_preserves_identity_and_invalidates_old_revision(db,monkeypatch):
    p=Product(name="Salon",slug="booking-edit")
    db.add(p)
    db.flush()
    db.add(StudioBusinessLink(product_id=p.id,servgo_business_id=17))
    db.commit()
    ctx=Context(db=db,product=p,account="servgo:7",studio_role="administrator",
                settings=Settings(_env_file=None,servgo_internal_key="k"*40))
    today=datetime.now(ZoneInfo("Europe/Moscow")).date()
    initial={"contact_key":"u:3","service_id":4,"resource_id":5,
             "day":(today+timedelta(days=2)).isoformat(),"time":"12:00"}
    calls=[]
    def handler(req):
        calls.append(req)
        assert req.url.params["business_id"]=="17" and req.url.params["user_id"]=="7"
        if req.url.path.endswith("/booking-options"):
            assert req.url.params["resource_query"]=="Мария"
            assert req.url.params["service_id"]=="4"
            assert "contact_key" not in req.url.params
            return httpx.Response(200,json={"business_id":17,"today":today.isoformat(),
                "timezone":"Europe/Moscow","day":None,"service_id":4,"services":[],
                "resources":[{"id":9,"name":"Мария"}],"slots":[],
                "prepayment_enabled":False,"business_type":"salon"})
        data=json.loads(req.content)
        if req.url.path.endswith("/booking-preview"):
            assert data["contact_key"]=="u:3" and data["service_id"]==4
            return httpx.Response(200,json={**data,"business_id":17,"business_name":"Salon",
                "client_name":"Анна","phone_hint":"•••• 1234","service_name":"Стрижка",
                "resource_name":"Мария","duration_minutes":60,"price":1500,
                "timezone":"Europe/Moscow","fingerprint":("a" if data==initial else "b")*64,
                "expires_at":int(time.time())+600})
        assert req.url.path.endswith("/booking-confirm")
        assert data["resource_id"]==9 and data["time"]=="15:30"
        assert data["fingerprint"]=="b"*64
        return httpx.Response(200,json={"business_id":17,"request_id":data["request_id"],
                                       "booking_id":8,"created":True})
    monkeypatch.setattr(access,"_transport",httpx.MockTransport(handler))
    result=await service.handle_message(db,ctx,None,text="",client_key="prepare",
        mode="chip",chip={"label":"Подготовить запись","capability":"create_booking","params":initial})
    block=next(b for b in result["messages"][-1]["blocks"] if b["type"]=="confirm")
    cid=block["confirmation_id"]
    conversation=service.open_conversation(db,p.id,ctx.account)
    stored=service.messages(db,conversation)[-1]
    original_request=stored.params["request_id"]
    snapshot=booking_edit.pending_booking_cards(service.messages(db,conversation))
    assert len(snapshot)==1 and "contact_key" not in snapshot[0] and "fingerprint" not in snapshot[0]
    async def decide(*args,**kwargs):
        return DispatcherDecision(intent="edit_card",confidence=1,
            params={"confirmation_id":cid,"revision":"0","resource_query":"Мария",
                    "time":"15:30","relative_day":"tomorrow"}),"test"
    monkeypatch.setattr(service,"ask_model",decide)
    updated=await service.handle_message(db,ctx,object(),text="Лучше завтра в 15:30 к Марии",
                                       client_key="edit",mode="voice")
    edited=next(m for m in updated["messages"] if m["id"]==str(stored.id))
    assert next(b for b in edited["blocks"] if b["type"]=="confirm")["revision"]==1
    db.refresh(stored)
    assert stored.params["request_id"]!=original_request
    assert stored.params["day"]==(today+timedelta(days=1)).isoformat()
    assert stored.params["resource_id"]==9 and stored.params["contact_key"]=="u:3"
    assert len(calls)==3
    with pytest.raises(PermissionError):
        await service.confirm(db,ctx,cid,accept=True,revision=0)
    db.rollback()
    with pytest.raises(PermissionError):
        await service.confirm(db,ctx,cid,accept=True,revision=1,via="voice")
    db.rollback()
    with pytest.raises(ValueError):
        await service.edit_confirmation(db,ctx,booking_edit.EditBooking(confirmation_id=cid,revision=1,
                                     changes={"contact_key":"u:99"}))
    db.rollback()
    replay=await service.handle_message(db,ctx,object(),text="Лучше завтра в 15:30 к Марии",
                                      client_key="edit",mode="voice")
    assert replay["replayed"] and len(calls)==3
    await service.confirm(db,ctx,cid,accept=True,revision=1)
    assert len(calls)==4
