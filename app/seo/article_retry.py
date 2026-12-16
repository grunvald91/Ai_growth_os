"""Explicit, tenant-scoped retry of a failed SEO article from an existing plan.

This is not an automatic factory restart. The original SEO brief and task ID
are retained so the worker reuses its safety, quota and critic checks.
"""
import json
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from app.models.domain import AgentRun, Artifact, Product, Task, TaskStatus
from app.seo.activation import is_enabled, require_enabled
from app.seo.queue import SEO_TASK_PREFIX
from app.workflows.article_contracts import ArticleProductionInput


def retry_failed_article(db: Session, *, product_id: UUID, task_id: UUID,
                         actor: str, expected_updated_at: str | None = None) -> Task:
    return _retry(db, product_id=product_id, task_id=task_id, actor=actor, automatic=False,
                  expected_updated_at=expected_updated_at)


def inspect_failed_article(db: Session, *, product_id: UUID, task_id: UUID) -> Task:
    """Read-only preview of the manual retry gates, not automatic-recovery eligibility."""
    return _retry(db, product_id=product_id, task_id=task_id, actor="preview",
                  automatic=False, inspect_only=True)


AUTO_RECOVERY = "seo_article_auto_recovery"


class RecoveryBlocked(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def recovery_blocker(db: Session, *, product_id: UUID, task_id: UUID) -> str | None:
    """Inspect the same recovery gates without locks, mutations or model calls."""
    try:
        _retry(db, product_id=product_id, task_id=task_id, actor="audit",
               automatic=True, inspect_only=True)
    except RecoveryBlocked as exc:
        return exc.code
    except LookupError:
        return "not_found"
    except ValueError:
        return "not_eligible"
    return None


def _retry(db: Session, *, product_id: UUID, task_id: UUID, actor: str,
           automatic: bool, inspect_only: bool = False,
           expected_updated_at: str | None = None) -> Task:
    # The same company lock serializes this operator action with SEO opt-out.
    product_query = select(Product.id).where(Product.id == product_id)
    if db.scalar(product_query if inspect_only else product_query.with_for_update()) is None:
        raise LookupError("Компания не найдена")
    if not is_enabled(db, product_id):
        raise RecoveryBlocked("seo_disabled", "SEO-завод выключен для этой компании. Подключите его в разделе SEO-завод.")
    require_enabled(db, product_id)
    task_query = select(Task).where(
        Task.id == task_id, Task.product_id == product_id,
        Task.assigned_agent == "content_factory",
        Task.title.like(f"{SEO_TASK_PREFIX}%"),
    )
    task = db.scalar((task_query if inspect_only else task_query.with_for_update())
                     .execution_options(populate_existing=True))
    if task is None:
        raise LookupError("Задание SEO-статьи не найдено")
    if expected_updated_at is not None and task.updated_at.isoformat() != expected_updated_at:
        raise RecoveryBlocked("stale_card", "Задание изменилось. Проверьте его снова")
    if task.status != TaskStatus.FAILED:
        raise RecoveryBlocked("not_failed", "Повторить можно только статью со статусом ошибки")
    parts = task.title.split(":", 2)
    if len(parts) != 3:
        raise RecoveryBlocked("invalid_plan_reference", "Некорректная ссылка на SEO-план")
    try:
        plan_id = UUID(parts[1])
    except ValueError:
        raise RecoveryBlocked("invalid_plan_reference", "Некорректная ссылка на SEO-план") from None
    plan = db.scalar(select(Artifact.id).where(
        Artifact.id == plan_id, Artifact.product_id == product_id,
        Artifact.kind == "seo_content_plan",
    ))
    request = db.scalar(select(Artifact).where(
        Artifact.product_id == product_id, Artifact.task_id == task.id,
        Artifact.kind == "content_request",
    ))
    if plan is None or request is None:
        raise RecoveryBlocked("missing_plan_or_request", "Не найден исходный SEO-план или задание статьи")
    try:
        original = ArticleProductionInput.model_validate_json(request.content)
    except (ValueError, TypeError):
        raise RecoveryBlocked("invalid_request_schema", "Исходные данные статьи не прошли проверку") from None
    if (original.product_id != product_id or original.task_id not in (None, task.id)
            or original.seo_brief is None
            or original.seo_brief.plan_item_id != parts[2]
            or original.channel != "own_site" or not original.light
            or original.produce_ready_assets):
        raise RecoveryBlocked("request_plan_mismatch", "Задание не соответствует исходному SEO-плану")
    # Every retry entry point (owner, dispatcher and automatic worker) must
    # respect the same topic guard. A newer plan can cover a failed old slot.
    from app.seo.planner import consumer_appointment_query, planned_queries
    from app.seo.publishing import publication_query_key
    from app.models.domain import Publication
    from app.workflows.article_contracts import ArticleArtifact

    query = original.seo_brief.primary_query
    key_for = publication_query_key(db, product_id)
    key = key_for(query)
    product = db.get(Product, product_id)
    if not key:
        raise RecoveryBlocked("invalid_topic", "Некорректная тема SEO-статьи")
    if product.slug == "servgo" and consumer_appointment_query(query):
        raise RecoveryBlocked("consumer_intent", "Тема не соответствует целевой аудитории ServGo")
    if key in {key_for(q) for q in planned_queries(db, product_id)}:
        raise RecoveryBlocked("topic_already_covered", "Тема уже есть в плане или публикациях")
    # Editorial changes may update the actual primary query independently
    # of the old brief. Match the published article's current SEO query too.
    for published in db.scalars(select(Artifact).join(
            Publication, Publication.artifact_id == Artifact.id).where(
            Artifact.product_id == product_id, Artifact.kind == "article",
            Publication.product_id == product_id, Publication.channel == "own_site",
            Publication.status == "published")):
        try:
            article = ArticleArtifact.model_validate_json(published.content)
        except (ValueError, TypeError):
            continue
        if key_for(article.seo.primary_query) == key:
            raise RecoveryBlocked("topic_already_covered", "Тема уже есть в публикациях")
    # A finished artifact must never be generated a second time under its ID.
    article = db.scalar(select(Artifact.id).where(
        Artifact.product_id == product_id, Artifact.task_id == task.id,
        Artifact.kind == "article",
    ).limit(1))
    if article is not None:
        raise RecoveryBlocked("article_exists", "Для этого задания уже существует статья; проверьте её статус")
    if db.scalar(select(exists().where(
            AgentRun.task_id == task.id, AgentRun.status == "running"))):
        raise RecoveryBlocked("agent_still_running", "Исполнитель статьи ещё работает")
    if automatic:
        from app.seo.failure_guard import paused_products
        from app.seo.failure_report import safe_detail, safe_error
        from app.seo.schedule import db_time
        now = datetime.now(timezone.utc)
        cutoff = db_time(db, now - timedelta(minutes=30))
        if product_id in paused_products(db, now):
            raise RecoveryBlocked("failure_circuit_breaker", "Automatic recovery paused")
        # An old manual attempt must not permanently prevent a newer bounded
        # automatic repair. Recent owner retries retain their cooldown, and
        # AUTO_RECOVERY still permits at most one automatic repair per task.
        if db.scalar(select(exists().where(
            Artifact.product_id == product_id, Artifact.task_id == task.id,
            Artifact.kind == "seo_article_manual_retry",
            Artifact.created_at >= cutoff,
        ))):
            raise RecoveryBlocked("manual_retry_cooldown", "Recent owner retry; wait for cooldown")
        if db.scalar(select(exists().where(
            Artifact.product_id == product_id, Artifact.kind == AUTO_RECOVERY,
            Artifact.task_id == task.id,
        ))):
            raise RecoveryBlocked("recovery_attempt_exhausted", "Automatic recovery already attempted")
        if db.scalar(select(exists().where(
            Artifact.product_id == product_id, Artifact.kind == AUTO_RECOVERY,
            Artifact.created_at >= cutoff,
        ))):
            raise RecoveryBlocked("recovery_company_cooldown", "Automatic recovery cooling down")
        if task.updated_at is None or (
                task.updated_at.replace(tzinfo=timezone.utc) if task.updated_at.tzinfo is None
                else task.updated_at) > now - timedelta(minutes=30):
            raise RecoveryBlocked("recent_failure", "Recent failure; wait for cooldown")
        latest = db.scalar(select(AgentRun).where(
            AgentRun.task_id == task.id, AgentRun.started_at.is_not(None),
        ).order_by(AgentRun.started_at.desc(), AgentRun.id.desc()).limit(1))
        family, stage = safe_error(latest.error if latest else None)
        # One bounded replay of known validation failures; all grounding,
        # critic and publication checks still run. The historical marketing
        # editor grounding failure must not be left outside recovery.
        eligible = ((family == "invalid_article_output" and stage in {
            "content_strategist", "seo_editor", "article_writer", "conversion_editor",
            "human_editor", "marketing_editor"}) or
            (family == "assembly_failed" and stage == "invalid_marketing_editor_grounding"))
        # Recover an interrupted handoff from the existing transient retry
        # policy, not an additional provider retry. Require a recorded first
        # start and no scheduled retry; historical generic errors are not proof.
        if latest and family == "provider_request_failed":
            _, code = safe_detail(latest.error)
            starts = list(db.scalars(select(Artifact.id).where(
                Artifact.product_id == product_id, Artifact.task_id == task.id,
                Artifact.kind == "seo_article_started",
            ).limit(2)))
            scheduled_retry = db.scalar(select(exists().where(
                Artifact.product_id == product_id, Artifact.task_id == task.id,
                Artifact.kind == "seo_article_retry_scheduled",
            )))
            envelope_error = code in {"malformed_response", "empty_response"}
            transient_error = code in {"timeout", "transport", "http_408",
                                       "http_502", "http_503", "http_504"}
            eligible = envelope_error or (transient_error and bool(starts))
            if eligible and (len(starts) >= 2 or scheduled_retry):
                raise RecoveryBlocked("provider_retry_exhausted",
                                      "Existing provider retry budget has been used")
        if (latest is None or latest.status not in {"failed", "completed"}
                or latest.finished_at is None or not eligible):
            raise RecoveryBlocked("failure_evidence_not_eligible", "Failure is not eligible for automatic schema recovery")
    if inspect_only:
        return task
    # Requeued tasks are subject to the usual per-company daily limits,
    # original article grounding, and final critic validation.
    task.status = TaskStatus.QUEUED
    # Preserve the original SEO calendar: a retry is not a new plan slot.
    # Failed articles had already reached their due date in the worker.
    # Old legacy tasks without any slot remain runnable immediately.
    if task.due_at is None:
        task.due_at = datetime.now(timezone.utc)
    db.add(Artifact(
        product_id=product_id, task_id=task.id, kind=AUTO_RECOVERY if automatic else "seo_article_manual_retry",
        title="Повтор генерации SEO-статьи",
        content=json.dumps({
            "trigger": "automatic_schema_recovery" if automatic else "owner", "actor": actor[:200],
            "requested_at": datetime.now(timezone.utc).isoformat(),
            "plan_id": str(plan_id),
        }, ensure_ascii=False),
    ))
    db.commit()
    return task


def recover_failed_schema_once(db: Session, *, enabled: bool) -> int:
    """Requeue at most one old schema failure per worker tick, without bypassing gates."""
    if not enabled:
        return 0
    from app.seo.activation import enabled_product_ids
    from app.seo.schedule import db_time
    from sqlalchemy.orm import aliased
    products = enabled_product_ids(db)
    if not products:
        return 0
    marker = aliased(Artifact)
    cutoff = db_time(db, datetime.now(timezone.utc) - timedelta(minutes=30))
    candidates = list(db.execute(select(Task.product_id, Task.id).where(
        Task.product_id.in_(products), Task.status == TaskStatus.FAILED,
        Task.assigned_agent == "content_factory", Task.title.like(f"{SEO_TASK_PREFIX}%"),
        Task.updated_at <= cutoff,
        ~exists(select(marker.id).where(
            marker.product_id == Task.product_id, marker.kind == AUTO_RECOVERY,
            (marker.task_id == Task.id) | (marker.created_at >= cutoff))),
    ).order_by(Task.updated_at, Task.id)))
    for product_id, task_id in candidates:
        try:
            _retry(db, product_id=product_id, task_id=task_id,
                   actor="seo_worker", automatic=True)
            return 1
        except (LookupError, ValueError):
            db.rollback()
    return 0
