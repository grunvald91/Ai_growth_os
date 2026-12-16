"""Home page and dispatcher endpoints: sign-in, origin checks, company scope, page contents."""
import json
import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.api.dispatcher import get_dispatcher_llm
from app.core.config import Settings, get_settings
from app.db.models import Base
from app.db.session import get_db
from app.dispatcher.models import DispatcherMessage
from app.llm.fake import FakeLLMProvider
from app.llm.schemas import LLMResponse
from app.llm.service import LLMService
from app.main import app
from app.models.domain import Artifact, ArtifactStatus, Product, Task, TaskStatus
from app.privacy import PrivacyGateway


@pytest.fixture
def env(tmp_path):
    engine = create_engine("sqlite+pysqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    db = Session(engine, expire_on_commit=False)
    servgo, other = Product(name="ServGo", slug="servgo"), Product(name="Салон", slug="salon")
    db.add_all([servgo, other])
    db.commit()
    settings = Settings(_env_file=None, products_root=tmp_path, whiteboard_image_model="google/image")
    provider = FakeLLMProvider(LLMResponse(content=json.dumps({
        "intent": "execute", "capability": "create_post", "confidence": 0.9,
        "params": {"topic": "Как снизить неявки"}}), model="fake"))

    def override_db():
        yield db
    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_dispatcher_llm] = lambda: LLMService(
        privacy_gateway=PrivacyGateway(), provider=provider, critic_enabled=False)
    yield db, settings, servgo, other, provider
    app.dependency_overrides.clear()
    db.close()
    engine.dispose()


def chip_body(key="k1"):
    return {"mode": "chip", "client_key": key, "chip": {
        "label": "Что в работе", "capability": "show_work", "params": {}}}


def test_home_replaces_the_overview_only_for_enabled_companies(env):
    db, settings, servgo, other, _ = env
    client = TestClient(app)
    page = client.get(f"/studio/products/{servgo.id}")
    assert page.status_code == 200
    assert 'id="dp-form"' in page.text and "dispatcher.js" in page.text and "Чем помочь?" in page.text
    # Old overview is still reachable and still used by companies without the dispatcher.
    assert "dp-form" not in client.get(f"/studio/products/{other.id}").text
    assert "dp-form" not in client.get(f"/studio/products/{servgo.id}/classic").text


def test_daily_summary_uses_company_data_and_separates_pending_approval(env):
    from app.models.domain import Artifact, ArtifactStatus, TaskStatus

    db, _, servgo, other, _ = env
    db.add_all([
        Task(product_id=servgo.id, title="Очередь", status=TaskStatus.QUEUED,
             assigned_agent="content_factory"),
        Task(product_id=servgo.id, title="Подтверждение видео", status=TaskStatus.WAITING_APPROVAL,
             assigned_agent="whiteboard_renderer"),
        Task(product_id=other.id, title="Чужое задание", status=TaskStatus.RUNNING,
             assigned_agent="content_factory"),
        Artifact(product_id=servgo.id, title="Пост", kind="channel_text",
                 content="{}", status=ArtifactStatus.AWAITING_APPROVAL),
    ])
    db.add_all([
        Artifact(product_id=servgo.id, title="Черновик", kind="channel_text",
                 content="{}", status=ArtifactStatus.DRAFT),
        Artifact(product_id=other.id, title="Чужой пост", kind="channel_text",
                 content="{}", status=ArtifactStatus.AWAITING_APPROVAL),
    ])
    seo_task = Task(product_id=servgo.id, title="SEO-ARTICLE:plan:one",
                    assigned_agent="content_factory", status=TaskStatus.COMPLETED)
    db.add(seo_task)
    db.flush()
    db.add(Artifact(product_id=servgo.id, task_id=seo_task.id, title="SEO",
                    kind="article", content="{}", status=ArtifactStatus.AWAITING_APPROVAL))
    db.commit()
    client = TestClient(app)
    response = client.get(f"/studio/products/{servgo.id}/home-summary.json")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "private, no-store"
    values = response.json()
    assert values["in_work"] == 1   # Waiting for approval must not count as work.
    assert values["review"] == 1    # Only the material in the owner approval inbox.
    from app.dispatcher.hints import compute_hints
    from pathlib import Path
    assert "Проверить готовое (1)" in [
        chip.label for chip in compute_hints(db, servgo, Path("/nonexistent"))
    ]
    review = client.get(f"/studio/products/{servgo.id}/review")
    assert review.status_code == 200
    assert "1 на проверке" in review.text
    assert values["planned_week"] == 0
    assert all("/studio/products/" + str(other.id) not in n["url"] for n in values["attention"])
    chooser = client.get(f"/studio/products/{servgo.id}/organizations.json").json()
    assert {c["id"] for c in chooser["items"]} == {str(servgo.id), str(other.id)}


def test_daily_summary_includes_scheduled_seo_but_not_in_progress(env):
    from datetime import datetime, timedelta, timezone
    from app.models.domain import Artifact, TaskStatus

    db, _, servgo, other, _ = env
    future = datetime.now(timezone.utc) + timedelta(days=1)
    item = Task(product_id=servgo.id, title="SEO-ARTICLE:scheduled:one",
                assigned_agent="content_factory", status=TaskStatus.QUEUED,
                due_at=future)
    foreign = Task(product_id=other.id, title="SEO-ARTICLE:scheduled:other",
                   assigned_agent="content_factory", status=TaskStatus.QUEUED,
                   due_at=future)
    db.add_all([item, foreign])
    db.flush()
    db.add(Artifact(product_id=servgo.id, task_id=item.id, kind="content_request",
                    title="SEO source", content=json.dumps({"topic": "Запись без неявок"})))
    db.commit()
    data = TestClient(app).get(
        f"/studio/products/{servgo.id}/home-summary.json").json()
    assert data["in_work"] == 0
    assert data["planned_week"] == 1
    assert data["seo_planned_week"] == 1
    assert data["has_active_plan"] is True
    assert data["upcoming"][0]["topic"] == "Запись без неявок"
    assert data["upcoming"][0]["url"] == f"/studio/products/{servgo.id}/seo/queue"
    assert all(str(other.id) not in row["url"] for row in data["upcoming"])


