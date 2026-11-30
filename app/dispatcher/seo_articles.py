"""Exact SEO article evidence and confirmed, original-task retry."""
from uuid import UUID

from app.api.seo_run_view import seo_article_detail, SEO_STATUS_NAMES
from app.dispatcher.outcome import Confirmation, Context, Outcome, links_block
from app.dispatcher.seo_runs import _stamp
from app.seo.article_retry import inspect_failed_article, retry_failed_article

FAILURES = {"invalid_article_output": "Ошибка формата ответа ИИ",
            "timeout": "Истекло время ожидания", "production_failed": "Ошибка генерации"}


def _allowed(ctx):
    return ctx.studio_role in (None, "owner", "co_owner")


def _open_chip(task_id):
    return {"type": "chips", "items": [{"label": "Проверить статью",
        "capability": "show_seo_article", "params": {"task_id": str(task_id)}}]}


async def show_article(ctx: Context, params):
    try:
        a = seo_article_detail(ctx.db, ctx.product.id, params.task_id)
    except Exception:
        ctx.db.rollback()
        return Outcome("Не удалось прочитать SEO-статью.", ok=False)
    if a is None:
        return Outcome("SEO-статья в выбранной компании не найдена.", no_data=True)
    publication = ("Расхождение записей" if a["publication_mismatch"] else
                   "Подтверждена в БД" if a["published_confirmed"] else "Не подтверждена")
    rows = [["Статья", str(a["title"])[:200]],
            ["Состояние задачи", SEO_STATUS_NAMES.get(a["task_status"], "Неизвестно")],
            ["Поисковый запрос", a["primary_query"] or "Нет данных"],
            ["Плановая дата (МСК)", _stamp(a["scheduled_iso"])],
            ["Критик", str(a["critic_status"])[:50]],
            ["Публикация", publication]]
    if a["task_status"] == "failed":
        rows.append(["Причина", FAILURES.get(a["failure_code"], "Не записана")])
    blocks = [{"type": "table", "columns": ["Показатель", "Значение"], "rows": rows}]
    if _allowed(ctx) and a["task_status"] == "failed" and a["article_id"] is None:
        blocks.append({"type": "chips", "items": [{"label": "Подготовить повтор статьи",
            "capability": "retry_seo_article", "params": {"task_id": str(params.task_id)}}]})
    blocks.append(links_block(ctx, "seo", "seo_queue"))
    return Outcome("Состояние конкретной SEO-статьи по БД, не проверка страницы или индексации.",
                   blocks=blocks)


async def describe_retry(ctx: Context, params):
    if not _allowed(ctx):
        return Outcome("Повторять SEO-статьи может владелец компании.", ok=False)
    try:
        task = inspect_failed_article(ctx.db, product_id=ctx.product.id, task_id=params.task_id)
        a = seo_article_detail(ctx.db, ctx.product.id, task.id)
        if not a:
            raise LookupError
    except (LookupError, ValueError):
        ctx.db.rollback()
        return Outcome("Повтор этой статьи недоступен. Проверьте состояние, исходный план и настройки SEO.",
                       ok=False, blocks=[_open_chip(params.task_id)])
    return Confirmation("Повторить генерацию этой SEO-статьи?",
        [str(a["title"])[:200], f"Задание №{task.id}",
         "Исходный план и существующая дата сохраняются. Возможны платные обращения к ИИ.",
         "Новая статья или запуск всего завода не создаются."],
        {"task_id": str(task.id), "updated_at": task.updated_at.isoformat()},
        paid=True, confirm_label="Повторить статью")


async def confirm_retry(ctx: Context, stored, via):
    if not _allowed(ctx) or via != "button":
        return Outcome("Повтор статьи подтверждается владельцем кнопкой.", ok=False)
    try:
        task_id = UUID(stored["task_id"])
        expected = stored["updated_at"]
        if not isinstance(expected, str) or not expected:
            raise ValueError
        task = retry_failed_article(ctx.db, product_id=ctx.product.id, task_id=task_id,
                                    actor=ctx.account, expected_updated_at=expected)
    except (LookupError, ValueError, TypeError, KeyError):
        ctx.db.rollback()
        return Outcome("Повтор не выполнен. Проверьте текущее состояние статьи.", ok=False)
    return Outcome("Исходное задание SEO-статьи повторно поставлено в очередь. Это не публикация.",
                   task_id=task.id, blocks=[_open_chip(task.id)])
