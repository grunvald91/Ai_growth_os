"""Owner-controlled reconciliation of failed SEO article jobs.

Read-only listing is independent of the latest calendar/run limits. Resolution
uses the existing retry service or a terminal cancellation with an audit record.
No scheduled jobs, model calls, article deletion, or publication changes here.
"""
from collections import defaultdict
import json

from sqlalchemy import exists, select

from app.models.domain import AgentRun, Artifact, ArtifactStatus, Product, Publication, Task, TaskStatus
from app.seo.article_retry import retry_failed_article
from app.seo.contracts import SeoContentPlan
from app.seo.planner import consumer_appointment_query, planned_queries
from app.seo.publishing import publication_query_key
from app.workflows.article_contracts import ArticleArtifact, ArticleProductionInput

PREFIX = "SEO-ARTICLE:"
CANCEL_KIND = "seo_article_cancelled"
CURRENT = (TaskStatus.QUEUED, TaskStatus.RUNNING, TaskStatus.WAITING_APPROVAL, TaskStatus.COMPLETED)
REASONS = {"duplicate", "outdated", "owner_decision"}


def _request_data(rows, task):
    if len(rows) != 1:
        return None
    try:
        data = ArticleProductionInput.model_validate_json(rows[0].content)
        if (data.product_id == task.product_id and data.task_id in (None, task.id)
                and data.seo_brief and data.channel == "own_site" and data.light
                and not data.produce_ready_assets):
            return data
    except (ValueError, TypeError):
        pass
    return None


def _snapshot(db, product_id):
    product = db.get(Product, product_id)
    if product is None:
        raise LookupError("Компания не найдена")
    key_for = publication_query_key(db, product_id)
    tasks = list(db.scalars(select(Task).where(
        Task.product_id == product_id, Task.assigned_agent == "content_factory",
        Task.title.like(f"{PREFIX}%"),
        Task.status.in_((*CURRENT, TaskStatus.FAILED)),
    ).order_by(Task.updated_at, Task.id)))
    failed = [t for t in tasks if t.status == TaskStatus.FAILED]
    if not failed:
        return [], set()
    by_id = {t.id: t for t in tasks}
    active_by_title = {t.title: t for t in tasks if t.status in CURRENT}
    requests = defaultdict(list)
    articles = defaultdict(list)
    for row in db.scalars(select(Artifact).where(
            Artifact.product_id == product_id, Artifact.task_id.in_(by_id),
            Artifact.kind.in_(("content_request", "article")))):
        (requests if row.kind == "content_request" else articles)[row.task_id].append(row)
    running = set(db.scalars(select(AgentRun.task_id).where(
        AgentRun.task_id.in_([t.id for t in failed]), AgentRun.status == "running")))
    # Only consistent, non-conflicting publication receipts count as published.
    published = defaultdict(list)
    receipts = defaultdict(list)
    for row, receipt in db.execute(select(Artifact, Publication).join(
            Publication, Publication.artifact_id == Artifact.id).where(
            Artifact.product_id == product_id, Artifact.kind == "article",
            Publication.product_id == product_id, Publication.channel == "own_site")):
        receipts[row.id].append((row, receipt))
    for entries in receipts.values():
        if len(entries) != 1:
            continue
        row, receipt = entries[0]
        if row.status != ArtifactStatus.PUBLISHED or receipt.status != "published":
            continue
        try:
            article = ArticleArtifact.model_validate_json(row.content)
            key = key_for(article.seo.primary_query)
            if key:
                published[key].append({"title": row.title, "article_id": row.id})
        except (ValueError, TypeError):
            continue
    successors = defaultdict(dict)
    for plan in db.scalars(select(Artifact).where(
            Artifact.product_id == product_id, Artifact.kind == "seo_content_plan")):
        try:
            items = SeoContentPlan.model_validate_json(plan.content).items
        except (ValueError, TypeError):
            continue
        for item in items:
            other = active_by_title.get(f"{PREFIX}{plan.id}:{item.id}")
            if other is None:
                continue
            key = key_for(item.primary_query)
            if key:
                states = set()
                for article in articles[other.id]:
                    try:
                        parsed = ArticleArtifact.model_validate_json(article.content)
                        if key_for(parsed.seo.primary_query) == key:
                            states.add(article.status.value)
                    except (ValueError, TypeError):
                        continue
                successors[key][other.id] = {
                    "task_id": other.id, "title": item.working_title,
                    "status": other.status.value,
                    "article_states": sorted(states),
                }
    # Keep the existing planner's conservative duplicate guard, even when
    # a legacy plan/publication cannot be mapped to an individual successor.
    covered = {key_for(q) for q in planned_queries(db, product_id)}
    rows = []
    for task in failed:
        data = _request_data(requests[task.id], task)
        query = data.seo_brief.primary_query if data else ""
        key = key_for(query) if query else ""
        blocked = bool(articles[task.id]) or task.id in running
        matches = list(successors.get(key, {}).values()) if key else []
        public_matches = published.get(key, []) if key else []
        if blocked:
            recommendation = "existing_work"
        elif not key:
            recommendation = "invalid_request"
        elif public_matches:
            recommendation = "published_duplicate"
        elif product.slug == "servgo" and consumer_appointment_query(query):
            recommendation = "consumer_intent"
        elif key in covered or matches:
            recommendation = "current_plan"
        else:
            recommendation = "retry"
        rows.append({
            "task_id": task.id, "updated_at": task.updated_at.isoformat(),
            "title": data.topic if data else "SEO-статья без корректного задания",
            "query": query, "recommendation": recommendation,
            "published": public_matches, "successors": matches,
            "can_cancel": not blocked,
        })
    return rows, covered