def test_home_embeds_state_safely_and_shows_hints(env):
    db, settings, servgo, _, _ = env
    page = TestClient(app).get(f"/studio/products/{servgo.id}").text
    raw = re.search(r'<script type="application/json" id="dp-state">(.*?)</script>', page, re.S).group(1)
    state = json.loads(raw)
    labels = [chip["label"] for chip in state["hints"]]
    assert "Что в работе" in labels and "Составить контент-план" in labels
    assert state["messages"] == []


def test_user_text_cannot_break_out_of_the_embedded_state(env):
    _, _, servgo, _, _ = env
    client = TestClient(app)
    hostile = "</script><img src=x onerror=alert(1)>"
    client.post(f"/studio/products/{servgo.id}/dispatch/messages", json={
        "mode": "chip", "client_key": "x", "chip": {"label": hostile, "capability": "show_work", "params": {}}})
    page = client.get(f"/studio/products/{servgo.id}").text
    assert "</script><img" not in page
    raw = re.search(r'<script type="application/json" id="dp-state">(.*?)</script>', page, re.S).group(1)
    assert hostile in [m["text"] for m in json.loads(raw)["messages"]]


def test_hints_include_concrete_topics_from_the_company_file(env, tmp_path):
    db, settings, servgo, _, _ = env
    folder = tmp_path / "servgo"
    folder.mkdir()
    (folder / "dispatcher_topics.json").write_text(json.dumps([
        {"kind": "post", "topic": "Предоплата напрямую владельцу"},
        {"kind": "video", "topic": "Как работает онлайн-запись для клиента"},
        {"kind": "nonsense"}]), encoding="utf-8")
    state = TestClient(app).get(f"/studio/products/{servgo.id}/dispatch/state").json()
    topics = [h for h in state["hints"] if h["capability"] in {"create_post", "whiteboard_video"}]
    assert [h["label"] for h in topics] == ["Пост: Предоплата напрямую владельцу",
                                            "Видео: Как работает онлайн-запись для клиента"]
    assert topics[0]["params"]["topic"] == "Предоплата напрямую владельцу"


def test_message_flow_over_http(env):
    db, settings, servgo, _, provider = env
    client = TestClient(app)
    body = {"mode": "text", "text": "напиши пост про неявки", "client_key": "t1"}
    response = client.post(f"/studio/products/{servgo.id}/dispatch/messages", json=body)
    assert response.status_code == 200
    data = response.json()
    assert [m["role"] for m in data["messages"]] == ["user", "assistant"]
    assert data["hints"]
    card = next(b for b in data["messages"][-1]["blocks"] if b["type"] == "confirm")
    assert card["editable"]["format"] == "post"
    assert db.scalar(select(Task).where(Task.assigned_agent == "content_factory")) is None
    result = client.post(f"/studio/products/{servgo.id}/dispatch/confirm", json={
        "confirmation_id": card["confirmation_id"], "accept": True})
    assert result.status_code == 200
    assert db.scalar(select(Task).where(Task.assigned_agent == "content_factory")) is not None
    state = client.get(f"/studio/products/{servgo.id}/dispatch/state").json()
    assert len(state["messages"]) == 3
    again = client.post(f"/studio/products/{servgo.id}/dispatch/messages", json=body).json()
    assert again["replayed"] is True
    assert len(list(db.scalars(select(Task).where(Task.assigned_agent == "content_factory")))) == 1




def test_operation_receipt_and_topic_binding(env):
    db, settings, servgo, other, provider = env
    client = TestClient(app)
    base = f"/studio/products/{servgo.id}/dispatch"
    binding = client.get(base + "/operation-scope")
    assert binding.status_code == 200
    assert binding.headers["cache-control"] == "private, no-store"
    conversation_id = binding.json()["conversation_id"]
    body = {"mode": "text", "text": "напиши пост про неявки",
            "client_key": "durable-dispatch-key", "conversation_id": conversation_id}
    params = {"conversation_id": conversation_id, "client_key": body["client_key"]}
    assert client.get(base + "/operation-receipt", params=params).json() == {"accepted": False, "messages": []}
    first = client.post(base + "/messages", json=body)
    assert first.status_code == 200
    receipt = client.get(base + "/operation-receipt", params=params)
    assert receipt.status_code == 200
    assert receipt.headers["cache-control"] == "private, no-store"
    assert receipt.json()["accepted"] is True
    assert receipt.json()["messages"] == first.json()["messages"]
    assert client.get(f"/studio/products/{other.id}/dispatch/operation-receipt",
                      params=params).status_code == 409
    repeat = client.post(base + "/messages", json=body)
    assert repeat.status_code == 200 and repeat.json()["replayed"] is True
    changed = client.post(base + "/messages", json={**body, "text": "создай другую публикацию"})
    assert changed.status_code == 409 and changed.json()["code"] == "operation_key_conflict"
    assert len(client.get(base + "/state").json()["messages"]) == 2
    assert db.scalar(select(Task).where(Task.assigned_agent == "content_factory")) is None

    fresh = client.post(base + "/new")
    assert fresh.status_code == 200
    assert fresh.json()["conversation_id"] != conversation_id
    stale = client.post(base + "/messages", json=body)
    assert stale.status_code == 409 and stale.json()["code"] == "conversation_changed"
    closed_receipt = client.get(base + "/operation-receipt", params=params)
    assert closed_receipt.status_code == 200 and closed_receipt.json()["accepted"] is True
    assert closed_receipt.json()["messages"] == first.json()["messages"]
    assert client.get(base + "/state").json()["messages"] == []
    assert db.scalar(select(Task).where(Task.assigned_agent == "content_factory")) is None


