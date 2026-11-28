"""Small durable dispatcher workflow engine.

Only local queued text-post drafts are mutating steps in this first release.
Every write requires an explicit, per-step click and is committed together
with the durable step receipt. External/paid/publishing steps are rejected.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.dispatcher import executors
from app.dispatcher.blocks import clean_blocks
from app.dispatcher.decision import PlannedStep
from app.dispatcher.models import (
    DispatcherConversation, DispatcherWorkflow, DispatcherWorkflowStep,
)
from app.dispatcher.outcome import Context
from app.dispatcher.policy import Cost, Verdict, verdict
from app.dispatcher.registry import CAPABILITIES, PostParams
from app.dispatcher.service import READ_ONLY_PLAN_CAPABILITIES
from app.models.domain import Artifact, ArtifactStatus, Task, TaskStatus
from app.tools import ToolOperation

_logger = logging.getLogger(__name__)
WRITE_CAPABILITIES = frozenset({"create_post"})
_ALLOWED = READ_ONLY_PLAN_CAPABILITIES | WRITE_CAPABILITIES
_RESULT_TYPES = frozenset({"text", "links", "table", "resource_list", "task", "material"})
_MAX_STEPS = 3
# Internal-only persisted binding; never accepted from model/tool parameters.
_POST_DEPENDENCY = "_depends_on_post"


def can_write(ctx: Context) -> bool:
    # The same conservative SSO write boundary as editorial-plan changes.
    return ctx.studio_role in (None, "owner", "co_owner")


def preflight(steps: list[PlannedStep], ctx: Context) -> list[tuple[str, dict]]:
    """Reject an entire unsafe chain *before* any step or paid work begins."""
    if not 2 <= len(steps) <= _MAX_STEPS:
        raise ValueError("В цепочке требуется от двух до трёх шагов.")
    parsed: list[tuple[str, dict]] = []
    fingerprints: set[tuple[str, str]] = set()
    from json import dumps
    for candidate in steps:
        cap = CAPABILITIES.get(candidate.capability)
        if cap is None or cap.id not in _ALLOWED:
            raise ValueError("В цепочке есть действие, пока не поддерживаемое оркестратором.")
        if cap.id in WRITE_CAPABILITIES:
            if not can_write(ctx):
                raise PermissionError("Запускать создание материалов может только владелец компании.")
            if (cap.operation != ToolOperation.GENERATE_DRAFT
                    or cap.cost != Cost.CHEAP or not cap.always_confirm
                    or cap.id not in executors.DESCRIBERS):
                raise ValueError("Недопустимая политика подтверждения действия.")
        elif (cap.id not in READ_ONLY_PLAN_CAPABILITIES
              or cap.operation != ToolOperation.ANALYTICS
              or cap.cost != Cost.NONE or cap.always_confirm):
            raise ValueError("Действие не разрешено для автоматического просмотра.")
        try:
            params = cap.params.model_validate(candidate.params).model_dump(mode="json", exclude_none=True)
        except ValidationError as exc:
            fields = ", ".join(str(e["loc"][0]) for e in exc.errors() if e["loc"])
            raise ValueError("Не хватает или неверны параметры шага: " + fields[:160]) from None
        if cap.id == "create_post" and params.get("image_model", "none") != "none":
            raise ValueError("Пост с изображением требует отдельного запуска вне поручения.")
        if cap.id == "show_material" and not params.get("material_id"):
            previous_posts = [i for i, (kind, _) in enumerate(parsed) if kind == "create_post"]
            if len(previous_posts) > 1:
                raise ValueError("Уточните, результат какого поста нужно показать отдельным поручением.")
            if previous_posts:
                params[_POST_DEPENDENCY] = previous_posts[0]
        fingerprint = (cap.id, dumps(params, sort_keys=True, ensure_ascii=True))
        if fingerprint in fingerprints:
            raise ValueError("Повторяющийся шаг в одном поручении запрещён.")
        fingerprints.add(fingerprint)
        parsed.append((cap.id, params))
    if not any(cap in WRITE_CAPABILITIES for cap, _ in parsed):
        raise ValueError("Для этого поручения уже предусмотрен режим просмотров без изменений.")
    return parsed


def _scoped(db: Session, ctx: Context, workflow_id: UUID, *, lock: bool = False) -> DispatcherWorkflow:
    query = select(DispatcherWorkflow).where(
        DispatcherWorkflow.id == workflow_id,
        DispatcherWorkflow.product_id == ctx.product.id,
        DispatcherWorkflow.account == ctx.account,
    )
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    workflow = db.scalar(query)
    if workflow is None:
        raise LookupError("Поручение не найдено")
    return workflow


def _steps(db: Session, workflow_id: UUID) -> list[DispatcherWorkflowStep]:
    return list(db.scalars(select(DispatcherWorkflowStep).where(
        DispatcherWorkflowStep.workflow_id == workflow_id,
    ).order_by(DispatcherWorkflowStep.position).execution_options(populate_existing=True)))


def _status(steps: list[DispatcherWorkflowStep]) -> str:
    if any(s.status == "failed" for s in steps):
        return "failed"
    if any(s.status == "declined" for s in steps):
        return "cancelled"
    if any(s.status == "waiting_approval" for s in steps):
        return "waiting_approval"
    if all(s.status in {"completed", "no_data"} for s in steps):
        return "completed"
    return "running"


def _preview(confirmation) -> dict:
    return {
        "title": confirmation.title[:100],
        "details": [str(s)[:300] for s in confirmation.details[:8]],
        "confirm_label": confirmation.confirm_label[:60],
        "paid": bool(confirmation.paid),
    }


def _completed_step(blocks: list[dict]) -> list[dict]:
    return [b for b in clean_blocks(blocks) if b["type"] in _RESULT_TYPES][:8]


def _dependency(ctx: Context, steps, active):
    """Resolve a generated post by its durable receipt, never the latest material."""
    position = active.params.get(_POST_DEPENDENCY)
    source = next((s for s in steps if s.position == position and s.position < active.position
                   and s.capability == "create_post" and s.status == "completed"), None)
    if source is None or source.task_id is None:
        return "failed", None, "Не найдено подтверждённое задание предыдущего шага."
    task = ctx.db.scalar(select(Task).where(
        Task.id == source.task_id, Task.product_id == ctx.product.id,
        Task.assigned_agent == "content_factory",
        Task.title == f"DISPATCHER-WORKFLOW:{source.workflow_id}:{source.position}"
    ).execution_options(populate_existing=True))
    if task is None:
        return "failed", None, "Задание предыдущего шага недоступно."
    if task.status in (TaskStatus.QUEUED, TaskStatus.RUNNING, TaskStatus.WAITING_APPROVAL):
        return "pending", None, "Ожидаю готовый пост из предыдущего шага. Повторный запуск не нужен."
    if task.status != TaskStatus.COMPLETED:
        return "failed", None, "Создание предыдущего поста не завершилось успешно. Новое задание не запускаю."
    row = ctx.db.scalar(select(Artifact).where(
        Artifact.product_id == ctx.product.id, Artifact.task_id == task.id,
        Artifact.kind == "channel_text",
    ).order_by(Artifact.created_at.desc(), Artifact.id.desc()).limit(1)
      .execution_options(populate_existing=True))
    if row is None:
        return "failed", None, "Задание завершено, но готовый пост этого задания не найден."
    if row.status not in (ArtifactStatus.AWAITING_APPROVAL, ArtifactStatus.APPROVED,
                          ArtifactStatus.PUBLISHED):
        return "failed", None, "Последняя версия поста не готова к просмотру или отклонена."
    from app.content.review import material_data
    body = material_data(row).get("body")
    if not isinstance(body, str) or not body.strip():
        return "failed", None, "У готового поста нет текста. Не подменяю его другим материалом."
    return "completed", {"material_id": str(row.id)}, ""


async def resume(ctx: Context, workflow_id: UUID) -> dict:
    """Resume only safe reads; never auto-approve or replay a write."""
    db = ctx.db
    for _ in range(_MAX_STEPS + 1):
        workflow = _scoped(db, ctx, workflow_id, lock=True)
        steps = _steps(db, workflow.id)
        if workflow.status in {"failed", "cancelled", "completed"}:
            return snapshot(ctx, workflow.id)
        active = next((s for s in steps if s.status not in
                       {"completed", "no_data", "skipped"}), None)
        if active is None:
            workflow.status = "completed"
            workflow.revision += 1
            db.commit()
            return snapshot(ctx, workflow.id)
        if active.status == "waiting_approval":
            workflow.status = "waiting_approval"
            db.commit()
            return snapshot(ctx, workflow.id)
        if active.status != "pending":
            raise RuntimeError("Unexpected workflow step state")
        cap = CAPABILITIES[active.capability]
        if active.capability in WRITE_CAPABILITIES:
            if not can_write(ctx):
                workflow.status = "failed"
                active.status = "failed"
                active.result_text = "Текущая роль не позволяет запускать этот шаг."
            else:
                try:
                    description = await executors.DESCRIBERS[active.capability](
                        ctx, cap.params.model_validate(active.params))
                    if (not hasattr(description, "params") or description.paid
                            or cap.params.model_validate(active.params).image_model != "none"):
                        raise ValueError("Нет безопасного описания текстового действия")
                    active.preview = _preview(description)
                    active.status = "waiting_approval"
                    active.result_text = "Требуется отдельное подтверждение этого шага."
                    workflow.status = "waiting_approval"
                except Exception:
                    _logger.exception("workflow_preview_failed", extra={"capability": active.capability})
                    active.status = "failed"
                    workflow.status = "failed"
                    active.result_text = "Не удалось подготовить подтверждение."
            workflow.revision += 1
            if workflow.status == "failed":
                for later in steps:
                    if later.position > active.position and later.status == "pending":
                        later.status = "skipped"
            db.commit()
            return snapshot(ctx, workflow.id)
        if active.capability not in READ_ONLY_PLAN_CAPABILITIES:
            raise RuntimeError("Workflow capability not permitted")
        position = active.position  # Preserve across Session.rollback() expiry.
        revision = workflow.revision
        try:
            params = dict(active.params)
            if _POST_DEPENDENCY in params:
                if active.capability != "show_material":
                    raise ValueError("Недопустимая зависимость")
                state, resolved, detail = _dependency(ctx, steps, active)
                if state == "pending":
                    # Keep the durable step pending and the workflow running.
                    # Do not advance revision or timestamp on identical polls.
                    if active.result_text != detail:
                        active.result_text = detail
                        workflow.revision += 1
                        db.commit()
                    else:
                        db.rollback()
                    return snapshot(ctx, workflow_id)
                if state == "failed":
                    active.status = "failed"
                    active.result_text = detail
                    active.result_blocks = []
                    for later in steps:
                        if later.position > active.position and later.status == "pending":
                            later.status = "skipped"
                    workflow.status = "failed"
                    workflow.revision += 1
                    db.commit()
                    return snapshot(ctx, workflow_id)
                params = resolved
            # Reads use the same authorized, company-scoped executors as the
            # single-action dispatcher. No model-supplied text is persisted.
            outcome = await executors.EXECUTORS[active.capability](
                ctx, cap.params.model_validate(params))
            if outcome.task_id is not None or outcome.confirmation is not None:
                raise ValueError("Чтение вернуло результат изменяющего действия")
            active.status = ("failed" if not outcome.ok else
                             "no_data" if outcome.no_data else "completed")
            active.result_text = outcome.text[:600]
            active.result_blocks = _completed_step(outcome.blocks)
        except Exception:
            db.rollback()
            workflow = _scoped(db, ctx, workflow_id, lock=True)
            steps = _steps(db, workflow.id)
            active = next(s for s in steps if s.position == position)
            # Rollback released the lock. Another request may already have
            # advanced the workflow. Never overwrite its committed receipt.
            if workflow.revision != revision or active.status != "pending" or workflow.status != "running":
                return snapshot(ctx, workflow.id)
            active.status = "failed"
            active.result_text = "Не удалось прочитать данные. Шаг можно повторить вручную."
            _logger.exception("workflow_read_failed")
        workflow.status = _status(steps)
        if active.status == "failed":
            for later in steps:
                if later.position > active.position and later.status == "pending":
                    later.status = "skipped"
        workflow.revision += 1
        db.commit()
    return snapshot(ctx, workflow_id)


async def _resume_existing(ctx: Context, existing: DispatcherWorkflow, parsed: list[tuple[str, dict]]) -> dict:
    # An idempotency key belongs to exactly one normalized request.
    stored = []
    for step in _steps(ctx.db, existing.id):
        params = dict(step.params)
        dependency = params.pop(_POST_DEPENDENCY, None)
        normalized = CAPABILITIES[step.capability].params.model_validate(params).model_dump(
            mode="json", exclude_none=True)
        if dependency is not None:
            normalized[_POST_DEPENDENCY] = dependency
        stored.append((step.capability, normalized))
    # Historical plans without a persisted dependency retain their original
    # semantics; a replay must not mutate or re-execute an existing receipt.
    comparable = [(kind, {k: v for k, v in params.items()
                         if k != _POST_DEPENDENCY or _POST_DEPENDENCY in stored[i][1]})
                  for i, (kind, params) in enumerate(parsed)] if len(stored) == len(parsed) else parsed
    if stored != comparable:
        raise ValueError("Ключ поручения уже использован для другого набора шагов.")
    if existing.status == "running":
        # A prior request may have committed the plan/approval but stopped
        # before the next read or approval preview. Resume does not execute writes.
        return await resume(ctx, existing.id)
    return snapshot(ctx, existing.id)


async def create(ctx: Context, conversation: DispatcherConversation,
                 steps: list[PlannedStep], client_key: str | None) -> dict:
    """Store the whole validated plan; a retry returns its existing receipt."""
    if conversation.product_id != ctx.product.id or conversation.account != ctx.account:
        raise PermissionError("Нельзя создать поручение в чужом диалоге.")
    parsed = preflight(steps, ctx)
    db = ctx.db
    if client_key:
        existing = db.scalar(select(DispatcherWorkflow).where(
            DispatcherWorkflow.conversation_id == conversation.id,
            DispatcherWorkflow.client_key == client_key))
        if existing is not None:
            return await _resume_existing(ctx, existing, parsed)
    workflow = DispatcherWorkflow(conversation_id=conversation.id,
                                  product_id=ctx.product.id, account=ctx.account,
                                  client_key=client_key, status="running", revision=0)
    try:
        db.add(workflow)
        db.flush()
        for position, (capability, params) in enumerate(parsed):
            db.add(DispatcherWorkflowStep(
                workflow_id=workflow.id, position=position, capability=capability,
                params=params, status="pending", preview={}, result_text="",
                result_blocks=[],
            ))
        db.commit()
    except IntegrityError:
        db.rollback()
        if client_key:
            previous = db.scalar(select(DispatcherWorkflow).where(
                DispatcherWorkflow.conversation_id == conversation.id,
                DispatcherWorkflow.client_key == client_key))
            if previous is not None:
                return await _resume_existing(ctx, previous, parsed)
        raise
    return await resume(ctx, workflow.id)


def _task_states(ctx: Context, steps: list[DispatcherWorkflowStep]) -> dict[UUID, Task]:
    """Read actual task states; never expose a receipt belonging to another company."""
    ids = {step.task_id for step in steps if step.capability == "create_post" and step.task_id}
    if not ids:
        return {}
    return {task.id: task for task in ctx.db.scalars(
        select(Task).where(Task.product_id == ctx.product.id, Task.id.in_(ids))
    )}


def _pending_reviews(ctx: Context, task_ids: set[UUID]) -> dict[UUID, Artifact]:
    """Return only currently reviewable posts from this company and these tasks.

    A quick-post Task is COMPLETED as soon as an awaiting_approval channel_text
    exists, so Task.status alone cannot tell the owner review is outstanding.
    """
    if not task_ids:
        return {}
    result: dict[UUID, Artifact] = {}
    for artifact in ctx.db.scalars(select(Artifact).where(
        Artifact.product_id == ctx.product.id,
        Artifact.task_id.in_(task_ids),
        Artifact.kind == "channel_text",
        Artifact.status == ArtifactStatus.AWAITING_APPROVAL,
    ).order_by(Artifact.created_at.desc(), Artifact.id.desc())):
        result.setdefault(artifact.task_id, artifact)
    return result


def snapshot(ctx: Context, workflow_id: UUID) -> dict:
    """Return the scoped dispatch receipt AND current generation status separately.

    A completed workflow means its actions were dispatched, NOT that generated
    content is ready or published. Task states are read live from the database.
    """
    workflow = _scoped(ctx.db, ctx, workflow_id)
    steps = _steps(ctx.db, workflow.id)
    tasks = _task_states(ctx, steps)
    pending_reviews = _pending_reviews(ctx, set(tasks))
    running = next((s for s in steps if s.status == "waiting_approval"), None)
    counts = {status.value: 0 for status in TaskStatus}
    counts["unavailable"] = 0
    review_pending = 0
    payload_steps = []
    for step in steps:
        linked = tasks.get(step.task_id) if step.capability == "create_post" else None
        task_status = None
        review_href = None
        blocks = _completed_step(step.result_blocks or [])
        if step.capability == "create_post" and step.task_id:
            task_status = linked.status.value if linked is not None else "unavailable"
            counts[task_status] += 1
            review = pending_reviews.get(step.task_id) if linked is not None else None
            if step.status == "completed" and review is not None:
                review_pending += 1
                review_href = f"/studio/products/{ctx.product.id}/materials/{review.id}"
            # A receipt is not a grant to inspect another company's task.
            # Refresh only the verified task; drop a dangling/foreign receipt.
            blocks = [
                {**block, "status": task_status}
                if block["type"] == "task" and linked is not None
                   and block.get("task_id") == str(linked.id) else block
                for block in blocks if block["type"] != "task"
                or (linked is not None and block.get("task_id") == str(linked.id))
            ]
        payload_steps.append({
            "kind": "queued_post" if step.capability == "create_post" else "read",
            "title": CAPABILITIES[step.capability].title,
            "status": step.status,
            "task_status": task_status,
            "review_href": review_href,
            "detail": step.result_text[:600] if step.result_text else
                      ("Ожидает предыдущих шагов." if step.status == "pending"
                       else "Не выполнялось." if step.status == "skipped" else ""),
            "blocks": blocks,
        })
    approval = ({**running.preview, "position": running.position}
                if running is not None else None)
    total = sum(counts.values())
    return {
        "type": "workflow",
        "workflow_id": str(workflow.id),
        "title": "Поручение из нескольких шагов",
        "status": workflow.status,
        "revision": workflow.revision,
        "approval": approval,
        "task_summary": {"total": total, "review_pending": review_pending,
                         **counts} if total else None,
        "can_retry_read": (workflow.status == "failed"
                           and any(step.status == "failed" and
                                   step.capability in READ_ONLY_PLAN_CAPABILITIES
                                   for step in steps)),
        "steps": payload_steps,
    }


def recent(ctx: Context, *, limit: int = 8) -> list[dict]:
    """Recover unfinished plans AND dispatched posts still needing attention.

    Do not hide the workflow simply because its task was queued successfully.
    The EXISTS is company-scoped and uses live task state, never a stale card.
    """
    active_task = select(DispatcherWorkflowStep.id).join(
        Task, Task.id == DispatcherWorkflowStep.task_id,
    ).where(
        DispatcherWorkflowStep.workflow_id == DispatcherWorkflow.id,
        DispatcherWorkflowStep.capability == "create_post",
        Task.product_id == ctx.product.id,
        Task.status.in_((TaskStatus.QUEUED, TaskStatus.RUNNING,
                         TaskStatus.WAITING_APPROVAL, TaskStatus.FAILED)),
    ).correlate(DispatcherWorkflow).exists()
    pending_review = select(Artifact.id).join(
        DispatcherWorkflowStep, Artifact.task_id == DispatcherWorkflowStep.task_id,
    ).where(
        DispatcherWorkflowStep.workflow_id == DispatcherWorkflow.id,
        DispatcherWorkflowStep.capability == "create_post",
        DispatcherWorkflowStep.status == "completed",
        Artifact.product_id == ctx.product.id,
        Artifact.kind == "channel_text",
        Artifact.status == ArtifactStatus.AWAITING_APPROVAL,
    ).correlate(DispatcherWorkflow).exists()
    rows = list(ctx.db.scalars(select(DispatcherWorkflow).where(
        DispatcherWorkflow.product_id == ctx.product.id,
        DispatcherWorkflow.account == ctx.account,
        or_(DispatcherWorkflow.status.in_(("running", "waiting_approval", "failed")),
            active_task, pending_review),
    ).order_by(DispatcherWorkflow.created_at.desc(), DispatcherWorkflow.id.desc()).limit(limit)))
    return [snapshot(ctx, row.id) for row in rows]


async def decide(ctx: Context, workflow_id: UUID, *, position: int, revision: int,
                 accept: bool) -> dict:
    """Postgres row lock + one transaction for queued task and durable receipt."""
    db = ctx.db
    workflow = _scoped(db, ctx, workflow_id, lock=True)
    if revision != workflow.revision:
        raise PermissionError("Поручение изменилось. Обновите карточку.")
    steps = _steps(db, workflow.id)
    current = next((s for s in steps if s.status == "waiting_approval"), None)
    if current is None or current.position != position or workflow.status != "waiting_approval":
        raise PermissionError("Это подтверждение уже недоступно.")
    if not can_write(ctx):
        raise PermissionError("Изменять материалы может только владелец компании.")
    if not accept:
        current.status = "declined"
        current.result_text = "Владелец отклонил выполнение шага."
        current.decided_at = datetime.now(timezone.utc)
        for later in steps:
            if later.position > current.position and later.status == "pending":
                later.status = "skipped"
        workflow.status = "cancelled"
        workflow.revision += 1
        db.commit()
        return snapshot(ctx, workflow.id)
    if current.capability != "create_post":
        raise PermissionError("Для этого действия нет безопасного исполнителя.")
    from app.content.service import queue_content
    params = PostParams.model_validate(current.params)
    if params.image_model != "none" or (current.preview or {}).get("paid"):
        raise PermissionError("Пост с изображением требует отдельного запуска вне поручения.")
    # This local operation is transactional (commit=False); it never publishes.
    # A crash before commit rolls both the Task and the step receipt back.
    try:
        task = queue_content(
            db, ctx.product.id, params.topic,
            format="post", channel=params.channel, audience=params.audience,
            editorial_brief=params.editorial_brief, commit=False,
            dedupe_key=f"DISPATCHER-WORKFLOW:{workflow.id}:{current.position}",
        )
        current.status = "completed"
        current.task_id = task.id
        current.decided_at = datetime.now(timezone.utc)
        current.result_text = "Задание на пост поставлено в очередь. Публикация не запускается."
        current.result_blocks = _completed_step([{
            "type": "task", "task_id": str(task.id), "title": "Пост: " + params.topic,
            "status": task.status.value,
            "href": f"/studio/products/{ctx.product.id}/tasks/{task.id}",
        }])
        workflow.status = "running"
        workflow.revision += 1
        db.commit()
    except Exception:
        db.rollback()
        _logger.exception("workflow_create_post_failed")
        # No write or receipt was committed. Do not auto-retry this step:
        # the user must decide what to do after inspecting the failure.
        workflow = _scoped(db, ctx, workflow_id, lock=True)
        steps = _steps(db, workflow.id)
        current = next(s for s in steps if s.position == position)
        if (workflow.revision == revision and workflow.status == "waiting_approval"
                and current.status == "waiting_approval"):
            current.status = "failed"
            current.result_text = "Не удалось поставить пост в очередь. Проверьте задания перед повтором."
            for later in steps:
                if later.position > current.position and later.status == "pending":
                    later.status = "skipped"
            workflow.status = "failed"
            workflow.revision += 1
            db.commit()
        return snapshot(ctx, workflow.id)
    return await resume(ctx, workflow.id)


async def retry_read(ctx: Context, workflow_id: UUID, revision: int) -> dict:
    """A failed read can be rerun explicitly. A failed write never is."""
    db = ctx.db
    workflow = _scoped(db, ctx, workflow_id, lock=True)
    if workflow.revision != revision or workflow.status != "failed":
        raise PermissionError("Состояние изменилось. Обновите карточку.")
    steps = _steps(db, workflow.id)
    failed = next((s for s in steps if s.status == "failed"), None)
    if failed is None or failed.capability not in READ_ONLY_PLAN_CAPABILITIES:
        raise PermissionError("Автоматический повтор изменяющего действия запрещён.")
    failed.status = "pending"
    failed.result_text = ""
    failed.result_blocks = []
    for later in steps:
        if later.position > failed.position and later.status == "skipped":
            later.status = "pending"
    workflow.status = "running"
    workflow.revision += 1
    db.commit()
    return await resume(ctx, workflow.id)
