"""Public VK webhook and authenticated Studio setup."""
import json
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import PlainTextResponse, RedirectResponse, JSONResponse
from sqlalchemy.orm import Session

from app.api.content_studio import _owner_product
from app.api.content_studio_auth import require_studio_auth, require_studio_csrf
from app.core.config import get_settings
from app.db.session import get_db
from app.vk_callbacks import setup_callback, verified_event, callback_state
from app.social_vk import connected
from app.vk_inbox import VKBusy

public_router = APIRouter()
studio_router = APIRouter(dependencies=[Depends(require_studio_auth), Depends(require_studio_csrf)])
MAX_BODY = 256 * 1024


@public_router.post("/api/integrations/vk/callback/{product_id}/{connection_id}")
async def receive(product_id: UUID, connection_id: UUID, request: Request,
                  db: Session = Depends(get_db), settings=Depends(get_settings)):
    raw = bytearray()
    async for chunk in request.stream():
        raw.extend(chunk)
        if len(raw) > MAX_BODY:
            raise HTTPException(413, "Body too large")
    try:
        payload = json.loads(raw)
        result = verified_event(db, settings, product_id, connection_id, payload)
    except VKBusy:
        # VK can retry; do not acknowledge an event that was not processed.
        raise HTTPException(503, "Connection busy") from None
    except LookupError:
        raise HTTPException(404, "Unknown connection") from None
    except (UnicodeDecodeError, ValueError, TypeError):
        raise HTTPException(403, "Invalid VK event") from None
    return PlainTextResponse(result, headers={"Cache-Control": "no-store"})


@studio_router.post("/studio/products/{product_id}/vk/setup-callback")
async def setup(product_id: UUID, request: Request,
                db: Session = Depends(get_db), settings=Depends(get_settings)):
    _owner_product(db, product_id)
    try:
        await setup_callback(db, settings, product_id)
        result = "done=callback_connected"
    except (ValueError, LookupError, OSError, TypeError):
        db.rollback()
        result = "error=callback_setup_failed"
    return RedirectResponse(f"/studio/products/{product_id}/vk/settings?{result}",
                            status_code=303, headers={"Cache-Control": "no-store"})


@studio_router.get("/studio/products/{product_id}/vk/inbox/all/events")
def all_inbox_events(product_id: UUID, request: Request, group_offset: int = 0,
                     db: Session = Depends(get_db), settings=Depends(get_settings)):
    from app.vk_callbacks import combined_message_state
    _owner_product(db, product_id)
    scope = getattr(request.state, "studio_product_ids", None)
    if scope is not None and str(product_id) not in scope:
        raise HTTPException(404, "Компания не найдена")
    try:
        state = combined_message_state(db, settings, product_id, group_offset)
    except ValueError:
        raise HTTPException(422, "Некорректная страница") from None
    return JSONResponse(state, headers={"Cache-Control": "private, no-store"})


@studio_router.get("/studio/products/{product_id}/vk/inbox/{connection_id}/events")
def inbox_events(product_id: UUID, connection_id: UUID, request: Request,
                 db: Session = Depends(get_db), settings=Depends(get_settings)):
    _owner_product(db, product_id)
    scope = getattr(request.state, "studio_product_ids", None)
    if scope is not None and str(product_id) not in scope:
        raise HTTPException(404, "Компания не найдена")
    channel = connected(db, product_id, connection_id)
    if not channel or not channel.is_community_token:
        raise HTTPException(404, "Сообщество не найдено")
    state = callback_state(settings, channel)
    return JSONResponse({"ready": bool(state.get("messages_ready")),
                         "revision": state.get("message_revision", "")},
                        headers={"Cache-Control": "private, no-store"})


@studio_router.post("/studio/products/{product_id}/vk/inbox/{connection_id}/setup")
async def setup_inbox(product_id: UUID, connection_id: UUID, request: Request,
                      db: Session = Depends(get_db), settings=Depends(get_settings)):
    _owner_product(db, product_id)
    scope = getattr(request.state, "studio_product_ids", None)
    if scope is not None and str(product_id) not in scope:
        raise HTTPException(404, "Компания не найдена")
    channel = connected(db, product_id, connection_id)
    if not channel or not channel.is_community_token:
        raise HTTPException(404, "Сообщество не найдено")
    result = "events_unavailable"
    try:
        await setup_callback(db, settings, product_id, connection_id=connection_id)
        if callback_state(settings, channel).get("messages_ready"):
            result = "events_ready"
    except (ValueError, LookupError, OSError, TypeError):
        db.rollback()
    return RedirectResponse(f"/studio/products/{product_id}/vk/inbox?connection_id={connection_id}&result={result}",
                            status_code=303, headers={"Cache-Control": "no-store"})
