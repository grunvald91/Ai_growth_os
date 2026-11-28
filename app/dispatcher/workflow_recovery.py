"""Recover stale, already persisted dispatcher plans without executing writes."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from app.dispatcher import workflows
from app.dispatcher.models import DispatcherWorkflow, DispatcherConversation
from app.dispatcher.outcome import Context
from app.models.domain import Product
from app.sso import access
from app.sso.models import StudioAccountProduct, StudioBusinessLink

logger = logging.getLogger(__name__)
STALE_SECONDS = 90
BATCH_SIZE = 8


def current_role(db, settings, account, product_id):
    # Legacy/linked operator logins cannot prove a current central identity.
    prefix, sep, value = account.partition(":")
    if prefix != "servgo" or not sep or not value.isascii() or not value.isdigit() or len(value) > 18:
        return None
    user_id = int(value)
    if user_id <= 0 or not access.servgo_account_active(settings, user_id):
        return None
    owned = db.scalar(select(StudioAccountProduct.product_id).where(
        StudioAccountProduct.servgo_user_id == user_id,
        StudioAccountProduct.product_id == product_id))
    if owned is not None:
        return "owner"
    roles = access.servgo_business_roles(settings, user_id)
    if not roles:
        return None
    links = list(db.scalars(select(StudioBusinessLink.servgo_business_id).where(
        StudioBusinessLink.product_id == product_id)))
    authorized = {roles.get(business_id) for business_id in links}
    return next((role for role in ("owner", "co_owner") if role in authorized), None)


async def recover_batch(session_factory, settings, *, cursor=None, now=None):
    """Bounded keyset scan; denied accounts cannot starve others.

    Existing resume serializes each step and never approves a write.
    Failed, declined and waiting approval plans are excluded.
    """
    cutoff = (now or datetime.now(timezone.utc)) - timedelta(seconds=STALE_SECONDS)
    with session_factory() as db:
        stmt = select(DispatcherWorkflow.id).where(
            DispatcherWorkflow.status == "running",
            DispatcherWorkflow.updated_at <= cutoff,
            DispatcherWorkflow.account.like("servgo:%"))
        if cursor is not None:
            stmt = stmt.where(DispatcherWorkflow.id > cursor)
        ids = list(db.scalars(stmt.order_by(DispatcherWorkflow.id).limit(BATCH_SIZE)))
    recovered = 0
    for wid in ids:
        with session_factory() as db:
            try:
                wf = db.scalar(select(DispatcherWorkflow).where(
                    DispatcherWorkflow.id == wid,
                    DispatcherWorkflow.status == "running",
                    DispatcherWorkflow.updated_at <= cutoff))
                if wf is None:
                    continue
                product = db.get(Product, wf.product_id)
                conversation = db.get(DispatcherConversation, wf.conversation_id)
                if (product is None or conversation is None or conversation.product_id != wf.product_id
                        or conversation.account != wf.account):
                    continue
                role = current_role(db, settings, wf.account, wf.product_id)
                if role is None:
                    continue
                locked = db.scalar(select(DispatcherWorkflow).where(
                    DispatcherWorkflow.id == wid,
                    DispatcherWorkflow.status == "running",
                    DispatcherWorkflow.updated_at <= cutoff,
                    DispatcherWorkflow.product_id == product.id,
                    DispatcherWorkflow.account == conversation.account,
                    DispatcherWorkflow.conversation_id == conversation.id,
                ).with_for_update(skip_locked=True).execution_options(populate_existing=True))
                if locked is None:
                    continue
                ctx = Context(db=db, product=product, settings=settings,
                              account=conversation.account, studio_role=role)
                revision = locked.revision
                result = await workflows.resume(ctx, wid)
                if result["revision"] != revision:
                    recovered += 1
            except Exception:
                db.rollback()
                logger.warning("dispatcher_recovery_failed", exc_info=True)
    return (ids[-1] if len(ids) == BATCH_SIZE else None), recovered
