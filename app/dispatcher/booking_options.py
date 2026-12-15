"""Read-only booking choices, using the existing ServGo slot engine.

No contact data and no booking side effects. Only a linked central account
with a live permission check at BookingBot may read these choices.
"""
import asyncio
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.dispatcher.outcome import Context, Outcome, links_block
from app.sso.schedule_context import booking_business_ids
from app.sso import access


class ServiceChoice(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True)
    id: int = Field(gt=0)
    name: str = Field(min_length=1,max_length=255)
    duration_minutes: int | None = Field(default=None, ge=0, le=1440)
    price_estimate: int | None = Field(default=None, ge=0)


class ResourceChoice(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True)
    id: int = Field(gt=0)
    name: str = Field(min_length=1,max_length=255)


class SlotChoice(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True)
    resource_id: int = Field(gt=0)
    times: list[str] = Field(max_length=1440)


class Options(BaseModel):
    model_config = ConfigDict(extra="ignore", strict=True)
    business_id: int
    today: str
    timezone: str
    day: str | None
    service_id: int | None
    services: list[ServiceChoice] = Field(max_length=50)
    resources: list[ResourceChoice] = Field(max_length=50)
    slots: list[SlotChoice] = Field(max_length=50)
    prepayment_enabled: bool
    business_type: str


def _fetch(settings, user_id, business_id, params):
    if settings.servgo_booking_read_transport == "mcp":
        from app.dispatcher.booking_mcp_client import read_tool_sync
        code, data = read_tool_sync(settings, user_id, business_id, "booking_options", params)
        try:
            return code, Options.model_validate(data) if code == 200 else None
        except ValidationError:
            return 503, None
    key = settings.servgo_internal_key or ""
    if len(key)<32:
        return None,None
    try:
        with access.http_client(15.0) as client:
            response=client.get(settings.servgo_api_url.rstrip("/")+"/internal/studio/booking-options",
                params={**params,"user_id":user_id,"business_id":business_id},
                headers={"X-Studio-Key":key})
        return response.status_code, Options.model_validate(response.json()) if response.status_code==200 else None
    except (httpx.HTTPError,ValueError,ValidationError):
        return None,None


async def read_booking_options(db, settings, product_id, account, *, service_id=None, resource_id=None, day=None, service_query="", resource_query="", admin_business_id=None):
    """Shared tenant-scoped read for dispatcher and customer consultation."""
    match = re.fullmatch(r"servgo:([1-9][0-9]{0,17})", account or "")
    ids = booking_business_ids(db, product_id, admin_business_id=admin_business_id)
    if not match or len(ids) != 1:
        raise ValueError("Для поиска записи нужен вход через ServGo и одна связанная организация")
    business_id = ids[0]
    query = {k: v for k, v in {"service_id": service_id, "resource_id": resource_id,
        "day": day, "service_query": service_query, "resource_query": resource_query}.items() if v is not None}
    code, data = await asyncio.to_thread(_fetch, settings, int(match.group(1)), business_id, query)
    if code == 403:
        raise ValueError("ServGo не подтвердил права администратора")
    if code != 200 or data is None or booking_business_ids(db, product_id, admin_business_id=admin_business_id) != [business_id]:
        raise ValueError("Не удалось получить варианты записи")
    service_ids={s.id for s in data.services}
    resources={r.id:r.name for r in data.resources}
    if (data.business_id!=business_id or data.timezone!="Europe/Moscow"
            or data.day!=day or data.service_id!=service_id
            or len(service_ids)!=len(data.services) or len(resources)!=len(data.resources)
            or (service_id and service_ids!={service_id})
            or (resource_id and set(resources)!={resource_id})
            or (data.slots and (not service_id or not day))
            or len({s.resource_id for s in data.slots})!=len(data.slots)
            or any(s.resource_id not in resources or any(not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]",t) for t in s.times)
                   for s in data.slots)):
        raise ValueError("Не удалось проверить ответ BookingBot")
    return data


def _chip(label, params):
    return {"label":label[:80],"capability":"find_booking_options",
            "params":{k:str(v) for k,v in params.items() if v is not None}}


