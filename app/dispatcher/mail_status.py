"""Owner-only Mail readiness and aggregate campaign diagnostics."""
import asyncio
import re

import httpx

from app.dispatcher.outcome import Context, Outcome
from app.sso.access import http_client

FLAGS = (
    ("inbox_ready", "Настройки входящей почты"),
    ("smtp_ready", "Настройки отправки"),
    ("ai_ready", "Настройки ИИ"),
)
METRICS = (
    ("campaigns", "Кампаний"),
    ("recipients", "Получателей в кампаниях"),
    ("smtp_accepted", "Принято SMTP"),
    ("replies", "Получателей с ответом"),
    ("interested", "Отмечены как заинтересованные"),
    ("delivery_unknown", "Неопределённая доставка"),
)


def _fetch(settings, user_id: int):
    key = settings.servgo_internal_key or ""
    if len(key) < 32:
        return None
    try:
        with http_client(6.0) as client:
            response = client.get(settings.servgo_api_url.rstrip("/") + "/owner-mail/internal/studio/status",
                params={"user_id": user_id}, headers={"X-Studio-Key": key})
        if response.status_code != 200:
            return None
        data = response.json()
    except (httpx.HTTPError, ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    if data.get("allowed") is False:
        return {"allowed": False}
    if data.get("allowed") is not True or any(type(data.get(k)) is not bool for k, _ in FLAGS):
        return None
    totals = data.get("campaign_totals")
    if (not isinstance(totals, dict)
            or any(type(totals.get(k)) is not int or totals[k] < 0 for k, _ in METRICS)
            or any(totals[k] > totals["recipients"] for k, _ in METRICS[2:])):
        totals = None
    return {"allowed": True, **{k: data[k] for k, _ in FLAGS},
            "campaign_totals": {k: totals[k] for k, _ in METRICS} if totals is not None else None}


async def show_mail_status(ctx: Context, params) -> Outcome:
    match = re.fullmatch(r"servgo:([1-9][0-9]{0,17})", ctx.account)
    if ctx.product.slug != "servgo" or not match:
        return Outcome("Диагностика Mail доступна только центральному аккаунту владельца платформы в компании ServGo.", ok=False)
    data = await asyncio.to_thread(_fetch, ctx.settings, int(match.group(1)))
    if data is None:
        return Outcome("Не удалось подтвердить доступ и получить состояние Mail. Данные неизвестны.", ok=False)
    if data["allowed"] is not True:
        return Outcome("Mail не подтвердил право владельца платформы.", ok=False)
    rows = [[label, "Настроены" if data[k] else "Не настроены"] for k, label in FLAGS]
    totals = data["campaign_totals"]
    blocks = [{"type": "table", "columns": ["Конфигурация", "Состояние"], "rows": rows}]
    detail = "Mail: проверены признаки конфигурации. Это не проверка соединений."
    if totals is None:
        detail += " Показатели кампаний недоступны; это не нулевой результат."
    else:
        blocks.append({"type": "table", "columns": ["Все кампании платформы", "Количество"],
                       "rows": [[label, str(totals[k])] for k, label in METRICS]})
        detail += " SMTP-принятие не подтверждает доставку, ответы не подтверждают продажи."
    return Outcome(detail, blocks=blocks)
