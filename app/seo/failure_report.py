"""Read-only, tenant-scoped failure evidence for production SEO audits.

Never print raw exceptions, prompts, company content or provider response bodies.
The last recorded error is evidence, not proof of the current root cause.
"""
from collections import Counter
import json
from uuid import UUID

from sqlalchemy import select, func
from sqlalchemy.orm import Session

from app.models.domain import AgentRun, Artifact, Task, TaskStatus

STAGES = frozenset({
    "content_strategist", "seo_editor", "article_writer", "conversion_editor",
    "human_editor", "marketing_editor",
})
ASSEMBLY_STAGES = frozenset({
    "invalid_derivative_assembly", "invalid_marketing_editor_grounding",
    "invalid_article_assembly", "article_assembly",
})
ERROR_FAMILIES = frozenset({
    "assembly_failed", "invalid_article_output", "provider_request_failed",
    "context_preparation_failed", "article_persistence_failed", "article_stage_failed",
    "provider_transient", "TimeoutError",
    "ReadTimeout", "ProviderEmptyResponseError", "ProviderMalformedResponseError",
})


def safe_error(error: str | None) -> tuple[str, str | None]:
    """Return allowlisted codes only, never arbitrary suffixes."""
    if not error:
        return "not_recorded", None
    parts = error.removeprefix("upstream_failed:").split(":")
    family = parts[0]
    if family not in ERROR_FAMILIES:
        return "unclassified", None
    stage = parts[1] if len(parts) > 1 else None
    return family, stage if stage in STAGES | ASSEMBLY_STAGES else None


def safe_detail(error: str | None) -> tuple[str | None, str | None]:
    parts = (error or "").removeprefix("upstream_failed:").split(":")
    if len(parts) != 4 or parts[1] not in STAGES:
        return None, None
    family, _, phase, code = parts
    calls = {"initial_call", "normalize_call", "repair_call"}
    outputs = {"initial_output", "repair_output"}
    if family == "provider_request_failed" and phase in calls and (
            code in {"timeout", "transport", "empty_response", "malformed_response", "http_error"}
            or (len(code) == 8 and code.startswith(("http_4", "http_5"))
                and all(char in "0123456789" for char in code[6:]))):
        return phase, code
    if family == "invalid_article_output" and phase in outputs and code in {
            "incomplete_or_oversized", "schema_validation", "invalid_payload"}:
        return phase, code
    if family == "article_persistence_failed" and phase in calls | outputs | {"persist_review"} and code == "database_or_audit":
        return phase, code
    return None, None


