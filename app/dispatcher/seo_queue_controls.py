"""Owner-confirmed SEO queue changes through the existing atomic control."""
from uuid import UUID

from sqlalchemy import select

from app.dispatcher.outcome import Confirmation, Context, Outcome, links_block
from app.models.domain import Task, TaskStatus
from app.seo.control import change_seo_run, SeoControlError
from app.seo.factory import AGENT


def _allowed(ctx):
    return ctx.studio_role in (None, "owner", "co_owner")


def _denied():
    return Outcome("Управлять очередью SEO может владелец компании.", ok=False)


def _states(action):
    return (TaskStatus.QUEUED,) if action == "cancel" else (TaskStatus.FAILED, TaskStatus.CANCELLED)


async def _describe(ctx: Context, params, action):
    if not _allowed(ctx):
        return _denied()
    task = ctx.db.scalar(select(Task).where(
        Task.id == params.task_id, Task.product_id == ctx.product.id,
        Task.assigned_agent == AGENT).execution_options(populate_existing=True))
    if task is None or task.status not in _states(action):
        return Outcome("Запуск не найден или его состояние не позволяет выполнить действие.", ok=False)
    retry = action == "retry"
    return Confirmation(
        "Повторить запуск SEO?" if retry else "Отменить запуск SEO в очереди?",
        [f"Запуск №{task.id}", f"Состояние: {task.status.value}",
         "Повтор использует прежнее задание и действующие лимиты; возможны платные обращения."
         if retry else "Будет отменён только ожидающий запуск, не выполняющиеся задачи и не статьи."],
        {"task_id": str(task.id), "updated_at": task.updated_at.isoformat()},
        paid=retry, confirm_label="Повторить" if retry else "Отменить запуск")


async def _confirm(ctx: Context, stored, via, action):
    if not _allowed(ctx):
        return _denied()
    if via != "button":
        return Outcome("Подтвердите изменение очереди SEO кнопкой.", ok=False)
    try:
        task_id = UUID(stored["task_id"])
        expected = stored["updated_at"]
        if not isinstance(expected, str) or not expected:
            raise ValueError
        state = change_seo_run(ctx.db, product_id=ctx.product.id, task_id=task_id,
                               action=action, expected_updated_at=expected)
    except (SeoControlError, LookupError, ValueError, KeyError, TypeError):
        ctx.db.rollback()
        return Outcome("Изменение не выполнено. Проверьте текущее состояние запуска и разрешения.",
                       ok=False, blocks=[links_block(ctx, "seo", "seo_queue")])
    if state != ("queued" if action == "retry" else "cancelled"):
        return Outcome("Изменение очереди не подтверждено. Проверьте состояние запуска.", ok=False)
    return Outcome("Запуск повторно поставлен в очередь." if action == "retry" else "Ожидающий запуск отменён.",
        task_id=task_id, blocks=[{"type": "chips", "items": [{"label": "Проверить запуск SEO",
            "capability": "show_seo_run", "params": {"task_id": str(task_id)}}]}])


async def describe_cancel(ctx, params):
    return await _describe(ctx, params, "cancel")


async def describe_retry(ctx, params):
    return await _describe(ctx, params, "retry")


async def confirm_cancel(ctx, stored, via):
    return await _confirm(ctx, stored, via, "cancel")


async def confirm_retry(ctx, stored, via):
    return await _confirm(ctx, stored, via, "retry")


DESCRIBERS = {"cancel_seo_run": describe_cancel, "retry_seo_run": describe_retry}
CONFIRMERS = {"cancel_seo_run": confirm_cancel, "retry_seo_run": confirm_retry}
