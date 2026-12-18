"""VK community OAuth, encrypted credentials and at-most-once approved-post publishing.

Each publication is an owner-approved snapshot and has a durable intent. A
network failure after claiming delivery is ambiguous, never retried blindly.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlencode, urlsplit
from uuid import UUID

import httpx
from cryptography.fernet import InvalidToken
from sqlalchemy import select

from app.comments.contracts import ConnectInput
from app.comments.gateway import CommentGateway
from app.comments.models import CommentChannel
from app.comments.secrets import CommentSecrets
from app.comments.service import CommentService
from app.comments.vk import VKAdapter
from app.content.revisions import source_fingerprint
from app.content.vk_photo_upload import prepared_image, upload_wall_photo, VKPhotoUploadError
from app.models.domain import Artifact, ArtifactStatus, Product, Publication, Task, TaskStatus
from app.services.campaign_lifecycle import closing_campaign_for_material

OAUTH_COOKIE = "sg_vk_publish_oauth"
OAUTH_PATH = "/studio/social/vk/callback"
GROUP_OAUTH_PATH = "/studio/social/vk/group-callback"
GROUP_OAUTH_COOKIE = "sg_vk_group_oauth"
OAUTH_TTL = 600
API_TIMEOUT = 25


def redirect_uri(settings):
    origin = (settings.social_vk_redirect_base or "").rstrip("/")
    value = urlsplit(origin)
    if (value.scheme != "https" or not value.netloc or value.username or value.password
            or value.path or value.query or value.fragment):
        raise ValueError("Администратор должен настроить публичный HTTPS origin VK")
    return origin + OAUTH_PATH


def client_id(settings):
    app_id = str(settings.social_vk_client_id or "").strip()
    if not re.fullmatch(r"[1-9]\d{3,20}", app_id):
        raise ValueError("Не настроено приложение VK ID (SOCIAL_VK_CLIENT_ID)")
    return app_id


def group_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[1-9]\d{0,14}", value):
        raise ValueError("Укажите положительный числовой ID сообщества VK")
    return value


def community_reference(value):
    """Accept the address the owner sees in VK; never fetch user-supplied URLs."""
    if not isinstance(value, str) or not value.strip() or len(value) > 255:
        raise ValueError("Вставьте ссылку на сообщество VK")
    raw = value.strip()
    if raw.casefold().startswith(("vk.com/", "www.vk.com/", "m.vk.com/", "vk.ru/", "www.vk.ru/", "m.vk.ru/")):
        raw = "https://" + raw
    if "://" in raw:
        parts = urlsplit(raw)
        if (parts.scheme != "https" or parts.username or parts.password
                or (parts.hostname or "").lower() not in {
                    "vk.com", "www.vk.com", "m.vk.com",
                    "vk.ru", "www.vk.ru", "m.vk.ru",
                } or parts.port not in (None, 443)):
            raise ValueError("Нужна обычная ссылка на сообщество vk.com или vk.ru")
        raw = parts.path.strip("/")
        if "/" in raw:
            raise ValueError("Вставьте ссылку на страницу сообщества, не на запись")
    match = re.fullmatch(r"(?:club|public|event)([1-9]\d{0,14})", raw, re.IGNORECASE)
    if match:
        return match.group(1)
    if re.fullmatch(r"[1-9]\d{0,14}", raw):
        return raw
    if re.fullmatch(r"(?:club|public|event|id|app)\d+", raw, re.IGNORECASE):
        raise ValueError("Некорректная ссылка на сообщество ВКонтакте")
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9_.]{2,99}", raw):
        return raw
    raise ValueError("Укажите ссылку на сообщество VK, например https://vk.com/my_group")


async def resolve_community(token, reference):
    """Resolve screen names through VK's fixed API host, not by scraping URLs."""
    name_or_id = community_reference(reference)
    adapter = VKAdapter(CommentGateway(), "vk")
    try:
        data = await adapter.call("groups.getById", token, group_ids=name_or_id)
    except ValueError:
        raise ValueError("Не удалось найти сообщество по ссылке. Проверьте ссылку и ключ") from None
    groups = data.get("groups", []) if isinstance(data, dict) else data
    if not isinstance(groups, list) or len(groups) != 1 or not isinstance(groups[0], dict):
        raise ValueError("Сообщество не найдено. Укажите ссылку на саму группу")
    group = groups[0]
    account_id = str(group.get("id") or "")
    group_id(account_id)
    if name_or_id.isdigit() and account_id != name_or_id:
        raise ValueError("Ссылка ведёт на другое сообщество")
    name = str(group.get("name") or "Сообщество VK").strip()[:255]
    return account_id, name


async def resolve_publisher_community(token, reference):
    """Use a numeric VK club/public/event URL without an unnecessary API lookup.

    For screen names, resolve via the VK API. Identity and wall access are
    independently verified by verify_community_key before saving anything.
    """
    name_or_id = community_reference(reference)
    if name_or_id.isdigit():
        return name_or_id, f"Сообщество VK #{name_or_id}"
    return await resolve_community(token, reference)


class VKKeyVerificationError(ValueError):
    """A safe onboarding failure code; never contains a key or VK API payload."""

    def __init__(self, reason: str):
        self.reason = reason
        super().__init__({
            "permissions_unverified": "VK не подтвердил права ключа доступа.",
            "wall_missing": "У ключа VK отсутствует разрешение на работу со стеной.",
            "group_unverified": "VK не подтвердил доступ ключа к указанному сообществу.",
        }[reason])


async def verify_community_key(token, account_id):
    """Verify publishing permission AND community binding without posting.

    Only read-only API requests; do not require a configured Callback API server
    to enable wall publishing. A token for another group must still fail.
    """
    group_id(account_id)
    adapter = VKAdapter(CommentGateway(), "vk")
    try:
        permissions = await adapter.call("groups.getTokenPermissions", token)
        mask = int(permissions.get("mask") or 0) if isinstance(permissions, dict) else 0
    except (ValueError, TypeError):
        raise VKKeyVerificationError("permissions_unverified") from None
    if not mask & 8192:
        raise VKKeyVerificationError("wall_missing")
    try:
        await adapter.prove_group_key_access(account_id, token)
    except ValueError:
        raise VKKeyVerificationError("group_unverified") from None


class VKStore(CommentSecrets):
    """Share the durable encrypted integration key, not an unencrypted token table."""

    def oauth_path(self, channel_id):
        return self.root / (str(UUID(str(channel_id))) + ".vk-oauth")

    def save_oauth(self, channel_id, data):
        with self.locked():
            encrypted = self.cipher().encrypt(json.dumps(data).encode("utf-8"))
            path = self.oauth_path(channel_id)
            temp = Path(str(path) + ".tmp")
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as writer:
                writer.write(encrypted)
                writer.flush()
                os.fsync(writer.fileno())
            os.replace(temp, path)

    def load_oauth(self, channel_id):
        with self.locked():
            try:
                value = self.cipher().decrypt(self.oauth_path(channel_id).read_bytes())
                return json.loads(value)
            except (OSError, InvalidToken, ValueError):
                return {}

    def forget(self, channel_id):
        with self.locked():
            for path in (self.path(channel_id), self.oauth_path(channel_id)):
                path.unlink(missing_ok=True)



