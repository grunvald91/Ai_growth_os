"""Native VK wall management scoped to the currently connected company."""
import hashlib
import json
from datetime import datetime, timezone

from sqlalchemy import select

from app.comments.gateway import CommentGateway
from app.comments.vk import VKAdapter
from app.models.domain import Product
from app.social_vk import VKStore, active_token, connected, photo_upload_connection
from app.vk_service import platform_service_token


def _items(response):
    items = response.get("items") if isinstance(response, dict) else response
    if not isinstance(items, list):
        raise ValueError("VK не подтвердил список публикаций")
    return items


def _owned(item, group):
    return (isinstance(item, dict) and item.get("owner_id") == -int(group)
            and type(item.get("id")) is int and item["id"] > 0
            and not item.get("deleted"))


def _editable(item):
    # Do not risk removing attachments, reposts, polls, or rich metadata.
    return (item.get("post_type") == "post" and not item.get("attachments")
            and not item.get("copy_history") and not item.get("geo")
            and not item.get("marked_as_ads")
            and not (item.get("donut") or {}).get("is_donut")
            and not item.get("copyright") and item.get("can_edit") != 0
            and isinstance(item.get("text"), str))


def revision(item):
    fields = ("owner_id", "id", "text", "attachments", "copy_history", "geo",
              "marked_as_ads", "donut", "copyright", "post_type", "edited")
    snapshot = {key: item.get(key) for key in fields}
    return hashlib.sha256(json.dumps(snapshot, sort_keys=True, ensure_ascii=False,
        separators=(",", ":")).encode()).hexdigest()


async def user_wall_token(db, settings, channel, adapter):
    """Reuse an existing compatible user grant; never use a service/group key for edits."""
    if channel.is_community_token:
        row = photo_upload_connection(db, channel.product_id, channel.account_id)
        if row is None:
            raise ValueError("Пользовательский доступ VK ещё не подтверждён")
        info = json.loads(row.content)
        if info.get("expires_at") and datetime.fromisoformat(info["expires_at"]) <= datetime.now(timezone.utc):
            raise ValueError("Срок действия доступа VK истёк")
        token = VKStore(settings.products_root).load_token(row.id)
        if token == VKStore(settings.products_root).load_token(channel.id):
            raise ValueError("Нужен пользовательский доступ VK")
    else:
        token = await active_token(settings, channel)
    if token.startswith("vk2.a."):
        raise ValueError("VK не подтвердил совместимость пользовательского ключа")
    group = await adapter.manager(channel.account_id, token)
    if (not isinstance(group, dict) or group.get("is_admin") != 1
            or int(group.get("admin_level") or 0) < 2):
        raise ValueError("VK не подтвердил права пользователя на сообщество")
    return token



VIDEO_ACCESS_MESSAGES = {
    "video_user_missing": "Для видео подключите пользовательский доступ ВКонтакте.",
    "video_user_expired": "Пользовательский доступ VK истёк или истечёт до отправки видео. Подключите его заново.",
    "video_user_invalid": "Пользовательский ключ VK недоступен или несовместим. Подключите доступ к видео заново.",
    "video_scope_missing": "VK не предоставил разрешение на видеозаписи. Подключите доступ к видео заново.",
    "video_grant_changed": "Подключение VK изменилось во время проверки. Повторите публикацию.",
    "video_access_unverified": "VK не подтвердил права на видео. Проверьте подключение и повторите проверку позже.",
}


