"""Failed SEO backlog reconciliation, without running a provider."""
from datetime import datetime, timezone
import json

import pytest
from sqlalchemy import select

from app.models.domain import AgentRun, Artifact, Product, Task, TaskStatus
from app.seo.backlog import CANCEL_KIND, failed_articles, resolve_failed_article
from app.seo.article_retry import RecoveryBlocked, inspect_failed_article, recovery_blocker, retry_failed_article
from app.seo.contracts import PlanItem, SeoContentPlan
from app.workflows.article_contracts import ArticleProductionInput, SeoBrief
from test_seo_factory import env  # noqa: F401


def make_task(db, pid, query, status=TaskStatus.FAILED):
    item = PlanItem(id="a001", cluster_ids=["c001"], primary_query=query,
                    working_title="Статья: " + query, stage="awareness",
                    intent="informational", reader_problem="Владельцу требуется удобный рабочий процесс",
                    ai_questions=["Как решить задачу"], next_step="Изучить варианты")
    plan = Artifact(product_id=pid, kind="seo_content_plan", title="План",
                    content=SeoContentPlan(items=[item]).model_dump_json())
    db.add(plan)
    db.flush()
    task = Task(product_id=pid, title=f"SEO-ARTICLE:{plan.id}:{item.id}",
                assigned_agent="content_factory", status=status,
                due_at=datetime(2026, 12, 2, 12, tzinfo=timezone.utc))
    db.add(task)
    db.flush()
    brief = SeoBrief(plan_item_id=item.id, primary_query=query, related_queries=[],
                     stage=item.stage, intent=item.intent, reader_problem=item.reader_problem,
                     ai_questions=item.ai_questions, next_step=item.next_step)
    db.add(Artifact(product_id=pid, task_id=task.id, kind="content_request",
                    title="Запрос", content=ArticleProductionInput(
                        product_id=pid, task_id=task.id, topic=item.working_title,
                        channel="own_site", light=True, seo_brief=brief).model_dump_json()))
    db.commit()
    db.expire_all()
    return task


def resolve(db, pid, task, action):
    return resolve_failed_article(db, product_id=pid, task_id=task.id,
        expected_updated_at=task.updated_at.isoformat(), action=action, actor="fixture-owner")


def test_matching_active_plan_blocks_retry_and_allows_explicit_duplicate_cancellation(env):
    factory, _, pid = env
    with factory() as db:
        failed = make_task(db, pid, "CRM для салона красоты")
        active = make_task(db, pid, "CRM для салона красоты", TaskStatus.QUEUED)
        marker = Artifact(product_id=pid, task_id=failed.id, kind="content_stage_output",
                          title="checkpoint", content="{}")
        db.add(marker)
        db.commit()
        db.expire_all()
        rows = failed_articles(db, pid)
        assert len(rows) == 1
        assert rows[0]["recommendation"] == "current_plan"
        assert rows[0]["successors"][0]["task_id"] == active.id
        assert rows[0]["successors"][0]["article_states"] == []
        with pytest.raises(ValueError):
            resolve(db, pid, failed, "retry")
        db.rollback()
        assert failed.status == TaskStatus.FAILED
        assert resolve(db, pid, failed, "duplicate") == "cancelled"
        assert active.status == TaskStatus.QUEUED
        assert failed_articles(db, pid) == []
        assert db.get(Artifact, marker.id) is not None
        audit = db.scalar(select(Artifact).where(Artifact.task_id == failed.id,
                                                Artifact.kind == CANCEL_KIND))
        assert json.loads(audit.content)["matching_tasks"] == [str(active.id)]
        with pytest.raises(ValueError):
            resolve(db, pid, failed, "duplicate")


def test_unique_task_retry_uses_original_task_and_schedule(env):
    factory, _, pid = env
    with factory() as db:
        failed = make_task(db, pid, "Управление загрузкой мастеров")
        due = failed.due_at
        assert failed_articles(db, pid)[0]["recommendation"] == "retry"
        with pytest.raises(ValueError):
            resolve(db, pid, failed, "duplicate")
        db.rollback()
        assert resolve(db, pid, failed, "retry") == "queued"
        assert failed.status == TaskStatus.QUEUED
        assert failed.due_at == due
        assert db.scalar(select(Artifact).where(Artifact.task_id == failed.id,
            Artifact.kind == "seo_article_manual_retry")) is not None


def test_foreign_stale_and_existing_work_cannot_be_cancelled(env):
    factory, _, pid = env
    with factory() as db:
        other = Product(name="Other", slug="backlog-other")
        db.add(other)
        db.commit()
        failed = make_task(db, pid, "CRM для студии")
        foreign = make_task(db, other.id, "CRM для студии", TaskStatus.QUEUED)
        assert failed_articles(db, pid)[0]["recommendation"] == "retry"
        with pytest.raises(LookupError):
            resolve(db, other.id, failed, "outdated")
        db.rollback()
        with pytest.raises(ValueError):
            resolve_failed_article(db, product_id=pid, task_id=failed.id,
                expected_updated_at="stale", action="outdated", actor="owner")
        db.rollback()
        db.add(AgentRun(task_id=failed.id, agent_name="article_writer", status="running"))
        db.commit()
        db.expire_all()
        assert failed_articles(db, pid)[0]["recommendation"] == "existing_work"
        with pytest.raises(ValueError):
            resolve(db, pid, failed, "outdated")
        db.rollback()
        assert foreign.status == TaskStatus.QUEUED
        assert failed.status == TaskStatus.FAILED


def test_owner_can_close_unusable_request_but_not_task_with_article(env):
    factory, _, pid = env
    with factory() as db:
        failed = make_task(db, pid, "CRM для студии")
        request = db.scalar(select(Artifact).where(Artifact.task_id == failed.id,
                                                   Artifact.kind == "content_request"))
        request.content = "{}"
        db.commit()
        db.expire_all()
        assert failed_articles(db, pid)[0]["recommendation"] == "invalid_request"
        assert resolve(db, pid, failed, "outdated") == "cancelled"
        another = make_task(db, pid, "Управление загрузкой")
        db.add(Artifact(product_id=pid, task_id=another.id, kind="article",
                        title="Existing article", content="{}"))
        db.commit()
        db.expire_all()
        assert failed_articles(db, pid)[0]["can_cancel"] is False
        with pytest.raises(ValueError):
            resolve(db, pid, another, "outdated")
        db.rollback()
        assert another.status == TaskStatus.FAILED


def test_all_retry_entry_points_reject_topic_covered_by_new_plan(env):
    factory, _, pid = env
    with factory() as db:
        failed = make_task(db, pid, "CRM для салона красоты")
        successor = make_task(db, pid, "CRM для салона красоты", TaskStatus.QUEUED)
        for retry in (inspect_failed_article, retry_failed_article):
            kwargs = {"actor": "fixture-owner"} if retry is retry_failed_article else {}
            with pytest.raises(RecoveryBlocked) as exc:
                retry(db, product_id=pid, task_id=failed.id, **kwargs)
            assert exc.value.code == "topic_already_covered"
            db.rollback()
        assert recovery_blocker(db, product_id=pid, task_id=failed.id) == "topic_already_covered"
        assert failed.status == TaskStatus.FAILED
        assert successor.status == TaskStatus.QUEUED
        assert not list(db.scalars(select(Artifact).where(
            Artifact.task_id == failed.id,
            Artifact.kind.in_(("seo_article_manual_retry", "seo_article_auto_recovery")))))
