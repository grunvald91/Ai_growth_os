import json

import httpx
import pytest
from fastapi import HTTPException
from app.core.config import Settings
from app.dispatcher import mail_drafts, service
from app.dispatcher.blocks import clean_blocks
from app.dispatcher.outcome import Context
from app.models.domain import Product
from app.sso import access


@pytest.mark.asyncio
async def test_mail_draft_editor_is_transient_and_scoped(db, monkeypatch):
    p = Product(name="ServGo", slug="servgo")
    db.add(p)
    db.commit()
    ctx = Context(db=db, product=p, account="servgo:7",
                  settings=Settings(_env_file=None, servgo_internal_key="k"*40))
    params = {"campaign_id":"a"*32, "request_id":"b"*32}
    calls = []
    def handler(req):
        calls.append(req)
        assert req.url.params["user_id"] == "7"
        assert req.url.params["campaign_id"] == params["campaign_id"]
        assert req.url.params["request_id"] == params["request_id"]
        if req.method == "POST":
            data = json.loads(req.content)
            assert data["revision"] == "c"*64 and data["recipient_id"] == "r1"
            if req.url.path.endswith("preparation-draft-approve"):
                assert set(data) == {"recipient_id", "revision"}
                return httpx.Response(200, json={"approved":True,"status":"approved"})
            return httpx.Response(200, json={"saved":True,"status":"review"})
        if req.url.path.endswith("preparation-progress"):
            return httpx.Response(200, json={**params,"found":True,"queued":1,"status_counts":{"review":1}})
        return httpx.Response(200, json={**params,"editable":True,"drafts":[
            {"id":"r1","company":"Test","subject":"Subject","body":"PRIVATE_MAIL_BODY",
             "status":"approved","revision":"c"*64,"email":"PRIVATE_EMAIL"}]})
    monkeypatch.setattr(access, "_transport", httpx.MockTransport(handler))
    result = (await service.act(ctx, "show_mail_preparation", params))[0]
    blocks = clean_blocks(result.blocks)
    assert blocks[-1] == {"type":"mail_drafts", **params}
    assert "PRIVATE" not in str(blocks)
    assert len(calls)==1
    drafts = await mail_drafts.read_drafts(ctx, mail_drafts.DraftRequest(**params))
    assert drafts["drafts"][0]["body"] == "PRIVATE_MAIL_BODY"
    assert "PRIVATE_EMAIL" not in str(drafts)
    edit = mail_drafts.DraftEdit(**params, recipient_id="r1", revision="c"*64,
        subject="New subject", body="New body long enough to save a draft")
    assert (await mail_drafts.save_draft(ctx, edit))["status"]=="review"
    approval = mail_drafts.DraftApproval(**params, recipient_id="r1", revision="c"*64)
    assert (await mail_drafts.approve_draft(ctx, approval)) == {"approved":True,"status":"approved"}
    assert len(calls)==4
    ctx.account = "local-owner"
    with pytest.raises(HTTPException) as denied:
        await mail_drafts.read_drafts(ctx, mail_drafts.DraftRequest(**params))
    assert denied.value.status_code==403 and len(calls)==4
    with pytest.raises(HTTPException) as denied_approval:
        await mail_drafts.approve_draft(ctx, approval)
    assert denied_approval.value.status_code==403 and len(calls)==4
