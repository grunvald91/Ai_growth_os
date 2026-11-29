"""Confirmed preparation of existing Mail campaign drafts; no send or approval."""
import asyncio
import re
from uuid import uuid4

from app.dispatcher.mail_search import _call, _user
from app.dispatcher.outcome import Confirmation, Context, Outcome

PREFIX = "/owner-mail/api/campaigns/internal/studio/"
STATES = {"new": "Новые", "research_queued": "В очереди", "researching": "Подготовка",
          "draft_error": "Ошибка подготовки", "review": "Готовы к проверке",
          "approved": "Согласованы отдельно", "excluded": "Исключены",
          "missing": "Запись отсутствует"}


def _id(value, size=32):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{" + str(size) + "}", value) is not None


def recovery_chip(campaign_id, request_id):
    if not _id(campaign_id) or not _id(request_id):
        return None
    return {"type": "chips", "items": [{"label": "Проверить подготовку",
        "capability": "show_mail_preparation",
        "params": {"campaign_id": campaign_id, "request_id": request_id}}]}


async def _request(ctx, route, *, campaign_id=None, request_id=None, payload=None, extra_query=None):
    user = _user(ctx)
    if user is None:
        return 403, None
    query = dict(extra_query or {})
    if campaign_id:
        query["campaign_id"] = campaign_id
    if request_id:
        query["request_id"] = request_id
    return await asyncio.to_thread(_call, ctx.settings, user, route, prefix=PREFIX,
                                   extra_query=query, payload=payload)


def _error(code):
    if code == 403:
        return Outcome("Mail не подтвердил право владельца платформы.", ok=False)
    if code == 404:
        return Outcome("Кампания ServGo не найдена или инструмент ещё недоступен.", ok=False)
    if code == 409:
        return Outcome("Список адресатов или состояние изменились. Требуется новое подтверждение.", ok=False)
    return Outcome("Не удалось получить подтверждённые данные Mail.", ok=False)


async def list_campaigns(ctx: Context, params):
    code, data = await _request(ctx, "preparation-campaigns")
    if code != 200 or not isinstance(data, dict) or not isinstance(data.get("campaigns"), list):
        return _error(code)
    rows, chips = [], []
    for item in data["campaigns"][:20]:
        if (not isinstance(item, dict) or not _id(item.get("id"))
                or not isinstance(item.get("name"), str) or item.get("status") not in ("draft", "paused")
                or type(item.get("eligible")) is not int or item["eligible"] < 0):
            return _error(None)
        name = item["name"][:160]
        rows.append([name, "Черновик" if item["status"] == "draft" else "Приостановлена",
                     str(item["eligible"])])
        if 1 <= item["eligible"] <= 25:
            chips.append({"label": ("Подготовить: " + name)[:80],
                          "capability": "prepare_mail_drafts", "params": {"campaign_id": item["id"]}})
    blocks = [{"type": "table", "columns": ["Кампания", "Статус", "К подготовке"], "rows": rows}] if rows else []
    if chips:
        blocks.append({"type": "chips", "items": chips})
    return Outcome("Собственные кампании ServGo. Выберите кампанию с 1–25 адресатами; письма не запускаются без подтверждения.",
                   blocks=blocks, no_data=not rows)


async def describe_prepare(ctx: Context, params):
    code, data = await _request(ctx, "preparation", campaign_id=params.campaign_id)
    if code != 200 or not isinstance(data, dict):
        return _error(code)
    if (data.get("campaign_id") != params.campaign_id or not _id(data.get("fingerprint"), 64)
            or not isinstance(data.get("name"), str) or type(data.get("eligible")) is not int):
        return _error(None)
    if data.get("status") not in ("draft", "paused") or not 1 <= data["eligible"] <= 25:
        return Outcome("Подготовка доступна для черновой или приостановленной кампании с 1–25 ожидающими адресатами.",
                       ok=False)
    return Confirmation("Подготовить персонализированные письма?",
        [f"Кампания: {data['name'][:160]}", f"Адресатов: {data['eligible']}",
         "Существующий Mail-агент исследует организации и проверит черновики критиком.",
         "Расходуются ресурсы ИИ. Согласование и отправка не выполняются."],
        {"campaign_id": params.campaign_id, "request_id": uuid4().hex,
         "fingerprint": data["fingerprint"], "eligible": data["eligible"]},
        paid=True, confirm_label="Подготовить")


async def confirm_prepare(ctx: Context, stored, via):
    campaign_id, request_id = stored.get("campaign_id"), stored.get("request_id")
    chip = recovery_chip(campaign_id, request_id)
    fingerprint, eligible = stored.get("fingerprint"), stored.get("eligible")
    if chip is None or not _id(fingerprint, 64) or type(eligible) is not int or not 1 <= eligible <= 25:
        return Outcome("Некорректное сохранённое поручение.", ok=False)
    code, data = await _request(ctx, "preparation", campaign_id=campaign_id,
                               payload={"request_id": request_id, "fingerprint": fingerprint})
    if (code == 200 and isinstance(data, dict) and data.get("campaign_id") == campaign_id
            and type(data.get("queued")) is int and data["queued"] == eligible):
        return Outcome(f"Mail подтвердил постановку {eligible} черновиков в очередь. Письма ещё не готовы.",
                       blocks=[chip])
    if code in (403, 404, 409, 422):
        return _error(code)
    return Outcome("Запуск не подтверждён. Сначала проверьте сохранённое поручение, не запускайте повторно.",
                   blocks=[chip], ok=False)


