import httpx
import pytest
from app.core.config import Settings
from app.dispatcher import service
from app.dispatcher.decision import PlannedStep
from app.dispatcher.investigation import read_params
from app.dispatcher.outcome import Context
from app.dispatcher.specialist_evidence import preflight
from app.models.domain import Product
from app.sso import access


@pytest.mark.asyncio
async def test_mail_status_live_owner_check_and_no_unscoped_fields(db, monkeypatch):
    company = Product(name="ServGo", slug="servgo")
    other = Product(name="Other", slug="other")
    db.add_all([company, other])
    db.commit()
    ctx = Context(db=db, product=company, account="servgo:7",
                  settings=Settings(_env_file=None, servgo_internal_key="k"*40))
    calls = []
    payload = {"allowed": True, "inbox_ready": True, "smtp_ready": False, "ai_ready": True,
               "campaign_totals": {"campaigns": 2, "recipients": 10, "smtp_accepted": 8,
                                   "replies": 3, "interested": 1, "delivery_unknown": 1,
                                   "secret": "PRIVATE_BODY"},
               "secret": "PRIVATE_EMAIL"}
    def handler(request):
        calls.append(request)
        assert request.url.path.endswith("/owner-mail/internal/studio/status")
        assert request.url.params["user_id"] == "7"
        assert request.headers["X-Studio-Key"] == "k"*40
        return httpx.Response(200, json=payload)
    monkeypatch.setattr(access, "_transport", httpx.MockTransport(handler))
    result, confirmation, _ = await service.act(ctx, "show_mail_status", {})
    assert result.ok and confirmation is None
    assert len(result.blocks) == 2 and "PRIVATE" not in str(result.blocks)
    payload["allowed"] = False
    assert not (await service.act(ctx, "show_mail_status", {}))[0].ok
    assert len(calls) == 2
    ctx.product = other
    assert not (await service.act(ctx, "show_mail_status", {}))[0].ok
    ctx.product = company
    ctx.account = "local-owner"
    assert not (await service.act(ctx, "show_mail_status", {}))[0].ok
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_mail_unknown_totals_and_bad_auth_fail_closed(db, monkeypatch):
    p = Product(name="ServGo", slug="servgo")
    db.add(p)
    db.commit()
    ctx = Context(db=db, product=p, account="servgo:7",
        settings=Settings(_env_file=None, servgo_internal_key="k"*40))
    payload = {"allowed": True, "inbox_ready": True, "smtp_ready": True, "ai_ready": False,
               "campaign_totals": {"campaigns": False}}
    monkeypatch.setattr(access, "_transport", httpx.MockTransport(lambda r: httpx.Response(200, json=payload)))
    result = (await service.act(ctx, "show_mail_status", {}))[0]
    assert result.ok and len(result.blocks) == 1 and "недоступны" in result.text
    payload["allowed"] = "true"
    assert not (await service.act(ctx, "show_mail_status", {}))[0].ok


def test_mail_not_in_autonomous_read_paths():
    step = PlannedStep(capability="show_mail_status")
    with pytest.raises(ValueError):
        read_params(step)
    with pytest.raises(ValueError):
        preflight([step])
    parsed, error = service._preflight_readonly_plan([step, PlannedStep(capability="show_work")])
    assert error and not parsed
