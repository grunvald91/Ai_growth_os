"""Owner home page: one input line, hint chips and the dispatcher's answers.

Everything runs through the Studio's own sign-in and origin checks. The page never starts paid
work by itself; confirmations are separate, explicit requests.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.orm import Session

from app.api.content_studio import (_owner_product, esc, mobile_header_html, mobile_nav_html, sidebar_html)
from app.api.content_studio_auth import require_studio_auth, require_studio_csrf
from app.core.composition import SAFE_LLM_METADATA_FIELDS, build_dispatcher_provider
from app.core.config import Settings, get_settings
from app.db.session import get_db
from app.dispatcher import service, workflows
from app.dispatcher.decision import PlannedStep
from app.dispatcher.blocks import Chip, MAX_TOOL_FORM_FIELDS
from app.dispatcher.executors import Context
from app.dispatcher.hints import compute_hints
from app.llm.service import LLMService
from app.models.domain import Product
from app.privacy import PrivacyGateway
from app.voice.dictionary import SLUG

router = APIRouter(dependencies=[Depends(require_studio_auth), Depends(require_studio_csrf)])
ASSETS = Path(__file__).parent / "dispatcher_assets"
ASSET_VERSION = "49"
MAX_BODY_BYTES = 1_000_000  # same guard as the Studio forms


def enabled_for(settings: Settings, product: Product) -> bool:
    slugs = {item.strip() for item in settings.dispatcher_enabled_slugs.split(",") if item.strip()}
    return "*" in slugs or product.slug in slugs


def get_dispatcher_llm(settings: Settings = Depends(get_settings)) -> LLMService | None:
    """The model behind the dispatcher; tests replace this dependency. None means no model is configured."""
    try:
        provider = build_dispatcher_provider(settings)
    except ValueError:
        return None
    return LLMService(privacy_gateway=PrivacyGateway(allowed_context_fields=SAFE_LLM_METADATA_FIELDS),
                      provider=provider, critic_enabled=False)


def _account(request: Request) -> str:
    return getattr(request.state, "studio_login", None) or "local-owner"


def dispatcher_storage_scope(request: Request) -> str:
    return hashlib.sha256(_account(request).encode("utf-8")).hexdigest()[:20]


def _context(db: Session, product: Product, settings: Settings, request: Request) -> Context:
    return Context(db=db, product=product, settings=settings, account=_account(request),
                   studio_role=getattr(request.state, "studio_sso_role", None),
                   servgo_user_id=getattr(request.state, "studio_servgo_user_id", None))


class ChipIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str = Field(min_length=1, max_length=80)
    capability: str = Field(min_length=1, max_length=60)
    params: dict[str, str] = Field(default_factory=dict)


from app.dispatcher.editable import CreateHints, EditCreation


class FormSubmissionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message_id: UUID
    revision: int = Field(default=0, ge=0)
    params: dict[str, str] = Field(default_factory=dict, max_length=MAX_TOOL_FORM_FIELDS)


class MessageIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = ""
    chip: ChipIn | None = None
    client_key: str | None = Field(default=None, max_length=100)
    conversation_id: UUID | None = None
    mode: str = Field(default="text", pattern="^(text|chip|voice)$")
    creation: CreateHints | None = None
    form_submission: FormSubmissionIn | None = None


class WorkflowCreateIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    steps: list[PlannedStep] = Field(min_length=2, max_length=3)
    client_key: str = Field(min_length=1, max_length=100)


class WorkflowDecisionIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    position: int = Field(ge=0, le=2)
    revision: int = Field(ge=0)
    accept: bool


class WorkflowRetryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=0)


class ConfirmIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation_id: str = Field(min_length=1, max_length=64)
    accept: bool
    via: str = Field(default="button", pattern="^(button|voice)$")
    revision: int | None = Field(default=None, ge=0)


async def _json(request: Request, model):
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BODY_BYTES:
            raise HTTPException(413, "Слишком большой запрос")
        chunks.append(chunk)
    try:
        return model.model_validate_json(b"".join(chunks))
    except ValidationError:
        raise HTTPException(422, "Не удалось разобрать запрос") from None


def _hints(db: Session, product: Product, settings: Settings, request: Request) -> list[dict]:
    # Schedule chips only when the booking platform can really be asked, like the «Маркетинг» entry in ServGo.
    ready = len(settings.servgo_internal_key or "") >= 32
    from app.dispatcher.booking_confirm import _scope
    hints=compute_hints(db, product, settings.products_root, schedule_ready=ready)
    if ready and _scope(_context(db,product,settings,request)):
        hints=[Chip(label="Новый клиент",capability="open_new_booking_contact"),
               Chip(label="Изменить запись",capability="list_booking_moves"),
               Chip(label="Подобрать услугу и время",capability="find_booking_options"),*hints]
    return [chip.model_dump() for chip in hints]


def _state(db: Session, product: Product, settings: Settings, request: Request) -> dict:
    conversation = service.open_conversation(db, product.id, _account(request))
    ctx = _context(db, product, settings, request)
    from app.dispatcher.booking_confirm import _scope
    return {"booking_ready": bool(len(settings.servgo_internal_key or "")>=32 and _scope(ctx)),
            "conversation_id": str(conversation.id),
            "storage_scope": dispatcher_storage_scope(request),
            "messages": [service.to_dict(m) for m in service.messages(db, conversation)],
            "hints": _hints(db, product, settings, request),
            "workflows": workflows.recent(ctx)}


def home_html(db: Session, product: Product, settings: Settings, request: Request) -> str:
    state = json.dumps(_state(db, product, settings, request), ensure_ascii=False).replace("<", "\\u003c")
    base = f"/studio/products/{product.id}"
    # The product's own dictionary is used only when its slug is a valid dictionary name.
    voice_project = product.slug if SLUG.match(product.slug or "") else ""
    voice_max = int(settings.voice_max_audio_seconds)
    return f"""<!doctype html>
