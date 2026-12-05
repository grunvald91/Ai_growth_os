"""SEO calendar is source-backed; manual recovery never cross-writes tenants."""
import json
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api.seo_plan_board import seo_plan_board, visible_plan_run
from app.db.models import Base
from app.models.domain import AgentRun, Artifact, Product, Task, TaskStatus
from app.seo.activation import SeoFactoryActivation
from app.seo.article_retry import retry_failed_article
from app.workflows.article_contracts import ArticleProductionInput, SeoBrief


def test_seo_board_distinguishes_planned_from_actual_publication_and_escapes():
    product_id = uuid4()
    run = {
        "status": "completed", "status_label": "Завершён",
        "horizon_days": 30, "articles_queued": 3,
        "timezone_name": "Europe/Moscow",
        "updated_at": "2026-11-08T08:00:00+00:00",
        "semantic_ready": True, "plan_ready": True,
        "articles": [
            {"title": "<script>alert(1)</script>", "primary_query": "seo test",
             "scheduled_at": "09.11.2026 09:00", "scheduled_iso": "2026-11-09T06:00:00+00:00",
             "task_status": "failed", "failure_code": "invalid_article_output",
             "article_status": None, "publication_path": None, "task_id": str(uuid4())},
            {"title": "Опубликованная статья", "primary_query": "запись",
             "scheduled_at": "08.11.2026 09:00", "scheduled_iso": "2026-11-08T06:00:00+00:00",
             "task_status": "completed", "article_status": "published",
             "published_at": "08.11.2026 12:32", "publication_path": "/blog/record",
             "published_confirmed": True,
             "task_id": str(uuid4()), "article_id": str(uuid4())},
            {"title": "На согласовании", "scheduled_at": "10.11.2026 09:00",
             "scheduled_iso": "2026-11-10T06:00:00+00:00", "task_status": "completed",
             "article_status": "awaiting_approval", "publication_path": None,
             "task_id": str(uuid4()), "article_id": str(uuid4())},
        ],
    }
    page = seo_plan_board(run, product_id, autorun=False, enabled=True)
    assert "План на 30 дней" in page
    assert "запланированная дата выхода" in page and "Плановая дата выхода:" in page
    assert "Ещё не опубликована" in page
    assert "Вышла 08.11.2026 12:32" in page
    assert "Ошибка формата ответа ИИ" in page
    assert "На автоматической проверке" in page
    assert "Автопланирование: выключено" in page
    assert "Повторить генерацию" in page
    # A publication can be confirmed even if a public link is not stored.
    page_confirmed = seo_plan_board({
        **run, "articles": [{**run["articles"][1],
                             "publication_path": None, "published_confirmed": True}]
    }, product_id, autorun=False, enabled=True)
    assert "Опубликована" in page_confirmed
    assert "Вышла 08.11.2026 12:32" in page_confirmed
    assert "&lt;script&gt;" in page and "<script>" not in page
    assert page.index("Опубликованная статья") < page.index("&lt;script&gt;")



def test_board_reports_only_safe_current_failure_and_recorded_retries():
    from app.api.seo_run_view import seo_article_detail

    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    failed_at = datetime(2026, 11, 8, 8, 1, tzinfo=timezone.utc)
    marker_at = datetime(2026, 11, 8, 8, 2, tzinfo=timezone.utc)
    with Session(engine) as db:
        company = Product(name="Fixture", slug="seo-status-fixture")
        other = Product(name="Other", slug="seo-other-fixture")
        db.add_all([company, other])
        db.flush()
        plan = Artifact(product_id=company.id, kind="seo_content_plan", title="План", content="{}")
        db.add(plan)
        db.flush()
        tasks = [Task(product_id=company.id, title=f"SEO-ARTICLE:{plan.id}:a00{idx}",
                      assigned_agent="content_factory", status=status)
                 for idx, status in enumerate((TaskStatus.FAILED, TaskStatus.QUEUED, TaskStatus.RUNNING,
                                              TaskStatus.QUEUED, TaskStatus.QUEUED), 1)]
        db.add_all(tasks)
        db.flush()
        for task in tasks:
            db.add_all([
                AgentRun(task_id=task.id, agent_name="article_writer", status="failed",
                         error="provider_request_failed:article_writer:fixture-internal-message",
                         started_at=failed_at, finished_at=failed_at),
                AgentRun(task_id=task.id, agent_name="marketing_editor", status="failed",
                         error="invalid_article_output:marketing_editor:fixture-copied-error"),
            ])
        for idx, product_id, kind, created_at in (
            (1, company.id, "seo_article_retry_scheduled", marker_at),
            (2, company.id, "seo_article_manual_retry", marker_at),
            (3, other.id, "seo_article_auto_recovery", marker_at),
            (4, company.id, "seo_article_auto_recovery", datetime(2026, 11, 8, 7, tzinfo=timezone.utc)),
        ):
            db.add(Artifact(product_id=product_id, task_id=tasks[idx].id, kind=kind, title="Marker",
                            content="{}", created_at=created_at))
        db.commit()

        articles = [seo_article_detail(db, company.id, task.id) for task in tasks]
        assert [item["retry_kind"] for item in articles] == [None, "automatic", "manual", None, None]
        assert articles[0]["failure_stage"] == "article_writer"
        assert articles[0]["failure_code"] == "provider_request_failed"
        assert articles[3]["failure_code"] is None and articles[4]["failure_code"] is None
        page = seo_plan_board({"articles": articles}, company.id, autorun=True, enabled=True)
        assert "Ошибка запроса к ИИ-провайдеру" in page
        assert "Этап: Написание статьи · 08.11.2026 11:01" in page
        assert "Сейчас повтора в очереди нет." in page
        assert page.count("Автоповтор в очереди.") == 1
        assert page.count("Ручной повтор выполняется.") == 1
        assert "fixture-internal-message" not in page and "fixture-copied-error" not in page
        assert seo_article_detail(db, other.id, tasks[0].id) is None
    engine.dispose()


