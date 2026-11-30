from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.core.config import Settings
from app.dispatcher import service, seo_articles
from app.dispatcher.outcome import Context
from app.models.domain import Artifact, Product, Task, TaskStatus
from app.seo.activation import set_enabled
from app.workflows.article_contracts import ArticleProductionInput, SeoBrief


@pytest.mark.asyncio
async def test_exact_seo_article_and_confirmed_retry(db):
    p = Product(name="SEO", slug="dispatcher-article")
    other = Product(name="Other", slug="dispatcher-article-other")
    db.add_all([p, other])
    db.commit()
    set_enabled(db, p.id, enabled=True, actor="owner")
    plan = Artifact(product_id=p.id, kind="seo_content_plan", title="Plan", content='{"items":[]}')
    db.add(plan)
    db.flush()
    task = Task(product_id=p.id, assigned_agent="content_factory",
                title=f"SEO-ARTICLE:{plan.id}:a001", status=TaskStatus.FAILED,
                due_at=datetime(2026, 11, 3, 9, 0, tzinfo=timezone.utc))
    foreign = Task(product_id=other.id, assigned_agent="content_factory",
                   title=f"SEO-ARTICLE:{plan.id}:a001", status=TaskStatus.FAILED)
    db.add_all([task, foreign])
    db.flush()
    brief = SeoBrief(plan_item_id="a001", primary_query="онлайн запись",
        related_queries=[], stage="awareness", intent="informational",
        reader_problem="Владельцу сложно вести запись без единого календаря",
        ai_questions=["Как вести онлайн запись"], next_step="Проверить расписание")
    request = ArticleProductionInput(product_id=p.id, task_id=task.id, topic="Как вести запись",
                                     channel="own_site", light=True, seo_brief=brief)
    db.add(Artifact(product_id=p.id, task_id=task.id, kind="content_request",
                    title="Request", content=request.model_dump_json()))
    db.commit()
    ctx = Context(db=db, product=p, settings=Settings(_env_file=None), account="owner", studio_role="owner")
    params = {"task_id": str(task.id)}
    view, _, _ = await service.act(ctx, "show_seo_article", params)
    assert view.ok and ["Публикация", "Не подтверждена"] in view.blocks[0]["rows"]
    bad, _, _ = await service.act(ctx, "show_seo_article", {"task_id": str(foreign.id)})
    assert bad.no_data
    _, card, _ = await service.act(ctx, "retry_seo_article", params)
    assert card is not None and card.paid and task.status == TaskStatus.FAILED
    assert not list(db.scalars(select(Artifact).where(Artifact.kind == "seo_article_manual_retry")))
    assert not (await seo_articles.confirm_retry(ctx, card.params, "voice")).ok
    ctx.studio_role = "administrator"
    assert not (await seo_articles.confirm_retry(ctx, card.params, "button")).ok
    ctx.studio_role = "owner"
    task.updated_at = datetime.now(timezone.utc) - timedelta(days=1)
    db.commit()
    assert not (await seo_articles.confirm_retry(ctx, card.params, "button")).ok
    _, card, _ = await service.act(ctx, "retry_seo_article", params)
    due = task.due_at
    assert (await seo_articles.confirm_retry(ctx, card.params, "button")).ok
    db.refresh(task)
    assert task.status == TaskStatus.QUEUED
    assert task.due_at is not None and due is not None
    def utc(value):
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
    assert utc(task.due_at) == utc(due)
    assert not (await seo_articles.confirm_retry(ctx, card.params, "button")).ok
    assert len(list(db.scalars(select(Task)))) == 2
    assert len(list(db.scalars(select(Artifact).where(Artifact.kind == "seo_article_manual_retry")))) == 1
