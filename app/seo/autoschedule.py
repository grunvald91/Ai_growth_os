"""Opt-in weekly SEO planning for any enabled company, with a legacy ServGo pilot.

The operator-wide switch defaults OFF until end-to-end acceptance. Product
activation remains independently required: no demo or unrelated company is
silently opted in. One task per scheduler tick bounds model spend.
"""
from datetime import datetime, timedelta, timezone
import json

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.domain import Artifact, Product, Task, TaskStatus
from app.seo.activation import SeoFactoryActivation, is_enabled, editorial_preferences
from app.seo.factory import AGENT, queue_factory


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _queue_locked_if_due(db: Session, product_id, *, now: datetime, interval_days: int,
                         focus: str | None = None, horizon_days: int = 7,
                         reserve_enabled: bool = False, timezone_name: str = 'Europe/Moscow',
                         publications_per_day: int = 3) -> bool:
    """Call only while holding this company's Product row lock."""
    if not is_enabled(db, product_id):
        return False
    latest_task = db.scalar(select(Task).where(
        Task.product_id == product_id, Task.assigned_agent == AGENT,
    ).order_by(Task.created_at.desc(), Task.id.desc()).limit(1))
    latest = latest_task.created_at if latest_task is not None else None
    if reserve_enabled:
        from app.seo.publishing import public_blog_ready
        from app.seo.reserve import coverage
        from app.seo.failure_guard import paused_products
        # Do not spend on another plan while the pipeline already has coverage,
        # the blog is unavailable or technical failures have tripped the breaker.
        if (not public_blog_ready(db, product_id) or product_id in paused_products(db, now)):
            return False
        reserve = coverage(db, product_id, now=now, timezone_name=timezone_name,
                           daily_limit=publications_per_day)
        if not reserve.missing_pipeline_days:
            return False
        # At most one new plan in 24h even when the stock is empty; avoid a
        # perpetual replanning loop when search suggestions yield too few topics.
        interval_days = min(interval_days, 1)
        # Recover the latest eligible validation failure once, preserving any
        # real search core and request. Keep the ordinary daily interval for
        # all other new planning work.
        if latest_task is not None and _resume_failed_plan(db, product_id, latest_task, now):
            return True
    if latest is not None and _utc(latest) > now - timedelta(days=interval_days):
        return False
    active = db.scalar(select(Task.id).where(
        Task.product_id == product_id, Task.assigned_agent == AGENT,
        Task.status.in_([TaskStatus.QUEUED, TaskStatus.RUNNING]),
    ).limit(1))
    if active is not None:
        return False
    queue_factory(db, product_id, focus=focus, horizon_days=horizon_days)
    return True


def _resume_failed_plan(db, product_id, task, now):
    from app.seo.factory import REPORT_KIND, REQUEST_KIND
    from app.seo.planner import PLAN_KIND
    from app.seo.service import KIND as CORE_KIND
    if (task.status != TaskStatus.FAILED or task.updated_at is None
            or _utc(task.updated_at) > now - timedelta(minutes=30)):
        return False
    if db.scalar(select(Task.id).where(Task.product_id == product_id,
            Task.assigned_agent == AGENT,
            Task.status.in_([TaskStatus.QUEUED, TaskStatus.RUNNING])).limit(1)):
        return False
    rows = list(db.scalars(select(Artifact).where(
        Artifact.product_id == product_id, Artifact.task_id == task.id,
        Artifact.kind.in_([REPORT_KIND, REQUEST_KIND, CORE_KIND, PLAN_KIND,
                           "seo_planner_schema_recovery", "seo_planner_reference_recovery"])
    ).order_by(Artifact.created_at.desc(), Artifact.id.desc())))
    kinds = {row.kind for row in rows}
    if (not {REPORT_KIND, REQUEST_KIND} <= kinds
            or PLAN_KIND in kinds or "seo_planner_reference_recovery" in kinds):
        return False
    report = next(row for row in rows if row.kind == REPORT_KIND)
    try:
        details = json.loads(report.content)
    except (TypeError, ValueError):
        return False
    if not isinstance(details, dict):
        return False
    plan_failure = (
        CORE_KIND in kinds and details.get("stage") == "build_plan"
        and details.get("error_code") == "plan_validation_failed"
        and details.get("plan_issue") not in {"no_fresh_clusters", "empty_company_profile"}
    )
    # PR #478 corrects bounded seed schema failures. Retry that narrow class
    # once after cooldown; generic configuration errors are not recoverable
    # evidence and must retain the normal daily interval.
    seed_failure = (
        CORE_KIND not in kinds and details.get("stage") == "prepare_queries"
        and details.get("error_code") == "invalid_data_or_configuration"
        and details.get("error") in ("ValidationError", "JSONDecodeError")
    )
    # One additional replay only for the new reference-based planner, using
    # a saved core. Never reset attempts, repeat a reference replay, or allow
    # arbitrary configuration/semantic failures to bypass the daily interval.
    reference_failure = plan_failure and details.get("plan_issue") == "query_not_in_collected_clusters"
    if reference_failure:
        marker_kind = "seo_planner_reference_recovery"
    elif (plan_failure or seed_failure) and "seo_planner_schema_recovery" not in kinds:
        marker_kind = "seo_planner_schema_recovery"
    else:
        return False
    task.status = TaskStatus.QUEUED
    db.add(Artifact(product_id=product_id, task_id=task.id,
                    kind=marker_kind, title="Bounded planner recovery",
                    content=json.dumps({"policy": 1, "report_id": str(report.id)})))
    db.commit()
    return True


