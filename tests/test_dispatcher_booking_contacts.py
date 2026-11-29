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
async def test_crm_contact_choice_is_scoped_and_explicit(db,monkeypatch):
    p=Product(name="Salon",slug="salon-crm")
    db.add(p)
    db.flush()
    db.add(StudioBusinessLink(product_id=p.id,servgo_business_id=17))
    db.commit()
    ctx=Context(db=db,product=p,account="servgo:7",studio_role="administrator",
                settings=Settings(_env_file=None,servgo_internal_key="k"*40))
    calls=[]
    def handler(req):
        calls.append(req)
        q=req.url.params
        assert req.method=="GET" and req.url.path.endswith("/internal/studio/booking-contacts")
        assert q["business_id"]=="17" and q["user_id"]=="7"
        rows=[{"key":"u:3","name":"Анна","phone_hint":"•••• 1234","has_phone":True,
                "stage":"active","phone":"+79990001234","notes":"PRIVATE","email":"private@example.org"},
              {"key":"m:4","name":"Анна","phone_hint":None,"has_phone":False,"stage":"new"}]
        if "contact_key" in q:
            if q["contact_key"]=="u:99":
                return httpx.Response(404)
            rows=[r for r in rows if r["key"]==q["contact_key"]]
        else:
            assert q["q"]=="Анна"
        return httpx.Response(200,json={"business_id":17,"page":1,"has_more":False,"contacts":rows})
    monkeypatch.setattr(access,"_transport",httpx.MockTransport(handler))
    result,card,_=await service.act(ctx,"find_booking_contacts",{"q":"Анна"})
    assert result.ok and card is None
    blocks=clean_blocks(result.blocks)
    assert len(blocks[1]["items"])==2
    assert all(x not in str(blocks) for x in ("PRIVATE","+79990001234","private@example.org"))
    chip=blocks[1]["items"][0]
    assert chip["params"]=={"contact_key":"u:3"}
    selected,card,_=await service.act(ctx,chip["capability"],chip["params"])
    assert selected.ok and card is None and "u:3" in str(selected.blocks)
    assert "запись" in selected.text.lower()
    assert not (await service.act(ctx,"find_booking_contacts",{"contact_key":"u:99"}))[0].ok
    ctx.account="local-owner"
    assert not (await service.act(ctx,"find_booking_contacts",{"q":"Анна"}))[0].ok
    ctx.account="servgo:7"
    ctx.studio_role="viewer"
    assert not (await service.act(ctx,"find_booking_contacts",{"q":"Анна"}))[0].ok
    assert len(calls)==3


@pytest.mark.asyncio
async def test_new_contact_form_is_private_and_manual_key_continues(db,monkeypatch):
    from app.dispatcher.registry import CreateBookingParams, BookingOptionsParams
    p=Product(name="Salon",slug="private-new-contact")
    db.add(p)
    db.flush()
    db.add(StudioBusinessLink(product_id=p.id,servgo_business_id=17))
    db.commit()
    ctx=Context(db=db,product=p,account="servgo:7",studio_role="administrator",
                settings=Settings(_env_file=None,servgo_internal_key="k"*40))
    result,card,_=await service.act(ctx,"open_new_booking_contact",{})
    assert result.ok and card is None
    assert clean_blocks(result.blocks)==[{"type":"new_booking_contact"}]
    assert CreateBookingParams(contact_key="m:4",service_id=3,resource_id=5,day="2026-12-01",time="12:00").contact_key=="m:4"
    assert BookingOptionsParams(contact_key="m:4").contact_key=="m:4"
    def handler(req):
        assert req.url.params["contact_key"]=="m:4"
        return httpx.Response(200,json={"business_id":17,"page":1,"has_more":False,
            "contacts":[{"key":"m:4","name":"Анна","phone_hint":"•••• 1234","has_phone":True,"stage":"new"}]})
    monkeypatch.setattr(access,"_transport",httpx.MockTransport(handler))
    selected,_,_=await service.act(ctx,"find_booking_contacts",{"contact_key":"m:4"})
    assert selected.ok
    assert selected.blocks[-1]["items"][0]["params"]=={"contact_key":"m:4"}
    ctx.account="local-owner"
    assert not (await service.act(ctx,"open_new_booking_contact",{}))[0].ok
