"""PostgreSQL-only interleaving checks for operation recovery (no paid calls)."""
import asyncio
import os
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.models import Base
from app.dispatcher import service
from app.dispatcher.models import DispatcherConversation, DispatcherMessage
from app.dispatcher.outcome import Context
from app.models.domain import Product, Task


@pytest.fixture
def pg(tmp_path):
    dsn = os.environ.get("SERVGO_DISPATCH_RECOVERY_TEST_DSN")
    if not dsn:
        pytest.skip("Dedicated PostgreSQL recovery test database not configured")
    engine = create_engine(dsn)
    if engine.dialect.name != "postgresql":
        engine.dispose()
        pytest.fail("Recovery concurrency tests require PostgreSQL")
    Base.metadata.create_all(engine)
    settings = Settings(_env_file=None, products_root=tmp_path)
    with Session(engine) as db:
        product = Product(name="Recovery fixture", slug="recovery-" + uuid4().hex)
        db.add(product)
        db.commit()
        pid = product.id
        cid = service.open_conversation(db, pid, "test-owner").id
    try:
        yield engine, settings, pid, cid
    finally:
        engine.dispose()


def ctx(db, settings, pid):
    return Context(db=db, product=db.get(Product, pid), settings=settings, account="test-owner")


def test_release_cannot_overtake_a_command_holding_the_topic_lock(pg):
    engine, settings, pid, cid = pg
    with Session(engine) as sender, Session(engine) as recovery:
        sender.scalar(select(DispatcherConversation).where(
            DispatcherConversation.id == cid).with_for_update())
        sender.add(DispatcherMessage(conversation_id=cid, product_id=pid, seq=1,
                                     role="user", text="Fixture", client_key="in-flight",
                                     params={"_linked_reply": True}))
        sender.flush()
        # The receipt is absent to the other connection, but release must wait
        # on the very lock used by a bound message POST. A lock timeout proves
        # release cannot run ahead of the uncommitted sender.
        context = ctx(recovery, settings, pid)
        assert not service.operation_receipt(recovery, context, cid, "in-flight")["accepted"]
        recovery.execute(text("SET LOCAL lock_timeout = '300ms'"))
        with pytest.raises(OperationalError) as caught:
            service.release_unaccepted_operation(recovery, context, cid, "in-flight")
        assert caught.value.orig.sqlstate == "55P03"
        recovery.rollback()
        sender.commit()
        assert service.release_unaccepted_operation(
            recovery, ctx(recovery, settings, pid), cid, "in-flight"
        ) == {"released": False, "reason": "accepted"}
        assert recovery.get(DispatcherConversation, cid).status == "open"


def test_released_topic_rejects_late_bound_message_in_another_connection(pg):
    engine, settings, pid, cid = pg
    with Session(engine) as recovery, Session(engine) as sender:
        result = service.release_unaccepted_operation(
            recovery, ctx(recovery, settings, pid), cid, "delayed")
        assert result == {"released": True, "conversation_id": str(cid)}
        with pytest.raises(service.ConversationChangedError):
            asyncio.run(service.handle_message(
                sender, ctx(sender, settings, pid), None, text="Пост",
                client_key="delayed", expected_conversation_id=cid))
        sender.rollback()
        assert sender.scalar(select(DispatcherMessage).where(
            DispatcherMessage.conversation_id == cid)) is None
        assert sender.scalar(select(Task).where(Task.product_id == pid)) is None


def test_content_confirmation_keeps_card_lock_until_task_and_receipt_commit(pg, monkeypatch):
    from app.dispatcher import executors
    from app.models.domain import Artifact

    engine, settings, pid, cid = pg
    with Session(engine) as sender, Session(engine) as competing:
        context = ctx(sender, settings, pid)
        prepared = asyncio.run(service.handle_message(
            sender, context, None, text="", client_key="content-confirmation",
            expected_conversation_id=cid, mode="chip",
            chip={"label": "Пост", "capability": "create_post",
                  "params": {"topic": "Тест очереди", "channel": "telegram"}}))
        card = next(block for block in prepared["messages"][-1]["blocks"] if block["type"] == "confirm")
        key = card["confirmation_id"]
        original = executors.CONFIRMERS["create_post"]

        async def queue_and_check(ctx_, stored, via):
            outcome = await original(ctx_, stored, via)
            assert outcome.ok and outcome.task_id
            other = ctx(competing, settings, pid)
            receipt = service.confirmation_receipt(competing, other, key)
            assert receipt["decision"] == "pending"
            assert "task_receipt" not in receipt
            assert competing.scalar(select(Task).where(Task.product_id == pid)) is None
            competing.execute(text("SET LOCAL lock_timeout = '300ms'"))
            with pytest.raises(OperationalError) as caught:
                await service.confirm(competing, other, key, accept=True)
            assert caught.value.orig.sqlstate == "55P03"
            competing.rollback()
            return outcome

        with monkeypatch.context() as patch:
            patch.setitem(executors.CONFIRMERS, "create_post", queue_and_check)
            first = asyncio.run(service.confirm(sender, context, key, accept=True))
        assert not first["replayed"]
        other = ctx(competing, settings, pid)
        second = asyncio.run(service.confirm(competing, other, key, accept=True))
        assert second["replayed"]
        tasks = list(competing.scalars(select(Task).where(Task.product_id == pid)))
        assert len(tasks) == 1
        assert len(list(competing.scalars(select(Artifact).where(
            Artifact.product_id == pid, Artifact.kind == "content_request")))) == 1
        stored_card = competing.scalar(select(DispatcherMessage).where(
            DispatcherMessage.confirmation_id == key))
        assert stored_card.confirmation_state == "confirmed"
        assert stored_card.params["_confirmation_task_id"] == str(tasks[0].id)