<html lang="ru">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
  <meta name="theme-color" content="#ffffff">
  <title>{esc(product.name)} · Главная · Growth Studio</title>
  <link rel="icon" type="image/svg+xml" href="/studio/assets/servgo.svg">
  <link rel="manifest" href="/manifest.webmanifest">
  <meta name="apple-mobile-web-app-capable" content="yes">
  <link rel="stylesheet" href="/studio/assets/studio.css?v=14">
  <link rel="stylesheet" href="/studio/assets/dispatcher.css?v={ASSET_VERSION}">
  <link rel="stylesheet" href="/studio/assets/resource-widgets.css?v=6">
</head>
<body>
<div class="studio-page"><div class="studio-layout">
  {sidebar_html(product.id, "overview")}
  {mobile_header_html(product)}
  {mobile_nav_html(product.id, "overview")}
  <main class="main dp-main">
    <section class="dp-home" data-api="{base}/dispatch" data-voice-url="/studio/voice/dictate" data-voice-preview-url="/studio/voice/preview"
             data-voice-project="{esc(voice_project)}" data-voice-max="{voice_max}" aria-label="Диспетчер">
      <header class="dp-hello">
        <h1>Чем помочь?</h1>
        <p>Напишите, что нужно, — я передам команде или покажу, где это.</p>
      </header>
      <div class="dp-feed" id="dp-feed" role="log" aria-live="polite" aria-label="Разговор"></div>
      <div class="dp-chips" id="dp-chips" aria-label="Подсказки"></div>
      <div class="dp-compose">
        <div class="dp-live" id="dp-live" hidden>
          <span class="dp-live-label" id="dp-live-label">Слушаю…</span>
          <p class="dp-live-text" id="dp-live-text"></p>
        </div>
        <p class="dp-voice-note" id="dp-voice-note" role="status" aria-live="polite" hidden></p>
        <form class="dp-form" id="dp-form" autocomplete="off">
          <label class="dp-sr" for="dp-input">Ваш запрос</label>
          <textarea id="dp-input" class="dp-input" rows="1" placeholder="Что нужно сделать?" enterkeyhint="send"></textarea>
          <button class="dp-mic" id="dp-mic" type="button" aria-label="Надиктовать голосом" aria-pressed="false" hidden>
            <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/></svg>
          </button>
          <button class="dp-send" id="dp-send" type="submit" aria-label="Отправить">
            <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12h14M13 6l6 6-6 6"/></svg>
          </button>
        </form>
      </div>
      <button class="dp-new" id="dp-new" type="button">Новая тема</button>
    </section>
  </main>
