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


@pytest.mark.asyncio
async def test_real_schedule_decision_contract(db, monkeypatch):
    """Exercise ask_model itself, not a monkeypatched dispatcher decision."""
    from types import SimpleNamespace
    import json
    from app.dispatcher.admin_surface import ScheduleDecision

    product = Product(name="Schedule", slug="schedule-contract")
    db.add(product)
    db.commit()
    ctx = Context(db=db, product=product, settings=Settings(_env_file=None),
                  account="admin-schedule:7:17:test", admin_schedule={"selected_date": None, "employee_id": None})
    captured = []
    class FakeLLM:
        async def generate(self, request, **kwargs):
            captured.append(request)
            return SimpleNamespace(model="fixture", content=json.dumps({
                "intent": "execute", "capability": "find_booking_options",
                "params": [{"name": "resource_query", "value": "Алексей"},
                           {"name": "relative_day", "value": "tomorrow"},
                           {"name": "desired_time", "value": "12:00"}],
                "confidence": 0.99, "reply_text": ""
            }))
    monkeypatch.setattr(service, "record_llm_cost", lambda *a, **k: None)
    decision, model = await service.ask_model(db, FakeLLM(), ctx.settings, ctx, [],
        "К Алексею завтра в двенадцать")
    assert model == "fixture"
    assert decision.capability == "find_booking_options"
    assert decision.params == {"resource_query": "Алексей", "relative_day": "tomorrow", "desired_time": "12:00"}
    schema = captured[0].response_schema
    assert schema == ScheduleDecision.model_json_schema()
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == set(schema["properties"])
    assert "specialist_reads" not in schema["properties"]
    assert schema["$defs"]["ScheduleParameter"]["additionalProperties"] is False
    assert set(schema["$defs"]["ScheduleParameter"]["required"]) == {"name", "value"}


def test_schedule_rejects_duplicate_params():
    from app.dispatcher.admin_surface import ScheduleDecision
    response = ScheduleDecision(intent="execute", capability="find_booking_options",
        params=[{"name":"resource_id","value":"1"}, {"name":"resource_id","value":"2"}],
        confidence=1, reply_text="")
    with pytest.raises(ValueError, match="Duplicate"):
        response.dispatcher_decision()


