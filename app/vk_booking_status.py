"""Correlate redeemed VK offers and send consented, generic status updates.

Only encrypted routing metadata is stored in Growth, never contact details or
message history. BookingBot owns the actual booking and consent.
"""
import asyncio
import base64
import hashlib
import hmac
import json
import re
import secrets
import time
from datetime import date, datetime, timedelta, timezone
from uuid import UUID
from urllib.parse import urlencode

import httpx
from sqlalchemy import select

from app.models.domain import ToolCall
from app.schedule.source import linked_business_ids
from app.social_vk import VKStore
from app.sso import access

OFFER_KIND = "vk_booking_offer"
OFFER_OPERATION = "booking_offer"
STATUS_TEXT = {
    "pending": "По предложению создана запись. Ожидается подтверждение.",
    "pending_prepayment": "По предложению создана запись. Требуется предоплата.",
    "prepayment_sent": "Предоплата отмечена как отправленная. Ожидается проверка.",
    "prepayment_confirmed": "Предоплата подтверждена.",
    "confirmed": "Запись по предложению подтверждена.",
    "cancelled": "Запись по предложению отменена.",
    "completed": "Запись по предложению завершена.",
}
STATES = set(STATUS_TEXT) | {"not_redeemed", "removed", "other"}
TERMINAL = {"cancelled", "completed", "removed"}


def make_offer(settings, business_id, service_id, resource_id, day, slot_time):
    key = settings.servgo_internal_key or ""
    if len(key) < 32:
        raise ValueError("BookingBot не настроен")
    payload = {"business": business_id, "service": service_id, "resource": resource_id,
               "day": day, "time": slot_time, "issued": int(time.time()), "nonce": secrets.token_hex(16)}
    encoded = base64.urlsafe_b64encode(json.dumps(payload, separators=(",", ":")).encode()).decode().rstrip("=")
    signature = hmac.new(key.encode(), b"servgo-vk-offer-v1:" + encoded.encode("ascii"), hashlib.sha256).hexdigest()
    token = encoded + "." + signature
    url = f"https://servgo.ru/book/{business_id}?" + urlencode({
        "service": service_id, "employee": resource_id, "date": day, "time": slot_time, "vk_offer": token})
    return {"url": url, "digest": hashlib.sha256(token.encode("ascii")).hexdigest(),
            "business_id": business_id, "issued": payload["issued"], "day": day}


def seal_route(settings, product_id, connection_id, peer_id, login, offer):
    payload = {"product": str(product_id), "connection": str(connection_id), "peer": peer_id,
               "login": login, "digest": offer["digest"], "business_id": offer["business_id"],
               "issued": offer["issued"], "day": offer["day"]}
    store = VKStore(settings.products_root)
    with store.locked():
        return store.cipher().encrypt(json.dumps(payload).encode()).decode()


def open_route(settings, row):
    store = VKStore(settings.products_root)
    with store.locked():
        payload = json.loads(store.cipher().decrypt(row.request_data["route"].encode()))
    if (payload["product"] != str(row.product_id)
            or payload["connection"] != row.request_data["connection_id"]
            or type(payload["peer"]) is not int or not 0 < payload["peer"] < 2_000_000_000):
        raise ValueError("Invalid routing metadata")
    return payload


def fetch_status(settings, route):
    match = re.fullmatch(r"servgo:([1-9][0-9]{0,17})", route["login"])
    key = settings.servgo_internal_key or ""
    if not match or len(key) < 32:
        return None
    try:
        with access.http_client(5.0) as client:
            response = client.get(settings.servgo_api_url.rstrip("/") + "/internal/studio/vk-booking-status",
                params={"business_id": route["business_id"], "user_id": int(match.group(1)),
                        "offer_digest": route["digest"]}, headers={"X-Studio-Key": key})
        if response.status_code != 200:
            return None
        data = response.json()
        if (data.get("business_id") != route["business_id"] or data.get("state") not in STATES
                or type(data.get("notify")) is not bool):
            return None
        return data
    except (httpx.HTTPError, ValueError, TypeError, AttributeError):
        return None


