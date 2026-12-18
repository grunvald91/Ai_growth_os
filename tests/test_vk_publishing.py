"""VK OAuth and approved-post publisher regression tests (no live provider calls)."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json

import pytest
from sqlalchemy import select

from app.comments.models import CommentChannel
from app.core.config import Settings
from app.models.domain import Artifact, Product, Publication
from app.social_vk import (
    VKStore, begin_oauth, read_oauth_cookie, approved_posts,
    cancel, schedule, deliver_once, redirect_uri, connect_community, connected,
    community_reference, resolve_community, resolve_publisher_community, verify_community_key,
    begin_community_oauth, read_community_oauth_cookie, finish_community_oauth,
    community_oauth_config, community_oauth_redirect,
)


@contextmanager
def sessions(db):
    yield db


def business_and_post(db, *, slug="vk-test", approved=True):
    product = Product(name="Студия", slug=slug)
    db.add(product)
    db.flush()
    post = Artifact(product_id=product.id, kind="channel_text",
                    title="Тестовый пост", status="approved" if approved else "draft",
                    content=json.dumps({"channel": "vk", "body": "Проверка интеграции ServGo"}))
    db.add(post)
    db.commit()
    return product, post


def attach_vk(db, product_id, account_id="123456"):
    row = CommentChannel(product_id=product_id, platform="vk", account_id=account_id,
                         account_name="Наше сообщество", status="connected")
    db.add(row)
    db.commit()
    return row


def test_vk_oauth_pkce_and_company_binding(tmp_path):
    settings = Settings(products_root=tmp_path, social_vk_client_id="12345678")
    url, cookie = begin_oauth(settings, "3ecb2135-1077-428e-9a65-ea1d895a8432", "123456")
    assert url.startswith("https://id.vk.ru/authorize?")
    assert "code_challenge_method=s256" in url
    from urllib.parse import urlsplit, parse_qs
    params = parse_qs(urlsplit(url).query)
    assert params["app_id"] == ["12345678"]
    assert params["client_id"] == ["12345678"]
    assert "scope=groups+wall" in url
    assert "code_verifier" not in url
    assert redirect_uri(settings) == "https://servgo.ru/studio/social/vk/callback"
    from urllib.parse import urlsplit, parse_qs
    state = parse_qs(urlsplit(url).query)["state"][0]
    result = read_oauth_cookie(settings, cookie, state)
    assert result["account_id"] == "123456"
    assert result["product_id"] == "3ecb2135-1077-428e-9a65-ea1d895a8432"
    with pytest.raises(ValueError):
        read_oauth_cookie(settings, cookie, "malicious-state")
    with pytest.raises(ValueError):
        read_oauth_cookie(settings, cookie[:-8] + "tampered", state)
    assert "123456" not in cookie

    vanity_url, vanity_cookie = begin_oauth(settings, "3ecb2135-1077-428e-9a65-ea1d895a8432",
                                          "https://vk.com/my_studio")
    vanity_state = parse_qs(urlsplit(vanity_url).query)["state"][0]
    assert read_oauth_cookie(settings, vanity_cookie, vanity_state)["account_id"] == "my_studio"


def test_vk_oauth_rejects_bad_group_or_missing_app(tmp_path):
    settings = Settings(products_root=tmp_path, social_vk_client_id="12345678")
    for value in ("-1234", "id12", "0", "not-a-url", "a!"):
        with pytest.raises(ValueError):
            begin_oauth(settings, "3ecb2135-1077-428e-9a65-ea1d895a8432", value)
    with pytest.raises(ValueError):
        begin_oauth(Settings(products_root=tmp_path, social_vk_client_id=None),
                    "3ecb2135-1077-428e-9a65-ea1d895a8432", "123456")


def test_vk_approval_and_company_guards(db):
    company, post = business_and_post(db)
    other = Product(name="Чужая", slug="other-vk")
    db.add(other)
    db.commit()
    ch = attach_vk(db, company.id)
    assert approved_posts(db, company.id) == [post]
    when = datetime.now(timezone.utc) + timedelta(minutes=30)
    with pytest.raises(ValueError):
        schedule(db, other.id, post.id, when)
    publication = schedule(db, company.id, post.id, when)
    assert publication.channel == "vk" and publication.status == "scheduled"
    assert publication.product_id == company.id
    assert db.scalar(select(Artifact).where(Artifact.kind == "vk_publish_intent",
                                         Artifact.product_id == company.id)) is not None
    with pytest.raises(ValueError):
        schedule(db, company.id, post.id, when)
    with pytest.raises(LookupError):
        cancel(db, other.id, publication.id)
    assert cancel(db, company.id, publication.id).status == "cancelled"
    assert ch.status == "connected"


def test_vk_draft_cannot_be_scheduled(db):
    company, post = business_and_post(db, slug="draft-vk", approved=False)
    attach_vk(db, company.id)
    with pytest.raises(ValueError):
        schedule(db, company.id, post.id, datetime.now(timezone.utc) + timedelta(days=1))


@pytest.mark.asyncio
async def test_vk_worker_success_and_no_duplicate_send(db, tmp_path):
    product, post = business_and_post(db, slug="success-vk")
    attach_vk(db, product.id)
    pub = schedule(db, product.id, post.id, datetime.now(timezone.utc) + timedelta(seconds=5))
    settings = Settings(products_root=tmp_path, content_vk_autopost_enabled=True)
    calls = []

    async def publish(group, text, guid):
        calls.append((group, text, guid))
        return 123

    assert await deliver_once(lambda: sessions(db), settings, sender=publish,
                              now=datetime.now(timezone.utc) + timedelta(seconds=10)) == 1
    db.refresh(pub)
    assert pub.status == "published" and pub.external_reference == "vk:-123456_123"
    assert len(calls) == 1 and calls[0][2] == str(pub.id)
    assert await deliver_once(lambda: sessions(db), settings, sender=publish,
                              now=datetime.now(timezone.utc) + timedelta(seconds=11)) == 0
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_vk_worker_unknown_delivery_no_retry(db, tmp_path):
    product, post = business_and_post(db, slug="failure-vk")
    attach_vk(db, product.id)
    pub = schedule(db, product.id, post.id, datetime.now(timezone.utc) + timedelta(seconds=5))
    settings = Settings(products_root=tmp_path, content_vk_autopost_enabled=True)
    calls = []

    async def fail(group, text, guid):
        calls.append(guid)
        raise TimeoutError("upstream timeout")

    assert await deliver_once(lambda: sessions(db), settings, sender=fail,
                              now=datetime.now(timezone.utc) + timedelta(seconds=10)) == 1
    db.refresh(pub)
    assert pub.status == "delivery_unknown"
    assert await deliver_once(lambda: sessions(db), settings, sender=fail,
                              now=datetime.now(timezone.utc) + timedelta(minutes=20)) == 0
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_vk_worker_disabled_and_changed_approved_material(db, tmp_path):
    product, post = business_and_post(db, slug="change-vk")
    attach_vk(db, product.id)
    pub = schedule(db, product.id, post.id, datetime.now(timezone.utc) + timedelta(seconds=5))
    calls = []

    async def publish(group, text, guid):
        calls.append(guid)
        return 12

    later = datetime.now(timezone.utc) + timedelta(seconds=10)
    assert await deliver_once(lambda: sessions(db),
                              Settings(products_root=tmp_path, content_vk_autopost_enabled=False),
                              sender=publish, now=later) == 0
    post.version += 1
    db.commit()
    assert await deliver_once(lambda: sessions(db),
                              Settings(products_root=tmp_path, content_vk_autopost_enabled=True),
                              sender=publish, now=later) == 1
    db.refresh(pub)
    assert pub.status == "failed_before_send"
    assert not calls


def test_vk_publisher_key_is_encrypted_and_isolated(db, tmp_path):
    product, post = business_and_post(db, slug="community-key")
    second = Product(name="Чужая компания", slug="community-key-other")
    db.add(second)
    db.commit()
    settings = Settings(products_root=tmp_path)
    private_key = "vk1.a.pretendSecretForTests"
    connection = connect_community(db, settings, product.id, "123456", private_key)
    assert connection.kind == "vk_publish_connection"
    assert connection.product_id == product.id
    assert connected(db, product.id).is_community_token is True
    assert connected(db, second.id) is None
    assert VKStore(tmp_path).load_token(connection.id) == private_key
    assert private_key.encode() not in VKStore(tmp_path).path(connection.id).read_bytes()
    with pytest.raises(ValueError):
        connect_community(db, settings, second.id, "-321", private_key)
    when = datetime.now(timezone.utc) + timedelta(minutes=25)
    pub = schedule(db, product.id, post.id, when)
    assert pub.channel == "vk" and pub.status == "scheduled"


def test_vk_publisher_key_rotation_invalidates_previous_scheduled_post(db, tmp_path):
    product, post = business_and_post(db, slug="community-rotate")
    settings = Settings(products_root=tmp_path)
    old = connect_community(db, settings, product.id, "123456", "first-test-token")
    new = connect_community(db, settings, product.id, "654321", "second-test-token")
    assert new.id != old.id
    assert connected(db, product.id).account_id == "654321"
    assert not VKStore(tmp_path).path(old.id).exists()
    pub = schedule(db, product.id, post.id, datetime.now(timezone.utc) + timedelta(minutes=25))
    assert pub.status == "scheduled" and connected(db, product.id).id == new.id


@pytest.mark.parametrize(("value", "expected"), [
    ("123456", "123456"),
    ("club123456", "123456"),
    ("https://vk.com/public123456", "123456"),
    ("https://m.vk.com/club123456?from=share", "123456"),
    ("https://vk.ru/my_company", "my_company"),
    ("https://vk.ru/club241947800", "241947800"),
    ("VK.RU/club241947800", "241947800"),
    ("WWW.VK.COM/public241947800", "241947800"),
    ("HTTPS://VK.RU/club241947800", "241947800"),
    ("vk.com/my_company", "my_company"),
])
def test_vk_community_reference_accepts_links(value, expected):
    assert community_reference(value) == expected


@pytest.mark.parametrize("value", [
    "https://evil.example/club123456", "http://vk.com/club123456",
    "https://vk.com@evil.example/club123456", "https://vk.com/wall-1_2",
    "https://vk.com/id123456", "https://vk.com/club123456/anything",
    "javascript:alert(1)", "", "vk.com/club0",
])
def test_vk_community_reference_rejects_invalid(value):
    with pytest.raises(ValueError):
        community_reference(value)


@pytest.mark.asyncio
async def test_vkr_u_numeric_group_link_does_not_require_public_api_lookup(monkeypatch):
    """Regression for the real user group: the URL is valid independent of VK token."""
    from app.comments.vk import VKAdapter
    calls = []

    async def fake(self, method, token, **params):
        calls.append((method, params))
        if method == "groups.getById":
            raise AssertionError("Numeric group must not require groups.getById")
        if method == "groups.getTokenPermissions":
            return {"mask": 8192}
        if method == "groups.getCallbackServers":
            assert params["group_id"] == "241947800"
            return {"count": 0, "items": []}
        raise AssertionError("Unexpected request to " + method)

    monkeypatch.setattr(VKAdapter, "call", fake)
    account_id, label = await resolve_publisher_community(
        "test-group-key", "https://vk.ru/club241947800")
    assert account_id == "241947800"
    assert label
    assert calls == []
    await verify_community_key("test-group-key", account_id)
    assert [method for method, _ in calls] == [
        "groups.getTokenPermissions", "groups.getCallbackServers"]


@pytest.mark.asyncio
async def test_vkr_u_short_name_still_requires_api_lookup(monkeypatch):
    async def fake(token, reference):
        assert reference == "https://vk.ru/my_company"
        return "241947800", "Studio"

    monkeypatch.setattr("app.social_vk.resolve_community", fake)
    assert await resolve_publisher_community("key", "https://vk.ru/my_company") == (
        "241947800", "Studio")


@pytest.mark.asyncio
async def test_vk_resolve_link_and_verify_key(monkeypatch):
    calls = []

    async def call(self, method, token, **params):
        assert token == "test-group-key"
        calls.append((method, params))
        if method == "groups.getById":
            return {"groups": [{"id": 123456, "name": "Моя компания"}]}
        if method == "groups.getTokenPermissions":
            return {"mask": 8192}
        if method == "groups.getCallbackServers":
            return {"count": 0, "items": []}
        raise AssertionError("Unexpected method " + method)

    monkeypatch.setattr("app.social_vk.VKAdapter.call", call)
    account_id, name = await resolve_community("test-group-key", "https://vk.com/my_company")
    assert (account_id, name) == ("123456", "Моя компания")
    await verify_community_key("test-group-key", account_id)
    assert [name for name, _ in calls] == [
        "groups.getById", "groups.getTokenPermissions", "groups.getCallbackServers"]
    assert calls[-1][1] == {"group_id": "123456"}


@pytest.mark.asyncio
async def test_vk_resolve_rejects_different_numeric_id(monkeypatch):
    async def call(self, method, token, **params):
        return {"groups": [{"id": 654321, "name": "Чужое сообщество"}]}
    monkeypatch.setattr("app.social_vk.VKAdapter.call", call)
    with pytest.raises(ValueError, match="другое сообщество"):
        await resolve_community("test-group-key", "https://vk.com/club123456")


@pytest.mark.asyncio
async def test_vk_key_verification_rejects_missing_group_access(monkeypatch):
    from app.social_vk import VKKeyVerificationError

    async def call(self, method, token, **params):
        if method == "groups.getTokenPermissions":
            return {"mask": 8192}
        if method in ("groups.getCallbackServers", "groups.getCallbackConfirmationCode"):
            raise ValueError("VK denied group binding")
        raise AssertionError("Unexpected API method " + method)

    monkeypatch.setattr("app.social_vk.VKAdapter.call", call)
    with pytest.raises(VKKeyVerificationError, match="указанному сообществу") as exc:
        await verify_community_key("test-group-key", "123456")
    assert exc.value.reason == "group_unverified"


@pytest.mark.asyncio
async def test_vk_key_group_proof_falls_back_without_callback_server(monkeypatch):
    """No pre-existing callback server is needed for approved text posting."""
    from app.comments.gateway import PlatformError
    from app.comments.vk import VKAdapter

    calls = []

    async def fake(self, method, token, **params):
        calls.append((method, params))
        if method == "groups.getTokenPermissions":
            return {"mask": 8192 | 262144}
        if method == "groups.getCallbackServers":
            raise PlatformError("callback listing unsupported")
        if method == "groups.getCallbackConfirmationCode":
            assert params == {"group_id": "241947800"}
            return {"code": "discard-this-secret"}
        raise AssertionError("Unsupported method " + method)

    monkeypatch.setattr(VKAdapter, "call", fake)
    assert await verify_community_key("group-key", "241947800") is None
    assert [method for method, _ in calls] == [
        "groups.getTokenPermissions", "groups.getCallbackServers",
        "groups.getCallbackConfirmationCode"]


@pytest.mark.asyncio
async def test_vk_key_rejects_unrecognized_group_proof_response(monkeypatch):
    from app.social_vk import VKKeyVerificationError
    from app.comments.vk import VKAdapter

    async def fake(self, method, token, **params):
        if method == "groups.getTokenPermissions":
            return {"mask": 8192}
        if method == "groups.getCallbackServers":
            return {"count": 0}  # Not a valid proof: missing items.
        if method == "groups.getCallbackConfirmationCode":
            return {"code": ""}  # Missing private group-scoped confirmation.
        raise AssertionError("Unexpected method")

    monkeypatch.setattr(VKAdapter, "call", fake)
    with pytest.raises(VKKeyVerificationError, match="указанному сообществу") as exc:
        await verify_community_key("wrong-group-key", "241947800")
    assert exc.value.reason == "group_unverified"


@pytest.mark.asyncio
async def test_vk_key_permissions_api_failure_is_not_misreported_as_missing_scope(monkeypatch):
    from app.social_vk import VKKeyVerificationError
    from app.comments.gateway import PlatformError
    from app.comments.vk import VKAdapter

    async def fake(self, method, token, **params):
        assert method == "groups.getTokenPermissions"
        raise PlatformError("VK endpoint temporarily unavailable")

    monkeypatch.setattr(VKAdapter, "call", fake)
    with pytest.raises(VKKeyVerificationError) as exc:
        await verify_community_key("group-key", "241947800")
    assert exc.value.reason == "permissions_unverified"


@pytest.mark.asyncio
async def test_vk_comment_group_key_cannot_pass_read_check(monkeypatch):
    from app.comments.vk import VKAdapter
    from app.comments.gateway import CommentGateway, PlatformError

    calls = []

    async def call(self, method, token, **params):
        calls.append((method, params))
        if method == "groups.getById":
            return {"groups": [{"id": 123456, "name": "VK Business"}]}
        if method == "groups.getCallbackServers":
            return {"count": 0, "items": []}
        if method == "wall.get":
            raise PlatformError("wall.get requires a user or service token")
        return {"mask": 8192}

    monkeypatch.setattr(VKAdapter, "call", call)
    adapter = VKAdapter(CommentGateway(), "vk")
    with pytest.raises(PlatformError, match="wall.get"):
        await adapter.check("123456", "test-group-key")
    wall = next(p for m, p in calls if m == "wall.get")
    assert wall["owner_id"] == -123456
    assert "domain" not in wall
    assert "groups.getTokenPermissions" in [m for m, _ in calls]
    assert "groups.getCallbackServers" in [m for m, _ in calls]


@pytest.mark.asyncio
async def test_vk_comment_token_refreshes_before_sync_and_send(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from app.comments.service import CommentService

    service = object.__new__(CommentService)
    service.settings = Settings(products_root=tmp_path)
    async def fresh(settings, channel):
        assert channel.platform == "vk"
        return "refreshed-vk-user-token"

    monkeypatch.setattr("app.social_vk.active_token", fresh)
    channel = SimpleNamespace(platform="vk", id="stub-id")
    assert await service.channel_token(channel) == "refreshed-vk-user-token"


@pytest.mark.asyncio
async def test_vk_group_key_rejects_missing_wall_permission(monkeypatch):
    async def call(self, method, token, **params):
        if method == "groups.getTokenPermissions":
            return {"mask": 262144}
        raise AssertionError("No other calls allowed without wall bit")
    monkeypatch.setattr("app.social_vk.VKAdapter.call", call)
    from app.social_vk import VKKeyVerificationError
    with pytest.raises(VKKeyVerificationError, match="разрешение") as exc:
        await verify_community_key("test-key", "123456")
    assert exc.value.reason == "wall_missing"


@pytest.mark.asyncio
async def test_vk_group_key_text_post_once_and_no_duplicate(db, tmp_path):
    product, post = business_and_post(db, slug="community-wall-post")
    settings = Settings(products_root=tmp_path, content_vk_autopost_enabled=True)
    conn = connect_community(db, settings, product.id, "123456", "group-token", name="Компания")
    pub = schedule(db, product.id, post.id, datetime.now(timezone.utc) + timedelta(seconds=4))
    calls = []
    async def sender(group_id, body, guid):
        calls.append((group_id, body, guid))
        return 777
    due = datetime.now(timezone.utc) + timedelta(seconds=8)
    assert await deliver_once(lambda: sessions(db), settings, sender=sender, now=due) == 1
    db.refresh(pub)
    assert pub.status == "published"
    assert pub.external_reference == "vk:-123456_777"
    assert calls == [("123456", "Проверка интеграции ServGo", str(pub.id))]
    assert await deliver_once(lambda: sessions(db), settings, sender=sender, now=due) == 0
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_vk_split_read_and_write_tokens_for_comments(monkeypatch):
    from types import SimpleNamespace
    from uuid import uuid4
    from app.comments.vk import VKAdapter
    from app.comments.gateway import CommentGateway

    group_id = "123456"
    owner = -123456
    calls = []

    async def fake(self, method, token, **params):
        calls.append((method, token, params))
        if method == "groups.getById":
            return {"groups": [{"id": 123456, "name": "Тест", "is_admin": 0}]}
        if method == "groups.getTokenPermissions":
            return {"mask": 8192 + 262144}
        if method == "groups.getCallbackServers":
            return {"count": 0, "items": []}
        if method == "wall.get":
            return {"items": [{"id": 15, "owner_id": owner, "text": "Пост"}], "count": 1}
        if method == "wall.getComments":
            # The VK API schema makes comment.post_id optional. Read is scoped
            # to owner=-123456, post_id=15 in the request, not in each item.
            return {"items": [{"id": 91, "text": "Цена?",
                               "from_id": 77, "thread": {"count": 0}}], "count": 1}
        if method == "wall.createComment":
            return {"comment_id": 92}
        raise AssertionError("Unexpected VK method: " + method)

    monkeypatch.setattr(VKAdapter, "call", fake)
    adapter = VKAdapter(CommentGateway(vk_read_token="service-read-token"), "vk")
    assert await adapter.check(group_id, "community-write-token") == "Тест"
    comment = SimpleNamespace(id=uuid4(), external_id="-123456_15_91",
                              target={"owner_id": owner, "post_id": 15, "comment_id": 91})
    channel = SimpleNamespace(platform="vk", account_id=group_id)
    assert await adapter.send(channel, "community-write-token", comment, "Ответ") == "92"
    reading = {"wall.get", "wall.getComments"}
    writing = {"wall.createComment"}
    assert all(token == "service-read-token" for method, token, _ in calls if method in reading)
    assert all(token == "community-write-token" for method, token, _ in calls if method in writing)
    assert all(method not in {"wall.getById", "wall.getComment"} for method, _, _ in calls)
    post_check = [params for method, _, params in calls if method == "wall.getComments"][-1]
    assert post_check["owner_id"] == owner
    assert post_check["post_id"] == 15
    assert post_check["start_comment_id"] == 91


@pytest.mark.asyncio
async def test_vk_service_token_used_only_for_read(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from app.comments.service import CommentService
    service = object.__new__(CommentService)
    service.settings = Settings(products_root=tmp_path, social_vk_service_token="read-only-key")
    async def fake_active(settings, channel):
        assert channel.platform == "vk"
        return "community-write-key"
    monkeypatch.setattr("app.social_vk.active_token", fake_active)
    channel = SimpleNamespace(platform="vk", id="test-channel")
    assert await service.channel_token(channel, for_read=True) == "read-only-key"
    assert await service.channel_token(channel) == "community-write-key"


@pytest.mark.asyncio
async def test_vk_reply_rejects_conflicting_post_id_with_service_read_token(monkeypatch):
    from types import SimpleNamespace
    from uuid import uuid4
    from app.comments.vk import VKAdapter
    from app.comments.gateway import CommentGateway, PlatformError

    methods = []

    async def call(self, method, token, **params):
        methods.append(method)
        if method == "groups.getById":
            return {"groups": [{"id": 123456, "name": "Команда"}]}
        if method == "groups.getTokenPermissions":
            return {"mask": 8192}
        if method == "groups.getCallbackServers":
            return {"count": 0, "items": []}
        if method == "wall.getComments":
            return {"items": [{"id": 91, "post_id": 999, "text": "Чужой комментарий",
                               "from_id": 77}], "count": 1}
        if method == "wall.createComment":
            raise AssertionError("Writing after a conflicting post ID is forbidden")
        raise AssertionError("Unexpected VK call " + method)

    monkeypatch.setattr(VKAdapter, "call", call)
    adapter = VKAdapter(CommentGateway(vk_read_token="read-only-service-key"), "vk")
    channel = SimpleNamespace(account_id="123456", platform="vk")
    comment = SimpleNamespace(id=uuid4(), external_id="-123456_15_91",
                              target={"owner_id": -123456, "post_id": 15, "comment_id": 91})
    with pytest.raises(PlatformError, match="удалён или недоступен"):
        await adapter.send(channel, "community-key", comment, "Ответ")
    assert "wall.createComment" not in methods


def test_vk_text_autopost_default_enabled_with_emergency_disable(tmp_path):
    settings = Settings(products_root=tmp_path)
    assert settings.content_vk_autopost_enabled is True
    disabled = Settings(products_root=tmp_path, content_vk_autopost_enabled=False)
    assert disabled.content_vk_autopost_enabled is False


@pytest.mark.asyncio
async def test_vk_worker_refuses_stale_approved_publications_on_reenable(db, tmp_path):
    product, post = business_and_post(db, slug="stale-vk-when-worker-starts")
    attach_vk(db, product.id)
    pub = schedule(db, product.id, post.id, datetime.now(timezone.utc) + timedelta(seconds=5))
    settings = Settings(products_root=tmp_path, content_vk_max_lateness_minutes=60)
    sent = []

    async def send(group, text, guid):
        sent.append((group, text, guid))
        return 777

    far_later = datetime.now(timezone.utc) + timedelta(hours=3)
    assert await deliver_once(lambda: sessions(db), settings, sender=send, now=far_later) == 1
    db.refresh(pub)
    assert pub.status == "failed_before_send"
    assert sent == []
    assert await deliver_once(lambda: sessions(db), settings, sender=send, now=far_later) == 0


def test_vk_platform_service_token_is_encrypted_and_can_be_removed(tmp_path):
    from app.vk_service import (platform_service_token, save_platform_service_token,
                                delete_platform_service_token, _SERVICE_KEY_ID)
    settings = Settings(products_root=tmp_path, social_vk_service_token=None, _env_file=None)
    secret = "vk-platform-readonly-token-test"
    assert platform_service_token(settings) is None
    save_platform_service_token(settings, secret)
    assert platform_service_token(settings) == secret
    from app.comments.secrets import CommentSecrets
    store = CommentSecrets(tmp_path)
    assert secret.encode() not in store.path(_SERVICE_KEY_ID).read_bytes()
    env_managed = Settings(products_root=tmp_path, social_vk_service_token="env-key", _env_file=None)
    assert platform_service_token(env_managed) == "env-key"
    with pytest.raises(ValueError, match="окружением"):
        save_platform_service_token(env_managed, "replacement")
    with pytest.raises(ValueError, match="окружении"):
        delete_platform_service_token(env_managed)
    delete_platform_service_token(settings)
    assert platform_service_token(settings) is None


@pytest.mark.asyncio
async def test_vk_platform_service_key_is_verified_with_read_only_calls(monkeypatch):
    from app.vk_service import verify_platform_service_token
    from app.comments.vk import VKAdapter

    calls = []

    async def fake(self, method, token, **params):
        assert token == "app-service-token"
        calls.append((method, params))
        if method == "groups.getById":
            return {"groups": [{"id": 123456, "name": "Проверка ServGo"}]}
        if method == "wall.get":
            return {"items": [{"id": 49, "owner_id": -123456}]}
        if method == "wall.getComments":
            return {"items": [], "count": 0}
        raise AssertionError("Unexpected VK call: " + method)

    monkeypatch.setattr(VKAdapter, "call", fake)
    result = await verify_platform_service_token("app-service-token", "https://vk.com/my_community")
    assert result == ("123456", "Проверка ServGo", True)
    assert [name for name, _ in calls] == ["groups.getById", "wall.get", "wall.getComments"]
    assert calls[-1][1]["owner_id"] == -123456
    assert calls[-1][1]["post_id"] == 49


@pytest.mark.asyncio
async def test_vk_platform_service_key_empty_wall_not_marked_comments_verified(monkeypatch):
    from app.vk_service import verify_platform_service_token
    from app.comments.vk import VKAdapter
    from app.comments.gateway import CommentGateway, PlatformError

    async def fake(self, method, token, **params):
        if method == "groups.getById":
            return {"groups": [{"id": 123456, "name": "Пустая группа"}]}
        if method == "wall.get":
            return {"items": [], "count": 0}
        raise AssertionError("Comments must not be probed without a post")
    monkeypatch.setattr(VKAdapter, "call", fake)
    assert await verify_platform_service_token("token", "vk.com/club123456") == (
        "123456", "Пустая группа", False)
    adapter = VKAdapter(CommentGateway(vk_read_token="token"), "vk")
    # A manager is still verified using the original group key.
    async def manager(self, account_id, token):
        return {"name": "Пустая группа"}
    monkeypatch.setattr(VKAdapter, "manager", manager)
    with pytest.raises(PlatformError, match="нет открытых записей"):
        await adapter.check("123456", "group-token")


def test_vk_one_click_group_oauth_requires_legacy_app_and_never_exposes_secret(tmp_path):
    from urllib.parse import parse_qs, urlsplit
    settings = Settings(products_root=tmp_path, social_vk_community_app_id="1234567",
                        social_vk_community_app_secret="very-secret-app-key", _env_file=None)
    assert community_oauth_config(settings)[0] == "1234567"
    assert "very-secret-app-key" not in repr(settings)
    assert community_oauth_redirect(settings) == "https://servgo.ru/studio/social/vk/group-callback"
    with pytest.raises(ValueError, match="не настроена"):
        community_oauth_config(Settings(products_root=tmp_path,
                                        social_vk_client_id="1234567",
                                        social_vk_community_app_id=None,
                                        _env_file=None))
    assert "very-secret-app-key" not in community_oauth_redirect(settings)


@pytest.mark.asyncio
async def test_vk_one_click_numeric_community_oauth_is_state_and_tenant_bound(tmp_path):
    from urllib.parse import parse_qs, urlsplit
    settings = Settings(products_root=tmp_path, social_vk_community_app_id="1234567",
                        social_vk_community_app_secret="very-secret-app-key", _env_file=None)
    product_id = "3ecb2135-1077-428e-9a65-ea1d895a8432"
    url, cookie = await begin_community_oauth(
        settings, product_id, "https://vk.com/club123456", owner_login="studio-owner")
    assert url.startswith("https://oauth.vk.com/authorize?")
    query = parse_qs(urlsplit(url).query)
    assert query["client_id"] == ["1234567"]
    assert query["group_ids"] == ["123456"]
    assert query["response_type"] == ["code"]
    assert query["scope"] == [str(262144 | 8192 | 4096 | 4 | 64)]
    assert query["redirect_uri"] == [community_oauth_redirect(settings)]
    assert "very-secret-app-key" not in url
    assert product_id not in cookie
    state = query["state"][0]
    decoded = read_community_oauth_cookie(settings, cookie, state)
    assert decoded["owner_login"] == "studio-owner"
    assert decoded["product_id"] == product_id
    assert decoded["group_id"] == "123456"
    with pytest.raises(ValueError):
        read_community_oauth_cookie(settings, cookie, "wrong-state")
    with pytest.raises(ValueError):
        read_community_oauth_cookie(settings, cookie + "broken", state)


@pytest.mark.asyncio
async def test_vk_one_click_short_group_resolves_with_platform_service_key(monkeypatch, tmp_path):
    from urllib.parse import parse_qs, urlsplit
    settings = Settings(products_root=tmp_path, social_vk_community_app_id="1234567",
                        social_vk_community_app_secret="very-secret-app-key", _env_file=None)
    calls = []
    async def legacy(settings, *, code=None, service=False):
        assert service is True
        return {"access_token": "safe-app-read-key"}
    async def resolve(token, reference):
        calls.append((token, reference))
        return "123456", "My Studio"
    monkeypatch.setattr("app.social_vk._legacy_oauth_token", legacy)
    monkeypatch.setattr("app.social_vk.resolve_community", resolve)
    url, _ = await begin_community_oauth(settings,
        "3ecb2135-1077-428e-9a65-ea1d895a8432", "https://vk.com/my_studio")
    assert parse_qs(urlsplit(url).query)["group_ids"] == ["123456"]
    assert calls == [("safe-app-read-key", "https://vk.com/my_studio")]


@pytest.mark.asyncio
async def test_vk_one_click_exchange_verifies_exact_group_and_encrypts_key(monkeypatch, db, tmp_path):
    settings = Settings(products_root=tmp_path, social_vk_community_app_id="1234567",
                        social_vk_community_app_secret="very-secret-app-key", _env_file=None)
    company = Product(name="My Studio", slug="one-click-vk-123")
    db.add(company)
    db.commit()
    captured = []
    async def exchange(settings, *, code=None, service=False):
        assert code == "confirmed-code-12345" and not service
        return {"access_token_123456": "new-group-secret-key", "expires_in": 3600}
    async def resolve(token, reference):
        captured.append(("resolve", token, reference))
        return "123456", "Our VK"
    async def verify(token, group):
        captured.append(("verify", token, group))
    monkeypatch.setattr("app.social_vk._legacy_oauth_token", exchange)
    monkeypatch.setattr("app.social_vk.resolve_community", resolve)
    monkeypatch.setattr("app.social_vk.verify_community_key", verify)
    payload = {"group_id": "123456", "product_id": str(company.id)}
    row = await finish_community_oauth(db, settings, payload, "confirmed-code-12345")
    ch = connected(db, company.id)
    from app.vk_service import group_app_verified
    assert not group_app_verified(settings)  # Consent alone does not prove wall.post.
    assert ch.id == row.id and ch.is_community_token
    assert ch.auth_type == "community_oauth"
    assert ch.expires_at is not None
    assert VKStore(tmp_path).load_token(row.id) == "new-group-secret-key"
    assert b"new-group-secret-key" not in VKStore(tmp_path).path(row.id).read_bytes()
    assert captured == [
        ("resolve", "new-group-secret-key", "123456"),
        ("verify", "new-group-secret-key", "123456"),
    ]
    post = Artifact(product_id=company.id, kind="channel_text",
                    title="Approved VK post", status="approved",
                    content=json.dumps({"channel": "vk", "body": "safe"}))
    db.add(post)
    db.commit()
    with pytest.raises(ValueError, match="истечёт"):
        schedule(db, company.id, post.id, datetime.now(timezone.utc) + timedelta(days=2))


@pytest.mark.asyncio
async def test_vk_one_click_rejects_wrong_group_token_without_mutating_company(monkeypatch, db, tmp_path):
    settings = Settings(products_root=tmp_path, social_vk_community_app_id="1234567",
                        social_vk_community_app_secret="very-secret-app-key", _env_file=None)
    company = Product(name="My Studio", slug="one-click-rejected-vk")
    db.add(company); db.commit()
    async def exchange(settings, *, code=None, service=False):
        return {"access_token_777777": "unrelated-community-token"}
    monkeypatch.setattr("app.social_vk._legacy_oauth_token", exchange)
    with pytest.raises(ValueError, match="не выдал ключ"):
        await finish_community_oauth(db, settings,
            {"group_id": "123456", "product_id": str(company.id)}, "confirmed-code-12345")
    assert connected(db, company.id) is None


def test_vk_group_pilot_gate_before_first_real_success(tmp_path):
    from types import SimpleNamespace
    from app.api.vk_publishing import _can_begin_community_oauth
    from app.vk_service import mark_group_app_verified
    settings = Settings(products_root=tmp_path, app_env="production",
                        studio_tune_usernames="owner",
                        social_vk_community_app_id="1234567",
                        social_vk_community_app_secret="secret-only-studio", _env_file=None)
    pilot = SimpleNamespace(state=SimpleNamespace(studio_login="owner", studio_product_ids=None))
    customer = SimpleNamespace(state=SimpleNamespace(studio_login="company",
                                                    studio_product_ids=["12345678-1234-1234-1234-123456789012"]))
    assert _can_begin_community_oauth(settings, pilot)
    assert not _can_begin_community_oauth(settings, customer)
    mark_group_app_verified(settings)
    assert _can_begin_community_oauth(settings, customer)


@pytest.mark.asyncio
async def test_vk_one_click_only_becomes_public_after_real_confirmed_post(monkeypatch, db, tmp_path):
    from app.comments.vk import VKAdapter
    from app.vk_service import group_app_verified, group_app_credentials
    product, post = business_and_post(db, slug="verified-vk-publishing")
    settings = Settings(products_root=tmp_path, social_vk_community_app_id="1234567",
                        social_vk_community_app_secret="secret-only-studio", _env_file=None)
    connect_community(db, settings, product.id, "123456", "community-oauth-test-token",
                      auth_type="community_oauth")
    assert not group_app_verified(settings)
    pub = schedule(db, product.id, post.id, datetime.now(timezone.utc) + timedelta(seconds=5))
    async def api_call(self, method, token, **params):
        assert method == "wall.post" and token == "community-oauth-test-token"
        assert params["owner_id"] == -123456 and params["message"] == "Проверка интеграции ServGo"
        return {"post_id": 888}
    monkeypatch.setattr(VKAdapter, "call", api_call)
    assert await deliver_once(lambda: sessions(db), settings, sender=None,
                              now=datetime.now(timezone.utc) + timedelta(seconds=6)) == 1
    db.refresh(pub)
    assert pub.status == "published"
    assert group_app_verified(settings)
    # Rotating the app credentials removes the confirmed global-access state.
    other = Settings(products_root=tmp_path, social_vk_community_app_id="1234567",
                     social_vk_community_app_secret="different-studio-secret", _env_file=None)
    assert not group_app_verified(other)


@pytest.mark.asyncio
async def test_vk_one_click_fake_sender_does_not_verify_app(monkeypatch, db, tmp_path):
    from app.vk_service import group_app_verified
    product, post = business_and_post(db, slug="not-verified-injected-vk")
    settings = Settings(products_root=tmp_path, social_vk_community_app_id="1234567",
                        social_vk_community_app_secret="secret-only-studio", _env_file=None)
    connect_community(db, settings, product.id, "123456", "community-oauth-test-token",
                      auth_type="community_oauth")
    pub = schedule(db, product.id, post.id, datetime.now(timezone.utc) + timedelta(seconds=5))
    async def sender(group, text, guid):
        return 888
    assert await deliver_once(lambda: sessions(db), settings, sender=sender,
                              now=datetime.now(timezone.utc) + timedelta(seconds=6)) == 1
    db.refresh(pub)
    assert pub.status == "published"
    assert not group_app_verified(settings)


def test_vk_connection_guides_match_2fa_and_current_menu():
    from app.comments.platforms import PLATFORMS, CONNECTION_GUIDES

    # Users reach VK from both publications and the comments workspace.
    for guide in (PLATFORMS["vk"], CONNECTION_GUIDES["vk"]):
        rendered = " ".join(guide["steps"]) + " " + guide.get("help", "")
        assert "Дополнительно" in rendered
        assert "Работа с API" in rendered
        assert "Ключи доступа" in rendered
        assert "2FA" in rendered


def test_vk_pilot_gate_uses_exact_operator_access_rules(tmp_path):
    from types import SimpleNamespace
    from app.api.vk_publishing import _can_begin_community_oauth, _is_tune_owner

    settings = Settings(products_root=tmp_path, app_env="production",
                        studio_tune_usernames="owner",
                        social_vk_community_app_id="1234567",
                        social_vk_community_app_secret="secret-only-studio", _env_file=None)
    permitted = SimpleNamespace(state=SimpleNamespace(studio_login="owner", studio_product_ids=None))
    wrong_case = SimpleNamespace(state=SimpleNamespace(studio_login="Owner", studio_product_ids=None))
    tenant_scoped = SimpleNamespace(state=SimpleNamespace(studio_login="owner", studio_product_ids=["example"]))
    assert _can_begin_community_oauth(settings, permitted) == _is_tune_owner(settings, permitted)
    assert not _can_begin_community_oauth(settings, wrong_case)
    assert not _can_begin_community_oauth(settings, tenant_scoped)


def test_vk_page_shows_contextual_settings_link_only_to_operator(db, tmp_path):
    from types import SimpleNamespace
    from app.api.vk_publishing import vk_page

    product, _ = business_and_post(db, slug="vk-settings-link")
    settings = Settings(
        products_root=tmp_path, app_env="production",
        studio_tune_usernames="owner", social_vk_community_app_id=None,
        social_vk_community_app_secret=None, social_vk_service_token=None,
        _env_file=None,
    )
    owner = SimpleNamespace(state=SimpleNamespace(
        studio_login="owner", studio_product_ids=None))
    customer = SimpleNamespace(state=SimpleNamespace(
        studio_login="customer", studio_product_ids=[str(product.id)]))

    page_response = vk_page(product.id, owner, db=db, settings=settings)
    # Browsers must be able to submit these same-origin POST forms.
    # A no-referrer policy previously yielded Origin: null and CSRF 403.
    assert page_response.headers["referrer-policy"] == "same-origin"
    assert page_response.headers["cache-control"] == "private, no-store"
    owner_html = page_response.body.decode()
    assert 'Авторизация одним нажатием пока не настроена.' in owner_html
    assert '<a href="/studio/tune/vk"' in owner_html
    assert 'href="https://vk.com/groups"' not in owner_html
    assert 'id="sg-vk-group-link"' in owner_html
    assert "vk.ru/club241947800" not in owner_html
    assert "vk.ru/club123456" in owner_html
    assert 'id="sg-vk-community-link"' in owner_html
    assert 'id="sg-vk-token-link"' in owner_html
    assert 'encodeURIComponent(name) + "?act=tokens"' in owner_html
    assert 'id="sg-vk-token-link" target="_blank" rel="noopener noreferrer" hidden' in owner_html
    assert 'id="sg-vk-token-copy" type="button"' in owner_html
    assert 'id="sg-vk-token-help" role="status" aria-live="polite"' in owner_html
    assert "двухфакторную аутентификацию (2FA)" in owner_html
    assert "«Дополнительно»" in owner_html
    assert "«Работа с API»" in owner_html
    assert "«Создать ключ»" in owner_html
    assert 'link.removeAttribute("href")' in owner_html
    assert 'id="sg-vk-oauth-community-link"' not in owner_html
    assert 'https://vk.ru/' in owner_html
    assert 'target="_blank" rel="noopener noreferrer"' in owner_html
    assert "Настроить подключение VK" in owner_html

    customer_response = vk_page(product.id, customer, db=db, settings=settings)
    assert customer_response.headers["referrer-policy"] == "same-origin"
    customer_html = customer_response.body.decode()
    assert "/studio/tune/vk" not in customer_html
    assert "Используйте ключ сообщества ниже" in customer_html




def test_vk_page_same_origin_form_passes_csrf_without_relaxing_security(db, tmp_path):
    """Regression for a browser posting back to the exact VK page.

    The VK GET must send a same-origin policy; CSRF must still reject a null
    or cross-site Origin even if the page carries the corrected policy.
    """
    from types import SimpleNamespace
    from starlette.requests import Request
    from app.api.content_studio_auth import StudioOriginError, require_studio_csrf
    from app.api.vk_publishing import vk_page

    product, _ = business_and_post(db, slug="vk-csrf-page")
    cfg = Settings(
        products_root=tmp_path, app_env="production",
        studio_public_origin="https://growth.servgo.ru",
        studio_servgo_gateway_enabled=True, _env_file=None,
    )
    browser = SimpleNamespace(state=SimpleNamespace(
        studio_login="customer", studio_product_ids=[str(product.id)]))
    response = vk_page(product.id, browser, db=db, settings=cfg)
    assert response.headers["Referrer-Policy"] == "same-origin"

    def post_request(*, origin=None, referer=None, fetch_site="same-origin"):
        headers = [(b"host", b"servgo.ru"),
                   (b"x-forwarded-proto", b"https"),
                   (b"sec-fetch-site", fetch_site.encode("ascii"))]
        if origin is not None:
            headers.append((b"origin", origin.encode("ascii")))
        if referer is not None:
            headers.append((b"referer", referer.encode("ascii")))
        return Request({
            "type": "http", "method": "POST", "scheme": "http",
            "server": ("servgo.ru", 443),
            "path": f"/studio/products/{product.id}/vk/community-key",
            "headers": headers, "query_string": b"",
        })

    assert require_studio_csrf(
        post_request(referer=f"https://servgo.ru/studio/products/{product.id}/vk"),
        cfg,
    ) is None
    assert require_studio_csrf(post_request(origin="https://servgo.ru"), cfg) is None
    for rejected in (
        post_request(origin="null"),
        post_request(origin="https://evil.example", fetch_site="cross-site"),
        post_request(),
    ):
        with pytest.raises(StudioOriginError) as error:
            require_studio_csrf(rejected, cfg)
        assert error.value.status_code == 403


def test_vk_page_shows_settings_near_pilot_and_missing_comments(db, tmp_path):
    from types import SimpleNamespace
    from app.api.vk_publishing import vk_page

    product, _ = business_and_post(db, slug="vk-pilot-settings-link")
    settings = Settings(
        products_root=tmp_path, app_env="production",
        studio_tune_usernames="owner", social_vk_community_app_id="1234567",
        social_vk_community_app_secret="platform-owner-secret",
        social_vk_service_token=None, _env_file=None,
    )
    owner = SimpleNamespace(state=SimpleNamespace(
        studio_login="owner", studio_product_ids=None))
    customer = SimpleNamespace(state=SimpleNamespace(
        studio_login="customer", studio_product_ids=[str(product.id)]))

    pilot_html = vk_page(product.id, owner, db=db, settings=settings).body.decode()
    assert "Проверить вход ВКонтакте" in pilot_html
    assert 'href="https://vk.com/groups"' not in pilot_html
    assert 'id="sg-vk-oauth-group-link"' in pilot_html
    assert 'id="sg-vk-oauth-community-link"' in pilot_html
    assert 'совместимость с вашим VK-приложением ещё не подтверждена.' in pilot_html
    assert '<a href="/studio/tune/vk"' in pilot_html
    assert "/studio/tune/vk" not in vk_page(
        product.id, customer, db=db, settings=settings).body.decode()

    connect_community(db, settings, product.id, "123456", "group-key",
                      name="Our test VK community")
    owner_connected = vk_page(product.id, owner, db=db, settings=settings).body.decode()
    assert "Комментарии: не подключены." in owner_connected
    assert owner_connected.count('<a href="/studio/tune/vk"') >= 1
    assert f'/studio/products/{product.id}/vk/settings' in owner_connected
    assert f'/studio/products/{product.id}/vk/disconnect' not in owner_connected
    assert f'/studio/products/{product.id}/vk/community-key' not in owner_connected
    assert f'/studio/products/{product.id}/vk/connect-comments' not in owner_connected
    customer_connected = vk_page(product.id, customer, db=db, settings=settings).body.decode()
    assert "/studio/tune/vk" not in customer_connected


def test_vk_page_explains_separate_photo_access_and_keeps_user_key_private(db, tmp_path):
    from types import SimpleNamespace
    from app.api.vk_publishing import vk_page
    from app.social_vk import connect_community

    product, _ = business_and_post(db, slug="vk-photo-form")
    settings = Settings(_env_file=None, products_root=tmp_path)
    connect_community(db, settings, product.id, "123456", "community-token")
    request = SimpleNamespace(state=SimpleNamespace(
        studio_login="owner", studio_product_ids=None))
    from app.api.vk_publishing import vk_photo_settings_page
    markup = vk_page(product.id, request, db=db, settings=settings).body.decode()
    settings_href = f'/studio/products/{product.id}/vk/settings'
    assert settings_href in markup
    assert 'Настройки ВКонтакте' in markup
    assert f'/studio/products/{product.id}/vk/photo-key' not in markup
    assert f'/studio/products/{product.id}/vk/check-photo' not in markup
    assert 'Пользовательский ключ VK API для фото' not in markup
    assert 'name="access_token" type="password"' not in markup
    assert f'/studio/products/{product.id}/vk/community-key' not in markup
    assert f'/studio/products/{product.id}/vk/disconnect' not in markup
    assert "community-token" not in markup
    response = vk_photo_settings_page(product.id, request, db=db, settings=settings)
    assert response.headers["cache-control"] == "private, no-store"
    assert response.headers["referrer-policy"] == "same-origin"
    settings_markup = response.body.decode()
    assert f'/studio/products/{product.id}/vk/photo-key' in settings_markup
    assert f'/studio/products/{product.id}/vk/check-photo' in settings_markup
    assert 'name="access_token" type="password"' in settings_markup
    assert 'https://dev.vk.ru/ru/admin/apps-list' in settings_markup
    assert 'https://dev.vk.ru/ru/api/access-token/user-token' in settings_markup
    assert 'https://dev.vk.ru/ru/admin/create-app' in settings_markup
    assert f'/studio/products/{product.id}/vk/disconnect' in settings_markup
    assert 'Я хочу отключить ВКонтакте от ServGo' in settings_markup
    assert 'name="access_token" type="text"' not in settings_markup
    assert "сообщества из" in settings_markup.lower()
    assert "community-token" not in settings_markup
    assert "vk1.a." not in settings_markup


def test_vk_photo_settings_is_independently_accessible_and_connection_persists(
    db, tmp_path,
):
    from types import SimpleNamespace
    from app.api.vk_publishing import vk_page, vk_photo_settings_page
    from app.social_vk import connect_community, connect_photo_user_key
    import asyncio

    product, _ = business_and_post(db, slug="vk-photo-once")
    settings = Settings(_env_file=None, products_root=tmp_path)
    connect_community(db, settings, product.id, "123456", "group-key")
    request = SimpleNamespace(state=SimpleNamespace(
        studio_login="owner", studio_product_ids=None,
    ))

    class UserAccess:
        async def call(self, method, token, **params):
            assert token == "vk1.a.user-key-private"
            if method == "groups.getById":
                return {"groups": [{
                    "id": 123456, "is_admin": 1, "admin_level": 3,
                }]}
            assert method == "photos.getWallUploadServer"
            return {"upload_url": "https://pu.vk.com/upload.php"}

    asyncio.run(connect_photo_user_key(
        db, settings, product.id, "vk1.a.user-key-private",
        adapter=UserAccess(),
    ))
    # A new browser visit uses saved encrypted credentials; no token entry
    # is demanded again and neither page may render its value.
    settings_html = vk_photo_settings_page(
        product.id, request, db=db, settings=settings).body.decode()
    assert "Пользовательский ключ сохранён" in settings_html
    assert "Изменить сохранённый ключ" in settings_html
    assert "vk1.a.user-key-private" not in settings_html
    assert "vk1.a.user-key-private" not in vk_page(
        product.id, request, db=db, settings=settings).body.decode()
    assert "Настройки ВКонтакте" in vk_page(
        product.id, request, db=db, settings=settings).body.decode()


def test_vk_photo_settings_unconnected_help_has_no_key_form(db, tmp_path):
    from types import SimpleNamespace
    from app.api.vk_publishing import vk_photo_settings_page

    product, _ = business_and_post(db, slug="vk-photo-unconnected")
    settings = Settings(_env_file=None, products_root=tmp_path)
    request = SimpleNamespace(state=SimpleNamespace(
        studio_login="owner", studio_product_ids=None,
    ))
    markup = vk_photo_settings_page(
        product.id, request, db=db, settings=settings).body.decode()
    assert "Сначала подключите сообщество" in markup
    assert f'/studio/products/{product.id}/vk/photo-key' not in markup
    assert f'/studio/products/{product.id}/vk"' in markup


@pytest.mark.asyncio
async def test_vk_admin_picker_pkce_paginated_and_tenant_bound(tmp_path, monkeypatch):
    from urllib.parse import urlsplit, parse_qs
    from app import social_vk as vk
    settings = Settings(products_root=tmp_path, social_vk_client_id="12345678",
                        social_vk_community_app_id="87654321",
                        social_vk_community_app_secret="test-secret-12345")
    company = "3ecb2135-1077-428e-9a65-ea1d895a8432"
    url, cookie = vk.begin_admin_group_discovery(settings, company, owner_login="owner")
    params = parse_qs(urlsplit(url).query)
    assert url.startswith("https://id.vk.ru/authorize?")
    assert params["scope"] == ["groups"]
    assert params["code_challenge_method"] == ["s256"]
    assert "code_verifier" not in params
    state = params["state"][0]
    payload = vk.read_admin_group_discovery(settings, cookie, state)
    with pytest.raises(ValueError):
        vk.read_admin_group_discovery(settings, cookie, "wrong-state")
    async def exchange(settings, *, params, data):
        assert params["state"] == state
        assert params["code_verifier"] == payload["verifier"]
        return {"state": state, "access_token": "transient-token"}
    monkeypatch.setattr(vk, "token_request", exchange)
    class Adapter:
        async def call(self, method, token, **params):
            assert method == "groups.get" and token == "transient-token"
            assert params["filter"] == "admin" and params["extended"] == 1
            items = [{"id": 123, "name": "Моя группа", "admin_level": 3}] if params["offset"] == 0 else [
                {"id": 456, "name": "Редактор", "admin_level": 2}]
            return {"count": 2, "items": items}
    groups = await vk.list_admin_communities(settings, payload, "test-code", "device-id-123", adapter=Adapter())
    assert len(groups) == 1
    gid, name, ticket = groups[0]
    assert (gid, name) == ("123", "Моя группа")
    assert vk.read_admin_group_selection(settings, ticket, company, "owner") == "123"
    assert "verifier" not in vk._open_discovery(settings, ticket, "group_selection")
    assert "transient-token" not in str(vk._open_discovery(settings, ticket, "group_selection"))
    with pytest.raises(ValueError):
        vk.read_admin_group_selection(settings, ticket, company, "other")
    with pytest.raises(ValueError):
        vk.read_admin_group_selection(settings, ticket, "6ecb2135-1077-428e-9a65-ea1d895a8432", "owner")
    with pytest.raises(ValueError):
        vk.read_admin_group_selection(settings, cookie, company, "owner")


def test_vk_admin_picker_escapes_group_name(db):
    from app.api.vk_publishing import _group_picker_page
    company, _ = business_and_post(db, slug="vk-admin-picker")
    response = _group_picker_page(company, [("123", '<script>alert(1)</script>', "opaque-ticket")])
    html = response.body.decode()
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert '<script>alert(1)</script>' not in html
    assert 'name="selection_ticket"' in html
    assert "opaque-ticket" in html
    assert response.headers["cache-control"] == "private, no-store"


@pytest.mark.asyncio
async def test_vk_callback_setup_reuses_own_server_and_authenticates_confirmation(db, tmp_path):
    from app import vk_callbacks as cb
    company, _ = business_and_post(db, slug="vk-callback")
    settings = Settings(products_root=tmp_path)
    publisher = connect_community(db, settings, company.id, "123", "community-token")
    calls = []
    servers = [{"id": 99, "url": "https://other.example/callback", "status": "ok"}]

    class Adapter:
        async def prove_group_key_access(self, group, token):
            assert group == "123" and token == "community-token"

        async def call(self, method, token, **params):
            assert token == "community-token"
            calls.append(method)
            if method == "groups.getTokenPermissions":
                return {"mask": 262144 | 8192}
            if method == "groups.getCallbackServers":
                return {"items": list(servers)}
            if method == "groups.getCallbackConfirmationCode":
                return {"code": "confirm-code"}
            if method == "groups.addCallbackServer":
                assert params["url"] == cb.callback_url(settings, company.id, publisher.id)
                assert cb.verified_event(db, settings, company.id, publisher.id, {
                    "type": "confirmation", "group_id": 123,
                    "secret": params["secret_key"]}) == "confirm-code"
                servers.append({"id": 7, "url": params["url"], "status": "ok", "secret_key": params["secret_key"]})
                return {"server_id": 7}
            if method == "groups.editCallbackServer":
                assert params["server_id"] == 7
                servers[1]["secret_key"] = params["secret_key"]
                return 1
            if method == "groups.setCallbackSettings":
                assert params["server_id"] == 7 and params["wall_reply_new"] == 1
                return 1
            if method == "groups.getCallbackSettings":
                return {"events": {"wall_reply_new": 1}}
            raise AssertionError(method)

    assert await cb.setup_callback(db, settings, company.id, adapter=Adapter())
    assert await cb.setup_callback(db, settings, company.id, adapter=Adapter())
    assert calls.count("groups.addCallbackServer") == 1
    servers[1]["secret_key"] = "changed-in-vk"
    assert await cb.setup_callback(db, settings, company.id, adapter=Adapter())
    assert calls.count("groups.editCallbackServer") == 1
    state = cb.callback_state(settings, connected(db, company.id))
    assert state["ready"] and state["server_id"] == 7
    with pytest.raises(ValueError):
        cb.verified_event(db, settings, company.id, publisher.id,
                          {"type": "confirmation", "group_id": 123, "secret": "wrong"})
    with pytest.raises(ValueError):
        cb.verified_event(db, settings, company.id, publisher.id,
                          {"type": "confirmation", "group_id": 124, "secret": state["secret"]})
    other, _ = business_and_post(db, slug="vk-callback-other")
    with pytest.raises(LookupError):
        cb.verified_event(db, settings, other.id, publisher.id,
                          {"type": "confirmation", "group_id": 123, "secret": state["secret"]})
    assert cb.verified_event(db, settings, company.id, publisher.id,
                             {"type": "wall_reply_new", "group_id": 123,
                              "secret": state["secret"]}) == "ok"


@pytest.mark.asyncio
async def test_vk_callback_denied_manage_preserves_publishing(db, tmp_path):
    from app import vk_callbacks as cb
    company, _ = business_and_post(db, slug="vk-no-manage")
    settings = Settings(products_root=tmp_path)
    publisher = connect_community(db, settings, company.id, "123", "community-token")

    class Adapter:
        async def call(self, method, token, **params):
            assert method == "groups.getTokenPermissions"
            return {"mask": 8192}

    with pytest.raises(ValueError):
        await cb.setup_callback(db, settings, company.id, adapter=Adapter())
    assert connected(db, company.id).id == publisher.id
    assert VKStore(settings.products_root).load_token(publisher.id) == "community-token"


@pytest.mark.asyncio
async def test_vk_photo_consent_only_after_explicit_api_denial(db, tmp_path):
    from app import social_vk as vk
    from app.comments.gateway import PlatformError
    from types import SimpleNamespace
    from app.api.vk_publishing import vk_photo_settings_page

    product, _ = business_and_post(db, slug="vk-photo-consent")
    settings = Settings(_env_file=None, products_root=tmp_path,
                        social_vk_community_app_id="1234567",
                        social_vk_community_app_secret="platform-owner-secret",
                        studio_tune_usernames="owner")
    vk.connect_community(db, settings, product.id, "123456", "group-key")
    request = SimpleNamespace(state=SimpleNamespace(studio_login="owner", studio_product_ids=None))

    class Probe:
        def __init__(self, code=None):
            self.code = code
        async def call(self, method, token, **params):
            assert method == "photos.getWallUploadServer"
            assert token == "group-key"
            if self.code is not None:
                error = PlatformError("No access or transient error")
                if self.code:
                    error.vk_code = self.code
                raise error
            return {"upload_url": "https://pu.vk.com/upload.php"}

    def has_consent_button():
        html = vk_photo_settings_page(product.id, request, db=db, settings=settings).body.decode()
        return f"/studio/products/{product.id}/vk/photo-oauth" in html

    assert not has_consent_button()
    assert await vk.assess_photo_access(db, settings, product.id, adapter=Probe()) == "community"
    assert not has_consent_button()
    assert await vk.assess_photo_access(db, settings, product.id, adapter=Probe(0)) == "unverified"
    assert not has_consent_button()
    assert await vk.assess_photo_access(db, settings, product.id, adapter=Probe(27)) == "consent_required"
    assert has_consent_button()


def test_vk_extra_media_consent_is_bound_to_existing_group(db, tmp_path):
    from app import social_vk as vk
    from urllib.parse import urlsplit, parse_qs
    product, _ = business_and_post(db, slug="vk-media-consent-state")
    settings = Settings(_env_file=None, products_root=tmp_path,
                        social_vk_community_app_id="1234567",
                        social_vk_community_app_secret="platform-owner-secret")
    row = vk.connect_community(db, settings, product.id, "123456", "group-key")
    url, cookie = vk.begin_photo_oauth(settings, vk.connected(db, product.id), owner_login="owner")
    query = parse_qs(urlsplit(url).query)
    assert query["scope"] == ["photos,video,wall,groups"]
    assert "group_ids" not in query
    assert "client_secret" not in query
    data = vk.read_photo_oauth_cookie(settings, cookie, query["state"][0])
    assert data["connection_id"] == str(row.id)
    assert data["group_id"] == "123456"
    assert data["owner_login"] == "owner"
    with pytest.raises(ValueError):
        vk.read_photo_oauth_cookie(settings, cookie, "wrong")


@pytest.mark.asyncio
async def test_vk_wall_native_list_and_mutations_are_tenant_scoped(db, tmp_path, monkeypatch):
    from app import vk_wall as wall
    from app import social_vk as vk
    product, _ = business_and_post(db, slug="vk-wall-management")
    settings = Settings(_env_file=None, products_root=tmp_path)
    publisher = vk.connect_community(db, settings, product.id, "123456", "group-key")
    item = {"owner_id": -123456, "id": 17, "post_type": "post", "text": "Old",
            "attachments": [], "can_edit": 1, "can_delete": 1}
    calls = []

    class API:
        async def call(self, method, token, **kwargs):
            calls.append((method, token, kwargs))
            if method == "wall.get":
                assert kwargs["domain"] == "club123456"
                return {"items": [dict(item)], "count": 1}
            if method == "wall.getById":
                assert kwargs["posts"] == "-123456_17"
                return {"items": [dict(item)]}
            if method in {"wall.edit", "wall.delete"}:
                assert token == "user-key"
                assert kwargs["owner_id"] == -123456
                assert kwargs["post_id"] == 17
                return 1
            raise AssertionError(method)

    async def user_key(db, settings, channel, adapter):
        assert channel.product_id == product.id
        return "user-key"

    monkeypatch.setattr(wall, "user_wall_token", user_key)
    api = API()
    channel, rows, count = await wall.list_wall(db, settings, product.id, adapter=api)
    assert channel.id == publisher.id and count == 1
    assert rows[0]["editable"] and rows[0]["deletable"]
    rev = rows[0]["revision"]
    item["likes"] = {"count": 20}
    assert wall.revision(item) == rev
    assert await wall.change_wall(db, settings, product.id, publisher.id, 17, rev,
                                  "edit", "New", adapter=api) == "confirmed"
    assert calls[-1][0] == "wall.edit"
    assert calls[-1][2]["message"] == "New"
    with pytest.raises(ValueError):
        await wall.change_wall(db, settings, product.id, publisher.id, 17, "stale",
                               "delete", adapter=api)
    assert calls[-1][0] == "wall.getById"
    item["attachments"] = [{"type": "photo"}]
    with pytest.raises(ValueError):
        await wall.change_wall(db, settings, product.id, publisher.id, 17,
                               wall.revision(item), "edit", "New", adapter=api)
    assert calls[-1][0] == "wall.getById"
    item["owner_id"] = -654321
    with pytest.raises(ValueError):
        await wall.list_wall(db, settings, product.id, adapter=api)
    with pytest.raises(ValueError):
        await wall.change_wall(db, settings, product.id, publisher.id, 17,
                               wall.revision(item), "delete", adapter=api)
    assert calls[-1][0] == "wall.getById"


@pytest.mark.asyncio
async def test_vk_wall_service_key_is_read_only(db, tmp_path, monkeypatch):
    from app import vk_wall as wall
    from app import social_vk as vk
    product, _ = business_and_post(db, slug="vk-wall-read-only")
    settings = Settings(_env_file=None, products_root=tmp_path)
    publisher = vk.connect_community(db, settings, product.id, "123456", "group-key")
    monkeypatch.setattr(wall, "platform_service_token", lambda settings: "read-key")

    class API:
        async def call(self, method, token, **kwargs):
            assert method == "wall.get" and token == "read-key"
            return {"items": [{"owner_id": -123456, "id": 17,
                               "post_type": "post", "text": "Read only"}], "count": 1}

    channel, rows, _ = await wall.list_wall(db, settings, product.id, adapter=API())
    assert not rows[0]["editable"] and not rows[0]["deletable"]
    with pytest.raises(ValueError):
        await wall.change_wall(db, settings, product.id, publisher.id, 17,
                               rows[0]["revision"], "delete", adapter=API())


@pytest.mark.asyncio
async def test_shared_vk_publish_uses_verified_media_and_rejects_foreign_destination(db, tmp_path, monkeypatch):
    from app import vk_media
    from app.content.revisions import source_fingerprint
    product, _ = business_and_post(db, slug="vk-shared-media")
    other, _ = business_and_post(db, slug="vk-shared-other")
    settings = Settings(products_root=tmp_path, content_vk_autopost_enabled=True)
    channel = connect_community(db, settings, product.id, "123456", "community-key")
    other_channel = connect_community(db, settings, other.id, "234567", "foreign-key")
    source = Artifact(product_id=product.id, kind="generated_image", title="Готовое фото",
                      status="draft", content="{}")
    db.add(source)
    db.commit()
    path = tmp_path / "test.png"
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"test-media")
    monkeypatch.setattr(vk_media, "media_path", lambda *a: path)
    digest = vk_media.file_hash(path, video=False)
    when = datetime.now(timezone.utc) + timedelta(seconds=2)
    args = (db, settings, product.id, source.id)
    with pytest.raises(ValueError):
        vk_media.schedule_media(*args, other_channel.id, "image", when, "", source_fingerprint(source), digest)
    with pytest.raises(ValueError):
        vk_media.schedule_media(*args, channel.id, "image", when, "", source_fingerprint(source), "stale")
    pub = vk_media.schedule_media(*args, channel.id, "image", when, "", source_fingerprint(source), digest)
    with pytest.raises(ValueError):
        vk_media.schedule_media(*args, channel.id, "image", when, "", source_fingerprint(source), digest)
    # Change the approved bytes after confirmation: no remote calls permitted.
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"changed-media")
    async def never_send(*args):
        pytest.fail("Changed media must not be published")
    assert await deliver_once(lambda: sessions(db), settings, sender=never_send,
                              now=when + timedelta(seconds=1)) == 1
    db.refresh(pub)
    assert pub.status == "failed_before_send"


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["video", "story"])
async def test_vk_native_media_upload_protocol(mode, tmp_path):
    import httpx
    from app import vk_media
    path = tmp_path / ("video.mp4" if mode == "video" else "story.png")
    path.write_bytes((b"\x00\x00\x00\x18ftypisom" if mode == "video" else
                      b"\x89PNG\r\n\x1a\n") + b"mock-media")
    data = {"media_sha256": vk_media.file_hash(path, video=mode == "video"),
            "media_title": "Видео", "text": ""}
    calls = []
    class API:
        async def call(self, method, token, **params):
            assert token == "secret-key"
            calls.append(method)
            if method == "video.save":
                assert params["group_id"] == 123 and params["wallpost"] == 0
                return {"owner_id": -123, "video_id": 42, "upload_url": "https://pu.vk.com/upload"}
            if method == "stories.getPhotoUploadServer":
                assert params["group_id"] == 123
                return {"upload_url": "https://pu.vk.com/upload"}
            if method == "stories.save":
                assert params["upload_results"] == "signed-result"
                return {"items": [{"owner_id": -123, "id": 42}], "count": 1}
            raise AssertionError(method)
    def handler(request):
        assert request.url.host == "pu.vk.com"
        assert "authorization" not in request.headers
        assert b"secret-key" not in request.content
        assert (b'name="video_file"' if mode == "video" else b'name="file"') in request.content
        payload = ({"video_id": 42, "owner_id": -123, "size": 1234} if mode == "video"
                   else {"response": {"upload_result": "signed-result"}})
        return httpx.Response(200, json=payload)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        ref = await vk_media.upload(API(), "secret-key", "123", mode, path, data, client=client)
    assert ref == f"vk:{mode}-123_42"
    assert calls == (["video.save"] if mode == "video" else
                     ["stories.getPhotoUploadServer", "stories.save"])
    with pytest.raises(ValueError):
        vk_media.upload_url("https://vk.com.attacker.example/upload")


def test_shared_vk_publish_confirmation_shows_destination_and_digest(db, tmp_path):
    from app.api.vk_publishing import vk_publish_source
    from types import SimpleNamespace
    product, post = business_and_post(db, slug="vk-common-confirm")
    settings = Settings(products_root=tmp_path, content_vk_autopost_enabled=True)
    ch = connect_community(db, settings, product.id, "123456", "private-key")
    page = vk_publish_source(product.id, post.id, SimpleNamespace(), db=db, settings=settings)
    html = page.body.decode()
    assert 'name="connection_id"' in html
    assert str(ch.id) in html
    assert 'name="source_digest"' in html
    assert "Опубликовать сейчас" in html
    assert "private-key" not in html


@pytest.mark.asyncio
async def test_vk_publish_chooses_between_two_connected_groups_without_replacing_primary(db, tmp_path):
    from app.social_vk import connected_options
    from app.vk_media import schedule_media
    from app.content.revisions import source_fingerprint
    from app.api.vk_publishing import vk_publish_source
    from types import SimpleNamespace
    product, post = business_and_post(db, slug="vk-multi-destination")
    settings = Settings(products_root=tmp_path, content_vk_autopost_enabled=True)
    primary = connect_community(db, settings, product.id, "123456", "primary-key")
    second = connect_community(db, settings, product.id, "234567", "secondary-key", additional=True)
    assert connected(db, product.id).id == primary.id
    assert {x.id for x in connected_options(db, product.id)} == {primary.id, second.id}
    assert VKStore(settings.products_root).load_token(primary.id) == "primary-key"
    html = vk_publish_source(product.id, post.id, SimpleNamespace(), db=db, settings=settings).body.decode()
    assert f'value="{primary.id}"' in html and f'value="{second.id}"' in html
    when = datetime.now(timezone.utc) + timedelta(seconds=3)
    args = (db, settings, product.id, post.id)
    first = schedule_media(*args, primary.id, "post", when, "", source_fingerprint(post), "")
    other = schedule_media(*args, second.id, "post", when, "", source_fingerprint(post), "")
    assert first.id != other.id
    with pytest.raises(ValueError):
        schedule_media(*args, second.id, "post", when, "", source_fingerprint(post), "")
    sent = []
    async def send(group, body, guid):
        sent.append(group)
        return 42
    for _ in range(2):
        assert await deliver_once(lambda: sessions(db), settings, sender=send,
                                  now=when + timedelta(seconds=1)) == 1
    assert sorted(sent) == ["123456", "234567"]
    assert first.external_reference == "vk:-123456_42"
    assert other.external_reference == "vk:-234567_42"


@pytest.mark.asyncio
async def test_vk_review_key_rotation_retires_only_replaced_group_media(db, tmp_path):
    from app import social_vk as vk
    product, _ = business_and_post(db, slug="vk-review-rotation")
    settings = Settings(products_root=tmp_path)
    first = connect_community(db, settings, product.id, "123", "first-key")
    second = connect_community(db, settings, product.id, "456", "second-key", additional=True)
    for group in ("123", "456"):
        row = Artifact(product_id=product.id, kind="vk_photo_upload_connection",
                       title="grant", status="approved", content=json.dumps({"group_id": group}))
        db.add(row)
        db.flush()
        VKStore(settings.products_root).save_token(row.id, "user-" + group)
    db.commit()
    old = vk.photo_upload_connection(db, product.id, "123")
    kept = vk.photo_upload_connection(db, product.id, "456")
    connect_community(db, settings, product.id, "123", "rotated-key")
    assert vk.photo_upload_connection(db, product.id, "123") is None
    assert vk.photo_upload_connection(db, product.id, "456").id == kept.id
    assert VKStore(settings.products_root).load_token(kept.id) == "user-456"
    assert not VKStore(settings.products_root).path(old.id).exists()
    assert vk.connected(db, product.id, first.id) is None
    assert vk.connected(db, product.id, second.id) is not None


def test_vk_review_same_image_can_publish_to_wall_and_story(db, tmp_path, monkeypatch):
    from app import vk_media
    from app.content.revisions import source_fingerprint
    product, _ = business_and_post(db, slug="vk-review-formats")
    settings = Settings(products_root=tmp_path)
    ch = connect_community(db, settings, product.id, "123", "group-key")
    source = Artifact(product_id=product.id, kind="generated_image", title="Image",
                      status="draft", content="{}")
    db.add(source)
    db.commit()
    path = tmp_path / "frame.png"
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + b"test-media")
    monkeypatch.setattr(vk_media, "media_path", lambda *a: path)
    when = datetime.now(timezone.utc) + timedelta(seconds=10)
    args = (db, settings, product.id, source.id, ch.id)
    tail = (when, "", source_fingerprint(source), vk_media.file_hash(path, video=False))
    image = vk_media.schedule_media(*args, "image", *tail)
    story = vk_media.schedule_media(*args, "story", *tail)
    assert image.id != story.id
    for mode in ("story", "image"):
        with pytest.raises(ValueError):
            vk_media.schedule_media(*args, mode, *tail)


@pytest.mark.asyncio
async def test_vk_review_video_upload_is_processing_not_published(db, tmp_path, monkeypatch):
    from app import vk_media, vk_wall
    from app.content.revisions import source_fingerprint
    product, _ = business_and_post(db, slug="vk-review-video-state")
    settings = Settings(products_root=tmp_path, content_vk_autopost_enabled=True)
    ch = connect_community(db, settings, product.id, "123", "group-key")
    attach_video_user_grant(db, settings, product.id, "123")
    source = Artifact(product_id=product.id, kind="video_render", title="Video",
                      status="awaiting_approval", content="{}")
    db.add(source)
    db.commit()
    path = tmp_path / "video.mp4"
    path.write_bytes(b"\x00\x00\x00\x18ftypisom" + b"mock-media")
    monkeypatch.setattr(vk_media, "media_path", lambda *a: path)
    when = datetime.now(timezone.utc) + timedelta(seconds=2)
    pub = vk_media.schedule_media(db, settings, product.id, source.id, ch.id, "video",
                                  when, "", source_fingerprint(source),
                                  vk_media.file_hash(path, video=True))
    calls = []
    async def user_token(*args, **kwargs):
        return "user-key"
    async def upload(adapter, token, group, mode, media_file, data):
        assert token == "user-key" and group == "123" and mode == "video"
        calls.append(group)
        return "vk:video-123_42"
    monkeypatch.setattr(vk_wall, "video_publish_token", user_token)
    monkeypatch.setattr(vk_media, "upload", upload)
    assert await deliver_once(lambda: sessions(db), settings, now=when + timedelta(seconds=1)) == 1
    db.refresh(pub)
    assert pub.status == "processing"
    assert pub.published_at is None
    assert pub.external_reference == "vk:video-123_42"
    assert await deliver_once(lambda: sessions(db), settings, now=when + timedelta(seconds=2)) == 0
    assert calls == ["123"]



def attach_video_user_grant(db, settings, product_id, group, *, token="user-key", expires_at=None):
    row = Artifact(product_id=product_id, kind="vk_photo_upload_connection",
                   title="Test grant", status="approved",
                   content=json.dumps({"group_id": group, "expires_at": expires_at}))
    db.add(row)
    db.flush()
    VKStore(settings.products_root).save_token(row.id, token)
    db.commit()
    return row


@pytest.mark.asyncio
async def test_vk_video_scope_preflight_is_read_only_and_tenant_scoped(db, tmp_path):
    from app.vk_wall import video_publish_token, VKVideoAccessError
    product, _ = business_and_post(db, slug="video-scope")
    other, _ = business_and_post(db, slug="video-scope-other")
    settings = Settings(products_root=tmp_path)
    record = connect_community(db, settings, product.id, "123", "group-key")
    ch = connected(db, product.id, record.id)
    attach_video_user_grant(db, settings, other.id, "123")
    calls = []
    class Adapter:
        mask = 0
        async def call(self, method, token, **params):
            assert token == "user-key"
            calls.append(method)
            if method == "groups.getById":
                assert params == {"group_id": "123", "fields": "is_admin,admin_level"}
                return {"groups": [{"id": 123, "is_admin": 1, "admin_level": 2}]}
            assert method == "account.getAppPermissions"
            return self.mask
    adapter = Adapter()
    with pytest.raises(VKVideoAccessError, match="пользовательский доступ"):
        await video_publish_token(db, settings, ch, adapter=adapter)
    assert calls == []
    grant = attach_video_user_grant(db, settings, product.id, "123")
    with pytest.raises(VKVideoAccessError) as err:
        await video_publish_token(db, settings, ch, adapter=adapter)
    assert err.value.code == "video_scope_missing"
    adapter.mask = True  # bool is not a permission mask
    with pytest.raises(VKVideoAccessError) as err:
        await video_publish_token(db, settings, ch, adapter=adapter)
    assert err.value.code == "video_access_unverified"
    adapter.mask = 16 | 4 | 8192
    assert await video_publish_token(db, settings, ch, adapter=adapter) == "user-key"
    assert calls == ["groups.getById", "account.getAppPermissions"] * 3
    grant.content = json.dumps({"group_id": "123", "expires_at":
                               (datetime.now(timezone.utc)+timedelta(minutes=1)).isoformat()})
    db.commit()
    with pytest.raises(VKVideoAccessError) as err:
        await video_publish_token(db, settings, ch, adapter=adapter,
                                  when=datetime.now(timezone.utc)+timedelta(hours=1))
    assert err.value.code == "video_user_expired"
    assert len(calls) == 6


@pytest.mark.asyncio
async def test_missing_video_access_blocks_get_post_and_queue(db, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from app import vk_media
    from app.api import vk_publishing as ui
    from app.content.revisions import source_fingerprint
    from app.vk_wall import VKVideoAccessError
    from sqlalchemy import func
    company, _ = business_and_post(db, slug="video-missing-access")
    settings = Settings(products_root=tmp_path, content_vk_autopost_enabled=True)
    connection = connect_community(db, settings, company.id, "123", "group-key")
    source = Artifact(product_id=company.id, kind="video_render", title="Video",
                      status="awaiting_approval", content="{}")
    db.add(source)
    db.commit()
    path = tmp_path / "video.mp4"
    path.write_bytes(b"\x00\x00\x00\x18ftypisom" + b"mock-media")
    monkeypatch.setattr(vk_media, "media_path", lambda *a: path)
    request = SimpleNamespace(state=SimpleNamespace())
    fields = {"mode": "now", "media_mode": "video", "confirmed": "yes",
              "connection_id": str(connection.id), "message": "Сохранить подпись",
              "source_digest": source_fingerprint(source), "file_hash": vk_media.file_hash(path, video=True)}
    async def form(request):
        return fields
    monkeypatch.setattr(ui, "_studio_form", form)
    html = ui.vk_publish_source(company.id, source.id, request, db=db, settings=settings).body.decode()
    assert 'value="now" class="btn primary" type="submit" disabled' in html
    assert "Настроить пользовательский доступ VK" in html
    assert "Для видео подключите пользовательский доступ" in html
    response = await ui.vk_publish_source_submit(company.id, source.id, request, db=db, settings=settings)
    assert response.status_code == 422
    assert "Сохранить подпись" in response.body.decode()
    assert db.scalar(select(func.count()).select_from(Publication).where(Publication.product_id==company.id)) == 0
    with pytest.raises(VKVideoAccessError):
        vk_media.schedule_media(db, settings, company.id, source.id, connection.id, "video",
            datetime.now(timezone.utc)+timedelta(seconds=1), "", fields["source_digest"], fields["file_hash"])
    attach_video_user_grant(db, settings, company.id, "123")
    async def scope_missing(*a, **k):
        raise VKVideoAccessError("video_scope_missing")
    monkeypatch.setattr(ui, "video_publish_token", scope_missing)
    response = await ui.vk_publish_source_submit(company.id, source.id, request, db=db, settings=settings)
    assert response.status_code == 422 and "разрешение на видеозаписи" in response.body.decode()
    assert db.scalar(select(func.count()).select_from(Publication).where(Publication.product_id==company.id)) == 0
    async def allowed(*a, **k):
        return "user-key"
    monkeypatch.setattr(ui, "video_publish_token", allowed)
    response = await ui.vk_publish_source_submit(company.id, source.id, request, db=db, settings=settings)
    assert response.status_code == 303 and "done=scheduled" in response.headers["location"]
    pub = db.scalar(select(Publication).where(Publication.product_id==company.id))
    assert pub.status == "scheduled"
    again = await ui.vk_publish_source_submit(company.id, source.id, request, db=db, settings=settings)
    assert again.status_code == 303 and "error=media_publish_failed" in again.headers["location"]
    assert db.scalar(select(func.count()).select_from(Publication).where(Publication.product_id==company.id)) == 1
    # Revocation after enqueue is checked again by the worker, before video.save.
    from app.social_vk import photo_upload_connection
    grant = photo_upload_connection(db, company.id, "123")
    grant.status = "rejected"
    db.commit()
    assert await deliver_once(lambda: sessions(db), settings,
                              now=datetime.now(timezone.utc)+timedelta(seconds=3)) == 1
    db.refresh(pub)
    assert pub.status == "failed_before_send"
    issue = db.scalar(select(Artifact).where(Artifact.product_id==company.id,
                                           Artifact.kind=="vk_publish_issue"))
    assert json.loads(issue.content)["code"] == "video_user_missing"


def test_vk_result_notifications_are_scoped_and_change_on_verification(db, tmp_path):
    from app.api.content_studio_activity import notice_items
    from app.content.notice_reads import mark_read, read_ids
    company, post = business_and_post(db, slug="vk-notice")
    other, other_post = business_and_post(db, slug="vk-notice-other")
    settings = Settings(products_root=tmp_path)
    current = Publication(product_id=company.id, artifact_id=post.id, channel="vk", status="processing")
    failed = Publication(product_id=company.id, artifact_id=post.id, channel="vk", status="failed_before_send")
    queued = Publication(product_id=company.id, artifact_id=post.id, channel="vk", status="scheduled")
    alien = Publication(product_id=other.id, artifact_id=other_post.id, channel="vk", status="published")
    db.add_all([current, failed, queued, alien]); db.flush()
    db.add(Artifact(product_id=company.id, kind="vk_publish_issue", status="approved", title="VK upload " + str(failed.id),
                    content=json.dumps({"publication_id": str(failed.id), "reason": "Подключите доступ к видео"})))
    db.commit()
    notes = notice_items(db, company.id)
    assert len(notes) == 2
    assert any("Подключите доступ к видео" in n["text"] and n["kind"]=="error" for n in notes)
    pending = next(n for n in notes if n["resource_status"]=="Обработка VK")
    assert mark_read(settings, company.id, [pending["id"]]) == 1
    current.status = "published"; db.commit()
    result=next(n for n in notice_items(db, company.id) if n["resource_status"]=="Опубликовано")
    assert result["id"] not in read_ids(settings, company.id)
    assert result["id"] != pending["id"] and result["kind"]=="success"
    assert all(n["url"] == f"/studio/products/{company.id}/vk" for n in notice_items(db, company.id))
    assert len(notice_items(db, other.id)) == 1


@pytest.mark.asyncio
async def test_vk_video_oauth_scope_before_replace_and_return_to_selected_video(db, tmp_path, monkeypatch):
    from http.cookies import SimpleCookie
    from types import SimpleNamespace
    from urllib.parse import urlsplit, parse_qs
    from app import social_vk as vk
    from app.api import vk_publishing as ui
    from app.vk_wall import VKVideoAccessError
    product, _ = business_and_post(db, slug="vk-video-reviewed-oauth")
    outsider, _ = business_and_post(db, slug="vk-video-reviewed-other")
    settings = Settings(_env_file=None, products_root=tmp_path,
                        social_vk_community_app_id="1234567",
                        social_vk_community_app_secret="fixture-secret")
    primary = connect_community(db, settings, product.id, "123", "primary-key")
    second = connect_community(db, settings, product.id, "456", "second-key", additional=True)
    old = attach_video_user_grant(db, settings, product.id, "456", token="old-key")
    primary_grant = attach_video_user_grant(db, settings, product.id, "123", token="primary-user")
    source = Artifact(product_id=product.id, kind="video_render", title="Video", status="approved", content="{}")
    alien = Artifact(product_id=outsider.id, kind="video_render", title="Other", status="approved", content="{}")
    db.add_all([source, alien]); db.commit()
    fields = {"connection_id": str(second.id), "media_mode": "video", "source_id": str(source.id)}
    request = SimpleNamespace(state=SimpleNamespace(studio_login="owner", studio_product_ids=None), cookies={})
    async def form(request):
        return fields
    async def unverified(*args, **kwargs):
        raise VKVideoAccessError("video_access_unverified")
    monkeypatch.setattr(ui, "_studio_form", form)
    monkeypatch.setattr(ui, "_can_begin_community_oauth", lambda *a: True)
    monkeypatch.setattr(ui, "video_publish_token", unverified)
    class Provider:
        mask = 4 | 8192
        async def call(self, method, token, **params):
            assert token == "new-key"
            if method == "groups.getById":
                assert params["group_id"] == "456"
                return {"groups": [{"id": 456, "is_admin": 1, "admin_level": 3}]}
            if method == "photos.getWallUploadServer":
                assert params["group_id"] == 456
                return {"upload_url": "https://pu.vk.com/upload.php"}
            assert method == "account.getAppPermissions"
            return self.mask
    provider = Provider()
    calls = []
    async def exchange(settings, *, code):
        calls.append(code)
        return {"access_token": "new-key", "user_id": 123, "expires_in": 0}
    monkeypatch.setattr(vk, "_legacy_oauth_token", exchange)
    monkeypatch.setattr(vk, "VKAdapter", lambda *a: provider)

    async def start():
        result = await ui.vk_photo_oauth_start(product.id, request, db=db, settings=settings)
        assert result.status_code == 303 and result.headers["location"].startswith("https://oauth.vk.com/")
        state = parse_qs(urlsplit(result.headers["location"]).query)["state"][0]
        cookie = SimpleCookie()
        cookie.load(result.headers["set-cookie"])
        request.cookies[vk.GROUP_OAUTH_COOKIE] = cookie[vk.GROUP_OAUTH_COOKIE].value
        return state
    state = await start()  # even "unverified" permits explicit reconnection
    signed = vk.read_photo_oauth_cookie(settings, request.cookies[vk.GROUP_OAUTH_COOKIE], state)
    assert signed["video"] is True and signed["source_id"] == str(source.id)
    assert signed["connection_id"] == str(second.id)
    # A cancellation must return to the same material and not exchange a code.
    cancelled = await ui.vk_group_callback(request, state=state, error="access_denied", db=db, settings=settings)
    assert f"/publish/{source.id}?" in cancelled.headers["location"]
    assert "error=video_oauth_cancelled" in cancelled.headers["location"] and calls == []
    state = await start()
    failure = await ui.vk_group_callback(request, state=state, code="fakecode", db=db, settings=settings)
    assert f"/publish/{source.id}?" in failure.headers["location"]
    assert "error=video_scope_missing" in failure.headers["location"]
    assert "connection_id="+str(second.id) in failure.headers["location"]
    assert vk.photo_upload_connection(db, product.id, "456").id == old.id
    assert VKStore(settings.products_root).load_token(old.id) == "old-key"
    provider.mask |= 16
    state = await start()
    success = await ui.vk_group_callback(request, state=state, code="fakecode", db=db, settings=settings)
    assert f"/publish/{source.id}?" in success.headers["location"]
    assert "done=video_access_checked" in success.headers["location"]
    new = vk.photo_upload_connection(db, product.id, "456")
    assert new.id != old.id and VKStore(settings.products_root).load_token(new.id) == "new-key"
    assert vk.photo_upload_connection(db, product.id, "123").id == primary_grant.id
    assert connected(db, product.id).id == primary.id
    assert not db.scalars(select(Publication).where(Publication.product_id == product.id)).all()
    # A crafted source ID in a form can never redirect to another tenant.
    fields["source_id"] = str(alien.id)
    state = await start()
    signed = vk.read_photo_oauth_cookie(settings, request.cookies[vk.GROUP_OAUTH_COOKIE], state)
    assert "source_id" not in signed
    assert ui._vk_media_location(db, product.id, second.id, video=True, source_id=alien.id).startswith(
        f"/studio/products/{product.id}/vk/settings?")


@pytest.mark.asyncio
async def test_vk_manual_video_key_requires_video_before_replacing_photo_grant(db, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from app import social_vk as vk
    from app.api import vk_publishing as ui
    company, _ = business_and_post(db, slug="vk-manual-video-reviewed")
    settings = Settings(_env_file=None, products_root=tmp_path)
    connection = connect_community(db, settings, company.id, "123", "group-key")
    grant = attach_video_user_grant(db, settings, company.id, "123", token="old-user")
    source = Artifact(product_id=company.id, kind="video_render", title="Video", status="approved", content="{}")
    db.add(source); db.commit()
    fields = {"connection_id": str(connection.id), "media_mode": "video", "source_id": str(source.id),
              "access_token": "new-user"}
    request = SimpleNamespace(state=SimpleNamespace(studio_login="owner"))
    async def form(request):
        return fields
    monkeypatch.setattr(ui, "_studio_form", form)
    class Provider:
        mask = 4 | 8192
        async def call(self, method, token, **params):
            assert token == "new-user"
            if method == "groups.getById":
                return [{"id":123,"is_admin":1,"admin_level":2}]
            if method == "photos.getWallUploadServer":
                return {"upload_url":"https://pu.vk.com/upload.php"}
            assert method == "account.getAppPermissions"
            return self.mask
    provider = Provider()
    monkeypatch.setattr(vk, "VKAdapter", lambda *a: provider)
    result = await ui.vk_video_settings(company.id, request, db=db)
    assert all(value in result.headers["location"] for value in ("media_mode=video", "source_id="+str(source.id), "connection_id="+str(connection.id)))
    markup = ui.vk_photo_settings_page(company.id, request, connection_id=str(connection.id),
        source_id=str(source.id), media_mode="video", db=db, settings=settings).body.decode()
    assert "Проверить и сохранить доступ к видео" in markup and 'name="media_mode" value="video"' in markup
    denied = await ui.vk_connect_photo_key(company.id, request, db=db, settings=settings)
    assert "error=video_scope_missing" in denied.headers["location"]
    assert "source_id="+str(source.id) in denied.headers["location"]
    assert vk.photo_upload_connection(db, company.id, "123").id == grant.id
    provider.mask |= 16
    ok = await ui.vk_connect_photo_key(company.id, request, db=db, settings=settings)
    assert f"/publish/{source.id}?" in ok.headers["location"]
    assert "done=video_access_checked" in ok.headers["location"]
    assert vk.photo_upload_connection(db, company.id, "123").id != grant.id
    assert not db.scalars(select(Publication).where(Publication.product_id==company.id)).all()


@pytest.mark.asyncio
async def test_vk_video_grant_rotation_rejects_queue_after_preflight(db, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from app import vk_media
    from app.api import vk_publishing as ui
    from app.content.revisions import source_fingerprint
    company, _ = business_and_post(db, slug="vk-video-review-race")
    settings = Settings(products_root=tmp_path, content_vk_autopost_enabled=True)
    connection = connect_community(db, settings, company.id, "123", "group-key")
    old = attach_video_user_grant(db, settings, company.id, "123")
    source = Artifact(product_id=company.id, kind="video_render", title="Video", status="approved", content="{}")
    db.add(source); db.commit()
    path = tmp_path / "video.mp4"
    path.write_bytes(b"\x00\x00\x00\x18ftypisom" + b"fixture")
    monkeypatch.setattr(vk_media, "media_path", lambda *a: path)
    request = SimpleNamespace(state=SimpleNamespace())
    async def form(request):
        return {"mode": "now", "media_mode": "video", "confirmed": "yes", "connection_id": str(connection.id),
                "source_digest": source_fingerprint(source), "file_hash": vk_media.file_hash(path, video=True)}
    async def checked_old(*a, **k):
        old.status = "rejected"
        attach_video_user_grant(db, settings, company.id, "123", token="new-user")
        return "user-key"
    monkeypatch.setattr(ui, "_studio_form", form)
    monkeypatch.setattr(ui, "video_publish_token", checked_old)
    result = await ui.vk_publish_source_submit(company.id, source.id, request, db=db, settings=settings)
    assert result.status_code == 422 and "изменилось во время проверки" in result.body.decode()
    assert not db.scalars(select(Publication).where(Publication.product_id == company.id)).all()


@pytest.mark.asyncio
async def test_vk_video_legacy_connection_uses_new_independent_grant(db, tmp_path, monkeypatch):
    from app import vk_wall
    from app import vk_media
    from app import social_vk as vk
    from app.content.revisions import source_fingerprint
    company, _ = business_and_post(db, slug="vk-video-legacy-new-grant")
    settings = Settings(products_root=tmp_path)
    legacy = attach_vk(db, company.id, "123")
    attach_video_user_grant(db, settings, company.id, "123", token="new-user")
    source = Artifact(product_id=company.id, kind="video_render", title="Video", status="approved", content="{}")
    db.add(source); db.commit()
    path = tmp_path / "video.mp4"
    path.write_bytes(b"\x00\x00\x00\x18ftypisom" + b"fixture")
    monkeypatch.setattr(vk_media, "media_path", lambda *a: path)
    async def obsolete(*args, **kwargs):
        pytest.fail("The old legacy credential must not be used")
    monkeypatch.setattr(vk, "active_token", obsolete)
    monkeypatch.setattr(vk_wall, "active_token", obsolete)
    class Provider:
        async def call(self, method, token, **params):
            assert token == "new-user"
            if method == "groups.getById":
                assert params["fields"] == "is_admin,admin_level"
                return [{"id":123,"is_admin":1,"admin_level":2}]
            assert method == "account.getAppPermissions"
            return 16
    monkeypatch.setattr(vk, "VKAdapter", lambda *a: Provider())
    async def upload(adapter, token, group, mode, path, data):
        assert token == "new-user" and group == "123" and mode == "video"
        return "vk:video-123_42"
    monkeypatch.setattr(vk_media, "upload", upload)
    when = datetime.now(timezone.utc) + timedelta(seconds=1)
    pub = vk_media.schedule_media(db, settings, company.id, source.id, legacy.id, "video", when, "",
        source_fingerprint(source), vk_media.file_hash(path, video=True))
    assert await deliver_once(lambda: sessions(db), settings, now=when+timedelta(seconds=1)) == 1
    db.refresh(pub)
    assert pub.status == "processing" and pub.external_reference == "vk:video-123_42"