def test_release_missing_operation_fences_delayed_post_and_is_repeatable(env):
    db, _, servgo, other, _ = env
    client = TestClient(app)
    base = f"/studio/products/{servgo.id}/dispatch"
    old = client.get(base + "/operation-scope").json()["conversation_id"]
    params = {"conversation_id": old, "client_key": "missing-key"}
    assert client.post(f"/studio/products/{other.id}/dispatch/operation-release",
                       params=params).status_code == 409
    released = client.post(base + "/operation-release", params=params)
    assert released.status_code == 200
    assert released.headers["cache-control"] == "private, no-store"
    assert released.json() == {"released": True, "conversation_id": old}
    late = client.post(base + "/messages", json={**chip_body("missing-key"), "conversation_id": old})
    assert late.status_code == 409 and late.json()["code"] == "conversation_changed"
    new = client.get(base + "/operation-scope").json()["conversation_id"]
    assert new != old
    # A lost release acknowledgement can be checked again without closing the new topic.
    assert client.post(base + "/operation-release", params=params).json() == released.json()
    assert client.get(base + "/operation-scope").json()["conversation_id"] == new
    assert db.scalar(select(DispatcherMessage)) is None
    assert db.scalar(select(Task)) is None


def test_release_refuses_accepted_command_without_linked_reply(env):
    from uuid import UUID
    db, _, servgo, _, _ = env
    client = TestClient(app)
    base = f"/studio/products/{servgo.id}/dispatch"
    conversation = client.get(base + "/operation-scope").json()["conversation_id"]
    db.add(DispatcherMessage(conversation_id=UUID(conversation), product_id=servgo.id,
                             seq=1, role="user", text="Команда", client_key="in-flight",
                             params={"_linked_reply": True}))
    db.commit()
    params = {"conversation_id": conversation, "client_key": "in-flight"}
    receipt = client.get(base + "/operation-receipt", params=params).json()
    assert receipt["accepted"] is True
    assert [message["role"] for message in receipt["messages"]] == ["user"]
    released = client.post(base + "/operation-release", params=params)
    assert released.json() == {"released": False, "reason": "accepted"}
    assert client.get(base + "/operation-scope").json()["conversation_id"] == conversation
    assert client.get(base + "/operation-receipt", params=params).json() == receipt
    assert db.scalar(select(Task)) is None



def test_confirmation_receipt_is_scoped_and_links_exact_saved_result(env):
    db, _, servgo, other, _ = env
    client = TestClient(app)
    base = f"/studio/products/{servgo.id}/dispatch"
    first = client.post(base + "/messages", json={
        "mode": "text", "text": "напиши пост про неявки", "client_key": "receipt-confirm"
    }).json()
    card = next(b for b in first["messages"][-1]["blocks"] if b["type"] == "confirm")
    params = {"confirmation_id": card["confirmation_id"]}
    pending = client.get(base + "/confirmation-receipt", params=params)
    assert pending.status_code == 200
    assert pending.headers["cache-control"] == "private, no-store"
    assert pending.json()["decision"] == "pending"
    assert not pending.json()["result_saved"]
    assert client.get(f"/studio/products/{other.id}/dispatch/confirmation-receipt",
                      params=params).status_code == 404
    assert db.scalar(select(Task)) is None
    confirmed = client.post(base + "/confirm", json={**params, "accept": True}).json()
    receipt = client.get(base + "/confirmation-receipt", params=params).json()
    assert receipt["decision"] == "confirmed"
    assert receipt["result_saved"] is True
    assert receipt["messages"] == confirmed["messages"]
    assert client.get(base + "/confirmation-receipt", params=params).json() == receipt
    assert len(list(db.scalars(select(Task)))) == 1
    assert client.post(base + "/new").status_code == 200
    assert client.get(base + "/confirmation-receipt", params=params).json() == receipt
    assert len(list(db.scalars(select(Task)))) == 1


def test_confirmation_receipt_distinguishes_decision_from_missing_result(env):
    db, _, servgo, _, _ = env
    client = TestClient(app)
    base = f"/studio/products/{servgo.id}/dispatch"
    first = client.post(base + "/messages", json={
        "mode": "text", "text": "напиши пост про неявки", "client_key": "missing-reply"
    }).json()
    card = next(b for b in first["messages"][-1]["blocks"] if b["type"] == "confirm")
    row = db.scalar(select(DispatcherMessage).where(
        DispatcherMessage.confirmation_id == card["confirmation_id"]))
    row.confirmation_state = "confirmed"
    db.commit()
    receipt = client.get(base + "/confirmation-receipt",
                         params={"confirmation_id": card["confirmation_id"]}).json()
    assert receipt["decision"] == "confirmed"
    assert receipt["result_saved"] is False
    assert len(receipt["messages"]) == 1
    assert db.scalar(select(Task)) is None



