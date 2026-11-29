import time
import httpx
import pytest

from app.core.config import Settings
from app.dispatcher import service, booking_service
from app.dispatcher.outcome import Context
from app.models.domain import Product
from app.sso import access
from app.sso.models import StudioBusinessLink


@pytest.mark.asyncio
async def test_service_exact_confirmation_and_recovery(db,monkeypatch):
    p=Product(name="Salon",slug="salon-service-change")
    db.add(p)
    db.flush()
    db.add(StudioBusinessLink(product_id=p.id,servgo_business_id=17))
    db.commit()
    ctx=Context(db=db,product=p,account="servgo:7",studio_role="administrator",
                settings=Settings(_env_file=None,servgo_internal_key="k"*40))
    choice={"booking_id":8,"service_id":9}
    old={"booking_id":8,"client_name":"Анна","service_id":4,"service_name":"Стрижка",
         "resource_id":5,"resource_name":"Мария","day":"2026-12-01","time":"10:00",
         "duration_minutes":60,"price":1500,"status":"confirmed","version":1,"phone":"PRIVATE"}
    calls=[]
    receipt={}
    def handler(req):
        calls.append(req)
        q=req.url.params
        assert q["user_id"]=="7" and q["business_id"]=="17"
        if req.url.path.endswith("/booking-move-list"):
            return httpx.Response(200,json={"business_id":17,"bookings":[old],"has_more":False})
        if req.url.path.endswith("/booking-service-preview"):
            import json
            assert json.loads(req.content)==choice
            return httpx.Response(200,json={"business_id":17,"old":old,"new":{**choice,"service_name":"Укладка","duration_minutes":90,"price":2000},
                "timezone":"Europe/Moscow","fingerprint":"a"*64,"expires_at":int(time.time())+600})
        if req.url.path.endswith("/booking-service-confirm"):
            import json
            data=json.loads(req.content)
            assert data["booking_id"]==8 and data["service_id"]==9 and data["fingerprint"]=="a"*64
            receipt.update(business_id=17,request_id=data["request_id"],booking_id=8,service_changed=True)
            raise httpx.ReadTimeout("lost",request=req)
        assert req.method=="GET" and q["request_id"]==receipt["request_id"]
        return httpx.Response(200,json=receipt)
    monkeypatch.setattr(access,"_transport",httpx.MockTransport(handler))
    selected,card,_=await service.act(ctx,"list_booking_moves",{"booking_id":8})
    assert selected.ok and card is None and "PRIVATE" not in str(selected.blocks)
    outcome,card,_=await service.act(ctx,"change_booking_service",choice)
    assert outcome.ok and card and not card.paid
    assert "PRIVATE" not in str(card)
    assert "1500" in str(card) and "2000" in str(card) and "90 мин" in str(card)
    assert not (await booking_service.confirm_service(ctx,card.params,"voice")).ok
    assert len(calls)==2
    result=await booking_service.confirm_service(ctx,card.params,"button")
    assert not result.ok and len(calls)==3
    chip=result.blocks[0]["items"][0]
    recovered,_,_=await service.act(ctx,chip["capability"],chip["params"])
    assert recovered.ok and "№8" in recovered.text and len(calls)==4
    ctx.studio_role="viewer"
    assert not (await booking_service.confirm_service(ctx,card.params,"button")).ok
    assert len(calls)==4
