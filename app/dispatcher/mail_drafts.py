"""Transient, authenticated Mail draft editor. No draft body enters chat/model storage."""
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.dispatcher.mail_preparation import _request


class DraftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    campaign_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    request_id: str = Field(pattern=r"^[0-9a-f]{32}$")


class DraftSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    recipient_id: str = Field(min_length=1, max_length=64, pattern=r"^[0-9a-zA-Z_-]+$")
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")


class DraftApproval(DraftRequest, DraftSelection):
    pass


class DraftBatchApproval(DraftRequest):
    selections: list[DraftSelection] = Field(min_length=1, max_length=25)


class DraftEdit(DraftApproval):
    subject: str = Field(min_length=3, max_length=180)
    body: str = Field(min_length=30, max_length=12000)


class DraftRow(BaseModel):
    # Project known fields only; never forward unexpected upstream data.
    id: str = Field(min_length=1, max_length=64, pattern=r"^[0-9a-zA-Z_-]+$")
    company: str = Field(max_length=160)
    status: str = Field(pattern=r"^(review|approved)$")
    subject: str = Field(min_length=1, max_length=180)
    body: str = Field(min_length=1, max_length=12000)
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")


class DraftsResponse(DraftRequest):
    model_config = ConfigDict(extra="ignore", strict=True)
    editable: bool
    drafts: list[DraftRow] = Field(max_length=25)


def _check(code):
    if code == 403:
        raise HTTPException(403, "Mail не подтвердил право владельца платформы.")
    if code == 404:
        raise HTTPException(404, "Поручение или черновик недоступен.")
    if code == 409:
        raise HTTPException(409, "Письмо изменилось. Загрузите актуальную версию.")
    if code == 422:
        raise HTTPException(422, "Проверьте параметры письма.")
    if code != 200:
        raise HTTPException(502, "Ответ Mail не подтверждён.")


async def read_drafts(ctx, params: DraftRequest):
    code, data = await _request(ctx, "preparation-drafts", campaign_id=params.campaign_id,
                                request_id=params.request_id)
    _check(code)
    try:
        parsed = DraftsResponse.model_validate(data)
    except ValidationError:
        raise HTTPException(502, "Некорректный ответ Mail.") from None
    if (parsed.campaign_id != params.campaign_id or parsed.request_id != params.request_id
            or len({row.id for row in parsed.drafts}) != len(parsed.drafts)):
        raise HTTPException(502, "Не совпало поручение Mail.")
    return parsed.model_dump()


async def save_draft(ctx, params: DraftEdit):
    code, data = await _request(ctx, "preparation-draft-edit", campaign_id=params.campaign_id,
                                request_id=params.request_id,
                                payload=params.model_dump(exclude={"campaign_id", "request_id"}))
    _check(code)
    if not isinstance(data, dict) or data.get("saved") is not True or data.get("status") != "review":
        raise HTTPException(502, "Сохранение не подтверждено.")
    return {"saved": True, "status": "review"}


async def approve_draft(ctx, params: DraftApproval):
    code, data = await _request(ctx, "preparation-draft-approve", campaign_id=params.campaign_id,
                                request_id=params.request_id,
                                payload=params.model_dump(exclude={"campaign_id", "request_id"}))
    _check(code)
    if not isinstance(data, dict) or data.get("approved") is not True or data.get("status") != "approved":
        raise HTTPException(502, "Согласование не подтверждено.")
    return {"approved": True, "status": "approved"}


async def approve_drafts(ctx, params: DraftBatchApproval):
    count = len(params.selections)
    if len({item.recipient_id for item in params.selections}) != count:
        raise HTTPException(422, "Повторяющиеся письма.")
    code, data = await _request(ctx, "preparation-drafts-approve", campaign_id=params.campaign_id,
                                request_id=params.request_id,
                                payload=params.model_dump(exclude={"campaign_id", "request_id"}))
    _check(code)
    if (not isinstance(data, dict) or type(data.get("approved")) is not int
            or data["approved"] != count or data.get("status") != "approved"):
        raise HTTPException(502, "Согласование не подтверждено.")
    return {"approved": count, "status": "approved"}


class LaunchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    campaign_id: str = Field(pattern=r"^[0-9a-f]{32}$")


class LaunchReceiptRequest(LaunchRequest):
    request_id: str = Field(pattern=r"^[0-9a-f]{32}$")


class LaunchCommit(LaunchReceiptRequest):
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    legal_basis_confirmed: Literal[True]