@pytest.mark.parametrize("capability, params, agent", [
    ("create_post", {"topic": "Как уменьшить неявки", "channel": "telegram"}, "content_factory"),
    ("create_package", {"topic": "План продвижения"}, "content_factory"),
    ("create_creative", {"topic": "Советы по уходу", "format": "story", "frame_count": "4"}, "content_creative"),
    ("create_creative", {"topic": "Советы по уходу", "format": "static_image"}, "content_creative"),
    ("create_creative", {"topic": "Советы по уходу", "format": "short_video"}, "content_creative"),
])
def test_content_confirmation_recovers_exact_task_without_saved_reply(env, capability, params, agent):
    from app.dispatcher import service
    db, _, servgo, _, _ = env
    client = TestClient(app)
    base = f"/studio/products/{servgo.id}/dispatch"
    created = client.post(base + "/messages", json={
        "mode": "chip", "client_key": "content-task-receipt",
        "chip": {"label": "Создать материал", "capability": capability, "params": params}
    })
    assert created.status_code == 200
    card = next(b for b in created.json()["messages"][-1]["blocks"] if b["type"] == "confirm")
    key = {"confirmation_id": card["confirmation_id"]}
    assert client.post(base + "/confirm", json={**key, "accept": True}).status_code == 200
    task = db.scalar(select(Task).where(Task.assigned_agent == agent))
    assert task is not None
    row = db.scalar(select(DispatcherMessage).where(
        DispatcherMessage.confirmation_id == key["confirmation_id"]))
    assert row.params["_confirmation_task_id"] == str(task.id)
    # Model the process stopping after the queue transaction, before the
    # confirmation reply is saved. The exact association must survive.
    reply = db.scalar(select(DispatcherMessage).where(
        DispatcherMessage.params["_confirmation_reply_to"].as_string() == str(row.id)))
    assert reply is not None
    db.delete(reply)
    db.commit()
    receipt = client.get(base + "/confirmation-receipt", params=key).json()
    assert receipt["result_saved"] is False
    assert receipt["task_receipt"] == {"task_id": str(task.id), "status": "queued",
        "href": f"/studio/products/{servgo.id}/tasks/{task.id}"}
    assert client.get(base + "/confirmation-receipt", params=key).json() == receipt
    assert client.post(base + "/confirm", json={**key, "accept": True}).json()["replayed"]
    assert len(list(db.scalars(select(Task)))) == 1


def test_content_queue_and_exact_receipt_roll_back_together_on_precommit_failure(env, monkeypatch):
    from app.dispatcher import service
    db, _, servgo, _, _ = env
    client = TestClient(app, raise_server_exceptions=False)
    base = f"/studio/products/{servgo.id}/dispatch"
    created = client.post(base + "/messages", json={
        "mode": "chip", "client_key": "queue-transaction-failure",
        "chip": {"label": "Пост", "capability": "create_post",
                 "params": {"topic": "Проверка очереди", "channel": "telegram"}}
    })
    card = next(b for b in created.json()["messages"][-1]["blocks"] if b["type"] == "confirm")
    key = {"confirmation_id": card["confirmation_id"]}

    def fail_before_commit(*args, **kwargs):
        raise RuntimeError("Injected failure after local enqueue")

    with monkeypatch.context() as failure:
        failure.setattr(service, "_record_tool_call", fail_before_commit)
        assert client.post(base + "/confirm", json={**key, "accept": True}).status_code == 500
    assert db.scalar(select(Task)) is None
    assert db.scalar(select(Artifact).where(Artifact.kind == "content_request")) is None
    receipt = client.get(base + "/confirmation-receipt", params=key).json()
    assert receipt["decision"] == "pending"
    assert "task_receipt" not in receipt
    assert receipt["result_saved"] is False
    # A user can now deliberately confirm the same card after recovery.
    retry = client.post(base + "/confirm", json={**key, "accept": True})
    assert retry.status_code == 200 and not retry.json()["replayed"]
    receipt = client.get(base + "/confirmation-receipt", params=key).json()
    assert receipt["decision"] == "confirmed" and receipt["result_saved"]
    assert client.post(base + "/confirm", json={**key, "accept": True}).json()["replayed"]
    assert len(list(db.scalars(select(Task)))) == 1
    assert len(list(db.scalars(select(Artifact).where(Artifact.kind == "content_request")))) == 1



def test_inline_edit_endpoint_changes_same_card_without_starting_work(env):
    db, settings, servgo, other, _ = env
    client = TestClient(app)
    response = client.post(f"/studio/products/{servgo.id}/dispatch/messages", json={
        "mode": "chip", "client_key": "story-card",
        "chip": {"label": "4 сторис", "capability": "create_creative",
                 "params": {"format": "story", "topic": "Советы по уходу", "frame_count": "4"}}})
    assert response.status_code == 200
    card = next(b for b in response.json()["messages"][-1]["blocks"] if b["type"] == "confirm")
    request = {"confirmation_id": card["confirmation_id"], "revision": 0,
               "format": "story", "topic": "Советы по уходу за волосами",
               "frame_count": 6, "platform": "vk"}
    edited = client.post(f"/studio/products/{servgo.id}/dispatch/edit", json=request)
    assert edited.status_code == 200
    updated = next(b for b in edited.json()["messages"][0]["blocks"] if b["type"] == "confirm")
    assert updated["revision"] == 1
    assert updated["editable"]["frame_count"] == 6
    assert db.scalar(select(Task).where(Task.assigned_agent == "content_creative")) is None
    assert client.post(f"/studio/products/{servgo.id}/dispatch/edit", json=request).status_code == 409
    assert client.post(f"/studio/products/{other.id}/dispatch/edit", json={
        **request, "revision": 1}).status_code == 404
    assert client.post(f"/studio/products/{servgo.id}/dispatch/edit", json={
        **request, "revision": 1, "frame_count": 11}).status_code == 422
    assert client.post(f"/studio/products/{servgo.id}/dispatch/edit", json={
        **request, "revision": 1, "admin": True}).status_code == 422
    saved = client.post(f"/studio/products/{servgo.id}/dispatch/confirm", json={
        "confirmation_id": card["confirmation_id"], "accept": True, "revision": 1})
    assert saved.status_code == 200
    assert db.scalar(select(Task).where(Task.assigned_agent == "content_creative")) is not None



