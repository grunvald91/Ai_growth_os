"""What each ability does. Only these functions touch the platform.

Every executor works through existing services (the same ones the Studio pages use), so tasks
keep their duplicate protection, owner approvals and audit records. Nothing here publishes anything.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.dispatcher.readers import ACTIVE, attention, latest_active_video, plans, upcoming_slots, work_rows
from app.dispatcher.registry import (CAPABILITIES, CHANNEL_LABELS, CancelVideoParams, CreativeParams, DepthParams, GoToParams,
                                     FillOpenSlotsParams, InsightsParams, PackageParams, PostParams, ReturnCandidatesParams, ScheduleParams, SlotOfferParams, VideoParams, page_href, page_label)
from app.dispatcher.outcome import Confirmation, Context, Outcome, links_block, task_block  # noqa: F401
from app.models.domain import Approval, Product, Task, ToolCall


_task_block = task_block
_links = links_block


# ---- reading -----------------------------------------------------------------------------

def _task_rows_outcome(ctx: Context, rows: list[dict], total: int, *, params=None, page: int = 1) -> Outcome:
    from app.api.content_studio_activity import ANIMATOR_PHASES, work_url
    from app.dispatcher.specialist_evidence import task_facts
    facts = task_facts(rows, total, page)
    if not rows:
        return Outcome("Подходящих заданий не найдено.", blocks=[_links(ctx, "work")],
                       no_data=True, specialist_facts=facts)
    table = {"type": "table", "columns": ["Задание", "Статус", "Этап / причина"],
             "rows": [[str(row["title"]), str(row["label"]),
                       str(row.get("display_summary") or ANIMATOR_PHASES.get(row.get("animator_stage")) or row.get("current_stage") or row.get("description") or "Не указано")]
                      for row in rows]}
    links = {"type": "links", "items": [{"label": str(row["title"])[:80] or "Открыть задание",
                                       "href": work_url(ctx.product.id, row)} for row in rows]}
    text = f"Найдено заданий: {total}."
    blocks = [table, links]
    if params is not None:
        first = (page - 1) * 8 + 1
        if total > len(rows):
            text += f" Показаны {first}–{first + len(rows) - 1}."
        if params.list_presentation == "list":
            from app.dispatcher.blocks import clean_blocks
            items = []
            for row, cells in zip(rows, table["rows"]):
                detail = cells[2]
                items.append({"kind": "video" if row.get("agent") == "whiteboard_renderer" else "task",
                              "title": cells[0].strip()[:140] or "Задание", "status": cells[1][:80],
                              "href": work_url(ctx.product.id, row),
                              "detail": detail if len(detail) <= 1000 else detail[:990] + "…",
                              "link_label": "Открыть задание"})
            cards = clean_blocks([{"type": "resource_list", "title": "Задания", "filterable": True, "items": items}])
            if cards:
                blocks = cards
        base = params.model_dump(mode="json")
        def chip(label, **changes):
            return {"label": label, "capability": "list_tasks",
                    "params": {k: str(v) for k, v in {**base, "page": page, **changes}.items()}}
        controls = [chip("Показать таблицу" if params.list_presentation == "list" else "Показать карточки",
                         list_presentation="table" if params.list_presentation == "list" else "list")]
        if page > 1:
            controls.append(chip("Предыдущая страница", page=page - 1))
        if page * 8 < total and page < 1000:
            controls.append(chip("Следующая страница", page=page + 1))
        blocks.append({"type": "chips", "items": controls})
    elif total > len(rows):
        text += f" Показаны первые {len(rows)}."
    return Outcome(text, blocks=[*blocks, _links(ctx, "work")],
                   diagnostic_tasks=[{"task_id": str(row["id"]), "title": str(row["title"])[:140],
                                      "status": str(row["state"])} for row in rows[:8]], specialist_facts=facts)


async def list_tasks(ctx: Context, params) -> Outcome:
    from app.api.content_studio_activity import work_page
    result = work_page(ctx.db, ctx.product.id, tab=params.tab, kind=params.kind,
                       query=params.query, page_size=8, page=params.page)
    return _task_rows_outcome(ctx, result["items"], result["total"], params=params, page=result["page"])


async def show_task(ctx: Context, params) -> Outcome:
    from sqlalchemy import select
    from app.api.content_studio_activity import WORK_AGENTS, _work_items_for_tasks
    task = ctx.db.scalar(select(Task).where(Task.id == params.task_id,
                         Task.product_id == ctx.product.id, Task.assigned_agent.in_(WORK_AGENTS)))
    if task is None:
        return Outcome("Не нашёл такое задание в выбранной компании.", ok=False,
                       blocks=[_links(ctx, "work")])
    rows = _work_items_for_tasks(ctx.db, ctx.product.id, [task])
    outcome = _task_rows_outcome(ctx, rows, len(rows))
    if ctx.studio_role in (None, "owner", "co_owner"):
        capability = None
        label = ""
        if task.assigned_agent == "whiteboard_renderer" and task.status.value == "failed":
            capability, label = "resume_video", "Продолжить видео"
        elif task.assigned_agent in {"content_factory", "content_creative", "content_editor"} and task.status.value in {"failed", "cancelled"}:
            capability, label = "retry_content_task", "Повторить задание"
        if capability:
            outcome.blocks.append({"type": "chips", "items": [{"label": label, "capability": capability,
                                                               "params": {"task_id": str(task.id)}}]})
    return outcome


async def show_work(ctx: Context, params) -> Outcome:
    from app.api.content_studio_activity import work_url
    rows = work_rows(ctx.db, ctx.product.id)
    active = sorted((row for row in rows if row["state"] in ACTIVE),
                    key=lambda row: (row.get("created_at") or "", row["id"]))
    if not active:
        return Outcome("Сейчас ничего не выполняется.", "Сейчас ничего не выполняется.",
                       [_links(ctx, "work")], no_data=True)
    table = {"type": "table", "columns": ["Задание", "Статус"],
             "rows": [[row["title"], row["label"]] for row in active]}
    spoken = f"В работе {len(active)}. Подробности на экране."
    links = {"type": "links", "items": [{"label": f"Открыть: {row['title'][:60]}", "href": work_url(ctx.product.id, row)}
                                        for row in active]}
    return Outcome(f"В работе: {len(active)}.", spoken, [table, links],
                   diagnostic_tasks=[{"task_id": str(row["id"]), "title": str(row["title"])[:140],
                                      "status": str(row["state"])} for row in active[:8]])


async def show_review(ctx: Context, params) -> Outcome:
    notes = sorted(attention(ctx.db, ctx.product.id),
                   key=lambda note: (note.get("created_at") or "", note["id"]))
    if not notes:
        return Outcome("Ничего не ждёт вашего решения.", "Ничего не ждёт вашего решения.", [_links(ctx, "review")])
    # A compact, typed card is more useful than a long wall of 80-character
    # blue links. Preserve the underlying URLs and the original chronology.
    newest = materials.find_material(ctx, None)
    pending_id = str(newest.id) if newest is not None else None
    candidates = [note for note in notes if note["id"] != pending_id]
    shown = candidates[-8:]  # the newest eight, oldest -> newest
    resources = [{
        "kind": note.get("resource_kind", "material"),
        **({"video_format": note["video_format"]} if note.get("video_format") else {}),
        "title": str(note.get("resource_title") or note["text"]).strip()[:140],
        "status": str(note.get("resource_status") or "Требует внимания")[:80],
        "href": note["url"],
    } for note in shown]
    blocks: list[dict] = []
    if resources:
        blocks.append({"type": "resource_list", "title": "Материалы на проверке",
                       "filterable": True, "items": resources})
    # Older records aren't lost: the full read-only review list is still here.
    if len(candidates) > len(shown):
        blocks.append({"type": "links", "items": [
            {"label": "Посмотреть все материалы", "href": f"/studio/products/{ctx.product.id}/review"}]})
    if newest is not None:  # Keep the actionable approval card near the composer.
        blocks += [materials.card(ctx, newest),
                   {"type": "chips", "items": [{"label": "Утвердить", "capability": "approve_material",
                                                "params": {"material_id": str(newest.id)}}]}]
    return Outcome(f"Требует внимания: {len(notes)}.",
                   f"Требует внимания: {len(notes)}. Материалы на экране.", blocks)


async def show_plan(ctx: Context, params) -> Outcome:
    active, draft = plans(ctx.db, ctx.product.id)
    if active is None and draft is None:
        return Outcome("Контент-плана пока нет. Могу поставить задание его составить.",
                       "Контент-плана пока нет.", [_links(ctx, "plan")])
    blocks: list[dict] = []
    if active is not None:
        slots = upcoming_slots(active[1])
        from app.api.content_studio import platform_label
        # The plan carries its own time zone (Moscow by default); the server clock may be UTC.
        try:
            zone = ZoneInfo(str(active[1].get("timezone") or "Europe/Moscow"))
        except (ValueError, KeyError):  # ZoneInfoNotFoundError is a KeyError
            zone = ZoneInfo("Europe/Moscow")
        if slots:
            blocks.append({"type": "table", "columns": ["Когда", "Площадка", "Тема"],
                           "rows": [[slot["_when"].astimezone(zone).strftime("%d.%m %H:%M"),
                                     platform_label(slot.get("platform")), str(slot.get("topic", ""))]
                                    for slot in slots[:8]]})
        text = f"План утверждён. Впереди публикаций: {len(slots)}." + (" Показаны ближайшие." if len(slots) > 8 else "")
    else:
        text = "Утверждённого плана нет."
    if draft is not None:
        text += " Есть черновик нового плана, он ждёт утверждения."
    blocks.append(_links(ctx, "plan"))
    return Outcome(text, text, blocks)


async def go_to(ctx: Context, params: GoToParams) -> Outcome:
    from app.dispatcher.registry import PLATFORM_GUIDE
    label = page_label(params.target)
    guide = PLATFORM_GUIDE.get(params.target, label)
    return Outcome(guide + " Откройте раздел по кнопке.", f"{label} — на экране кнопка.",
                   [{"type": "links", "items": [{"label": label, "href": page_href(params.target, ctx.product.id)}]}])


async def show_schedule(ctx: Context, params: ScheduleParams) -> Outcome:
    """Bookings, free times, load or the next client. Read-only; numbers and names come from the booking platform."""
    from app.schedule import views
    from app.schedule.source import source_for
    source = source_for(ctx.db, ctx.settings, ctx.product, ctx.account)
    if source is None:
        from app.schedule.source import linked_business_ids
        if len(linked_business_ids(ctx.db, ctx.product.id)) > 1:
            return Outcome("С этим профилем связано несколько заведений. Выберите организацию в ServGo, "
                           "чтобы не смешать данные расписаний.", "Выберите организацию для анализа.",
                           [_links(ctx, "schedule")], no_data=True)
        return Outcome("Расписание записей я пока не вижу: заведение не связано с этой компанией. "
                       "Открыть его можно в админке ServGo.",
                       "Расписание записей я пока не вижу: заведение не связано с компанией.",
                       [_links(ctx, "schedule")], no_data=True)
    now = datetime.now(ZoneInfo(views.SCHEDULE_TZ)).replace(tzinfo=None)
    period = "week" if params.view == "next" else params.period
    first, last = views.period_dates(period, now.date())
    schedule = await asyncio.to_thread(source.fetch, first, last, with_slots=params.view == "free")
    if schedule is None:
        return Outcome("Сейчас не вижу расписание: онлайн-запись не отвечает. Остальное работает.",
                       "Сейчас не вижу расписание, онлайн-запись не отвечает.", [_links(ctx, "schedule")], no_data=True)
    # Preserve source field presence before model_copy adds the filtered fields.
    evidence_fields = frozenset(schedule.model_fields_set)
    # The provider is expected to honour the requested dates; enforce the same
    # bounds for the summary, calendar and table even if it returns extra rows.
    schedule = schedule.model_copy(update={
        "bookings": [b for b in schedule.bookings if first <= b.date <= last],
        "free_slots": [s for s in schedule.free_slots if first <= s.date <= last],
    })
    label = source.business_label
    if params.view == "free":
        view = views.free_view(schedule, period, label)
    elif params.view == "load":
        view = views.load_view(schedule, period, first, last, label)
    elif params.view == "next":
        view = views.next_view(schedule, now, label)
    else:
        view = views.bookings_view(schedule, period, first, last, label)
    blocks = list(view.blocks)
    if params.view in {"bookings", "free"}:
        from app.dispatcher.blocks import clean_blocks
        candidate = views.calendar_block(schedule, first, last, params.view)
        available = clean_blocks([candidate]) if candidate else []
        use_calendar = bool(available and params.schedule_presentation == "calendar")
        if use_calendar:
            blocks = available
        if available:
            next_presentation = "table" if use_calendar else "calendar"
            blocks.append({"type": "chips", "items": [{
                "label": "Показать таблицу" if use_calendar else "Показать календарь",
                "capability": "show_schedule", "params": {"view": params.view, "period": params.period,
                    "schedule_presentation": next_presentation}}]})
        elif params.schedule_presentation == "calendar":
            view.text += " Календарь недоступен для такого объёма; показываю таблицу."
    elif params.schedule_presentation == "calendar":
        view.text += " Для этого вида расписания показываю таблицу."
    from app.dispatcher.specialist_evidence import schedule_facts
    return Outcome(view.text, view.spoken, [*blocks, _links(ctx, "schedule")],
                   specialist_facts=schedule_facts(schedule, first, last, params.view, period,
                                                   source_fields=evidence_fields))


# ---- business insights -------------------------------------------------------------------

def _no_booking_data(ctx: Context, reason: str) -> Outcome:
    if reason == "no_link":
        return Outcome("Данные записей я пока не вижу: заведение не связано с этой компанией. "
                       "Открыть его можно в админке ServGo.",
                       "Данные записей я пока не вижу: заведение не связано с компанией.",
                       [_links(ctx, "schedule")], no_data=True)
    return Outcome("Сейчас не вижу данные записей: онлайн-запись не отвечает. Остальное работает.",
                   "Сейчас не вижу данные записей, онлайн-запись не отвечает.", [_links(ctx, "schedule")], no_data=True)


async def _insights(ctx: Context, days: int | None):
    """(insights, None) or (None, outcome to show instead)."""
    from app.insights import service
    resolved = service.resolve(ctx.db, ctx.settings, ctx.product, ctx.account, days)
    if resolved is None:
        return None, _no_booking_data(ctx, "no_link")
    insights = await asyncio.to_thread(service.read, *resolved)
    if insights is None:
        return None, _no_booking_data(ctx, "unavailable")
    return insights, None


async def show_insights(ctx: Context, params: InsightsParams) -> Outcome:
    """Facts about the business over the chosen depth. Read-only; every figure is computed from the platform's rows."""
    from app.insights.settings import depth_for
    insights, failure = await _insights(ctx, params.days)
    if insights is None:
        return failure
    lines, rows = insights.view(params.topic)
    chips = []
    if params.topic != "all":
        chips.append({"label": "Показать всё", "capability": "show_insights",
                      "params": {"days": str(insights.depth_days), "presentation": params.presentation}})
    if params.topic in ("all", "clients"):
        chips.append({"label": "Кого пригласить повторно", "capability": "show_return_candidates", "params": {}})
    chips.append({"label": "Передать маркетинг-команде", "capability": "send_to_team", "params": {}})
    periods = [{"label": f"За {days} дней", "capability": "show_insights",
                "params": {"days": str(days), "topic": params.topic, "presentation": params.presentation}}
               for days in (7, 30, 90) if days != insights.depth_days]
    if params.topic == "all":
        chips.append({"label": "Динамика записей", "capability": "show_insights",
                      "params": {"topic": "trend", "days": str(insights.depth_days),
                                 "presentation": params.presentation}})
    note = ""
    if params.days and params.days != depth_for(ctx.db, ctx.product.id):
        note = f"\n(Срок {params.days} дн. — только для этого просмотра. Сохранить как обычный: «смотри за {params.days} дней».)"
    from app.insights.charts import chart_for, metrics_for, trend_points
    from app.dispatcher.blocks import clean_blocks
    candidate = chart_for(insights, params.topic)
    available = clean_blocks([candidate]) if candidate else []
    chart = available[0] if available and params.presentation != "table" else None
    summary = metrics_for(insights) if params.topic == "all" and params.presentation != "table" else None
    if params.presentation == "chart" and chart is None:
        lines.append("Для этого показателя нет сопоставимых данных для графика; показываю таблицу.")
    if available:
        presentation = "table" if chart is not None else "chart"
        chips.insert(0, {"label": "Только таблица" if presentation == "table" else "Показать график",
                         "capability": "show_insights",
                         "params": {"days": str(insights.depth_days), "topic": params.topic,
                                    "presentation": presentation}})
    if params.topic == "trend":
        points, unit, explanation = trend_points(insights)
        lines.append(explanation)
        if chart is None:
            rows = [*rows, *[[p["label"], f'{p["value"]:g} {unit}'] for p in points]]
    from app.dispatcher.specialist_evidence import insight_facts
    return Outcome("\n".join(lines) + note, " ".join(lines[:2]),
                   [*([summary] if summary else []),
                    {"type": "chips", "items": periods},
                    *([chart] if chart else []),
                    {"type": "table", "columns": ["Показатель", "Значение"], "rows": rows},
                    {"type": "chips", "items": chips}, _links(ctx, "schedule")],
                   specialist_facts=insight_facts(insights, params.topic))



