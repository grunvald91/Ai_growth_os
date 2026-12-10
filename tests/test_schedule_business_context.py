"""The schedule can initialize without enrolling the business in marketing."""
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import select, func
from sqlalchemy.exc import IntegrityError
from starlette.requests import Request

from app.api import admin_schedule_dispatch as api
from app.api.content_studio_auth import _reject_private_schedule_product
from app.api.products import require_product
from app.core.config import Settings
from app.dispatcher.booking_confirm import _scope
from app.dispatcher.booking_options import Options, read_booking_options
from app.models.domain import Product, Task
from app.seo.activation import is_enabled
from app.sso import access, links
from app.sso.models import ScheduleBusinessContext, StudioBusinessLink, StudioAccountProduct
from app.sso.schedule_context import booking_business_ids, private_product_ids, resolve_schedule_product


def count(db, model):
    return db.scalar(select(func.count()).select_from(model))


@pytest.mark.asyncio
async def test_first_use_without_marketing_is_stable_and_private(db, monkeypatch):
    cfg = Settings(_env_file=None, servgo_internal_key="k"*40)
    monkeypatch.setattr(access, "servgo_role", lambda *a, **k: "administrator")
    def no_marketing(*args, **kwargs):
        raise AssertionError("Marketing onboarding must not run")
    monkeypatch.setattr(access, "servgo_business", no_marketing)
    body = api.Surface(user_id=7, business_id=17, session_id=uuid4())
    # No creation via confirm or receipt path.
    with pytest.raises(HTTPException) as exc:
        await api.context(db, cfg, body)
    assert exc.value.status_code == 409
    assert count(db, Product) == 0
    ctx = await api.context(db, cfg, body, provision=True)
    again = await api.context(db, cfg, body.model_copy(update={"user_id": 8, "session_id": uuid4()}), provision=True)
    assert ctx.product.id == again.product.id
    assert ctx.account != again.account
    assert _scope(ctx) == (7,17)
    assert _scope(again) == (8,17)
    assert count(db, Product) == count(db, ScheduleBusinessContext) == 1
    assert count(db, StudioBusinessLink) == count(db, StudioAccountProduct) == count(db, Task) == 0
    assert not is_enabled(db, ctx.product.id)
    assert booking_business_ids(db, ctx.product.id) == []
    assert booking_business_ids(db, ctx.product.id, admin_business_id=99) == []
    assert not list(db.scalars(select(Product).where(Product.id.not_in(private_product_ids()))))
    with pytest.raises(links.LinkError):
        links.connect(db, "17", str(ctx.product.id))
    with pytest.raises(HTTPException) as exc:
        require_product(db, ctx.product.id)
    assert exc.value.status_code == 404
    request = Request({"type":"http","method":"GET","path":"/studio/products/"+str(ctx.product.id),
                       "path_params":{"product_id":str(ctx.product.id)},"headers":[]})
    with pytest.raises(HTTPException) as exc:
        _reject_private_schedule_product(request, db)
    assert exc.value.status_code == 404
    other = await api.context(db, cfg, body.model_copy(update={"business_id": 18}), provision=True)
    assert other.product.id != ctx.product.id and _scope(other) == (7,18)
    monkeypatch.setattr(access, "servgo_role", lambda *a, **k: None)
    with pytest.raises(HTTPException) as exc:
        await api.context(db, cfg, body.model_copy(update={"business_id":99}), provision=True)
    assert exc.value.status_code == 403
    assert count(db, ScheduleBusinessContext) == 2


@pytest.mark.asyncio
async def test_ordinary_link_and_later_marketing_link(db, monkeypatch):
    cfg = Settings(_env_file=None)
    monkeypatch.setattr(access, "servgo_role", lambda *a, **k: "owner")
    marketing = Product(name="Existing", slug="marketing")
    db.add(marketing)
    db.flush()
    db.add(StudioBusinessLink(product_id=marketing.id, servgo_business_id=17))
    db.commit()
    body = api.Surface(user_id=7, business_id=17, session_id=uuid4())
    ctx = await api.context(db, cfg, body, provision=True)
    assert ctx.product.id == marketing.id and _scope(ctx) == (7,17)
    assert count(db, ScheduleBusinessContext) == 0
    body = body.model_copy(update={"business_id":18})
    private = await api.context(db, cfg, body, provision=True)
    new_marketing = Product(name="New marketing", slug="new-marketing")
    db.add(new_marketing)
    db.flush()
    db.add(StudioBusinessLink(product_id=new_marketing.id, servgo_business_id=18))
    db.commit()
    assert (await api.context(db, cfg, body)).product.id == private.product.id
    assert booking_business_ids(db, new_marketing.id) == [18]
    # Existing ambiguous links are not silently repaired or substituted.
    db.add(StudioBusinessLink(product_id=marketing.id, servgo_business_id=19))
    db.commit()
    with pytest.raises(HTTPException) as exc:
        await api.context(db, cfg, body.model_copy(update={"business_id":17}), provision=True)
    assert exc.value.status_code == 409
    assert count(db, ScheduleBusinessContext) == 1


@pytest.mark.asyncio
async def test_private_context_read_options_scope(db, monkeypatch):
    cfg = Settings(_env_file=None)
    monkeypatch.setattr(access, "servgo_role", lambda *a, **k: "owner")
    ctx = await api.context(db, cfg, api.Surface(user_id=7,business_id=17,session_id=uuid4()), provision=True)
    calls = []
    def fetch(settings, user, business, query):
        calls.append((user,business))
        return 200, Options.model_validate({"business_id":17,"today":"2026-12-10","timezone":"Europe/Moscow",
            "day":None,"service_id":None,"services":[{"id":11,"name":"Стрижка"}],"resources":[],
            "slots":[],"prepayment_enabled":False,"business_type":"salon"})
    monkeypatch.setattr("app.dispatcher.booking_options._fetch", fetch)
    for kwargs in ({}, {"admin_business_id":18}):
        with pytest.raises(ValueError):
            await read_booking_options(db,cfg,ctx.product.id,"servgo:7",**kwargs)
    assert not calls
    result = await read_booking_options(db,cfg,ctx.product.id,"servgo:7",admin_business_id=17)
    assert result.services[0].name == "Стрижка" and calls == [(7,17)]


def test_database_unique_context_and_no_orphan_on_duplicate(db):
    existing = resolve_schedule_product(db, 17, provision=True)
    other = Product(name="Duplicate", slug="duplicate")
    db.add(other)
    db.flush()
    db.add(ScheduleBusinessContext(servgo_business_id=17, product_id=other.id))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()
    assert resolve_schedule_product(db, 17, provision=True).id == existing.id
    assert count(db, Product) == count(db, ScheduleBusinessContext) == 1
