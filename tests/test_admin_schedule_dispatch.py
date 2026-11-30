"""The admin launch surface reuses the dispatcher without exposing Studio operations."""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from uuid import uuid4

import pytest

from app.api import admin_schedule_dispatch as api
from app.core.config import Settings
from app.dispatcher import service
from app.dispatcher.admin_surface import booking_model_context, booking_user_message
from app.dispatcher.decision import DispatcherDecision
from app.dispatcher.outcome import Context, Confirmation
from app.models.domain import Product
from app.sso.models import StudioBusinessLink
from app.sso import access
from fastapi import HTTPException


@pytest.mark.asyncio
async def test_schedule_surface_scope_and_shared_dispatcher(db, monkeypatch):
    product = Product(name="Salon", slug="admin-schedule-test")
    db.add(product)
    db.flush()
    db.add(StudioBusinessLink(product_id=product.id, servgo_business_id=17))
    db.commit()
    settings = Settings(_env_file=None, servgo_internal_key="k"*40)
    body = api.Surface(user_id=7, business_id=17, session_id=uuid4(), employee_id=5)
    monkeypatch.setattr(access, "servgo_role", lambda *a, **k: "administrator")
    ctx = await api.context(db, settings, body)
    assert ctx.product.id == product.id and ctx.servgo_user_id == 7
    assert ctx.account != "servgo:7"
    assert ctx.admin_schedule == {"selected_date": None, "employee_id": 5}
    prompt, context = booking_model_context(ctx, [])
    message = booking_user_message(context, "Запиши клиента")
    assert '"id": "create_booking"' in message
    assert '"id": "create_post"' not in message and '"id": "show_seo_status"' not in message

    async def hostile(*args, **kwargs):
        return DispatcherDecision(intent="execute", capability="create_post", confidence=1,
                                  params={"topic":"test"}), "test"

    async def should_not_run(*args, **kwargs):
        raise AssertionError("Off-surface operation executed")

    monkeypatch.setattr(service, "ask_model", hostile)
    monkeypatch.setitem(service.executors.DESCRIBERS, "create_post", should_not_run)
    result = await service.handle_message(db, ctx, object(), text="Создай пост", client_key="hostile")
    assert result["messages"][-1]["intent"] == "clarify"
    assert all(b["type"] != "confirm" for b in result["messages"][-1]["blocks"])
    result = await service.handle_message(db, ctx, None, text="", client_key="chip",
        chip={"label":"Пост", "capability":"create_post", "params":{"topic":"test"}})
    assert result["messages"][-1]["intent"] == "clarify"
    assert not (await service.act(ctx, "create_post", {}))[0].ok

    day = (datetime.now(ZoneInfo("Europe/Moscow")).date() + timedelta(days=2)).isoformat()
    selection = {"contact_key":"u:3", "service_id":4, "resource_id":5, "day":day, "time":"12:00"}
    calls = []

    async def describe(ctx, params):
        calls.append("preview")
        return Confirmation("Создать запись?", ["Клиент: Анна"], params.model_dump(mode="json"))


    monkeypatch.setitem(service.executors.DESCRIBERS, "create_booking", describe)
    # The existing executor dispatch table may be called only after confirmation.
    result = await service.handle_message(db, ctx, None, text="", client_key="booking",
        chip={"label":"Запись", "capability":"create_booking", "params":selection})
    card = next(b for b in result["messages"][-1]["blocks"] if b["type"] == "confirm")
    assert calls == ["preview"]
    with pytest.raises(PermissionError):
        await service.confirm(db, ctx, card["confirmation_id"], accept=True, via="voice", revision=0)
    db.rollback()
    other = await api.context(db, settings, body.model_copy(update={"session_id":uuid4()}))
    with pytest.raises(LookupError):
        await service.confirm(db, other, card["confirmation_id"], accept=True, revision=0)
    db.rollback()
    assert calls == ["preview"]
    assert (await service.handle_message(db, ctx, None, text="", client_key="booking",
        chip={"label":"Запись","capability":"create_booking","params":selection}))["replayed"]
    assert calls == ["preview"]
    monkeypatch.setattr(access, "servgo_role", lambda *a, **k: None)
    with pytest.raises(HTTPException) as denied:
        await api.context(db, settings, body)
    assert denied.value.status_code == 403
