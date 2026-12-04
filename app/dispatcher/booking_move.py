"""Scoped visit selection, explicit move confirmation and exact receipt recovery."""
import asyncio
import re
import time
from uuid import uuid4
from datetime import date

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.dispatcher.booking_confirm import _scope, _call
from app.dispatcher.outcome import Confirmation, Context, Outcome, links_block


class Visit(BaseModel):
    model_config=ConfigDict(extra="ignore",strict=True)
    booking_id:int=Field(gt=0)
    client_name:str
    service_id:int=Field(gt=0)
    service_name:str
    resource_id:int|None
    resource_name:str|None
    day:str=Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
    time:str=Field(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
    duration_minutes:int
    status:str
    version:int


class VisitPage(BaseModel):
    model_config=ConfigDict(extra="ignore",strict=True)
    business_id:int
    bookings:list[Visit]=Field(max_length=20)
    has_more:bool


def _get(settings,scope,params):
    if settings.servgo_booking_read_transport == "mcp":
        from app.dispatcher.booking_mcp_client import read_tool_sync
        return read_tool_sync(settings, scope[0], scope[1], "list_bookings", params)
    import httpx
    from app.sso import access
    key=settings.servgo_internal_key or ""
    if len(key)<32:
        return None,None
    try:
        with access.http_client(15.0) as client:
            r=client.get(settings.servgo_api_url.rstrip("/")+"/internal/studio/booking-move-list",
                         params={**params,"user_id":scope[0],"business_id":scope[1]},
                         headers={"X-Studio-Key":key})
        return r.status_code,r.json() if r.status_code==200 else None
    except (httpx.HTTPError,ValueError,TypeError):
        return None,None


async def list_booking_moves(ctx:Context,params):
    scope=_scope(ctx)
    if not scope:
        return Outcome("Для управления записями нужен доступ администратора ServGo.",ok=False)
    code,data=await asyncio.to_thread(_get,ctx.settings,scope,params.model_dump(mode="json",exclude_none=True))
    try:
        page=VisitPage.model_validate(data)
        if code!=200 or page.business_id!=scope[1]:
            raise ValueError
        if len({v.booking_id for v in page.bookings})!=len(page.bookings):
            raise ValueError
        if params.booking_id and [v.booking_id for v in page.bookings]!=[params.booking_id]:
            raise ValueError
        if params.day is not None and any(v.day!=params.day.isoformat() for v in page.bookings):
            raise ValueError
        if any(not date.fromisoformat(v.day) for v in page.bookings):
            raise ValueError
    except (ValueError,ValidationError,TypeError):
        return Outcome("Не удалось подтвердить список записей этой компании.",ok=False)
    if not page.bookings:
        return Outcome("Подходящих активных записей не найдено.",no_data=True)
    rows=[[str(v.booking_id),v.client_name,v.service_name,v.resource_name or "—",v.day+" "+v.time,v.status]
          for v in page.bookings]
    blocks=[{"type":"table","columns":["№","Клиент","Услуга","Мастер","Дата (МСК)","Статус"],"rows":rows}]
    if not params.booking_id:
        blocks.append({"type":"chips","items":[{"label":("Запись №"+str(v.booking_id)+" · "+v.client_name+" · "+v.time)[:80],
            "capability":"list_booking_moves","params":{"booking_id":str(v.booking_id)}} for v in page.bookings]})
    else:
        v=page.bookings[0]
        if v.status in ("pending","confirmed"):
            blocks.append({"type":"chips","items":[{"label":"Подготовить отмену записи",
                "capability":"cancel_booking","params":{"booking_id":str(v.booking_id)}},
                {"label":"Заменить услугу","capability":"find_booking_options",
                 "params":{"replacement_booking_id":str(v.booking_id)}}]})
        blocks.append(links_block(ctx,"schedule"))
        if v.status not in ("pending","confirmed"):
            return Outcome(f"Запись №{v.booking_id} имеет статус {v.status}. Изменение здесь недоступно.",blocks=blocks)
        resource=f" Мастер: {v.resource_name} (ID {v.resource_id})." if v.resource_id else ""
        return Outcome(f"Выбрана запись №{v.booking_id}: {v.client_name}, {v.service_name}, "
                       f"{v.day} в {v.time} (Москва)."+resource+
                       " Для переноса укажите новую дату, время или мастера; неизменённые параметры сохраняются. "
                       "Для замены услуги назовите новую услугу; для отмены выберите действие. Изменение требует отдельного подтверждения.",blocks=blocks)
    return Outcome("Выберите конкретную запись. Ничего не изменено."+(" Показаны первые 20, уточните дату или клиента." if page.has_more else ""),blocks=blocks)


def recovery_chip(request_id):
    if not isinstance(request_id,str) or not re.fullmatch(r"[0-9a-f]{32}",request_id):
        return None
    return {"type":"chips","items":[{"label":"Проверить перенос записи","capability":"show_booking_move_result",
                                     "params":{"request_id":request_id}}]}


async def describe_move(ctx:Context,params):
    scope=_scope(ctx)
    if not scope:
        return Outcome("Нет доступа к переносу записи.",ok=False)
    selection=params.model_dump(mode="json")
    code,data=await asyncio.to_thread(_call,ctx.settings,scope,"booking-move-preview",payload=selection)
    if code in (403,404):
        return Outcome("Запись или мастер недоступны в выбранной компании.",ok=False)
    if code==409:
        return Outcome("Новое время недоступно или запись изменилась.",ok=False)
    if code==422:
        return Outcome("Для этой записи используйте штатное расписание.",blocks=[links_block(ctx,"schedule")],ok=False)
    try:
        old=Visit.model_validate(data["old"])
        new=data["new"]
        expiry=data["expires_at"]
        fp=data["fingerprint"]
        if (code!=200 or data["business_id"]!=scope[1] or data["timezone"]!="Europe/Moscow"
            or old.booking_id!=params.booking_id or old.status not in ("pending","confirmed")
            or not isinstance(new,dict) or any(new.get(k)!=v for k,v in selection.items())
            or type(expiry) is not int or not int(time.time())<expiry<=int(time.time())+660
            or not isinstance(fp,str) or not re.fullmatch(r"[0-9a-f]{64}",fp)
            or not isinstance(new.get("resource_name"),str)):
            raise ValueError
    except (ValueError,TypeError,KeyError,ValidationError):
        return Outcome("Не удалось проверить параметры переноса.",ok=False)
    return Confirmation("Перенести запись клиента?",
        [f"Запись №{old.booking_id}: {old.client_name}",f"Услуга: {old.service_name}",
         f"Было: {old.day} {old.time} · {old.resource_name}",
         f"Станет: {new['day']} {new['time']} · {new['resource_name']}",
         "Время московское. Карточка действует до 10 минут. Напоминания будут пересчитаны."],
        {**selection,"business_id":scope[1],"fingerprint":fp,"expires_at":expiry,"request_id":uuid4().hex},
        paid=False,confirm_label="Перенести запись")


def _receipt(data,scope,rid,booking_id=None):
    return (isinstance(data,dict) and data.get("business_id")==scope[1] and data.get("request_id")==rid
        and data.get("moved") is True and type(data.get("booking_id")) is int and data["booking_id"]>0
        and (booking_id is None or data["booking_id"]==booking_id))


async def confirm_move(ctx:Context,stored,via):
    from app.dispatcher.registry import MoveBookingParams
    scope=_scope(ctx)
    if not scope or via!="button" or stored.get("business_id")!=scope[1]:
        return Outcome("Перенос подтверждается только кнопкой в выбранной компании.",ok=False)
    try:
        values=dict(stored)
        values.pop("business_id")
        rid=values.pop("request_id")
        fp=values.pop("fingerprint")
        expiry=values.pop("expires_at")
        selection=MoveBookingParams.model_validate(values).model_dump(mode="json")
        if not recovery_chip(rid) or not isinstance(fp,str) or not re.fullmatch(r"[0-9a-f]{64}",fp) or type(expiry) is not int or expiry<=0:
            raise ValueError
    except (ValueError,TypeError,KeyError):
        return Outcome("Некорректная карточка переноса.",ok=False)
    recovery=recovery_chip(rid)
    code,data=await asyncio.to_thread(_call,ctx.settings,scope,"booking-move-confirm",
        payload={**selection,"request_id":rid,"fingerprint":fp,"expires_at":expiry})
    if code==200 and _receipt(data,scope,rid,selection["booking_id"]):
        return Outcome(f"BookingBot подтвердил перенос записи №{data['booking_id']}.",
                       blocks=[recovery,links_block(ctx,"schedule")])
    if code==403:
        return Outcome("Право на перенос не подтверждено.",ok=False)
    return Outcome("Перенос не подтверждён. Сначала проверьте квитанцию и расписание, не повторяйте изменение.",
                   blocks=[recovery],ok=False)


async def show_move_result(ctx:Context,params):
    scope=_scope(ctx)
    if not scope:
        return Outcome("Нет доступа к квитанции.",ok=False)
    code,data=await asyncio.to_thread(_call,ctx.settings,scope,"booking-move-result",request_id=params.request_id)
    if code==200 and _receipt(data,scope,params.request_id):
        return Outcome(f"BookingBot подтвердил перенос записи №{data['booking_id']}. Это квитанция операции, не текущий статус.",
                       blocks=[links_block(ctx,"schedule")])
    return Outcome("Квитанция переноса не подтверждена. Сверьте расписание.",ok=False)