async def fill_open_slots(ctx: Context, params: FillOpenSlotsParams) -> Outcome:
    """Read-only service-specific availability and past-client suggestions."""
    from datetime import timedelta
    from app.insights.opportunities import matching_slots
    from app.schedule.source import source_for
    from app.schedule.views import day_label, period_dates
    from app.insights.settings import AHEAD_DAYS

    source = source_for(ctx.db, ctx.settings, ctx.product, ctx.account)
    if source is None:
        return _no_booking_data(ctx, "no_link")
    today = datetime.now(ZoneInfo("Europe/Moscow")).date()
    if params.service_id is None:
        catalog = await asyncio.to_thread(source.fetch, today, today)
        if catalog is None:
            return _no_booking_data(ctx, "unavailable")
        if not catalog.services:
            return Outcome("Список основных активных услуг пуст или BookingBot ещё не передаёт "
                           "каталог. Слоты без подтверждённой услуги не предлагаю.",
                           "Не вижу список услуг для подбора свободного времени.", no_data=True)
        page_size = 12
        first_item = (params.page - 1) * page_size
        services = catalog.services[first_item:first_item + page_size]
        if not services:
            return Outcome("На этой странице услуг нет. Покажу начало списка.",
                           "Страница услуг пуста.",
                           [{"type": "chips", "items": [{
                               "label": "Первая страница", "capability": "fill_open_slots",
                               "params": {"period": params.period, "page": "1"}}]}])
        chips = [{"label": service.name[:45], "capability": "fill_open_slots",
                  "params": {"service_id": str(service.id), "period": params.period}}
                 for service in services]
        if params.page > 1:
            chips.append({"label": "Предыдущие услуги", "capability": "fill_open_slots",
                          "params": {"period": params.period, "page": str(params.page - 1)}})
        if first_item + page_size < len(catalog.services):
            chips.append({"label": "Другие услуги", "capability": "fill_open_slots",
                          "params": {"period": params.period, "page": str(params.page + 1)}})
        return Outcome("Выберите услугу, чтобы проверить её реальную длительность, "
                       "свободное время у мастеров и историю клиентов. "
                       "Это только анализ, никаких рассылок.",
                       "Выберите услугу для поиска свободных часов.",
                       [{"type": "chips", "items": chips}, _links(ctx, "schedule")])

    # Read history and future bookings without expensive availability calculations.
    history = await asyncio.to_thread(
        source.fetch, today - timedelta(days=180),
        today + timedelta(days=AHEAD_DAYS - 1))
    if history is None:
        return _no_booking_data(ctx, "unavailable")
    service = next((item for item in history.services if item.id == params.service_id), None)
    if service is None:
        return Outcome("Эта услуга не найдена у выбранной организации. "
                       "Выберите услугу из актуального списка.",
                       "Услуга недоступна.", no_data=True)
    first, last = period_dates(params.period, today)
    availability = await asyncio.to_thread(
        source.fetch, first, last, with_slots=True, slot_service_id=params.service_id)
    if availability is None:
        return _no_booking_data(ctx, "unavailable")
    if not availability.services:
        return Outcome("BookingBot ещё не подтверждает доступность по конкретной услуге. "
                       "Не буду предлагать непроверенные окна.", "Нет достоверных данных о свободном времени.",
                       no_data=True)
    options = matching_slots(history, availability, today, params.service_id)
    if not options:
        return Outcome(f"Для услуги «{service.name}» на выбранный период "
                       "подтверждённых свободных стартов не нашёл.",
                       "Свободного времени для этой услуги не найдено.",
                       [{"type": "chips", "items": [
                           {"label": "Другая услуга", "capability": "fill_open_slots",
                            "params": {"period": params.period}},
                           {"label": "Ближайшая неделя", "capability": "fill_open_slots",
                            "params": {"service_id": str(params.service_id), "period": "week"}}]},
                        _links(ctx, "schedule")])

    rows = []
    chips = []
    chosen_resources: set[int] = set()
    for option in options:
        names = ", ".join(f"{c.name} ({c.visits} виз.)" for c in option.clients) or "Нет по истории"
        rows.append([day_label(option.date), option.time, option.resource, names])
        if option.resource_id not in chosen_resources and len(chips) < 3:
            chosen_resources.add(option.resource_id)
            chips.append({"label": f"Подготовить пост: {day_label(option.date)} {option.time} · {option.resource[:18]}",
                          "capability": "prepare_slot_offer",
                          "params": {"service_id": str(params.service_id),
                                     "resource_id": str(option.resource_id),
                                     "day": option.date.isoformat(), "time": option.time}})

    text = (f"«{service.name}»: проверенные варианты начала записи — {len(options)} "
            f"(показаны первые {len(options)}). Клиенты рядом — те, кто раньше завершил эту услугу "
            "и не записан в ближайшие 14 дней; это предложения для проверки, "
            "не согласие на сообщения. Начала могут перекрываться по времени: "
            "нельзя считать их независимыми свободными часами или гарантированной выручкой. "
            "Свободное время не забронировано.")
    return Outcome(text, f"Нашёл {len(options)} вариантов начала записи. Таблица на экране.",
                   [{"type": "table", "columns": ["Дата", "Начало", "Мастер/зал",
                                                 "Клиенты из истории (не аудитория рассылки)"], "rows": rows},
                    {"type": "chips", "items": chips}, _links(ctx, "schedule")])


