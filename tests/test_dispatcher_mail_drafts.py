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


@pytest.mark.asyncio
async def test_batch_approval_checks_exact_result(db, monkeypatch):
    p = Product(name="ServGo", slug="servgo")
    db.add(p)
    db.commit()
    ctx = Context(db=db, product=p, account="servgo:7",
                  settings=Settings(_env_file=None, servgo_internal_key="k"*40))
    selections = [{"recipient_id":"r1","revision":"c"*64},{"recipient_id":"r2","revision":"d"*64}]
    params = mail_drafts.DraftBatchApproval(campaign_id="a"*32,request_id="b"*32,selections=selections)
    response = {"approved":2,"status":"approved"}
    calls = []
    def handler(req):
        calls.append(req)
        assert req.url.path.endswith("preparation-drafts-approve")
        assert req.url.params["user_id"] == "7"
        assert req.url.params["campaign_id"] == "a"*32
        assert req.url.params["request_id"] == "b"*32
        assert json.loads(req.content) == {"selections":selections}
        return httpx.Response(200,json=response)
    monkeypatch.setattr(access,"_transport",httpx.MockTransport(handler))
    assert await mail_drafts.approve_drafts(ctx,params) == response
    for wrong in (True,1,3):
        response["approved"] = wrong
        with pytest.raises(HTTPException) as mismatch:
            await mail_drafts.approve_drafts(ctx,params)
        assert mismatch.value.status_code == 502
    with pytest.raises(HTTPException) as duplicate:
        await mail_drafts.approve_drafts(ctx,params.model_copy(update={"selections":[params.selections[0]]*2}))
    assert duplicate.value.status_code == 422 and len(calls) == 4
    ctx.account = "local-owner"
    with pytest.raises(HTTPException) as denied:
        await mail_drafts.approve_drafts(ctx,params)
    assert denied.value.status_code == 403 and len(calls) == 4


@pytest.mark.asyncio
async def test_launch_preview_and_receipt_are_private_and_bound(db, monkeypatch):
    p = Product(name="ServGo",slug="servgo")
    db.add(p)
    db.commit()
    ctx = Context(db=db,product=p,account="servgo:7",settings=Settings(_env_file=None,servgo_internal_key="k"*40))
    cid,rid = "a"*32,"b"*32
    receipt = {"campaign_id":cid,"request_id":rid,"approved":1,"launched":True}
    calls = []
    def handler(req):
        calls.append(req)
        assert req.url.params["user_id"] == "7"
        assert req.url.params["campaign_id"] == cid
        if req.url.path.endswith("launch-preview"):
            return httpx.Response(200,json={"campaign_id":cid,"name":"Test","status":"draft","approved":1,
                "eligible":True,"sender":"sender@example.org","automation_enabled":True,"worker_alive":False,
                "fingerprint":"c"*64,"recipients":[{"company":"Test","email":"client@example.org","subject":"Subject","body":"PRIVATE"}]})
        if req.url.path.endswith("launch-result"):
            assert req.url.params["request_id"] == rid
            return httpx.Response(200,json={"found":True,**receipt})
        assert json.loads(req.content) == {"request_id":rid,"fingerprint":"c"*64,"legal_basis_confirmed":True}
        return httpx.Response(200,json=receipt)
    monkeypatch.setattr(access,"_transport",httpx.MockTransport(handler))
    preview = await mail_drafts.launch_preview(ctx,mail_drafts.LaunchRequest(campaign_id=cid))
    assert preview["eligible"] and "PRIVATE" not in str(preview)
    params = mail_drafts.LaunchCommit(campaign_id=cid,request_id=rid,fingerprint="c"*64,legal_basis_confirmed=True)
    assert await mail_drafts.launch_campaign(ctx,params) == receipt
    result = await mail_drafts.launch_result(ctx,mail_drafts.LaunchReceiptRequest(campaign_id=cid,request_id=rid))
    assert result == {"found":True,**receipt}
    ctx.account = "local-owner"
    with pytest.raises(HTTPException) as denied:
        await mail_drafts.launch_campaign(ctx,params)
    assert denied.value.status_code == 403 and len(calls) == 3


@pytest.mark.asyncio
async def test_campaign_status_pause_and_resume_contract(db, monkeypatch):
    p = Product(name="ServGo",slug="servgo")
    db.add(p)
    db.commit()
    ctx = Context(db=db,product=p,account="servgo:7",settings=Settings(_env_file=None,servgo_internal_key="k"*40))
    cid = "a"*32
    status = {"campaign_id":cid,"name":"Test","status":"running","not_before":"","revision":"c"*64,
        "automation_enabled":True,"worker_alive":False,"total":3,"status_counts":{"approved":1,"accepted":1,"unknown":1},
        "smtp_accepted":1,"replies":1,"interested":1,"delivery_unknown":1}
    def handler(req):
        assert req.url.params["user_id"] == "7"
        assert req.url.params["campaign_id"] == cid
        if req.url.path.endswith("campaign-status"):
            return httpx.Response(200,json={**status,"email":"PRIVATE"})
        if req.url.path.endswith("launch-preview"):
            return httpx.Response(200,json={"campaign_id":cid,"name":"Test","status":"paused","approved":1,
                "eligible":True,"sender":"sender@example.org","automation_enabled":True,"worker_alive":False,
                "fingerprint":"d"*64,"recipients":[{"company":"Test","email":"client@example.org","subject":"Subject"}]})
        assert req.url.path.endswith("campaign-pause")
        assert json.loads(req.content) == {"revision":"c"*64}
        return httpx.Response(200,json={"campaign_id":cid,"status":"paused"})
    monkeypatch.setattr(access,"_transport",httpx.MockTransport(handler))
    params = mail_drafts.LaunchRequest(campaign_id=cid)
    assert await mail_drafts.campaign_status(ctx,params) == status
    assert await mail_drafts.pause_campaign(ctx,mail_drafts.PauseCommit(campaign_id=cid,revision="c"*64)) == {"campaign_id":cid,"status":"paused"}
    assert (await mail_drafts.launch_preview(ctx,params))["status"] == "paused"
    status["total"] = 4
    with pytest.raises(HTTPException) as mismatch:
        await mail_drafts.campaign_status(ctx,params)
    assert mismatch.value.status_code == 502
    ctx.account = "local-owner"
    with pytest.raises(HTTPException) as denied:
        await mail_drafts.pause_campaign(ctx,mail_drafts.PauseCommit(campaign_id=cid,revision="c"*64))
    assert denied.value.status_code == 403
