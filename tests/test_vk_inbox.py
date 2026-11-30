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


@pytest.mark.asyncio
async def test_vk_message_callback_for_secondary_community_and_duplicate_event(db, tmp_path):
    from app import vk_callbacks as cb
    from app.social_vk import connected
    settings = Settings(products_root=tmp_path)
    product = company(db, "vk-message-events")
    primary = connect_community(db, settings, product.id, "123", "key-123")
    secondary = connect_community(db, settings, product.id, "456", "key-456", additional=True)

    class CallbackAPI:
        def __init__(self):
            self.servers = []
            self.flags = {}
        async def prove_group_key_access(self, group, token):
            assert group == "456" and token == "key-456"
        async def call(self, method, token, **params):
            assert token == "key-456"
            if method == "groups.getTokenPermissions":
                return {"mask": 262144 | 4096}
            assert params["group_id"] == "456"
            if method == "groups.getCallbackServers":
                return {"items": self.servers}
            if method == "groups.getCallbackConfirmationCode":
                return {"code": "confirm"}
            if method == "groups.addCallbackServer":
                assert params["url"] == cb.callback_url(settings, product.id, secondary.id)
                assert cb.verified_event(db, settings, product.id, secondary.id, {
                    "type": "confirmation", "group_id": 456, "secret": params["secret_key"]}) == "confirm"
                self.servers.append({"id": 2, "url": params["url"], "status": "ok",
                                     "secret_key": params["secret_key"]})
                return {"server_id": 2}
            if method == "groups.setCallbackSettings":
                self.flags = {"wall_reply_new": params["wall_reply_new"], "message_new": params["message_new"]}
                return 1
            if method == "groups.getCallbackSettings":
                return {"events": self.flags}
            raise AssertionError(method)

    api = CallbackAPI()
    assert await cb.setup_callback(db, settings, product.id, connection_id=secondary.id, adapter=api)
    ch = connected(db, product.id, secondary.id)
    state = cb.callback_state(settings, ch)
    assert state["messages_ready"] and not cb.callback_state(settings, connected(db, product.id, primary.id))
    event = {"type": "message_new", "group_id": 456, "secret": state["secret"],
             "event_id": "event-1", "object": {"message": {"text": "private-message", "peer_id": 999}}}
    assert cb.verified_event(db, settings, product.id, secondary.id, event) == "ok"
    after = cb.callback_state(settings, ch)
    assert after["message_revision"] and "private-message" not in str(after)
    assert "peer_id" not in after and "event-1" not in str(after)
    assert cb.verified_event(db, settings, product.id, secondary.id, event) == "ok"
    assert cb.callback_state(settings, ch)["message_revision"] == after["message_revision"]
    with pytest.raises(ValueError):
        cb.verified_event(db, settings, product.id, secondary.id, {**event, "secret": "wrong"})
    with pytest.raises(ValueError):
        cb.verified_event(db, settings, product.id, secondary.id, {**event, "group_id": 123})
    other = company(db, "vk-message-events-other")
    with pytest.raises(LookupError):
        cb.verified_event(db, settings, other.id, secondary.id, event)
    from app.api.vk_callbacks import inbox_events
    request = SimpleNamespace(state=SimpleNamespace(studio_product_ids=[str(product.id)]))
    response = inbox_events(product.id, secondary.id, request, db=db, settings=settings)
    import json
    assert json.loads(response.body) == {"ready": True, "revision": after["message_revision"]}
    assert response.headers["cache-control"] == "private, no-store"
    from fastapi import HTTPException
    with pytest.raises(HTTPException):
        inbox_events(other.id, secondary.id, request, db=db, settings=settings)


@pytest.mark.asyncio
async def test_vk_combined_inbox_keeps_communities_separate_and_reports_partial_failure(db, tmp_path):
    settings = Settings(products_root=tmp_path)
    product = company(db, "vk-combined")
    other = company(db, "vk-combined-other")
    first = connect_community(db, settings, product.id, "123", "key-123", name="First")
    second = connect_community(db, settings, product.id, "456", "key-456", name="Second", additional=True)
    broken = connect_community(db, settings, product.id, "789", "key-789", name="Broken", additional=True)
    connect_community(db, settings, other.id, "999", "key-999")
    seen = []

    class CombinedAPI(API):
        async def call(self, method, token, **params):
            result = await super().call(method, token, **params)
            if method == "messages.getConversations":
                assert params["filter"] == "unread"
                result["items"][0]["last_message"]["date"] += self.group
            return result

    def factory(channel):
        seen.append(channel.account_id)
        return CombinedAPI(group=int(channel.account_id), mask=0 if channel.account_id == "789" else 4096)

    rows, coverage, failures, total = await vk_inbox.combined_inbox(
        db, settings, product.id, unread_only=True, adapter_factory=factory)
    assert total == 3 and set(seen) == {"123", "456", "789"}
    assert [r["connection_id"] for r in rows] == [second.id, first.id]
    assert [r["peer_id"] for r in rows] == [42, 42]
    assert len(coverage) == 2 and [ch.id for ch in failures] == [broken.id]
    with pytest.raises(ValueError):
        await vk_inbox.combined_inbox(db, settings, product.id, group_offset=8, adapter_factory=factory)