async def prepare_slot_offer(ctx: Context, params: SlotOfferParams) -> Outcome:
    """Queue a draft for the content team only after a fresh authoritative slot check."""
    from app.schedule.source import source_for
    from app.content.service import queue_content
    source = source_for(ctx.db, ctx.settings, ctx.product, ctx.account)
    if source is None:
        return _no_booking_data(ctx, "no_link")
    today = datetime.now(ZoneInfo("Europe/Moscow")).date()
    if not today <= params.day <= today + timedelta(days=6):
        return Outcome("Для подготовки предложения выберите время в ближайшие семь дней.",
                       "Выберите ближайшую дату.", ok=False)
    schedule = await asyncio.to_thread(source.fetch, params.day, params.day,
                                       with_slots=True, slot_service_id=params.service_id)
    if schedule is None:
        return _no_booking_data(ctx, "unavailable")
    service = next((s for s in schedule.services if s.id == params.service_id), None)
    free = next((s for s in schedule.free_slots if s.resource_id == params.resource_id
                 and s.service_id == params.service_id and params.time in s.times), None)
    if service is None or free is None:
        return Outcome("Это время для выбранной услуги сейчас недоступно. "
                       "Откройте свежий подбор и выберите другое.",
                       "Свободное время изменилось.", ok=False,
                       blocks=[{"type": "chips", "items": [
                           {"label": "Перепроверить время", "capability": "fill_open_slots",
                            "params": {"service_id": str(params.service_id), "period": "week"}}]}])
    # No names, client IDs, contacts or list of CRM candidates enter the content task.
    topic = (f"Мягкое приглашение на услугу «{service.name[:55]}» "
             f"{params.day:%d.%m.%Y} в {params.time}, {str(free.resource or 'специалист')[:55]}. "
             "Без скидок и обещаний брони; ссылка на онлайн-запись ServGo. "
             "Перед публикацией проверить актуальность слота.")
    try:
        task = queue_content(ctx.db, ctx.product.id, topic, format="post", channel=params.channel)
    except (ValueError, LookupError):
        ctx.db.rollback()
        return Outcome("Не удалось передать черновик команде.", "Задание не создано.", ok=False)
    return Outcome("Маркетинговой команде передано задание подготовить пост. "
                   "Клиентские контакты и персональные данные не переданы. "
                   "Пост не публикуется автоматически, а свободное время не резервируется.",
                   "Пост готовится. Публикации и рассылки не запущены.",
                   [_task_block(ctx, task, "Предложение для свободного времени",
                                f"/studio/products/{ctx.product.id}/tasks/{task.id}")],
                   task_id=task.id)