def test_seo_board_rejects_blog_path_as_success_without_matching_publication_evidence():
    task_id = uuid4()
    run = {
        "status": "completed", "articles_queued": 1,
        "articles": [{
            "title": "Неподтверждённый выпуск",
            "task_id": str(task_id), "article_id": str(uuid4()),
            "task_status": "completed", "article_status": "approved",
            "publication_path": "/blog/stale-record",
            "published_confirmed": False, "publication_mismatch": True,
        }],
    }
    page = seo_plan_board(run, uuid4(), autorun=False, enabled=True)
    assert "Проверить запись публикации" in page
    assert "Повторить генерацию" not in page
    assert "Опубликована" not in page
    assert "Ещё не опубликована" in page

    # A saved blog URL by itself is not an auditable publication receipt.
    run["articles"][0]["publication_mismatch"] = False
    page = seo_plan_board(run, uuid4(), autorun=False, enabled=True)
    assert "Опубликована" not in page
    assert "Текст подготовлен" in page


def test_empty_board_discloses_no_plan_or_dates():
    page = seo_plan_board(None, uuid4(), autorun=False, enabled=False)
    assert "Запусков пока нет" in page
    assert "Создать план" not in page
    assert "Опубликовано" not in page


def test_retry_reuses_original_article_only_when_failed_and_enabled():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as db:
        product = Product(name="ServGo", slug="servgo-retry-tests")
        other = Product(name="Другой", slug="other-retry-tests")
        db.add_all([product, other])
        db.flush()
        db.add(SeoFactoryActivation(
            product_id=product.id, enabled=True,
            changed_at=datetime.now(timezone.utc), changed_by="owner"))
        db.add(SeoFactoryActivation(
            product_id=other.id, enabled=True,
            changed_at=datetime.now(timezone.utc), changed_by="other-owner"))
        plan = Artifact(product_id=product.id, kind="seo_content_plan",
                        title="План", content='{"items":[]}')
        db.add(plan)
        db.flush()
        brief = SeoBrief(
            plan_item_id="a001", primary_query="онлайн запись",
            related_queries=[], stage="awareness", intent="informational",
            reader_problem="Владельцу сложно вести запись без единого календаря",
            ai_questions=["Как вести онлайн запись"], next_step="Проверить расписание")
        task = Task(product_id=product.id, title=f"SEO-ARTICLE:{plan.id}:a001",
                    assigned_agent="content_factory", status=TaskStatus.FAILED,
                    due_at=datetime(2026, 11, 3, 9, 0, tzinfo=timezone.utc))
        db.add(task)
        db.flush()
        request = ArticleProductionInput(
            product_id=product.id, task_id=task.id, topic="Как вести запись",
            channel="own_site", light=True, seo_brief=brief)
        db.add(Artifact(product_id=product.id, task_id=task.id, kind="content_request",
                        title="Request", content=request.model_dump_json()))
        db.commit()
        with pytest.raises(LookupError):
            retry_failed_article(db, product_id=other.id, task_id=task.id, actor="other")
        assert task.status == TaskStatus.FAILED
        retried = retry_failed_article(db, product_id=product.id, task_id=task.id, actor="owner")
        assert retried.id == task.id and retried.status == TaskStatus.QUEUED
        # SQLite returns naive UTC after a forced refresh; compare the instant.
        due = retried.due_at
        assert due is not None
        assert (due.replace(tzinfo=timezone.utc) if due.tzinfo is None else due.astimezone(timezone.utc)) == datetime(2026, 11, 3, 9, 0, tzinfo=timezone.utc)
        assert db.scalar(select(Artifact).where(Artifact.task_id == task.id,
            Artifact.kind == "seo_article_manual_retry")) is not None
        with pytest.raises(ValueError):
            retry_failed_article(db, product_id=product.id, task_id=task.id, actor="owner")
        assert len(list(db.scalars(select(Task)))) == 1
    engine.dispose()


