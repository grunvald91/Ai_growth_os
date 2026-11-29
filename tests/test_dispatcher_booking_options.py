from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
import pytest

from app.core.config import Settings
from app.dispatcher import service
from app.dispatcher.blocks import clean_blocks
from app.dispatcher.outcome import Context
from app.models.domain import Product
from app.sso import access
from app.sso.models import StudioBusinessLink


@pytest.mark.asyncio
async def test_booking_choices_from_admin_command(db,monkeypatch):
    product=Product(name="Salon",slug="salon")
    db.add(product)
    db.flush()
    db.add(StudioBusinessLink(product_id=product.id,servgo_business_id=17))
    db.commit()
    ctx=Context(db=db,product=product,account="servgo:7",studio_role="administrator",
                settings=Settings(_env_file=None,servgo_internal_key="k"*40))
    today=datetime.now(ZoneInfo("Europe/Moscow")).date()
    tomorrow=(today+timedelta(days=1)).isoformat()
    calls=[]
    def handler(req):
        calls.append(req)
        q=req.url.params
        assert req.method=="GET" and req.url.path.endswith("/internal/studio/booking-options")
        assert q["business_id"]=="17" and q["user_id"]=="7" and q["day"]==tomorrow
        assert "client_phone" not in q
        selected=int(q["service_id"]) if "service_id" in q else None
        return httpx.Response(200,json={"business_id":17,"today":today.isoformat(),"day":tomorrow,
            "timezone":"Europe/Moscow","service_id":selected,"services":[
                {"id":3,"name":"Стрижка","duration_minutes":60,"price_estimate":1500}],
            "resources":[{"id":4,"name":"Мария"}],"slots":[
                {"resource_id":4,"times":["10:00","12:00","14:00"]}] if selected else [],
            "prepayment_enabled":False,"business_type":"salon","client_phone":"PRIVATE"})
    monkeypatch.setattr(access,"_transport",httpx.MockTransport(handler))
    result,card,_=await service.act(ctx,"find_booking_options",{
        "service_query":"стрижка","relative_day":"tomorrow","desired_time":"12:00"})
    assert result.ok and card is None
    chip=clean_blocks(result.blocks)[1]["items"][0]
    assert chip["params"]["service_id"]=="3" and chip["params"]["day"]==tomorrow
    assert chip["params"]["desired_time"]=="12:00"
    assert "PRIVATE" not in str(result.blocks)
    chosen,card,_=await service.act(ctx,chip["capability"],chip["params"])
    assert chosen.ok and card is None
    assert chosen.blocks[0]["rows"]==[["Мария","10:00, 12:00, 14:00","3"]]
    assert "не резервирование" in chosen.text
    assert len(calls)==2
    ctx.account="local-owner"
    assert not (await service.act(ctx,"find_booking_options",{}))[0].ok
    ctx.account="servgo:7"
    ctx.studio_role="viewer"
    assert not (await service.act(ctx,"find_booking_options",{}))[0].ok
    assert len(calls)==2


@pytest.mark.asyncio
async def test_booking_options_rejects_foreign_payload(db,monkeypatch):
    p=Product(name="Test",slug="booking-test")
    db.add(p)
    db.flush()
    db.add(StudioBusinessLink(product_id=p.id,servgo_business_id=17))
    db.commit()
    ctx=Context(db=db,product=p,account="servgo:7",studio_role="owner",
                settings=Settings(_env_file=None,servgo_internal_key="k"*40))
    monkeypatch.setattr(access,"_transport",httpx.MockTransport(lambda req:httpx.Response(200,json={
        "business_id":18,"today":"2026-11-29","day":None,"timezone":"Europe/Moscow",
        "service_id":None,"services":[],"resources":[],"slots":[],
        "prepayment_enabled":False,"business_type":"salon"})))
    assert not (await service.act(ctx,"find_booking_options",{}))[0].ok
