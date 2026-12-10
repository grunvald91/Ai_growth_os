"""Structured booking preview and trusted approval bridge.

No booking business logic here: BookingBot signs, checks, commits and recovers.
The original preview is persisted on the existing dispatcher confirmation.
Only the authenticated admin confirmation endpoint may submit its attestation.
"""
import hashlib
import json
import logging
import re
import time
from typing import Literal

import httpx
import jwt
from pydantic import BaseModel, ConfigDict, Field

from app.dispatcher import booking_mcp_client as transport
from app.dispatcher.booking_confirm import _scope
from app.dispatcher.outcome import Confirmation, Outcome

OPERATIONS = {
    "create_booking": ("prepare_booking", "Новая запись", "Записать клиента", "created"),
    "move_booking": ("prepare_reschedule", "Перенос записи", "Подтвердить перенос", "moved"),
    "cancel_booking": ("prepare_cancellation", "Отмена записи", "Отменить запись", "cancelled"),
    "change_booking_service": ("prepare_service_change", "Замена услуги", "Изменить услугу", "service_changed"),
}
APPROVAL_BASE = "http://127.0.0.1:8091/internal/booking-approval/"
REF = r"^[A-Za-z0-9_-]+={0,2}$"
logger=logging.getLogger(__name__)


class PublicPreview(BaseModel):
    # The complete canonical payload remains unchanged in storage and on the
    # wire. The MCP SDK validates the tool output schema; this is the local
    # scope/expiry gate, not a reconstruction of BookingBot's response.
    model_config = ConfigDict(strict=True, extra="allow")
    business_id: int = Field(gt=0)
    timezone: Literal["Europe/Moscow"]
    expires_at: int = Field(gt=0)
    operation_ref: str = Field(min_length=1,max_length=4096,pattern=REF)


def _canonical(data):
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _digest(data):
    return hashlib.sha256(_canonical(data).encode()).hexdigest()


def enabled(ctx):
    return ctx.admin_schedule is not None and getattr(ctx.settings, "servgo_booking_mcp_prepare_enabled", False) is True


def _validate_preview(capability, scope, selection, raw, *, require_live=True):
    checked = PublicPreview.model_validate(raw)
    if checked.business_id != scope[1] or "fingerprint" in raw or "request_id" in raw:
        raise ValueError("Invalid preview scope or private fields")
    if require_live and not int(time.time()) < checked.expires_at <= int(time.time())+660:
        raise ValueError("Invalid preview expiry")
    base={"business_id","timezone","expires_at","operation_ref"}
    visit_fields={"booking_id","client_name","service_id","service_name","resource_id","resource_name",
                  "day","time","duration_minutes","status","version"}
    if capability == "create_booking":
        if set(raw)!=base|set(selection)|{"business_name","client_name","phone_hint","service_name","resource_name","duration_minutes","price"}:
            raise ValueError("Invalid preview fields")
        if raw["phone_hint"] is not None and not (isinstance(raw["phone_hint"],str) and re.fullmatch(r"•••• [0-9]{4}",raw["phone_hint"])):
            raise ValueError("Unmasked contact")
        target = raw
    else:
        expected=base|{"old","new_status" if capability=="cancel_booking" else "new"}
        if set(raw)!=expected:
            raise ValueError("Invalid preview fields")
        old = raw["old"]
        expected_visit=visit_fields|({"price","estimated_price"} if capability=="change_booking_service" else set())
        if not isinstance(old,dict) or set(old)!=expected_visit or old["booking_id"] != selection["booking_id"] or old["status"] not in ("pending","confirmed"):
            raise ValueError("Invalid selected visit")
        target = old if capability == "cancel_booking" else raw["new"]
        if capability != "cancel_booking":
            target_fields=set(selection)|({"resource_name"} if capability=="move_booking" else {"service_name","duration_minutes","price"})
            if not isinstance(target,dict) or set(target)!=target_fields:
                raise ValueError("Invalid changed fields")
        if capability == "cancel_booking" and raw["new_status"] != "cancelled":
            raise ValueError("Invalid cancellation")
    if any(type(target.get(k)) is not type(v) or target.get(k) != v for k,v in selection.items()):
        raise ValueError("Preview does not match selection")
    # Canonical serialization is also the display attestation contract.
    return json.loads(_canonical(raw))


