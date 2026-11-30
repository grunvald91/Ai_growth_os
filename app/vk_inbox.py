"""On-demand VK inbox. Private message bodies stay in VK, not in Growth artifacts."""
from datetime import datetime, timezone
import asyncio
import hashlib
import json
import secrets
from uuid import UUID, uuid4

from cryptography.fernet import InvalidToken
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from app.models.domain import Product, ToolCall

from app.comments.gateway import CommentGateway
from app.comments.vk import VKAdapter
from app.social_vk import VKStore, connected, connected_options

PAGE_SIZE = 25
MAX_OFFSET = 10000
COMMUNITY_BATCH = 8
COMMUNITY_TIMEOUT = 12


class VKBusy(ValueError):
    pass


def lock_product(db, product_id):
    """Avoid blocking the async event loop on another in-flight remote request."""
    try:
        product = db.scalar(select(Product).where(Product.id == product_id).with_for_update(nowait=True))
    except OperationalError as exc:
        if getattr(exc.orig, "sqlstate", None) == "55P03" or getattr(exc.orig, "pgcode", None) == "55P03":
            db.rollback()
            raise VKBusy("Компания обрабатывает другой запрос. Повторите позже.") from None
        raise
    if product is None:
        raise LookupError("Компания не найдена")
    return product


def _positive(value):
    return type(value) is int and 0 < value < 2**63


def _page(response):
    if (not isinstance(response, dict) or type(response.get("count")) is not int
            or response["count"] < 0 or not isinstance(response.get("items"), list)
            or len(response["items"]) > PAGE_SIZE):
        raise ValueError("VK не подтвердил список")
    return response["items"], response["count"]


def _offset(offset):
    if type(offset) is not int or not 0 <= offset <= MAX_OFFSET:
        raise ValueError("Некорректная страница")


def _message(item, peer_id):
    if not isinstance(item, dict) or item.get("peer_id") != peer_id:
        raise ValueError("VK не подтвердил принадлежность сообщения диалогу")
    if not _positive(item.get("from_id")) and not (
            type(item.get("from_id")) is int and -2**63 < item["from_id"] < 0):
        raise ValueError("Некорректный отправитель")
    if not isinstance(item.get("text", ""), str):
        raise ValueError("Некорректный текст сообщения")
    stamp = item.get("date")
    try:
        date = datetime.fromtimestamp(stamp, timezone.utc).isoformat() if type(stamp) is int else ""
    except (ValueError, OverflowError, OSError):
        date = ""
    attachments = item.get("attachments")
    return {"text": item.get("text", "")[:16000], "date": date,
            "message_id": item.get("id"), "conversation_message_id": item.get("conversation_message_id"),
            "update_time": item.get("update_time"),
            "out": item.get("out") == 1, "has_attachments": bool(attachments),
            "has_forward": bool(item.get("fwd_messages") or item.get("reply_message"))}


def _local_context(db, settings, product_id, connection_id, adapter):
    channel = connected(db, product_id, connection_id)
    if not channel or not channel.is_community_token:
        raise LookupError("Подключённое сообщество не найдено")
    adapter = adapter or VKAdapter(CommentGateway(), "vk")
    token = VKStore(settings.products_root).load_token(channel.id)
    if channel.expires_at:
        end = datetime.fromisoformat(channel.expires_at)
        if end.tzinfo is None or end <= datetime.now(timezone.utc):
            raise ValueError("Срок доступа VK истёк")
    return channel, adapter, token


async def _prove_context(channel, adapter, token):
    permissions = await adapter.call("groups.getTokenPermissions", token)
    if not isinstance(permissions, dict) or not (int(permissions.get("mask") or 0) & 4096):
        raise ValueError("VK не подтвердил разрешение messages")
    # Existing group-scope proof guards against using a credential for another group.
    await adapter.prove_group_key_access(channel.account_id, token)
    return channel, adapter, token


