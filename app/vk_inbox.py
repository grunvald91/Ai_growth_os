"""On-demand VK inbox. Private message bodies stay in VK, not in Growth artifacts."""
from datetime import datetime, timezone

from app.comments.gateway import CommentGateway
from app.comments.vk import VKAdapter
from app.social_vk import VKStore, connected

PAGE_SIZE = 25
MAX_OFFSET = 10000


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
            "out": item.get("out") == 1, "has_attachments": bool(attachments),
            "has_forward": bool(item.get("fwd_messages") or item.get("reply_message"))}


async def _context(db, settings, product_id, connection_id, adapter):
    channel = connected(db, product_id, connection_id)
    if not channel or not channel.is_community_token:
        raise LookupError("Подключённое сообщество не найдено")
    adapter = adapter or VKAdapter(CommentGateway(), "vk")
    token = VKStore(settings.products_root).load_token(channel.id)
    if channel.expires_at:
        end = datetime.fromisoformat(channel.expires_at)
        if end.tzinfo is None or end <= datetime.now(timezone.utc):
            raise ValueError("Срок доступа VK истёк")
    permissions = await adapter.call("groups.getTokenPermissions", token)
    if not isinstance(permissions, dict) or not (int(permissions.get("mask") or 0) & 4096):
        raise ValueError("VK не подтвердил разрешение messages")
    # Existing group-scope proof guards against using a credential for another group.
    await adapter.prove_group_key_access(channel.account_id, token)
    return channel, adapter, token


async def conversations(db, settings, product_id, connection_id, *, offset=0, adapter=None):
    _offset(offset)
    channel, adapter, token = await _context(db, settings, product_id, connection_id, adapter)
    response = await adapter.call("messages.getConversations", token,
                                  group_id=int(channel.account_id), count=PAGE_SIZE,
                                  offset=offset, filter="all")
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
        rows.append(row)
    return channel, rows, total


async def history(db, settings, product_id, connection_id, peer_id, *, offset=0, adapter=None):
    _offset(offset)
    if not _positive(peer_id) or peer_id >= 2_000_000_000:
        raise LookupError("Диалог не найден")
    channel, adapter, token = await _context(db, settings, product_id, connection_id, adapter)
    # A typed peer ID alone never authorizes a conversation lookup.
    result = await adapter.call("messages.getConversationsById", token,
                                group_id=int(channel.account_id), peer_ids=str(peer_id))
    items, _ = _page(result)
    if len(items) != 1 or not isinstance(items[0], dict):
        raise LookupError("Диалог не найден")
    peer = items[0].get("peer")
    if not isinstance(peer, dict) or peer.get("id") != peer_id or peer.get("type") != "user":
        raise LookupError("Диалог не найден")
    result = await adapter.call("messages.getHistory", token, group_id=int(channel.account_id),
                                peer_id=peer_id, count=PAGE_SIZE, offset=offset)
    items, total = _page(result)
    return channel, [_message(item, peer_id) for item in items], total
