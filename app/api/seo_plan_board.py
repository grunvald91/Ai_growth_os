"""An owner-readable, company-scoped SEO factory plan and work calendar.

This module renders persisted run rows. Article task.due_at reserves the
planned *publication* slot; generation may complete ahead of that date.
"""
from __future__ import annotations

import html
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from uuid import UUID


def _esc(value: object) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def _when(value: str | None, zone: str) -> str:
    if not value:
        return "неизвестно"
    try:
        raw = datetime.fromisoformat(value)
        moment = raw.replace(tzinfo=timezone.utc) if raw.tzinfo is None else raw
        return moment.astimezone(ZoneInfo(zone)).strftime("%d.%m.%Y %H:%M")
    except (ValueError, KeyError, OverflowError):
        return "неизвестно"


ARTICLE_FAILURE_LABELS = {
    "invalid_article_output": "Ошибка формата ответа ИИ",
    "timeout": "Истекло время ожидания",
    "provider_request_failed": "Ошибка запроса к ИИ-провайдеру",
    "provider_transient": "Временная ошибка ИИ-провайдера",
    "ProviderEmptyResponseError": "ИИ-провайдер вернул пустой ответ",
    "ProviderMalformedResponseError": "Некорректный ответ ИИ-провайдера",
    "context_preparation_failed": "Не удалось подготовить данные",
    "article_persistence_failed": "Не удалось сохранить результат",
    "article_stage_failed": "Внутренняя ошибка подготовки",
    "assembly_failed": "Не удалось собрать статью",
}
ARTICLE_STAGE_LABELS = {
    "content_strategist": "Стратегия материала",
    "seo_editor": "SEO-редактура",
    "article_writer": "Написание статьи",
    "conversion_editor": "Редактура призыва к действию",
    "human_editor": "Редактура текста",
    "marketing_editor": "Финальная проверка",
    "article_assembly": "Сборка статьи",
    "invalid_article_assembly": "Сборка статьи",
    "invalid_derivative_assembly": "Сборка адаптаций",
    "invalid_marketing_editor_grounding": "Финальная проверка",
}


def _state(item: dict) -> tuple[str, str]:
    if item.get("publication_mismatch"):
        return "mismatch", "Проверить запись публикации"
    if item.get("published_confirmed"):
        return "published", "Опубликована"
    if item.get("publication_hidden"):
        return "hidden", "Скрыта"
    if item.get("task_status") == "failed":
        return "failed", ARTICLE_FAILURE_LABELS.get(item.get("failure_code"), "Ошибка генерации")
    if item.get("article_status") == "awaiting_approval":
        return "review", "На автоматической проверке"
    if item.get("task_status") == "completed":
        return "ready", "Текст подготовлен"
    if item.get("task_status") == "running":
        return "running", "Генерируется"
    if item.get("task_status") == "queued":
        return "queued", "В очереди"
    if item.get("task_status") == "cancelled":
        return "cancelled", "Отменена"
    return "unknown", "Состояние уточняется"


def visible_plan_run(runs: list[dict]) -> tuple[dict | None, bool]:
    """Keep the previous prepared plan visible while a new run is pending/failed.

    Returns (the plan to show, whether a newer run exists). Only persisted
    SEO plan artifacts qualify; do not promote a queued task to a plan.
    """
    if not runs:
        return None, False
    # A plan artifact can exist before its article tasks have been queued.
    # Keep the latest actionable calendar visible during that transition.
    for index, run in enumerate(runs):
        if run.get("plan_ready") and run.get("articles"):
            return run, index != 0
    for index, run in enumerate(runs):
        if run.get("plan_ready"):
            return run, index != 0
    return runs[0], False