def test_confirmation_revision_prevents_stale_browser_from_starting_work(env):
    db, settings, servgo, other, _ = env
    client = TestClient(app)
    created = client.post(f"/studio/products/{servgo.id}/dispatch/messages", json={
        "mode": "chip", "client_key": "confirm-race",
        "chip": {"label": "4 сторис", "capability": "create_creative",
                 "params": {"format": "story", "topic": "Четыре совета", "frame_count": "4"}}})
    card = next(b for b in created.json()["messages"][-1]["blocks"] if b["type"] == "confirm")
    edited = client.post(f"/studio/products/{servgo.id}/dispatch/edit", json={
        "confirmation_id": card["confirmation_id"], "revision": 0,
        "format": "story", "topic": "Пять советов", "frame_count": 5})
    assert edited.status_code == 200
    for stale in ({"revision": 0}, {}):
        rejected = client.post(f"/studio/products/{servgo.id}/dispatch/confirm", json={
            "confirmation_id": card["confirmation_id"], "accept": True, **stale})
        assert rejected.status_code == 409
    assert db.scalar(select(Task).where(Task.assigned_agent == "content_creative")) is None
    saved = client.post(f"/studio/products/{servgo.id}/dispatch/confirm", json={
        "confirmation_id": card["confirmation_id"], "accept": True, "revision": 1})
    assert saved.status_code == 200
    assert db.scalar(select(Task).where(Task.assigned_agent == "content_creative")) is not None



def test_create_details_go_through_one_confirmed_dispatcher_path(env):
    from app.models.domain import Artifact
    db, settings, servgo, _, _ = env
    client = TestClient(app)
    url = f"/studio/products/{servgo.id}/dispatch/messages"
    payload = {"mode": "text", "text": "Напиши пост про неявки", "client_key": "unified-details",
               "creation": {"format": "post", "platform": "vk",
                            "audience": "Владельцы небольших салонов",
                            "editorial_brief": "Без обещаний гарантированного дохода"}}
    result = client.post(url, json=payload)
    assert result.status_code == 200
    card = next(b for b in result.json()["messages"][-1]["blocks"] if b["type"] == "confirm")
    assert card["editable"]["format"] == "post"
    assert card["editable"]["platform"] == "vk"
    assert card["editable"]["audience"] == "Владельцы небольших салонов"
    assert card["editable"]["editorial_brief"] == "Без обещаний гарантированного дохода"
    assert db.scalar(select(Task).where(Task.assigned_agent == "content_factory")) is None
    response = client.post(f"/studio/products/{servgo.id}/dispatch/confirm",
                           json={"confirmation_id": card["confirmation_id"], "accept": True,
                                 "revision": 0})
    assert response.status_code == 200
    task = db.scalar(select(Task).where(Task.assigned_agent == "content_factory"))
    request = db.scalar(select(Artifact).where(
        Artifact.task_id == task.id, Artifact.kind == "content_request"))
    parsed = json.loads(request.content)
    assert parsed["channel"] == "vk"
    assert parsed["audience"] == "Владельцы небольших салонов"
    assert parsed["editorial_brief"] == "Без обещаний гарантированного дохода"
    assert len(list(db.scalars(select(Task).where(Task.assigned_agent == "content_factory")))) == 1


def test_create_details_are_strictly_validated_over_http(env):
    _, _, servgo, _, _ = env
    client = TestClient(app)
    url = f"/studio/products/{servgo.id}/dispatch/messages"
    base = {"mode": "text", "text": "Сделай пост про запись"}
    bad = [
        {"format": "post", "frame_count": 5},
        {"format": "story", "platform": "youtube_shorts"},
        {"format": "story", "frame_count": 11},
        {"format": "post", "audience": "x" * 301},
        {"format": "post", "editorial_brief": "x" * 3501},
        {"format": "story", "extra": "ignored?"},
    ]
    for hints in bad:
        response = client.post(url, json={**base, "creation": hints})
        assert response.status_code == 422


def test_empty_message_and_unknown_fields_are_rejected(env):
    _, _, servgo, _, provider = env
    client = TestClient(app)
    url = f"/studio/products/{servgo.id}/dispatch/messages"
    assert client.post(url, json={"mode": "text", "text": "   "}).status_code == 422
    assert client.post(url, json={"mode": "text", "text": "hi", "admin": True}).status_code == 422
    assert client.post(url, content=b"not json", headers={"content-type": "application/json"}).status_code == 422
    assert provider.requests == []


def test_new_topic_endpoint_clears_the_thread(env):
    _, _, servgo, _, _ = env
    client = TestClient(app)
    client.post(f"/studio/products/{servgo.id}/dispatch/messages", json=chip_body())
    assert client.post(f"/studio/products/{servgo.id}/dispatch/new").json()["messages"] == []
    assert client.get(f"/studio/products/{servgo.id}/dispatch/state").json()["messages"] == []


