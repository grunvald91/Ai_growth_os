"""BookingBot catalog access tests, using the existing internal transport."""
import json
from uuid import uuid4

import httpx
import pytest

from app.core.config import Settings
from app.models.domain import Product
from app.sso import access
from app.sso.models import StudioBusinessLink
from app.vk_booking_context import booking_context, public_catalog, slot_context


def test_catalog_allowlist_and_bounds():
    data = {"name":"Salon", "phone":"private-phone", "bookings":["secret"],
            "services":[{"name":"Haircut","price":1200,"duration_minutes":45,
                         "client_id":999,"per_person":True} for _ in range(51)],
            "resources":[{"name":"Hall","capacity":10,"client_phone":"private"}]}
    result = public_catalog(data)
    assert len(result["services"]) == 50 and result["complete"] is False
    assert result["services"][0]["catalog_price_rub"] == 1200
    assert result["services"][0]["per_person"] is True
    assert "private" not in json.dumps(result) and "client_id" not in json.dumps(result)
    assert "bookings" not in result


@pytest.mark.asyncio
async def test_booking_catalog_requires_exact_link_and_central_account(db, tmp_path, monkeypatch):
    settings = Settings(products_root=tmp_path, servgo_internal_key="k"*40,
                        servgo_api_url="https://servgo.test/api")
    product = Product(name="Salon", slug="vk-catalog")
    db.add(product)
    db.commit()
    calls = []
    def handler(req):
        calls.append(req)
        assert req.method == "GET"
        assert req.url.path.endswith("/internal/studio/business")
        assert req.url.params["user_id"] == "7" and req.url.params["business_id"] == "17"
        assert req.headers["X-Studio-Key"] == "k"*40
        return httpx.Response(200,json={"name":"Salon","services":[{"name":"Haircut","price":1200}]})
    monkeypatch.setattr(access, "_transport", httpx.MockTransport(handler))
    status, fact = await booking_context(db, settings, product.id, "servgo:7")
    assert status["status"] == "not_linked" and fact is None
    db.add(StudioBusinessLink(product_id=product.id, servgo_business_id=17))
    db.commit()
    status, fact = await booking_context(db, settings, product.id, "legacy-owner")
    assert status["status"] == "unavailable" and fact is None and not calls
    status, fact = await booking_context(db, settings, product.id, "servgo:7")
    assert status["status"] == "verified" and fact["id"] == "booking.live_catalog"
    assert json.loads(fact["text"])["services"][0]["catalog_price_rub"] == 1200
    db.add(StudioBusinessLink(product_id=product.id, servgo_business_id=18))
    db.commit()
    status, fact = await booking_context(db, settings, product.id, "servgo:7")
    assert status["status"] == "unavailable" and fact is None and len(calls) == 1


