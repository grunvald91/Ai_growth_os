"""VK Callback API: register only our own endpoint; reuse native comment intake.

The webhook is a wake-up signal, not a second comment importer. It never
publishes, invokes an LLM or trusts the event text as business data.
"""
from datetime import datetime, timezone
import hmac
import secrets

from sqlalchemy import select

from app.comments.gateway import CommentGateway
from app.comments.service import CommentService
from app.comments.vk import VKAdapter
from app.models.domain import Artifact, ArtifactStatus
from app.social_vk import VKStore, connected, group_id, redirect_uri, OAUTH_PATH

EVENT = "wall_reply_new"
MESSAGE_EVENT = "message_new"


def callback_url(settings, product_id, connection_id):
    origin = redirect_uri(settings).removesuffix(OAUTH_PATH)
    return f"{origin}/api/integrations/vk/callback/{product_id}/{connection_id}"


def callback_state(settings, channel):
    # Publisher artifacts have no user refresh credentials. Keep webhook
    # metadata inside their existing encrypted store, removed by forget().
    return VKStore(settings.products_root).load_oauth(channel.id).get("callback") or {}


def _save(settings, channel, data):
    store = VKStore(settings.products_root)
    info = store.load_oauth(channel.id)
    info["callback"] = data
    store.save_oauth(channel.id, info)


def _servers(result):
    if not isinstance(result, dict) or not isinstance(result.get("items"), list):
        raise ValueError("VK не подтвердил список Callback-серверов")
    return result["items"]


