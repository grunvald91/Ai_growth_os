"""Public VK webhook and authenticated Studio setup."""
import json
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import PlainTextResponse, RedirectResponse
from sqlalchemy.orm import Session

from app.api.content_studio import _owner_product
from app.api.content_studio_auth import require_studio_auth, require_studio_csrf
from app.core.config import get_settings
from app.db.session import get_db
from app.vk_callbacks import setup_callback, verified_event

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
