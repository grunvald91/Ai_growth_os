"""Transient, authenticated Mail draft editor. No draft body enters chat/model storage."""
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
