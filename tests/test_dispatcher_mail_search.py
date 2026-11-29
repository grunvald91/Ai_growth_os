import httpx
import pytest
from app.core.config import Settings
from app.dispatcher import mail_search, service
from app.dispatcher.decision import PlannedStep
from app.dispatcher.outcome import Context
from app.models.domain import Product
from app.sso import access


@pytest.mark.asyncio
async def test_mail_search_confirmation_and_exact_progress(db, monkeypatch):
    p = Product(name="ServGo", slug="servgo")
    db.add(p)
    db.commit()
    ctx = Context(db=db, product=p, account="servgo:7",
                  settings=Settings(_env_file=None, servgo_internal_key="k"*40))
    calls = []
    job = {}
    def handler(request):
        calls.append(request)
        assert request.url.params["user_id"] == "7"
        if request.url.path.endswith("/internal/studio/status"):
            return httpx.Response(200, json={"allowed": True, "inbox_ready": True,
                "smtp_ready": True, "ai_ready": True})
        if request.method == "POST":
            import json
            job.update(json.loads(request.content))
            return httpx.Response(200, json={"id": job["request_id"]})
        assert request.url.params["job_id"] == job["request_id"]
        return httpx.Response(200, json={"available": True, "job": {
            "id": job["request_id"], "provider":"exa", "status":"done",
            "found":5, "with_email":3, "fit":2, "ready":2, "email":"PRIVATE"}})
    monkeypatch.setattr(access, "_transport", httpx.MockTransport(handler))
    params = {"niche":"салоны","city":"Сочи","want":5,"provider":"exa"}
    outcome, card, _ = await service.act(ctx, "start_mail_search", params)
    assert card and card.paid and len(calls)==1 and calls[0].method=="GET"
    reply = await mail_search.confirm_start(ctx, card.params, "button")
    assert reply.ok and len(calls)==2
    chip = reply.blocks[0]["items"][0]
    result, _, _ = await service.act(ctx, chip["capability"], chip["params"])
    assert result.ok and "PRIVATE" not in str(result.blocks)
    assert result.blocks[0]["rows"][-1][-1]=="2"
    ctx.account = "local-owner"
    assert not (await service.act(ctx, "show_mail_search", {}))[0].ok
    assert not (await mail_search.confirm_start(ctx, card.params, "button")).ok
    assert len(calls)==3


def test_search_not_allowed_in_readonly_plan():
    parsed, error = service._preflight_readonly_plan([
        PlannedStep(capability="show_mail_search"), PlannedStep(capability="show_work")])
    assert error and not parsed


@pytest.mark.asyncio
async def test_mail_search_confirmation_receipt_survives_interrupted_handler(db, monkeypatch):
    p = Product(name="ServGo", slug="servgo")
    db.add(p)
    db.commit()
    ctx = Context(db=db, product=p, account="servgo:7",
                  settings=Settings(_env_file=None, servgo_internal_key="k"*40))
    monkeypatch.setattr(access, "_transport", httpx.MockTransport(lambda request:
        httpx.Response(200, json={"allowed": True, "inbox_ready": True,
            "smtp_ready": True, "ai_ready": True})))
    prepared = await service.handle_message(db, ctx, None, text="", client_key="mail-receipt",
        mode="chip", chip={"label": "Поиск", "capability": "start_mail_search",
            "params": {"niche":"салоны","city":"Сочи","want":"5","provider":"exa"}})
    card = next(b for b in prepared["messages"][-1]["blocks"] if b["type"] == "confirm")
    calls = []
    async def interrupted(ctx, params, via):
        calls.append(params["request_id"])
        raise RuntimeError("Simulated interruption after durable approval")
    monkeypatch.setitem(service.executors.CONFIRMERS, "start_mail_search", interrupted)
    with pytest.raises(RuntimeError, match="Simulated"):
        await service.confirm(db, ctx, card["confirmation_id"], accept=True)
    db.expire_all()
    replay = await service.confirm(db, ctx, card["confirmation_id"], accept=True)
    assert replay["replayed"] and len(calls) == 1
    chips = [i for b in replay["messages"][0]["blocks"] if b["type"] == "chips" for i in b["items"]]
    assert any(i["capability"] == "show_mail_search" and i["params"] == {"job_id": calls[0]} for i in chips)
    assert next(b for b in replay["messages"][0]["blocks"] if b["type"] == "confirm")["state"] == "confirmed"