@pytest.mark.asyncio
async def test_vk_combined_page_safe_links_partial_coverage_and_unread_filter(db, tmp_path, monkeypatch):
    from app.api.vk_publishing import vk_combined_inbox_page
    from app.api.vk_callbacks import all_inbox_events
    from app import vk_callbacks as cb
    from fastapi import HTTPException
    settings = Settings(products_root=tmp_path)
    product = company(db, "vk-combined-page")
    ch = connect_community(db, settings, product.id, "123", "key-123", name="<script>group</script>")
    bad = connect_community(db, settings, product.id, "456", "key-456", additional=True)
    cb._save(settings, ch, {"messages_ready": True, "message_revision": "a"})
    request = SimpleNamespace(state=SimpleNamespace(studio_product_ids=[str(product.id)]))
    original = vk_inbox.combined_inbox
    async def fake(*args, **kwargs):
        assert kwargs["unread_only"]
        return await original(*args, **kwargs, adapter_factory=lambda c: API(
            group=int(c.account_id), mask=4096 if c.id == ch.id else 0))
    monkeypatch.setattr(vk_inbox, "combined_inbox", fake)
    response = await vk_combined_inbox_page(product.id, request, unread=True, db=db, settings=settings)
    markup = response.body.decode()
    assert "&lt;script&gt;group&lt;/script&gt;" in markup
    assert "&lt;script&gt;private message&lt;/script&gt;" in markup
    assert f"connection_id={ch.id}&amp;peer_id=42" in markup
    assert "Лента неполная" in markup
    assert f"connection_id={bad.id}" in markup
    assert "key-123" not in markup
    assert response.headers["cache-control"] == "private, no-store"
    initial = all_inbox_events(product.id, request, db=db, settings=settings)
    cb._save(settings, ch, {"messages_ready": True, "message_revision": "b"})
    updated = all_inbox_events(product.id, request, db=db, settings=settings)
    import json
    a, b = json.loads(initial.body), json.loads(updated.body)
    assert a["ready"] and a["ready_count"] == 1 and a["total"] == 2
    assert a["revision"] != b["revision"]
    with pytest.raises(HTTPException):
        all_inbox_events(product.id, SimpleNamespace(state=SimpleNamespace(studio_product_ids=[])),
                         db=db, settings=settings)


@pytest.mark.asyncio
async def test_vk_consultation_uses_reviewed_context_and_never_sends(db, tmp_path, monkeypatch):
    from app import vk_consultant as vc
    from app.comments.contracts import AgentSettings, Fact
    from app.llm.schemas import LLMResponse, LLMUsage
    from app.models.domain import ToolCall, CostRecord
    from sqlalchemy import select
    import json
    settings = Settings(products_root=tmp_path)
    product = company(db, "vk-consultation")
    channel = connect_community(db, settings, product.id, "123", "key-123")
    config = AgentSettings(facts=[Fact(id="price", text="Стрижка 1000 рублей")])
    monkeypatch.setattr(vc.CommentService, "knowledge", lambda self, pid: (
        [f.model_dump() for f in config.facts], "profile-digest", config, None))
    api = API()
    class LLM:
        async def generate(self, request):
            from app.consultant_playbook import consultation_guidance
            assert request.system_prompt.count(consultation_guidance()) == 1
            assert "только черновик" in request.system_prompt
            payload = json.loads(request.messages[0].content)
            assert payload["facts"][0]["id"] == "price"
            assert payload["booking_catalog"]["status"] == "not_linked"
            assert "организация работает без BookingBot" in request.system_prompt
            assert "customer@example.com" not in request.messages[0].content
            assert "+7 999 123 45 67" not in request.messages[0].content
            assert "key-123" not in request.messages[0].content
            assert "private message" not in request.messages[0].content
            return LLMResponse(model="test", usage=LLMUsage(input_tokens=100, output_tokens=20),
                content=json.dumps({"intent":"question","action":"draft","reply":"Стрижка стоит 1000 рублей.",
                                    "reason":"Подтвержденная цена","used_fact_ids":["price"],"missing_information":[]}))
    ticket = vk_inbox.reply_ticket(settings, product.id, channel.id, 42, "owner", kind=vc.DRAFT_KIND)
    with pytest.raises(ValueError):
        await vk_inbox.send_reply(db, settings, product.id, channel.id, 42, "owner", ticket, "test", adapter=api)
    result = await vc.draft_reply(db, settings, product.id, channel.id, 42, "owner", ticket,
                                  "Сколько стоит стрижка? customer@example.com +7 999 123 45 67",
                                  llm=LLM(), adapter=api)
    assert result.action == "draft"
    assert "messages.send" not in api.calls
    call = db.scalar(select(ToolCall).where(ToolCall.product_id == product.id, ToolCall.operation == "consultation"))
    assert call.status == "executed" and call.response_data is None
    assert "стрижка" not in str(call.request_data) and "42" not in call.request_data
    cost = db.scalar(select(CostRecord).where(CostRecord.tool_call_id == call.id))
    assert cost.input_tokens == 100 and cost.details["cost_known"] is False
    with pytest.raises(ValueError):
        await vc.draft_reply(db, settings, product.id, channel.id, 42, "owner", ticket,
                             "repeat", llm=LLM(), adapter=api)


