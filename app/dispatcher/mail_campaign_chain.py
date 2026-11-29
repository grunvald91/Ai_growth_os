"""Explicit chain from exact Mail search to a draft campaign and preparation."""
import asyncio
import re
from uuid import uuid4

from app.dispatcher.mail_search import _call, _user
from app.dispatcher.outcome import Confirmation, Context, Outcome
from app.dispatcher.registry import MailCampaignCreateParams

COUNTS = ("selected", "added", "duplicates", "invalid", "excluded")


def _id(value, size=32):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{" + str(size) + "}", value) is not None


def recovery_chip(job_id, campaign_id):
    if not _id(job_id) or not _id(campaign_id):
        return None
    return {"type": "chips", "items": [{"label": "Проверить создание кампании",
        "capability": "show_mail_campaign_import",
        "params": {"job_id": job_id, "campaign_id": campaign_id}}]}


def _next_chip(campaign_id):
    return {"type": "chips", "items": [{"label": "Подготовить письма этой кампании",
        "capability": "prepare_mail_drafts", "params": {"campaign_id": campaign_id}}]}


async def _request(ctx, route, job_id, *, query=None, payload=None):
    user = _user(ctx)
    if user is None:
        return 403, None
    return await asyncio.to_thread(_call, ctx.settings, user, route, job_id=job_id,
                                   extra_query=query, payload=payload)


def _error(code):
    if code == 403:
        return Outcome("Mail не подтвердил право владельца платформы.", ok=False)
    if code == 404:
        return Outcome("Поиск или интерфейс Mail недоступен.", ok=False)
    if code == 409:
        return Outcome("Поиск не завершён, состав изменился или нет подходящих адресатов. Проверьте поиск перед новым подтверждением.", ok=False)
    if code == 422:
        return Outcome("Проверьте название, цель и параметры кампании.", ok=False)
    return Outcome("Не удалось получить подтверждённые данные Mail.", ok=False)


async def describe_create(ctx: Context, params: MailCampaignCreateParams):
    name = params.name or ("ServGo — поиск " + params.job_id[:8])
    code, data = await _request(ctx, "campaign-preview", params.job_id,
        query={"name": name, "objective": params.objective})
    if code != 200 or not isinstance(data, dict):
        return _error(code)
    selected, organizations = data.get("selected"), data.get("organizations")
    if (data.get("job_id") != params.job_id or not _id(data.get("fingerprint"), 64)
            or type(selected) is not int or not 1 <= selected <= 25
            or not isinstance(organizations, list) or len(organizations) != selected
            or any(not isinstance(n, str) or len(n) > 160 for n in organizations)):
        return _error(None)
    details = [f"Кампания: {name}", f"Цель: {params.objective}",
               f"Отобрано организаций: {selected}",
               "Организации: " + "; ".join(n or "Без названия" for n in organizations),
               "Импортируются только подходящие неимпортированные записи; исключения и некорректные адреса пропускаются.",
               "Подготовка писем и рассылка не запускаются."]
    return Confirmation("Создать кампанию и импортировать адресатов?", details,
        {"job_id": params.job_id, "name": name, "objective": params.objective,
         "selected": selected, "fingerprint": data["fingerprint"], "request_id": uuid4().hex},
        confirm_label="Создать кампанию")


def _validated_result(data, job_id, campaign_id, expected=None):
    if (not isinstance(data, dict) or data.get("job_id") != job_id
            or data.get("campaign_id") != campaign_id
            or any(type(data.get(k)) is not int or data[k] < 0 for k in COUNTS)
            or not 1 <= data["selected"] <= 25
            or not 1 <= data["added"] <= data["selected"]
            or sum(data[k] for k in COUNTS[1:]) != data["selected"]
            or (expected is not None and data["selected"] != expected)):
        return None
    return data


def _result(data, job_id, campaign_id):
    rows = [[label, str(data[k])] for k, label in zip(COUNTS,
        ("Отобрано", "Добавлено", "Дубликаты", "Некорректные", "Исключены"))]
    return Outcome("Mail подтвердил создание черновой кампании и первоначальный импорт. "
        "Подготовка писем требует отдельного подтверждения.",
        blocks=[{"type": "table", "columns": ["Показатель", "Количество"], "rows": rows},
                recovery_chip(job_id, campaign_id), _next_chip(campaign_id)])


async def confirm_create(ctx: Context, stored, via):
    job_id, campaign_id = stored.get("job_id"), stored.get("request_id")
    chip = recovery_chip(job_id, campaign_id)
    selected, fingerprint = stored.get("selected"), stored.get("fingerprint")
    if chip is None or type(selected) is not int or not 1 <= selected <= 25 or not _id(fingerprint, 64):
        return Outcome("Некорректное сохранённое поручение.", ok=False)
    try:
        params = MailCampaignCreateParams.model_validate({k: stored.get(k) for k in ("job_id", "name", "objective")})
        if not params.name:
            raise ValueError("missing name")
    except (ValueError, TypeError):
        return Outcome("Некорректные параметры кампании.", ok=False)
    code, data = await _request(ctx, "campaign-create", job_id, payload={
        "name": params.name, "objective": params.objective, "request_id": campaign_id,
        "fingerprint": fingerprint})
    if code == 200 and _validated_result(data, job_id, campaign_id, selected):
        return _result(data, job_id, campaign_id)
    if code in (403, 404, 409, 422):
        return _error(code)
    return Outcome("Создание кампании не подтверждено. Сначала проверьте квитанцию, не повторяйте запуск.",
                   blocks=[chip], ok=False)


async def show_result(ctx: Context, params):
    code, data = await _request(ctx, "campaign-result", params.job_id,
                               query={"campaign_id": params.campaign_id})
    if code != 200 or not isinstance(data, dict):
        return _error(code)
    if data.get("found") is False:
        return Outcome("Квитанция создания не найдена. Новый импорт не запускается.", no_data=True)
    if data.get("found") is not True or not _validated_result(data, params.job_id, params.campaign_id):
        return _error(None)
    return _result(data, params.job_id, params.campaign_id)