def test_unknown_company_is_not_found(env):
    client = TestClient(app)
    assert client.get("/studio/products/00000000-0000-0000-0000-000000000000/dispatch/state").status_code == 404


def test_confirm_endpoint_for_missing_card_is_not_found(env):
    _, _, servgo, _, _ = env
    response = TestClient(app).post(f"/studio/products/{servgo.id}/dispatch/confirm",
                                    json={"confirmation_id": "nope", "accept": True})
    assert response.status_code == 404


def production_settings(tmp_path):
    return Settings(_env_file=None, app_env="production", products_root=tmp_path, studio_admin_username="owner",
                    studio_admin_password="correct-secret", studio_public_origin="https://studio.test")


def test_dispatcher_requires_sign_in_and_same_origin_in_production(env, tmp_path):
    _, _, servgo, _, provider = env
    app.dependency_overrides[get_settings] = lambda: production_settings(tmp_path)
    client = TestClient(app)
    url = f"/studio/products/{servgo.id}/dispatch/messages"
    assert client.post(url, json=chip_body()).status_code == 401
    assert client.get(f"/studio/products/{servgo.id}/dispatch/state").status_code == 401
    auth = ("owner", "correct-secret")
    assert client.post(url, json=chip_body(), auth=auth).status_code == 403  # no Origin header
    cross = client.post(url, json=chip_body(), auth=auth, headers={"origin": "https://evil.example"})
    assert cross.status_code == 403
    ok = client.post(url, json=chip_body(), auth=auth, headers={"origin": "https://studio.test"})
    assert ok.status_code == 200
    assert client.get("/studio/assets/dispatcher.js").status_code == 401


def test_company_account_cannot_use_another_companys_dispatcher(env, tmp_path, monkeypatch):
    db, _, servgo, other, _ = env
    settings = production_settings(tmp_path)
    users = {"salon": {"password_hash": "x", "product_ids": [str(other.id)]}}
    monkeypatch.setattr("app.api.content_studio_auth._load_users", lambda s: users)
    monkeypatch.setattr("app.api.content_studio_auth.check_credentials",
                        lambda s, u, login, password: ("salon", [str(other.id)]) if password == "pw" else None)
    app.dependency_overrides[get_settings] = lambda: settings
    client = TestClient(app)
    auth = ("salon", "pw")
    assert client.get(f"/studio/products/{servgo.id}/dispatch/state", auth=auth).status_code == 404
    assert client.get(f"/studio/products/{other.id}/dispatch/state", auth=auth).status_code == 200
    reply = client.post(f"/studio/products/{other.id}/dispatch/messages", json=chip_body(), auth=auth,
                        headers={"origin": "https://studio.test"})
    assert reply.status_code == 200
    stored = db.scalar(select(DispatcherMessage).where(DispatcherMessage.role == "user"))
    assert stored.product_id == other.id



def test_durable_workflow_api_confirmation_replay_and_reload(env):
    db, _, servgo, _, _ = env
    client = TestClient(app)
    base = f"/studio/products/{servgo.id}/dispatch"
    steps = [
        {"capability": "create_post", "params": {"topic": "Пост о записи", "channel": "telegram"}},
        {"capability": "show_work", "params": {}},
    ]
    response = client.post(base + "/workflows", json={"client_key": "http-workflow-1", "steps": steps})
    assert response.status_code == 200, response.text
    initial = response.json()["workflow"]
    assert initial["status"] == "waiting_approval"
    assert initial["approval"]["position"] == 0
    assert db.scalar(select(Task)) is None

    wid = initial["workflow_id"]
    get_state = client.get(base + "/workflows/" + wid)
    assert get_state.status_code == 200
    assert get_state.json()["workflow"]["revision"] == initial["revision"]
    recovered = client.get(base + "/state").json()["workflows"]
    assert any(item["workflow_id"] == wid for item in recovered)
    repeated = client.post(base + "/workflows", json={
        "client_key": "http-workflow-1", "steps": steps,
    })
    assert repeated.status_code == 200
    assert repeated.json()["workflow"]["workflow_id"] == wid
    assert db.scalar(select(Task)) is None

    result = client.post(base + f"/workflows/{wid}/decision", json={
        "position": 0, "revision": initial["revision"], "accept": True,
    })
    assert result.status_code == 200, result.text
    finished = result.json()["workflow"]
    assert finished["status"] == "completed"
    assert len(list(db.scalars(select(Task)))) == 1
    stale = client.post(base + f"/workflows/{wid}/decision", json={
        "position": 0, "revision": initial["revision"], "accept": True,
    })
    assert stale.status_code == 409
    assert len(list(db.scalars(select(Task)))) == 1
    resume = client.post(base + f"/workflows/{wid}/resume")
    assert resume.status_code == 200
    assert resume.json()["workflow"]["status"] == "completed"
    assert len(list(db.scalars(select(Task)))) == 1
    # The dispatch is finished but generation is still queued: keep it recoverable.
    active = client.get(base + "/state").json()["workflows"]
    assert any(item["workflow_id"] == wid and item["task_summary"]["queued"] == 1
               for item in active)
    db.scalar(select(Task)).status = TaskStatus.COMPLETED
    db.commit()
    # The worker marks its task completed even while the generated artifact
    # awaits the owner's editorial decision.
    task = db.scalar(select(Task))
    post = Artifact(
        product_id=servgo.id, task_id=task.id,
        kind="channel_text", title="Пост на проверке",
        content='{"body":"Черновик"}', status=ArtifactStatus.AWAITING_APPROVAL,
    )
    db.add(post)
    db.commit()
    final = client.get(base + "/workflows/" + wid).json()["workflow"]
    assert final["task_summary"]["completed"] == 1
    assert final["task_summary"]["review_pending"] == 1
    assert final["steps"][0]["task_status"] == "completed"
    assert final["steps"][0]["review_href"] == (
        f"/studio/products/{servgo.id}/materials/{post.id}"
    )
    assert any(item["workflow_id"] == wid for item in client.get(base + "/state").json()["workflows"])
    post.status = ArtifactStatus.APPROVED
    db.commit()
    reviewed = client.get(base + "/workflows/" + wid).json()["workflow"]
    assert reviewed["task_summary"]["review_pending"] == 0
    assert reviewed["steps"][0]["review_href"] is None
    assert not any(item["workflow_id"] == wid for item in client.get(base + "/state").json()["workflows"])