@pytest.mark.asyncio
async def test_vk_consultation_complaint_requires_review_and_unknown_fact_rejected(db, tmp_path, monkeypatch):
    from app import vk_consultant as vc
    from app.comments.contracts import AgentSettings
    from app.llm.schemas import LLMResponse
    import json
    settings = Settings(products_root=tmp_path)
    product = company(db, "vk-consultation-review")
    channel = connect_community(db, settings, product.id, "123", "key-123")
    monkeypatch.setattr(vc.CommentService, "knowledge", lambda self, pid: (
        [{"id":"rule","text":"Передать жалобу администратору"}], "digest", AgentSettings(), None))
    class LLM:
        def __init__(self, fact):
            self.fact = fact
        async def generate(self, request):
            return LLMResponse(model="test", content=json.dumps({
                "intent":"question","action":"draft","reply":"Передам вопрос администратору.",
                "reason":"rule","used_fact_ids":[self.fact],"missing_information":[]}))
    ticket = vk_inbox.reply_ticket(settings, product.id, channel.id, 42, "owner", kind=vc.DRAFT_KIND)
    result = await vc.draft_reply(db, settings, product.id, channel.id, 42, "owner", ticket,
                                  "Требую возврат", llm=LLM("rule"), adapter=API())
    assert result.action == "human_review"
    ticket = vk_inbox.reply_ticket(settings, product.id, channel.id, 42, "owner", kind=vc.DRAFT_KIND)
    with pytest.raises(ValueError):
        await vc.draft_reply(db, settings, product.id, channel.id, 42, "owner", ticket,
                             "Что делать?", llm=LLM("fabricated"), adapter=API())


def test_vk_consultant_excerpt_bounds_and_redacts():
    from app.vk_consultant import excerpt
    rows = [{"out": False, "text": "https://example.com/private customer@example.com +7 999 123 45 67"},
            {"out": True, "text": "Здравствуйте"}]
    result = excerpt(rows)
    assert result.startswith("Бизнес: ")
    assert "https://" not in result and "@" not in result and "999" not in result
    assert excerpt([{"out": True, "text": "already answered"}]) == ""


@pytest.mark.asyncio
async def test_vk_reply_rejects_changed_history_before_any_send(db, tmp_path):
    settings = Settings(products_root=tmp_path)
    product = company(db, "vk-reply-stale")
    channel = connect_community(db, settings, product.id, "123", "key-123")
    api = API()
    _, rows, _ = await vk_inbox.history(db, settings, product.id, channel.id, 42, adapter=api)
    ticket = vk_inbox.reply_ticket(settings, product.id, channel.id, 42, "owner",
                                  revision=vk_inbox.history_revision(rows))
    class ChangedAPI(API):
        async def call(self, method, token, **params):
            result = await super().call(method, token, **params)
            if method == "messages.getHistory":
                result["items"][0]["text"] = "new customer question"
            return result
    changed = ChangedAPI()
    assert await vk_inbox.send_reply(db, settings, product.id, channel.id, 42, "owner",
                                     ticket, "old answer", adapter=changed) == "rejected"
    assert "messages.send" not in changed.calls
    assert await vk_inbox.send_reply(db, settings, product.id, channel.id, 42, "owner",
                                     ticket, "old answer", adapter=changed) == "rejected"


@pytest.mark.asyncio
async def test_vk_consultation_rejects_stale_context_before_model(db, tmp_path):
    from app import vk_consultant as vc
    settings = Settings(products_root=tmp_path)
    product = company(db, "vk-stale-consultation")
    channel = connect_community(db, settings, product.id, "123", "key-123")
    ticket = vk_inbox.reply_ticket(settings, product.id, channel.id, 42, "owner",
                                  kind=vc.DRAFT_KIND, revision="0" * 64)
    class Never:
        async def generate(self, request):
            pytest.fail("must not call model for stale history")
    with pytest.raises(ValueError, match="Переписка изменилась"):
        await vc.draft_reply(db, settings, product.id, channel.id, 42, "owner",
                             ticket, "old question", llm=Never(), adapter=API())


@pytest.mark.asyncio
async def test_vk_reviewed_reply_requires_server_confirmation(db, tmp_path, monkeypatch):
    from app.api import vk_publishing as view
    settings = Settings(products_root=tmp_path)
    product = company(db, "vk-review-confirm")
    channel = connect_community(db, settings, product.id, "123", "key-123")
    ticket = vk_inbox.reply_ticket(settings, product.id, channel.id, 42, "owner",
                                  kind="vk_reviewed_reply", revision="0" * 64)
    fields = {"connection_id": str(channel.id), "peer_id": "42", "reply_ticket": ticket,
              "reply_kind": "vk_reviewed_reply", "message": "reply"}
    async def form(request):
        return fields
    async def forbidden(*args, **kwargs):
        pytest.fail("must not send without server-side confirmation")
    monkeypatch.setattr(view, "_studio_form", form)
    monkeypatch.setattr(vk_inbox, "send_reply", forbidden)
    request = SimpleNamespace(state=SimpleNamespace(studio_product_ids=[str(product.id)], studio_login="owner"))
    response = await view.vk_inbox_reply(product.id, request, db=db, settings=settings)
    assert "result=rejected" in response.headers["location"]
    fields["reply_kind"] = "vk_reply"
    response = await view.vk_inbox_reply(product.id, request, db=db, settings=settings)
    assert "result=rejected" in response.headers["location"]


def test_vk_consultation_no_draft_for_attachment_only_latest_message():
    from app.vk_consultant import excerpt
    assert excerpt([{"out": False, "text": ""}, {"out": False, "text": "old question"}]) == ""