@pytest.mark.asyncio
async def test_admin_semantic_draft_keeps_fields_and_requires_contact_choice(db, monkeypatch):
    from app.dispatcher import admin_booking_draft as draft
    from app.dispatcher.booking_contacts import ContactPage
    from app.dispatcher.booking_options import Options
    from app.dispatcher.registry import AdminBookingDraftParams

    product = Product(name="Draft", slug="admin-booking-draft-test")
    db.add(product)
    db.flush()
    db.add(StudioBusinessLink(product_id=product.id, servgo_business_id=17))
    db.commit()
    ctx = Context(db=db, product=product, settings=Settings(_env_file=None),
        account="admin-schedule:7:17:test", studio_role="administrator",
        servgo_user_id=7, admin_schedule={})
    day = (datetime.now(ZoneInfo("Europe/Moscow")).date() + timedelta(days=1)).isoformat()
    fail_contacts = False
    def contacts(settings, user, business, query):
        assert (user, business) == (7, 17)
        if fail_contacts:
            return 503, None
        assert query in ({"q":"0001"}, {"contact_key":"m:3"})
        return 200, ContactPage.model_validate({"business_id":17,"page":1,"has_more":False,
            "contacts":[{"key":"m:3","name":"Марина","phone_hint":"•••• 0001","has_phone":True,"stage":"new"}]})
    free_times = ["11:30", "12:00", "12:30", "13:00"]
    fail_availability = False
    async def options(*args, **kwargs):
        if kwargs.get("day") and fail_availability:
            raise ValueError("unavailable service")
        return Options.model_validate({"business_id":17,"today":day,"timezone":"Europe/Moscow",
            "day":kwargs.get("day"),"service_id":kwargs.get("service_id"),"services":[{"id":11,"name":"Диагностика"}],
            "resources":[{"id":21,"name":"Алексей"}],
            "slots":[{"resource_id":21,"times":free_times}] if kwargs.get("day") else [],
            "prepayment_enabled":False,"business_type":"salon"})
    monkeypatch.setattr(draft, "fetch_contacts", contacts)
    monkeypatch.setattr(draft, "read_booking_options", options)
    base = {"client_name":"Марина","phone_hint":"0001","resource_query":"Алексей","day":day,"time":"12:00"}
    outcome = await draft.prepare_admin_booking_draft(ctx, AdminBookingDraftParams.model_validate(base))
    block = outcome.blocks[0]
    assert block["params"]["resource_id"] == "21"
    assert block["params"]["time"] == "12:00"
    assert block["params"]["day"] == day
    assert block["params"]["client_name"] == "Марина"
    assert block["missing"] == ["contact_key", "service_id"]
    assert len(outcome.blocks) == 1
    selected = await draft.prepare_admin_booking_draft(ctx, AdminBookingDraftParams.model_validate(
        {**base,"contact_key":"m:3","service_id":11}))
    assert selected.blocks[0]["missing"] == []
    chip = selected.blocks[1]["items"][0]
    assert chip["capability"] == "create_booking"
    assert chip["params"] == {"contact_key":"m:3","service_id":"11","resource_id":"21","day":day,"time":"12:00"}
    assert selected.confirmation is None
    assert selected.blocks[0]["availability"] == "available"
    assert selected.blocks[0]["suggested_times"][0] == "12:00"
    # No time specified: prefer ordinary business-hour suggestions, but an
    # explicitly requested off-grid time remains available.
    free_times.extend(["00:00", "11:15"])
    untimed = await draft.prepare_admin_booking_draft(ctx, AdminBookingDraftParams.model_validate(
        {**{k:v for k,v in base.items() if k != "time"}, "contact_key":"m:3","service_id":11}))
    assert untimed.blocks[0]["suggested_times"] == ["11:30","12:00","12:30","13:00","00:00","11:15"]
    exact = await draft.prepare_admin_booking_draft(ctx, AdminBookingDraftParams.model_validate(
        {**base,"contact_key":"m:3","service_id":11,"time":"11:15"}))
    assert exact.blocks[0]["availability"] == "available"
    assert exact.blocks[1]["items"][0]["params"]["time"] == "11:15"
    free_times.remove("00:00")
    free_times.remove("11:15")
    # A stale ID must not override an explicit changed name.
    conflict = await draft.prepare_admin_booking_draft(ctx, AdminBookingDraftParams.model_validate(
        {**base,"contact_key":"m:3","service_id":11,"resource_id":21,"resource_query":"Дмитрий"}))
    assert "resource_id" not in conflict.blocks[0]["params"]
    assert conflict.blocks[0]["params"]["resource_query"] == "Дмитрий"
    assert conflict.blocks[0]["availability"] == "incomplete"
    assert len(conflict.blocks) == 1

    free_times.remove("12:00")
    busy = await draft.prepare_admin_booking_draft(ctx, AdminBookingDraftParams.model_validate(
        {**base,"contact_key":"m:3","service_id":11}))
    assert busy.blocks[0]["availability"] == "unavailable"
    assert busy.blocks[0]["params"]["time"] == "12:00"
    assert busy.blocks[0]["params"]["client_name"] == "Марина"
    assert busy.blocks[0]["suggested_times"] == ["11:30","12:30","13:00"]
    assert len(busy.blocks) == 1 and busy.confirmation is None
    changed = await draft.prepare_admin_booking_draft(ctx, AdminBookingDraftParams.model_validate(
        {**base,"contact_key":"m:3","service_id":11,"time":"12:30"}))
    assert changed.blocks[0]["availability"] == "available"
    assert changed.blocks[1]["items"][0]["params"]["time"] == "12:30"
    # A slot can disappear after the catalogue check but before signed preview.
    # Preserve the last draft in server history, and do not return approval.
    prepared = await service.handle_message(db, ctx, None, text="", client_key="prepare-draft",
        chip={"label":"Черновик", "capability":"prepare_admin_booking_draft",
              "params":{**base,"contact_key":"m:3","service_id":"11","time":"12:30"}})
    prior = next(b for b in prepared["messages"][-1]["blocks"] if b["type"] == "admin_booking_draft")
    assert prior["availability"] == "available"
    # Two real model-contract turns: clarification then a one-field voice edit.
    import json
    from types import SimpleNamespace
    class ReplyModel:
        def __init__(self, intent, params, reply_text=""):
            self.answer = {"intent":intent,"capability":None,"params":params,
                           "confidence":1,"reply_text":reply_text}
        async def generate(self, request, **kwargs):
            assert '"pending_draft"' in request.messages[-1].content
            return SimpleNamespace(model="fixture", content=json.dumps(self.answer))
    unclear = await service.handle_message(db, ctx, ReplyModel("clarify", [], "Какое время?"),
        text="Чуть позже", client_key="clarification-test", mode="voice")
    retained = next(b for b in unclear["messages"][-1]["blocks"] if b["type"]=="admin_booking_draft")
    assert retained["params"] == prior["params"]
    voice_edit = await service.handle_message(db, ctx,
        ReplyModel("edit_draft", [{"name":"time","value":"13:00"}]),
        text="Лучше в час", client_key="voice-edit-test", mode="voice")
    edited = next(b for b in voice_edit["messages"][-1]["blocks"] if b["type"]=="admin_booking_draft")
    assert edited["params"] == {**prior["params"],"time":"13:00"}
    assert edited["availability"] == "available"
    prior = edited
    async def unavailable(ctx, params):
        from app.dispatcher.outcome import Outcome
        return Outcome("Слот уже занят.", ok=False)
    monkeypatch.setitem(service.executors.DESCRIBERS, "create_booking", unavailable)
    rejected = await service.handle_message(db, ctx, None, text="", client_key="preview-race",
        chip={"label":"Проверить время", "capability":"create_booking",
              "params":{k: prior["params"][k] for k in ("contact_key","service_id","resource_id","day","time")}})
    remaining = rejected["messages"][-1]["blocks"]
    retained = next(b for b in remaining if b["type"] == "admin_booking_draft")
    assert retained["params"] == prior["params"]
    assert retained["availability"] == "unknown"
    assert all(b["type"] not in ("confirm","chips") for b in remaining)
    # A CRM read error during clarification must also retain the previous draft.
    fail_contacts = True
    failed_edit = await service.handle_message(db, ctx, None, text="", client_key="crm-read-failure",
        chip={"label":"Уточнить телефон", "capability":"prepare_admin_booking_draft",
              "params":{**{k:v for k,v in prior["params"].items() if k != "contact_key"}, "phone_hint":"5678"}})
    retained = next(b for b in failed_edit["messages"][-1]["blocks"] if b["type"]=="admin_booking_draft")
    assert retained["params"] == prior["params"]
    assert retained["availability"] == "unknown"
    assert failed_edit["messages"][-1]["intent"] == "clarify"
    assert all(b["type"] not in ("confirm","chips") for b in failed_edit["messages"][-1]["blocks"])
    fail_contacts = False
    fail_availability = True
    failed = await draft.prepare_admin_booking_draft(ctx, AdminBookingDraftParams.model_validate(
        {**base,"contact_key":"m:3","service_id":11}))
    assert failed.blocks[0]["availability"] == "unknown"
    assert len(failed.blocks) == 1


