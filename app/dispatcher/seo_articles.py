"""Exact SEO article evidence and confirmed, original-task retry."""
from uuid import UUID

from app.api.seo_run_view import seo_article_detail, SEO_STATUS_NAMES
from app.dispatcher.outcome import Confirmation, Context, Outcome, links_block
from app.dispatcher.seo_runs import _stamp
from app.seo.article_retry import inspect_failed_article, retry_failed_article

SEO_CONFIRM_ACTIONS = frozenset({"retry_seo_article", "cancel_seo_run", "retry_seo_run", "change_seo_preferences", "hide_seo_article", "restore_seo_article"})
_VISIBILITY_CHOICES = {"show_seo_visibility", "hide_seo_article", "restore_seo_article"}
_SEO_CHOICES = SEO_CONFIRM_ACTIONS | {"show_seo_article", "show_seo_run"} | _VISIBILITY_CHOICES
_SEO_SOURCES = _SEO_CHOICES | {"show_seo_runs", "list_seo_visibility"}


def seo_recovery_chip(capability, task_id):
    """Persist a read-only recovery action before consuming the approval."""
    if capability == "change_seo_preferences":
        return {"type": "chips", "items": [{"label": "Проверить настройки SEO",
            "capability": "show_seo_preferences", "params": {}}]}
    try:
        key = str(UUID(str(task_id)))
    except (ValueError, TypeError):
        return None
    if capability in _VISIBILITY_CHOICES:
        return {"type": "chips", "items": [{"label": "Проверить видимость статьи",
            "capability": "show_seo_visibility", "params": {"article_id": key}}]}
    target = "show_seo_article" if capability == "retry_seo_article" else "show_seo_run"
    return {"type": "chips", "items": [{"label": "Проверить результат SEO",
        "capability": target, "params": {"task_id": key}}]}


def recent_seo_choices(history):
    """Only exact, displayed choices from this conversation; never confirmation params."""
    result = []
    for message in reversed(history):
        if message.role != "assistant":
            continue
        blocks = list(message.blocks or []) if message.capability in _SEO_SOURCES else []
        # Read-only plans and investigations may show the same server-built
        # chips nested in their result steps. Do not extract approval data.
        if message.intent in ("plan", "investigate"):
            for block in message.blocks or []:
                if block.get("type") == "workflow":
                    for step in block.get("steps", []):
                        if step.get("status") == "completed":
                            blocks.extend(step.get("blocks", []))
            if message.intent == "investigate":
                blocks.extend(b for b in message.blocks or [] if b.get("type") == "chips")
        choices = []
        for block in blocks:
            if block.get("type") != "chips":
                continue
            for chip in block.get("items", []):
                action, raw = chip.get("capability"), chip.get("params")
                field = "article_id" if action in _VISIBILITY_CHOICES else "task_id"
                if action not in _SEO_CHOICES or not isinstance(raw, dict) or set(raw) != {field}:
                    continue
                try:
                    key = str(UUID(str(raw[field])))
                except (ValueError, TypeError):
                    continue
                choices.append({"action": action, "label": str(chip.get("label", ""))[:80],
                                "params": {field: key}})
                if len(choices) >= 24:
                    break
            if len(choices) >= 24:
                break
        if choices:
            result.append({"source": message.capability, "choices": choices})
        if len(result) >= 3:
            break
    return result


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
                   "Скрыта (по БД)" if a["publication_hidden"] else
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
    if a["article_id"] is not None and (a["published_confirmed"] or a["publication_hidden"]):
        blocks.append({"type": "chips", "items": [{"label": "Проверить видимость статьи",
            "capability": "show_seo_visibility", "params": {"article_id": a["article_id"]}}]})
    blocks.append(links_block(ctx, "seo", "seo_queue"))
    return Outcome("Состояние конкретной SEO-статьи по БД, не проверка страницы или индексации.",
                   blocks=blocks)


async def describe_retry(ctx: Context, params):
    if not _allowed(ctx):
        return Outcome("Повторять SEO-статьи может владелец компании.", ok=False)
    try:
        task = inspect_failed_article(ctx.db, product_id=ctx.product.id, task_id=params.task_id)
        a = seo_article_detail(ctx.db, ctx.product.id, task.id)
        if not a or a["task_status"] != "failed" or a["article_id"] is not None:
            raise LookupError
    except (LookupError, ValueError):
        ctx.db.rollback()
        return Outcome("Повтор этой статьи недоступен. Проверьте состояние, исходный план и настройки SEO.",
                       ok=False, blocks=[_open_chip(params.task_id)])
    return Confirmation("Повторить генерацию этой SEO-статьи?",
        [str(a["title"])[:200], f"Задание №{task.id}",
         ("Исходный план и дата сохраняются: " + _stamp(a["scheduled_iso"])
          + " (МСК)." if a["scheduled_iso"] else "Исходный план сохраняется; без даты задание станет доступно сразу."),
         "Возможны платные обращения к ИИ.",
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