@pytest.mark.asyncio
async def test_vk_reviewed_reply_revalidates_booking_snapshot_before_send(db, tmp_path, monkeypatch):
    from app import vk_booking_context as bc
    from app.sso.models import StudioBusinessLink
    settings = Settings(products_root=tmp_path)
    product = company(db, "vk-send-slot-stale")
    channel = connect_community(db, settings, product.id, "123", "key-123")
    db.add(StudioBusinessLink(product_id=product.id, servgo_business_id=17))
    db.commit()
    status = {"status": "verified"}
    fact = {"id": bc.FACT_ID, "text": '{"services":[{"name":"Test","price":1000}]}'}
    selection = {"service_id": 21, "day": "2026-12-01", "resource_id": 31}
    slots = {"id": bc.SLOTS_FACT_ID, "text": '{"times":["11:30"]}'}
    receipt = bc.booking_receipt(db, product.id, status, fact, selection, slots)
    async def fake_catalog(*args):
        return status, fact
    async def changed_slots(*args, **kwargs):
        assert kwargs == selection
        return {"id": bc.SLOTS_FACT_ID, "text": '{"times":[]}'}
    monkeypatch.setattr(bc, "booking_context", fake_catalog)
    monkeypatch.setattr(bc, "slot_context", changed_slots)
    api = API()
    _, rows, _ = await vk_inbox.history(db, settings, product.id, channel.id, 42, adapter=api)
    revision = vk_inbox.history_revision(rows)
    ticket = vk_inbox.reply_ticket(settings, product.id, channel.id, 42, "servgo:7",
        kind="vk_reviewed_reply", revision=revision, booking_receipt=receipt)
    assert await vk_inbox.send_reply(db, settings, product.id, channel.id, 42, "servgo:7",
        ticket, "11:30", adapter=api, kind="vk_reviewed_reply") == "rejected"
    assert "messages.send" not in api.calls

    async def same_slots(*args, **kwargs):
        return slots
    monkeypatch.setattr(bc, "slot_context", same_slots)
    class SendAPI(API):
        async def call(self, method, token, **params):
            if method == "messages.send":
                self.calls.append(method)
                return 77
            return await super().call(method, token, **params)
    api = SendAPI()
    ticket = vk_inbox.reply_ticket(settings, product.id, channel.id, 42, "servgo:7",
        kind="vk_reviewed_reply", revision=revision, booking_receipt=receipt)
    assert await vk_inbox.send_reply(db, settings, product.id, channel.id, 42, "servgo:7",
        ticket, "11:30", adapter=api, kind="vk_reviewed_reply") == "sent"
    assert api.calls.count("messages.send") == 1


@pytest.mark.asyncio
async def test_vk_booking_status_only_notifies_consented_actual_status_once(db, tmp_path, monkeypatch):
    from datetime import date, timedelta
    from app import vk_booking_status as vs
    from app.sso.models import StudioBusinessLink
    from app.models.domain import ToolCall
    settings = Settings(products_root=tmp_path, servgo_internal_key="k"*40)
    product = company(db, "vk-status")
    channel = connect_community(db, settings, product.id, "123", "key-123")
    db.add(StudioBusinessLink(product_id=product.id, servgo_business_id=17))
    db.commit()
    offer = vs.make_offer(settings, 17, 21, 31, (date.today()+timedelta(days=1)).isoformat(), "11:30")
    def record(peer):
        row = ToolCall(product_id=product.id, tool_name="vk_inbox", operation=vs.OFFER_OPERATION,
                       status="executed", request_data={"connection_id": str(channel.id),
                       "route": vs.seal_route(settings, product.id, channel.id, peer, "servgo:7", offer)})
        db.add(row)
        db.commit()
        return row
    row = record(42)
    class SendAPI(API):
        async def call(self, method, token, **params):
            if method == "messages.send":
                assert params["peer_id"] == 42
                assert "11:30" not in params["message"] and "https://" not in params["message"]
                self.calls.append(method)
                return 123
            return await super().call(method, token, **params)
    api = SendAPI()
    monkeypatch.setattr(vs, "fetch_status", lambda *args: {"business_id":17,"state":"pending_prepayment","notify":False})
    assert not await vs.poll_offer(db, settings, row.id, product.id, adapter=api)
    assert "messages.send" not in api.calls
    row.response_data = {**row.response_data, "last_checked": "2000-01-01T00:00:00+00:00"}
    db.commit()
    monkeypatch.setattr(vs, "fetch_status", lambda *args: {"business_id":17,"state":"prepayment_confirmed","notify":True})
    assert await vs.poll_offer(db, settings, row.id, product.id, adapter=api)
    row.response_data = {**row.response_data, "last_checked": "2000-01-01T00:00:00+00:00"}
    db.commit()
    assert not await vs.poll_offer(db, settings, row.id, product.id, adapter=api)
    assert api.calls.count("messages.send") == 1
    row.response_data = {**row.response_data, "last_checked": "2000-01-01T00:00:00+00:00"}
    db.commit()
    monkeypatch.setattr(vs, "fetch_status", lambda *args: {"business_id":17,"state":"confirmed","notify":False})
    assert not await vs.poll_offer(db, settings, row.id, product.id, adapter=api)
    assert "delivery" not in row.response_data
    assert vs.dialog_statuses(db, settings, product.id, channel.id, 42)[0]["state"] == "confirmed"
    assert not vs.dialog_statuses(db, settings, product.id, channel.id, 43)