def test_visible_plan_keeps_previous_calendar_during_new_build():
    previous = {"id": "older", "status": "completed", "plan_ready": True,
                "articles": [{"title": "Старая действующая статья"}]}
    latest = {"id": "new", "status": "running", "plan_ready": False}
    chosen, older = visible_plan_run([latest, previous])
    assert chosen == previous and older is True
    assert visible_plan_run([previous]) == (previous, False)
    assert visible_plan_run([latest]) == (latest, False)
    queued_plan = {"id": "newer-plan", "status": "running", "plan_ready": True,
                   "articles": []}
    assert visible_plan_run([queued_plan, previous]) == (previous, True)
    assert visible_plan_run([]) == (None, False)


def test_generic_task_retry_must_reuse_seo_owner_gate_and_reject_cancelled_jobs():
    from fastapi.testclient import TestClient
    from app.main import app
    from app.db.session import get_db
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False},
                           poolclass=StaticPool)
    Base.metadata.create_all(engine)
    with Session(engine, expire_on_commit=False) as db:
        company = Product(name="SEO", slug="retry-generic-seo")
        db.add(company)
        db.flush()
        db.add(SeoFactoryActivation(
            product_id=company.id, enabled=True,
            changed_at=datetime.now(timezone.utc), changed_by="owner"))
        plan = Artifact(product_id=company.id, kind="seo_content_plan",
                        title="SEO", content='{"items":[]}')
        db.add(plan)
        db.flush()
        task = Task(product_id=company.id,
                    title=f"SEO-ARTICLE:{plan.id}:a001",
                    assigned_agent="content_factory", status=TaskStatus.FAILED)
        cancelled = Task(product_id=company.id,
                         title=f"SEO-ARTICLE:{plan.id}:a002",
                         assigned_agent="content_factory", status=TaskStatus.CANCELLED)
        db.add_all([task, cancelled])
        db.flush()
        brief = SeoBrief(
            plan_item_id="a001", primary_query="онлайн запись",
            related_queries=[], stage="awareness", intent="informational",
            reader_problem="Как уменьшить ручную запись без выдуманных обещаний",
            ai_questions=["Как работает онлайн запись"], next_step="Посмотреть услуги")
        db.add(Artifact(product_id=company.id, task_id=task.id,
                        kind="content_request", title="Request",
                        content=ArticleProductionInput(
                            product_id=company.id, task_id=task.id,
                            topic="Программа онлайн записи",
                            channel="own_site", seo_brief=brief, light=True,
                        ).model_dump_json()))
        db.commit()

        def override():
            yield db

        app.dependency_overrides[get_db] = override
        try:
            from starlette.requests import Request
            from fastapi import HTTPException
            from app.api.content_studio import studio_retry_task
            viewer_request = Request({"type": "http", "method": "POST",
                                      "path": "/studio/seo/retry", "headers": []})
            viewer_request.state.studio_sso_role = "viewer"
            with pytest.raises(HTTPException) as denied:
                studio_retry_task(company.id, task.id, viewer_request,
                                  confirm_retry="yes", db=db)
            assert denied.value.status_code == 403
            assert task.status == TaskStatus.FAILED
            with TestClient(app) as client:
                base = f"/studio/products/{company.id}"
                bad = client.post(f"{base}/tasks/{cancelled.id}/retry",
                                  follow_redirects=False)
                assert bad.status_code == 409
                assert cancelled.status == TaskStatus.CANCELLED
                unconfirmed = client.post(f"{base}/tasks/{task.id}/retry",
                                          follow_redirects=False)
                assert unconfirmed.status_code == 409
                assert task.status == TaskStatus.FAILED
                assert not list(db.scalars(select(Artifact).where(
                    Artifact.task_id == task.id,
                    Artifact.kind == "seo_article_manual_retry")))
                first = client.post(f"{base}/tasks/{task.id}/retry",
                                    data={"confirm_retry": "yes"},
                                    follow_redirects=False)
                assert first.status_code == 303
                assert first.headers["location"] == f"{base}/seo"
                assert task.status == TaskStatus.QUEUED
                duplicate = client.post(f"{base}/tasks/{task.id}/retry",
                                        data={"confirm_retry": "yes"},
                                        follow_redirects=False)
                assert duplicate.status_code == 409
                assert len(list(db.scalars(select(Artifact).where(
                    Artifact.task_id == task.id,
                    Artifact.kind == "seo_article_manual_retry")))) == 1
        finally:
            app.dependency_overrides.clear()
    engine.dispose()
