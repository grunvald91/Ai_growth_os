"""Read-only ServGo backlog triage; stdout contains no unpublished topics or raw errors."""
from collections import Counter, defaultdict
import json

from sqlalchemy import select, text
from app.db.session import SessionLocal
from app.models.domain import AgentRun, Artifact, ArtifactStatus, Product, Publication, Task, TaskStatus
from app.seo.article_retry import inspect_failed_article, recovery_blocker, RecoveryBlocked
from app.seo.failure_report import failure_report
from app.seo.planner import consumer_appointment_query, servgo_query_topic
from app.seo.contracts import SeoContentPlan
from app.workflows.article_contracts import ArticleArtifact, ArticleProductionInput

with SessionLocal() as db:
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SET TRANSACTION READ ONLY"))
    company = db.scalar(select(Product).where(Product.slug == "servgo"))
    if company is None:
        raise RuntimeError("ServGo not found")
    pid = company.id
    tasks = list(db.scalars(select(Task).where(
        Task.product_id == pid, Task.assigned_agent == "content_factory",
        Task.title.like("SEO-ARTICLE:%"), Task.status == TaskStatus.FAILED,
    ).order_by(Task.updated_at, Task.id)))
    published_keys = set()
    for row in db.scalars(select(Artifact).join(Publication, Publication.artifact_id == Artifact.id).where(
            Artifact.product_id == pid, Artifact.kind == "article",
            Artifact.status == ArtifactStatus.PUBLISHED,
            Publication.product_id == pid, Publication.channel == "own_site",
            Publication.status == "published")):
        try:
            article = ArticleArtifact.model_validate_json(row.content)
            published_keys.add(servgo_query_topic(article.seo.primary_query))
        except (ValueError, TypeError):
            continue
    # Resolve actual successor task IDs instead of relying on the planner's
    # aggregate exclusion set. A completed task without a usable article is
    # not proof that the old task can be discarded.
    by_title = {t.title: t for t in db.scalars(select(Task).where(
        Task.product_id == pid, Task.assigned_agent == "content_factory",
        Task.title.like("SEO-ARTICLE:%"), Task.status.in_([
            TaskStatus.QUEUED, TaskStatus.RUNNING, TaskStatus.WAITING_APPROVAL,
            TaskStatus.COMPLETED]))))}
    successors = defaultdict(list)
    for plan in db.scalars(select(Artifact).where(
            Artifact.product_id == pid, Artifact.kind == "seo_content_plan")):
        try:
            items = SeoContentPlan.model_validate_json(plan.content).items
        except (ValueError, TypeError):
            continue
        for item in items:
            other = by_title.get(f"SEO-ARTICLE:{plan.id}:{item.id}")
            if other is None:
                continue
            key = servgo_query_topic(item.primary_query)
            if not key:
                continue
            article_states = []
            for article in db.scalars(select(Artifact).where(
                    Artifact.product_id == pid, Artifact.task_id == other.id,
                    Artifact.kind == "article")):
                try:
                    parsed = ArticleArtifact.model_validate_json(article.content)
                except (ValueError, TypeError):
                    continue
                if servgo_query_topic(parsed.seo.primary_query) == key:
                    article_states.append(article.status.value)
            successors[key].append({"task_id": str(other.id),
                "status": other.status.value, "article_states": sorted(set(article_states))})
    evidence = {r["task_id"]: r for r in failure_report(db, pid, limit=250)["tasks"]}
    rows = []
    for task in tasks:
        requests = list(db.scalars(select(Artifact).where(
            Artifact.product_id == pid, Artifact.task_id == task.id,
            Artifact.kind == "content_request").limit(2)))
        code = None
        matches = []
        try:
            if len(requests) != 1:
                raise ValueError("ambiguous request")
            request = ArticleProductionInput.model_validate_json(requests[0].content)
            if (request.product_id != pid or request.task_id not in (None, task.id)
                    or request.seo_brief is None):
                raise ValueError("invalid scope")
            query = request.seo_brief.primary_query
            key = servgo_query_topic(query)
            if not key:
                raise ValueError("missing query")
        except (ValueError, TypeError):
            code = "review_invalid_request"
        blocker = None
        if code is None:
            try:
                inspect_failed_article(db, product_id=pid, task_id=task.id)
            except RecoveryBlocked as exc:
                blocker = exc.code
            except (LookupError, ValueError):
                blocker = "not_eligible"
            if blocker in {"article_exists", "agent_still_running"}:
                code = "review_existing_work"
            elif blocker:
                code = "review_blocked"
            elif key in published_keys:
                code = "cancel_candidate_published_duplicate"
            elif consumer_appointment_query(query):
                code = "cancel_candidate_consumer_intent"
            else:
                matches = successors.get(key, [])
                if matches:
                    code = "review_successor"
                else:
                    code = "resume_candidate"
        ev = evidence.get(str(task.id), {})
        rows.append({"task_id": str(task.id), "updated_at": task.updated_at.isoformat(),
                     "recommendation": code, "manual_retry_blocker": blocker,
                     "matching_successors": matches,
                     "checkpoints": ev.get("checkpoint_records"),
                     "last_error_family": ev.get("last_recorded_error_family"),
                     "last_error_stage": ev.get("last_recorded_error_stage"),
                     "automatic_recovery_blocker": recovery_blocker(db, product_id=pid, task_id=task.id)})
    print("seo_backlog_triage=" + json.dumps({"total": len(rows),
        "recommendations": dict(Counter(r["recommendation"] for r in rows)),
        "rows": rows}, ensure_ascii=False))
    db.rollback()
