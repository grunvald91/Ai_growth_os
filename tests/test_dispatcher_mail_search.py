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


@pytest.mark.asyncio
async def test_resume_mail_search_exact_job_confirmation_and_recovery(db,monkeypatch):
    import json
    p = Product(name="ServGo",slug="servgo")
    db.add(p)
    db.commit()
    ctx = Context(db=db,product=p,account="servgo:7",settings=Settings(_env_file=None,servgo_internal_key="k"*40))
    jid = "a"*32
    calls = []
    def handler(req):
        calls.append(req)
        assert req.url.params["job_id"] == jid and req.url.params["user_id"] == "7"
        if req.url.path.endswith("resume-preview"):
            return httpx.Response(200,json={"id":jid,"status":"interrupted","provider":"exa",
                "want":5,"found":3,"ready":2,"revision":"b"*64})
        if req.method == "POST":
            body = json.loads(req.content)
            assert body["revision"] == "b"*64
            return httpx.Response(200,json={"id":jid,"request_id":body["request_id"],"resumed":True})
        return httpx.Response(200,json={"available":True,"job":{"id":jid,"provider":"exa",
            "status":"interrupted","want":5,"found":3,"with_email":2,"fit":2,"ready":2}})
    monkeypatch.setattr(access,"_transport",httpx.MockTransport(handler))
    result,_,_ = await service.act(ctx,"show_mail_search",{"job_id":jid})
    chip = next(i for b in result.blocks if b["type"]=="chips" for i in b["items"] if i["capability"]=="resume_mail_search")
    prepared = await service.handle_message(db,ctx,None,text="",client_key="resume-mail",mode="chip",chip=chip)
    card = next(b for b in prepared["messages"][-1]["blocks"] if b["type"]=="confirm")
    assert len(calls)==2 and all(r.method=="GET" for r in calls)
    await service.confirm(db,ctx,card["confirmation_id"],accept=True)
    assert len(calls)==3 and calls[-1].method=="POST"
    replay = await service.confirm(db,ctx,card["confirmation_id"],accept=True)
    assert replay["replayed"] and len(calls)==3
    assert any(i["capability"]=="show_mail_search" and i["params"]=={"job_id":jid}
               for b in replay["messages"][0]["blocks"] if b["type"]=="chips" for i in b["items"])
    ctx.account = "local-owner"
    assert not (await service.act(ctx,"resume_mail_search",{"job_id":jid}))[0].ok
    assert len(calls)==3


@pytest.mark.asyncio
async def test_intent_only_search_uses_backend_plan_then_confirms_exact_first_step(db, monkeypatch):
    import json
    p = Product(name="ServGo", slug="servgo")
    db.add(p)
    db.commit()
    ctx = Context(db=db, product=p, account="servgo:7",
                  settings=Settings(_env_file=None, servgo_internal_key="k"*40))
    calls = []
    def handler(request):
        calls.append(request)
        if request.url.path.endswith("/status"):
            return httpx.Response(200, json={"allowed": True, "inbox_ready": True, "smtp_ready": True, "ai_ready": True})
        if request.url.path.endswith("/auto-plan"):
            assert json.loads(request.content) == {}
            return httpx.Response(200, json={"plan_id":request.url.params["request_id"],"request_id":request.url.params["request_id"],"request":{"company_id":"","want":15},"status":"ready","starts_search":False,"want":15,"steps":[
                {"niche":"салоны","city":"Сочи","want":8,"provider":"yandex","why":"услуги"},
                {"niche":"барбершопы","city":"Сочи","want":7,"provider":"exa","why":"услуги"}]})
        assert request.url.path.endswith("/start")
        payload = json.loads(request.content)
        assert {k:v for k,v in payload.items() if k!="request_id"} == {
            "niche":"салоны","city":"Сочи","want":8,"provider":"yandex"}
        return httpx.Response(200, json={"id":payload["request_id"]})
    monkeypatch.setattr(access, "_transport", httpx.MockTransport(handler))
    _, card, _ = await service.act(ctx, "start_mail_search", {})
    assert card and card.paid and len(calls)==2
    assert "барбершопы" in str(card.details) and "пока не запускаются" in str(card.details)
    assert (await mail_search.confirm_start(ctx, card.params, "button")).ok
    assert len(calls)==3


