"""Confirmed Mail search launch and read-only progress, separate from directory lookup."""
import asyncio
import re
from datetime import datetime
from uuid import uuid4

import httpx

from app.dispatcher.mail_status import _fetch as mail_permission
from app.dispatcher.outcome import Confirmation, Context, Outcome
from app.dispatcher.registry import MailSearchParams, MailSearchLaunchParams
from app.sso.access import http_client

PATH = "/owner-mail/api/company-search/internal/studio/"
PROVIDERS = {"exa": "Exa", "2gis": "2ГИС", "yandex": "Яндекс"}
STATES = {"running": "В базе отмечен как выполняющийся", "done": "Завершён",
          "blocked": "Источник ограничил доступ", "interrupted": "Прерван",
          "error": "Ошибка", "cancelled": "Отменён"}


def _user(ctx):
    match = re.fullmatch(r"servgo:([1-9][0-9]{0,17})", ctx.account)
    return int(match.group(1)) if match and ctx.product.slug == "servgo" else None


def _call(settings, user, route, *, payload=None, job_id=None, prefix=PATH, extra_query=None):
    key = settings.servgo_internal_key or ""
    if len(key) < 32:
        return None, None
    query = {**(extra_query or {}), "user_id": user}
    if job_id:
        query["job_id"] = job_id
    try:
        # Planning is now a durable enqueue/read operation, not a model call.
        timeout = 70.0 if prefix == PATH and route == "start" else 15.0
        with http_client(timeout) as client:
            url = settings.servgo_api_url.rstrip("/") + prefix + route
            headers = {"X-Studio-Key": key}
            if payload is None:
                response = client.get(url, params=query, headers=headers)
            else:
                response = client.post(url, params=query, headers=headers, json=payload)
        return response.status_code, response.json() if response.status_code == 200 else None
    except (httpx.HTTPError, ValueError, TypeError):
        return None, None


def recovery_chip(job_id):
    if not isinstance(job_id, str) or not re.fullmatch(r"[0-9a-f]{32}", job_id):
        return None
    return {"type": "chips", "items": [{"label": "Проверить этот поиск",
             "capability": "show_mail_search", "params": {"job_id": job_id}}]}


_refresh = recovery_chip


def _plan_chip(plan_id):
    return {"type": "chips", "items": [{"label": "Проверить план поиска",
             "capability": "start_mail_search", "params": {"plan_id": plan_id}}]}