def community_oauth_config(settings):
    """Only legacy *community* applications support this flow; VK ID is separate."""
    from app.vk_service import group_app_credentials
    app_id, app_secret = group_app_credentials(settings) or ("", "")
    if (not re.fullmatch(r"[1-9]\d{3,20}", app_id)
            or len(app_secret) < 8 or len(app_secret) > 500
            or any(ord(ch) < 33 for ch in app_secret)):
        raise ValueError("Авторизация сообщества VK не настроена администратором ServGo")
    return app_id, app_secret


def community_oauth_redirect(settings):
    return redirect_uri(settings).removesuffix(OAUTH_PATH) + GROUP_OAUTH_PATH


async def _legacy_oauth_token(settings, *, code=None, service=False):
    """Fixed official endpoint; never log or return the app secret to browsers."""
    app_id, secret = community_oauth_config(settings)
    params = {"client_id": app_id, "client_secret": secret}
    if service:
        params["grant_type"] = "client_credentials"
    else:
        params.update({"code": code, "redirect_uri": community_oauth_redirect(settings)})
    try:
        async with httpx.AsyncClient(timeout=API_TIMEOUT, trust_env=False,
                                     follow_redirects=False) as client:
            # VK's official group SDK uses GET at this endpoint.
            response = await client.get("https://oauth.vk.com/access_token", params=params)
        result = response.json()
        if response.status_code != 200 or not isinstance(result, dict) or result.get("error"):
            raise ValueError("VK не предоставил требуемый доступ к сообществу")
        return result
    except (httpx.HTTPError, ValueError) as exc:
        if isinstance(exc, ValueError) and str(exc).startswith("VK не предоставил"):
            raise
        raise ValueError("VK не завершил авторизацию. Можно подключить ключ сообщества вручную") from None


async def begin_community_oauth(settings, product_id, reference, *, owner_login=None, additional=False):
    """For the owner: link -> official VK community consent -> return to Studio."""
    app_id, _ = community_oauth_config(settings)
    name_or_id = community_reference(reference)
    if name_or_id.isdigit():
        account_id = group_id(name_or_id)
    else:
        # No user ID lookup, password or scraping. Use the platform's own
        # service credential if present, or its independently issued app key.
        from app.vk_service import platform_service_token
        token = platform_service_token(settings)
        if not token:
            result = await _legacy_oauth_token(settings, service=True)
            token = result.get("access_token")
        if not token:
            raise ValueError("Не удалось определить ID сообщества. Используйте ручное подключение")
        account_id, _ = await resolve_community(token, reference)
    state = secrets.token_urlsafe(32)
    payload = {"kind": "group", "state": state, "group_id": account_id,
               "product_id": str(UUID(str(product_id))),
               "owner_login": owner_login, "redirect_uri": community_oauth_redirect(settings),
               "additional": bool(additional),
               "app_fingerprint": hashlib.sha256((app_id + ":" + community_oauth_config(settings)[1]).encode()).hexdigest()}
    store = VKStore(settings.products_root)
    with store.locked():
        cookie = store.cipher().encrypt(json.dumps(payload).encode("utf-8")).decode("ascii")
    # The official SDK accepts group_ids and the requested scope bitmask.
    # VK can deny the legacy flow for newly registered applications.
    query = urlencode({
        "client_id": app_id, "group_ids": account_id,
        "redirect_uri": payload["redirect_uri"], "response_type": "code",
        "scope": 262144 | 8192 | 4096 | 4 | 64, "display": "page", "v": "5.199",
        "state": state,
    })
    return "https://oauth.vk.com/authorize?" + query, cookie


def begin_photo_oauth(settings, channel, *, owner_login, video=False, source_id=None):
    """Classic user Authorization Code Flow; never replace the wall key."""
    if not owner_login:
        raise ValueError("Необходим вход в ServGo")
    app_id, secret = community_oauth_config(settings)
    state = secrets.token_urlsafe(32)
    payload = {"kind": "photo_oauth", "state": state,
               "product_id": str(channel.product_id), "connection_id": str(channel.id),
               "group_id": group_id(channel.account_id), "owner_login": owner_login,
               "redirect_uri": community_oauth_redirect(settings),
               "app_fingerprint": hashlib.sha256((app_id + ":" + secret).encode()).hexdigest()}
    if video:
        payload["video"] = True
        if source_id is not None:
            payload["source_id"] = str(UUID(str(source_id)))
    query = urlencode({"client_id": app_id, "redirect_uri": payload["redirect_uri"],
                       "response_type": "code", "scope": "photos,video,wall,groups",
                       "display": "page", "v": "5.199", "state": state})
    return "https://oauth.vk.com/authorize?" + query, _seal_discovery(settings, payload)


def read_photo_oauth_cookie(settings, cookie, state):
    data = _open_discovery(settings, cookie, "photo_oauth")
    if not isinstance(state, str) or not secrets.compare_digest(data["state"], state):
        raise ValueError("Состояние OAuth не совпало")
    return data


async def finish_photo_oauth(db, settings, payload, code):
    if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9_-]{5,4000}", code):
        raise ValueError("VK не предоставил код авторизации пользователя")
    product_id = UUID(payload["product_id"])
    channel = connected(db, product_id, payload["connection_id"])
    if not channel or channel.account_id != payload["group_id"]:
        raise ValueError("Подключённое сообщество изменилось")
    result = await _legacy_oauth_token(settings, code=code)
    token = result.get("access_token")
    if not isinstance(token, str) or not token or not str(result.get("user_id", "")).isdigit():
        raise ValueError("VK не предоставил пользовательский ключ API")
    lifetime = result.get("expires_in")
    if type(lifetime) is not int or lifetime < 0:
        raise ValueError("VK не подтвердил срок действия ключа")
    deadline = None if lifetime == 0 else expiry(lifetime)
    return await connect_photo_user_key(db, settings, product_id, token,
                                        auth_type="user_oauth", expires_at=deadline,
                                        expected_connection_id=channel.id,
                                        require_video=payload.get("video") is True)


def read_community_oauth_cookie(settings, cookie, state):
    if not cookie or not isinstance(cookie, str) or len(cookie) > 12000:
        raise ValueError("Подключение VK истекло. Попробуйте заново")
    try:
        # Fernet implementations can ignore garbage after base64 padding.
        # Reject non-canonical encodings before verifying the signed cookie.
        if (not re.fullmatch(r"[A-Za-z0-9_-]+={0,2}", cookie)
                or base64.urlsafe_b64encode(base64.urlsafe_b64decode(cookie)).decode("ascii") != cookie):
            raise ValueError("Подключение VK содержит недопустимый токен")
        store = VKStore(settings.products_root)
        with store.locked():
            data = json.loads(store.cipher().decrypt(cookie.encode("ascii"), ttl=OAUTH_TTL))
        if (not isinstance(data, dict) or data.get("kind") != "group"
                or not isinstance(state, str)
                or not secrets.compare_digest(data.get("state", ""), state)
                or data.get("redirect_uri") != community_oauth_redirect(settings)
                or data.get("app_fingerprint") != hashlib.sha256(":".join(community_oauth_config(settings)).encode()).hexdigest()):
            raise ValueError("Недействительная авторизация VK")
        group_id(data["group_id"])
        UUID(data["product_id"])
        return data
    except (InvalidToken, OSError, TypeError, ValueError, KeyError, UnicodeError):
        raise ValueError("Подключение VK истекло или не подтверждено") from None