def seo_plan_board(run: dict | None, product_id: UUID, *, autorun: bool,
                   enabled: bool, max_visible: int = 12) -> str:
    base = f"/studio/products/{product_id}"
    if run is None:
        return (
            '<section class="panel seo-plan-board" aria-label="SEO-план и календарь">'
            '<div class="seo-board-heading"><div><span class="seo-board-eyebrow">ПЛАН РАБОТЫ</span>'
            '<h2>SEO-план и календарь</h2></div></div>'
            '<p>Запусков пока нет. После создания плана здесь появятся поисковые запросы, '
            'этапы подготовки, очередность статей, проверки и фактические публикации.</p>'
            + (f'<a class="btn primary" href="{base}/seo/queue">Создать план</a>' if enabled else '')
            + '</section>'
        )
    tz = run.get("timezone_name") or "Europe/Moscow"
    horizon = run.get("horizon_days")
    period = f"План на {horizon} дней" if horizon in (7, 30) else "Период не указан"
    items = sorted(run.get("articles") or [],
                   key=lambda a: (a.get("scheduled_iso") or "", str(a.get("title") or "")))
    statuses = [_state(item)[0] for item in items]
    published = statuses.count("published")
    failed = statuses.count("failed") + statuses.count("mismatch")
    review = statuses.count("review")
    ready = statuses.count("ready")
    running = statuses.count("running")
    waiting = statuses.count("queued")
    total = len(items)
    planned = run.get("articles_queued")
    planned_count = total if total else planned
    planned_display = str(planned_count) if planned_count is not None else "—"
    stages = (
        ("Поисковые запросы", bool(run.get("semantic_ready"))),
        ("SEO-план", bool(run.get("plan_ready"))),
        ("Статьи в очереди", bool(total or (isinstance(planned, int) and planned > 0))),
        ("Статьи опубликованы", published > 0),
    )
    stage_html = "".join(
        '<li class="' + ("is-done" if done else "is-pending") + '">'
        '<span aria-hidden="true">' + ("✓" if done else "·") + '</span>'
        + _esc(label) + '</li>' for label, done in stages
    )
    counters = (
        ("В плане", planned_display),
        ("Опубликовано", published),
        ("На проверке", review),
        ("Ошибки", failed),
    )
    counters_html = "".join(
        '<div><span>' + _esc(name) + '</span><strong>' + _esc(count)
        + '</strong></div>' for name, count in counters
    )

    def article_html(item: dict) -> str:
        state, label = _state(item)
        article_id = item.get("article_id")
        task_id = item.get("task_id")
        href = f"{base}/materials/{article_id}" if article_id else f"{base}/tasks/{task_id}"
        title = _esc(item.get("title") or "Без названия")
        query = item.get("primary_query") or ""
        query_html = '<small>Запрос: ' + _esc(query) + '</small>' if query else ""
        preparation = item.get("scheduled_at")
        if state == "published":
            released = item.get("published_at")
            publication = ("Вышла " + _esc(released)) if released else "Опубликована; время не записано"
        else:
            publication = "Ещё не опубликована"
        prepare_html = (
            '<span>Плановая дата выхода: ' + _esc(preparation) + '</span>'
            if preparation else '<span>Дата выхода не назначена</span>'
        )
        retry_kind = item.get("retry_kind")
        failure_stage = ARTICLE_STAGE_LABELS.get(item.get("failure_stage"))
        failure_label = ARTICLE_FAILURE_LABELS.get(item.get("failure_code"))
        evidence = ""
        if state == "failed" or (state in ("queued", "running") and retry_kind in ("manual", "automatic")):
            details = [failure_label] if failure_label and state != "failed" else []
            if failure_stage:
                details.append("Этап: " + failure_stage)
            if item.get("failure_at"):
                details.append(_when(item["failure_at"], tz))
            if details:
                evidence += "<small>Последний сбой: " + _esc(" · ".join(details)) + "</small>"
            elif state == "failed":
                evidence += "<small>Подробности сбоя не записаны.</small>"
            if state == "failed":
                evidence += "<small>Сейчас повтора в очереди нет.</small>"
            else:
                retry_label = "Ручной повтор" if retry_kind == "manual" else "Автоповтор"
                retry_state = "в очереди" if state == "queued" else "выполняется"
                evidence += "<small>" + _esc(retry_label + " " + retry_state) + ".</small>"
        retry = (
            '<form class="seo-board-retry" method="post" action="'
            + _esc(f"{base}/seo/articles/{task_id}/retry") + '">'
            '<button class="btn secondary" type="submit"'
            ' title="Запускает платную повторную генерацию только этой статьи">'
            'Повторить генерацию</button></form>'
            if state == "failed" and enabled and task_id else ""
        )
        return (
            '<li class="seo-board-item" data-state="' + _esc(state) + '">'
            '<div class="seo-board-date">' + (_esc(preparation[:10]) if preparation else "Без даты") + '</div>'
            '<div class="seo-board-copy"><a href="' + _esc(href) + '">' + title + '</a>'
            + query_html + evidence + '<div class="seo-board-dates">' + prepare_html
            + '<span>' + publication + '</span></div></div>'
            + '<span class="seo-board-state state-' + _esc(state) + '">' + _esc(label) + '</span>'
            + retry + '</li>'
        )
    visible = "".join(article_html(item) for item in items[:max_visible])
    remainder = ("<details class=\"seo-board-more\"><summary>Показать остальные "
                 + str(total - max_visible) + " статей</summary><ol class=\"seo-board-list\">"
                 + "".join(article_html(item) for item in items[max_visible:])
                 + "</ol></details>") if total > max_visible else ""
    if total:
        next_actions = (
            ("Есть ошибки генерации. Откройте соответствующие задания и повторите только "
             "те статьи, причина сбоя которых устранена.") if failed else
            ("Статьи на проверке выйдут автоматически после контроля качества. "
             "Подтверждение владельца не требуется.") if review else
            ("Подготовка продолжается по указанным заданиям.") if running or waiting else
            ("Все задания плана обработаны. Проверьте результаты публикаций.")
        )
    else:
        next_actions = (
            "Фабрика готовит поисковые данные и SEO-план. Даты появления статей "
            "станут известны после постановки заданий в очередь."
            if run.get("status") in ("queued", "running")
            else "Статьи пока не поставлены в очередь. Откройте последний запуск для подробностей."
        )
    landing_html = ""
    if run.get("landing_ready"):
        candidate_pages = run.get("landing_pages") or []
        type_labels = {"offer": "Товар или услуга", "device": "Устройство", "location": "Регион"}
        reason_labels = {
            "unique_content_required": "Нужны уникальное содержание и редакторская проверка",
            "offer_evidence_required": "Не подтверждено подходящее действующее предложение",
            "local_value_required": "Необходимо доказать реальную ценность для этого региона",
            "unverified_geography": "Регион не подтверждён в профиле компании",
            "device_evidence_required": "Совместимость с устройством не подтверждена",
            "already_covered": "Запрос уже охвачен статьёй; требуется оценка необходимости отдельной страницы",
        }
        candidate_items = "".join(
            '<li class="seo-board-item"><div class="seo-board-copy">'
            '<strong>' + _esc(candidate.get("primary_query")) + '</strong>'
            '<small>' + _esc(type_labels.get(candidate.get("page_type"), "Посадочная страница"))
            + ' · Предлагаемый адрес: ' + _esc(candidate.get("proposed_path"))
            + (' · Версия: ' + _esc(candidate.get("revision")) if candidate.get("revision", 1) > 1 else '')
            + '</small>'
            '<span>' + _esc(reason_labels.get(candidate.get("reason_code"), "Нужна проверка"))
            + '</span></div><span class="seo-board-state state-'
            + ("review" if candidate.get("status") == "review" else "queued") + '">'
            + ("На проверку" if candidate.get("status") == "review" else "Заблокирована")
            + '</span></li>' for candidate in candidate_pages
        )
        landing_html = (
            '<h3>Programmatic SEO: посадочные страницы</h3>'
            '<p>Это предложения по реальным поисковым подсказкам, а не опубликованные URL. '
            'Частотность неизвестна. Для каждой страницы необходимо подтвердить '
            'предложение, уникальную пользу, canonical и маршрут публикации. '
            'Региональные дубли без собственных данных не публикуются.</p>'
            + ('<ol class="seo-board-list">' + candidate_items + '</ol>' if candidate_pages
               else '<p>Новых или изменённых предложений нет. Черновики предыдущих запусков сохраняются.</p>')
        )
    run_status = "Создание плана: " + str(run.get("status_label") or run.get("status") or "неизвестно")
    updated_at = _when(run.get("updated_at"), tz)
    return (
        '<section class="panel seo-plan-board" aria-label="SEO-план и календарь">'
        '<div class="seo-board-heading"><div><span class="seo-board-eyebrow">ПЛАН РАБОТЫ</span>'
        '<h2>SEO-план и календарь</h2>'
        '<p>' + _esc(period) + ' · ' + _esc(tz) + '</p></div>'
        '<span class="seo-board-overall">' + _esc(run_status) + '</span></div>'
        '<div class="seo-board-stats">' + counters_html + '</div>'
        '<ol class="seo-board-stages">' + stage_html + '</ol>'
        '<div class="seo-board-summary"><p>Последнее изменение: ' + _esc(updated_at)
        + '. Автопланирование: ' + ("включено" if autorun and enabled else "выключено") + '.</p>'
        '<p>Время в календаре — <strong>запланированная дата выхода</strong>. '
        'Статьи могут готовиться заранее; публикация наступает не раньше этой даты '
        'и зависит от проверки качества и отдельного дневного лимита публикаций.</p>'
        '<p class="seo-board-next">' + _esc(next_actions) + '</p></div>'
        + ('<h3>Статьи по плану</h3><ol class="seo-board-list">' + visible
           + '</ol>' + remainder if total else
           '<p class="seo-board-empty">Статьи пока не сформированы.</p>')
        + landing_html
        + '</section>'
    )