async def show_progress(ctx: Context, params):
    code, data = await _request(ctx, "preparation-progress", campaign_id=params.campaign_id,
                               request_id=params.request_id)
    if code != 200 or not isinstance(data, dict):
        return _error(code)
    if data.get("found") is False:
        return Outcome("Подтверждённая запись подготовки не найдена. Новый запуск не выполняется.", no_data=True)
    counts, queued = data.get("status_counts"), data.get("queued")
    if (data.get("found") is not True or data.get("campaign_id") != params.campaign_id
            or data.get("request_id") != params.request_id or type(queued) is not int or not 1 <= queued <= 25
            or not isinstance(counts, dict) or any(type(n) is not int or n < 0 for n in counts.values())
            or sum(counts.values()) != queued):
        return _error(None)
    rows = [["Адресатов в исходном поручении", str(queued)]]
    rows.extend([label, str(counts[k])] for k, label in STATES.items() if k in counts)
    other = sum(n for k, n in counts.items() if k not in STATES)
    if other:
        rows.append(["Другие статусы кампании", str(other)])
    return Outcome("Текущие статусы точного поручения Mail. Готовые к проверке черновики не означают отправку.",
        blocks=[{"type": "table", "columns": ["Показатель", "Количество"], "rows": rows},
                recovery_chip(params.campaign_id, params.request_id),
                {"type": "mail_drafts", "campaign_id": params.campaign_id, "request_id": params.request_id}])


CAMPAIGN_STATES = {"draft":"Черновик","running":"Запущена","paused":"Приостановлена","finished":"Завершена"}


def _campaign_page(data, params, key):
    return (isinstance(data,dict) and type(data.get("page")) is int
            and data["page"] == params.page and type(data.get("has_more")) is bool
            and isinstance(data.get(key),list) and len(data[key]) <= 10)


def _page_chip(capability, params, label, page):
    return {"label":label,"capability":capability,
            "params":{**params,"page":str(page)}}


async def list_existing_campaigns(ctx: Context, params):
    code,data = await _request(ctx,"campaigns",extra_query={"query":params.query,"page":params.page})
    if code != 200 or not _campaign_page(data,params,"campaigns"):
        return _error(code)
    rows,chips,ids = [],[],set()
    for item in data["campaigns"]:
        if (not isinstance(item,dict) or not _id(item.get("id")) or item["id"] in ids
                or not isinstance(item.get("name"),str) or len(item["name"]) > 160
                or item.get("status") not in CAMPAIGN_STATES
                or type(item.get("total")) is not int or type(item.get("approved")) is not int
                or not 0 <= item["approved"] <= item["total"]):
            return _error(None)
        ids.add(item["id"])
        name = item["name"]
        rows.append([name,CAMPAIGN_STATES[item["status"]],str(item["total"]),str(item["approved"])])
        chips.append({"label":("Открыть: "+name)[:80],"capability":"open_mail_campaign",
                      "params":{"campaign_id":item["id"]}})
    if params.page > 1:
        chips.append(_page_chip("list_mail_campaigns",{"query":params.query},"Предыдущая страница",params.page-1))
    if data["has_more"] and params.page < 10000:
        chips.append(_page_chip("list_mail_campaigns",{"query":params.query},"Следующая страница",params.page+1))
    blocks = [{"type":"table","columns":["Кампания","Статус","Адресатов","Согласовано"],"rows":rows}] if rows else []
    if chips:
        blocks.append({"type":"chips","items":chips})
    return Outcome("Существующие кампании ServGo. Выберите нужную; рассылка не запускается.",
                   blocks=blocks,no_data=not rows)


async def open_campaign(ctx: Context, params):
    code,data = await _request(ctx,"campaign-context",campaign_id=params.campaign_id,extra_query={"page":params.page})
    if code != 200 or not _campaign_page(data,params,"preparations"):
        return _error(code)
    if (data.get("campaign_id") != params.campaign_id or not isinstance(data.get("name"),str)
            or len(data["name"]) > 160 or data.get("status") not in CAMPAIGN_STATES
            or type(data.get("pending")) is not int or data["pending"] < 0):
        return _error(None)
    chips,ids = [],set()
    for item in data["preparations"]:
        if (not isinstance(item,dict) or not _id(item.get("request_id")) or item["request_id"] in ids
                or type(item.get("queued")) is not int or not 1 <= item["queued"] <= 25
                or not isinstance(item.get("created_at"),str) or len(item["created_at"]) > 64):
            return _error(None)
        ids.add(item["request_id"])
        chips.append({"label":f"Письма: {item['created_at'][:16]} · {item['queued']} ({item['request_id'][:6]})",
                      "capability":"show_mail_preparation","params":{"campaign_id":params.campaign_id,
                      "request_id":item["request_id"]}})
    if data["status"] in ("draft","paused") and 1 <= data["pending"] <= 25:
        chips.append({"label":"Подготовить оставшиеся письма","capability":"prepare_mail_drafts",
                      "params":{"campaign_id":params.campaign_id}})
    if params.page > 1:
        chips.append(_page_chip("open_mail_campaign",{"campaign_id":params.campaign_id},"Предыдущие поручения",params.page-1))
    if data["has_more"] and params.page < 10000:
        chips.append(_page_chip("open_mail_campaign",{"campaign_id":params.campaign_id},"Следующие поручения",params.page+1))
    blocks = [{"type":"mail_campaign","campaign_id":params.campaign_id}]
    if chips:
        blocks.append({"type":"chips","items":chips})
    return Outcome(f"Кампания: {data['name']}. Статус: {CAMPAIGN_STATES[data['status']]}. "
                   "Откройте статистику, управление или сохранённое поручение подготовки. "
                   "Никакие действия автоматически не выполняются.",blocks=blocks)