async def finish_community_oauth(db, settings, payload, code):
    if not isinstance(code, str) or not re.fullmatch(r"[A-Za-z0-9_-]{5,4000}", code):
        raise ValueError("ВКонтакте не предоставил код авторизации")
    group = group_id(payload["group_id"])
    product_id = UUID(payload["product_id"])
    if db.get(Product, product_id) is None:
        raise LookupError("Компания недоступна")
    response = await _legacy_oauth_token(settings, code=code)
    token = response.get("access_token_" + group)
    if not isinstance(token, str) or not token:
        raise ValueError("VK не выдал ключ выбранного сообщества")
    resolved_id, name = await resolve_community(token, group)
    if resolved_id != group:
        raise ValueError("Ключ относится к другому сообществу")
    await verify_community_key(token, group)
    raw_lifetime = response.get("expires_in")
    expires_at = None
    if raw_lifetime not in (None, 0, "0"):
        try:
            lifetime = int(raw_lifetime)
            if lifetime < 300:
                raise ValueError("Слишком короткий срок действия ключа VK")
            expires_at = (datetime.now(timezone.utc) + timedelta(seconds=lifetime)).isoformat()
        except (TypeError, OverflowError):
            raise ValueError("Неверный срок действия ключа VK") from None
    # Provider consent alone does not prove wall.post works. Public rollout
    # remains off until a real (non-mocked) approved post returns post_id.
    return connect_community(db, settings, product_id, group, token,
                             name=name, expires_at=expires_at,
                             auth_type="community_oauth", additional=bool(payload.get("additional")))



def _seal_discovery(settings, payload):
    store = VKStore(settings.products_root)
    with store.locked():
        return store.cipher().encrypt(json.dumps(payload).encode("utf-8")).decode("ascii")


def _open_discovery(settings, value, kind):
    try:
        if (not isinstance(value, str) or len(value) > 12000
                or not re.fullmatch(r"[A-Za-z0-9_-]+={0,2}", value)
                or base64.urlsafe_b64encode(base64.urlsafe_b64decode(value)).decode("ascii") != value):
            raise ValueError("invalid")
        store = VKStore(settings.products_root)
        with store.locked():
            data = json.loads(store.cipher().decrypt(value.encode("ascii"), ttl=OAUTH_TTL))
        app_id, secret = community_oauth_config(settings)
        if kind == "photo_oauth":
            fingerprint = hashlib.sha256((app_id + ":" + secret).encode()).hexdigest()
            expected_redirect = community_oauth_redirect(settings)
        else:
            fingerprint = hashlib.sha256((app_id + ":" + secret + ":" + client_id(settings)).encode()).hexdigest()
            expected_redirect = redirect_uri(settings)
        if (not isinstance(data, dict) or data.get("kind") != kind
                or data.get("redirect_uri") != expected_redirect
                or data.get("app_fingerprint") != fingerprint):
            raise ValueError("invalid")
        UUID(data["product_id"])
        return data
    except (InvalidToken, OSError, TypeError, ValueError, KeyError, UnicodeError):
        raise ValueError("Выбор сообщества VK истёк или не подтверждён") from None


def begin_admin_group_discovery(settings, product_id, *, owner_login=None, additional=False):
    """Authorize a user only to enumerate administrator communities."""
    group_app_id, secret = community_oauth_config(settings)
    app_id = client_id(settings)
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    payload = {"kind": "group_discovery", "state": state, "verifier": verifier,
               "product_id": str(UUID(str(product_id))), "owner_login": owner_login,
               "redirect_uri": redirect_uri(settings), "additional": bool(additional),
               "app_fingerprint": hashlib.sha256((group_app_id + ":" + secret + ":" + app_id).encode()).hexdigest()}
    query = urlencode({"client_id": app_id, "app_id": app_id, "redirect_uri": payload["redirect_uri"],
                       "response_type": "code", "scope": "groups", "state": state,
                       "code_challenge": challenge, "code_challenge_method": "s256"})
    return "https://id.vk.ru/authorize?" + query, _seal_discovery(settings, payload)


def read_admin_group_discovery(settings, cookie, state):
    data = _open_discovery(settings, cookie, "group_discovery")
    if not isinstance(state, str) or not secrets.compare_digest(data.get("state", ""), state):
        raise ValueError("Недействительная авторизация VK")
    return data


async def list_admin_communities(settings, payload, code, device_id, *, adapter=None):
    """Discard the transient VK ID user token after a bounded, paginated read."""
    if (not isinstance(code, str) or not code or len(code) > 4000
            or not re.fullmatch(r"[A-Za-z0-9_-]{10,200}", device_id or "")):
        raise ValueError("ВКонтакте не предоставил код авторизации")
    response = await token_request(settings, params={
        "grant_type": "authorization_code", "client_id": client_id(settings),
        "redirect_uri": redirect_uri(settings), "code_verifier": payload["verifier"],
        "state": payload["state"], "device_id": device_id,
    }, data={"code": code})
    token = response.get("access_token")
    if response.get("state") != payload["state"] or not isinstance(token, str) or not token:
        raise ValueError("VK не предоставил пользовательский доступ к списку сообществ")
    adapter = adapter or VKAdapter(CommentGateway(), "vk")
    groups = {}
    offset = 0
    for _ in range(20):
        try:
            result = await adapter.call("groups.get", token, filter="admin",
                                        extended=1, count=100, offset=offset)
        except ValueError:
            raise ValueError("VK не предоставил список администрируемых сообществ") from None
        if (not isinstance(result, dict) or type(result.get("count")) is not int
                or result["count"] < 0 or not isinstance(result.get("items"), list)
                or len(result["items"]) > 100):
            raise ValueError("VK вернул некорректный список сообществ")
        items = result["items"]
        for item in items:
            if not isinstance(item, dict) or type(item.get("id")) is not int:
                raise ValueError("VK вернул некорректное сообщество")
            gid = group_id(str(item["id"]))
            # The API applies filter=admin; reject explicitly contradictory roles.
            if item.get("is_admin") == 0 or ("admin_level" in item and item["admin_level"] != 3):
                continue
            name = str(item.get("name") or ("Сообщество VK #" + gid))[:255]
            selection = {k: v for k, v in payload.items() if k != "verifier"}
            selection.update(kind="group_selection", group_id=gid)
            groups[gid] = (name, _seal_discovery(settings, selection))
        offset += len(items)
        if offset >= result["count"]:
            return [(gid, name, ticket) for gid, (name, ticket) in groups.items()]
        if not items:
            raise ValueError("VK вернул неполный список сообществ")
    raise ValueError("Слишком много сообществ для автоматического выбора; подключите по ссылке")


def read_admin_group_selection(settings, ticket, product_id, owner_login, *, additional=None):
    data = _open_discovery(settings, ticket, "group_selection")
    if data["product_id"] != str(UUID(str(product_id))) or data.get("owner_login") != owner_login:
        raise ValueError("Выбор сообщества принадлежит другой организации или пользователю")
    if additional is not None and bool(data.get("additional")) != additional:
        raise ValueError("Режим подключения изменился")
    return group_id(data["group_id"])


