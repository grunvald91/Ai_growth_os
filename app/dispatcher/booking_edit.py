"""Edit only the parameters of a pending booking confirmation, never execute it."""
from __future__ import annotations

import asyncio
from datetime import datetime,timedelta
from zoneinfo import ZoneInfo

from pydantic import BaseModel,ConfigDict,Field

from app.dispatcher.booking_confirm import _scope
from app.dispatcher.booking_options import _fetch
from app.dispatcher.registry import CAPABILITIES


BOOKING_ACTIONS=frozenset({"create_booking","move_booking","cancel_booking","change_booking_service"})
EDIT_FIELDS={
    "create_booking":frozenset({"service_id","resource_id","service_query","resource_query","day","relative_day","time"}),
    "move_booking":frozenset({"resource_id","resource_query","day","relative_day","time"}),
    "change_booking_service":frozenset({"service_id","service_query"}),
}


class EditBooking(BaseModel):
    model_config=ConfigDict(extra="forbid")
    confirmation_id:str=Field(min_length=1,max_length=64)
    revision:int=Field(ge=0)
    changes:dict[str,str]=Field(min_length=1,max_length=6)


def pending_booking_cards(history):
    """No contact keys, full contact data, preview HMAC or request IDs in model context."""
    result=[]
    for message in reversed(history):
        params=message.params or {}
        capability=params.get("_capability",message.capability)
        if message.role!="assistant" or message.confirmation_state!="pending" or capability not in BOOKING_ACTIONS:
            continue
        block=next((b for b in message.blocks or [] if b.get("type")=="confirm"
            and b.get("state")=="pending" and b.get("confirmation_id")==message.confirmation_id),None)
        if block is None:
            continue
        result.append({"confirmation_id":message.confirmation_id,"revision":block.get("revision",0),
            "operation":capability,"editable_fields":sorted(EDIT_FIELDS.get(capability,())),
            **{k:params[k] for k in ("booking_id","service_id","resource_id","day","time") if k in params}})
        if len(result)==4:
            break
    return result


def booking_edit_request(decision,pending):
    raw=dict(decision.params)
    target=raw.pop("confirmation_id",None)
    revision=raw.pop("revision",None)
    card=next((c for c in pending if c["confirmation_id"]==target),None)
    if card is None or revision!=str(card["revision"]) or not raw:
        raise ValueError("Карточка изменилась или не выбрана")
    if not raw.keys()<=EDIT_FIELDS.get(card["operation"],frozenset()):
        raise ValueError("Эти поля нельзя изменить")
    # A different client or target booking requires a separate new card.
    return EditBooking(confirmation_id=target,revision=card["revision"],changes=raw)


async def target_for_booking_edit(ctx,capability,existing,edit):
    scope=_scope(ctx)
    if not scope or existing.get("business_id")!=scope[1]:
        raise PermissionError("Нет доступа к карточке")
    changes=dict(edit.changes)
    if not changes or not changes.keys()<=EDIT_FIELDS.get(capability,frozenset()):
        raise ValueError("Эти поля нельзя изменить")
    if "relative_day" in changes:
        relative=changes.pop("relative_day")
        if "day" in changes or relative not in ("today","tomorrow"):
            raise ValueError("Уточните дату")
        changes["day"]=(datetime.now(ZoneInfo("Europe/Moscow")).date()
                        +timedelta(days=int(relative=="tomorrow"))).isoformat()
    model=CAPABILITIES[capability].params
    # Only the original typed selection; discard all signed/receipt metadata.
    saved=model.model_validate({k:existing[k] for k in model.model_fields if k in existing})
    base=saved.model_dump(mode="json")
    queries={}
    for kind in ("service","resource"):
        qkey=kind+"_query"
        ikey=kind+"_id"
        if qkey in changes:
            q=changes.pop(qkey).strip()
            if ikey in changes or not 1<=len(q)<=100:
                raise ValueError("Уточните название")
            queries[qkey]=q
    if queries:
        # Reuse the live tenant catalogue. No contact key or booking data is sent.
        filters=dict(queries)
        for kind in ("service","resource"):
            ikey=kind+"_id"
            if kind+"_query" not in queries and ikey in base and ikey not in changes:
                filters[ikey]=base[ikey]
        code,data=await asyncio.to_thread(_fetch,ctx.settings,scope[0],scope[1],filters)
        if code!=200 or data is None or data.business_id!=scope[1] or data.timezone!="Europe/Moscow":
            raise ValueError("Не удалось проверить каталог")
        for qkey,q in queries.items():
            kind=qkey.removesuffix("_query")
            rows=data.services if kind=="service" else data.resources
            matches=[row for row in rows if q.casefold() in row.name.casefold()]
            exact=[row for row in matches if row.name.casefold()==q.casefold()]
            matches=exact or matches
            if len(matches)!=1:
                raise ValueError("Уточните название услуги или мастера")
            changes[kind+"_id"]=matches[0].id
    revised=model.model_validate({**base,**changes})
    if revised.model_dump(mode="json")==base:
        raise ValueError("Параметры не изменились")
    return revised