def failure_report(db: Session, product_id: UUID, *, limit: int = 100) -> dict:
    """List failed SEO task evidence without writing or scheduling anything."""
    scope = (
        Task.product_id == product_id,
        Task.assigned_agent == "content_factory",
        Task.title.like("SEO-ARTICLE:%"),
        Task.status == TaskStatus.FAILED,
    )
    total = db.scalar(select(func.count()).select_from(Task).where(*scope)) or 0
    tasks = list(db.scalars(select(Task).where(*scope)
        .order_by(Task.updated_at.desc(), Task.id.desc())
        .limit(max(1, min(limit, 250)))))
    from app.seo.article_retry import recovery_blocker
    rows = []
    for task in tasks:
        runs = list(db.scalars(select(AgentRun).where(
            AgentRun.task_id == task.id,
        ).order_by(AgentRun.created_at.desc(), AgentRun.id.desc())))
        # Unstarted downstream agents may carry copies of the actual error.
        # Report the latest started run with an error; its timestamp may be
        # older than the latest attempt, so do not assert it caused this failure.
        latest = runs[0] if runs else None
        recorded = next((r for r in runs if r.error and r.started_at is not None
                         and r.status in {"failed", "completed"}), None)
        recorded_error = recorded.error if recorded else None
        family, stage = safe_error(recorded_error)
        phase, code = safe_detail(recorded_error)
        checkpoint_count = db.scalar(select(func.count()).select_from(Artifact).where(
            Artifact.product_id == product_id, Artifact.task_id == task.id,
            Artifact.kind == "content_stage_output",
        )) or 0
        article_exists = db.scalar(select(Artifact.id).where(
            Artifact.product_id == product_id, Artifact.task_id == task.id,
            Artifact.kind == "article",
        ).limit(1)) is not None
        rows.append({
            "task_id": str(task.id),
            "updated_at": task.updated_at.isoformat() if task.updated_at else None,
            "last_recorded_error_family": family,
            "last_recorded_error_phase": phase,
            "last_recorded_error_code": code,
            "last_recorded_error_stage": stage or (
                recorded.agent_name if recorded and recorded.agent_name in STAGES else None),
            "last_recorded_error_at": recorded.finished_at.isoformat()
                if recorded and recorded.finished_at else None,
            "latest_run_created_at": latest.created_at.isoformat()
                if latest and latest.created_at else None,
            "checkpoint_records": checkpoint_count,
            "article_exists": article_exists,
            "automatic_recovery_blocker": recovery_blocker(
                db, product_id=product_id, task_id=task.id),
        })
    return {
        "failed_total": total,
        "reported": len(rows),
        "truncated": total > len(rows),
        "recorded_error_families": dict(Counter(r["last_recorded_error_family"] for r in rows)),
        "reported_recovery_blockers": dict(Counter(
            r["automatic_recovery_blocker"] or "eligible" for r in rows)),
        "tasks": rows,
        "latest_planning_failure": latest_planning_failure(db, product_id),
        "semantic_evidence": semantic_evidence(db, product_id),
    }


def latest_planning_failure(db: Session, product_id: UUID) -> dict | None:
    """Expose the last factory failure, never raw provider or customer data."""
    task = db.scalar(select(Task).where(
        Task.product_id == product_id, Task.assigned_agent == "seo_factory",
    ).order_by(Task.created_at.desc(), Task.id.desc()).limit(1))
    if task is None or task.status != TaskStatus.FAILED:
        return None
    rows = db.scalars(select(Artifact).where(
        Artifact.product_id == product_id, Artifact.task_id == task.id,
        Artifact.kind == "seo_factory_report",
    ).order_by(Artifact.created_at.desc(), Artifact.id.desc()))
    allowed = {
        "stage": {"starting", "unknown", "prepare_queries", "collect_suggestions",
                  "landing_opportunities", "build_plan", "queue_articles", "completed"},
        "error_code": {"plan_validation_failed", "model_unusable_response",
            "provider_http_error", "upstream_timeout", "network_failure",
            "invalid_data_or_configuration", "internal_exception",
            "search_upstream_failures", "search_invalid_responses",
            "search_no_suggestions", "no_search_suggestions", "search_no_queries"},
        "plan_issue": {"duplicate_plan_item_id", "unknown_cluster", "cluster_stage_intent_mismatch",
            "query_not_in_collected_clusters", "duplicate_or_previously_written_query",
            "no_fresh_clusters", "empty_company_profile", "other_plan_validation"},
    }
    for row in rows:
        try:
            value = json.loads(row.content)
        except (ValueError, TypeError):
            continue
        if not isinstance(value, dict) or "error_code" not in value:
            continue
        result = {"task_id": str(task.id)}
        for key, choices in allowed.items():
            candidate = value.get(key)
            if isinstance(candidate, str):
                result[key] = candidate if candidate in choices else "unclassified"
        # The factory already persists the exception class. Expose only a
        # fixed allowlist, including for historical failures; never raw messages.
        error_type = value.get("error")
        if error_type in ("ValidationError", "ValueError", "JSONDecodeError",
                          "PlanError", "KeyError", "TypeError", "LookupError",
                          "ProviderEmptyResponseError", "ProviderMalformedResponseError",
                          "SeoSuggestionsUnavailable", "HTTPStatusError",
                          "TimeoutError", "ReadTimeout", "ConnectTimeout",
                          "ConnectError", "PermissionError", "FileNotFoundError"):
            result["error_type"] = error_type
        for key, low, high in (("attempt", 1, 100), ("http_status", 100, 599)):
            number = value.get(key)
            if type(number) is int and low <= number <= high:
                result[key] = number
        if type(value.get("retryable")) is bool:
            result["retryable"] = value["retryable"]
        return result
    return {"task_id": str(task.id), "error_code": "not_recorded"}