def begin_oauth(settings, product_id, account_id, *, owner_login=None):
    account_id = community_reference(account_id)
    app_id = client_id(settings)
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    state = secrets.token_urlsafe(32)
    payload = {
        "state": state, "verifier": verifier, "product_id": str(product_id),
        "account_id": account_id, "owner_login": owner_login,
        "redirect_uri": redirect_uri(settings),
    }
    store = VKStore(settings.products_root)
    with store.locked():
        cookie = store.cipher().encrypt(json.dumps(payload).encode()).decode("ascii")
    # These are the VK ID authorization-code + PKCE fields used by the official SDK.
    query = urlencode({
        "client_id": app_id, "app_id": app_id, "redirect_uri": payload["redirect_uri"],
        "response_type": "code", "state": state, "scope": "groups wall",
        "code_challenge": challenge, "code_challenge_method": "s256",
    })
    return "https://id.vk.ru/authorize?" + query, cookie


def read_oauth_cookie(settings, cookie, state):
    if not isinstance(cookie, str) or not cookie:
        raise ValueError("Подключение VK истекло. Начните заново")
    try:
        store = VKStore(settings.products_root)
        with store.locked():
            raw = store.cipher().decrypt(cookie.encode("ascii"), ttl=OAUTH_TTL)
        data = json.loads(raw)
    except (OSError, InvalidToken, UnicodeError, ValueError, TypeError, AttributeError):
        raise ValueError("Подключение VK истекло. Начните заново") from None
    if (not isinstance(data, dict) or not isinstance(state, str)
            or not secrets.compare_digest(data.get("state", ""), state)
            or data.get("redirect_uri") != redirect_uri(settings)):
        raise ValueError("Состояние OAuth не совпало")
    community_reference(data.get("account_id"))
    UUID(data["product_id"])
    if not re.fullmatch(r"[A-Za-z0-9_-]{40,150}", data.get("verifier", "")):
        raise ValueError("Неверный PKCE-параметр")
    return data


async def token_request(settings, *, params, data):
    # Fixed official host; never follow redirects or forward a bearer token.
    try:
        async with httpx.AsyncClient(timeout=API_TIMEOUT, trust_env=False, follow_redirects=False) as client:
            response = await client.post("https://id.vk.ru/oauth2/auth", params=params, data=data)
        result = response.json()
        if response.status_code != 200 or not isinstance(result, dict) or result.get("error"):
            raise ValueError("VK ID отклонил доступ. Проверьте права приложения")
        return result
    except (httpx.HTTPError, ValueError) as exc:
        if isinstance(exc, ValueError) and str(exc).startswith("VK ID отклонил"):
            raise
        raise ValueError("Не удалось связаться с VK ID") from None


def expiry(value):
    try:
        seconds = int(value)
    except (ValueError, TypeError):
        seconds = 3600
    return (datetime.now(timezone.utc) + timedelta(seconds=max(60, min(seconds, 365 * 86400)))).isoformat()


async def finish_oauth(db, settings, payload, state, code, device_id):
    if not code or len(code) > 4000 or not re.fullmatch(r"[A-Za-z0-9_-]{10,200}", device_id or ""):
        raise ValueError("VK ID не вернул действительный код и device_id")
    product_id = UUID(payload["product_id"])
    if db.get(Product, product_id) is None:
        raise LookupError("Компания недоступна")
    result = await token_request(settings, params={
        "grant_type": "authorization_code", "client_id": client_id(settings),
        "redirect_uri": redirect_uri(settings), "code_verifier": payload["verifier"],
        "state": state, "device_id": device_id,
    }, data={"code": code})
    if result.get("state") != state or not result.get("access_token"):
        raise ValueError("VK ID не подтвердил параметры подключения")
    account_id, _ = await resolve_community(result["access_token"], payload["account_id"])
    connection = await CommentService(db, settings).connect(product_id, ConnectInput(
        platform="vk", account_id=account_id, token=result["access_token"]))
    # OAuth success supersedes a limited community key. Revoke local key copies.
    old_ids = []
    for old in db.scalars(select(Artifact).where(Artifact.product_id == product_id,
            Artifact.kind == "vk_publish_connection", Artifact.status == ArtifactStatus.APPROVED)):
        old.status = ArtifactStatus.REJECTED
        old_ids.append(old.id)
    db.commit()
    store = VKStore(settings.products_root)
    for old_id in old_ids:
        store.forget(old_id)
    store.save_oauth(connection.id, {
        "device_id": device_id, "refresh_token": result.get("refresh_token"),
        "expires_at": expiry(result.get("expires_in")),
    })
    return connection


async def active_token(settings, channel):
    store = VKStore(settings.products_root)
    access = store.load_token(channel.id)
    info = store.load_oauth(channel.id)
    if not info.get("expires_at") or not info.get("refresh_token"):
        return access  # A legacy manual token; provider validation is authoritative.
    try:
        end = datetime.fromisoformat(info["expires_at"])
        if end.tzinfo is None:
            end = end.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        end = datetime.min.replace(tzinfo=timezone.utc)
    if end > datetime.now(timezone.utc) + timedelta(minutes=5):
        return access
    state = secrets.token_urlsafe(24)
    result = await token_request(settings, params={
        "grant_type": "refresh_token", "client_id": client_id(settings),
        "redirect_uri": redirect_uri(settings), "state": state,
        "device_id": info["device_id"],
    }, data={"refresh_token": info["refresh_token"]})
    if result.get("state") != state or not result.get("access_token"):
        raise ValueError("VK не обновил доступ. Подключите сообщество заново")
    info["expires_at"] = expiry(result.get("expires_in"))
    info["refresh_token"] = result.get("refresh_token") or info["refresh_token"]
    store.save_token(channel.id, result["access_token"])
    store.save_oauth(channel.id, info)
    return result["access_token"]


def photo_upload_connection(db, product_id, group):
    """An independently verified, encrypted user credential for VK wall photos."""
    for row in db.scalars(select(Artifact).where(
        Artifact.product_id == product_id,
        Artifact.kind == "vk_photo_upload_connection",
        Artifact.status == ArtifactStatus.APPROVED,
    ).order_by(Artifact.created_at.desc())):
        try:
            data = json.loads(row.content)
            if data.get("group_id") == group:
                return row
        except (ValueError, TypeError, AttributeError):
            continue
    return None


