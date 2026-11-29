import json
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import httpx
import pytest

from app.core.config import Settings
from app.dispatcher import service
from app.dispatcher.booking_edit import recent_booking_choices
from app.dispatcher.outcome import Context
from app.models.domain import Product
from app.sso import access
from app.sso.models import StudioBusinessLink


@pytest.mark.asyncio
async def test_existing_visit_service_choice_never_starts_new_booking(db,monkeypatch):
    p=Product(name="Salon",slug="booking-integration")
    db.add(p)
    db.flush()
    db.add(StudioBusinessLink(product_id=p.id,servgo_business_id=17))
    db.commit()
    ctx=Context(db=db,product=p,account="servgo:7",studio_role="administrator",
                settings=Settings(_env_file=None,servgo_internal_key="k"*40))
    today=datetime.now(ZoneInfo("Europe/Moscow")).date().isoformat()
    calls=[]
    def handler(req):
        calls.append(req)
        assert req.method=="GET" and req.url.path.endswith("/booking-options")
        assert "replacement_booking_id" not in req.url.params
        assert "contact_key" not in req.url.params
        return httpx.Response(200,json={"business_id":17,"today":today,"timezone":"Europe/Moscow",
            "day":None,"service_id":None,"services":[{"id":9,"name":"Укладка",
            "duration_minutes":90,"price_estimate":2000}],"resources":[],"slots":[],
            "prepayment_enabled":False,"business_type":"salon"})
    monkeypatch.setattr(access,"_transport",httpx.MockTransport(handler))
    result,card,_=await service.act(ctx,"find_booking_options",
                                  {"replacement_booking_id":8,"service_query":"Укладка"})
    assert result.ok and card is None and len(calls)==1
    assert result.blocks[1]["items"]==[{"label":"Заменить на: Укладка",
        "capability":"change_booking_service","params":{"booking_id":"8","service_id":"9"}}]
    history=[SimpleNamespace(role="assistant",capability="find_booking_options",id="choice",blocks=result.blocks)]
    choices=recent_booking_choices(history)
    assert choices[0]["choices"][0]["params"]=={"booking_id":8,"service_id":9}
    outcome,card,_=await service.act(ctx,"find_booking_options",
        {"replacement_booking_id":8,"contact_key":"u:3"})
    assert not outcome.ok and card is None and len(calls)==1


def test_booking_choice_context_is_bounded_and_excludes_private_parameters():
    safe={"label":"Мария · 12:00","capability":"create_booking",
          "params":{"contact_key":"m:3","service_id":"4","resource_id":"5",
                    "day":"2026-12-01","time":"12:00"}}
    private={"label":"private","capability":"create_booking",
             "params":{**safe["params"],"phone":"+79990000000","fingerprint":"SECRET"}}
    history=[SimpleNamespace(role="assistant",capability="find_booking_options",id=str(i),
        blocks=[{"type":"chips","items":[private]+[safe]*30}]) for i in range(6)]
    result=recent_booking_choices(history)
    assert len(result)==3 and all(len(row["choices"])==24 for row in result)
    assert result[0]["message_id"]=="5"
    assert "SECRET" not in json.dumps(result) and "79990000000" not in json.dumps(result)