def enqueue_servgo_if_due(db: Session, settings, *, now: datetime | None = None) -> bool:
    """Compatibility with the existing opt-in ServGo-only pilot.

    A manually requested 30-day plan counts towards the same weekly interval.
    """
    if not settings.seo_servgo_autorun_enabled:
        return False
    now = _utc(now or datetime.now(timezone.utc))
    product = db.scalar(select(Product.id).where(Product.slug == "servgo").with_for_update())
    if product is None:
        return False
    prefs = editorial_preferences(
        db, product, default_interval_days=settings.seo_servgo_autorun_interval_days,
        default_publications_per_day=settings.seo_publications_per_day,
        default_articles_per_day=settings.seo_articles_per_day)
    return _queue_locked_if_due(
        db, product, now=now, interval_days=prefs.autorun_interval_days,
        horizon_days=prefs.autorun_horizon_days,
        reserve_enabled=settings.seo_reserve_enabled, timezone_name=prefs.timezone_name,
        publications_per_day=prefs.publications_per_day,
        focus=("Органический трафик для продаж ServGo: вопросы владельцев сервисных "
               "организаций об онлайн-записи, расписании, автоматизации, предоплате, "
               "маркетинге и сравнении решений, без неподтверждённых обещаний."),
    )


def enqueue_enabled_if_due(db: Session, settings, *, now: datetime | None = None) -> bool:
    """Queue one due weekly plan across ALL authorized, SEO-enabled companies.

    The global feature flag defaults OFF pending production acceptance. When
    OFF, the old explicit ServGo-only pilot flag continues to work unchanged.
    Query order is deterministic, all producer paths use the same product
    lock, and the factory deduplicates a simultaneously active run.
    """
    if not settings.seo_autorun_enabled:
        return enqueue_servgo_if_due(db, settings, now=now)
    now = _utc(now or datetime.now(timezone.utc))
    enabled = list(db.scalars(select(SeoFactoryActivation.product_id).where(
        SeoFactoryActivation.enabled.is_(True),
    ).order_by(SeoFactoryActivation.changed_at, SeoFactoryActivation.product_id)))
    for product_id in enabled:
        # This lock serializes the due check with the Studio manual run and
        # the owner's opt-out. No other tenant can alter this product's work.
        locked = db.scalar(select(Product.id).where(Product.id == product_id).with_for_update())
        if locked is None:
            continue
        prefs = editorial_preferences(
            db, locked, default_interval_days=settings.seo_autorun_interval_days,
            default_publications_per_day=settings.seo_publications_per_day,
            default_articles_per_day=settings.seo_articles_per_day)
        if _queue_locked_if_due(
            db, locked, now=now, interval_days=prefs.autorun_interval_days,
            horizon_days=prefs.autorun_horizon_days,
            reserve_enabled=settings.seo_reserve_enabled, timezone_name=prefs.timezone_name,
            publications_per_day=prefs.publications_per_day,
        ):
            return True
    return False
