from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.core.config import Settings
from app.dispatcher import service, seo_queue_controls
from app.dispatcher.outcome import Context
from app.models.domain import Product, Task, TaskStatus
from app.seo.activation import set_enabled
from app.seo.control import create_seo_run


@pytest.mark.asyncio
async def test_queue_controls_confirm_scope_state_and_role(db):
    p = Product(name="First", slug="seo-control-first")
    other = Product(name="Other", slug="seo-control-other")
    db.add_all([p, other])
    db.commit()
    for product in (p, other):
        set_enabled(db, product.id, enabled=True, actor="owner")
    task = create_seo_run(db, product_id=p.id)
    foreign = create_seo_run(db, product_id=other.id)
    ctx = Context(db=db, product=p, settings=Settings(_env_file=None), account="owner", studio_role="owner")
    _, card, _ = await service.act(ctx, "cancel_seo_run", {"task_id": str(task.id)})
    assert card is not None and not card.paid
    assert task.status == TaskStatus.QUEUED
    _, foreign_card, _ = await service.act(ctx, "cancel_seo_run", {"task_id": str(foreign.id)})
    assert foreign_card is None
    assert not (await seo_queue_controls.confirm_cancel(ctx, card.params, "voice")).ok
    ctx.studio_role = "administrator"
    assert not (await seo_queue_controls.confirm_cancel(ctx, card.params, "button")).ok
    ctx.studio_role = "owner"
    task.updated_at = datetime.now(timezone.utc) - timedelta(days=1)
    db.commit()
    assert not (await seo_queue_controls.confirm_cancel(ctx, card.params, "button")).ok
    _, card, _ = await service.act(ctx, "cancel_seo_run", {"task_id": str(task.id)})
    assert (await seo_queue_controls.confirm_cancel(ctx, card.params, "button")).ok
    db.refresh(task)
    assert task.status == TaskStatus.CANCELLED
    _, retry, _ = await service.act(ctx, "retry_seo_run", {"task_id": str(task.id)})
    assert retry is not None and retry.paid
    assert (await seo_queue_controls.confirm_retry(ctx, retry.params, "button")).ok
    db.refresh(task)
    assert task.status == TaskStatus.QUEUED
    assert not (await seo_queue_controls.confirm_retry(ctx, retry.params, "button")).ok
    task.status = TaskStatus.RUNNING
    db.commit()
    _, running_card, _ = await service.act(ctx, "cancel_seo_run", {"task_id": str(task.id)})
    assert running_card is None
    assert len(list(db.scalars(select(Task)))) == 2
    db.refresh(foreign)
    assert foreign.status == TaskStatus.QUEUED