async def poll_offer(db, settings, row_id, product_id, *, adapter=None):
    from app.vk_inbox import lock_product, _context, _conversation, _positive
    lock_product(db, product_id)
    row = db.get(ToolCall, row_id)
    if not row or row.product_id != product_id or row.tool_name != "vk_inbox" or row.operation != OFFER_OPERATION or row.status != "executed":
        return False
    db.refresh(row)
    if row.status != "executed":
        return False
    previous = dict(row.response_data or {})
    now = datetime.now(timezone.utc)
    checked = previous.get("last_checked")
    if checked and now - datetime.fromisoformat(checked) < timedelta(seconds=60):
        return False
    route = open_route(settings, row)
    if linked_business_ids(db, product_id) != [route["business_id"]]:
        row.status = "tracking_done"
        row.response_data = {**previous, "tracking": "link_changed"}
        db.commit()
        return False
    deadline = datetime.combine(date.fromisoformat(route["day"]) + timedelta(days=3),
                                datetime.min.time(), tzinfo=timezone.utc)
    if now >= max(deadline, datetime.fromtimestamp(route["issued"], timezone.utc) + timedelta(hours=48)):
        row.status = "tracking_done"
        row.response_data = {**previous, "tracking": "expired"}
        db.commit()
        return False
    data = await asyncio.to_thread(fetch_status, settings, route)
    snapshot = {**previous, "last_checked": now.isoformat()}
    if data is None:
        row.response_data = {**snapshot, "tracking": "unavailable"}
        db.commit()
        return False
    state = data["state"]
    snapshot.update(state=state, tracking="active")
    if state != previous.get("state"):
        snapshot.pop("delivery", None)
    if state == "not_redeemed" and now.timestamp() >= route["issued"] + 48 * 3600:
        row.status = "tracking_done"
        snapshot["tracking"] = "expired"
    if state in TERMINAL:
        snapshot["tracking"] = "finished"
    if state == previous.get("state") or state not in STATUS_TEXT or not data["notify"]:
        if state in TERMINAL:
            row.status = "tracking_done"
        row.response_data = snapshot
        db.commit()
        return False
    # Persist claim before calling VK: a crash or timeout must never resend
    # the same status automatically. A later different state may notify.
    snapshot["delivery"] = "unknown"
    row.response_data = snapshot
    if state in TERMINAL:
        row.status = "tracking_done"
    db.commit()
    try:
        lock_product(db, product_id)
        row = db.get(ToolCall, row_id)
        db.refresh(row)
        if row.response_data != snapshot or linked_business_ids(db, product_id) != [route["business_id"]]:
            db.rollback()
            return False
        current = await asyncio.to_thread(fetch_status, settings, route)
        if current != data or not current["notify"]:
            # No remote mutation occurred; allow the next poll to observe the
            # actual current state rather than permanently losing a terminal update.
            row.status = "executed"
            row.response_data = {**previous, "last_checked": now.isoformat(), "tracking": "unavailable"}
            db.commit()
            return False
        channel, adapter, token = await _context(db, settings, product_id, UUID(route["connection"]), adapter)
        conversation = await _conversation(channel, adapter, token, route["peer"])
        if not isinstance(conversation.get("can_write"), dict) or conversation["can_write"].get("allowed") is not True:
            raise ValueError("VK cannot write")
        # Only a generic state; no service, name, amount, date, booking ID or link.
        sent = await adapter.call("messages.send", token, group_id=int(channel.account_id),
                                  peer_id=route["peer"], random_id=secrets.randbelow(2**31 - 1) + 1,
                                  message=STATUS_TEXT[state] + " Подробности смотрите на странице записи ServGo.")
        if not _positive(sent):
            raise ValueError("Delivery not confirmed")
        row.response_data = {**snapshot, "delivery": "sent"}
        db.commit()
        return True
    except Exception:
        db.rollback()
        return False


async def run_status_once(session_factory, settings):
    if len(settings.servgo_internal_key or "") < 32:
        return 0
    with session_factory() as db:
        candidates = list(db.execute(select(ToolCall.id, ToolCall.product_id).where(
            ToolCall.tool_name == "vk_inbox", ToolCall.operation == OFFER_OPERATION,
            ToolCall.status == "executed").order_by(ToolCall.updated_at, ToolCall.id).limit(10)))
    count = 0
    for row_id, product_id in candidates:
        with session_factory() as db:
            try:
                count += int(await poll_offer(db, settings, row_id, product_id))
            except Exception:
                db.rollback()
    return count


def dialog_statuses(db, settings, product_id, connection_id, peer_id):
    rows = db.scalars(select(ToolCall).where(ToolCall.product_id == product_id,
        ToolCall.tool_name == "vk_inbox", ToolCall.operation == OFFER_OPERATION,
        ToolCall.status.in_(["executed", "tracking_done"])).order_by(ToolCall.created_at.desc()).limit(100))
    results = []
    for row in rows:
        try:
            route = open_route(settings, row)
            if route["connection"] == str(connection_id) and route["peer"] == peer_id:
                if linked_business_ids(db, product_id) != [route["business_id"]]:
                    continue
                results.append({"day": route["day"], **(row.response_data or {})})
        except Exception:
            continue
        if len(results) >= 5:
            break
    return results