@pytest.mark.asyncio
@pytest.mark.parametrize("linked", [True, False], ids=["bookingbot", "studio-only"])
async def test_vk_auto_faq_opt_in_duplicate_and_handoff(db, tmp_path, monkeypatch, linked):
    from datetime import datetime, timezone
    from app import vk_auto_faq as af, vk_callbacks as cb
    from app.sso.models import StudioBusinessLink, StudioAccountProduct
    from app.models.domain import ToolCall
    from sqlalchemy import select
    settings = Settings(products_root=tmp_path)
    product = company(db, "vk-auto-faq")
    channel = connect_community(db, settings, product.id, "123", "key-123")
    if linked:
        db.add(StudioBusinessLink(product_id=product.id, servgo_business_id=17))
    else:
        db.add(StudioAccountProduct(servgo_user_id=7, product_id=product.id))
    db.commit()
    cb._save(settings, channel, {"messages_ready": True, "group_id":"123", "secret":"secret"})
    monkeypatch.setattr(af.access, "servgo_role", lambda *args, **kwargs: "owner" if linked else None)
    monkeypatch.setattr(af.access, "servgo_account_active", lambda settings, uid: not linked and uid == 7)
    stamp = int(datetime.now(timezone.utc).timestamp())
    def event(cmid):
        return {"type":"message_new","group_id":123,"secret":"secret","event_id":str(cmid),
                "object":{"message":{"peer_id":42,"from_id":42,"out":0,
                    "conversation_message_id":cmid,"date":stamp,"text":"private callback text"}}}
    cb.verified_event(db, settings, product.id, channel.id, event(1))
    assert not list(db.scalars(select(ToolCall).where(ToolCall.operation==af.OP)))
    await af.configure(db, settings, product.id, channel.id, "servgo:7", enabled=True,
                       ai=False, raw="Есть парковка? | Да, есть парковка.")
    stamp = int(datetime.now(timezone.utc).timestamp())
    cb.verified_event(db, settings, product.id, channel.id, event(2))
    cb.verified_event(db, settings, product.id, channel.id, event(2))
    rows = list(db.scalars(select(ToolCall).where(ToolCall.operation==af.OP)))
    assert len(rows) == 1 and "private callback text" not in str(rows[0].request_data)
    row = rows[0]
    class ReplyAPI(API):
        def __init__(self, cmid, question):
            super().__init__()
            self.cmid, self.question = cmid, question
        async def call(self, method, token, **params):
            if method == "messages.send":
                self.calls.append(method)
                assert params["message"] == "Да, есть парковка."
                return 81
            result = await super().call(method, token, **params)
            if method == "messages.getHistory":
                result["items"][0].update(text=self.question, attachments=[], conversation_message_id=self.cmid, date=stamp)
            return result
    api = ReplyAPI(2, "Есть парковка?")
    assert await af.process(db, settings, row.id, product.id, adapter=api)
    assert not await af.process(db, settings, row.id, product.id, adapter=api)
    assert api.calls.count("messages.send") == 1
    assert row.response_data["claim_day"] == datetime.now(timezone.utc).date().isoformat()
    # A rejected attempt must not refund a quota claim.
    assert row.response_data["model_claim"] is False
    old_event = event(99)
    old_event["object"]["message"]["date"] = stamp - 120
    cb.verified_event(db, settings, product.id, channel.id, old_event)
    assert not list(db.scalars(select(ToolCall).where(ToolCall.operation==af.OP, ToolCall.status=="queued")))
    cb.verified_event(db, settings, product.id, channel.id, event(3))
    row = db.scalar(select(ToolCall).where(ToolCall.operation==af.OP, ToolCall.status=="queued"))
    api = ReplyAPI(3, "Сколько стоит запись?")
    assert not await af.process(db, settings, row.id, product.id, adapter=api)
    assert row.status == "human_review" and "messages.send" not in api.calls
    assert af.dialog_review(db, settings, product.id, channel.id, 42) == "human_review"
    from app import vk_handoff as ho
    assert ho.get_state(db, settings, product.id, channel.id, 42)["mode"] == "waiting"
    assert ho.waiting_count(db, product.id) == 1
    assert ho.queue_page(db, settings, product.id)[0][0]["peer"] == 42
    cb.verified_event(db, settings, product.id, channel.id, event(4))
    assert not list(db.scalars(select(ToolCall).where(ToolCall.operation==af.OP, ToolCall.status=="queued")))
    vk_inbox.lock_product(db, product.id)
    ho.set_state(db, settings, product.id, channel.id, 42, "manual", cmid=4)
    db.commit()
    assert ho.waiting_count(db, product.id) == 0
    vk_inbox.lock_product(db, product.id)
    ho.set_state(db, settings, product.id, channel.id, 42, "auto", cmid=4)
    db.commit()
    assert not ho.queue_page(db, settings, product.id)[0]
    cb.verified_event(db, settings, product.id, channel.id, event(5))
    queued = db.scalar(select(ToolCall).where(ToolCall.operation==af.OP, ToolCall.status=="queued"))
    assert queued
    # A pause and resume between enqueue and worker must invalidate the old job.
    vk_inbox.lock_product(db, product.id)
    ho.set_state(db, settings, product.id, channel.id, 42, "manual", cmid=5)
    db.commit()
    vk_inbox.lock_product(db, product.id)
    ho.set_state(db, settings, product.id, channel.id, 42, "auto", cmid=5)
    db.commit()
    api = ReplyAPI(5, "Есть парковка?")
    assert not await af.process(db, settings, queued.id, product.id, adapter=api)
    assert "messages.send" not in api.calls
    assert ho.get_state(db, settings, product.id, channel.id, 42)["mode"] == "auto"
    cb.verified_event(db, settings, product.id, channel.id, event(6))
    queued = db.scalar(select(ToolCall).where(ToolCall.operation==af.OP, ToolCall.status=="queued"))
    assert await af.process(db, settings, queued.id, product.id, adapter=ReplyAPI(6, "Есть парковка?"))

    # A queued message that ages out must reach the operator, not vanish
    # from the handoff queue or be sent after its freshness window.
    cb.verified_event(db, settings, product.id, channel.id, event(7))
    expired = db.scalar(select(ToolCall).where(ToolCall.operation==af.OP, ToolCall.status=="queued"))
    assert expired
    from datetime import timedelta

    class Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(tz) + timedelta(seconds=af.MAX_AGE + 1)

    api = ReplyAPI(7, "Есть парковка?")
    with monkeypatch.context() as m:
        m.setattr(af, "datetime", Later)
        assert not await af.process(db, settings, expired.id, product.id, adapter=api)
    assert expired.status == "human_review"
    assert expired.response_data["reason"] == "expired"
    assert not api.calls
    assert ho.get_state(db, settings, product.id, channel.id, 42)["mode"] == "waiting"
    assert ho.waiting_count(db, product.id) == 1
    assert not await af.process(db, settings, expired.id, product.id, adapter=api)
    assert "messages.send" not in api.calls

    await af.configure(db, settings, product.id, channel.id, "servgo:7", enabled=False, ai=False, raw="")
    cb.verified_event(db, settings, product.id, channel.id, event(4))
    assert not list(db.scalars(select(ToolCall).where(ToolCall.operation==af.OP, ToolCall.status=="queued")))