def test_schedule_draft_patch_keeps_unchanged_fields():
    from app.dispatcher.admin_surface import ScheduleDecision
    prior = {"client_name":"Марина","phone_hint":"1234","contact_key":"m:3",
             "service_id":"11","service_query":"Стрижка","resource_id":"21",
             "resource_query":"Алексей","day":"2099-12-01","time":"12:00"}
    def edit(**changes):
        return ScheduleDecision(intent="edit_draft",capability=None,
            params=[{"name":k,"value":v} for k,v in changes.items()],
            confidence=1,reply_text="").dispatcher_decision(prior)
    moved = edit(day="2099-12-03")
    assert moved.capability == "prepare_admin_booking_draft"
    assert moved.params == {**prior,"day":"2099-12-03"}
    new_master = edit(resource_query="Дмитрий")
    assert "resource_id" not in new_master.params
    assert new_master.params["contact_key"] == "m:3"
    assert new_master.params["service_id"] == "11"
    corrected_phone = edit(phone_hint="5678")
    assert corrected_phone.params == {k:v for k,v in {**prior,"phone_hint":"5678"}.items() if k != "contact_key"}
    assert "contact_key" not in edit(phone_hint="1234").params
    cleared_phone = edit(phone_hint="")
    assert cleared_phone.params["client_name"] == "Марина"
    assert "phone_hint" not in cleared_phone.params and "contact_key" not in cleared_phone.params
    new_service = edit(service_query="Диагностика")
    assert "service_id" not in new_service.params
    assert new_service.params["client_name"] == prior["client_name"]
    assert new_service.params["phone_hint"] == prior["phone_hint"]
    assert new_service.params["resource_id"] == prior["resource_id"]
    assert new_service.params["time"] == prior["time"]
    repeated_name = edit(client_name="Марина")
    assert repeated_name.params == prior
    assert edit(client_name="марина").params == prior
    new_client = edit(client_name="Ирина")
    assert "contact_key" not in new_client.params
    assert "phone_hint" not in new_client.params
    assert new_client.params["time"] == "12:00"
    assert edit(contact_key="u:7").intent == "clarify"
    assert "time" not in edit(time="").params
    independent = ScheduleDecision(intent="execute", capability="prepare_admin_booking_draft",
        params=[{"name":"contact_key","value":"m:3"},{"name":"time","value":"14:00"}],
        confidence=1,reply_text="").dispatcher_decision(prior)
    assert independent.params == {"time":"14:00"}