async def setup_callback(db, settings, product_id, *, adapter=None, connection_id=None):
    """Serialize registration per business; never change third-party servers."""
    from app.vk_inbox import lock_product
    lock_product(db, product_id)
    channel = connected(db, product_id, connection_id)
    if not channel or not channel.is_community_token:
        raise ValueError("Необходим ключ сообщества VK")
    group = group_id(channel.account_id)
    adapter = adapter or VKAdapter(CommentGateway(), "vk")
    token = VKStore(settings.products_root).load_token(channel.id)
    perms = await adapter.call("groups.getTokenPermissions", token)
    if not isinstance(perms, dict) or not (int(perms.get("mask") or 0) & 262144):
        raise ValueError("VK не подтвердил разрешение manage")
    messages = bool(int(perms.get("mask") or 0) & 4096)
    await adapter.prove_group_key_access(group, token)
    url = callback_url(settings, product_id, channel.id)
    current = callback_state(settings, channel)
    servers = _servers(await adapter.call("groups.getCallbackServers", token, group_id=group))
    # Reauthorization creates a new publisher artifact and endpoint. Delete
    # only exact URLs of rejected publisher artifacts of this same company
    # and community, never a server identified merely by the title ServGo.
    import json
    stale_urls = set()
    for old in db.scalars(select(Artifact).where(
            Artifact.product_id == product_id, Artifact.kind == "vk_publish_connection",
            Artifact.status == ArtifactStatus.REJECTED)):
        try:
            if json.loads(old.content).get("group_id") == group:
                stale_urls.add(callback_url(settings, product_id, old.id))
        except (ValueError, TypeError, AttributeError):
            continue
    for server in servers:
        if (isinstance(server, dict) and server.get("url") in stale_urls
                and type(server.get("id")) is int and server["id"] > 0):
            removed = await adapter.call("groups.deleteCallbackServer", token,
                                         group_id=group, server_id=server["id"])
            if type(removed) is not int or removed != 1:
                raise ValueError("VK не подтвердил удаление старого сервера ServGo")
    matches = [s for s in servers if isinstance(s, dict) and s.get("url") == url]
    if len(matches) > 1 or (matches and not current.get("secret")):
        raise ValueError("Найдена неоднозначная настройка Callback API")
    confirmation = await adapter.call("groups.getCallbackConfirmationCode", token, group_id=group)
    code = confirmation.get("code") if isinstance(confirmation, dict) else None
    if not isinstance(code, str) or not code or len(code) > 256:
        raise ValueError("VK не предоставил код подтверждения")
    secret = current.get("secret") or secrets.token_urlsafe(32)
    pending = {"secret": secret, "confirmation": code, "group_id": group,
               "url": url, "ready": False, "messages_ready": False,
               "message_revision": current.get("message_revision", ""),
               "last_message_event": current.get("last_message_event", ""),
               "recent_message_events": current.get("recent_message_events", [])}
    # Confirmation may arrive while addCallbackServer is in flight.
    # The existing publisher row is already committed; no new DB row needed.
    _save(settings, channel, pending)
    if matches:
        server_id = matches[0].get("id")
        if type(server_id) is not int or server_id <= 0:
            raise ValueError("VK не подтвердил идентификатор Callback-сервера")
        if (matches[0].get("status") != "ok"
                or matches[0].get("secret_key") != secret):
            edited = await adapter.call("groups.editCallbackServer", token,
                                        group_id=group, server_id=server_id,
                                        url=url, title="ServGo", secret_key=secret)
            if type(edited) is not int or edited != 1:
                raise ValueError("VK не подтвердил повторную настройку сервера")
    else:
        created = await adapter.call("groups.addCallbackServer", token, group_id=group,
                                     url=url, title="ServGo", secret_key=secret)
        server_id = created.get("server_id") if isinstance(created, dict) else None
    if type(server_id) is not int or server_id <= 0:
        raise ValueError("VK не подтвердил идентификатор Callback-сервера")
    pending["server_id"] = server_id
    _save(settings, channel, pending)
    event_flags = {"wall_reply_new": 1}
    if messages:
        event_flags[MESSAGE_EVENT] = 1
    result = await adapter.call("groups.setCallbackSettings", token, group_id=group,
                                server_id=server_id, api_version="5.199", **event_flags)
    if type(result) is not int or result != 1:
        raise ValueError("VK не подтвердил настройку событий")
    actual = await adapter.call("groups.getCallbackSettings", token,
                                group_id=group, server_id=server_id)
    events = actual.get("events") if isinstance(actual, dict) else None
    if not isinstance(events, dict) or events.get(EVENT) != 1:
        raise ValueError("VK не подтвердил подписку на новые комментарии")
    verified = _servers(await adapter.call("groups.getCallbackServers", token, group_id=group))
    if not any(isinstance(s, dict) and s.get("id") == server_id
               and s.get("url") == url and s.get("status") == "ok"
               and s.get("secret_key") == secret for s in verified):
        raise ValueError("VK не подтвердил доступность Callback-сервера")
    pending["ready"] = True
    pending["messages_ready"] = messages and events.get(MESSAGE_EVENT) == 1
    if pending["messages_ready"]:
        # Refresh after registration: events received while pending may not have been recorded.
        pending["message_revision"] = secrets.token_hex(16)
    _save(settings, channel, pending)
    db.commit()
    return True


async def delete_owned_callback(settings, product_id, channel, token, *, adapter=None):
    """Remote cleanup after local disconnect; require exact endpoint ownership."""
    if not channel.is_community_token:
        return True
    adapter = adapter or VKAdapter(CommentGateway(), "vk")
    group = group_id(channel.account_id)
    url = callback_url(settings, product_id, channel.id)
    await adapter.prove_group_key_access(group, token)
    servers = _servers(await adapter.call("groups.getCallbackServers", token, group_id=group))
    matches = [s for s in servers if isinstance(s, dict) and s.get("url") == url]
    if len(matches) > 1:
        raise ValueError("Неоднозначный сервер Callback API")
    if matches:
        server_id = matches[0].get("id")
        if type(server_id) is not int or server_id <= 0:
            raise ValueError("Некорректный ID сервера")
        result = await adapter.call("groups.deleteCallbackServer", token,
                                    group_id=group, server_id=server_id)
        if type(result) is not int or result != 1:
            raise ValueError("VK не подтвердил удаление сервера")
    return True


