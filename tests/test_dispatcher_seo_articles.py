from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.core.config import Settings
from app.dispatcher import service, seo_articles
from app.dispatcher.outcome import Context
from app.dispatcher.models import DispatcherMessage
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
    due = task.due_at
    async def click(capability, label, key):
        return await service.handle_message(db, ctx, None, text=label, client_key=key, mode="chip",
            chip={"capability": capability, "label": label, "params": params})
    await click("show_seo_article", "Статья", "read-article")
    history = service.messages(db, service.open_conversation(db, p.id, ctx.account))
    choices = seo_articles.recent_seo_choices(history)
    assert choices[0]["choices"][0]["params"] == params
    response = await click("retry_seo_article", "Повтор статьи", "retry-article")
    card_block = next(b for b in response["messages"][-1]["blocks"] if b["type"] == "confirm")
    confirmation_id = card_block["confirmation_id"]
    def pending():
        return db.scalar(select(DispatcherMessage).where(DispatcherMessage.confirmation_id == confirmation_id)
                         .execution_options(populate_existing=True)).confirmation_state
    with pytest.raises(PermissionError):
        await service.confirm(db, ctx, confirmation_id, accept=True, via="voice")
    assert pending() == "pending"
    ctx.studio_role = "administrator"
    with pytest.raises(PermissionError):
        await service.confirm(db, ctx, confirmation_id, accept=True, via="button")
    assert pending() == "pending"
    ctx.studio_role = "owner"
    confirmed = await service.confirm(db, ctx, confirmation_id, accept=True, via="button")
    assert not confirmed["replayed"] and pending() == "confirmed"
    assert any(i["capability"] == "show_seo_article" and i["params"] == params
        for b in confirmed["messages"][0]["blocks"] if b["type"] == "chips" for i in b["items"])
    assert (await service.confirm(db, ctx, confirmation_id, accept=True, via="button"))["replayed"]
    db.refresh(task)
    assert task.status == TaskStatus.QUEUED
    assert task.due_at is not None and due is not None
    def utc(value):
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
    assert utc(task.due_at) == utc(due)
    assert len(list(db.scalars(select(Task)))) == 2
    assert len(list(db.scalars(select(Artifact).where(Artifact.kind == "seo_article_manual_retry")))) == 1


@pytest.mark.asyncio
async def test_seo_visibility_evidence_consistent_across_dispatcher_and_plan(db):
    from app.api.seo_plan_board import _state
    from app.api.seo_run_view import seo_article_detail
    from app.models.domain import ArtifactStatus, Publication
    from app.seo.control import create_seo_run
    from app.seo.visibility import change_article_visibility

    p = Product(name="SEO visibility", slug="dispatcher-visibility-review")
    db.add(p)
    db.commit()
    set_enabled(db, p.id, enabled=True, actor="owner")
    run = create_seo_run(db, product_id=p.id)
    plan = Artifact(product_id=p.id, task_id=run.id, kind="seo_content_plan",
                    title="Plan", content='{"items":[]}')
    db.add(plan)
    db.flush()
    task = Task(product_id=p.id, assigned_agent="content_factory",
                title=f"SEO-ARTICLE:{plan.id}:a001", status=TaskStatus.COMPLETED)
    db.add(task)
    db.flush()
    article = Artifact(product_id=p.id, task_id=task.id, kind="article",
                       title="Article", content="{}", status=ArtifactStatus.APPROVED)
    db.add(article)
    db.commit()
    ctx = Context(db=db, product=p, settings=Settings(_env_file=None), account="owner", studio_role="owner")
    params = {"task_id": str(task.id)}

    async def verify(label, state, button):
        result, _, _ = await service.act(ctx, "show_seo_article", params)
        assert result.ok and ["Публикация", label] in result.blocks[0]["rows"]
        assert any(i["capability"] == "show_seo_visibility" for b in result.blocks
                   if b["type"] == "chips" for i in b["items"]) == button
        detail = seo_article_detail(db, p.id, task.id)
        assert _state(detail)[0] == state
        run_view, _, _ = await service.act(ctx, "show_seo_run", {"task_id": str(run.id)})
        assert any(row[-1] == label for b in run_view.blocks if b["type"] == "table"
                   and b["columns"][-1] == "Публикация" for row in b["rows"])
        return detail

    await verify("Не подтверждена", "ready", False)
    article.status = ArtifactStatus.PUBLISHED
    pub = Publication(product_id=p.id, artifact_id=article.id, channel="own_site",
                      status="published", external_reference="/blog/review",
                      published_at=datetime.now(timezone.utc))
    db.add(pub)
    db.commit()
    assert (await verify("Подтверждена в БД", "published", True))["publication_path"] == "/blog/review"
    assert change_article_visibility(db, product_id=p.id, article_id=article.id, action="hide", actor="owner")
    assert (await verify("Скрыта (по БД)", "hidden", True))["publication_path"] is None
    assert change_article_visibility(db, product_id=p.id, article_id=article.id, action="restore", actor="owner")
    await verify("Подтверждена в БД", "published", True)
    # Contradictory historical records must not imply publication or expose a public link.
    db.add(Publication(product_id=p.id, artifact_id=article.id, channel="own_site",
                       status="unpublished", external_reference="/blog/old"))
    db.commit()
    assert (await verify("Расхождение записей", "mismatch", False))["publication_path"] is None
