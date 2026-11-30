"""Durable, connection-scoped human handoff. No message content or raw VK IDs in storage."""
import json
import secrets
from datetime import datetime, timezone
from uuid import UUID, uuid5

from sqlalchemy import select, func
from cryptography.fernet import InvalidToken
from app.models.domain import ToolCall
from app.social_vk import VKStore, connected, connected_options

OP = "dialog_handoff"
ACTIVE = {"waiting", "manual"}
REASONS = {"needs_review", "delivery_unknown", "manual_takeover", "new_message", "provider_unavailable"}


def _id(connection_id, peer):
    if type(peer) is not int or not 0 < peer < 2_000_000_000:
        raise ValueError("Некорректный диалог")
    return uuid5(UUID(str(connection_id)), f"vk-handoff:{peer}")


def _decode(settings, row):
    store = VKStore(settings.products_root)
    with store.locked():
        value = json.loads(store.cipher().decrypt(row.request_data["route"].encode()))
    if (value["product"] != str(row.product_id) or value["connection"] != row.request_data["connection_id"]
            or _id(value["connection"], value["peer"]) != row.id):
        raise ValueError("Invalid handoff route")
    return value


def get_state(db, settings, product_id, connection_id, peer):
    row = db.get(ToolCall, _id(connection_id, peer), populate_existing=True)
    if not row:
        return {"mode": "auto", "revision": "", "floor": 0}
    if row.product_id != product_id or row.tool_name != "vk_inbox" or row.operation != OP:
        raise ValueError("Invalid handoff scope")
    _decode(settings, row)
    state = row.response_data or {}
    if row.status not in {"waiting", "manual", "auto"}:
        raise ValueError("Invalid handoff state")
    return {"mode": row.status, "revision": state["revision"],
            "floor": state.get("floor", 0), "reason": state.get("reason", ""),
            "changed_at": state.get("changed_at", "")}


def set_state(db, settings, product_id, connection_id, peer, mode, *, cmid=0, reason="", expected=None):
    """Caller holds Product lock. No remote writes. Resume only future messages."""
    if mode not in {"waiting", "manual", "auto"} or type(cmid) is not int or cmid < 0:
        raise ValueError("Некорректное состояние диалога")
    channel = connected(db, product_id, connection_id)
    if not channel or not channel.is_community_token:
        raise LookupError("Сообщество не найдено")
    previous = get_state(db, settings, product_id, connection_id, peer)
    if expected is not None and previous["revision"] != expected:
        raise ValueError("Диалог уже изменился; обновите страницу")
    row = db.get(ToolCall, _id(connection_id, peer))
    if not row:
        store = VKStore(settings.products_root)
        with store.locked():
            route = store.cipher().encrypt(json.dumps({"product": str(product_id),
                "connection": str(connection_id), "peer": peer}).encode()).decode()
        row = ToolCall(id=_id(connection_id, peer), product_id=product_id,
            tool_name="vk_inbox", operation=OP, request_data={"connection_id": str(connection_id), "route": route})
        db.add(row)
    row.status = mode
    row.response_data = {"revision": secrets.token_hex(16), "floor": max(previous["floor"], cmid),
                         "reason": reason if reason in REASONS else "",
                         "changed_at": datetime.now(timezone.utc).isoformat()}
    db.flush()
    return row.response_data


def mark_waiting(db, settings, product_id, connection_id, peer, cmid, revision, reason):
    """Only the current automation generation may escalate; never override a human."""
    state = get_state(db, settings, product_id, connection_id, peer)
    if state["mode"] != "auto" or state["revision"] != revision or cmid <= state["floor"]:
        return
    set_state(db, settings, product_id, connection_id, peer, "waiting", cmid=cmid, reason=reason,
              expected=revision)


def queue_page(db, settings, product_id, *, offset=0):
    if type(offset) is not int or not 0 <= offset <= 10000:
        raise ValueError("Некорректная страница")
    rows = list(db.scalars(select(ToolCall).where(ToolCall.product_id == product_id,
        ToolCall.tool_name == "vk_inbox", ToolCall.operation == OP, ToolCall.status.in_(ACTIVE))
        .order_by(ToolCall.updated_at.desc(), ToolCall.id.desc()).offset(offset).limit(26)))
    result = []
    for row in rows[:25]:
        try:
            route = _decode(settings, row)
            channel = connected(db, product_id, UUID(route["connection"]))
            if channel and channel.is_community_token:
                result.append({"connection_id": channel.id, "community": channel.account_name,
                    "peer": route["peer"], "mode": row.status, **(row.response_data or {})})
        except (ValueError, KeyError, TypeError, OSError, InvalidToken):
            continue
    return result, len(rows) > 25


def waiting_count(db, product_id):
    ids = [str(ch.id) for ch in connected_options(db, product_id) if ch.is_community_token]
    if not ids:
        return 0
    return db.scalar(select(func.count(ToolCall.id)).where(
        ToolCall.product_id == product_id, ToolCall.tool_name == "vk_inbox",
        ToolCall.operation == OP, ToolCall.status == "waiting",
        ToolCall.request_data["connection_id"].as_string().in_(ids))) or 0