class LaunchRecipient(BaseModel):
    company: str = Field(max_length=160)
    email: str = Field(min_length=1,max_length=320)
    subject: str = Field(min_length=1,max_length=180)


class LaunchPreview(LaunchRequest):
    model_config = ConfigDict(extra="ignore", strict=True)
    name: str = Field(max_length=160)
    status: str = Field(pattern=r"^(draft|paused|running|finished)$")
    approved: int = Field(ge=0)
    eligible: bool
    sender: str = Field(max_length=320)
    automation_enabled: bool
    worker_alive: bool
    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    recipients: list[LaunchRecipient] = Field(max_length=25)


async def launch_preview(ctx, params: LaunchRequest):
    code, data = await _request(ctx,"launch-preview",campaign_id=params.campaign_id)
    _check(code)
    try:
        parsed = LaunchPreview.model_validate(data)
    except ValidationError:
        raise HTTPException(502,"Некорректный ответ Mail.") from None
    if (parsed.campaign_id != params.campaign_id or len(parsed.recipients) != min(25,parsed.approved)
            or (parsed.eligible and (parsed.status not in ("draft", "paused") or not 1 <= parsed.approved <= 25
                                    or not parsed.sender or not parsed.automation_enabled))):
        raise HTTPException(502,"Состав запуска не подтверждён.")
    return parsed.model_dump()


def _launch_receipt(data, params):
    if (not isinstance(data,dict) or data.get("campaign_id") != params.campaign_id
            or data.get("request_id") != params.request_id or data.get("launched") is not True
            or type(data.get("approved")) is not int or not 1 <= data["approved"] <= 25):
        raise HTTPException(502,"Запуск не подтверждён.")
    return {"campaign_id":params.campaign_id,"request_id":params.request_id,
            "approved":data["approved"],"launched":True}


async def launch_campaign(ctx, params: LaunchCommit):
    code,data = await _request(ctx,"launch",campaign_id=params.campaign_id,
                              payload=params.model_dump(exclude={"campaign_id"}))
    _check(code)
    return _launch_receipt(data,params)


async def launch_result(ctx, params: LaunchReceiptRequest):
    code,data = await _request(ctx,"launch-result",campaign_id=params.campaign_id,
                              request_id=params.request_id)
    _check(code)
    if (isinstance(data,dict) and data.get("found") is False
            and data.get("campaign_id") == params.campaign_id and data.get("request_id") == params.request_id):
        return {"found":False}
    if not isinstance(data,dict) or data.get("found") is not True:
        raise HTTPException(502,"Квитанция не подтверждена.")
    return {"found":True,**_launch_receipt(data,params)}


class CampaignStatus(LaunchRequest):
    model_config = ConfigDict(extra="ignore", strict=True)
    name: str = Field(max_length=160)
    status: Literal["draft","paused","running","finished"]
    not_before: str = Field(max_length=64)
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    automation_enabled: bool
    worker_alive: bool
    total: int = Field(ge=0)
    status_counts: dict[str,int]
    smtp_accepted: int = Field(ge=0)
    replies: int = Field(ge=0)
    interested: int = Field(ge=0)
    delivery_unknown: int = Field(ge=0)


class PauseCommit(LaunchRequest):
    revision: str = Field(pattern=r"^[0-9a-f]{64}$")


async def campaign_status(ctx, params: LaunchRequest):
    code,data = await _request(ctx,"campaign-status",campaign_id=params.campaign_id)
    _check(code)
    try:
        parsed = CampaignStatus.model_validate(data)
    except ValidationError:
        raise HTTPException(502,"Некорректная статистика Mail.") from None
    if (parsed.campaign_id != params.campaign_id
            or any(n < 0 for n in parsed.status_counts.values())
            or sum(parsed.status_counts.values()) != parsed.total
            or parsed.delivery_unknown != parsed.status_counts.get("unknown",0)
            or not 0 <= parsed.smtp_accepted <= parsed.total
            or not 0 <= parsed.interested <= parsed.replies <= parsed.total):
        raise HTTPException(502,"Статистика Mail не подтверждена.")
    return parsed.model_dump()


async def pause_campaign(ctx, params: PauseCommit):
    code,data = await _request(ctx,"campaign-pause",campaign_id=params.campaign_id,
                              payload={"revision":params.revision})
    _check(code)
    if not isinstance(data,dict) or data.get("campaign_id") != params.campaign_id or data.get("status") != "paused":
        raise HTTPException(502,"Приостановка не подтверждена.")
    return {"campaign_id":params.campaign_id,"status":"paused"}
