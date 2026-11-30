"""Owner-scoped SEO diagnostics, using existing read-only watchdog evidence."""
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from app.dispatcher.outcome import Context, Outcome, links_block
from app.dispatcher.specialist_evidence import packet
from app.seo.activation import SeoFactoryActivation
from app.seo.watchdog import MESSAGES, observe


async def show_seo_status(ctx: Context, params) -> Outcome:
    now = datetime.now(timezone.utc)
    activation = ctx.db.get(SeoFactoryActivation, ctx.product.id)
    enabled = activation is not None and activation.enabled is True
    automatic = bool(ctx.settings.seo_autorun_enabled or
                     (ctx.settings.seo_servgo_autorun_enabled and ctx.product.slug == "servgo"))
    reserve = bool(ctx.settings.seo_reserve_enabled)
    watchdog = bool(ctx.settings.seo_watchdog_enabled)
    rows = [["Активация компании", "Включена" if enabled else "Выключена"],
            ["Автоматический режим для компании", "Включён" if enabled and automatic else "Выключен"],
            ["Мониторинг watchdog", "Настроен" if enabled and automatic and watchdog else "Не активен для компании"],
            ["Контроль резерва", "Настроен" if reserve else "Выключен"]]
    scope = now.isoformat(timespec="seconds")
    note = ("Проверка по данным БД на указанный момент, не HTTP-проверка сайта, "
            "не подтверждение индексации и не проверка живости worker.")
    if not enabled:
        detail = "SEO-завод выключен для компании. Текущие проблемы активного производства не оценивались."
        status = "no_data"
    else:
        try:
            issues = observe(ctx.db, ctx.product, activation, ctx.settings, now)
        except Exception:
            ctx.db.rollback()
            return Outcome("Не удалось прочитать данные диагностики SEO. Состояние неизвестно.",
                           blocks=[links_block(ctx, "seo", "seo_queue")], ok=False)
        for code, label in MESSAGES.items():
            if issues.get(code):
                rows.append([label, str(issues[code])])
        if issues:
            detail = f"Обнаружены проблемы SEO-завода: {len(issues)} категорий. Никакие задания не запускались."
        else:
            detail = "По выполненным проверкам БД известных проблем не обнаружено."
        if not automatic:
            detail += " Автоматическое производство выключено."
        if not reserve:
            detail += " Резерв не проверялся."
        status = "ok"
    return Outcome(detail + " " + note, detail,
        [{"type": "table", "columns": ["Показатель", "Значение"], "rows": rows},
         {"type": "text", "text": "Проверено (МСК): " + now.astimezone(ZoneInfo("Europe/Moscow")).strftime("%d.%m.%Y %H:%M:%S")},
         {"type": "chips", "items": [
             {"label": "Очередь SEO", "capability": "show_seo_runs", "params": {}},
             {"label": "Опубликованные и скрытые статьи", "capability": "list_seo_visibility", "params": {}},
             {"label": "Настройки SEO", "capability": "show_seo_preferences", "params": {}},
             {"label": "Поисковые показатели", "capability": "show_seo_metrics", "params": {}}]},
         links_block(ctx, "seo", "seo_queue", "seo_metrics")],
        no_data=not enabled, specialist_facts=packet("SEO-завод", scope, rows,
            status=status, note=detail + " " + note))
