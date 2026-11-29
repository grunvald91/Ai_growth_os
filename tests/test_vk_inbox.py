"""Offline VK inbox tests: no provider calls or persisted message bodies."""
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.core.config import Settings
from app.models.domain import Product
from app.social_vk import connect_community
from app import vk_inbox


class API:
    def __init__(self, group=123, mask=4096, peer=42):
        self.group = group
        self.mask = mask
        self.peer = peer
        self.calls = []

    async def prove_group_key_access(self, account_id, token):
        assert account_id == str(self.group)
        assert token == "key-" + str(self.group)

    async def call(self, method, token, **params):
        self.calls.append(method)
        assert token == "key-" + str(self.group)
        if method == "groups.getTokenPermissions":
            return {"mask": self.mask}
        assert params["group_id"] == self.group
        peer = {"id": self.peer, "type": "user"}
        message = {"peer_id": self.peer, "from_id": self.peer,
                   "date": 1700000000, "text": "<script>private message</script>",
                   "out": 0, "attachments": [{"type": "photo"}]}
        if method == "messages.getConversations":
            return {"count": 1, "items": [{"conversation": {"peer": peer, "unread_count": 1},
                                          "last_message": message}]}
        if method == "messages.getConversationsById":
            return {"count": 1, "items": [{"peer": peer, "can_write": {"allowed": True}}]}
        if method == "messages.getHistory":
            return {"count": 1, "items": [message]}
        raise AssertionError(method)


def company(db, slug):
    product = Product(name=slug, slug=slug)
    db.add(product)
    db.commit()
    return product


@pytest.mark.asyncio
async def test_vk_inbox_selected_community_and_history(db, tmp_path):
    settings = Settings(products_root=tmp_path)
    product = company(db, "vk-inbox-company")
    primary = connect_community(db, settings, product.id, "123", "key-123")
    secondary = connect_community(db, settings, product.id, "456", "key-456", additional=True)
    api = API(group=456)
    channel, rows, total = await vk_inbox.conversations(db, settings, product.id, secondary.id, adapter=api)
    assert channel.id == secondary.id and total == 1 and rows[0]["peer_id"] == 42
    assert rows[0]["has_attachments"] and rows[0]["unread"] == 1
    _, messages, _ = await vk_inbox.history(db, settings, product.id, secondary.id, 42, adapter=api)
    assert messages[0]["text"] == "<script>private message</script>"
    assert api.calls == ["groups.getTokenPermissions", "messages.getConversations",
                         "groups.getTokenPermissions", "messages.getConversationsById", "messages.getHistory"]
    assert primary.id != secondary.id


@pytest.mark.asyncio
async def test_vk_inbox_rejects_foreign_connection_and_missing_permission(db, tmp_path):
    settings = Settings(products_root=tmp_path)
    product = company(db, "vk-inbox-owner")
    other = company(db, "vk-inbox-other")
    channel = connect_community(db, settings, product.id, "123", "key-123")
    api = API(mask=8192)
    with pytest.raises(LookupError):
        await vk_inbox.conversations(db, settings, other.id, channel.id, adapter=api)
    assert not api.calls
    with pytest.raises(ValueError):
        await vk_inbox.conversations(db, settings, product.id, channel.id, adapter=api)
    assert api.calls == ["groups.getTokenPermissions"]


@pytest.mark.asyncio
async def test_vk_inbox_rejects_mismatched_peer_before_reading_history(db, tmp_path):
    settings = Settings(products_root=tmp_path)
    product = company(db, "vk-inbox-peer")
    channel = connect_community(db, settings, product.id, "123", "key-123")
    api = API(peer=43)
    with pytest.raises(LookupError):
        await vk_inbox.history(db, settings, product.id, channel.id, 42, adapter=api)
    assert "messages.getHistory" not in api.calls