async def show_return_candidates(ctx: Context, params: ReturnCandidatesParams) -> Outcome:
    """Read-only named opportunities for the authenticated owner, never sent to the team."""
    from datetime import timedelta
    from app.insights.retention import find_return_candidates
    from app.insights.settings import AHEAD_DAYS
    from app.schedule.source import source_for
    source = source_for(ctx.db, ctx.settings, ctx.product, ctx.account)
    if source is None:
        return _no_booking_data(ctx, "no_link")
    today = datetime.now(ZoneInfo("Europe/Moscow")).date()
    schedule = await asyncio.to_thread(
        source.fetch, today - timedelta(days=params.days),
        today + timedelta(days=AHEAD_DAYS - 1))
    if schedule is None:
        return _no_booking_data(ctx, "unavailable")
    today = schedule.today or today
    eligible, candidates = find_return_candidates(schedule, today, params.days, AHEAD_DAYS)
    if not eligible:
        return Outcome(
            f"За последние {params.days} дней не нашёл клиентов с минимум тремя "
            "отмеченными выполненными визитами. Пока нельзя делать вывод о периодичности.",
            "Для оценки повторных визитов пока недостаточно подтверждённой истории.",
            [{"type": "links", "items": [{"label": "Клиенты в CRM",
                                          "href": "https://servgo.ru/admin/contacts"}]}])
    summary = (f"Возможная задержка повторного визита у {len(candidates)} из {eligible} "
               f"клиентов с тремя и более выполненными визитами за {params.days} дней. "
               f"У них нет записи в ближайшие {AHEAD_DAYS} дней. "
               "Это список для проверки, а не доказательство, что клиент потерян.")
    rows = [[person.client_name, person.last_visit.strftime("%d.%m.%Y"),
             f"{person.usual_interval_days:g} дн.", str(person.days_since_visit)]
            for person in candidates[:20]]
    blocks = []
    if rows:
        blocks.append({"type": "table",
                       "columns": ["Клиент", "Последний выполненный визит",
                                   "Обычный интервал", "Дней с визита"], "rows": rows})
        if len(candidates) > 20:
            summary += " Показаны первые 20 случаев с наибольшей задержкой."
    blocks.append({"type": "links", "items": [{"label": "Открыть клиентскую CRM",
                                              "href": "https://servgo.ru/admin/contacts"}]})
    return Outcome(summary, f"Возможная задержка у {len(candidates)} клиентов. Список на экране.", blocks)


async def set_insights_depth(ctx: Context, params: DepthParams) -> Outcome:
    from app.insights.settings import set_depth
    from app.schedule.views import _count
    set_depth(ctx.db, ctx.product.id, params.days, ctx.account)
    ctx.db.add(ToolCall(product_id=ctx.product.id, tool_name="dispatcher", operation="set_insights_depth",
                        request_data={"params": {"days": params.days}, "account": ctx.account},
                        response_data={"ok": True}, status="executed", executed_at=datetime.now(timezone.utc)))
    ctx.db.commit()
    word = _count(params.days, "день", "дня", "дней")
    return Outcome(f"Готово. Теперь при разборе бизнеса смотрю назад на {params.days} {word}.",
                   f"Готово, теперь смотрю назад на {params.days} {word}.",
                   [{"type": "chips", "items": [{"label": "Показать итоги бизнеса", "capability": "show_insights",
                                                 "params": {}}]}])


async def send_to_team(ctx: Context, params) -> Outcome:
    """Store the facts as metrics (evidence) and queue the marketing team's review over them. Publishes nothing."""
    from app.insights import metrics
    from app.insights.worker import queue
    insights, failure = await _insights(ctx, None)
    if insights is None:
        return failure
    rows = metrics.store(ctx.db, ctx.product.id, insights)
    task, created = queue(ctx.db, ctx.product.id, insights.depth_days, len(rows))
    block = _task_block(ctx, task, "Разбор данных бизнеса", f"/studio/products/{ctx.product.id}/tasks/{task.id}")
    if not created:
        return Outcome("Команда уже разбирает цифры бизнеса. Сообщу, когда будут решения.",
                       "Команда уже разбирает цифры. Сообщу, когда будут решения.", [block], task_id=task.id)
    from app.schedule.views import _count
    text = (f"Передал команде цифры записей за {insights.depth_days} дн. "
            f"({len(rows)} {_count(len(rows), 'показатель', 'показателя', 'показателей')}). "
            "Разбор займёт несколько минут: вернусь с решениями, что оставить, остановить, усилить и проверить. "
            "Ничего не публикуется и не тратится на рекламу.")
    if insights.low_data:
        text += f" Данных пока мало (записей: {insights.bookings}), поэтому команда будет осторожна в выводах."
    return Outcome(text, "Передал цифры команде. Скоро вернусь с решениями.", [block], task_id=task.id)