async def describe_start(ctx: Context, params: MailSearchParams):
    user = _user(ctx)
    if user is None:
        return Outcome("Поиск Mail доступен только владельцу платформы в компании ServGo.", ok=False)
    permission = await asyncio.to_thread(mail_permission, ctx.settings, user)
    if not permission or permission.get("allowed") is not True:
        return Outcome("Не удалось подтвердить право на поиск Mail.", ok=False)
    values = params.model_dump(mode="json", exclude_none=True)
    plan_id = values.pop("plan_id", None)
    if plan_id and values:
        return Outcome("Для изменения параметров создайте новый план.", ok=False)
    if plan_id is None and len(values) == 4:
        return _search_confirmation(MailSearchLaunchParams.model_validate(values))
    if plan_id:
        code, data = await asyncio.to_thread(_call, ctx.settings, user, "auto-plan",
                                              extra_query={"plan_id": plan_id})
    else:
        plan_id = uuid4().hex
        code, data = await asyncio.to_thread(_call, ctx.settings, user, "auto-plan", payload=values,
                                              extra_query={"request_id": plan_id})
    if code != 200 or not isinstance(data, dict):
        return Outcome("Не удалось подтвердить состояние плана Mail. Проверьте этот же план; поиск не запущен.",
                       blocks=[_plan_chip(plan_id)], ok=False)
    canonical_id = data.get("plan_id")
    if (not _hex(canonical_id, 32) or data.get("request_id") != plan_id
            or data.get("starts_search") is not False):
        return Outcome("Mail не подтвердил идентификатор сохранённого плана. Поиск не запущен.", ok=False)
    plan_id = canonical_id
    request = data.get("request")
    try:
        if not isinstance(request, dict) or request.get("company_id", "") != "" or "plan_id" in request:
            raise ValueError("invalid scope")
        stored = MailSearchParams.model_validate({k:v for k,v in request.items() if k != "company_id"})
        original = stored.model_dump(mode="json", exclude_none=True)
        if any(original.get(k) != v for k,v in values.items()):
            raise ValueError("changed request")
        values = original
    except (ValueError, TypeError):
        return Outcome("Mail вернул несогласованные параметры плана. Поиск не запущен.", ok=False)
    if "search_job_id" in data:
        if data["search_job_id"] != plan_id or data.get("status") != "ready":
            return Outcome("Mail вернул несогласованное состояние поиска.", ok=False)
        return Outcome("По этому плану поиск уже создан. Новый поиск не запускаю.", blocks=[_refresh(plan_id)])
    if data.get("status") in ("queued", "running", "waiting_model"):
        status = data["status"]
        message = {"queued": "План поиска сохранён в очереди.", "running": "ИИ подготавливает сохранённый план.",
                   "waiting_model": "План сохранён и ожидает доступности модели. Повторная попытка будет автоматической."}[status]
        return Outcome(message + " Поиск ещё не запущен.", blocks=[_plan_chip(plan_id)])
    if data.get("status") == "access_revoked":
        return Outcome("Право на выполнение сохранённого плана отозвано.", ok=False)
    if data.get("status") == "needs_input":
        needs = data.get("needs")
        if not isinstance(needs, list) or not needs:
            return Outcome("В профиле недостаточно сведений для поиска. Поиск не запущен.", ok=False)
        labels = {"city": "город или регион поиска", "niche": "тип потенциальных клиентов"}
        missing = [label for key, label in labels.items() if key in needs]
        if not missing:
            return Outcome("Не удалось определить параметры поиска. Поиск не запущен.", ok=False)
        return Outcome("Уточните только: " + ", ".join(missing) + ". Поиск не запущен.", ok=False)
    if data.get("status") == "model_unavailable":
        return Outcome("ИИ не смог подготовить план. Поиск не запущен; можно повторить планирование или указать нишу и город.", ok=False)
    if data.get("status") == "provider_unavailable":
        return Outcome("Для этого плана нет доступного источника поиска. Поиск не запущен.", ok=False)
    raw_steps = data.get("steps")
    if (data.get("status") != "ready" or data.get("starts_search") is not False
            or not isinstance(raw_steps, list) or not 1 <= len(raw_steps) <= 3):
        return Outcome("Mail вернул некорректный план. Поиск не запущен.", ok=False)
    try:
        steps = [MailSearchLaunchParams.model_validate({k: v for k, v in row.items() if k != "why"})
                 for row in raw_steps if isinstance(row, dict) and type(row.get("want")) is int]
        total = data.get("want")
        if (len(steps) != len(raw_steps) or type(total) is not int or not 1 <= total <= 25
                or sum(step.want for step in steps) != total
                or len({step.city.casefold() for step in steps}) != 1
                or len({(step.niche.casefold(), step.city.casefold(), step.provider) for step in steps}) != len(steps)
                or ("want" in values and total != values["want"])
                or any(getattr(step, key) != values[key] for step in steps
                       for key in ("niche", "city", "provider") if key in values)):
            raise ValueError("invalid plan")
    except (ValueError, TypeError):
        return Outcome("Mail вернул некорректный план. Поиск не запущен.", ok=False)
    return _search_confirmation(steps[0], remaining=steps[1:], request_id=plan_id)


