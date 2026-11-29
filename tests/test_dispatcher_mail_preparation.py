import httpx
import pytest
from app.core.config import Settings
from app.dispatcher import service
from app.dispatcher.outcome import Context
from app.models.domain import Product
from app.sso import access


@pytest.mark.asyncio
async def test_mail_preparation_confirmed_once_and_exact_progress(db, monkeypatch):
    p = Product(name="ServGo", slug="servgo")
    db.add(p)
    db.commit()
    ctx = Context(db=db, product=p, account="servgo:7",
                  settings=Settings(_env_file=None, servgo_internal_key="k"*40))
    campaign_id = "a"*32
    calls = []
    receipt = {}
    def handler(req):
        calls.append(req)
        assert req.url.params["user_id"] == "7"
        if req.url.path.endswith("preparation-campaigns"):
            return httpx.Response(200, json={"campaigns": [{"id":campaign_id,"name":"Test","status":"draft","eligible":2}]})
        assert req.url.params["campaign_id"] == campaign_id
        if req.method == "POST":
            import json
            receipt.update(json.loads(req.content))
            assert receipt["fingerprint"] == "b"*64
            return httpx.Response(200, json={"campaign_id":campaign_id,"queued":2})
        if req.url.path.endswith("preparation-progress"):
            assert req.url.params["request_id"] == receipt["request_id"]
            return httpx.Response(200, json={"found":True,"campaign_id":campaign_id,
                "request_id":receipt["request_id"],"queued":2,"status_counts":{"review":1,"draft_error":1}})
        return httpx.Response(200, json={"campaign_id":campaign_id,"name":"Test","status":"draft",
                                        "eligible":2,"fingerprint":"b"*64})
    monkeypatch.setattr(access, "_transport", httpx.MockTransport(handler))
    listed, _, _ = await service.act(ctx, "list_mail_preparation_campaigns", {})
    chip = listed.blocks[1]["items"][0]
    prepared = await service.handle_message(db, ctx, None, text="", client_key="prepare-mail",
                                           mode="chip", chip=chip)
    card = next(b for b in prepared["messages"][-1]["blocks"] if b["type"]=="confirm")
    assert len(calls)==2 and all(r.method=="GET" for r in calls)
    confirmed = await service.confirm(db, ctx, card["confirmation_id"], accept=True)
    assert len(calls)==3 and calls[-1].method=="POST"
    replay = await service.confirm(db, ctx, card["confirmation_id"], accept=True)
    assert replay["replayed"] and len(calls)==3
    recovery = next(i for b in replay["messages"][0]["blocks"] if b["type"]=="chips"
                    for i in b["items"] if i["capability"]=="show_mail_preparation")
    progress, _, _ = await service.act(ctx, recovery["capability"], recovery["params"])
    assert progress.ok and ["Готовы к проверке","1"] in progress.blocks[0]["rows"]
    ctx.account = "local-owner"
    assert not (await service.act(ctx, "list_mail_preparation_campaigns", {}))[0].ok
    assert len(calls)==4