# ---- creating work -----------------------------------------------------------------------

def _context_details(params) -> list[str]:
    details = []
    if params.audience:
        details.append(f"Аудитория: {params.audience}.")
    if params.editorial_brief:
        preview = params.editorial_brief[:180]
        details.append(f"Требования: {preview}" + ("…" if len(params.editorial_brief) > 180 else ""))
    return details


async def describe_create_post(ctx: Context, params: PostParams) -> Confirmation:
    return Confirmation(
        title="Подготовить пост?",
        details=[f"Тема: {params.topic}.", f"Площадка: {CHANNEL_LABELS[params.channel]}.",
                 *_context_details(params),
                 *([f"Изображение: {params.image_ratio}.",
                    "Один платный вызов генератора и один вызов визуального критика. "
                    "Серьёзный дефект блокирует изображение; мелкие замечания не задерживают материал."]
                   if params.image_model != "none" else []),
                 "Готовые материалы придут на проверку; автоматической публикации нет."],
        params=params.model_dump(exclude_none=True), confirm_label="Создать",
        paid=params.image_model != "none",
    )


async def create_post(ctx: Context, params: PostParams) -> Outcome:
    from app.content.service import queue_content
    try:
        if params.image_model != "none":
            from app.content.creative_images import resolve_model
            from app.content.vk_image_critic import critic_profile
            resolve_model(ctx.settings, params.image_model)
            critic_profile(ctx.settings)
        task = queue_content(ctx.db, ctx.product.id, params.topic, format="post", channel=params.channel,
                             audience=params.audience, editorial_brief=params.editorial_brief,
                             image_model=params.image_model, image_ratio=params.image_ratio,
                             commit=not ctx.defer_content_queue_commit)
    except (ValueError, LookupError):
        ctx.db.rollback()
        return Outcome("Не получилось поставить пост в работу: проверьте тему и площадку.",
                       "Не получилось поставить пост в работу.", ok=False)
    label = CHANNEL_LABELS[params.channel]
    visual = " с иллюстрацией" if params.image_model != "none" else ""
    text = f"Принял. Готовлю пост{visual} для {label} на тему «{params.topic}». Результат будет в задании."
    return Outcome(text, f"Принял, готовлю пост{visual} для {label}.",
                   [_task_block(ctx, task, f"Пост для {label}: {params.topic}",
                                f"/studio/products/{ctx.product.id}/tasks/{task.id}")], task_id=task.id)


async def describe_create_creative(ctx: Context, params: CreativeParams) -> Confirmation:
    labels = {"story": "Stories", "short_video": "Видеосценарий", "static_image": "Изображение"}
    item = labels[params.format]
    details = [f"Тема: {params.topic}.", f"Формат: {item}."]
    if params.frame_count is not None:
        details.append(f"Экранов: {params.frame_count}.")
    platform = params.platform or {"story": "telegram", "short_video": "youtube_shorts", "static_image": "telegram"}[params.format]
    details.append(f"Площадка: {platform}.")
    if params.format in {"story", "static_image"}:
        from app.content.creative_images import image_aspect_ratio
        details.append(f"Пропорции: {image_aspect_ratio(params.format, platform, requested=params.aspect_ratio)}.")
        selected = params.image_model or "auto"
        details.append(f"Генерация изображений: {selected}.")
    details.extend(_context_details(params))
    if params.format == "short_video":
        details.append("Это видеосценарий, не готовый MP4.")
    else:
        details.append("После раскадровки будут созданы готовые PNG. Платные вызовы модели начинаются только после подтверждения.")
    details.append("Без отдельного согласования ничего не публикуется.")
    return Confirmation(title=f"Подготовить {item}?", details=details,
                        params=params.model_dump(exclude_none=True), confirm_label="Создать")


async def confirm_create_creative(ctx: Context, stored: dict, via: str) -> Outcome:
    from app.content.creative import CreativeRequest, queue_creative
    from pydantic import ValidationError
    try:
        params = CreativeParams.model_validate(stored)
        command = CreativeRequest(mode="creative", product_id=ctx.product.id, topic=params.topic,
                                  format=params.format,
                                  platform=params.platform or {"story": "telegram", "short_video": "youtube_shorts", "static_image": "telegram"}[params.format],
                                  frame_count=params.frame_count, audience=params.audience,
                                  editorial_brief=params.editorial_brief,
                                  image_model=(params.image_model or
                                               ("auto" if params.format in {"story", "static_image"} else "none")),
                                  aspect_ratio=params.aspect_ratio,
                                  brand_mode="auto" if params.format == "story" else "classic")
        task = queue_creative(ctx.db, command, settings=ctx.settings,
                              commit=not ctx.defer_content_queue_commit)
    except (ValueError, ValidationError, LookupError):
        ctx.db.rollback()
        return Outcome("Не удалось создать задание. Проверьте тему, формат и площадку.", ok=False)
    label = {"story": "Stories", "short_video": "Видеосценарий", "static_image": "Изображение"}[params.format]
    amount = f" ({params.frame_count} экранов)" if params.frame_count else ""
    return Outcome(f"Принял. Готовлю {label}{amount} на тему «{params.topic}». Результат появится в заданиях.",
                   blocks=[_task_block(ctx, task, f"{label}{amount}: {params.topic}",
                                       f"/studio/products/{ctx.product.id}/tasks/{task.id}")], task_id=task.id)


async def describe_create_package(ctx: Context, params: PackageParams) -> Confirmation:
    return Confirmation(title="Создать полный пакет?",
        details=[f"Тема: {params.topic}.", "Включены статья, адаптации и видеосценарии.",
                 *_context_details(params),
                 "Готовый анимированный MP4 не входит и отдельно оплачивается.",
                 "Публикация не запускается автоматически."],
        params=params.model_dump(exclude_none=True), confirm_label="Создать")


async def confirm_create_package(ctx: Context, stored: dict, via: str) -> Outcome:
    from app.content.service import queue_content
    try:
        params = PackageParams.model_validate(stored)
        task = queue_content(ctx.db, ctx.product.id, params.topic, format="package",
                             audience=params.audience, editorial_brief=params.editorial_brief,
                             commit=not ctx.defer_content_queue_commit)
    except (ValueError, LookupError):
        ctx.db.rollback()
        return Outcome("Не удалось создать пакет. Уточните тему.", ok=False)
    return Outcome(f"Принял. Готовлю полный пакет на тему «{params.topic}».",
        blocks=[_task_block(ctx, task, f"Полный пакет: {params.topic}",
                            f"/studio/products/{ctx.product.id}/tasks/{task.id}")], task_id=task.id)


async def make_plan(ctx: Context, params) -> Outcome:
    from app.content.calendar import queue_plan
    try:
        task = queue_plan(ctx.db, ctx.product.id)
    except LookupError:
        ctx.db.rollback()
        return Outcome("Компания не найдена.", ok=False)
    except ValueError:
        ctx.db.rollback()
        return Outcome("Не удалось поставить контент-план в очередь. Проверьте профиль компании "
                       "и откройте раздел «Контент-план» для повторного запуска.",
                       blocks=[_links(ctx, "plan")], ok=False)
    # A task ID is the receipt; never claim a new draft already exists.
    text = ("Контент-план готовится. Задание уже в работе, его статус доступен по ссылке."
            if task.status.value == "running" else
            "Задание на контент-план в очереди. Результат появится после генерации "
            "и будет ожидать вашего утверждения.")
    return Outcome(text, text,
                   [_task_block(ctx, task, "Контент-план", f"/studio/products/{ctx.product.id}/tasks/{task.id}"),
                    _links(ctx, "plan")],
                   task_id=task.id)