def _search_confirmation(params: MailSearchLaunchParams, *, remaining=None, request_id=None):
    details = [f"Источник: {PROVIDERS[params.provider]}", f"Ниша: {params.niche}",
               f"Город: {params.city}", f"Цель: {params.want} подходящих организаций"]
    if remaining:
        details.append("Другие направления плана (пока не запускаются автоматически):")
        details.extend(f"{step.niche} — {PROVIDERS[step.provider]}, {step.city}, до {step.want}"
                       for step in remaining)
    details.append("Поиск расходует квоту и может использовать ИИ. Письма не отправляются.")
    return Confirmation("Начать первый шаг поиска для Mail?" if remaining else "Начать поиск организаций для Mail?",
        details, {**params.model_dump(mode="json"), "request_id": request_id or uuid4().hex},
        paid=True, confirm_label="Начать поиск")


async def confirm_start(ctx: Context, stored: dict, via: str):
    user = _user(ctx)
    if user is None:
        return Outcome("Нет доступа к поиску Mail.", ok=False)
    try:
        values = dict(stored)
        job_id = values.pop("request_id")
        if not isinstance(job_id, str) or not re.fullmatch(r"[0-9a-f]{32}", job_id):
            raise ValueError("invalid id")
        params = MailSearchLaunchParams.model_validate(values)
    except (ValueError, TypeError, KeyError):
        return Outcome("Некорректное сохранённое поручение.", ok=False)
    code, data = await asyncio.to_thread(_call, ctx.settings, user, "start",
        payload={**params.model_dump(mode="json"), "request_id": job_id})
    if code == 403:
        return Outcome("Mail не подтвердил право на поиск.", ok=False)
    if code == 409:
        return Outcome("Mail отклонил запуск: другой поиск выполняется или ключ уже использован.",
                       blocks=[_refresh(job_id)], ok=False)
    if code == 422:
        return Outcome("Mail отклонил параметры поиска.", ok=False)
    if code == 200 and isinstance(data, dict) and data.get("id") == job_id:
        return Outcome("Mail подтвердил запись поискового задания. Готовность результата пока не подтверждена.",
                       blocks=[_refresh(job_id)])
    return Outcome("Не удалось подтвердить запуск. Не повторяйте поиск: сначала проверьте состояние этого задания.",
                   blocks=[_refresh(job_id)], ok=False)


async def show_progress(ctx: Context, params):
    user = _user(ctx)
    if user is None:
        return Outcome("Нет доступа к поиску Mail.", ok=False)
    code, data = await asyncio.to_thread(_call, ctx.settings, user, "progress", job_id=params.job_id)
    if code == 403:
        return Outcome("Mail не подтвердил право на просмотр.", ok=False)
    if code != 200 or not isinstance(data, dict) or data.get("available") is not True:
        return Outcome("Данные поисковых заданий недоступны. Состояние неизвестно.", ok=False)
    job = data.get("job")
    if job is None and "job" in data:
        return Outcome("Сохранённое задание не найдено. Новый поиск не запускаю.", no_data=True)
    if not isinstance(job, dict):
        return Outcome("Некорректный ответ Mail.", ok=False)
    job_id = job.get("id")
    provider, status = job.get("provider"), job.get("status")
    keys = ("found", "with_email", "fit", "ready")
    if (not isinstance(job_id, str) or not re.fullmatch(r"[0-9a-f]{32}", job_id)
            or (params.job_id is not None and params.job_id != job_id)
            or not isinstance(provider, str) or provider not in PROVIDERS
            or not isinstance(status, str) or status not in STATES
            or any(type(job.get(k)) is not int or job[k] < 0 for k in keys)
            or any(job[k] > job["found"] for k in keys[1:])
            or job["ready"] > min(job["fit"], job["with_email"])):
        return Outcome("Не удалось проверить показатели поиска Mail.", ok=False)
    rows = [["Источник", PROVIDERS[provider]], ["Статус", STATES[status]],
            ["Найдено", str(job["found"])], ["С email", str(job["with_email"])],
            ["Подходят по оценке", str(job["fit"])], ["Подходят, с email, ещё не импортированы", str(job["ready"])]]
    if type(job.get("want")) is int and job["want"] > 0:
        rows.insert(2, ["Цель поиска", str(job["want"])])
    updated = job.get("updated_at")
    if isinstance(updated, str) and len(updated) <= 64:
        try:
            timestamp = datetime.fromisoformat(updated)
            if timestamp.tzinfo is not None:
                rows.append(["Последнее изменение записи", timestamp.isoformat(timespec="seconds")])
        except ValueError:
            pass
    blocks = [{"type": "table", "columns": ["Показатель", "Значение"], "rows": rows}, _refresh(job_id)]
    if status in ("interrupted","error","blocked","cancelled") and type(job.get("want")) is int and 1 <= job["want"] <= 25:
        blocks.append({"type":"chips","items":[{"label":"Возобновить этот поиск",
            "capability":"resume_mail_search","params":{"job_id":job_id}}]})
    if status == "done" and 1 <= job["ready"] <= 25:
        blocks.append({"type": "chips", "items": [{"label": "Создать кампанию из поиска",
            "capability": "create_mail_campaign", "params": {"job_id": job_id}}]})
    return Outcome("Показатели сохранённого поиска Mail. Наличие email не подтверждает доставку; "
                   "статус в базе не является проверкой живости исполнителя.", blocks=blocks)


