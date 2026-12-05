"""Trusted BookingBot entry into the shared dispatcher, scoped to scheduling.

The browser never receives this service key. BookingBot must authenticate the
user and authorize the selected business and resource before forwarding.
Growth rechecks the live role and the unique product link on every request.
"""
from datetime import date
import asyncio
import secrets
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.dispatcher import ChipIn, _json, get_dispatcher_llm
from app.core.config import Settings, get_settings
from app.db.session import get_db
from app.dispatcher import service
from app.dispatcher.admin_surface import BOOKING_CAPABILITIES, scoped_blocks
from app.dispatcher.outcome import Context
from app.llm.service import LLMService
from app.models.domain import Product
from app.schedule.source import linked_business_ids
from app.sso import access
from app.sso.models import StudioBusinessLink


def require_schedule_key(x_studio_key: str = Header(default=""),
                         settings: Settings = Depends(get_settings)):
    key = settings.servgo_internal_key or ""
    if len(key) < 32 or not secrets.compare_digest(x_studio_key.encode(), key.encode()):
        raise HTTPException(401, "Нет доступа")


router = APIRouter(prefix="/studio/admin-schedule/service",
                   dependencies=[Depends(require_schedule_key)])


class Surface(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_id: int = Field(gt=0)
    business_id: int = Field(gt=0)
    session_id: UUID
    selected_date: date | None = None
    employee_id: int | None = Field(default=None, gt=0)


class ScheduleMessage(Surface):
    text: str = Field(default="", max_length=8000)
    chip: ChipIn | None = None
    client_key: UUID
    mode: str = Field(default="text", pattern="^(text|voice)$")


class ScheduleConfirmation(Surface):
    confirmation_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    revision: int = Field(ge=0)
    accept: bool
    booking_display: dict | None = Field(default=None, max_length=20)


class ScheduleReceipt(Surface):
    confirmation_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    abandon: bool = Field(default=False, strict=True)


async def context(db, settings, body):
    role = await asyncio.to_thread(access.servgo_role, settings, body.user_id,
                                   body.business_id, fresh=True)
    if role not in ("owner", "co_owner", "administrator"):
        raise HTTPException(403, "Нет доступа к расписанию")
    link = db.scalar(select(StudioBusinessLink).where(
        StudioBusinessLink.servgo_business_id == body.business_id))
    product = db.get(Product, link.product_id) if link else None
    if product is None or linked_business_ids(db, product.id) != [body.business_id]:
        raise HTTPException(409, "Не найдена однозначная связь компании с ServGo")
    # Separate dialogue history, not separate execution logic. The namespace
    # cannot be chosen by a normal Studio user or another business.
    account = f"admin-schedule:{body.user_id}:{body.business_id}:{body.session_id.hex}"
    return Context(db=db, product=product, settings=settings, account=account,
                   studio_role=role, servgo_user_id=body.user_id,
                   admin_schedule={"selected_date": body.selected_date.isoformat() if body.selected_date else None,
                                   "employee_id": body.employee_id})


def response(result):
    return JSONResponse({**result, "messages": [
        {**m, "blocks": scoped_blocks(m.get("blocks") or [])}
        for m in result["messages"]]}, headers={"Cache-Control": "private, no-store"})


@router.post("/messages")
async def message(request: Request, db: Session = Depends(get_db),
                  settings: Settings = Depends(get_settings),
                  llm: LLMService | None = Depends(get_dispatcher_llm)):
    body = await _json(request, ScheduleMessage)
    ctx = await context(db, settings, body)
    text = body.text.strip()
    if (body.chip is None) == (not text):
        raise HTTPException(422, "Передайте команду или выбранную кнопку")
    if body.chip is not None and body.chip.capability not in BOOKING_CAPABILITIES:
        raise HTTPException(403, "Действие недоступно в расписании")
    result = await service.handle_message(
        db, ctx, llm, text=text, client_key=body.client_key.hex,
        mode="chip" if body.chip else body.mode,
        chip=body.chip.model_dump() if body.chip else None)
    return response(result)


@router.post("/confirm")
async def confirm(request: Request, db: Session = Depends(get_db),
                  settings: Settings = Depends(get_settings)):
    body = await _json(request, ScheduleConfirmation)
    ctx = await context(db, settings, body)
    try:
        result = await service.confirm(db, ctx, body.confirmation_id,
                                       accept=body.accept, via="button", revision=body.revision,
                                       **({"booking_display": body.booking_display} if body.booking_display is not None else {}))
    except LookupError:
        raise HTTPException(404, "Карточка не найдена") from None
    except PermissionError as exc:
        raise HTTPException(409, str(exc)) from None
    return response(result)


@router.post("/state")
async def state(request: Request, db: Session = Depends(get_db),
                settings: Settings = Depends(get_settings)):
    body = await _json(request, Surface)
    ctx = await context(db, settings, body)
    conversation = service.open_conversation(db, ctx.product.id, ctx.account)
    return response({"messages": [service.to_dict(m) for m in service.messages(db, conversation)[-60:]]})


@router.post("/receipt")
async def receipt(request: Request, db: Session = Depends(get_db),
                  settings: Settings = Depends(get_settings)):
    body = await _json(request, ScheduleReceipt)
    ctx = await context(db, settings, body)
    try:
        result = await service.recover_mcp_booking(db, ctx, body.confirmation_id, abandon=body.abandon)
    except LookupError:
        raise HTTPException(404, "Карточка не найдена") from None
    except PermissionError:
        raise HTTPException(409, "Квитанция недоступна") from None
    return JSONResponse(result, headers={"Cache-Control": "private, no-store"})
