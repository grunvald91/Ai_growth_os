"""Exact cancellation through the existing BookingBot admin status mechanism."""
import asyncio
import re
import time
from uuid import uuid4

from pydantic import ValidationError

from app.dispatcher.booking_confirm import _scope, _call
from app.dispatcher.booking_move import Visit
from app.dispatcher.outcome import Context, Confirmation, Outcome, links_block


def recovery_chip(request_id):
    if not isinstance(request_id,str) or not re.fullmatch(r"[0-9a-f]{32}",request_id):
        return None
    return {"type":"chips","items":[{"label":"Проверить отмену записи",
        "capability":"show_booking_cancel_result","params":{"request_id":request_id}}]}


async def describe_cancel(ctx:Context,params):
    scope=_scope(ctx)
    if not scope:
        return Outcome("Нет доступа к отмене записи.",ok=False)
    selection=params.model_dump(mode="json")
    code,data=await asyncio.to_thread(_call,ctx.settings,scope,"booking-cancel-preview",payload=selection)
    if code in (403,404):
        return Outcome("Запись недоступна в выбранной компании.",ok=False)
    if code==409:
        return Outcome("Запись уже отменена или изменилась. Проверьте расписание.",ok=False)
    if code==422:
        return Outcome("Эту запись отмените в штатном расписании (например, составной визит или предоплата).",
                       blocks=[links_block(ctx,"schedule")],ok=False)
    try:
        old=Visit.model_validate(data["old"])
        expiry=data["expires_at"]
        fp=data["fingerprint"]
        if (code!=200 or data["business_id"]!=scope[1] or data["timezone"]!="Europe/Moscow"
            or old.booking_id!=params.booking_id or old.status not in ("pending","confirmed")
            or data["new_status"]!="cancelled"
            or type(expiry) is not int or not int(time.time())<expiry<=int(time.time())+660
            or not isinstance(fp,str) or not re.fullmatch(r"[0-9a-f]{64}",fp)):
            raise ValueError
    except (ValueError,TypeError,KeyError,ValidationError):
        return Outcome("Не удалось проверить параметры отмены.",ok=False)
    return Confirmation("Отменить запись клиента?",
        [f"Запись №{old.booking_id}: {old.client_name}",f"Услуга: {old.service_name}",
         f"Мастер: {old.resource_name or '—'}",f"Дата и время (Москва): {old.day} {old.time}",
         "Запись получит статус «отменена», время освободится. Уведомление будет запущено; доставка не гарантирована.",
         "Карточка действует до 10 минут."],
        {**selection,"business_id":scope[1],"fingerprint":fp,"expires_at":expiry,"request_id":uuid4().hex},
        paid=False,confirm_label="Отменить запись")


def _receipt(data,scope,rid,booking_id=None):
    return (isinstance(data,dict) and data.get("business_id")==scope[1] and data.get("request_id")==rid
        and data.get("cancelled") is True and type(data.get("booking_id")) is int and data["booking_id"]>0
        and (booking_id is None or data["booking_id"]==booking_id))


async def confirm_cancel(ctx:Context,stored,via):
    from app.dispatcher.registry import CancelBookingParams
    scope=_scope(ctx)
    if not scope or via!="button" or stored.get("business_id")!=scope[1]:
        return Outcome("Отмена подтверждается только кнопкой в выбранной компании.",ok=False)
    try:
        values=dict(stored)
        values.pop("business_id")
        rid=values.pop("request_id")
        fp=values.pop("fingerprint")
        expiry=values.pop("expires_at")
        selection=CancelBookingParams.model_validate(values).model_dump(mode="json")
        if not recovery_chip(rid) or not isinstance(fp,str) or not re.fullmatch(r"[0-9a-f]{64}",fp) or type(expiry) is not int or expiry<=0:
            raise ValueError
    except (ValueError,TypeError,KeyError):
        return Outcome("Некорректная карточка отмены.",ok=False)
    recovery=recovery_chip(rid)
    code,data=await asyncio.to_thread(_call,ctx.settings,scope,"booking-cancel-confirm",
        payload={**selection,"request_id":rid,"fingerprint":fp,"expires_at":expiry})
    if code==200 and _receipt(data,scope,rid,selection["booking_id"]):
        return Outcome(f"BookingBot подтвердил отмену записи №{data['booking_id']}.",
                       blocks=[recovery,links_block(ctx,"schedule")])
    if code==403:
        return Outcome("Право на отмену не подтверждено.",ok=False)
    return Outcome("Отмена не подтверждена. Сначала проверьте квитанцию и расписание, не повторяйте операцию.",
                   blocks=[recovery],ok=False)


async def show_cancel_result(ctx:Context,params):
    scope=_scope(ctx)
    if not scope:
        return Outcome("Нет доступа к квитанции.",ok=False)
    code,data=await asyncio.to_thread(_call,ctx.settings,scope,"booking-cancel-result",request_id=params.request_id)
    if code==200 and _receipt(data,scope,params.request_id):
        return Outcome(f"BookingBot подтвердил отмену записи №{data['booking_id']}. Это квитанция операции, не текущий статус.",
                       blocks=[links_block(ctx,"schedule")])
    return Outcome("Квитанция отмены не подтверждена. Сверьте расписание.",ok=False)