async def describe_seo_factory(ctx: Context, params) -> Outcome | Confirmation:
    from app.seo.activation import is_enabled
    if getattr(ctx, "studio_role", None) not in (None, "owner", "co_owner"):
        return Outcome("Запускать платный SEO-завод может только владелец компании.", ok=False)
    if not is_enabled(ctx.db, ctx.product.id):
        href = f"/studio/products/{ctx.product.id}/seo"
        return Outcome("SEO-завод для этой компании выключен. Подключите его кнопкой в разделе SEO-завод.",
                       "SEO-завод выключен. Подключите его в настройках компании.",
                       [{"type": "links", "items": [{"label": "Подключить SEO-завод", "href": href}]}], ok=False)
    focus = getattr(params, "focus", None)
    horizon_days = getattr(params, "horizon_days", 7)
    return Confirmation(
        title="Запустить SEO-завод?",
        details=([f"Фокус: {focus}."] if focus else []) + [
            "План на месяц (30 дней)." if horizon_days == 30 else "План на неделю (7 дней).",
            "Команда соберёт реальные запросы клиентов из подсказок Яндекса и Google.",
            "Составит контент-план статей под воронку и поставит статьи в работу.",
            "Каждая статья проверяется критиком; чистые статьи сразу выходят в блог, остальные ждут вас.",
            "Это много обращений к ИИ: чем больше статей в плане, тем дольше и дороже."],
        params={"focus": focus, "horizon_days": horizon_days}, paid=True, confirm_label="Запустить")


async def confirm_seo_factory(ctx: Context, stored: dict, via: str) -> Outcome:
    from app.seo.factory import queue_factory
    # Recheck the role at confirmation time. A previously issued card never
    # grants write rights if the company membership was changed meanwhile.
    if getattr(ctx, "studio_role", None) not in (None, "owner", "co_owner"):
        return Outcome("Запускать платный SEO-завод может только владелец компании.", ok=False)
    try:
        task = queue_factory(ctx.db, ctx.product.id, stored.get("focus"),
                             horizon_days=stored.get("horizon_days", 7))
    except LookupError:
        ctx.db.rollback()
        return Outcome("Компания не найдена.", ok=False)
    return Outcome("Запустил SEO-завод. Сообщу, когда план будет готов и статьи пойдут в работу.",
                   "Запустил SEO-завод.", [_task_block(ctx, task, "SEO-завод", f"/studio/products/{ctx.product.id}/tasks/{task.id}")],
                   task_id=task.id)


async def describe_approve_plan(ctx: Context, params) -> Outcome | Confirmation:
    _, draft = plans(ctx.db, ctx.product.id)
    if draft is None:
        return Outcome("Черновика плана на утверждение нет. Могу составить новый.", "Черновика плана нет.", ok=False)
    row, plan = draft
    count = len(plan.get("slots") or [])
    return Confirmation(
        title="Утвердить контент-план?",
        details=[f"Публикаций в плане: {count}.", CAPABILITIES["approve_plan"].consequence,
                 "Сами публикации по-прежнему подтверждаются отдельно."],
        params={"plan_id": str(row.id)})


async def confirm_approve_plan(ctx: Context, stored: dict, via: str) -> Outcome:
    from app.content.calendar import approve_plan
    from app.models.domain import Artifact
    try:
        plan_id = UUID(str(stored["plan_id"]))
    except (KeyError, ValueError):
        return Outcome("Не нашёл план для утверждения.", ok=False)
    row = ctx.db.get(Artifact, plan_id)
    if row is None or row.product_id != ctx.product.id:
        return Outcome("Не нашёл план для утверждения.", ok=False)
    try:
        approve_plan(ctx.db, ctx.settings, plan_id)
    except ValueError as exc:
        ctx.db.rollback()
        return Outcome(str(exc), str(exc), ok=False)
    ctx.db.add(Approval(product_id=ctx.product.id, artifact_id=plan_id, action_type="dispatcher:approve_plan",
                        risk_level="YELLOW", status="approved", requested_by=ctx.account, decided_by=ctx.account,
                        decided_at=datetime.now(timezone.utc), reason=f"via={via}"))
    ctx.db.commit()
    return Outcome("План утверждён. Команда начнёт готовить материалы.", "План утверждён.", [_links(ctx, "plan")])


async def whiteboard_video(ctx: Context, params: VideoParams) -> Outcome:
    from app.api.whiteboard import CreateJob, _queue, job_state
    from app.content.whiteboard.contracts import parse_video_duration
    try:
        body = CreateJob(topic=params.topic, duration_seconds=parse_video_duration(params.length),
                         video_format=params.video_format,
                         call_to_action=params.call_to_action or "", cta_position=params.cta_position, logo_position=params.logo_position,
                         profile=params.profile, image_model=params.image_model, visual_review=params.visual_review,
                         science_mode=params.science_mode, max_api_calls=params.max_api_calls,
                         recovery_budget=params.recovery_budget,
                         source_script=params.source_script, background_notes=params.background_notes,
                         reference_materials=params.reference_materials)
        task = _queue(ctx.db, ctx.product, body, ctx.settings)
        state = job_state(ctx.db, ctx.product.id, task.id)
    except HTTPException as exc:
        ctx.db.rollback()
        return Outcome(str(exc.detail), ok=False)
    href = f"/studio/products/{ctx.product.id}/whiteboard/{task.id}"
    if state["status"] != "waiting_approval":
        return Outcome(f"Такое видео уже в работе: «{params.topic}».", "Такое видео уже в работе.",
                       [_task_block(ctx, task, f"Видео: {params.topic}", href)], task_id=task.id)
    confirmation = whiteboard_confirmation(task.id, state)
    return Outcome("Подготовил задание на видео. Оно платное, поэтому нужно ваше подтверждение.",
                   f"Подготовил задание на видео «{params.topic}». Это платная генерация. Запускаем?",
                   [_task_block(ctx, task, f"Видео: {params.topic}", href)], task_id=task.id,
                   confirmation=confirmation)