async def _context(db, settings, product_id, connection_id, adapter):
    return await _prove_context(*_local_context(db, settings, product_id, connection_id, adapter))


async def conversations(db, settings, product_id, connection_id, *, offset=0, adapter=None,
                        unread_only=False):
    _offset(offset)
    channel, adapter, token = await _context(db, settings, product_id, connection_id, adapter)
    return await _conversations(channel, adapter, token, offset=offset, unread_only=unread_only)


async def _conversations(channel, adapter, token, *, offset=0, unread_only=False):
    response = await adapter.call("messages.getConversations", token,
                                  group_id=int(channel.account_id), count=PAGE_SIZE,
                                  offset=offset, filter="unread" if unread_only else "all")
    items, total = _page(response)
    rows = []
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("Некорректный диалог")
        conversation = item.get("conversation")
        peer = conversation.get("peer") if isinstance(conversation, dict) else None
        if not isinstance(peer, dict):
            raise ValueError("Некорректный диалог")
        # First release supports individual customer conversations only.
        if peer.get("type") != "user":
            continue
        peer_id = peer.get("id")
        if not _positive(peer_id) or peer_id >= 2_000_000_000:
            raise ValueError("Некорректный пользователь VK")
        last = item.get("last_message")
        if last is None:
            continue
        row = _message(last, peer_id)
        row["peer_id"] = peer_id
        unread = conversation.get("unread_count", 0)
        row["unread"] = unread if type(unread) is int and unread >= 0 else 0
        if not unread_only or row["unread"]:
            rows.append(row)
    return channel, rows, total


def community_batch(db, product_id, group_offset):
    _offset(group_offset)
    if group_offset % COMMUNITY_BATCH:
        raise ValueError("Некорректная группа страниц")
    options = [ch for ch in connected_options(db, product_id) if ch.is_community_token]
    if group_offset and group_offset >= len(options):
        raise ValueError("Страница сообществ недоступна")
    return options[group_offset:group_offset + COMMUNITY_BATCH], len(options)


async def combined_inbox(db, settings, product_id, *, group_offset=0, unread_only=False,
                         adapter_factory=None):
    """Bounded overview, not a claim of exhaustive globally paginated history.

    Resolve every tenant connection locally before concurrent provider calls.
    No shared SQLAlchemy session is used by concurrent tasks.
    """
    channels, total_groups = community_batch(db, product_id, group_offset)
    prepared = []
    failures = []
    for channel in channels:
        try:
            adapter = adapter_factory(channel) if adapter_factory else None
            prepared.append(_local_context(db, settings, product_id, channel.id, adapter))
        except (ValueError, LookupError, OSError, RuntimeError, TypeError, KeyError):
            failures.append(channel)
    async def read(context):
        channel, adapter, token = context
        try:
            async def load():
                await _prove_context(channel, adapter, token)
                return await _conversations(channel, adapter, token, unread_only=unread_only)
            return channel, await asyncio.wait_for(load(), timeout=COMMUNITY_TIMEOUT)
        except (ValueError, LookupError, OSError, RuntimeError, TypeError, KeyError, TimeoutError):
            return channel, None
    results = await asyncio.gather(*(read(context) for context in prepared))
    rows, coverage = [], []
    for channel, result in results:
        if result is None:
            failures.append(channel)
            continue
        _, items, total = result
        coverage.append((channel, total))
        rows.extend({**item, "connection_id": channel.id, "group_id": channel.account_id,
                     "community_name": channel.account_name} for item in items)
    # Do not merge equal peer IDs from different communities.
    rows.sort(key=lambda row: (row["date"], str(row["connection_id"]), row["peer_id"]), reverse=True)
    return rows, coverage, failures, total_groups