def test_durable_workflow_api_rejects_unsafe_steps_and_wrong_product(env):
    db, _, servgo, other, _ = env
    client = TestClient(app)
    base = f"/studio/products/{servgo.id}/dispatch"
    unsafe = client.post(base + "/workflows", json={
        "client_key": "unsafe", "steps": [
            {"capability": "show_work", "params": {}},
            {"capability": "seo_factory", "params": {"horizon_days": "30"}},
        ],
    })
    assert unsafe.status_code == 422
    assert db.scalar(select(Task)) is None
    started = client.post(base + "/workflows", json={
        "client_key": "scoped-workflow", "steps": [
            {"capability": "create_post", "params": {"topic": "Новый материал"}},
            {"capability": "show_work", "params": {}},
        ],
    })
    assert started.status_code == 200
    wid = started.json()["workflow"]["workflow_id"]
    wrong = f"/studio/products/{other.id}/dispatch/workflows/{wid}"
    assert client.get(wrong).status_code == 404
    assert client.post(wrong + "/decision", json={
        "position": 0, "revision": started.json()["workflow"]["revision"], "accept": True,
    }).status_code == 404
    assert db.scalar(select(Task)) is None


def test_durable_workflow_dispatcher_model_creates_approval_not_a_post(env):
    db, _, servgo, _, provider = env
    provider.response = LLMResponse(content=json.dumps({
        "intent": "plan", "confidence": 0.97,
        "steps": [
            {"capability": "create_post", "params": {"topic": "Как заполнить окна"}},
            {"capability": "show_work", "params": {}},
        ],
    }), model="fake")
    client = TestClient(app)
    base = f"/studio/products/{servgo.id}/dispatch"
    response = client.post(base + "/messages", json={
        "text": "Сделай пост и покажи задания", "client_key": "chat-workflow",
    })
    assert response.status_code == 200, response.text
    assistant = response.json()["messages"][-1]
    workflow = next(block for block in assistant["blocks"] if block["type"] == "workflow")
    assert workflow["status"] == "waiting_approval"
    assert workflow["approval"]["position"] == 0
    assert db.scalar(select(Task)) is None
    retry = client.post(base + "/messages", json={
        "text": "Сделай пост и покажи задания", "client_key": "chat-workflow",
    })
    assert retry.status_code == 200 and retry.json()["replayed"] is True
    assert db.scalar(select(Task)) is None


def test_static_assets_are_served(env):
    client = TestClient(app)
    css = client.get("/studio/assets/dispatcher.css")
    js = client.get("/studio/assets/dispatcher.js")
    assert css.status_code == js.status_code == 200
    assert "text/css" in css.headers["content-type"] and "javascript" in js.headers["content-type"]
    # The script must never put model text into markup.
    assert "innerHTML" not in js.text and "insertAdjacentHTML" not in js.text and "document.write" not in js.text


def test_finished_work_comes_back_over_http_once(env):
    from app.models.domain import TaskStatus
    db, settings, servgo, other, _ = env
    client = TestClient(app)
    response = client.post(f"/studio/products/{servgo.id}/dispatch/messages", json={
        "mode": "chip", "client_key": "u1", "chip": {"label": "Пост", "capability": "create_post",
                                                    "params": {"topic": "Как снизить неявки"}}})
    card = next(b for b in response.json()["messages"][-1]["blocks"] if b["type"] == "confirm")
    confirmed = client.post(f"/studio/products/{servgo.id}/dispatch/confirm", json={
        "confirmation_id": card["confirmation_id"], "accept": True})
    assert confirmed.status_code == 200
    assert client.get(f"/studio/products/{servgo.id}/dispatch/updates").json()["messages"] == []
    task = db.scalar(select(Task).where(Task.assigned_agent == "content_factory"))
    task.status = TaskStatus.FAILED
    db.commit()
    first = client.get(f"/studio/products/{servgo.id}/dispatch/updates").json()
    assert len(first["messages"]) == 1 and first["messages"][0]["text"].startswith("Не получилось")
    assert client.get(f"/studio/products/{servgo.id}/dispatch/updates").json()["messages"] == []
    # Simulate the HTTP response being lost after the result was committed.
    from app.dispatcher.models import DispatcherConversation
    conversation = db.scalar(select(DispatcherConversation).where(
        DispatcherConversation.product_id == servgo.id,
        DispatcherConversation.status == "open"))
    url = f"/studio/products/{servgo.id}/dispatch/updates"
    replay = client.get(url, params={"conversation_id": str(conversation.id), "after_seq": 0})
    assert replay.status_code == 200 and replay.json()["messages"] == first["messages"]
    ack = client.get(url, params={"conversation_id": str(conversation.id), "after_seq": first["messages"][0]["seq"]})
    assert ack.json()["messages"] == []
    # another company's page never shows it
    assert client.get(f"/studio/products/{other.id}/dispatch/updates").json()["messages"] == []
    denied = client.get(f"/studio/products/{other.id}/dispatch/updates", params={"conversation_id": str(conversation.id), "after_seq": 0})
    assert denied.status_code == 409
    fresh = client.post(f"/studio/products/{servgo.id}/dispatch/new", json={})
    assert fresh.status_code == 200 and fresh.json()["conversation_id"] != str(conversation.id)
    assert client.get(url, params={"conversation_id": str(conversation.id), "after_seq": 0}).status_code == 409