RESUMABLE = ("interrupted","error","blocked","cancelled")


def _hex(value, length):
    return isinstance(value,str) and re.fullmatch(r"[0-9a-f]{"+str(length)+"}",value) is not None


async def describe_resume(ctx: Context, params):
    user = _user(ctx)
    if user is None:
        return Outcome("Нет доступа к поиску Mail.",ok=False)
    code,data = await asyncio.to_thread(_call,ctx.settings,user,"resume-preview",job_id=params.job_id)
    if (code != 200 or not isinstance(data,dict) or data.get("id") != params.job_id
            or data.get("status") not in RESUMABLE or data.get("provider") not in PROVIDERS
            or not _hex(data.get("revision"),64) or type(data.get("want")) is not int
            or not 1 <= data["want"] <= 25 or type(data.get("found")) is not int
            or type(data.get("ready")) is not int or not 0 <= data["ready"] <= data["found"]):
        return Outcome("Не удалось подтвердить возможность возобновления. Проверьте состояние поиска.",
                       blocks=[_refresh(params.job_id)],ok=False)
    return Confirmation("Возобновить существующий поиск Mail?",
        [f"Источник: {PROVIDERS[data['provider']]}",
         f"Уже обработано: {data['found']}; подходящих с email: {data['ready']} из цели {data['want']}.",
         "Сохранённые организации и оценки остаются. Незавершённые запросы могут расходовать квоту. Письма не отправляются."],
        {"job_id":params.job_id,"request_id":uuid4().hex,"revision":data["revision"]},
        paid=True,confirm_label="Возобновить поиск")


async def confirm_resume(ctx: Context, stored: dict, via: str):
    user = _user(ctx)
    if user is None:
        return Outcome("Нет доступа к поиску Mail.",ok=False)
    job_id,request_id,revision = (stored.get(k) for k in ("job_id","request_id","revision"))
    if not (_hex(job_id,32) and _hex(request_id,32) and _hex(revision,64)):
        return Outcome("Некорректное поручение.",ok=False)
    code,data = await asyncio.to_thread(_call,ctx.settings,user,"resume",job_id=job_id,
                                          payload={"request_id":request_id,"revision":revision})
    if (code == 200 and isinstance(data,dict) and data.get("id") == job_id
            and data.get("request_id") == request_id and data.get("resumed") is True):
        return Outcome("Mail подтвердил возобновление существующего задания. Проверьте его текущий прогресс.",
                       blocks=[_refresh(job_id)])
    return Outcome("Возобновление не подтверждено. Сначала проверьте состояние этого же поиска.",
                   blocks=[_refresh(job_id)],ok=False)