def whiteboard_confirmation(task_id, state):
    from app.content.whiteboard.runtime import WhiteboardModels, storyboard_quality_model
    request = state["request"]
    version = request.get("quality_policy_version", 0)
    quality_model = storyboard_quality_model(WhiteboardModels.model_validate(state["models"]), version) if version else None
    quality_text = (f"один проход · {quality_model}" if quality_model else "без отдельного вызова")
    if version == 2:
        quality_text = "независимая модель · " + quality_text
    return Confirmation(
        title=("Запустить анимационное видео?" if request.get("visual_style") == "motion_lite" else "Запустить рисованное видео?"),
        details=[f"Тема: {request['topic']}" + ("" if request["topic"].endswith((".", "?", "!")) else "."),
                 "Длина: авто, по содержанию (1–6 сцен)." if request["duration_seconds"] == "auto" else
                 ("Длина: около минуты, 6 сцен." if request["duration_seconds"] == 60 else "Длина: около 30 секунд, 3 сцены."),
                 "Призыв выключен." if request.get("cta_position") == "off" else
                 "Призыв " + {"start": "в начале", "middle": "в середине", "end": "в конце"}[request.get("cta_position", "end")]
                 + ": " + (request.get("call_to_action") or "подписаться на канал и поставить лайк") + ".",
                 *([] if request.get("logo_position", "off") == "off" else [
                     "Логотип: " + {"start":"в начале", "end":"в конце", "throughout":"весь ролик",
                                     "end_card":"финальная заставка"}[request["logo_position"]] + "."]),
                 f"Сценарист: {state['models']['storyboard']}.",
                 *([f"Резерв сценариста (при недоступности, в пределах лимита): {', '.join(state['storyboard_reserves'])}."] if state.get("storyboard_reserves") else []),
                 f"Рисунки: {state['models']['image']}.",
                 f"Озвучка: {state['models']['speech']} · {state['request']['voice']}.",
                 *(["Резерв озвучки: " + ", ".join(x["model"] for x in state["speech_reserves"])] if state.get("speech_reserves") else []),
                 *([f"Визуальный критик и разметка: {', '.join(state['vision_models']['initial'])}.",
                    f"Повторная визуальная проверка: {', '.join(state['vision_models']['final'])}; сначала другое семейство."]
                    if state.get("vision_policy_version") == 2 else []),
                 *(["Все попытки входят в общий предел; автоматические резервы без дополнительных подтверждений."] if state.get("recovery_policy_version") else []),
                 f"Научное подтверждение: {'включено' if state['request'].get('science_mode') == 'scientific' else 'выключено'}.",
                 *(['Если найдены противоречия: одна точечная правка и одна независимая перепроверка.'] if state.get('science_repair_enabled') else []),
                 f"Проверка рисунков: {'да' if state['visual_review_enabled'] else 'нет'}.",
                 f"Проверка логики: {quality_text}.",
                 f"Это платная генерация: до {state['max_api_calls']} обращений к ИИ.",
                 "Пока вы не подтвердите, ничего не списывается."],
        params={"task_id": str(task_id), "request_digest": state["request_digest"]},
        paid=True, confirm_label="Запустить")


async def confirm_whiteboard_video(ctx: Context, stored: dict, via: str) -> Outcome:
    from app.api.whiteboard import ApproveJob, _approve
    try:
        task_id = UUID(str(stored["task_id"]))
        body = ApproveJob(request_digest=str(stored["request_digest"]), confirmed=True)
        await _approve(ctx.db, ctx.product.id, task_id, body, ctx.account, ctx.settings)
    except (KeyError, ValueError):
        return Outcome("Подтверждение относится к другой версии задания. Откройте видео и проверьте его.", ok=False)
    except HTTPException as exc:
        ctx.db.rollback()
        return Outcome(str(exc.detail), str(exc.detail), ok=False)
    href = f"/studio/products/{ctx.product.id}/whiteboard/{task_id}"
    from app.api.whiteboard import job_state
    label = "анимационное" if job_state(ctx.db, ctx.product.id, task_id).get("request", {}).get("visual_style") == "motion_lite" else "рисованное"
    return Outcome(f"Запустил {label} видео. Оно появится в ленте, когда будет готово.",
                   f"Запустил {label} видео.", [{"type": "links", "items": [{"label": "Ход создания", "href": href}]}],
                   task_id=task_id)


async def repair_video_images(ctx: Context, params) -> Outcome:
    from app.api.whiteboard import job_state
    from app.content.whiteboard.repair import queue_visual_repair
    from app.content.whiteboard.runtime import ReadinessError
    from app.content.whiteboard.checkpoints import CheckpointError
    if ctx.studio_role not in (None, "owner", "co_owner"):
        return Outcome("Перерисовка видео доступна владельцу компании.", ok=False)
    source = ctx.db.get(Task, params.task_id)
    if source is None or source.product_id != ctx.product.id or source.assigned_agent != "whiteboard_renderer":
        return Outcome("Не нашёл исходное рисованное видео в выбранной компании.", ok=False)
    try:
        task = queue_visual_repair(ctx.db, ctx.settings, ctx.product.id, source.id,
                                   image_model=params.image_model)
        state = job_state(ctx.db, ctx.product.id, task.id)
    except (ReadinessError, CheckpointError, ValueError, LookupError, HTTPException):
        ctx.db.rollback()
        return Outcome("Не удалось подготовить перерисовку: исходник, сохранённые кадры или модель недоступны. "
                       "Проверьте состояние исходного видео.", ok=False,
                       blocks=[_task_block(ctx, source, "Исходное видео",
                                          f"/studio/products/{ctx.product.id}/whiteboard/{source.id}")])
    href = f"/studio/products/{ctx.product.id}/whiteboard/{task.id}"
    blocks = [_task_block(ctx, task, "Перерисовка видео", href)]
    if state["status"] != "waiting_approval":
        return Outcome("Такая перерисовка уже существует. Проверьте её состояние.", blocks=blocks,
                       task_id=task.id)
    confirmation = Confirmation(
        title="Перерисовать видео без новой озвучки?",
        details=["Исходный сценарий и аудио сохраняются.", f"Рисунки: {state['models']['image']}.",
                 f"До {state['max_api_calls']} обращений к ИИ. Платный запуск только после подтверждения."],
        params={"task_id": str(task.id), "request_digest": state["request_digest"]},
        paid=True, confirm_label="Запустить")
    return Outcome("Подготовил перерисовку. Подтвердите платный запуск.", blocks=blocks,
                   task_id=task.id, confirmation=confirmation)


async def confirm_repair_video_images(ctx: Context, stored: dict, via: str) -> Outcome:
    if ctx.studio_role not in (None, "owner", "co_owner"):
        return Outcome("Перерисовка видео доступна владельцу компании.", ok=False)
    outcome = await confirm_whiteboard_video(ctx, stored, via)
    if outcome.ok:
        outcome.text = "Запустил перерисовку видео без повторной озвучки."
        outcome.spoken = outcome.text
    return outcome


async def cancel_video(ctx: Context, params: CancelVideoParams) -> Outcome:
    from app.content.whiteboard.jobs import cancel_job
    if params.task_id:
        try:
            task = ctx.db.get(Task, UUID(params.task_id))
        except ValueError:
            task = None
        if task is None or task.product_id != ctx.product.id or task.assigned_agent != "whiteboard_renderer":
            return Outcome("Не нашёл такое видео.", "Не нашёл такое видео.", ok=False)
    else:
        task = latest_active_video(ctx.db, ctx.product.id)
        if task is None:
            return Outcome("Нет рисованного видео, которое можно отменить.", "Отменять нечего.", ok=False)
    cancel_job(ctx.db, ctx.product.id, task.id)
    return Outcome("Видео отменено.", "Видео отменено.", task_id=task.id)


# ---- refusals ----------------------------------------------------------------------------

REFUSALS = {
    "budget": "Бюджет я сам не меняю.", "pricing": "Цены я сам не меняю.",
    "access": "Доступы и права я сам не меняю.", "delete": "Удалять данные я сам не буду.",
    "credentials": "Ключи и пароли я не трогаю.", "billing": "Платёжные данные я не меняю.",
}
REFUSAL_PAGES = {"access": "profile", "pricing": "admin", "billing": "admin", "budget": "admin"}


async def restricted_action(ctx: Context, params) -> Outcome:
    reason = REFUSALS[params.kind]
    text = reason + " Это делается вручную владельцем в настройках."
    page = REFUSAL_PAGES.get(params.kind)
    return Outcome(text, reason, [_links(ctx, page)] if page else [], ok=False)