@pytest.mark.asyncio
@pytest.mark.parametrize("plan", [
    {"status":"needs_input","needs":["city"],"steps":[]},
    {"status":"provider_unavailable","steps":[]},
    {"status":"model_unavailable","steps":[]},
    {"status":"ready","starts_search":False,"want":15,"steps":[
        {"niche":"салоны","city":"Сочи","want":True,"provider":"exa"},
        {"niche":"барбершопы","city":"Сочи","want":14,"provider":"exa"}]},
    {"status":"ready","starts_search":False,"want":15,"steps":[
        {"niche":"салоны","city":"Сочи","want":7,"provider":"exa"},
        {"niche":"САЛОНЫ","city":"Сочи","want":8,"provider":"exa"}]},
    {"status":"ready","starts_search":False,"want":15,"steps":[
        {"niche":"салоны","city":"Москва","want":15,"provider":"exa"}]},
    {"status":"ready","starts_search":False,"want":15,"steps":[
        {"niche":"салоны","city":"Сочи","want":25,"provider":"exa"}]},
])
async def test_auto_plan_rejects_missing_or_inconsistent_data_without_launch(db, monkeypatch, plan):
    p = Product(name="ServGo", slug="servgo")
    db.add(p)
    db.commit()
    ctx = Context(db=db, product=p, account="servgo:7",
                  settings=Settings(_env_file=None, servgo_internal_key="k"*40))
    calls = []
    def handler(request):
        calls.append(request)
        if request.url.path.endswith("/status"):
            return httpx.Response(200, json={"allowed":True,"inbox_ready":True,"smtp_ready":True,"ai_ready":True})
        assert request.url.path.endswith("/auto-plan")
        return httpx.Response(200, json={**plan,"plan_id":request.url.params["request_id"],"request_id":request.url.params["request_id"],"request":{"company_id":"","city":"Сочи","want":15},"starts_search":False})
    monkeypatch.setattr(access, "_transport", httpx.MockTransport(handler))
    outcome, card, _ = await service.act(ctx, "start_mail_search", {"city":"Сочи"})
    assert not outcome.ok and card is None and len(calls)==2
    assert not (await mail_search.confirm_start(ctx, {"request_id":"a"*32}, "button")).ok
    assert len(calls)==2
    ctx.account = "local-owner"
    outcome, card, _ = await service.act(ctx, "start_mail_search", {})
    assert not outcome.ok and card is None and len(calls)==2


@pytest.mark.asyncio
async def test_durable_plan_refresh_without_new_paid_request(db, monkeypatch):
    import json
    p = Product(name="ServGo", slug="servgo")
    db.add(p)
    db.commit()
    ctx = Context(db=db, product=p, account="servgo:7",
                  settings=Settings(_env_file=None, servgo_internal_key="k"*40))
    calls = []
    plan = {}
    ready = False

    def handler(req):
        calls.append(req)
        if req.url.path.endswith("/status"):
            return httpx.Response(200, json={"allowed":True,"inbox_ready":True,"smtp_ready":True,"ai_ready":True})
        if req.url.path.endswith("/auto-plan"):
            if req.method == "POST":
                plan["id"] = req.url.params["request_id"]
                assert json.loads(req.content) == {"city":"Сочи"}
            else:
                assert req.url.params["plan_id"] == plan["id"]
            body = {"plan_id":plan["id"],"request_id":req.url.params.get("request_id") or req.url.params["plan_id"],"starts_search":False,"request":{"city":"Сочи","company_id":"","want":15},
                    "status":"ready" if ready else "waiting_model"}
            if ready:
                body.update(want=15,steps=[{"city":"Сочи","niche":"салоны","provider":"exa","want":15}])
            return httpx.Response(200,json=body)
        assert req.url.path.endswith("/start")
        assert json.loads(req.content)["request_id"] == plan["id"]
        return httpx.Response(200,json={"id":plan["id"]})

    monkeypatch.setattr(access,"_transport",httpx.MockTransport(handler))
    outcome, card, _ = await service.act(ctx,"start_mail_search",{"city":"Сочи"})
    assert outcome.ok and card is None
    chip = outcome.blocks[0]["items"][0]
    assert chip["params"] == {"plan_id":plan["id"]}
    outcome, card, _ = await service.act(ctx,chip["capability"],chip["params"])
    assert outcome.ok and card is None
    ready = True
    _, card, _ = await service.act(ctx,chip["capability"],chip["params"])
    assert card and card.paid and card.params["request_id"] == plan["id"]
    _, second, _ = await service.act(ctx,chip["capability"],chip["params"])
    assert second.params["request_id"] == card.params["request_id"]
    assert sum(req.method=="POST" for req in calls) == 1
    assert (await mail_search.confirm_start(ctx,card.params,"button")).ok
    assert sum(req.method=="POST" for req in calls) == 2


@pytest.mark.asyncio
async def test_plan_alias_recovers_existing_search_without_new_confirmation(db, monkeypatch):
    p = Product(name="ServGo", slug="servgo")
    db.add(p)
    db.commit()
    ctx = Context(db=db, product=p, account="servgo:7",
                  settings=Settings(_env_file=None, servgo_internal_key="k"*40))
    canonical = "c"*32
    alias = "b"*32
    calls = []
    def handler(req):
        calls.append(req)
        if req.url.path.endswith("/status"):
            return httpx.Response(200,json={"allowed":True,"inbox_ready":True,"smtp_ready":True,"ai_ready":True})
        assert req.method == "GET" and req.url.params["plan_id"] == alias
        return httpx.Response(200,json={"plan_id":canonical,"request_id":alias,
            "request":{"company_id":"","want":15},"starts_search":False,
            "status":"ready","search_job_id":canonical})
    monkeypatch.setattr(access,"_transport",httpx.MockTransport(handler))
    outcome, card, _ = await service.act(ctx,"start_mail_search",{"plan_id":alias})
    assert outcome.ok and card is None
    assert outcome.blocks[0]["items"][0]["params"] == {"job_id":canonical}
    assert len(calls)==2