@pytest.mark.asyncio
async def test_vk_auto_faq_model_only_selects_approved_vocabulary():
    from app.vk_auto_faq import choose_model, parse_faq
    from app.llm.schemas import LLMResponse
    import json
    entries = parse_faq("Есть парковка? | Да, есть парковка.")
    class Model:
        async def generate(self, request):
            data = json.loads(request.messages[0].content)
            assert data["question"] == "парковка есть"
            assert "answer" not in data
            return LLMResponse(model="test", content='{"id":0}')
    selected, _ = await choose_model(Settings(), "парковка есть", entries, Model())
    assert selected == 0
    selected, _ = await choose_model(Settings(), "парковка есть мария", entries, Model())
    assert selected is None
    with pytest.raises(ValueError):
        parse_faq("Сколько стоит услуга? | Стоит 1000 рублей")


def test_vk_handoff_isolation_and_stale_resume(db, tmp_path):
    from app import vk_handoff as ho
    settings = Settings(products_root=tmp_path)
    product = company(db, "vk-handoff-owner")
    other = company(db, "vk-handoff-other")
    channel = connect_community(db, settings, product.id, "123", "key-123")
    second = connect_community(db, settings, product.id, "456", "key-456", additional=True)
    vk_inbox.lock_product(db, product.id)
    first = ho.set_state(db, settings, product.id, channel.id, 42, "manual", cmid=10)
    db.commit()
    assert ho.get_state(db, settings, product.id, second.id, 42)["mode"] == "auto"
    assert not ho.queue_page(db, settings, other.id)[0]
    with pytest.raises(ValueError):
        ho.get_state(db, settings, other.id, channel.id, 42)
    with pytest.raises(LookupError):
        ho.set_state(db, settings, other.id, channel.id, 43, "manual")
    vk_inbox.lock_product(db, product.id)
    with pytest.raises(ValueError):
        ho.set_state(db, settings, product.id, channel.id, 42, "auto", expected="")
    ho.set_state(db, settings, product.id, channel.id, 42, "auto", cmid=12, expected=first["revision"])
    db.commit()
    vk_inbox.lock_product(db, product.id)
    ho.mark_waiting(db, settings, product.id, channel.id, 42, 11, first["revision"], "needs_review")
    db.commit()
    assert ho.get_state(db, settings, product.id, channel.id, 42)["mode"] == "auto"