async def connect_photo_user_key(db, settings, product_id, token, *, adapter=None,
                                 auth_type="user_api_token", expires_at=None, expected_connection_id=None,
                                 require_video=False):
    """Verify actual USER admin and upload permission without publishing a post.

    Keep this credential separate from the community wall and comment tokens.
    Accept only verified user credentials; manual or server-side OAuth.
    """
    channel = connected(db, product_id, expected_connection_id)
    if channel is None:
        raise ValueError("Сначала подключите сообщество для публикаций")
    if (not isinstance(token, str) or not token or len(token) > 8000
            or any(ord(ch) < 33 for ch in token) or token.startswith("vk2.a.")):
        raise ValueError("Нужен действующий пользовательский ключ VK API, не токен VK ID")
    store = VKStore(settings.products_root)
    if channel.is_community_token and secrets.compare_digest(store.load_token(channel.id), token):
        raise ValueError("Ключ сообщества не может подтверждать пользовательский доступ к фото")
    adapter = adapter or VKAdapter(CommentGateway(), "vk")
    try:
        # The group's token may pass manager() by a community-key fallback.
        # Explicit user-level is_admin prevents treating that as user OAuth.
        found = await adapter.call(
            "groups.getById", token, group_id=channel.account_id,
            fields="is_admin,admin_level",
        )
        groups = found.get("groups", []) if isinstance(found, dict) else found
        if not isinstance(groups, list) or not any(
                isinstance(item, dict)
                and str(item.get("id")) == channel.account_id
                and item.get("is_admin") == 1
                and int(item.get("admin_level") or 0) >= 2
                for item in groups):
            raise ValueError("Not an admin user token")
        from app.content.vk_photo_upload import _upload_destination
        upload = await adapter.call(
            "photos.getWallUploadServer", token, group_id=int(channel.account_id),
        )
        _upload_destination(upload["upload_url"])
    except (ValueError, TypeError, KeyError):
        raise ValueError(
            "VK не подтвердил пользовательские права на группу и загрузку фото. "
            "Нужен действующий ключ вашего VK-приложения с разрешениями photos и wall."
        ) from None

    # Validate the new credential before replacing any existing working grant.
    if require_video:
        from app.vk_wall import require_video_scope
        await require_video_scope(adapter, token)

    product = db.scalar(select(Product).where(
        Product.id == product_id).with_for_update())
    if product is None:
        raise LookupError("Компания не найдена")
    current = connected(db, product_id, channel.id)
    if current is None or current.account_id != channel.account_id:
        raise ValueError("Подключённое сообщество изменилось")
    if db.scalar(select(Publication.id).where(
        Publication.product_id == product_id, Publication.channel == "vk",
        Publication.status == "sending").limit(1)):
        raise ValueError("Дождитесь завершения текущей публикации")
    previous = list(db.scalars(select(Artifact).where(
        Artifact.product_id == product_id,
        Artifact.kind == "vk_photo_upload_connection",
        Artifact.status == ArtifactStatus.APPROVED,
    ).with_for_update()))
    matching = []
    for old in previous:
        try:
            if json.loads(old.content).get("group_id") == channel.account_id:
                matching.append(old)
        except (ValueError, TypeError, AttributeError):
            continue
    previous = matching
    row = Artifact(
        product_id=product_id, kind="vk_photo_upload_connection",
        title="Пользовательский доступ VK к фотографиям",
        status=ArtifactStatus.APPROVED,
        content=json.dumps({"group_id": channel.account_id,
                            "auth_type": auth_type, "expires_at": expires_at}, ensure_ascii=False),
    )
    db.add(row)
    db.flush()
    store.save_token(row.id, token)
    for old in previous:
        old.status = ArtifactStatus.REJECTED
    db.commit()
    for old in previous:
        try:
            store.forget(old.id)
        except OSError:
            # The replacement has committed and this encrypted old grant is
            # logically revoked. Do not report a misleading failed save.
            logging.getLogger(__name__).warning("VK superseded credential cleanup failed")
    return row


def photo_access_state(db, channel):
    if channel is None or not channel.is_community_token:
        return "unverified"
    row = db.get(Artifact, channel.id)
    try:
        data = json.loads(row.content)
        state = data.get("photo_access")
        return state if state in {"community", "user", "consent_required", "unverified"} else "unverified"
    except (ValueError, TypeError, AttributeError):
        return "unverified"


async def assess_photo_access(db, settings, product_id, *, adapter=None, connection_id=None):
    """Prefer existing permissions. Only explicit VK access denial warrants consent."""
    from app.content.vk_photo_upload import _upload_destination
    channel = connected(db, product_id, connection_id)
    if channel is None:
        return "unverified"
    adapter = adapter or VKAdapter(CommentGateway(), "vk")
    async def probe(token):
        reply = await adapter.call("photos.getWallUploadServer", token,
                                   group_id=int(channel.account_id))
        _upload_destination(reply["upload_url"])
    state = "unverified"
    try:
        token = (VKStore(settings.products_root).load_token(channel.id)
                 if channel.is_community_token else await active_token(settings, channel))
        await probe(token)
        state = "community" if channel.is_community_token else "user"
    except (ValueError, OSError, RuntimeError, TypeError, KeyError) as exc:
        if getattr(exc, "vk_code", None) in {7, 15, 27}:
            state = "consent_required"
        if channel.is_community_token:
            # Try previously verified user credentials before asking again.
            record = photo_upload_connection(db, product_id, channel.account_id)
            if record is not None:
                try:
                    info = json.loads(record.content)
                    if info.get("expires_at") and datetime.fromisoformat(info["expires_at"]) <= datetime.now(timezone.utc):
                        state = "consent_required"
                        raise ValueError("Expired")
                    user_token = VKStore(settings.products_root).load_token(record.id)
                    await adapter.manager(channel.account_id, user_token)
                    await probe(user_token)
                    state = "user"
                except (ValueError, OSError, RuntimeError, TypeError, KeyError) as user_exc:
                    if getattr(user_exc, "vk_code", None) in {5, 7, 15, 27} or str(user_exc) == "Expired":
                        state = "consent_required"
                    else:
                        state = "unverified"
    if channel.is_community_token:
        db.scalar(select(Product).where(Product.id == product_id).with_for_update())
        current = connected(db, product_id, channel.id)
        if not current or current.id != channel.id:
            db.rollback()
            return "unverified"
        row = db.scalar(select(Artifact).where(Artifact.id == channel.id).with_for_update())
        row.content = json.dumps({**json.loads(row.content), "photo_access": state})
        db.commit()
    return state


async def photo_token_for_connected_group(db, settings, channel, group, adapter, wall_token):
    """Prefer a separately linked classic user token for photo uploads.

    Community tokens may support wall.post but not photos.getWallUploadServer.
    VK ID (vk2.a) is not a proven replacement for legacy VK API user tokens.
    Only use another credential bound to the SAME tenant and SAME community;
    verify that the user can administer the group. Never send that user token
    to the upload URL; the final wall.post uses the verified uploader.
    """
    if not channel.is_community_token or photo_access_state(db, channel) == "community":
        return wall_token
    independent = photo_upload_connection(db, channel.product_id, group)
    if independent is not None:
        from app.content.vk_photo_upload import VKPhotoUploadError
        try:
            info = json.loads(independent.content)
            if info.get("expires_at") and datetime.fromisoformat(info["expires_at"]) <= datetime.now(timezone.utc):
                raise ValueError("Истёк срок действия ключа")
            user_token = VKStore(settings.products_root).load_token(independent.id)
            await adapter.manager(group, user_token)
            return user_token
        except (ValueError, OSError, RuntimeError):
            raise VKPhotoUploadError(
                "Пользовательский доступ к фотографиям VK устарел. "
                "Переподключите его в настройках сообщества."
            ) from None
    account = db.scalar(select(CommentChannel).where(
        CommentChannel.product_id == channel.product_id,
        CommentChannel.platform == "vk",
        CommentChannel.account_id == group,
        CommentChannel.status == "connected",
    ).limit(1))
    if account is None:
        return wall_token
    try:
        user_token = await active_token(settings, account)
        if (not isinstance(user_token, str) or not user_token
                or user_token.startswith("vk2.a.")
                or secrets.compare_digest(user_token, wall_token)):
            return wall_token
        user_group = await adapter.manager(group, user_token)
        if (not isinstance(user_group, dict)
                or user_group.get("is_admin") != 1
                or int(user_group.get("admin_level") or 0) < 2):
            return wall_token
        return user_token
    except (ValueError, OSError, RuntimeError):
        # Not a compatible verified user token; leave group-key behavior intact.
        return wall_token


