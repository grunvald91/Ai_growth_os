import time
import httpx
import pytest

from app.core.config import Settings
from app.dispatcher import service, booking_confirm
from app.dispatcher.outcome import Context
from app.models.domain import Product
from app.sso import access
from app.sso.models import StudioBusinessLink


@pytest.mark.asyncio
async def test_booking_confirmation_and_recovery(db,monkeypatch):
    p=Product(name="Salon",slug="salon-confirm")
    db.add(p)
    db.flush()
    db.add(StudioBusinessLink(product_id=p.id,servgo_business_id=17))
    db.commit()
    ctx=Context(db=db,product=p,account="servgo:7",studio_role="administrator",
                settings=Settings(_env_file=None,servgo_internal_key="k"*40))
    selection={"contact_key":"u:3","service_id":4,"resource_id":5,"day":"2026-12-01","time":"12:00"}
    calls=[]
    receipt={}
    def handler(req):
        calls.append(req)
        q=req.url.params
        assert q["user_id"]=="7" and q["business_id"]=="17"
        if req.url.path.endswith("/booking-preview"):
            import json
            assert json.loads(req.content)==selection
            return httpx.Response(200,json={**selection,"business_id":17,"business_name":"Salon",
                "client_name":"Анна","phone_hint":"•••• 1234","service_name":"Стрижка",
                "resource_name":"Мария","duration_minutes":60,"price":1500,
                "timezone":"Europe/Moscow","fingerprint":"a"*64,"expires_at":int(time.time())+600,"phone":"PRIVATE"})
        if req.url.path.endswith("/booking-confirm"):
            import json
            data=json.loads(req.content)
            assert data["fingerprint"]=="a"*64
            assert data["expires_at"]>int(time.time())
            receipt.update(business_id=17,request_id=data["request_id"],booking_id=8,created=True)
            raise httpx.ReadTimeout("lost response",request=req)
        assert req.method=="GET" and q["request_id"]==receipt["request_id"]
        return httpx.Response(200,json=receipt)
    monkeypatch.setattr(access,"_transport",httpx.MockTransport(handler))
    outcome,card,_=await service.act(ctx,"create_booking",selection)
    assert outcome.ok and card and not card.paid
    assert len(calls)==1 and "PRIVATE" not in str(card)
    assert not (await booking_confirm.confirm_booking(ctx,card.params,"voice")).ok
    assert len(calls)==1
    result=await booking_confirm.confirm_booking(ctx,card.params,"button")
    assert not result.ok and len(calls)==2
    chip=result.blocks[0]["items"][0]
    recovered,_,_=await service.act(ctx,chip["capability"],chip["params"])
    assert recovered.ok and "№8" in recovered.text and len(calls)==3
    ctx.studio_role="viewer"
    assert not (await booking_confirm.confirm_booking(ctx,card.params,"button")).ok
    assert len(calls)==3


def test_linked_operator_booking_scope_uses_verified_servgo_actor(db):
    p=Product(name="Salon",slug="booking-linked-operator")
    db.add(p)
    db.flush()
    db.add(StudioBusinessLink(product_id=p.id,servgo_business_id=17))
    db.commit()
    ctx=Context(db=db,product=p,account="verified-operator",studio_role="administrator",
                servgo_user_id=7,settings=Settings(_env_file=None,servgo_internal_key="k"*40))
    assert booking_confirm._scope(ctx)==(7,17)
    ctx.studio_role="viewer"
    assert booking_confirm._scope(ctx) is None
    ctx.studio_role="administrator"
    ctx.servgo_user_id=None
    assert booking_confirm._scope(ctx) is None