</div></div>
<script type="application/json" id="dp-state">{state}</script>
<script src="/studio/assets/dispatcher.js?v={ASSET_VERSION}"></script>
<script src="/studio/assets/resource-widgets.js?v=2"></script>
</body></html>"""


@router.get("/studio/products/{product_id}/home-summary.json")
def daily_home_summary(product_id: UUID, request: Request, db: Session = Depends(get_db)):
    """No LLM invocation, no paid activity; one authorised tenant at a time."""
    permitted = getattr(request.state, "studio_product_ids", None)
    if permitted is not None and str(product_id) not in {str(p) for p in permitted}:
        raise HTTPException(403, "Нет доступа к компании")
    product = _owner_product(db, product_id)
    from app.dispatcher.home_summary import home_summary
    return JSONResponse(home_summary(db, product), headers={"Cache-Control": "private, no-store"})


@router.get("/studio/products/{product_id}/organizations.json")
def home_organizations(product_id: UUID, request: Request, db: Session = Depends(get_db),
                       settings: Settings = Depends(get_settings)):
    """Company dropdown uses the same scope as Studio's company selector."""
    permitted = getattr(request.state, "studio_product_ids", None)
    if permitted is not None and str(product_id) not in {str(p) for p in permitted}:
        raise HTTPException(403, "Нет доступа к компании")
    _owner_product(db, product_id)
    return organization_choices(request, db, settings, product_id)


@router.get("/studio/organizations.json")
def studio_organizations(request: Request, db: Session = Depends(get_db),
                         settings: Settings = Depends(get_settings)):
    return organization_choices(request, db, settings)


def organization_choices(request: Request, db: Session, settings: Settings, product_id: UUID | None = None):
    permitted = getattr(request.state, "studio_product_ids", None)
    from sqlalchemy import select
    from app.sso.schedule_context import private_product_ids, is_private_product
    q = select(Product).where(Product.id.not_in(private_product_ids()))
    if permitted is not None:
        q = q.where(Product.id.in_([UUID(str(p)) for p in permitted]))
    products = list(db.scalars(q.order_by(Product.name, Product.id)))
    if product_id is not None and not any(item.id == product_id for item in products):
        current = db.get(Product, product_id)
        if current is not None and not is_private_product(db, current.id):
            products.append(current)
    from app.api.content_studio import _canonical_servgo_user
    user_id = _canonical_servgo_user(request, settings)
    metadata = {}
    if user_id is not None:
        from app.sso.models import StudioBusinessLink
        linked = list(db.scalars(select(StudioBusinessLink).where(
            StudioBusinessLink.product_id.in_([item.id for item in products]))))
        platform = next((item for item in products if item.slug == 'servgo'), None) if permitted is None else None
        metadata = {"unified_user_id": user_id,
                    "linked_business_ids": [item.servgo_business_id for item in linked],
                    "business_product_ids": {str(item.servgo_business_id): str(item.product_id) for item in linked},
                    "current_business_ids": [item.servgo_business_id for item in linked if item.product_id == product_id],
                    "current_product_id": str(product_id) if product_id else None,
                    "platform_product": {"id": str(platform.id), "name": platform.name} if platform else None}
    return JSONResponse({
        "items": [{"id": str(item.id), "name": item.name} for item in products],
        "can_add": ((user_id is not None and getattr(request.state, "studio_servgo_user_id", None) == user_id)
                    or (user_id is None and permitted is None)),
        **metadata,
    }, headers={"Cache-Control": "private, no-store"})


@router.get("/studio/assets/dispatcher.css")
def dispatcher_css():
    return Response((ASSETS / "dispatcher.css").read_text(encoding="utf-8"), media_type="text/css",
                    headers={"Cache-Control": "no-cache"})


@router.get("/studio/assets/resource-widgets.css")
def studio_resource_widgets_css():
    return Response((ASSETS / "resource-widgets.css").read_text(encoding="utf-8"),
                    media_type="text/css", headers={"Cache-Control": "no-cache"})