async def find_booking_options(ctx: Context, params):
    from app.dispatcher.booking_confirm import _scope
    scope=_scope(ctx)
    if not scope:
        return Outcome("Для выбора записи нужен вход через ServGo и одна связанная организация.",
                       blocks=[links_block(ctx,"schedule")],ok=False)
    today=datetime.now(ZoneInfo("Europe/Moscow")).date()
    day=params.day
    if params.relative_day:
        day=today+timedelta(days=int(params.relative_day=="tomorrow"))
    query=params.model_dump(mode="json",exclude_none=True,exclude={"relative_day","desired_time","contact_key","replacement_booking_id"})
    if day:
        query["day"]=day.isoformat()
    try:
        data = await read_booking_options(ctx.db, ctx.settings, ctx.product.id, f"servgo:{scope[0]}",
            service_id=params.service_id, resource_id=params.resource_id, day=day.isoformat() if day else None,
            service_query=params.service_query, resource_query=params.resource_query,
            **({"admin_business_id":ctx.admin_business_id} if ctx.admin_business_id is not None and ctx.admin_schedule is not None else {}))
    except ValueError as exc:
        return Outcome(str(exc) + ". Запись не создана.", blocks=[links_block(ctx,"schedule")], ok=False)
    resources={r.id:r.name for r in data.resources}
    base={**query}
    if params.contact_key:
        base["contact_key"]=params.contact_key
    if params.desired_time:
        base["desired_time"]=params.desired_time
    blocks=[]
    if not data.services:
        return Outcome("Подходящие услуги не найдены. Уточните название услуги.",no_data=True)
    if params.replacement_booking_id is not None:
        return Outcome("Выберите новую услугу для записи №"+str(params.replacement_booking_id)+
            ". Цена, мастер и время будут проверены перед подтверждением.",blocks=[
                {"type":"table","columns":["Услуга","Длительность","Цена по каталогу"],"rows":[
                    [s.name,str(s.duration_minutes)+" мин" if s.duration_minutes else "—",
                    str(s.price_estimate)+" ₽" if s.price_estimate is not None else "—"] for s in data.services]},
                {"type":"chips","items":[{"label":("Заменить на: "+s.name)[:80],
                    "capability":"change_booking_service","params":{"booking_id":str(params.replacement_booking_id),
                    "service_id":str(s.id)}} for s in data.services]}])
    if not params.service_id:
        blocks.append({"type":"table","columns":["Услуга","Длительность","Цена по каталогу"],
            "rows":[[s.name,str(s.duration_minutes) + " мин" if s.duration_minutes else "—",
                     str(s.price_estimate)+" ₽" if s.price_estimate is not None else "—"] for s in data.services]})
        blocks.append({"type":"chips","items":[_chip("Выбрать: "+s.name,
            {**base,"service_id":s.id,"service_query":None}) for s in data.services]})
        return Outcome("Выберите услугу. Запись ещё не создана.",blocks=blocks)
    if not day:
        blocks.append({"type":"chips","items":[_chip(label,{**base,"relative_day":value})
                                               for label,value in [("Сегодня","today"),("Завтра","tomorrow")]]})
        return Outcome("Выбрана услуга: "+data.services[0].name+". Укажите дату (Москва).",blocks=blocks)
    if not data.slots or not any(s.times for s in data.slots):
        return Outcome("На выбранную дату нет подтверждённых свободных вариантов по этой услуге и мастеру. "
                       "Выберите другую дату или мастера. Запись не создана.",no_data=True)
    rows=[]
    slot_chips=[]
    for slot in data.slots:
        # Keep server-selected preferred starts ahead of off-grid options.
        times=list(dict.fromkeys(slot.times))
        if not times:
            continue
        if params.desired_time:
            nearest=sorted(times,key=lambda t:abs(int(t[:2])*60+int(t[3:])-int(params.desired_time[:2])*60-int(params.desired_time[3:])))[:6]
            shown=sorted(nearest)
        else:
            shown=times[:12]
        rows.append([resources[slot.resource_id],", ".join(shown),str(len(times))])
        if params.contact_key:
            for t in shown:
                if len(slot_chips)>=24:
                    break
                slot_chips.append({"label":(resources[slot.resource_id]+" · "+t)[:80],
                    "capability":"create_booking","params":{"contact_key":params.contact_key,
                    "service_id":str(params.service_id),"resource_id":str(slot.resource_id),
                    "day":day.isoformat(),"time":t}})
    blocks.append({"type":"table","columns":["Мастер / ресурс","Варианты начала","Всего окон"],"rows":rows})
    if slot_chips:
        blocks.append({"type":"chips","items":slot_chips})
    blocks.append(links_block(ctx,"schedule"))
    note=" Это просмотр доступности, не резервирование. Цена и предоплата проверяются при создании записи."
    return Outcome(f"{data.services[0].name}, {day.strftime('%d.%m.%Y')} (Москва). "
                   "Показаны свободные варианты по действующему расписанию."+note,blocks=blocks)
