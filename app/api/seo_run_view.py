"""Read-only SEO factory run summaries over existing task/artifact records.

No worker state mutations, retry triggers, fabricated progress percentages or
claimed provider spending. Results remain scoped to the selected product.
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import timezone
from zoneinfo import ZoneInfo
from uuid import UUID

from sqlalchemy import select, or_
from sqlalchemy.orm import Session

from app.models.domain import AgentRun, Approval, Artifact, ArtifactStatus, Publication, Task, TaskStatus
from app.seo.activation import editorial_preferences
from app.seo.failure_report import STAGES, safe_error

SEO_AGENT = "seo_factory"
SEO_KINDS = (
    "seo_factory_report", "seo_factory_request", "seo_factory_attempt",
    "semantic_core", "seo_content_plan", "seo_landing_opportunities",
    "seo_factory_stage", "seo_suggest_checkpoint",
    "seo_local_market", "seo_local_market_status",
)
SEO_STATUS_NAMES = {
    "queued": "В очереди",
    "running": "Выполняется",
    "waiting_approval": "Ожидает согласования",
    "completed": "Завершён",
    "failed": "Ошибка",
    "cancelled": "Отменён",
}


def _report_data(content: str) -> dict:
    try:
        value = json.loads(content)
    except (ValueError, TypeError):
        return {}
    return value if isinstance(value, dict) else {}


def _critic_details(article: Artifact, review: Artifact | None) -> dict:
    """Show the final critic verdict without version/hash approval gates."""
    empty = {"critic_status": "missing", "critic_findings": []}
    if review is None:
        return empty
    data = _report_data(review.content)
    status = data.get("status")
    findings = data.get("findings")
    issues = []
    if isinstance(findings, list):
        for finding in findings:
            if not isinstance(finding, dict):
                continue
            problem = finding.get("problem")
            if isinstance(problem, str) and problem.strip():
                issues.append(problem.strip()[:500])
    return {
        "critic_status": status if isinstance(status, str) and status else "missing",
        "critic_findings": issues[:3],
        "critic_findings_total": len(issues),
    }


def seo_run_summary(task: Task, artifacts: list[Artifact]) -> dict:
    kinds = {a.kind for a in artifacts}
    reports = sorted((a for a in artifacts if a.kind == "seo_factory_report"),
                     key=lambda a: a.created_at, reverse=True)
    result_reports = [_report_data(a.content) for a in reports]
    success = next((r for r in result_reports if isinstance(r.get("articles_queued"), int)
                    and r["articles_queued"] >= 0), None)
    # The last error of a currently failed/requeued task is an observation,
    # not a claim about the next retry's result.
    failure = next((r for r in result_reports if isinstance(r.get("error"), str)), {})
    stages = sorted((a for a in artifacts if a.kind == "seo_factory_stage"),
                    key=lambda a: _report_data(a.content).get("recorded_at")
                    or a.created_at.isoformat(), reverse=True)
    stage_data = _report_data(stages[0].content) if stages else {}
    checkpoints = sorted((a for a in artifacts if a.kind == "seo_suggest_checkpoint"),
                         key=lambda a: (a.created_at, a.id), reverse=True)
    checkpoint = _report_data(checkpoints[0].content) if checkpoints else {}
    source_progress = {
        engine: {
            "requests": data.get("requests", 0),
            "failed": data.get("failed", 0),
            "empty": data.get("empty", 0),
            "invalid": data.get("invalid", 0),
            "queries_found": len(data.get("queries", [])),
        }
        for engine, data in checkpoint.get("results", {}).items()
        if isinstance(data, dict)
    }
    factory_requests = sorted(
        (a for a in artifacts if a.kind == "seo_factory_request"),
        key=lambda a: (a.created_at, a.id), reverse=True)
    request_data = _report_data(factory_requests[0].content) if factory_requests else {}
    horizon = request_data.get("horizon_days")
    if horizon not in (7, 30) or isinstance(horizon, bool):
        horizon = None
    state = task.status.value if hasattr(task.status, "value") else str(task.status)
    local_rows = sorted(
        (a for a in artifacts if a.kind == "seo_local_market_status"),
        key=lambda a: (a.created_at, a.id), reverse=True)
    local_status = _report_data(local_rows[0].content) if local_rows else {}
    if "seo_local_market" in kinds and not local_status:
        local_status = {"provider": "yandex_organizations", "status": "collected"}
    from app.seo.landing import LandingOpportunities
    landing_artifacts = sorted(
        (a for a in artifacts if a.kind == "seo_landing_opportunities"),
        key=lambda a: (a.created_at, a.id), reverse=True)
    landing_pages, landing_ready = [], False
    if landing_artifacts:
        try:
            landing_plan = LandingOpportunities.model_validate_json(landing_artifacts[0].content)
            landing_pages = [candidate.model_dump(mode="json") for candidate in landing_plan.candidates]
            landing_ready = True
        except ValueError:
            pass  # Invalid/legacy artifacts are not represented as completed work.
    return {
        "id": str(task.id),
        "title": task.title,
        "status": state,
        "status_label": SEO_STATUS_NAMES.get(state, state),
        "created_at": task.created_at.isoformat() if task.created_at else None,
        "updated_at": task.updated_at.isoformat() if task.updated_at else None,
        "attempts": sum(a.kind == "seo_factory_attempt" for a in artifacts),
        "horizon_days": horizon,
        "semantic_ready": "semantic_core" in kinds,
        "plan_ready": "seo_content_plan" in kinds,
        "landing_ready": landing_ready,
        "landing_candidates_total": len(landing_pages) if landing_ready else None,
        "landing_review_ready": sum(page["status"] == "review" for page in landing_pages),
        "landing_pages": landing_pages,
        "articles_queued": success["articles_queued"] if success is not None else None,
        "articles_deferred": (success.get("articles_deferred") if success is not None else None),
        "sources_confirmed": (len(success["sources"])
                              if success is not None and isinstance(success.get("sources"), list)
                              else None),
        "last_error": failure.get("error"),
        "last_error_code": failure.get("error_code"),
        "last_error_plan_issue": failure.get("plan_issue"),
        "last_error_stage": failure.get("stage"),
        "last_error_http_status": failure.get("http_status"),
        "last_error_retryable": failure.get("retryable"),
        "current_stage": stage_data.get("stage"),
        "source_progress": source_progress,
        "local_market": local_status,
        # Task/AgentRun currently have no authoritative provider billing value.
        "cost_amount": None,
        "cost_status": "not_recorded",
        "articles": [],
    }


def seo_runs(db: Session, product_id: UUID, *, limit: int = 20,
             task_id: UUID | None = None, status: str | None = None) -> list[dict]:
    stmt = select(Task).where(Task.product_id == product_id, Task.assigned_agent == SEO_AGENT)
    if task_id is not None:
        stmt = stmt.where(Task.id == task_id)
    if status is not None:
        stmt = stmt.where(Task.status == TaskStatus(status))
    tasks = list(db.scalars(stmt.order_by(Task.created_at.desc(), Task.id.desc()).limit(limit)))
    if not tasks:
        return []
    task_ids = [task.id for task in tasks]
    parts = list(db.scalars(
        select(Artifact).where(
            Artifact.product_id == product_id,
            Artifact.task_id.in_(task_ids),
            Artifact.kind.in_(SEO_KINDS),
        ).order_by(Artifact.created_at.desc()).limit(500)
    ))
    grouped = defaultdict(list)
    for artifact in parts:
        grouped[artifact.task_id].append(artifact)
    rows = [seo_run_summary(task, grouped[task.id]) for task in tasks]
    preferences = editorial_preferences(db, product_id)
    for row in rows:
        row["timezone_name"] = preferences.timezone_name

    # The SEO factory queues article work for content_factory. Each task name
    # contains the generated plan artifact UUID (SEO-ARTICLE:<plan-uuid>:<item>).
    # Link it to the original run instead of assuming factory completion means
    # all articles are ready or published.
    plan_run = {
        str(a.id): a.task_id for a in parts
        if a.kind == "seo_content_plan" and a.task_id in task_ids
    }
    if not plan_run:
        return rows
    filters = [Task.title.like(f"SEO-ARTICLE:{plan_id}:%") for plan_id in plan_run]
    article_tasks = list(db.scalars(select(Task).where(
        Task.product_id == product_id, Task.assigned_agent == "content_factory",
        or_(*filters),
    ).order_by(Task.created_at, Task.id).limit(500)))
    by_run = _article_rows(db, product_id, article_tasks, plan_run, preferences.timezone_name)
    for row, task in zip(rows, tasks):
        row["articles"] = by_run.get(task.id, [])
    return rows


def seo_article_detail(db: Session, product_id: UUID, task_id: UUID) -> dict | None:
    """Exact lookup independent of the run list and its artifact/row limits."""
    task = db.scalar(select(Task).where(Task.id == task_id, Task.product_id == product_id,
        Task.assigned_agent == "content_factory", Task.title.like("SEO-ARTICLE:%"))
        .execution_options(populate_existing=True))
    if task is None:
        return None
    parts = task.title.split(":", 2)
    if len(parts) != 3 or not parts[2]:
        return None
    try:
        plan_id = UUID(parts[1])
    except ValueError:
        return None
    plan = db.scalar(select(Artifact).where(Artifact.id == plan_id,
        Artifact.product_id == product_id, Artifact.kind == "seo_content_plan"))
    if plan is None:
        return None
    rows = _article_rows(db, product_id, [task], {parts[1]: plan_id},
                         editorial_preferences(db, product_id).timezone_name)
    articles = rows.get(plan_id, [])
    return articles[0] if articles else None


def _article_rows(db, product_id, article_tasks, plan_run, timezone_name):
    if not article_tasks:
        return {}
    article_ids = [task.id for task in article_tasks]
    contents = list(db.scalars(select(Artifact).where(
        Artifact.product_id == product_id,
        Artifact.task_id.in_(article_ids),
        Artifact.kind.in_(["article", "content_request"]),
    ).order_by(Artifact.created_at.desc(), Artifact.id.desc())))
    finished = {}
    requests = {}
    for artifact in contents:
        if artifact.kind == "article":
            finished.setdefault(artifact.task_id, artifact)
        elif artifact.kind == "content_request":
            requests.setdefault(artifact.task_id, artifact)

    completed_ids = [a.id for a in finished.values()]
    publications = list(db.scalars(select(Publication).where(
        Publication.product_id == product_id, Publication.channel == "own_site",
        Publication.artifact_id.in_(completed_ids),
    ))) if completed_ids else []
    by_article = defaultdict(list)
    for publication in publications:
        by_article[publication.artifact_id].append(publication)
    # Ignore unstarted downstream placeholders that may repeat the error.
    failed_by_task = {}
    failed_runs = db.scalars(select(AgentRun).where(
        AgentRun.task_id.in_(article_ids), AgentRun.status.in_(("failed", "completed")),
        AgentRun.started_at.is_not(None), AgentRun.error.is_not(None), AgentRun.error != "",
    ).order_by(AgentRun.started_at.desc(), AgentRun.id.desc()))
    for run in failed_runs:
        failed_by_task.setdefault(run.task_id, run)

    retry_by_task = {}
    active_ids = [task.id for task in article_tasks if task.status in
                  (TaskStatus.QUEUED, TaskStatus.RUNNING)]
    if active_ids:
        retry_records = db.execute(select(Artifact.task_id, Artifact.kind, Artifact.created_at).where(
            Artifact.product_id == product_id, Artifact.task_id.in_(active_ids),
            Artifact.kind.in_(("seo_article_retry_scheduled", "seo_article_auto_recovery",
                               "seo_article_manual_retry")),
        ).order_by(Artifact.created_at.desc(), Artifact.id.desc()))
        for task_id, kind, created_at in retry_records:
            retry_by_task.setdefault(task_id, (kind, created_at))

    # Batch-read latest final-editor runs and reviews. No model calls, changes
    # to article status, or hidden approval decisions during page rendering.
    final_runs = list(db.scalars(select(AgentRun).where(
        AgentRun.task_id.in_(article_ids),
        AgentRun.agent_name == "marketing_editor",
    ).order_by(AgentRun.created_at.desc(), AgentRun.id.desc())))
    latest_runs = {}
    for run in final_runs:
        latest_runs.setdefault(run.task_id, run.id)
    reviews = list(db.scalars(select(Artifact).where(
        Artifact.product_id == product_id, Artifact.kind == "seo_final_review",
        Artifact.agent_run_id.in_(list(latest_runs.values())),
    ).order_by(Artifact.created_at.desc(), Artifact.id.desc()))) if latest_runs else []
    review_by_run = {}
    for review in reviews:
        review_by_run.setdefault(review.agent_run_id, review)

    approvals = list(db.scalars(select(Approval).where(
        Approval.product_id == product_id,
        Approval.artifact_id.in_(completed_ids),
        Approval.requested_by == "seo_factory",
        Approval.action_type == "publish",
    ).order_by(Approval.created_at.desc(), Approval.id.desc()))) if completed_ids else []
    approval_by_article = {}
    for approval in approvals:
        approval_by_article.setdefault(approval.artifact_id, approval)
    company_timezone = ZoneInfo(timezone_name)
    by_run = defaultdict(list)
    for task in article_tasks:
        parts_of_title = task.title.split(":", 2)
        if len(parts_of_title) < 3 or parts_of_title[1] not in plan_run:
            continue
        article = finished.get(task.id)
        source = requests.get(task.id)
        request = _report_data(source.content) if source is not None else {}
        title = article.title if article else str(request.get("topic") or "Статья в очереди")
        state = task.status.value if hasattr(task.status, "value") else str(task.status)
        critic = _critic_details(article, review_by_run.get(latest_runs.get(task.id))) if article else {
            "critic_status": "not_ready", "critic_findings": [],
        }
        approval = approval_by_article.get(article.id) if article else None
        records = by_article.get(article.id, []) if article else []
        relevant = [p for p in records if p.status in ("published", "unpublished")]
        article_marked_published = bool(article and article.status == ArtifactStatus.PUBLISHED)
        single = relevant[0] if len(records) == 1 and len(relevant) == 1 else None
        published_confirmed = bool(single and single.status == "published" and article_marked_published)
        publication_hidden = bool(single and single.status == "unpublished" and
                                  article.status == ArtifactStatus.APPROVED)
        publication_mismatch = bool((relevant or article_marked_published) and
                                    not (published_confirmed or publication_hidden))
        publish_record = single if published_confirmed else None
        failed_run = failed_by_task.get(task.id)
        retry = retry_by_task.get(task.id)
        if retry and failed_run:
            failed_at = failed_run.finished_at or failed_run.started_at
            if failed_at and failed_at > retry[1]:
                retry = None
        failure_code, failure_stage = safe_error(failed_run.error if failed_run else None)
        if failure_code in ("TimeoutError", "ReadTimeout"):
            failure_code = "timeout"
        if not failure_stage and failed_run and failed_run.agent_name in STAGES:
            failure_stage = failed_run.agent_name
        retry_kind = ("manual" if retry[0] == "seo_article_manual_retry" else "automatic") if retry else None
        brief = request.get("seo_brief") or {}
        if not isinstance(brief, dict):
            brief = {}
        by_run[plan_run[parts_of_title[1]]].append({
            **critic,
            "approval_reason": approval.reason if approval and approval.status == "pending" else None,
            "needs_fact_check": bool(_report_data(article.content).get("fact_check_required")) if article else False,
            "task_id": str(task.id),
            "title": title,
            "primary_query": str(brief.get("primary_query") or "")[:300],
            "reader_problem": str(brief.get("reader_problem") or "")[:1500],
            "task_status": state,
            "failure_code": failure_code if state == "failed" or retry else None,
            "failure_stage": failure_stage if state == "failed" or retry else None,
            "failure_at": (failed_run.finished_at.isoformat()
                           if failed_run and failed_run.finished_at and (state == "failed" or retry) else None),
            "retry_kind": retry_kind,
            "scheduled_iso": task.due_at.isoformat() if task.due_at else None,
            "scheduled_at": (
                (task.due_at.replace(tzinfo=timezone.utc) if task.due_at.tzinfo is None
                 else task.due_at).astimezone(company_timezone).strftime("%d.%m.%Y %H:%M")
                if task.due_at else None
            ),
            "article_id": str(article.id) if article else None,
            "article_status": article.status.value if article else None,
            "published_confirmed": published_confirmed,
            "publication_hidden": publication_hidden,
            "publication_mismatch": publication_mismatch,
            "publication_path": publish_record.external_reference if published_confirmed else None,
            "published_at": (
                (publish_record.published_at.replace(tzinfo=timezone.utc)
                 if publish_record.published_at.tzinfo is None
                 else publish_record.published_at).astimezone(company_timezone).strftime("%d.%m.%Y %H:%M")
                if published_confirmed and publish_record.published_at else None
            ),
        })
    return by_run