async def _conversation(channel, adapter, token, peer_id):
    if not _positive(peer_id) or peer_id >= 2_000_000_000:
        raise LookupError("Диалог не найден")
    # A typed peer ID alone never authorizes a conversation lookup.
    result = await adapter.call("messages.getConversationsById", token,
                                group_id=int(channel.account_id), peer_ids=str(peer_id))
    items, _ = _page(result)
    if len(items) != 1 or not isinstance(items[0], dict):
        raise LookupError("Диалог не найден")
    peer = items[0].get("peer")
    if not isinstance(peer, dict) or peer.get("id") != peer_id or peer.get("type") != "user":
        raise LookupError("Диалог не найден")
    return items[0]


async def history(db, settings, product_id, connection_id, peer_id, *, offset=0, adapter=None):
    _offset(offset)
    channel, adapter, token = await _context(db, settings, product_id, connection_id, adapter)
    await _conversation(channel, adapter, token, peer_id)
    result = await adapter.call("messages.getHistory", token, group_id=int(channel.account_id),
                                peer_id=peer_id, count=PAGE_SIZE, offset=offset)
    items, total = _page(result)
    return channel, [_message(item, peer_id) for item in items], total


def history_revision(rows):
    """Digest of the observed recent history, kept only in encrypted browser tickets."""
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


REPLY_TTL = 900
MAX_REPLY = 4000


def reply_ticket(settings, product_id, connection_id, peer_id, login, *, kind="vk_reply", revision=None, booking_receipt=None):
    if not login or not _positive(peer_id) or peer_id >= 2_000_000_000:
        raise ValueError("Ответ недоступен")
    payload = {"kind": kind, "product": str(product_id), "connection": str(connection_id),
               "peer": peer_id, "login": login, "id": str(uuid4()), "revision": revision,
               "random_id": secrets.randbelow(2**31 - 1) + 1, "booking_receipt": booking_receipt}
    store = VKStore(settings.products_root)
    with store.locked():
        return store.cipher().encrypt(json.dumps(payload).encode()).decode()


def _read_ticket(settings, ticket, product_id, connection_id, peer_id, login, *, kind="vk_reply", with_receipt=False):
    if not isinstance(ticket, str) or not 0 < len(ticket) <= 4096 or not login:
        raise ValueError("Подтверждение ответа недействительно")
    store = VKStore(settings.products_root)
    try:
        with store.locked():
            value = json.loads(store.cipher().decrypt(ticket.encode(), ttl=REPLY_TTL))
        if (value["kind"], value["product"], value["connection"], value["peer"], value["login"]) != (
                kind, str(product_id), str(connection_id), peer_id, login):
            raise ValueError("Подтверждение относится к другому диалогу")
        if type(value["random_id"]) is not int or not 0 < value["random_id"] < 2**31:
            raise ValueError("Некорректное подтверждение")
        revision = value.get("revision")
        if revision is not None and (not isinstance(revision, str) or len(revision) != 64):
            raise ValueError("Некорректная версия диалога")
        result = (UUID(value["id"]), value["random_id"], revision)
        return (*result, value.get("booking_receipt")) if with_receipt else result
    except (InvalidToken, ValueError, TypeError, KeyError, AttributeError):
        raise ValueError("Подтверждение ответа недействительно или устарело") from None


