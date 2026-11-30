"""Tenant settings and search metrics via the existing SEO services."""
from dataclasses import asdict
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select

from app.dispatcher.outcome import Confirmation, Context, Outcome, links_block
from app.dispatcher.registry import SeoPreferencesParams
from app.seo.activation import (SeoFactoryActivation, editorial_preferences,
                                editorial_revision, set_editorial_preferences)
from app.seo.search_metrics import company_search_metrics

LABELS = {"timezone_name": "Часовой пояс расписания",
          "autorun_interval_days": "Обновление плана, дней",
          "autorun_horizon_days": "Горизонт плана, дней",
          "publications_per_day": "Публикаций в сутки",
          "articles_per_day": "Генераций в сутки"}


def _snapshot(ctx):
    row = ctx.db.scalar(select(SeoFactoryActivation).where(
        SeoFactoryActivation.product_id == ctx.product.id).execution_options(populate_existing=True))
    settings = ctx.settings
    prefs = editorial_preferences(ctx.db, ctx.product.id,
        default_interval_days=settings.seo_autorun_interval_days,
        default_publications_per_day=settings.seo_publications_per_day,
        default_articles_per_day=settings.seo_articles_per_day)
    return row, asdict(prefs), editorial_revision(row)


def _allowed(ctx):
    return ctx.studio_role in (None, "owner", "co_owner")


async def show_preferences(ctx: Context, params):
    row, values, _ = _snapshot(ctx)
    autorun = ctx.settings.seo_autorun_enabled or (
        ctx.product.slug == "servgo" and ctx.settings.seo_servgo_autorun_enabled)
    rows = [["SEO подключён", "Да" if row is not None and row.enabled else "Нет"],
            ["Серверное автообновление", "Включено" if autorun else "Выключено"]]
    rows += [[label, str(values[key])] for key, label in LABELS.items()]
    return Outcome("Действующие настройки выбранной компании. Автообновление на сервере не означает запуск при выключенном SEO.",
        blocks=[{"type": "table", "columns": ["Настройка", "Значение"], "rows": rows},
                links_block(ctx, "seo")])


async def describe_change(ctx: Context, params):
    if not _allowed(ctx):
        return Outcome("Настройки SEO меняет только владелец компании.", ok=False)
    changes = params.model_dump(exclude_none=True)
    try:
        if "timezone_name" in changes:
            ZoneInfo(changes["timezone_name"])
    except (ValueError, ZoneInfoNotFoundError, KeyError):
        return Outcome("Укажите корректный часовой пояс IANA.", ok=False)
    _, before, revision = _snapshot(ctx)
    changes = {k: v for k, v in changes.items() if v != before[k]}
    if not changes:
        return Outcome("Эти настройки уже действуют. Ничего не изменено.")
    details = [f"{LABELS[k]}: {before[k]} → {v}" for k, v in changes.items()]
    details += ["SEO не включается и не отключается; ожидающие задания не отменяются.",
                "Изменение расписания и лимитов может влиять на будущие расходы."]
    return Confirmation("Сохранить изменения SEO?", details,
        {"changes": changes, "before": before, "revision": revision},
        confirm_label="Сохранить настройки")


async def confirm_change(ctx: Context, stored, via):
    if not _allowed(ctx) or via != "button":
        return Outcome("Настройки SEO подтверждает владелец кнопкой.", ok=False)
    try:
        changes = SeoPreferencesParams.model_validate(stored["changes"]).model_dump(exclude_none=True)
        before = stored["before"]
        revision = stored["revision"]
        if not isinstance(revision, str) or not revision or not isinstance(before, dict):
            raise ValueError
        _, current, current_revision = _snapshot(ctx)
        if current_revision != revision or current != before:
            raise ValueError
        set_editorial_preferences(ctx.db, ctx.product.id, **{**current, **changes},
            actor=ctx.account, expected_revision=revision, changed_fields=frozenset(changes))
    except (ValueError, TypeError, KeyError, LookupError):
        ctx.db.rollback()
        return Outcome("Настройки не сохранены. Проверьте действующие значения и подтвердите заново.", ok=False)
    result = await show_preferences(ctx, None)
    result.text = "Настройки SEO сохранены. " + result.text
    return result


def _metric(value):
    return str(value) if type(value) in (int, float) else "Нет данных"


async def show_metrics(ctx: Context, params):
    try:
        report = await company_search_metrics(ctx.db, ctx.product.id, days=params.days)
    except Exception:
        ctx.db.rollback()
        return Outcome("Не удалось получить поисковые показатели. Значения неизвестны.", ok=False,
                       blocks=[links_block(ctx, "seo_metrics")])
    labels = {"connected": "Доступные строки", "not_configured": "Не подключён",
              "no_public_articles": "Нет доступных URL", "provider_unavailable": "Источник недоступен"}
    rows = []
    for key, name in (("google_search_console", "Google Search Console"),
                      ("yandex_webmaster", "Яндекс Вебмастер")):
        data = report[key]
        connected = data["status"] == "connected"
        period = str(data["period_days"])
        if data.get("date_from") and data.get("date_to"):
            period += f' ({data["date_from"]} — {data["date_to"]})'
        rows.append([name, period, labels.get(data["status"], "Нет данных"),
                     _metric(data["clicks"]) if connected else "Нет данных",
                     _metric(data["impressions"]) if connected else "Нет данных"])
    delivery = report["indexnow_delivery"]
    return Outcome("Поисковые показатели доступной выборки опубликованных URL этой компании. "
        "Это не полная статистика сайта и не подтверждение индексации. "
        "Цитирование в ChatGPT и Bing Copilot не подтверждено.",
        blocks=[{"type": "table", "columns": ["Источник", "Период, дней", "Статус", "Клики", "Показы"], "rows": rows},
                {"type": "table", "columns": ["Показатель", "Значение"], "rows": [
                    ["Доступные опубликованные URL", _metric(report["published_url_count"])],
                    ["IndexNow: принято endpoint (не индексация)", _metric(delivery.get("states", {}).get("accepted_by_endpoint"))],
                    ["AI-цитирование", "Нет подтверждённых данных"]]},
                links_block(ctx, "seo_metrics", "seo")])
