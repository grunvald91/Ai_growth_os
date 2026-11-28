from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.core.config import Settings
from app.dispatcher import workflow_recovery as recovery, workflows
from app.dispatcher.decision import PlannedStep
from app.dispatcher.models import DispatcherWorkflow, DispatcherWorkflowStep
from app.dispatcher.outcome import Context
from app.dispatcher.service import open_conversation
from app.models.domain import Product, Task
from app.sso.models import StudioAccountProduct, StudioBusinessLink


def test_recovery_role_requires_current_account_and_company(db, monkeypatch):
    product = Product(name="Company", slug="recovery-role")
    db.add(product)
    db.flush()
    db.add(StudioBusinessLink(product_id=product.id, servgo_business_id=123))
    db.commit()
    settings = Settings(_env_file=None)
    monkeypatch.setattr(recovery.access, "servgo_account_active", lambda *a: True)
    monkeypatch.setattr(recovery.access, "servgo_business_roles", lambda *a: {123: "co_owner"})
    assert recovery.current_role(db, settings, "servgo:7", product.id) == "co_owner"
    assert recovery.current_role(db, settings, "local-owner", product.id) is None
    monkeypatch.setattr(recovery.access, "servgo_business_roles", lambda *a: {123: "administrator"})
    assert recovery.current_role(db, settings, "servgo:7", product.id) is None
    monkeypatch.setattr(recovery.access, "servgo_account_active", lambda *a: False)
    db.add(StudioAccountProduct(product_id=product.id, servgo_user_id=7))
    db.commit()
    assert recovery.current_role(db, settings, "servgo:7", product.id) is None


@pytest.mark.asyncio
async def test_background_recovers_only_stale_authorized_running_plans(db, monkeypatch):
    product = Product(name="Company", slug="background-recovery")
    db.add(product)
    db.commit()
    settings = Settings(_env_file=None)
    now = datetime.now(timezone.utc)
    ids = {}
    for label, account, status, age in [
        ("allowed", "servgo:7", "running", 120),
        ("denied", "servgo:8", "running", 120),
        ("fresh", "servgo:7", "running", 10),
        ("waiting", "servgo:7", "waiting_approval", 120),
        ("legacy", "operator", "running", 120),
    ]:
        conv = open_conversation(db, product.id, account)
        wf = DispatcherWorkflow(conversation_id=conv.id, product_id=product.id,
            account=account, client_key=label, status=status, revision=0,
            updated_at=now-timedelta(seconds=age))
        db.add(wf)
        db.flush()
        ctx = Context(db=db, product=product, account=account, settings=settings)
        parsed = workflows.preflight([PlannedStep(capability="show_work"),
            PlannedStep(capability="create_post", params={"topic": "Новый пост"})], ctx)
        for pos, (cap, params) in enumerate(parsed):
            db.add(DispatcherWorkflowStep(workflow_id=wf.id, position=pos,
                capability=cap, params=params, status="pending", preview={},
                result_text="", result_blocks=[]))
        ids[label] = wf.id
        db.commit()
    monkeypatch.setattr(recovery, "current_role", lambda db, s, a, p: "owner" if a=="servgo:7" else None)
    factory = sessionmaker(bind=db.get_bind(), autoflush=False)
    _, count = await recovery.recover_batch(factory, settings, now=now)
    assert count == 1
    db.expire_all()
    assert db.get(DispatcherWorkflow, ids["allowed"]).status == "waiting_approval"
    for label in ("denied", "fresh", "waiting", "legacy"):
        assert db.get(DispatcherWorkflow, ids[label]).revision == 0
    assert not list(db.scalars(select(Task)))
    _, count = await recovery.recover_batch(factory, settings, now=now)
    assert count == 0 and not list(db.scalars(select(Task)))