async def send_reply(db, settings, product_id, connection_id, peer_id, login, ticket, message, *, adapter=None, kind="vk_reply"):
    """One explicit owner action, one remote attempt; never save private message text."""
    if not isinstance(message, str) or not message.strip() or len(message) > MAX_REPLY:
        raise ValueError("Введите текст ответа до 4000 символов")
    call_id, random_id, revision, receipt = _read_ticket(settings, ticket, product_id, connection_id, peer_id, login, kind=kind, with_receipt=True)
    from app.vk_booking_status import OFFER_KIND, OFFER_OPERATION, seal_route
    reviewed = kind in {"vk_reviewed_reply", OFFER_KIND}
    operation = OFFER_OPERATION if kind == OFFER_KIND else "reply"
    if reviewed and not isinstance(receipt, dict):
        raise ValueError("Сформируйте актуальный черновик заново")
    routing = None
    if kind == OFFER_KIND:
        offer = receipt.get("offer")
        if not isinstance(offer, dict) or offer.get("url") not in message.split():
            raise ValueError("Сохраните исходную ссылку предложения отдельной строкой")
        routing = seal_route(settings, product_id, connection_id, peer_id, login, offer)
    lock_product(db, product_id)
    existing = db.get(ToolCall, call_id)
    if existing:
        if existing.product_id != product_id or existing.tool_name != "vk_inbox" or existing.operation != operation:
            raise ValueError("Недействительное подтверждение")
        return {"executed": "sent", "tracking_done": "sent", "rejected": "rejected"}.get(existing.status, "unknown")
    channel, adapter, token = await _context(db, settings, product_id, connection_id, adapter)
    conversation = await _conversation(channel, adapter, token, peer_id)
    if not isinstance(conversation.get("can_write"), dict) or conversation["can_write"].get("allowed") is not True:
        raise ValueError("VK не подтвердил возможность ответа клиенту")
    # A human response takes ownership when automation is enabled. Persist
    # this fence together with the send claim, before any remote mutation.
    from app.vk_handoff import get_state, set_state
    from app.vk_auto_faq import policy
    handoff = get_state(db, settings, product_id, connection_id, peer_id)
    if handoff["mode"] != "manual" and (policy(settings, channel).get("enabled") or handoff["mode"] == "waiting"):
        set_state(db, settings, product_id, connection_id, peer_id, "manual", reason="manual_takeover", expected=handoff["revision"])
    handoff_revision = get_state(db, settings, product_id, connection_id, peer_id)["revision"]
    # Reserve before remote mutation. Crash/timeout must not resend this ticket.
    # Store only operational metadata, no text, token or client VK ID.
    row = ToolCall(id=call_id, product_id=product_id, tool_name="vk_inbox",
                   operation=operation, status="sending",
                   request_data={"connection_id": str(connection_id), **({"route": routing} if routing else {})})
    db.add(row)
    db.commit()
    attempted = False
    try:
        # Recheck under the same company lock used by disconnection and rotation.
        lock_product(db, product_id)
        if get_state(db, settings, product_id, connection_id, peer_id)["revision"] != handoff_revision:
            raise ValueError("Режим обслуживания изменился; откройте диалог заново")
        channel, adapter, token = await _context(db, settings, product_id, connection_id, adapter)
        conversation = await _conversation(channel, adapter, token, peer_id)
        if not isinstance(conversation.get("can_write"), dict) or conversation["can_write"].get("allowed") is not True:
            raise ValueError("VK больше не разрешает ответ")
        if revision is not None:
            response = await adapter.call("messages.getHistory", token, group_id=int(channel.account_id),
                                          peer_id=peer_id, count=PAGE_SIZE, offset=0)
            items, _ = _page(response)
            if history_revision([_message(item, peer_id) for item in items]) != revision:
                raise ValueError("Переписка изменилась; откройте диалог заново")
        if reviewed:
            from app.vk_booking_context import verify_booking_receipt
            await verify_booking_receipt(db, settings, product_id, login, receipt)
        attempted = True
        result = await adapter.call("messages.send", token, group_id=int(channel.account_id),
                                    peer_id=peer_id, random_id=random_id, message=message.strip())
        if not _positive(result):
            raise ValueError("VK не подтвердил отправку")
        row.status = "executed"
        row.executed_at = datetime.now(timezone.utc)
        db.commit()
        return "sent"
    except Exception:
        # Only a positive acknowledgement is proof of sending. Do not retry blindly.
        db.rollback()
        row = db.get(ToolCall, call_id)
        if row and row.status != "executed":
            row.status = "delivery_unknown" if attempted else "rejected"
            db.commit()
        return "unknown" if attempted else "rejected"