def failed_articles(db, product_id):
    return _snapshot(db, product_id)[0]


def resolve_failed_article(db, *, product_id, task_id, expected_updated_at, action, actor):
    """Call only from an authenticated owner action; serialize with SEO controls."""
    if action not in {"retry", *REASONS} or not expected_updated_at:
        raise ValueError("Уточните действие и обновите список")
    if db.scalar(select(Product.id).where(Product.id == product_id).with_for_update()) is None:
        raise LookupError("Компания не найдена")
    task = db.scalar(select(Task).where(
        Task.id == task_id, Task.product_id == product_id,
        Task.assigned_agent == "content_factory", Task.title.like(f"{PREFIX}%"),
    ).with_for_update().execution_options(populate_existing=True))
    if task is None:
        raise LookupError("SEO-задание не найдено")
    if task.status != TaskStatus.FAILED or task.updated_at.isoformat() != expected_updated_at:
        raise ValueError("Задание изменилось. Обновите список.")
    if db.scalar(select(exists().where(Artifact.product_id == product_id,
            Artifact.task_id == task_id, Artifact.kind == "article"))) or db.scalar(
            select(exists().where(AgentRun.task_id == task_id, AgentRun.status == "running"))):
        raise ValueError("Есть готовая статья или активный исполнитель. Требуется отдельная сверка.")
    row = next((r for r in failed_articles(db, product_id) if r["task_id"] == task_id), None)
    if row is None:
        raise ValueError("Задание изменилось. Обновите список.")
    if action == "retry":
        if row["recommendation"] != "retry":
            raise ValueError("Повтор заблокирован: проверьте тему и действующий план.")
        return retry_failed_article(db, product_id=product_id, task_id=task_id,
                                    expected_updated_at=expected_updated_at, actor=actor).status.value
    if action == "duplicate" and not (row["published"] or row["successors"]):
        raise ValueError("Конкретное совпадение темы больше не подтверждено.")
    task.status = TaskStatus.CANCELLED
    db.add(Artifact(product_id=product_id, task_id=task_id, kind=CANCEL_KIND,
                    title="Отмена неудачного задания SEO",
                    content=json.dumps({"reason": action, "actor": str(actor)[:200],
                        "recommendation": row["recommendation"],
                        "matching_tasks": [str(m["task_id"]) for m in row["successors"]],
                        "matching_articles": [str(m["article_id"]) for m in row["published"]]},
                        ensure_ascii=False)))
    db.commit()
    return TaskStatus.CANCELLED.value