@router.get("/studio/assets/resource-widgets.js")
def studio_resource_widgets_js():
    return Response((ASSETS / "resource-widgets.js").read_text(encoding="utf-8"),
                    media_type="application/javascript", headers={"Cache-Control": "no-cache"})


@router.get("/studio/assets/calendar-ui-sdk.css")
def calendar_ui_sdk_css():
    """Same-origin CSS used only by the Studio calendar's UI SDK pilot."""
    return Response((ASSETS / "calendar-ui-sdk.css").read_text(encoding="utf-8"),
                    media_type="text/css", headers={"Cache-Control": "no-cache"})


@router.get("/studio/assets/dispatcher-review.css")
def dispatcher_review_css():
    return Response((ASSETS / "dispatcher-review.css").read_text(encoding="utf-8"),
                    media_type="text/css", headers={"Cache-Control": "no-cache"})


@router.get("/studio/assets/dispatcher.js")
def dispatcher_js():
    return Response((ASSETS.parent / "assets" / "studio-network.js").read_text(encoding="utf-8") + "\n" +
        (ASSETS.parent / "assets" / "tinyasr-client.js").read_text(encoding="utf-8") + "\n" +
                    (ASSETS / "dispatcher.js").read_text(encoding="utf-8"), media_type="application/javascript",
                    headers={"Cache-Control": "no-cache"})


@router.get("/studio/assets/ui-sdk-pilot.bundle.js")
def dispatcher_ui_sdk_pilot_js():
    """Optional self-hosted pilot. No SDK code is loaded in the normal Studio flow."""
    bundle = ASSETS / "ui-sdk-pilot.bundle.js"
    if not bundle.is_file():
        raise HTTPException(404, "Пилот UI SDK ещё не собран")
    return Response(bundle.read_bytes(), media_type="application/javascript",
                    headers={"Cache-Control": "private, no-store",
                             "X-Content-Type-Options": "nosniff"})


@router.get("/studio/products/{product_id}/dispatch/state")
def dispatch_state(product_id: UUID, request: Request, db: Session = Depends(get_db),
                   settings: Settings = Depends(get_settings)):
    product = _owner_product(db, product_id)
    return JSONResponse(_state(db, product, settings, request), headers={"Cache-Control": "no-store"})


@router.get("/studio/products/{product_id}/dispatch/operation-scope")
def dispatch_operation_scope(product_id: UUID, request: Request, db: Session = Depends(get_db)):
    product = _owner_product(db, product_id)
    conversation = service.open_conversation(db, product.id, _account(request))
    return JSONResponse({"conversation_id": str(conversation.id),
                         "storage_scope": dispatcher_storage_scope(request)},
                        headers={"Cache-Control": "private, no-store"})


@router.get("/studio/products/{product_id}/dispatch/operation-receipt")
def dispatch_operation_receipt(product_id: UUID, conversation_id: UUID, request: Request,
                               client_key: str = Query(min_length=1, max_length=100),
                               db: Session = Depends(get_db), settings: Settings = Depends(get_settings)):
    product = _owner_product(db, product_id)
    try:
        result = service.operation_receipt(db, _context(db, product, settings, request),
                                           conversation_id, client_key)
    except service.ConversationChangedError as exc:
        return JSONResponse({"detail": str(exc), "code": "conversation_changed"}, status_code=409,
                            headers={"Cache-Control": "private, no-store"})
    return JSONResponse(result, headers={"Cache-Control": "private, no-store"})


@router.post("/studio/products/{product_id}/dispatch/operation-release")
def dispatch_operation_release(product_id: UUID, conversation_id: UUID, request: Request,
                               client_key: str = Query(min_length=1, max_length=100),
                               db: Session = Depends(get_db), settings: Settings = Depends(get_settings)):
    """Explicit owner action; never dispatch a message or invoke a provider."""
    product = _owner_product(db, product_id)
    try:
        result = service.release_unaccepted_operation(db, _context(db, product, settings, request),
                                                      conversation_id, client_key)
    except service.ConversationChangedError as exc:
        return JSONResponse({"detail": str(exc), "code": "conversation_changed"}, status_code=409,
                            headers={"Cache-Control": "private, no-store"})
    return JSONResponse(result, headers={"Cache-Control": "private, no-store"})