@pytest.mark.asyncio
async def test_vk_booking_journey_from_inbox_to_consented_status(db, tmp_path, monkeypatch):
    """Full Growth-side journey; VK, BookingBot HTTP and LLM are test doubles.

    The test never creates a real booking or sends a real message. It exercises
    the real catalogue/slot validation, offer form, signed receipt, send claim
    and status tracking together rather than constructing a tracking row by hand.
    """
    import html
    import json
    import re
    from datetime import date, datetime, timedelta, timezone
    from urllib.parse import parse_qs, urlsplit
    from sqlalchemy import select
    from app.api import vk_publishing as view
    from app import vk_booking_context as bc, vk_booking_status as vs, vk_consultant as vc
    from app import vk_callbacks as cb
    from app.comments.contracts import AgentSettings
    from app.dispatcher import booking_options as bo
    from app.llm.schemas import LLMResponse
    from app.models.domain import ToolCall
    from app.sso.models import StudioBusinessLink

    settings = Settings(products_root=tmp_path, servgo_internal_key="k" * 40)
    product = company(db, "vk-journey")
    channel = connect_community(db, settings, product.id, "123", "key-123")
    db.add(StudioBusinessLink(product_id=product.id, servgo_business_id=17))
    db.commit()
    login = "servgo:7"
    day = (date.today() + timedelta(days=1)).isoformat()
    question = "Сколько стоит стрижка и можно ли завтра в 11:30?"
    stamp = int(datetime.now(timezone.utc).timestamp())
    available = ["11:30"]
    sent = []

    class JourneyAPI(API):
        async def call(self, method, token, **params):
            if method == "messages.send":
                assert token == "key-123" and params["group_id"] == 123 and params["peer_id"] == 42
                self.calls.append(method)
                sent.append(params["message"])
                return 100 + len(sent)
            result = await super().call(method, token, **params)
            if method == "messages.getHistory":
                result["items"][0].update(text=question, attachments=[], date=stamp,
                                          conversation_message_id=1)
            return result

    api = JourneyAPI()
    cb._save(settings, channel, {"messages_ready": True, "group_id": "123", "secret": "secret"})
    assert cb.verified_event(db, settings, product.id, channel.id, {
        "type": "message_new", "group_id": 123, "secret": "secret", "event_id": "journey-1",
        "object": {"message": {"peer_id": 42, "from_id": 42, "out": 0,
            "conversation_message_id": 1, "date": stamp, "text": question}}
    }) == "ok"

    def catalog(_settings, user_id, business_id):
        assert (user_id, business_id) == (7, 17)
        return {"name": "Тестовый салон", "services": [
            {"name": "Стрижка", "price": 1000, "duration_minutes": 30}],
            "resources": [{"name": "Мастер"}]}

    def booking_options(_settings, user_id, business_id, params):
        assert (user_id, business_id) == (7, 17)
        assert params["service_id"] == 21 and params["resource_id"] == 31 and params["day"] == day
        return 200, bo.Options.model_validate({
            "business_id": 17, "today": date.today().isoformat(), "timezone": "Europe/Moscow",
            "day": day, "service_id": 21, "services": [{"id": 21, "name": "Стрижка"}],
            "resources": [{"id": 31, "name": "Мастер"}],
            "slots": [{"resource_id": 31, "times": list(available)}],
            "prepayment_enabled": False, "business_type": "salon",
        })

    monkeypatch.setattr(bc.access, "servgo_business", catalog)
    monkeypatch.setattr(bo, "_fetch", booking_options)
    config = AgentSettings()
    monkeypatch.setattr(vc.CommentService, "knowledge", lambda self, pid: ([], "digest", config, None))
    original_history = vk_inbox.history
    original_send = vk_inbox.send_reply

    async def history(*args, **kwargs):
        kwargs.setdefault("adapter", api)
        return await original_history(*args, **kwargs)

    async def send(*args, **kwargs):
        kwargs.setdefault("adapter", api)
        return await original_send(*args, **kwargs)

    monkeypatch.setattr(vk_inbox, "history", history)
    monkeypatch.setattr(vk_inbox, "send_reply", send)

    class Model:
        async def generate(self, request):
            data = json.loads(request.messages[0].content)
            facts = {f["id"]: json.loads(f["text"]) for f in data["facts"]}
            assert facts[bc.FACT_ID]["services"][0]["catalog_price_rub"] == 1000
            assert facts[bc.SLOTS_FACT_ID]["resources"][0]["times"] == ["11:30"]
            assert facts[bc.SLOTS_FACT_ID]["reserved"] is False
            return LLMResponse(model="test", content=json.dumps({
                "intent": "purchase_interest", "action": "draft",
                "reply": "Стрижка стоит 1000 рублей. Есть окно в 11:30.",
                "reason": "catalogue and availability",
                "used_fact_ids": [bc.FACT_ID, bc.SLOTS_FACT_ID], "missing_information": [],
            }))

    _, rows, _ = await history(db, settings, product.id, channel.id, 42)
    ticket = vk_inbox.reply_ticket(settings, product.id, channel.id, 42, login,
        kind=vc.DRAFT_KIND, revision=vk_inbox.history_revision(rows))
    result = await vc.draft_reply(db, settings, product.id, channel.id, 42, login, ticket,
        question, llm=Model(), adapter=api,
        booking_selection={"service_id": 21, "resource_id": 31, "day": day})
    assert result.action == "human_review"
    assert not sent

    request = SimpleNamespace(state=SimpleNamespace(
        studio_product_ids=[str(product.id)], studio_login=login, studio_sso_role="owner"))

    async def offer_form():
        response = await view.vk_inbox_booking_options(product.id, request, channel.id, 42,
            service_id=21, resource_id="31", day=day, offer_time="11:30",
            db=db, settings=settings)
        markup = response.body.decode()
        assert "Окно пока не забронировано" in markup
        return {
            "connection_id": str(channel.id), "peer_id": "42", "reply_kind": vs.OFFER_KIND,
            "reply_ticket": html.unescape(re.search(r'name="reply_ticket" value="([^"]+)"', markup)[1]),
            "message": html.unescape(re.search(r'<textarea name="message"[^>]*>(.*?)</textarea>', markup, re.S)[1]),
        }

    fields = await offer_form()

    async def form(_request):
        return fields

    monkeypatch.setattr(view, "_studio_form", form)
    response = await view.vk_inbox_reply(product.id, request, db=db, settings=settings)
    assert "result=rejected" in response.headers["location"] and not sent
    fields["reviewed"] = "yes"
    available.clear()
    response = await view.vk_inbox_reply(product.id, request, db=db, settings=settings)
    assert "result=rejected" in response.headers["location"] and not sent

    available.append("11:30")
    fields = await offer_form()
    fields["reviewed"] = "yes"
    response = await view.vk_inbox_reply(product.id, request, db=db, settings=settings)
    assert "result=sent" in response.headers["location"] and len(sent) == 1
    response = await view.vk_inbox_reply(product.id, request, db=db, settings=settings)
    assert "result=sent" in response.headers["location"] and len(sent) == 1

    link = sent[0].split()[-1]
    params = parse_qs(urlsplit(link).query)
    assert urlsplit(link).path == "/book/17"
    assert params["service"] == ["21"] and params["employee"] == ["31"]
    assert params["date"] == [day] and params["time"] == ["11:30"]
    import hashlib
    digest = hashlib.sha256(params["vk_offer"][0].encode("ascii")).hexdigest()
    rows = list(db.scalars(select(ToolCall).where(ToolCall.product_id == product.id,
        ToolCall.operation == vs.OFFER_OPERATION, ToolCall.status == "executed")))
    assert len(rows) == 1
    row = rows[0]
    route = vs.open_route(settings, row)
    assert route["digest"] == digest and route["business_id"] == 17 and route["peer"] == 42
    assert link not in str(row.request_data)

    # The simulated BookingBot response is the boundary: an offer by itself
    # does not mean a booking exists or consent has been granted.
    observed = {"business_id": 17, "state": "not_redeemed", "notify": False}

    def status(_settings, route):
        assert route["digest"] == digest
        return dict(observed)

    monkeypatch.setattr(vs, "fetch_status", status)

    def advance_poll():
        row.response_data = {**(row.response_data or {}), "last_checked": "2000-01-01T00:00:00+00:00"}
        db.commit()

    assert not await vs.poll_offer(db, settings, row.id, product.id, adapter=api)
    assert len(sent) == 1
    observed.update(state="pending", notify=False)
    advance_poll()
    assert not await vs.poll_offer(db, settings, row.id, product.id, adapter=api)
    assert len(sent) == 1
    observed.update(state="confirmed", notify=True)
    advance_poll()
    assert await vs.poll_offer(db, settings, row.id, product.id, adapter=api)
    assert len(sent) == 2 and "подтверждена" in sent[-1]
    assert "https://" not in sent[-1] and "11:30" not in sent[-1]
    advance_poll()
    assert not await vs.poll_offer(db, settings, row.id, product.id, adapter=api)
    assert len(sent) == 2
    assert vs.dialog_statuses(db, settings, product.id, channel.id, 42)[0]["delivery"] == "sent"
    assert not vs.dialog_statuses(db, settings, product.id, channel.id, 43)


