"""One explicitly authorized retry of a known old ServGo task; no direct model calls."""
import json
from uuid import UUID
from sqlalchemy import select
from app.db.session import SessionLocal
from app.models.domain import Artifact, Product, Task, TaskStatus
from app.seo.article_retry import retry_failed_article
from app.seo.failure_guard import paused_products
from app.seo.planner import planned_queries, consumer_appointment_query, servgo_query_topic
from app.workflows.article_contracts import ArticleProductionInput

TASK_ID = UUID("f8116a25-b52e-427c-b742-e3440948552d")
EXPECTED = "2026-12-06T10:24:14.347928+00:00"

with SessionLocal() as db:
    company = db.scalar(select(Product).where(Product.slug == "servgo").with_for_update())
    if company is None:
        raise RuntimeError("ServGo not found")
    pid = company.id
    task = db.scalar(select(Task).where(Task.id == TASK_ID, Task.product_id == pid,
        Task.assigned_agent == "content_factory", Task.title.like("SEO-ARTICLE:%")).with_for_update())
    if task is None:
        raise RuntimeError("Task not found")
    if task.status != TaskStatus.FAILED or task.updated_at.isoformat() != EXPECTED:
        raise RuntimeError("Task changed since triage; no action")
    if pid in paused_products(db):
        raise RuntimeError("Technical circuit breaker active; no action")
    request = db.scalar(select(Artifact).where(Artifact.product_id == pid,
        Artifact.task_id == TASK_ID, Artifact.kind == "content_request"))
    if request is None:
        raise RuntimeError("Missing request")
    data = ArticleProductionInput.model_validate_json(request.content)
    if data.product_id != pid or data.task_id not in (None, TASK_ID) or data.seo_brief is None:
        raise RuntimeError("Invalid request scope")
    query = data.seo_brief.primary_query
    key = servgo_query_topic(query)
    if not key or consumer_appointment_query(query) or key in {
            servgo_query_topic(q) for q in planned_queries(db, pid)}:
        raise RuntimeError("Topic duplicates current work or does not fit buyer intent; no action")
    retry_failed_article(db, product_id=pid, task_id=TASK_ID,
        actor="owner-requested-backlog-pilot-20261216", expected_updated_at=EXPECTED)
    db.expire_all()
    current = db.get(Task, TASK_ID)
    print("seo_backlog_pilot=" + json.dumps({"task_id": str(TASK_ID),
        "status": current.status.value, "due_at": current.due_at.isoformat() if current.due_at else None}))