@pytest.mark.asyncio
async def test_vk_inbox_page_escapes_private_text_and_restricts_tenant(db, tmp_path, monkeypatch):
    from app.api.vk_publishing import vk_inbox_page
    from fastapi import HTTPException
    settings = Settings(products_root=tmp_path)
    product = company(db, "vk-inbox-html")
    channel = connect_community(db, settings, product.id, "123", "key-123")
    original = vk_inbox.conversations
    async def fake(*args, **kwargs):
        return await original(*args, **kwargs, adapter=API())
    monkeypatch.setattr(vk_inbox, "conversations", fake)
    request = SimpleNamespace(state=SimpleNamespace(studio_product_ids=[str(product.id)]))
    response = await vk_inbox_page(product.id, request, connection_id=channel.id, db=db, settings=settings)
    markup = response.body.decode()
    assert "&lt;script&gt;private message&lt;/script&gt;" in markup
    assert "<script>private message</script>" not in markup
    assert "key-123" not in markup
    assert response.headers["cache-control"] == "private, no-store"
    with pytest.raises(HTTPException) as exc:
        await vk_inbox_page(product.id, SimpleNamespace(state=SimpleNamespace(studio_product_ids=[str(uuid4())])),
                            connection_id=channel.id, db=db, settings=settings)
    assert exc.value.status_code == 404


@pytest.mark.asyncio
async def test_vk_reply_is_bound_to_dialog_and_is_single_use(db, tmp_path):
    from app.models.domain import ToolCall
    settings = Settings(products_root=tmp_path)
    product = company(db, "vk-inbox-reply")
    channel = connect_community(db, settings, product.id, "123", "key-123")
    class ReplyAPI(API):
        async def call(self, method, token, **params):
            if method == "messages.send":
                self.calls.append(method)
                assert token == "key-123" and params["group_id"] == 123
                assert params["peer_id"] == 42 and params["message"] == "private reply"
                assert 0 < params["random_id"] < 2**31
                return 77
            return await super().call(method, token, **params)
    api = ReplyAPI()
    ticket = vk_inbox.reply_ticket(settings, product.id, channel.id, 42, "owner")
    with pytest.raises(ValueError):
        await vk_inbox.send_reply(db, settings, product.id, channel.id, 43, "owner", ticket,
                                  "private reply", adapter=api)
    with pytest.raises(ValueError):
        await vk_inbox.send_reply(db, settings, product.id, channel.id, 42, "other-login", ticket,
                                  "private reply", adapter=api)
    assert not api.calls
    assert await vk_inbox.send_reply(db, settings, product.id, channel.id, 42, "owner", ticket,
                                     "private reply", adapter=api) == "sent"
    assert await vk_inbox.send_reply(db, settings, product.id, channel.id, 42, "owner", ticket,
                                     "private reply", adapter=api) == "sent"
    assert api.calls.count("messages.send") == 1
    from sqlalchemy import select
    row = db.scalar(select(ToolCall).where(ToolCall.product_id == product.id,
                                            ToolCall.tool_name == "vk_inbox"))
    assert row.status == "executed"
    assert row.request_data == {"connection_id": str(channel.id)}
    assert row.response_data is None and row.error is None


@pytest.mark.asyncio
async def test_vk_reply_unknown_is_not_retried_and_denied_write_never_sends(db, tmp_path):
    settings = Settings(products_root=tmp_path)
    product = company(db, "vk-inbox-timeout")
    channel = connect_community(db, settings, product.id, "123", "key-123")
    class TimeoutAPI(API):
        async def call(self, method, token, **params):
            if method == "messages.send":
                self.calls.append(method)
                raise OSError("timeout")
            return await super().call(method, token, **params)
    api = TimeoutAPI()
    ticket = vk_inbox.reply_ticket(settings, product.id, channel.id, 42, "owner")
    for _ in range(2):
        assert await vk_inbox.send_reply(db, settings, product.id, channel.id, 42, "owner", ticket,
                                         "answer", adapter=api) == "unknown"
    assert api.calls.count("messages.send") == 1

    class DeniedAPI(API):
        async def call(self, method, token, **params):
            response = await super().call(method, token, **params)
            if method == "messages.getConversationsById":
                response["items"][0]["can_write"]["allowed"] = False
            return response
    denied = DeniedAPI()
    ticket = vk_inbox.reply_ticket(settings, product.id, channel.id, 42, "owner")
    with pytest.raises(ValueError):
        await vk_inbox.send_reply(db, settings, product.id, channel.id, 42, "owner", ticket,
                                  "answer", adapter=denied)
    assert "messages.send" not in denied.calls