@pytest.mark.asyncio
async def test_vk_standalone_studio_faq_owner_and_revocation(db, tmp_path, monkeypatch):
    from sqlalchemy import select
    from app import vk_auto_faq as af, vk_callbacks as cb
    from app.sso.models import StudioAccountProduct, StudioBusinessLink
    settings = Settings(products_root=tmp_path)
    product = company(db, "vk-standalone-faq")
    other = company(db, "vk-standalone-other")
    channel = connect_community(db, settings, product.id, "123", "key-123")
    db.add(StudioAccountProduct(servgo_user_id=7, product_id=product.id))
    db.add(StudioAccountProduct(servgo_user_id=8, product_id=other.id))
    db.commit()
    cb._save(settings, channel, {"messages_ready": True, "group_id": "123", "secret": "secret"})
    active = {7, 8}
    monkeypatch.setattr(af.access, "servgo_account_active", lambda settings, uid: uid in active)
    def no_booking(*args, **kwargs):
        raise AssertionError("Standalone FAQ must not check BookingBot roles")
    monkeypatch.setattr(af.access, "servgo_role", no_booking)
    for login in ("servgo:8", "legacy-owner"):
        with pytest.raises(ValueError):
            await af.configure(db, settings, product.id, channel.id, login,
                enabled=True, ai=False, raw="Есть парковка? | Да, есть парковка.")
    await af.configure(db, settings, product.id, channel.id, "servgo:7",
        enabled=True, ai=False, raw="Есть парковка? | Да, есть парковка.")
    policy = af.policy(settings, channel)
    assert policy["enabled"] and policy["business_id"] is None
    route = {"connection": str(channel.id), "peer": 42, "cmid": 1,
             "revision": policy["revision"], "handoff_revision": ""}
    assert await af.live_policy(db, settings, product.id, route) == policy
    active.remove(7)
    assert await af.live_policy(db, settings, product.id, route) is None
    active.add(7)
    db.add(StudioBusinessLink(product_id=product.id, servgo_business_id=17))
    db.commit()
    assert await af.live_policy(db, settings, product.id, route) is None
    link = db.scalar(select(StudioBusinessLink).where(
        StudioBusinessLink.product_id == product.id))
    db.delete(link)
    db.delete(db.get(StudioAccountProduct, (7, product.id)))
    db.commit()
    assert await af.live_policy(db, settings, product.id, route) is None


@pytest.mark.asyncio
async def test_vk_standalone_inbox_hides_booking_actions(db, tmp_path, monkeypatch):
    from app.api import vk_publishing as view
    from app.dispatcher import booking_options as bo
    settings = Settings(products_root=tmp_path)
    product = company(db, "vk-standalone-inbox")
    channel = connect_community(db, settings, product.id, "123", "key-123")
    original = vk_inbox.history
    async def history(*args, **kwargs):
        return await original(*args, **kwargs, adapter=API())
    async def no_booking(*args, **kwargs):
        raise AssertionError("Studio-only workspace must not query BookingBot")
    monkeypatch.setattr(vk_inbox, "history", history)
    monkeypatch.setattr(bo, "read_booking_options", no_booking)
    request = SimpleNamespace(state=SimpleNamespace(studio_product_ids=[str(product.id)],
        studio_login="servgo:7", studio_sso_role="owner"))
    response = await view.vk_inbox_page(product.id, request, connection_id=channel.id,
        peer_id=42, booking_service_id=21, booking_day="2026-12-01",
        db=db, settings=settings)
    markup = response.body.decode()
    assert "Подготовить ответ с ИИ" in markup
    assert "Подобрать услугу, мастера и время" not in markup
    assert 'name="booking_service_id"' not in markup
    response = await view.vk_inbox_booking_options(product.id, request, channel.id, 42,
        db=db, settings=settings)
    assert "Организация работает без BookingBot" in response.body.decode()
