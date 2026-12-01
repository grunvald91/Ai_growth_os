from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from sqlalchemy import select

from app.content import pwa_push
from app.content.service import queue_content
from app.models.domain import Product, TaskStatus
from app.sso import access
from app.sso.models import StudioAccountProduct, StudioBusinessLink, StudioTaskPush


@pytest.fixture
def company(db):
    product = Product(name="Test studio", slug="push-company")
    db.add(product)
    db.flush()
    db.add(StudioAccountProduct(servgo_user_id=7, product_id=product.id))
    db.commit()
    return product


def sessions(db):
    @contextmanager
    def open_session():
        yield db
    return open_session


def queue(db, company, user=7, topic="Test post"):
    return queue_content(db, company.id, topic, format="post", channel="telegram", notice_user_id=user)


def test_new_task_only_and_no_untrusted_recipient(db, company):
    task = queue(db, company)
    assert db.get(StudioTaskPush, task.id).servgo_user_id == 7
    db.add(StudioAccountProduct(servgo_user_id=8, product_id=company.id))
    db.commit()
    assert queue(db, company, 8).id == task.id
    assert db.get(StudioTaskPush, task.id).servgo_user_id == 7
    legacy = queue(db, company, None, "Legacy post")
    assert db.get(StudioTaskPush, legacy.id) is None
    unknown = queue(db, company, 99, "Other post")
    assert db.get(StudioTaskPush, unknown.id) is None
    assert queue(db, company, True, "Invalid ID").id
    assert len(list(db.scalars(select(StudioTaskPush)))) == 1


@pytest.mark.parametrize("status,event", [(TaskStatus.COMPLETED, "content_ready"), (TaskStatus.FAILED, "content_failed")])
def test_claim_only_committed_terminal_state_once(db, company, status, event):
    task = queue(db, company)
    assert pwa_push.claim_terminal(sessions(db), task.id) is None
    task.status = TaskStatus.RUNNING
    db.commit()
    assert pwa_push.claim_terminal(sessions(db), task.id) is None
    task.status = status
    db.commit()
    assert pwa_push.claim_terminal(sessions(db), task.id) == {
        "user_id": 7, "business_id": 0, "task_id": str(task.id), "event_kind": event}
    assert pwa_push.claim_terminal(sessions(db), task.id) is None


def test_standalone_access_revocation_or_relink_blocks_notice(db, company):
    task = queue(db, company)
    db.delete(db.get(StudioAccountProduct, (7, company.id)))
    task.status = TaskStatus.COMPLETED
    db.commit()
    assert pwa_push.claim_terminal(sessions(db), task.id) is None
    db.add(StudioBusinessLink(servgo_business_id=12, product_id=company.id))
    db.commit()
    assert pwa_push.claim_terminal(sessions(db), task.id) is None


def test_ambiguous_link_never_binds(db, company):
    db.add_all([StudioBusinessLink(servgo_business_id=12, product_id=company.id),
                StudioBusinessLink(servgo_business_id=13, product_id=company.id)])
    db.commit()
    task=queue(db, company)
    assert db.get(StudioTaskPush, task.id) is None


@pytest.mark.asyncio
async def test_sender_revalidates_current_role_and_never_resends(db, company, monkeypatch):
    db.add(StudioBusinessLink(servgo_business_id=12, product_id=company.id))
    db.commit()
    task=queue(db, company)
    task.status=TaskStatus.COMPLETED
    db.commit()
    role=Mock(return_value="owner")
    monkeypatch.setattr(access, "servgo_role", role)
    requests=[]
    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={"sent":1})
    monkeypatch.setattr(access, "_transport", httpx.MockTransport(respond))
    # Production content worker has web gateway disabled; this must not suppress a bound event.
    settings=SimpleNamespace(studio_servgo_gateway_enabled=False, servgo_internal_key="k"*40,
                             servgo_api_url="https://servgo.test/api")
    await pwa_push.notify_terminal(sessions(db),settings,task.id)
    await pwa_push.notify_terminal(sessions(db),settings,task.id)
    role.assert_called_once_with(settings,7,12,fresh=True)
    assert len(requests)==1
    request=requests[0]
    assert request.url.path=="/api/internal/studio/pwa-notice"
    assert request.headers["x-studio-key"]=="k"*40
    import json
    assert json.loads(request.content)=={"user_id":7,"business_id":12,"task_id":str(task.id),"event_kind":"content_ready"}


@pytest.mark.asyncio
async def test_revoked_role_and_network_failure_do_not_change_task(db, company, monkeypatch):
    db.add(StudioBusinessLink(servgo_business_id=12, product_id=company.id))
    db.commit()
    settings=SimpleNamespace(studio_servgo_gateway_enabled=True, servgo_internal_key="k"*40,
                             servgo_api_url="https://servgo.test/api")
    role=Mock(return_value=None)
    monkeypatch.setattr(access,"servgo_role",role)
    network=Mock(side_effect=httpx.ConnectError("private"))
    monkeypatch.setattr(access,"_transport",httpx.MockTransport(network))
    task=queue(db,company)
    task.status=TaskStatus.COMPLETED
    db.commit()
    await pwa_push.notify_terminal(sessions(db),settings,task.id)
    network.assert_not_called()
    role.return_value="owner"
    task2=queue(db,company,7,"Another post")
    task2.status=TaskStatus.FAILED
    db.commit()
    await pwa_push.notify_terminal(sessions(db),settings,task2.id)
    assert task2.status==TaskStatus.FAILED
    await pwa_push.notify_terminal(sessions(db),settings,task2.id)
    assert network.call_count==1


@pytest.mark.asyncio
async def test_worker_without_gateway_does_not_send_unbound_or_without_key(db, company, monkeypatch):
    legacy = queue(db, company, None, "Legacy post")
    bound = queue(db, company, 7, "Verified post")
    legacy.status = bound.status = TaskStatus.COMPLETED
    db.commit()
    settings = SimpleNamespace(studio_servgo_gateway_enabled=False,
                               servgo_internal_key="k"*40)
    send = Mock()
    monkeypatch.setattr(pwa_push, "deliver", send)
    assert pwa_push.worker_notice_configured(settings)
    await pwa_push.notify_terminal(sessions(db), settings, legacy.id)
    settings.servgo_internal_key = ""
    assert not pwa_push.worker_notice_configured(settings)
    await pwa_push.notify_terminal(sessions(db), settings, bound.id)
    send.assert_not_called()
    assert db.get(StudioTaskPush, bound.id).claimed_at is None