@pytest.mark.asyncio
@pytest.mark.parametrize("capability,selection", [
    ("move_booking", {"booking_id":31,"resource_id":5,"day":"2099-12-01","time":"13:00"}),
    ("cancel_booking", {"booking_id":31}),
    ("change_booking_service", {"booking_id":31,"service_id":4}),
])
async def test_admin_existing_booking_mutations_are_confirmed_once(db, monkeypatch, capability, selection):
    from app.dispatcher.outcome import Outcome
    product = Product(name="Mutation", slug="admin-mutation-test")
    db.add(product)
    db.commit()
    ctx = Context(db=db, product=product, settings=Settings(_env_file=None),
        account="admin-schedule:7:17:test", studio_role="administrator",
        servgo_user_id=7, admin_schedule={})
    calls = []
    async def preview(ctx, params):
        calls.append(("preview",params.model_dump(mode="json")))
        return Confirmation("Подтвердить изменение?", ["Запись №31"], params.model_dump(mode="json"))
    async def execute(ctx, stored, via):
        calls.append(("write",via))
        return Outcome("Изменение подтверждено.")
    monkeypatch.setitem(service.executors.DESCRIBERS, capability, preview)
    monkeypatch.setitem(service.executors.CONFIRMERS, capability, execute)
    reply = await service.handle_message(db, ctx, None, text="", client_key="mutation",
        chip={"label":"Изменить запись","capability":capability,"params":{k:str(v) for k,v in selection.items()}})
    card = next(b for b in reply["messages"][-1]["blocks"] if b["type"]=="confirm")
    assert calls == [("preview",selection)]
    with pytest.raises(PermissionError):
        await service.confirm(db, ctx, card["confirmation_id"], accept=True, via="voice", revision=0)
    db.rollback()
    assert len(calls) == 1
    await service.confirm(db, ctx, card["confirmation_id"], accept=True, via="button", revision=0)
    assert calls == [("preview",selection),("write","button")]
    assert (await service.confirm(db, ctx, card["confirmation_id"], accept=True, via="button", revision=0))["replayed"]
    assert len(calls) == 2


def test_phone_correction_for_unselected_new_client_preserves_draft():
    from app.dispatcher.admin_surface import ScheduleDecision
    prior = {"client_name":"Андрей", "phone_hint":"0015", "service_id":"11",
             "service_query":"Замена масла", "day":"2099-12-01", "time":"10:15"}
    decision = ScheduleDecision(intent="edit_draft", capability=None,
        params=[{"name":"phone_hint","value":"1215"}, {"name":"resource_query","value":"Илья"}],
        confidence=1, reply_text="").dispatcher_decision(prior)
    assert decision.capability == "prepare_admin_booking_draft"
    assert decision.params == {**prior, "phone_hint":"1215", "resource_query":"Илья"}