EXECUTORS = {
    "list_tasks": list_tasks, "show_task": show_task, "repair_video_images": repair_video_images,
    "show_work": show_work, "show_review": show_review, "show_plan": show_plan, "go_to": go_to,
    "show_schedule": show_schedule, "show_insights": show_insights, "show_return_candidates": show_return_candidates,
    "fill_open_slots": fill_open_slots, "prepare_slot_offer": prepare_slot_offer,
    "set_insights_depth": set_insights_depth, "send_to_team": send_to_team, "create_post": create_post, "make_plan": make_plan,
    "whiteboard_video": whiteboard_video, "cancel_video": cancel_video, "restricted_action": restricted_action,
}
# Abilities that always ask first: describe what will happen, run it only after a confirmation.
DESCRIBERS = {"approve_plan": describe_approve_plan, "seo_factory": describe_seo_factory,
              "create_post": describe_create_post,
              "create_creative": describe_create_creative,
              "create_package": describe_create_package}
CONFIRMERS = {"approve_plan": confirm_approve_plan, "whiteboard_video": confirm_whiteboard_video,
              "repair_video_images": confirm_repair_video_images,
              "create_post": lambda ctx, stored, via: create_post(ctx, PostParams.model_validate(stored)),
              "create_creative": confirm_create_creative,
              "create_package": confirm_create_package,
              "seo_factory": confirm_seo_factory}

# Materials and publication live in their own module; it imports the shared types from `outcome`, not from here.
from app.dispatcher import materials  # noqa: E402

EXECUTORS.update(materials.EXECUTORS)

from app.dispatcher.owner_views import recommend_today, show_recent_videos  # noqa: E402

EXECUTORS.update({"recommend_today": recommend_today, "show_recent_videos": show_recent_videos})
DESCRIBERS.update(materials.DESCRIBERS)
CONFIRMERS.update(materials.CONFIRMERS)

# Editorial changes reuse the existing scoped calendar and package editing services.
from app.dispatcher import plan_changes  # noqa: E402

DESCRIBERS.update(plan_changes.DESCRIBERS)
CONFIRMERS.update(plan_changes.CONFIRMERS)


from app.dispatcher import recovery  # noqa: E402

DESCRIBERS.update(recovery.DESCRIBERS)
CONFIRMERS.update(recovery.CONFIRMERS)


from app.dispatcher import publications  # noqa: E402

EXECUTORS.update(publications.EXECUTORS)
DESCRIBERS.update(publications.DESCRIBERS)
CONFIRMERS.update(publications.CONFIRMERS)

from app.dispatcher.seo_status import show_seo_status  # noqa: E402

EXECUTORS["show_seo_status"] = show_seo_status

from app.dispatcher.organization_search import describe_search_organizations, confirm_search_organizations  # noqa: E402

DESCRIBERS["search_organizations"] = describe_search_organizations
CONFIRMERS["search_organizations"] = confirm_search_organizations

from app.dispatcher.mail_status import show_mail_status  # noqa: E402

EXECUTORS["show_mail_status"] = show_mail_status

from app.dispatcher import mail_search  # noqa: E402

DESCRIBERS["start_mail_search"] = mail_search.describe_start
CONFIRMERS["start_mail_search"] = mail_search.confirm_start
EXECUTORS["show_mail_search"] = mail_search.show_progress

from app.dispatcher import mail_preparation  # noqa: E402

EXECUTORS["list_mail_preparation_campaigns"] = mail_preparation.list_campaigns
DESCRIBERS["prepare_mail_drafts"] = mail_preparation.describe_prepare
CONFIRMERS["prepare_mail_drafts"] = mail_preparation.confirm_prepare
EXECUTORS["show_mail_preparation"] = mail_preparation.show_progress

from app.dispatcher import mail_campaign_chain  # noqa: E402

DESCRIBERS["create_mail_campaign"] = mail_campaign_chain.describe_create
CONFIRMERS["create_mail_campaign"] = mail_campaign_chain.confirm_create
EXECUTORS["show_mail_campaign_import"] = mail_campaign_chain.show_result

EXECUTORS["list_mail_campaigns"] = mail_preparation.list_existing_campaigns
EXECUTORS["open_mail_campaign"] = mail_preparation.open_campaign

DESCRIBERS["resume_mail_search"] = mail_search.describe_resume
CONFIRMERS["resume_mail_search"] = mail_search.confirm_resume

from app.dispatcher.booking_options import find_booking_options  # noqa: E402
EXECUTORS["find_booking_options"] = find_booking_options

from app.dispatcher.booking_contacts import find_booking_contacts  # noqa: E402
EXECUTORS["find_booking_contacts"] = find_booking_contacts

from app.dispatcher import booking_confirm  # noqa: E402
DESCRIBERS["create_booking"] = booking_confirm.describe_booking
CONFIRMERS["create_booking"] = booking_confirm.confirm_booking
EXECUTORS["show_booking_result"] = booking_confirm.show_booking_result

from app.dispatcher.booking_contacts import open_new_booking_contact  # noqa: E402
EXECUTORS["open_new_booking_contact"] = open_new_booking_contact

from app.dispatcher import booking_move  # noqa: E402
EXECUTORS["list_booking_moves"] = booking_move.list_booking_moves
DESCRIBERS["move_booking"] = booking_move.describe_move
CONFIRMERS["move_booking"] = booking_move.confirm_move
EXECUTORS["show_booking_move_result"] = booking_move.show_move_result

from app.dispatcher import booking_cancel  # noqa: E402
DESCRIBERS["cancel_booking"] = booking_cancel.describe_cancel
CONFIRMERS["cancel_booking"] = booking_cancel.confirm_cancel
EXECUTORS["show_booking_cancel_result"] = booking_cancel.show_cancel_result

from app.dispatcher import booking_service  # noqa: E402
DESCRIBERS["change_booking_service"] = booking_service.describe_service
CONFIRMERS["change_booking_service"] = booking_service.confirm_service
EXECUTORS["show_booking_service_result"] = booking_service.show_service_result

from app.dispatcher.seo_runs import show_seo_runs, show_seo_run  # noqa: E402
EXECUTORS.update({"show_seo_runs": show_seo_runs, "show_seo_run": show_seo_run})

from app.dispatcher import seo_queue_controls  # noqa: E402

DESCRIBERS.update(seo_queue_controls.DESCRIBERS)
CONFIRMERS.update(seo_queue_controls.CONFIRMERS)

from app.dispatcher import seo_articles  # noqa: E402

EXECUTORS["show_seo_article"] = seo_articles.show_article
DESCRIBERS["retry_seo_article"] = seo_articles.describe_retry
CONFIRMERS["retry_seo_article"] = seo_articles.confirm_retry

from app.dispatcher import seo_preferences  # noqa: E402

EXECUTORS.update({"show_seo_preferences": seo_preferences.show_preferences,
                  "show_seo_metrics": seo_preferences.show_metrics})
DESCRIBERS["change_seo_preferences"] = seo_preferences.describe_change
CONFIRMERS["change_seo_preferences"] = seo_preferences.confirm_change

from app.dispatcher import seo_visibility  # noqa: E402
EXECUTORS.update({"list_seo_visibility": seo_visibility.list_articles,
                  "show_seo_visibility": seo_visibility.show_article})
DESCRIBERS.update({"hide_seo_article": seo_visibility.describe_hide,
                   "restore_seo_article": seo_visibility.describe_restore})
CONFIRMERS.update({"hide_seo_article": seo_visibility.confirm_hide,
                   "restore_seo_article": seo_visibility.confirm_restore})

from app.dispatcher.admin_booking_draft import prepare_admin_booking_draft  # noqa: E402
EXECUTORS["prepare_admin_booking_draft"] = prepare_admin_booking_draft