async def verify_photo_upload_access(db, settings, product_id, *, adapter=None):
    """Read-only VK photo-upload preflight: no image bytes and no wall.post.

    It verifies only the upload server grant, not the whole VK photo-save
    pipeline, so success must never be labelled as a proven publication.
    """
    from app.content.vk_photo_upload import _upload_destination
    channel = connected(db, product_id)
    if channel is None:
        raise ValueError("Сообщество VK не подключено")
    adapter = adapter or VKAdapter(CommentGateway(), "vk")
    try:
        if channel.is_community_token:
            wall_token = VKStore(settings.products_root).load_token(channel.id)
        else:
            wall_token = await active_token(settings, channel)
            await adapter.manager(channel.account_id, wall_token)
        photo_token = await photo_token_for_connected_group(
            db, settings, channel, channel.account_id, adapter, wall_token,
        )
        reply = await adapter.call(
            "photos.getWallUploadServer", photo_token, group_id=int(channel.account_id),
        )
        if not isinstance(reply, dict):
            raise ValueError("Unexpected VK response")
        _upload_destination(reply["upload_url"])
    except (Exception,) as exc:
        # Never leak API keys, provider response bodies or transient upload URLs.
        raise ValueError(
            "ВКонтакте не подтвердил право загружать фото в это сообщество. "
            "Для публикации с картинкой может понадобиться отдельное "
            "подключение пользователя с правами photos и wall."
        ) from None
    return True


def connected_options(db, product_id):
    """All authorized communities of this company; primary first."""
    rows = db.scalars(select(Artifact).where(
        Artifact.product_id == product_id, Artifact.kind == "vk_publish_connection",
        Artifact.status == ArtifactStatus.APPROVED).order_by(Artifact.created_at.desc()))
    options, seen = [], set()
    for row in rows:
        try:
            details = json.loads(row.content)
            account_id = group_id(details["group_id"])
        except (TypeError, ValueError, KeyError):
            continue
        if account_id in seen:
            continue
        seen.add(account_id)
        options.append(SimpleNamespace(id=row.id, product_id=product_id, account_id=account_id,
            account_name=str(details.get("name") or "Сообщество VK #" + account_id)[:255],
            is_community_token=True, expires_at=details.get("expires_at"),
            auth_type=details.get("auth_type", "community_token"),
            app_fingerprint=details.get("app_fingerprint"), additional=bool(details.get("additional"))))
    options.sort(key=lambda ch: ch.additional)
    if not options:
        account = db.scalar(select(CommentChannel).where(
            CommentChannel.product_id == product_id, CommentChannel.platform == "vk",
            CommentChannel.status == "connected"))
        if account:
            options.append(SimpleNamespace(id=account.id, product_id=product_id,
                account_id=account.account_id, account_name=account.account_name,
                is_community_token=False, additional=False))
    return options


def connected(db, product_id, connection_id=None):
    options = connected_options(db, product_id)
    if connection_id is None:
        return options[0] if options else None
    return next((ch for ch in options if str(ch.id) == str(connection_id)), None)


def connect_community(db, settings, product_id, account_id, token, *,
                      name=None, expires_at=None, auth_type="community_token", additional=False):
    """Owner supplies the official community key; never claim permission before a real post."""
    group_id(account_id)
    if auth_type not in {"community_token", "community_oauth"}:
        raise ValueError("Неизвестный источник ключа сообщества")
    app_fingerprint = None
    if auth_type == "community_oauth":
        from app.vk_service import group_app_credentials, _group_app_fingerprint
        creds = group_app_credentials(settings)
        if creds is None:
            raise ValueError("Настройка VK OAuth изменилась")
        app_fingerprint = _group_app_fingerprint(*creds)
    if not isinstance(token, str) or not token or len(token) > 8000 or any(
            ord(ch) < 32 for ch in token):
        raise ValueError("Неверный ключ доступа сообщества")
    product = db.scalar(select(Product).where(Product.id == product_id).with_for_update())
    if product is None:
        raise LookupError("Компания не найдена")
    running = db.scalar(select(Publication.id).where(
        Publication.product_id == product_id, Publication.channel == "vk",
        Publication.status == "sending").limit(1))
    if running:
        raise ValueError("Нельзя менять ключ во время отправки VK")
    existing = list(db.scalars(select(Artifact).where(
        Artifact.product_id == product_id, Artifact.kind == "vk_publish_connection",
        Artifact.status == ArtifactStatus.APPROVED).with_for_update()))
    replace = []
    primary = not additional or not existing
    for old in existing:
        try:
            old_data = json.loads(old.content)
        except (ValueError, TypeError):
            old_data = {}
        same_group = old_data.get("group_id") == account_id
        if same_group and not old_data.get("additional"):
            primary = True
        if same_group or (not additional and not old_data.get("additional")):
            replace.append(old)
    row = Artifact(product_id=product_id, kind="vk_publish_connection",
        title="Публикации VK: сообщество #" + account_id,
        status=ArtifactStatus.APPROVED,
        content=json.dumps({"group_id": account_id, "auth_type": auth_type,
                            "name": name, "expires_at": expires_at,
                            "app_fingerprint": app_fingerprint, "additional": not primary}))
    db.add(row)
    db.flush()
    VKStore(settings.products_root).save_token(row.id, token)
    retired_groups = set()
    for previous in replace:
        previous.status = ArtifactStatus.REJECTED
        try:
            retired_groups.add(json.loads(previous.content)["group_id"])
        except (ValueError, TypeError, KeyError):
            pass
    retired_media = []
    for old in db.scalars(select(Artifact).where(Artifact.product_id == product_id,
            Artifact.kind == "vk_photo_upload_connection",
            Artifact.status == ArtifactStatus.APPROVED).with_for_update()):
        try:
            old_group = json.loads(old.content).get("group_id")
        except (ValueError, TypeError, AttributeError):
            old_group = None
        if old_group in retired_groups:
            old.status = ArtifactStatus.REJECTED
            retired_media.append(old)
    db.commit()
    for previous in [*replace, *retired_media]:
        VKStore(settings.products_root).forget(previous.id)
    return row


def approved_posts(db, product_id):
    rows = db.scalars(select(Artifact).where(
        Artifact.product_id == product_id, Artifact.kind == "channel_text",
        Artifact.status == ArtifactStatus.APPROVED,
    ).order_by(Artifact.created_at.desc()).limit(150))
    output = []
    for row in rows:
        try:
            body = json.loads(row.content)
        except (TypeError, ValueError):
            continue
        if body.get("channel") == "vk" and isinstance(body.get("body"), str) and body["body"].strip():
            output.append(row)
    return output


