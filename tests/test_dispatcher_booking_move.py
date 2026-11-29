import time
import httpx
import pytest

from app.core.config import Settings
from app.dispatcher import service, booking_move
from app.dispatcher.outcome import Context
from app.models.domain import Product
from app.sso import access
from app.sso.models import StudioBusinessLink


@pytest.mark.asyncio
async def test_move_exact_confirmation_and_recovery(db,monkeypatch):
    p=Product(name="Salon",slug="salon-move")
    db.add(p)
    db.flush()
    db.add(StudioBusinessLink(product_id=p.id,servgo_business_id=17))
    db.commit()
    ctx=Context(db=db,product=p,account="servgo:7",studio_role="administrator",
                settings=Settings(_env_file=None,servgo_internal_key="k"*40))
    choice={"booking_id":8,"resource_id":5,"day":"2026-12-02","time":"13:00"}
    old={"booking_id":8,"client_name":"Анна","service_id":4,"service_name":"Стрижка",
         "resource_id":5,"resource_name":"Мария","day":"2026-12-01","time":"10:00",
         "duration_minutes":60,"status":"confirmed","version":1,"phone":"PRIVATE"}
    calls=[]
    receipt={}
    def handler(req):
        calls.append(req)
        q=req.url.params
        assert q["user_id"]=="7" and q["business_id"]=="17"
        if req.url.path.endswith("/booking-move-list"):
            return httpx.Response(200,json={"business_id":17,"bookings":[old],"has_more":False})
        if req.url.path.endswith("/booking-move-preview"):
            import json
            assert json.loads(req.content)==choice
            return httpx.Response(200,json={"business_id":17,"old":old,"new":{**choice,"resource_name":"Мария"},
                "timezone":"Europe/Moscow","fingerprint":"a"*64,"expires_at":int(time.time())+600})
        if req.url.path.endswith("/booking-move-confirm"):
            import json
            data=json.loads(req.content)
            assert data["booking_id"]==8 and data["fingerprint"]=="a"*64
            receipt.update(business_id=17,request_id=data["request_id"],booking_id=8,moved=True)
            raise httpx.ReadTimeout("lost",request=req)
        assert req.method=="GET" and q["request_id"]==receipt["request_id"]
        return httpx.Response(200,json=receipt)
    monkeypatch.setattr(access,"_transport",httpx.MockTransport(handler))
    listed,card,_=await service.act(ctx,"list_booking_moves",{})
    assert listed.ok and card is None and "PRIVATE" not in str(listed.blocks)
    assert listed.blocks[1]["items"][0]["params"]=={"booking_id":"8"}
    outcome,card,_=await service.act(ctx,"move_booking",choice)
    assert outcome.ok and card and not card.paid
    assert "PRIVATE" not in str(card)
    assert not (await booking_move.confirm_move(ctx,card.params,"voice")).ok
    assert len(calls)==2
    result=await booking_move.confirm_move(ctx,card.params,"button")
    assert not result.ok and len(calls)==3
    chip=result.blocks[0]["items"][0]
    recovered,_,_=await service.act(ctx,chip["capability"],chip["params"])
    assert recovered.ok and "№8" in recovered.text and len(calls)==4
    ctx.studio_role="viewer"
    assert not (await booking_move.confirm_move(ctx,card.params,"button")).ok
    assert len(calls)==4


@pytest.mark.asyncio
async def test_booking_move_review_rejects_mismatched_filters_and_malformed_preview(db,monkeypatch):
    from pydantic import ValidationError
    from app.dispatcher.registry import ListBookingMovesParams
    with pytest.raises(ValidationError):
        ListBookingMovesParams(booking_id=8,day="2026-12-01")
    p=Product(name="Salon",slug="salon-move-review")
    db.add(p)
    db.flush()
    db.add(StudioBusinessLink(product_id=p.id,servgo_business_id=17))
    db.commit()
    ctx=Context(db=db,product=p,account="servgo:7",studio_role="administrator",
                settings=Settings(_env_file=None,servgo_internal_key="k"*40))
    old={"booking_id":8,"client_name":"Анна","service_id":4,"service_name":"Стрижка",
         "resource_id":5,"resource_name":"Мария","day":"2026-12-01","time":"10:00",
         "duration_minutes":60,"status":"confirmed","version":1}
    def handler(req):
        if req.url.path.endswith("/booking-move-list"):
            return httpx.Response(200,json={"business_id":17,"bookings":[old],"has_more":False})
        return httpx.Response(200,json={"business_id":17,"old":old,"new":[],
            "timezone":"Europe/Moscow","fingerprint":"a"*64,"expires_at":int(time.time())+600})
    monkeypatch.setattr(access,"_transport",httpx.MockTransport(handler))
    selected,_,_=await service.act(ctx,"list_booking_moves",{"booking_id":8})
    assert selected.ok and "ID 5" in selected.text
    result,card,_=await service.act(ctx,"list_booking_moves",{"day":"2026-12-02"})
    assert not result.ok and card is None
    result,card,_=await service.act(ctx,"move_booking",
        {"booking_id":8,"resource_id":5,"day":"2026-12-02","time":"13:00"})
    assert not result.ok and card is None