@router.get("/studio/products/{product_id}/dispatch/mail-drafts")
async def dispatch_mail_drafts(product_id: UUID, campaign_id: str, request_id: str, request: Request,
                               db: Session = Depends(get_db), settings: Settings = Depends(get_settings)):
    from app.dispatcher.mail_drafts import read_drafts, DraftRequest
    product = _owner_product(db, product_id)
    try:
        params = DraftRequest(campaign_id=campaign_id, request_id=request_id)
    except ValidationError:
        raise HTTPException(422, "Неверное поручение") from None
    result = await read_drafts(_context(db, product, settings, request), params)
    return JSONResponse(result, headers={"Cache-Control": "private, no-store"})


@router.post("/studio/products/{product_id}/dispatch/mail-drafts/edit")
async def dispatch_mail_draft_edit(product_id: UUID, request: Request,
                                   db: Session = Depends(get_db), settings: Settings = Depends(get_settings)):
    from app.dispatcher.mail_drafts import save_draft, DraftEdit
    product = _owner_product(db, product_id)
    body = await _json(request, DraftEdit)
    result = await save_draft(_context(db, product, settings, request), body)
    return JSONResponse(result, headers={"Cache-Control": "private, no-store"})


@router.post("/studio/products/{product_id}/dispatch/mail-drafts/approve")
async def dispatch_mail_draft_approve(product_id: UUID, request: Request,
                                       db: Session = Depends(get_db), settings: Settings = Depends(get_settings)):
    from app.dispatcher.mail_drafts import approve_draft, DraftApproval
    product = _owner_product(db, product_id)
    body = await _json(request, DraftApproval)
    result = await approve_draft(_context(db, product, settings, request), body)
    return JSONResponse(result, headers={"Cache-Control": "private, no-store"})


@router.post("/studio/products/{product_id}/dispatch/mail-drafts/approve-batch")
async def dispatch_mail_draft_batch_approve(product_id: UUID, request: Request,
                                             db: Session = Depends(get_db), settings: Settings = Depends(get_settings)):
    from app.dispatcher.mail_drafts import approve_drafts, DraftBatchApproval
    product = _owner_product(db, product_id)
    body = await _json(request, DraftBatchApproval)
    result = await approve_drafts(_context(db, product, settings, request), body)
    return JSONResponse(result, headers={"Cache-Control": "private, no-store"})


@router.get("/studio/products/{product_id}/dispatch/mail-launch")
async def dispatch_mail_launch_preview(product_id: UUID, campaign_id: str, request: Request,
                                        db: Session = Depends(get_db), settings: Settings = Depends(get_settings)):
    from app.dispatcher.mail_drafts import LaunchRequest, launch_preview
    product = _owner_product(db, product_id)
    try:
        params = LaunchRequest(campaign_id=campaign_id)
    except ValidationError:
        raise HTTPException(422,"Неверная кампания") from None
    return JSONResponse(await launch_preview(_context(db, product, settings, request),params),
                        headers={"Cache-Control":"private, no-store"})


@router.post("/studio/products/{product_id}/dispatch/mail-launch")
async def dispatch_mail_launch(product_id: UUID, request: Request,
                               db: Session = Depends(get_db), settings: Settings = Depends(get_settings)):
    from app.dispatcher.mail_drafts import LaunchCommit, launch_campaign
    product = _owner_product(db, product_id)
    params = await _json(request, LaunchCommit)
    return JSONResponse(await launch_campaign(_context(db, product, settings, request),params),
                        headers={"Cache-Control":"private, no-store"})


@router.get("/studio/products/{product_id}/dispatch/mail-launch/result")
async def dispatch_mail_launch_result(product_id: UUID, campaign_id: str, request_id: str, request: Request,
                                      db: Session = Depends(get_db), settings: Settings = Depends(get_settings)):
    from app.dispatcher.mail_drafts import LaunchReceiptRequest, launch_result
    product = _owner_product(db, product_id)
    try:
        params = LaunchReceiptRequest(campaign_id=campaign_id,request_id=request_id)
    except ValidationError:
        raise HTTPException(422,"Неверное поручение") from None
    return JSONResponse(await launch_result(_context(db, product, settings, request),params),
                        headers={"Cache-Control":"private, no-store"})