def semantic_evidence(db: Session, product_id: UUID) -> dict:
    """Inspect the latest factory's persisted core, not an older unrelated run.

    Counts are search suggestions, not search volumes. No query text or private
    profile is included in production logs.
    """
    from app.seo.contracts import SemanticCore
    from app.seo.clustering import normalize
    from app.seo.planner import consumer_appointment_query, planned_queries
    from app.seo.service import KIND
    task = db.scalar(select(Task).where(
        Task.product_id == product_id, Task.assigned_agent == "seo_factory",
    ).order_by(Task.created_at.desc(), Task.id.desc()).limit(1))
    if task is None:
        return {"status": "no_factory"}
    result = {"task_id": str(task.id)}
    row = db.scalar(select(Artifact).where(
        Artifact.product_id == product_id, Artifact.task_id == task.id,
        Artifact.kind == KIND,
    ).order_by(Artifact.created_at.desc(), Artifact.id.desc()).limit(1))
    if row is None:
        return {**result, "status": "no_saved_core"}
    try:
        core = SemanticCore.model_validate_json(row.content)
    except (ValueError, TypeError):
        return {**result, "status": "invalid_core"}
    queries = {normalize(q) for c in core.clusters for q in c.queries}
    taken = planned_queries(db, product_id)
    fresh = queries - taken
    consumer = {q for q in fresh if consumer_appointment_query(q)}
    result.update(status="saved_core", collected_at=core.collected_at.isoformat(),
                  seeds=len(core.seeds), clusters=len(core.clusters),
                  unique_queries=len(queries), previously_planned=len(queries & taken),
                  fresh_queries=len(fresh), direct_consumer_queries=len(consumer),
                  fresh_non_consumer_candidates=len(fresh - consumer),
                  fresh_clusters=sum(any(normalize(q) in fresh for q in c.queries)
                                     for c in core.clusters),
                  intent_clusters=dict(Counter(c.intent for c in core.clusters)),
                  sources=[s.model_dump() for s in core.sources])
    checkpoint = db.scalar(select(Artifact).where(
        Artifact.product_id == product_id, Artifact.task_id == task.id,
        Artifact.kind == "seo_suggest_checkpoint",
    ).order_by(Artifact.created_at.desc(), Artifact.id.desc()).limit(1))
    if checkpoint is None:
        result["checkpoint_status"] = "missing"
        return result
    try:
        raw = json.loads(checkpoint.content)["results"]
        by_engine = {}
        for engine in ("google", "yandex"):
            if engine not in raw:
                continue
            values = raw[engine]["queries"]
            if not isinstance(values, list) or not all(isinstance(q, str) for q in values):
                raise ValueError("invalid query list")
            by_engine[engine] = {normalize(q) for q in values if len(normalize(q)) >= 2}
        if not by_engine:
            raise ValueError("missing engine results")
    except (ValueError, TypeError, KeyError):
        result["checkpoint_status"] = "invalid"
        return result
    union = set().union(*by_engine.values())
    result.update(checkpoint_status="saved", checkpoint_unique_queries=len(union),
                  checkpoint_engine_unique={e: len(q) for e, q in by_engine.items()},
                  checkpoint_overlap=len(by_engine.get("google", set()) & by_engine.get("yandex", set())),
                  core_queries_missing_from_checkpoint=len(queries - union),
                  checkpoint_queries_missing_from_core=len(union - queries))
    return result
