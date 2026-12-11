"""Confirmed admin booking through BookingBot, with a read-only recovery receipt."""
import asyncio
import re
import time
from uuid import uuid4

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.dispatcher.outcome import Context, Confirmation, Outcome, links_block
from app.sso.schedule_context import booking_business_ids
from app.sso import access


def _scope(ctx):
    match=re.fullmatch(r"servgo:([1-9][0-9]{0,17})",ctx.account)
    ids=booking_business_ids(ctx.db,ctx.product.id,
        admin_business_id=ctx.admin_business_id if ctx.admin_schedule is not None else None)
    actor=ctx.servgo_user_id if type(ctx.servgo_user_id) is int and ctx.servgo_user_id>0 else (
        int(match.group(1)) if match else None)
    if actor and ctx.studio_role in ("owner","co_owner","administrator") and len(ids)==1:
        return actor,ids[0]
    return None


def _call(settings,scope,route,*,payload=None,request_id=None):
    user,business=scope
    key=settings.servgo_internal_key or ""
    if len(key)<32:
        return None,None
    query={"user_id":user,"business_id":business}
    if request_id:
        query["request_id"]=request_id
    try:
        with access.http_client(25.0) as client:
            url=settings.servgo_api_url.rstrip("/")+"/internal/studio/"+route
            headers={"X-Studio-Key":key}
            response=(client.post(url,params=query,headers=headers,json=payload)
                      if payload is not None else client.get(url,params=query,headers=headers))
        return response.status_code,response.json() if response.status_code==200 else None
    except (httpx.HTTPError,ValueError,TypeError):
        return None,None


class Preview(BaseModel):
    model_config=ConfigDict(extra="ignore",strict=True)
    business_id:int
    business_name:str
    contact_key:str
    service_id:int
    resource_id:int
    day:str
    time:str
    client_name:str
    phone_hint:str|None=Field(pattern=r"^•••• [0-9]{4}$")
    service_name:str
    resource_name:str
    duration_minutes:int=Field(gt=0)
    price:int=Field(ge=0)
    timezone:str
    fingerprint:str=Field(pattern=r"^[0-9a-f]{64}$")
    expires_at:int=Field(gt=0)


def recovery_chip(request_id):
    if not isinstance(request_id,str) or not re.fullmatch(r"[0-9a-f]{32}",request_id):
        return None
    return {"type":"chips","items":[{"label":"Проверить создание записи",
            "capability":"show_booking_result","params":{"request_id":request_id}}]}


async def describe_booking(ctx:Context,params):
    scope=_scope(ctx)
    if not scope:
        return Outcome("Для записи нужен действующий доступ администратора ServGo.",ok=False)
    selection=params.model_dump(mode="json")
    code,data=await asyncio.to_thread(_call,ctx.settings,scope,"booking-preview",payload=selection)
    if code==403:
        return Outcome("ServGo не подтвердил право на запись.",ok=False)
    if code==409:
        return Outcome("Слот недоступен или условия изменились. Выберите время заново.",ok=False)
    if code==422:
        return Outcome("Эта запись требует штатной формы: проверьте тариф, предоплату и условия.",
                       blocks=[links_block(ctx,"schedule")],ok=False)
    try:
        preview=Preview.model_validate(data)
        if code!=200 or preview.business_id!=scope[1] or preview.timezone!="Europe/Moscow":
            raise ValueError
        if not int(time.time()) < preview.expires_at <= int(time.time())+660:
            raise ValueError
        if any(getattr(preview,k)!=v for k,v in selection.items()):
            raise ValueError
    except (ValueError,ValidationError,TypeError):
        return Outcome("Не удалось подтвердить параметры записи. Запись не создана.",ok=False)
    return Confirmation("Создать запись клиента?",
        ["Клиент: "+preview.client_name+(" · "+preview.phone_hint if preview.phone_hint else ""),
         "Услуга: "+preview.service_name,"Мастер: "+preview.resource_name,
         "Дата и время (Москва): "+preview.day+" "+preview.time,
         f"Длительность: {preview.duration_minutes} мин",f"Цена по каталогу: {preview.price} ₽",
         "Карточка действует до 10 минут. BookingBot создаст запись и запустит штатные уведомления; доставка отдельно не подтверждается."],
        {**selection,"fingerprint":preview.fingerprint,"request_id":uuid4().hex,"business_id":scope[1],"expires_at":preview.expires_at},
        paid=False,confirm_label="Записать клиента")


def _receipt(data,scope,request_id):
    return (isinstance(data,dict) and data.get("business_id")==scope[1]
            and data.get("request_id")==request_id and data.get("created") is True
            and type(data.get("booking_id")) is int and data["booking_id"]>0)


async def confirm_booking(ctx:Context,stored,via):
    from app.dispatcher.registry import CreateBookingParams
    scope=_scope(ctx)
    if not scope or via!="button" or stored.get("business_id")!=scope[1]:
        return Outcome("Подтверждение записи доступно только кнопкой в выбранной компании.",ok=False)
    try:
        fields=dict(stored)
        fields.pop("business_id")
        request_id=fields.pop("request_id")
        fingerprint=fields.pop("fingerprint")
        expires_at=fields.pop("expires_at")
        if type(expires_at) is not int or expires_at<=0:
            raise ValueError
        selection=CreateBookingParams.model_validate(fields).model_dump(mode="json")
        if not recovery_chip(request_id) or not re.fullmatch(r"[0-9a-f]{64}",fingerprint):
            raise ValueError
    except (ValueError,TypeError,KeyError):
        return Outcome("Некорректная карточка записи.",ok=False)
    recovery=recovery_chip(request_id)
    code,data=await asyncio.to_thread(_call,ctx.settings,scope,"booking-confirm",
        payload={**selection,"fingerprint":fingerprint,"request_id":request_id,"expires_at":expires_at})
    if code==200 and _receipt(data,scope,request_id):
        return Outcome(f"BookingBot подтвердил создание записи №{data['booking_id']}.",
                       blocks=[recovery,links_block(ctx,"schedule")])
    if code==403:
        return Outcome("ServGo отклонил доступ к созданию записи.",ok=False)
    if code==410:
        return Outcome("Карточка истекла. Проверьте квитанцию и подберите новое время.",blocks=[recovery],ok=False)
    if code in (404,409,422):
        return Outcome("Запись не подтверждена. Проверьте квитанцию и доступность слота перед новым подтверждением.",
                       blocks=[recovery],ok=False)
    return Outcome("Ответ о создании не получен. Не создавайте новую запись, сначала проверьте квитанцию.",
                   blocks=[recovery],ok=False)


async def show_booking_result(ctx:Context,params):
    scope=_scope(ctx)
    if not scope:
        return Outcome("Нет доступа к квитанции записи.",ok=False)
    code,data=await asyncio.to_thread(_call,ctx.settings,scope,"booking-result",request_id=params.request_id)
    if code==200 and _receipt(data,scope,params.request_id):
        return Outcome(f"BookingBot подтвердил создание записи №{data['booking_id']}. "
                       "Это квитанция создания, а не текущий статус посещения.",
                       blocks=[links_block(ctx,"schedule")])
    if code==404:
        return Outcome("Квитанция пока не найдена. Это не доказывает, что запрос не был выполнен; "
                       "сверьте расписание перед новой записью.",no_data=True)
    return Outcome("Не удалось подтвердить состояние записи.",ok=False)