def test_dispatcher_can_be_enabled_for_every_company_or_a_list():
    from types import SimpleNamespace
    from app.api.dispatcher import enabled_for
    company = SimpleNamespace(slug="company-1")
    assert enabled_for(SimpleNamespace(dispatcher_enabled_slugs="*"), company)
    assert enabled_for(SimpleNamespace(dispatcher_enabled_slugs="servgo, company-1"), company)
    assert not enabled_for(SimpleNamespace(dispatcher_enabled_slugs="servgo"), company)


def test_home_has_a_microphone_that_only_fills_the_input_field(env):
    db, settings, servgo, other, _ = env
    client = TestClient(app)
    page = client.get(f"/studio/products/{servgo.id}").text
    assert 'id="dp-mic"' in page and 'data-voice-url="/studio/voice/dictate"' in page
    assert f'data-voice-max="{settings.voice_max_audio_seconds}"' in page
    # The mic sits inside the same form as the send button, so it is within thumb reach on a phone.
    form = page[page.index('id="dp-form"'):page.index("</form>")]
    assert 'id="dp-mic"' in form and 'id="dp-send"' in form
    js = client.get("/studio/assets/dispatcher.js").text
    # Dictation never sends anything by itself: it talks only to the voice endpoint and writes into the field.
    assert "voiceUrl" in js and "input.value = before + inserted" in js


def test_saved_form_submission_http_scope_and_payload(env):
    db, settings, servgo, other, _ = env
    from app.dispatcher import service
    from app.dispatcher.forms import form_for
    conversation = service.open_conversation(db, servgo.id, "local-owner")
    form = service._add_committed(db, conversation, role="assistant", input_mode="text",
        text="Выберите параметры", blocks=[form_for("create_package", {})],
        intent="form", capability="create_package")
    body = {"mode": "chip", "client_key": "http-form",
            "form_submission": {"message_id": str(form.id), "params": {"topic": "План продвижения"}}}
    client = TestClient(app)
    assert client.post(f"/studio/products/{other.id}/dispatch/messages", json=body).status_code == 404
    mixed = {**body, "chip": chip_body()["chip"]}
    assert client.post(f"/studio/products/{servgo.id}/dispatch/messages", json=mixed).status_code == 422
    result = client.post(f"/studio/products/{servgo.id}/dispatch/messages", json=body)
    assert result.status_code == 200
    assert any(b["type"] == "confirm" for b in result.json()["messages"][-1]["blocks"])
    receipt = client.get(f"/studio/products/{servgo.id}/dispatch/operation-receipt", params={
        "conversation_id": str(conversation.id), "client_key": "http-form",
    })
    assert receipt.status_code == 200 and receipt.json()["accepted"] is True
    assert receipt.json()["messages"][-1]["id"] == result.json()["messages"][-1]["id"]
    assert not list(db.scalars(select(Task)))


def test_mail_lifecycle_http_routes_require_auth_origin_and_central_owner(env,tmp_path):
    _, _, servgo, other, _ = env
    app.dependency_overrides[get_settings] = lambda: production_settings(tmp_path)
    client = TestClient(app)
    base = f"/studio/products/{servgo.id}/dispatch"
    cid,rid = "a"*32,"b"*32
    auth = ("owner","correct-secret")
    origin = {"origin":"https://studio.test"}
    reads = [("/mail-campaign-status",{"campaign_id":cid}),
             ("/mail-launch",{"campaign_id":cid}),
             ("/mail-launch/result",{"campaign_id":cid,"request_id":rid}),
             ("/mail-drafts",{"campaign_id":cid,"request_id":rid})]
    for route,params in reads:
        assert client.get(base+route,params=params).status_code == 401
        assert client.get(base+route,params=params,auth=auth).status_code == 403
    writes = [("/mail-campaign-pause",{"campaign_id":cid,"revision":"c"*64}),
              ("/mail-launch",{"campaign_id":cid,"request_id":rid,"fingerprint":"c"*64,"legal_basis_confirmed":True}),
              ("/mail-drafts/approve",{"campaign_id":cid,"request_id":rid,"recipient_id":"r1","revision":"c"*64}),
              ("/mail-drafts/approve-batch",{"campaign_id":cid,"request_id":rid,"selections":[{"recipient_id":"r1","revision":"c"*64}]})]
    for route,payload in writes:
        assert client.post(base+route,json=payload).status_code == 401
        assert client.post(base+route,json=payload,auth=auth).status_code == 403
        assert client.post(base+route,json=payload,auth=auth,headers={"origin":"https://evil.example"}).status_code == 403
        # Local Studio owner is not a centrally authenticated Mail owner.
        assert client.post(base+route,json=payload,auth=auth,headers=origin).status_code == 403
    assert client.get(f"/studio/products/{other.id}/dispatch/mail-campaign-status",
                      params={"campaign_id":cid},auth=auth).status_code == 403