@router.get("/studio/products/{product_id}/dispatch/mail-campaign-status")
async def dispatch_mail_campaign_status(product_id: UUID, campaign_id: str, request: Request,
                                         db: Session = Depends(get_db), settings: Settings = Depends(get_settings)):
    from app.dispatcher.mail_drafts import LaunchRequest, campaign_status
    product = _owner_product(db, product_id)
    try:
        params = LaunchRequest(campaign_id=campaign_id)
    except ValidationError:
        raise HTTPException(422,"Неверная кампания") from None
    return JSONResponse(await campaign_status(_context(db, product, settings, request),params),
                        headers={"Cache-Control":"private, no-store"})


@router.post("/studio/products/{product_id}/dispatch/mail-campaign-pause")
async def dispatch_mail_campaign_pause(product_id: UUID, request: Request,
                                        db: Session = Depends(get_db), settings: Settings = Depends(get_settings)):
    from app.dispatcher.mail_drafts import PauseCommit, pause_campaign
    product = _owner_product(db, product_id)
    params = await _json(request, PauseCommit)
    return JSONResponse(await pause_campaign(_context(db, product, settings, request),params),
                        headers={"Cache-Control":"private, no-store"})


@router.post("/studio/products/{product_id}/dispatch/messages")
async def dispatch_message(product_id: UUID, request: Request, db: Session = Depends(get_db),
                           settings: Settings = Depends(get_settings),
                           llm: LLMService | None = Depends(get_dispatcher_llm)):
    product = _owner_product(db, product_id)
    body = await _json(request, MessageIn)
    text = body.text.strip()
    if body.form_submission is not None and (body.chip is not None or text or body.creation is not None):
        raise HTTPException(422, "Форму нужно отправлять отдельно")
    if body.chip is None and body.form_submission is None and not text:
        raise HTTPException(422, "Напишите, что нужно сделать")
    try:
        result = await service.handle_message(
            db, _context(db, product, settings, request), llm, text=text, client_key=body.client_key,
            mode="chip" if body.chip else body.mode, chip=body.chip.model_dump() if body.chip else None,
            creation=body.creation, form_submission=body.form_submission,
            expected_conversation_id=body.conversation_id)
    except service.ConversationChangedError as exc:
        return JSONResponse({"detail": str(exc), "code": "conversation_changed"}, status_code=409,
                            headers={"Cache-Control": "private, no-store"})
    except service.OperationKeyConflictError as exc:
        return JSONResponse({"detail": str(exc), "code": "operation_key_conflict"}, status_code=409,
                            headers={"Cache-Control": "private, no-store"})
    except LookupError:
        if body.form_submission is None:
            raise
        raise HTTPException(404, "Форма не найдена") from None
    except service.FormPreparationError as exc:
        raise HTTPException(422, str(exc)) from None
    except ValueError:
        if body.form_submission is None and not (body.client_key or "").startswith("form:"):
            raise
        raise HTTPException(422, "Проверьте параметры формы и совместимость выбранных значений") from None
    result["hints"] = _hints(db, product, settings, request)
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@router.post("/studio/products/{product_id}/dispatch/edit")
async def dispatch_edit(product_id: UUID, request: Request, db: Session = Depends(get_db),
                        settings: Settings = Depends(get_settings)):
    product = _owner_product(db, product_id)
    body = await _json(request, EditCreation)
    try:
        result = await service.edit_confirmation(db, _context(db, product, settings, request), body)
    except LookupError:
        raise HTTPException(404, "Карточка не найдена") from None
    except PermissionError as exc:
        raise HTTPException(409, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@router.get("/studio/products/{product_id}/dispatch/confirmation-receipt")
def dispatch_confirmation_receipt(product_id: UUID, request: Request,
                                  confirmation_id: str = Query(min_length=1, max_length=64),
                                  db: Session = Depends(get_db), settings: Settings = Depends(get_settings)):
    product = _owner_product(db, product_id)
    try:
        result = service.confirmation_receipt(db, _context(db, product, settings, request), confirmation_id)
    except LookupError:
        raise HTTPException(404, "Карточка не найдена") from None
    return JSONResponse(result, headers={"Cache-Control": "private, no-store"})


@router.post("/studio/products/{product_id}/dispatch/confirm")
async def dispatch_confirm(product_id: UUID, request: Request, db: Session = Depends(get_db),
                           settings: Settings = Depends(get_settings)):
    product = _owner_product(db, product_id)
    body = await _json(request, ConfirmIn)
    try:
        result = await service.confirm(db, _context(db, product, settings, request), body.confirmation_id,
                                       accept=body.accept, via=body.via, revision=body.revision)
    except LookupError:
        raise HTTPException(404, "Этот вопрос уже недоступен") from None
    except PermissionError as exc:
        raise HTTPException(409, str(exc)) from None
    result["hints"] = _hints(db, product, settings, request)
    return JSONResponse(result, headers={"Cache-Control": "no-store"})


@router.get("/studio/products/{product_id}/dispatch/updates")
def dispatch_updates(product_id: UUID, request: Request, db: Session = Depends(get_db),
                     settings: Settings = Depends(get_settings), after_seq: int | None = None,
                     conversation_id: UUID | None = None):
    """Results of tasks started from this conversation that have finished since the page was last updated."""
    from app.dispatcher.updates import collect_updates
    product = _owner_product(db, product_id)
    ctx = _context(db, product, settings, request)
    conversation = service.open_conversation(db, product.id, ctx.account)
    if conversation_id is not None and conversation.id != conversation_id:
        raise HTTPException(409, "Разговор изменился. Обновите страницу.")
    added = collect_updates(db, ctx, conversation)
    # The browser advances its task-result cursor only after applying a reply.
    # Replay committed results after a dropped HTTP response, without creating
    # another completion message or performing the original task again.
    if after_seq is not None:
        from sqlalchemy import select
        from app.dispatcher.models import DispatcherMessage
        from app.dispatcher.updates import RESULT_CAPABILITY
        added = list(db.scalars(select(DispatcherMessage).where(
            DispatcherMessage.conversation_id == conversation.id,
            DispatcherMessage.capability == RESULT_CAPABILITY,
            DispatcherMessage.seq > max(0, after_seq),
        ).order_by(DispatcherMessage.seq)))
    body: dict = {"messages": [service.to_dict(m) for m in added]}
    if added:
        body["hints"] = _hints(db, product, settings, request)
    return JSONResponse(body, headers={"Cache-Control": "no-store"})


@router.post("/studio/products/{product_id}/dispatch/workflows")
async def dispatch_create_workflow(product_id: UUID, request: Request, db: Session = Depends(get_db),
                                   settings: Settings = Depends(get_settings)):
    """Explicit API for a bounded multi-action plan; never begins a write."""
    product = _owner_product(db, product_id)
    body = await _json(request, WorkflowCreateIn)
    ctx = _context(db, product, settings, request)
    conversation = service.open_conversation(db, product.id, ctx.account)
    try:
        block = await workflows.create(ctx, conversation, body.steps, body.client_key)
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return JSONResponse({"workflow": block}, headers={"Cache-Control": "no-store"})


@router.get("/studio/products/{product_id}/dispatch/workflows")
def dispatch_recent_workflows(product_id: UUID, request: Request, db: Session = Depends(get_db),
                               settings: Settings = Depends(get_settings)):
    product = _owner_product(db, product_id)
    return JSONResponse({"workflows": workflows.recent(_context(db, product, settings, request))},
                        headers={"Cache-Control": "no-store"})


@router.get("/studio/products/{product_id}/dispatch/workflows/{workflow_id}")
def dispatch_workflow_state(product_id: UUID, workflow_id: UUID, request: Request,
                            db: Session = Depends(get_db),
                            settings: Settings = Depends(get_settings)):
    product = _owner_product(db, product_id)
    try:
        block = workflows.snapshot(_context(db, product, settings, request), workflow_id)
    except LookupError:
        raise HTTPException(404, "Поручение не найдено") from None
    return JSONResponse({"workflow": block}, headers={"Cache-Control": "no-store"})


@router.post("/studio/products/{product_id}/dispatch/workflows/{workflow_id}/decision")
async def dispatch_workflow_decision(product_id: UUID, workflow_id: UUID, request: Request,
                                     db: Session = Depends(get_db),
                                     settings: Settings = Depends(get_settings)):
    product = _owner_product(db, product_id)
    body = await _json(request, WorkflowDecisionIn)
    try:
        block = await workflows.decide(_context(db, product, settings, request), workflow_id,
                                        position=body.position, revision=body.revision,
                                        accept=body.accept)
    except LookupError:
        raise HTTPException(404, "Поручение не найдено") from None
    except PermissionError as exc:
        raise HTTPException(409, str(exc)) from None
    return JSONResponse({"workflow": block}, headers={"Cache-Control": "no-store"})


@router.post("/studio/products/{product_id}/dispatch/workflows/{workflow_id}/resume")
async def dispatch_workflow_resume(product_id: UUID, workflow_id: UUID, request: Request,
                                   db: Session = Depends(get_db),
                                   settings: Settings = Depends(get_settings)):
    product = _owner_product(db, product_id)
    try:
        block = await workflows.resume(_context(db, product, settings, request), workflow_id)
    except LookupError:
        raise HTTPException(404, "Поручение не найдено") from None
    return JSONResponse({"workflow": block}, headers={"Cache-Control": "no-store"})


@router.post("/studio/products/{product_id}/dispatch/workflows/{workflow_id}/retry-read")
async def dispatch_workflow_retry_read(product_id: UUID, workflow_id: UUID, request: Request,
                                        db: Session = Depends(get_db),
                                        settings: Settings = Depends(get_settings)):
    product = _owner_product(db, product_id)
    body = await _json(request, WorkflowRetryIn)
    try:
        block = await workflows.retry_read(_context(db, product, settings, request),
                                           workflow_id, body.revision)
    except LookupError:
        raise HTTPException(404, "Поручение не найдено") from None
    except PermissionError as exc:
        raise HTTPException(409, str(exc)) from None
    return JSONResponse({"workflow": block}, headers={"Cache-Control": "no-store"})


@router.post("/studio/products/{product_id}/dispatch/new")
def dispatch_new(product_id: UUID, request: Request, db: Session = Depends(get_db),
                 settings: Settings = Depends(get_settings)):
    product = _owner_product(db, product_id)
    conversation = service.open_conversation(db, product.id, _account(request), fresh=True)
    return JSONResponse({"messages": [], "conversation_id": str(conversation.id),
                         "hints": _hints(db, product, settings, request)}, headers={"Cache-Control": "no-store"})


class NewBookingContactIn(BaseModel):
    model_config=ConfigDict(extra="forbid")
    name: str = Field(min_length=1,max_length=160)
    phone: str = Field(min_length=10,max_length=32)


@router.post("/studio/products/{product_id}/dispatch/booking-contacts/new")
async def dispatch_new_booking_contact(product_id: UUID, request: Request,
    db: Session = Depends(get_db), settings: Settings = Depends(get_settings)):
    """Private form submission. No chat message, LLM call, or ToolCall audit payload."""
    import asyncio
    import re
    from app.dispatcher.booking_confirm import _scope, _call
    product=_owner_product(db,product_id)
    scope=_scope(_context(db,product,settings,request))
    if not scope:
        raise HTTPException(403,"Нет доступа к CRM этой организации")
    body=await _json(request,NewBookingContactIn)
    code,data=await asyncio.to_thread(_call,settings,scope,"booking-contacts/new",
                                      payload=body.model_dump())
    if code==403:
        raise HTTPException(403,"ServGo не подтвердил права доступа")
    if code==409:
        raise HTTPException(409,"Возможное совпадение или компания недоступна. Проверьте CRM.")
    if code==422:
        raise HTTPException(422,"Проверьте имя и телефон с кодом страны")
    if (code!=200 or not isinstance(data,dict) or data.get("business_id")!=scope[1]
        or not isinstance(data.get("contact_key"),str)
        or not re.fullmatch(r"^m:[1-9][0-9]{0,17}$",data["contact_key"])):
        raise HTTPException(503,"Результат не подтверждён. Проверьте CRM перед повторным вводом.")
    return JSONResponse({"contact_key":data["contact_key"]},headers={"Cache-Control":"private, no-store"})