def already_scheduled(db, product_id, source_id, group, mode="post"):
    for pub in db.scalars(select(Publication).where(
            Publication.product_id == product_id, Publication.artifact_id == source_id,
            Publication.channel == "vk",
            Publication.status.notin_(["cancelled", "failed_before_send"]))):
        intent = db.scalar(select(Artifact).where(Artifact.product_id == product_id,
            Artifact.kind == "vk_publish_intent", Artifact.title == "VK schedule " + str(pub.id)))
        try:
            if not intent:
                return True
            details = json.loads(intent.content)
            if not details.get("group_id"):
                return True
            if details["group_id"] == group and details.get("media_mode", "post") == mode:
                return True
        except (ValueError, TypeError, AttributeError):
            return True
    return False


def schedule(db, product_id, post_id, when, *, products_root=None, commit=True, connection_id=None):
    if when.tzinfo is None or when.utcoffset() is None:
        raise ValueError("Для публикации укажите часовой пояс")
    now = datetime.now(timezone.utc)
    if not now - timedelta(seconds=10) <= when <= now + timedelta(days=90):
        raise ValueError("Дата публикации должна быть в пределах следующих 90 дней")
    product = db.scalar(select(Product).where(Product.id == product_id).with_for_update())
    if product is None:
        raise LookupError("Компания не найдена")
    channel = connected(db, product_id, connection_id)
    if channel is None:
        raise ValueError("Подключите сообщество VK")
    if channel.is_community_token and channel.expires_at:
        try:
            end = datetime.fromisoformat(channel.expires_at)
            if end.tzinfo is None:
                end = end.replace(tzinfo=timezone.utc)
            if end <= when:
                raise ValueError("Ключ VK истечёт до публикации. Подключите сообщество заново")
        except (TypeError, ValueError) as exc:
            if isinstance(exc, ValueError) and "истечёт" in str(exc):
                raise
            raise ValueError("Срок действия ключа VK неизвестен. Подключите сообщество заново") from None
    # Community keys can publish text to their own wall in live VK API v5.199,
    # even though the published method schema lists 'user' tokens only.
    # Preserve explicit owner approval and mark actual capability only after wall.post.
    post = db.scalar(select(Artifact).where(
        Artifact.product_id == product_id, Artifact.id == post_id,
        Artifact.kind == "channel_text",
    ).with_for_update().execution_options(populate_existing=True))
    if post is None or post.status != ArtifactStatus.APPROVED:
        raise ValueError("Утвердите материал для ВКонтакте")
    try:
        value = json.loads(post.content)
    except (ValueError, TypeError):
        raise ValueError("Некорректный материал") from None
    if value.get("channel") != "vk" or not isinstance(value.get("body"), str):
        raise ValueError("Это не подготовленный пост VK")
    # Freeze the exact critic-approved file and its digest in the immutable
    # publication intent; no text-only fallback if image verification fails.
    image_pair = prepared_image(db, products_root, post)
    image = image_pair[0] if image_pair else None
    image_hash = json.loads(image.content)["sha256"] if image else None
    text = value["body"].strip()
    if not text or len(text) > 15000:
        raise ValueError("Для VK требуется текст длиной до 15000 символов")
    pending = db.scalar(select(Task.id).where(
        Task.product_id == product_id, Task.assigned_agent == "content_editor",
        Task.title == "EDIT: " + str(post.id),
        Task.status.in_([TaskStatus.QUEUED, TaskStatus.RUNNING])))
    if pending or closing_campaign_for_material(db, product_id, post.id):
        raise ValueError("Редактирование или остановка кампании запрещает отправку")
    if already_scheduled(db, product_id, post.id, channel.account_id):
        raise ValueError("Публикация этого материала уже назначена или выполнена")
    pub = Publication(product_id=product_id, artifact_id=post.id, channel="vk",
                      status="scheduled", scheduled_at=when.astimezone(timezone.utc))
    db.add(pub)
    db.flush()
    db.add(Artifact(product_id=product_id, kind="vk_publish_intent",
        title="VK schedule " + str(pub.id), status=ArtifactStatus.APPROVED,
        content=json.dumps({
            "publication_id": str(pub.id), "post_id": str(post.id),
            "source_version": post.version, "source_digest": source_fingerprint(post),
            "channel_id": str(channel.id), "group_id": channel.account_id,
            "text": text, "scheduled_at": pub.scheduled_at.isoformat(),
            "image_artifact_id": str(image.id) if image else None,
            "image_sha256": image_hash,
        }, ensure_ascii=False)))
    if commit:
        db.commit()
    else:
        db.flush()
    return pub


def cancel(db, product_id, publication_id, *, commit=True):
    pub = db.scalar(select(Publication).where(
        Publication.product_id == product_id, Publication.id == publication_id,
        Publication.channel == "vk").with_for_update())
    if pub is None:
        raise LookupError("Публикация не найдена")
    if pub.status != "scheduled":
        raise ValueError("Можно отменить только ещё не отправленный пост")
    pub.status = "cancelled"
    if commit:
        db.commit()
    else:
        db.flush()
    return pub


def _record_publish_issue(db, publication, reason, *, code=None, stage="preflight"):
    # Persist a bounded, safe reason in the same transaction as the outcome.
    data = {"stage": stage, "publication_id": str(publication.id), "reason": reason}
    if code:
        data["code"] = code
    db.add(Artifact(product_id=publication.product_id, kind="vk_publish_issue",
                    title="VK upload " + str(publication.id), status=ArtifactStatus.APPROVED,
                    content=json.dumps(data, ensure_ascii=False)))


