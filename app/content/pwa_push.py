"""Best-effort terminal notices for explicitly initiated Studio content tasks.

Claim once before network I/O; no retry on ambiguous delivery. The task result
remains authoritative. No private content or Studio product IDs leave Growth.
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone

from sqlalchemy import select, update
from app.models.domain import Task, TaskStatus
from app.sso.models import StudioAccountProduct, StudioBusinessLink, StudioTaskPush
from app.sso import access

logger = logging.getLogger(__name__)
AGENTS = {"content_factory", "content_creative"}
EVENTS = {TaskStatus.COMPLETED: "content_ready", TaskStatus.FAILED: "content_failed"}


def _business_id(db, product_id, user_id):
    links = list(db.scalars(select(StudioBusinessLink.servgo_business_id).where(
        StudioBusinessLink.product_id == product_id)))
    if len(links) > 1:
        return None  # Never guess among linked businesses.
    if links:
        return links[0] if type(links[0]) is int and 0 < links[0] < 2**31 else None
    if db.get(StudioAccountProduct, (user_id, product_id)) is not None:
        return 0
    return None


def bind_new_task(db, task, user_id):
    """Only trusted enqueue code calls this, only for a newly inserted task."""
    if type(user_id) is not int or not 0 < user_id < 2**31:
        return
    if task.assigned_agent not in AGENTS or task.status != TaskStatus.QUEUED:
        return
    if db.get(StudioTaskPush, task.id) is not None:
        return
    business_id = _business_id(db, task.product_id, user_id)
    if business_id is not None:
        db.add(StudioTaskPush(task_id=task.id, servgo_user_id=user_id,
                              servgo_business_id=business_id))


def claim_terminal(session_factory, task_id):
    """Read committed state and atomically claim one terminal attempt."""
    with session_factory() as db:
        task = db.get(Task, task_id)
        binding = db.get(StudioTaskPush, task_id)
        if (task is None or binding is None or binding.claimed_at is not None
                or task.assigned_agent not in AGENTS or task.status not in EVENTS):
            return None
        if _business_id(db, task.product_id, binding.servgo_user_id) != binding.servgo_business_id:
            return None
        payload = {"user_id": binding.servgo_user_id, "business_id": binding.servgo_business_id,
                   "task_id": str(task_id), "event_kind": EVENTS[task.status]}
        # A concurrent worker or retry cannot claim the same task twice.
        claimed = db.execute(update(StudioTaskPush).where(
            StudioTaskPush.task_id == task_id,
            StudioTaskPush.claimed_at.is_(None),
            select(Task.id).where(Task.id == task_id, Task.status == task.status).exists(),
        ).values(claimed_at=datetime.now(timezone.utc)))
        if claimed.rowcount != 1:
            db.rollback()
            return None
        db.commit()
        return payload


def deliver(settings, payload):
    """Revalidate linked roles; independent workspaces use the current central account."""
    user_id, business_id = payload["user_id"], payload["business_id"]
    if business_id:
        if access.servgo_role(settings, user_id, business_id, fresh=True) not in (
                "owner", "co_owner", "administrator"):
            return
    elif not access.servgo_account_active(settings, user_id):
        return
    url = settings.servgo_api_url.rstrip("/") + "/internal/studio/pwa-notice"
    with access.http_client(20.0) as client:
        response = client.post(url, json=payload, headers={"X-Studio-Key": settings.servgo_internal_key},
                               follow_redirects=False)
    if response.status_code != 200:
        logger.warning("Studio PWA notice not accepted status=%s", response.status_code)


def worker_notice_configured(settings) -> bool:
    """The HTTP gateway flag controls API routing, not worker authorization.

    A worker has no public Studio HTTP routes and may legitimately leave that
    flag disabled. Only tasks bound at verified canonical SSO enqueue can be
    claimed. The private key, live tenant/account checks and central receiver
    continue to gate delivery independently of the web-routing setting.
    """
    return len(getattr(settings, "servgo_internal_key", None) or "") >= 32


async def notify_terminal(session_factory, settings, task_id):
    if not worker_notice_configured(settings):
        return
    try:
        payload = claim_terminal(session_factory, task_id)
        if payload:
            await asyncio.to_thread(deliver, settings, payload)
    except Exception as exc:
        # Never roll back completed content or log secrets/payloads.
        logger.warning("Studio PWA notice failed: %s", type(exc).__name__)