def verified_event(db, settings, product_id, connection_id, payload):
    """Return the exact confirmation or 'ok'; unknown/foreign events fail closed."""
    channel = connected(db, product_id, connection_id)
    if not channel or not channel.is_community_token:
        raise LookupError("Unknown VK connection")
    state = callback_state(settings, channel)
    if (not isinstance(payload, dict) or str(payload.get("group_id")) != channel.account_id
            or state.get("group_id") != channel.account_id):
        raise ValueError("Invalid VK group")
    secret = payload.get("secret")
    expected = state.get("secret")
    if (not isinstance(secret, str) or not isinstance(expected, str) or not expected
            or not hmac.compare_digest(secret.encode(), expected.encode())):
        raise ValueError("Invalid VK secret")
    if payload.get("type") == "confirmation":
        code = state.get("confirmation")
        if not isinstance(code, str) or not code:
            raise ValueError("Missing VK confirmation")
        return code
    event = payload.get("type")
    if event not in (EVENT, MESSAGE_EVENT):
        return "ok"
    # Lock in the same order as CommentService.sync and Instagram webhook.
    from app.vk_inbox import lock_product
    lock_product(db, product_id)
    current = connected(db, product_id, connection_id)
    if not current:
        raise LookupError("Unknown VK connection")
    # Re-read state after obtaining the lock: setup or rotation may have changed it.
    state = callback_state(settings, current)
    expected = state.get("secret")
    if not isinstance(expected, str) or not hmac.compare_digest(secret.encode(), expected.encode()):
        raise ValueError("Invalid VK secret")
    if event == MESSAGE_EVENT:
        if not state.get("messages_ready"):
            return "ok"
        # Bounded deduplication avoids extra refreshes on VK callback retries.
        event_id = payload.get("event_id")
        recent = state.get("recent_message_events") or []
        if isinstance(event_id, str) and 0 < len(event_id) <= 128:
            import hashlib
            key = hashlib.sha256(event_id.encode()).hexdigest()
            if key in recent:
                db.commit()
                return "ok"
            recent = [*recent[-63:], key]
        # Commit the durable queue before recording deduplication in the file.
        # If the file write fails, a retry sees the deterministic queue ID.
        from app.vk_auto_faq import enqueue
        enqueue(db, settings, product_id, current, payload)
        db.commit()
        lock_product(db, product_id)
        current = connected(db, product_id, connection_id)
        if not current:
            raise LookupError("Unknown VK connection")
        state = callback_state(settings, current)
        if state.get("secret") != secret or not state.get("messages_ready"):
            return "ok"
        recent = state.get("recent_message_events") or []
        if isinstance(event_id, str) and 0 < len(event_id) <= 128:
            if key in recent:
                return "ok"
            recent = [*recent[-63:], key]
        state = {**state, "message_revision": secrets.token_hex(16),
                 "last_message_event": datetime.now(timezone.utc).isoformat(),
                 "recent_message_events": recent}
        _save(settings, current, state)
        db.commit()
        return "ok"
    if not state.get("ready"):
        return "ok"
    service = CommentService(db, settings)
    target = service.channel(product_id, "vk", lock=True)
    config, _ = service.config(product_id)
    if (target and target.status == "connected" and target.account_id == channel.account_id
            and config.enabled and config.auto_import):
        cursor = dict(target.cursor or {})
        poll = dict(cursor.get("_poll") or {})
        # Only advance a scheduled poll, never send a reply from this endpoint.
        poll.pop("next_at", None)
        cursor["_poll"] = poll
        cursor["_vk_callback"] = {"last_received_at": datetime.now(timezone.utc).isoformat()}
        target.cursor = cursor
        db.commit()
    return "ok"


def combined_message_state(db, settings, product_id, group_offset=0):
    """Only connection-scoped readiness and opaque revision, no customer data."""
    import hashlib
    import json
    from app.vk_inbox import community_batch
    channels, _ = community_batch(db, product_id, group_offset)
    snapshot = []
    ready = 0
    for channel in channels:
        state = callback_state(settings, channel)
        active = bool(state.get("messages_ready"))
        ready += int(active)
        snapshot.append((str(channel.id), active, state.get("message_revision", "")))
    revision = hashlib.sha256(json.dumps(snapshot, separators=(",", ":")).encode()).hexdigest()
    return {"ready": bool(ready), "revision": revision, "ready_count": ready, "total": len(channels)}