async def describe(ctx, capability, params):
    scope = _scope(ctx)
    if not scope or ctx.settings.servgo_booking_read_transport != "mcp":
        return Outcome("MCP записи не настроен или нет доступа.",ok=False)
    selection = params.model_dump(mode="json")
    operation,title,label,_ = OPERATIONS[capability]
    code,raw = await transport.prepare_tool(ctx.settings,*scope,operation,selection)
    if code != 200:
        return Outcome("Не удалось подготовить запись. Проверьте доступность и параметры. Ничего не изменено.",ok=False)
    try:
        preview = _validate_preview(capability,scope,selection,raw)
    except (ValueError,TypeError,KeyError,AttributeError):
        return Outcome("Не удалось проверить карточку MCP. Ничего не изменено.",ok=False)
    return Confirmation(title, ["Проверьте параметры в структурированной карточке Booking UI SDK."],
                        {**selection,"business_id":scope[1],"_mcp_preview":preview},
                        confirm_label=label)


def verify_display(stored, displayed):
    original=stored.get("_mcp_preview")
    if not isinstance(original,dict) or not isinstance(displayed,dict):
        return False
    try:
        return _canonical(original)==_canonical(displayed)
    except (ValueError,TypeError):
        return False


def _approval_token(settings,scope,preview,action):
    secret=settings.servgo_booking_mcp_approval_key
    key=secret.get_secret_value() if secret else ""
    read=settings.servgo_booking_mcp_signing_key
    if (len(key)<32 or key in (read.get_secret_value() if read else "",settings.servgo_internal_key,
                              settings.servgo_sso_secret,settings.studio_session_secret)):
        raise ValueError("Approval credentials unavailable")
    if settings.servgo_booking_mcp_url != transport.PRIVATE_URL or transport.PRIVATE_URL != "http://127.0.0.1:8091/mcp":
        raise ValueError("Invalid private approval endpoint")
    now=int(time.time())
    reference=preview["operation_ref"]
    claims={"iss":transport.ISSUER,"aud":"servgo-booking-approval","sub":str(scope[0]),"biz":scope[1],
            "iat":now,"exp":now+60,"action":action,"ref":hashlib.sha256(reference.encode()).hexdigest()}
    if action=="confirm":
        claims["display"]=_digest({k:v for k,v in preview.items() if k!="operation_ref"})
    return jwt.encode(claims,key,algorithm="HS256")


async def _approval_http(settings,scope,preview,action):
    token=_approval_token(settings,scope,preview,action)
    uds=transport.private_socket(settings)
    http_transport=httpx.AsyncHTTPTransport(uds=uds,trust_env=False) if uds else None
    async with httpx.AsyncClient(timeout=25.0,trust_env=False,follow_redirects=False,transport=http_transport) as client:
        result=await client.post(APPROVAL_BASE+action,headers={"Authorization":"Bearer "+token},
                                 json={"operation_ref":preview["operation_ref"]})
    return result.status_code,result.json() if result.status_code==200 else None


async def execute(ctx,capability,stored,*,action):
    """Only invoked after saved-card authorization in service.confirm/recover."""
    scope=_scope(ctx)
    if not scope or ctx.admin_schedule is None or stored.get("business_id")!=scope[1] or action not in ("confirm","result"):
        return Outcome("Нет доступа к операции.",ok=False),None
    from app.dispatcher.registry import CAPABILITIES
    try:
        model=CAPABILITIES[capability].params
        selection=model.model_validate({k:stored[k] for k in model.model_fields if k in stored}).model_dump(mode="json")
        preview=_validate_preview(capability,scope,selection,stored["_mcp_preview"],require_live=False)
        # Allow receipt recovery after expiry. BookingBot owns final expiry,
        # locking, idempotency and the exact durable request ID.
        code,receipt=await _approval_http(ctx.settings,scope,preview,action)
        flag=OPERATIONS[capability][3]
        if (code==200 and isinstance(receipt,dict) and set(receipt)=={"business_id","booking_id","request_id",flag}
                and type(receipt["business_id"]) is int and receipt["business_id"]==scope[1]
                and type(receipt["booking_id"]) is int and receipt["booking_id"]>0
                and receipt[flag] is True and isinstance(receipt["request_id"],str)
                and re.fullmatch(r"[0-9a-f]{32}",receipt["request_id"])
                and ("booking_id" not in selection or receipt["booking_id"]==selection["booking_id"])):
            return Outcome(f"BookingBot подтвердил операцию по записи №{receipt['booking_id']}."),receipt
    except Exception:
        logger.warning("Booking MCP approval or receipt could not be verified")
    return Outcome("Результат не подтверждён. Проверьте квитанцию этой карточки, не повторяйте операцию.",ok=False),None
