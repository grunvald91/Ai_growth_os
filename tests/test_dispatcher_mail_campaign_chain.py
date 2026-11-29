import json

import httpx
import pytest
from app.core.config import Settings
from app.dispatcher import service
from app.dispatcher.outcome import Context
from app.models.domain import Product
from app.sso import access


@pytest.mark.asyncio
async def test_mail_search_to_campaign_to_preparation(db, monkeypatch):
    p = Product(name="ServGo", slug="servgo")
    db.add(p)
    db.commit()
    ctx = Context(db=db, product=p, account="servgo:7",
                  settings=Settings(_env_file=None, servgo_internal_key="k"*40))
    job_id = "a"*32
    calls, receipt = [], {}
    def handler(req):
        calls.append(req)
        assert req.url.params["user_id"]=="7"
        if req.url.path.endswith("/progress"):
            return httpx.Response(200,json={"available":True,"job":{"id":job_id,"provider":"exa",
                "status":"done","found":3,"fit":2,"with_email":2,"ready":2}})
        if req.url.path.endswith("campaign-preview"):
            assert req.url.params["job_id"]==job_id
            return httpx.Response(200,json={"job_id":job_id,"selected":2,"fingerprint":"b"*64,
                "organizations":["One","Two"]})
        if req.url.path.endswith("campaign-create"):
            assert req.method=="POST"
            data=json.loads(req.content)
            assert data["fingerprint"]=="b"*64
            receipt.update({"job_id":job_id,"campaign_id":data["request_id"],"selected":2,
                            "added":1,"duplicates":1,"invalid":0,"excluded":0})
            return httpx.Response(200,json=receipt)
        if req.url.path.endswith("campaign-result"):
            assert req.url.params["campaign_id"]==receipt["campaign_id"]
            return httpx.Response(200,json={**receipt,"found":True})
        assert req.url.path.endswith("/preparation")
        assert req.url.params["campaign_id"]==receipt["campaign_id"]
        assert req.method=="GET"
        return httpx.Response(200,json={"campaign_id":receipt["campaign_id"],"name":"Campaign",
            "status":"draft","eligible":1,"fingerprint":"c"*64})
    monkeypatch.setattr(access,"_transport",httpx.MockTransport(handler))
    result=(await service.act(ctx,"show_mail_search",{"job_id":job_id}))[0]
    chip=result.blocks[-1]["items"][0]
    prepared=await service.handle_message(db,ctx,None,text="",client_key="mail-import",
        mode="chip",chip=chip)
    card=next(b for b in prepared["messages"][-1]["blocks"] if b["type"]=="confirm")
    assert len(calls)==2 and all(r.method=="GET" for r in calls)
    await service.confirm(db,ctx,card["confirmation_id"],accept=True)
    assert len(calls)==3
    replay=await service.confirm(db,ctx,card["confirmation_id"],accept=True)
    assert replay["replayed"] and len(calls)==3
    recovery=next(i for b in replay["messages"][0]["blocks"] if b["type"]=="chips"
        for i in b["items"] if i["capability"]=="show_mail_campaign_import")
    imported=(await service.act(ctx,recovery["capability"],recovery["params"]))[0]
    assert imported.ok
    next_chip=imported.blocks[-1]["items"][0]
    out, confirmation, _=await service.act(ctx,next_chip["capability"],next_chip["params"])
    assert confirmation and confirmation.paid and len(calls)==5
    assert sum(r.method=="POST" for r in calls)==1
    ctx.account="local-owner"
    assert not (await service.act(ctx,"show_mail_campaign_import",recovery["params"]))[0].ok
    assert len(calls)==5