class VKVideoAccessError(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(VIDEO_ACCESS_MESSAGES[code])


def require_stored_video_access(db, settings, channel, *, when=None):
    """Reject a known missing/expired/incompatible grant before a queue insert.

    This is a local check, not evidence that VK currently accepts the token.
    Caller scopes channel to the selected company before entering here.
    """
    row = photo_upload_connection(db, channel.product_id, channel.account_id)
    if row is None:
        if not channel.is_community_token:
            return None  # legacy user connection, verified against VK below
        raise VKVideoAccessError("video_user_missing")
    try:
        info = json.loads(row.content)
        deadline = info.get("expires_at")
        if deadline:
            end = datetime.fromisoformat(deadline)
            if end.tzinfo is None or end <= max(datetime.now(timezone.utc), when or datetime.now(timezone.utc)):
                raise VKVideoAccessError("video_user_expired")
        store = VKStore(settings.products_root)
        token = store.load_token(row.id)
        if (not token or token.startswith("vk2.a.")
                or (channel.is_community_token and token == store.load_token(channel.id))):
            raise VKVideoAccessError("video_user_invalid")
    except VKVideoAccessError:
        raise
    except (ValueError, TypeError, OSError, AttributeError, KeyError):
        raise VKVideoAccessError("video_user_invalid") from None
    return row.id


async def require_video_scope(adapter, token):
    """VK API 5.199 account.getAppPermissions returns a user scope bitmask."""
    try:
        rights = await adapter.call("account.getAppPermissions", token)
    except (ValueError, OSError, RuntimeError, TypeError, KeyError, AttributeError):
        raise VKVideoAccessError("video_access_unverified") from None
    if type(rights) is not int or rights < 0:
        raise VKVideoAccessError("video_access_unverified")
    if not rights & 16:
        raise VKVideoAccessError("video_scope_missing")


async def video_publish_token(db, settings, channel, *, adapter=None, when=None):
    """Verify the exact user grant and explicit admin + video permissions.

    Unlike the general wall adapter, this path never falls back to proving
    community-key permissions. An independent grant also works for legacy
    user connections; the old token is not used when a new one is connected.
    """
    grant_id = require_stored_video_access(db, settings, channel, when=when)
    adapter = adapter or VKAdapter(CommentGateway(), "vk")
    try:
        token = (VKStore(settings.products_root).load_token(grant_id) if grant_id
                 else await active_token(settings, channel))
        if not token or token.startswith("vk2.a."):
            raise VKVideoAccessError("video_user_invalid")
        found = await adapter.call("groups.getById", token, group_id=channel.account_id,
                                   fields="is_admin,admin_level")
        groups = found.get("groups", []) if isinstance(found, dict) else found
        if not isinstance(groups, list) or not any(
                isinstance(group, dict) and str(group.get("id")) == channel.account_id
                and group.get("is_admin") == 1 and int(group.get("admin_level") or 0) >= 2
                for group in groups):
            raise VKVideoAccessError("video_user_invalid")
        await require_video_scope(adapter, token)
    except VKVideoAccessError:
        raise
    except (ValueError, OSError, RuntimeError, TypeError, KeyError, AttributeError):
        raise VKVideoAccessError("video_access_unverified") from None
    return token


async def list_wall(db, settings, product_id, *, adapter=None, offset=0):
    channel = connected(db, product_id)
    if not channel:
        raise ValueError("Подключите сообщество VK")
    adapter = adapter or VKAdapter(CommentGateway(), "vk")
    token = platform_service_token(settings)
    can_manage = False
    try:
        user_token = await user_wall_token(db, settings, channel, adapter)
        token = user_token
        can_manage = True
    except (ValueError, TypeError, OSError, RuntimeError):
        pass
    if not token:
        raise ValueError("Чтение стены VK не подтверждено")
    if type(offset) is not int or not 0 <= offset <= 10000:
        raise ValueError("Некорректная страница")
    result = await adapter.call("wall.get", token, domain="club" + channel.account_id,
                                count=20, offset=offset, filter="owner")
    items = _items(result)
    if len(items) > 20 or any(not _owned(item, channel.account_id) for item in items):
        raise ValueError("VK не подтвердил принадлежность публикаций сообществу")
    rows = [{"id": item["id"], "text": str(item.get("text") or "")[:16000],
             "revision": revision(item), "editable": bool(can_manage and _editable(item)),
             "deletable": bool(can_manage and item.get("can_delete") != 0)} for item in items]
    total = result.get("count") if isinstance(result, dict) else None
    return channel, rows, total if type(total) is int and total >= 0 else None


async def change_wall(db, settings, product_id, connection_id, post_id, expected_revision,
                      action, message="", *, adapter=None):
    """No blind retries. Re-read exact post before one explicit mutation."""
    if type(post_id) is not int or post_id <= 0 or action not in {"edit", "delete"}:
        raise ValueError("Некорректная операция VK")
    db.scalar(select(Product).where(Product.id == product_id).with_for_update())
    channel = connected(db, product_id)
    if not channel or str(channel.id) != str(connection_id):
        raise ValueError("Подключение VK изменилось")
    adapter = adapter or VKAdapter(CommentGateway(), "vk")
    token = await user_wall_token(db, settings, channel, adapter)
    owner = -int(channel.account_id)
    items = _items(await adapter.call("wall.getById", token, posts=f"{owner}_{post_id}"))
    if len(items) != 1 or not _owned(items[0], channel.account_id) or items[0]["id"] != post_id:
        raise ValueError("Публикация не принадлежит подключённому сообществу")
    item = items[0]
    if action == "delete" and item.get("can_delete") == 0:
        raise ValueError("VK не разрешил удаление публикации")
    if revision(item) != expected_revision:
        raise ValueError("Публикация изменилась, обновите список")
    if action == "edit" and (not _editable(item) or not message.strip() or len(message) > 16000):
        raise ValueError("Разрешено редактирование только простого текстового поста")
    params = {"owner_id": owner, "post_id": post_id}
    if action == "edit":
        params["message"] = message
    try:
        result = await adapter.call("wall." + action, token, **params)
    except (ValueError, OSError, RuntimeError):
        return "unknown"
    return "confirmed" if type(result) is int and result == 1 else "unknown"