async def deliver_once(session_factory, settings, *, sender=None, now=None):
    """Claim, commit, send once; all uncertain outcomes require manual inspection."""
    now = now or datetime.now(timezone.utc)
    with session_factory() as db:
        stale = list(db.scalars(select(Publication).where(
            Publication.channel == "vk", Publication.status == "sending",
            ((Publication.sending_started_at < now - timedelta(minutes=15)) |
             (Publication.sending_started_at.is_(None)))).with_for_update(skip_locked=True)))
        for old in stale:
            old.status = "delivery_unknown"
        if stale:
            db.commit()
        if not settings.content_vk_autopost_enabled:
            return 0
        candidate = db.execute(select(Publication.id, Publication.product_id).where(
            Publication.channel == "vk", Publication.status == "scheduled",
            Publication.scheduled_at <= now
        ).order_by(Publication.scheduled_at, Publication.id).limit(1)).first()
        if candidate is None:
            return 0
        # Same lock order as scheduling, key rotation and disconnection.
        if db.scalar(select(Product).where(Product.id == candidate.product_id)
                     .with_for_update(skip_locked=True)) is None:
            return 0
        pub = db.scalar(select(Publication).where(Publication.id == candidate.id,
            Publication.channel == "vk", Publication.status == "scheduled",
            Publication.scheduled_at <= now).with_for_update(skip_locked=True)
            .execution_options(populate_existing=True))
        if pub is None:
            return 0
        scheduled = pub.scheduled_at
        if scheduled.tzinfo is None:
            # SQLite may drop timezone information; publication times are UTC.
            scheduled = scheduled.replace(tzinfo=timezone.utc)
        if scheduled < now - timedelta(minutes=settings.content_vk_max_lateness_minutes):
            # When publishing is enabled after an outage, old posts must not
            # flood the community. Do not call wall.post, or silently retry.
            pub.status = "failed_before_send"
            _record_publish_issue(db, pub, "Срок отправки прошёл. Подтвердите публикацию заново.", code="late")
            db.commit()
            return 1
        intent = db.scalar(select(Artifact).where(
            Artifact.product_id == pub.product_id, Artifact.kind == "vk_publish_intent",
            Artifact.title == "VK schedule " + str(pub.id)))
        post = db.scalar(select(Artifact).where(
            Artifact.id == pub.artifact_id, Artifact.product_id == pub.product_id))
        try:
            data = json.loads(intent.content) if intent else {}
            channel = connected(db, pub.product_id, data.get("channel_id"))
            if (intent is None or intent.status != ArtifactStatus.APPROVED
                    or data.get("publication_id") != str(pub.id)
                    or post is None
                    or (not data.get("media_mode") and post.status != ArtifactStatus.APPROVED)
                    or channel is None or str(channel.id) != data.get("channel_id")
                    or channel.account_id != data.get("group_id")
                    or str(post.id) != data.get("post_id")
                    or post.version != data.get("source_version")
                    or source_fingerprint(post) != data.get("source_digest")
                    or closing_campaign_for_material(db, pub.product_id, post.id)):
                raise ValueError("Материал или доступ изменились после подтверждения")
            media_mode = data.get("media_mode")
            media_file = None
            image_pair = None
            if media_mode:
                from app.vk_media import validate_intent
                media_file = validate_intent(db, settings, post, data)
            else:
                image_pair = prepared_image(db, settings.products_root, post)
                if (str(image_pair[0].id) if image_pair else None) != data.get("image_artifact_id"):
                    raise ValueError("Согласованное изображение было заменено")
                if (json.loads(image_pair[0].content)["sha256"] if image_pair else None) != data.get("image_sha256"):
                    raise ValueError("Изображение было изменено после согласования")
        except (ValueError, TypeError, KeyError, OSError, LookupError, RuntimeError, AttributeError):
            pub.status = "failed_before_send"
            _record_publish_issue(db, pub, "Материал, файл или подключение изменились после подтверждения.", code="source_changed")
            db.commit()
            return 1
        if channel.is_community_token and channel.expires_at:
            try:
                deadline = datetime.fromisoformat(channel.expires_at)
                if deadline.tzinfo is None:
                    deadline = deadline.replace(tzinfo=timezone.utc)
                if deadline <= now:
                    pub.status = "failed_before_send"
                    _record_publish_issue(db, pub, "Срок действия ключа сообщества VK истёк.", code="community_expired")
                    db.commit()
                    return 1
            except (ValueError, TypeError):
                pub.status = "failed_before_send"
                _record_publish_issue(db, pub, "Срок действия ключа сообщества VK не подтверждён.", code="community_expiry_unknown")
                db.commit()
                return 1
        pub.status = "sending"
        pub.sending_started_at = now
        publication_id = pub.id
        publication_product_id = pub.product_id
        group = channel.account_id
        channel_id = channel.id
        text = data["text"]
        photo_path = image_pair[1] if image_pair else None
        db.commit()
    wall_post_started = False
    native_reference = None
    try:
        if sender is None:
            adapter = VKAdapter(CommentGateway(), "vk")
            with session_factory() as db:
                ch = connected(db, publication_product_id, channel_id)
                if ch is None or ch.id != channel_id or ch.account_id != group:
                    raise ValueError("VK отключён или сменилось сообщество")
                if media_mode == "video":
                    from app.vk_wall import video_publish_token
                    token = await video_publish_token(db, settings, ch, adapter=adapter)
                elif ch.is_community_token:
                    token = VKStore(settings.products_root).load_token(ch.id)
                else:
                    token = await active_token(settings, ch)
            if media_mode != "video" and not ch.is_community_token:
                await adapter.manager(group, token)
            attachment = None
            if media_mode in {"video", "story"}:
                from app.vk_media import upload
                # video.save allocates a remote asset; stories.save publishes.
                # Never retry automatically if any remote mutation is uncertain.
                wall_post_started = True
                native_reference = await upload(adapter, token, group, media_mode, media_file, data)
                post_id = None
            elif media_mode == "image":
                with session_factory() as db:
                    photo_token = await photo_token_for_connected_group(db, settings, ch, group, adapter, token)
                attachment = await upload_wall_photo(adapter, photo_token, group, media_file,
                                                     expected_sha256=data["media_sha256"])
            elif photo_path is not None:
                with session_factory() as db:
                    photo_token = await photo_token_for_connected_group(
                        db, settings, ch, group, adapter, token,
                    )
                attachment = await upload_wall_photo(
                    adapter, photo_token, group, photo_path,
                    expected_sha256=data.get("image_sha256"),
                )
            if native_reference is None:
                options = {"attachments": attachment} if attachment is not None else {}
                publish_token = photo_token if attachment is not None else token
                wall_post_started = True
                response = await adapter.call("wall.post", publish_token, owner_id=-int(group),
                        from_group=1, message=text, guid=str(publication_id), **options)
                post_id = response.get("post_id") if isinstance(response, dict) else None
        else:
            # The injected sender is only used by offline tests. A real image
            # requires the live adapter/upload pipeline, not a fake text sender.
            if photo_path is not None or media_mode in {"video", "story", "image"}:
                raise VKPhotoUploadError("Нельзя отправить медиа без VK-загрузчика")
            wall_post_started = True
            post_id = await sender(group, text, str(publication_id))
        if native_reference is None and (type(post_id) is not int or post_id < 1):
            raise ValueError("VK не подтвердил ID опубликованного поста")
    except Exception as exc:
        with session_factory() as db:
            pub = db.get(Publication, publication_id)
            if pub and pub.status == "sending":
                # No wall.post call means there cannot be a VK post to reconcile.
                # A timed-out wall.post is ambiguous and must never be retried.
                pub.status = "delivery_unknown" if wall_post_started else "failed_before_send"
                if not wall_post_started:
                    from app.vk_wall import VKVideoAccessError
                    reason = (str(exc) if isinstance(exc, (VKVideoAccessError, VKPhotoUploadError))
                              else "Не удалось подготовить материал или подтвердить доступ VK")
                    _record_publish_issue(db, pub, reason,
                        code=exc.code if isinstance(exc, VKVideoAccessError) else "prepare_failed",
                        stage=media_mode or ("photo_upload" if photo_path else "preflight"))
                db.commit()
        return 1
    with session_factory() as db:
        pub = db.get(Publication, publication_id)
        if pub and pub.status == "sending":
            pub.status = "processing" if media_mode == "video" else "published"
            pub.external_reference = native_reference or f"vk:-{group}_{post_id}"
            if media_mode != "video":
                pub.published_at = datetime.now(timezone.utc)
            db.commit()
    if (sender is None and native_reference is None and ch.is_community_token
            and secrets.compare_digest(publish_token, token)
            and getattr(ch, "auth_type", None) == "community_oauth"):
        # Only real VK wall.post success verifies this OAuth app's ability
        # to publish, never an authorization success or injected test sender.
        from app.vk_service import (_group_app_fingerprint, group_app_credentials,
                                    mark_group_app_verified)
        creds = group_app_credentials(settings)
        if creds and ch.app_fingerprint == _group_app_fingerprint(*creds):
            try:
                mark_group_app_verified(settings)
            except (OSError, ValueError):
                pass  # A published post is not rolled back on metadata failure.
    return 1