@pytest.mark.asyncio
async def test_vk_slots_use_shared_checked_reader(db, tmp_path, monkeypatch):
    settings = Settings(products_root=tmp_path, servgo_internal_key="k"*40,
                        servgo_api_url="https://servgo.test/api")
    product = Product(name="Salon", slug="vk-slots")
    db.add(product)
    db.flush()
    db.add(StudioBusinessLink(product_id=product.id, servgo_business_id=17))
    db.commit()
    calls = []
    def handler(req):
        calls.append(req)
        assert req.method == "GET"
        assert req.url.path.endswith("/internal/studio/booking-options")
        assert req.url.params["business_id"] == "17"
        assert req.url.params["user_id"] == "7"
        assert req.url.params["service_id"] == "21"
        assert req.url.params["resource_id"] == "31"
        assert req.url.params["day"] == "2026-12-01"
        return httpx.Response(200, json={
            "business_id":17, "today":"2026-11-29", "day":"2026-12-01",
            "timezone":"Europe/Moscow", "service_id":21,
            "services":[{"id":21,"name":"Стрижка","duration_minutes":45}],
            "resources":[{"id":31,"name":"Мастер"}],
            "slots":[{"resource_id":31,"times":["12:30","11:30","11:30"]}],
            "prepayment_enabled":False, "business_type":"salon",
            "bookings":[{"phone":"private"}]})
    monkeypatch.setattr(access, "_transport", httpx.MockTransport(handler))
    result = await slot_context(db, settings, product.id, "servgo:7", 21, "2026-12-01", 31)
    assert result["id"] == "booking.live_slots"
    data = json.loads(result["text"])
    assert data["resources"] == [{"resource":"Мастер","times":["11:30","12:30"]}]
    assert data["reserved"] is False and "private" not in result["text"]
    with pytest.raises(ValueError):
        await slot_context(db, settings, product.id, "legacy-owner", 21, "2026-12-01", 31)
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_booking_receipt_rejects_changed_link_even_if_catalog_is_identical(db, tmp_path):
    from app.vk_booking_context import booking_receipt, verify_booking_receipt
    settings = Settings(products_root=tmp_path)
    product = Product(name="Salon", slug="vk-receipt-link")
    db.add(product)
    db.flush()
    link = StudioBusinessLink(product_id=product.id, servgo_business_id=17)
    db.add(link)
    db.commit()
    receipt = booking_receipt(db, product.id, {"status":"unavailable"}, None, None, None)
    link.servgo_business_id = 18
    db.commit()
    with pytest.raises(ValueError, match="Связь"):
        await verify_booking_receipt(db, settings, product.id, "servgo:7", receipt)


@pytest.mark.asyncio
async def test_vk_booking_offer_page_requires_live_slot_and_customer_confirmation(db, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from app.api.vk_publishing import vk_inbox_booking_options
    from app.social_vk import connect_community
    from app import vk_inbox
    from app.vk_booking_context import FACT_ID
    settings = Settings(products_root=tmp_path, servgo_internal_key="k"*40,
                        servgo_api_url="https://servgo.test/api")
    product = Product(name="Salon", slug="vk-booking-offer")
    db.add(product)
    db.flush()
    db.add(StudioBusinessLink(product_id=product.id, servgo_business_id=17))
    db.commit()
    channel = connect_community(db, settings, product.id, "123", "key-123")
    def handler(req):
        if req.url.path.endswith("/internal/studio/business"):
            return httpx.Response(200, json={"name":"Salon","services":[{"name":"Haircut","price":1200}]})
        assert req.url.path.endswith("/internal/studio/booking-options")
        return httpx.Response(200, json={
            "business_id":17,"today":"2026-11-29","day":"2026-12-01","timezone":"Europe/Moscow",
            "service_id":21,"services":[{"id":21,"name":"Haircut","price_estimate":1200}],
            "resources":[{"id":31,"name":"Master"}],"slots":[{"resource_id":31,"times":["11:30"]}],
            "prepayment_enabled":True,"business_type":"salon"})
    monkeypatch.setattr(access, "_transport", httpx.MockTransport(handler))
    async def history(*args, **kwargs):
        return channel, [{"text":"Question","date":"2026-11-29","out":False}], 1
    monkeypatch.setattr(vk_inbox, "history", history)
    request = SimpleNamespace(state=SimpleNamespace(studio_product_ids=[str(product.id)],studio_login="servgo:7"))
    result = await vk_inbox_booking_options(product.id, request, channel.id, 42,
        service_id=21, resource_id="31", day="2026-12-01", offer_time="11:30", db=db, settings=settings)
    markup = result.body.decode()
    assert "https://servgo.ru/book/17?service=21&amp;employee=31&amp;date=2026-12-01&amp;time=11%3A30" in markup
    assert "Отправить предложение клиенту" in markup
    assert 'name="reply_kind" value="vk_booking_offer"' in markup
    assert "&amp;vk_offer=" in markup
    assert "не забронировано" in markup
    invalid = await vk_inbox_booking_options(product.id, request, channel.id, 42,
        service_id=21, resource_id="31", day="2026-12-01", offer_time="12:00", db=db, settings=settings)
    assert "Отправить предложение клиенту" not in invalid.body.decode()
