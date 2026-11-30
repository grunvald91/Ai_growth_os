"""Read existing SEO runs and their linked article tasks, without launching work."""
from datetime import datetime, timezone

from app.api.seo_run_view import seo_runs, SEO_STATUS_NAMES
from app.dispatcher.outcome import Context, Outcome, links_block


def _number(value):
    return str(value) if type(value) is int and value >= 0 else "Нет данных"


def _flag(value):
    return "Есть запись в БД" if value is True else "Не найдено в выборке"


def _stamp(value):
    if not value:
        return "—"
    try:
        dt = datetime.fromisoformat(value)
        from zoneinfo import ZoneInfo
        return (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(
            ZoneInfo("Europe/Moscow")).strftime("%d.%m.%Y %H:%M")
    except (ValueError, TypeError):
        return "—"


async def show_seo_runs(ctx: Context, params) -> Outcome:
    try:
        rows = seo_runs(ctx.db, ctx.product.id, limit=21,
                        status=None if params.status == "all" else params.status)
    except Exception:
        ctx.db.rollback()
        return Outcome("Не удалось прочитать очередь SEO. Состояние неизвестно.", ok=False,
                       blocks=[links_block(ctx, "seo", "seo_queue")])
    if not rows:
        return Outcome("В выбранной компании не найдено запусков SEO с этим статусом.", no_data=True,
                       blocks=[links_block(ctx, "seo", "seo_queue")])
    table = [[_stamp(r["created_at"]), r["status_label"], _number(r["horizon_days"]),
              _flag(r["semantic_ready"]), _flag(r["plan_ready"]), _number(r["articles_queued"])]
             for r in rows[:20]]
    return Outcome("Запуски SEO-завода по данным БД. Выберите конкретный запуск." +
        (" Показаны последние 20 подходящих запусков." if len(rows)>20 else "") +
        " Число поставленных в очередь статей не означает публикацию.",
        blocks=[{"type":"table","columns":["Создан (МСК)","Статус","Дней","Семантика","План","Статей поставлено"],
                 "rows":table},
                {"type":"chips","items":[{"label":(_stamp(r["created_at"])+" · "+r["status_label"])[:80],
                    "capability":"show_seo_run","params":{"task_id":r["id"]}} for r in rows[:20]]},
                links_block(ctx,"seo","seo_queue")],
        diagnostic_tasks=[{"task_id": r["id"], "kind": "seo_run",
                           "status": r["status"]} for r in rows[:20]])


async def show_seo_run(ctx: Context, params) -> Outcome:
    try:
        rows=seo_runs(ctx.db,ctx.product.id,task_id=params.task_id,limit=1)
    except Exception:
        ctx.db.rollback()
        return Outcome("Не удалось прочитать запуск SEO. Состояние неизвестно.",ok=False)
    if not rows:
        return Outcome("Такой запуск SEO в выбранной компании не найден.",no_data=True)
    r=rows[0]
    details=[["Статус",r["status_label"]],["Обновлён (МСК)",_stamp(r["updated_at"])],
             ["Период, дней",_number(r["horizon_days"])],["Попытки (записи в выборке)",_number(r["attempts"])],
             ["Семантика",_flag(r["semantic_ready"])],["План",_flag(r["plan_ready"])],
             ["Статей поставлено",_number(r["articles_queued"])],
             ["Отложено",_number(r["articles_deferred"])],["Расходы","Не записаны провайдером"]]
    if r["status"]=="failed":
        details.append(["Ошибка запуска","Сохранена в отчёте" if r.get("last_error") else "Причина не записана"])
    blocks=[{"type":"table","columns":["Показатель","Значение"],"rows":details}]
    articles=r["articles"]
    if articles:
        def publication(a):
            if a["publication_mismatch"]:
                return "Расхождение записей"
            if a["publication_hidden"]:
                return "Скрыта (по БД)"
            return "Подтверждена в БД" if a["published_confirmed"] else "Не подтверждена"
        blocks.append({"type":"table","columns":["Статья","Статус задачи","Критик","Публикация"],
            "rows":[[str(a["title"])[:200],SEO_STATUS_NAMES.get(a["task_status"],"Неизвестно"),
                     str(a["critic_status"])[:50],publication(a)] for a in articles[:20]]})
    if articles:
        blocks.append({"type": "chips", "items": [{"label": (str(a["title"])[:65] + " · статья")[:80],
            "capability": "show_seo_article", "params": {"task_id": a["task_id"]}} for a in articles[:20]]})
    if ctx.studio_role in (None, "owner", "co_owner"):
        action = {"queued": ("Подготовить отмену", "cancel_seo_run"),
                  "failed": ("Подготовить повтор", "retry_seo_run"),
                  "cancelled": ("Подготовить повтор", "retry_seo_run")}.get(r["status"])
        if action:
            blocks.append({"type": "chips", "items": [{"label": action[0],
                "capability": action[1], "params": {"task_id": r["id"]}}]})
    blocks.append(links_block(ctx,"seo","seo_queue","seo_metrics"))
    return Outcome("Запуск SEO №"+r["id"]+". Состояние по сохранённым данным, не проверка живости worker, "
        "HTTP или индексации. "+("Связанные статьи: первые 20 из выборки." if articles else
        "Связанные статьи в выборке не найдены.")+" Сводка ограничена существующими лимитами чтения артефактов.",
        blocks=blocks, diagnostic_tasks=[{"task_id": a["task_id"], "kind": "seo_article",
            "title": str(a["title"])[:140], "status": a["task_status"]} for a in articles[:20]])
